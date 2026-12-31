"""Reusable SSRF guard for the Readori source validator.

Pure functions only (standard library, no I/O besides optional DNS lookups).
The server uses it to refuse sources that point at private infrastructure; the
validation engine is expected to call it before every outbound request.

Typical use::

    ok, reason = check_url_allowed(url, allow_private=allow_private_from_env())
    if not ok:
        raise BlockedAddress(reason)

``allow_private=True`` (or ``READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK=1``) turns
the guard off for local development against 127.0.0.1 fixtures.

Limits worth knowing about: a check followed by a separate connect is still a
time-of-check/time-of-use race (DNS rebinding).  Callers that need to be strict
should pass the resolved address they validated to the HTTP client, and must
re-run the check on every redirect hop.  The validation engine does both: see
``guarded_session_class`` (per-hop check + connection pinned to a validated
address) and ``network_policy_scope`` / ``set_network_policy`` (R145b).

R326: ``request_gate_scope`` installs a per-hop hook for the calling context only (the "make a source from a URL"
tool uses it to stay on one site, count and pace every request and stop on cancel).  Nothing changes outside the scope.
"""

from __future__ import annotations

import re
import contextlib
import contextvars
import functools
import ipaddress
import os
import socket
import threading
from typing import Any, Callable, Iterable, Iterator, Mapping
from urllib.parse import urlsplit

try:
    from . import app_profiles  # type: ignore[attr-defined]
except ImportError:
    import app_profiles  # type: ignore[no-redef]

ALLOW_PRIVATE_ENV = "READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK"
DEFAULT_SCHEMES = ("http", "https")
_TRUTHY = {"1", "true", "yes", "on"}

# Host names that never belong to the public internet, whatever DNS says.
_BLOCKED_HOST_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
_BLOCKED_HOST_SUFFIXES = (
    ".localhost", ".local", ".localdomain", ".internal", ".intranet", ".lan", ".home.arpa", ".corp",
)

_NAT64 = ipaddress.ip_network("64:ff9b::/96")  # NAT64 well-known prefix

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
Resolver = Callable[[str], Iterable[str]]


def allow_private_from_env(environ: Mapping[str, str] | None = None) -> bool:
    """True when the operator explicitly allowed private-network targets."""

    source = os.environ if environ is None else environ
    return str(source.get(ALLOW_PRIVATE_ENV, "")).strip().lower() in _TRUTHY


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    """IPv4 addresses hidden inside IPv6 forms (mapped, NAT64, 6to4, Teredo)."""

    found: list[ipaddress.IPv4Address] = []
    if ip.ipv4_mapped is not None:
        found.append(ip.ipv4_mapped)
    if ip in _NAT64:
        found.append(ipaddress.IPv4Address(ip.packed[-4:]))
    if ip.sixtofour is not None:  # 2002::/16
        found.append(ip.sixtofour)
    if ip.teredo is not None:  # 2001::/32 -> (server, client)
        found.extend(ip.teredo)
    # Deprecated IPv4-compatible form ::a.b.c.d (not mapped, but still routed by some stacks).
    if int(ip) >> 32 == 0 and int(ip) > 1:
        found.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return found


def is_public_ip(ip: IPAddress | str) -> bool:
    """True only for globally routable unicast addresses."""

    try:
        address = ipaddress.ip_address(ip) if isinstance(ip, str) else ip
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        # IPv4 hidden inside an IPv6 form decides the verdict; older Pythons mark the whole
        # ::ffff:0:0/96 range private even for public IPv4 targets.
        if address.ipv4_mapped is not None:
            return is_public_ip(address.ipv4_mapped)
        if address in _NAT64:
            return is_public_ip(ipaddress.IPv4Address(address.packed[-4:]))
        for embedded in _embedded_ipv4(address):
            if not is_public_ip(embedded):
                return False
    if (
        address.is_loopback or address.is_private or address.is_link_local or address.is_multicast
        or address.is_reserved or address.is_unspecified
    ):
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.is_site_local:
        return False
    return bool(address.is_global)


def _strip_host(host: str) -> str:
    text = (host or "").strip().strip("[]").rstrip(".").lower()
    return text.split("%", 1)[0] if ":" in text else text


def is_blocked_host_name(host: str) -> bool:
    """Static name check; catches ``localhost`` style names without DNS."""

    name = _strip_host(host)
    if not name:
        return True
    if name in _BLOCKED_HOST_NAMES:
        return True
    return any(name.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES)


def default_resolver(host: str) -> list[str]:
    """Resolve to every A/AAAA address; raises ``OSError`` when resolution fails."""

    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0]).split("%", 1)[0]
        if address not in addresses:
            addresses.append(address)
    return addresses


def _parse_legacy_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """inet_aton forms that resolvers accept: ``2130706433``, ``0x7f.1``, ``0177.0.0.1``, ``127.1``."""

    parts = host.split(".")
    if not 1 <= len(parts) <= 4 or any(not part for part in parts):
        return None
    numbers: list[int] = []
    for part in parts:
        try:
            if part.startswith(("0x", "0X")):
                numbers.append(int(part[2:] or "0", 16))
            elif len(part) > 1 and part.startswith("0"):
                numbers.append(int(part, 8))
            else:
                numbers.append(int(part, 10))
        except ValueError:
            return None
    *head, last = numbers
    if any(not 0 <= value <= 255 for value in head) or not 0 <= last < 256 ** (4 - len(head)):
        return None
    value = last
    for index, octet in enumerate(head):
        value |= octet << (8 * (3 - index))
    return ipaddress.IPv4Address(value)


def _parse_ip_literal(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return _parse_legacy_ipv4(host)


def check_host_allowed(
    host: str,
    allow_private: bool = False,
    *,
    resolver: Resolver | None = None,
    fail_closed_on_dns_error: bool = True,
) -> tuple[bool, str]:
    """Return ``(allowed, reason)``; ``reason`` is empty when allowed.

    Every resolved address must be public.  Reasons are stable codes the caller
    can switch on: ``empty-host``, ``blocked-name``, ``blocked-address:<ip>``,
    ``unresolvable``.
    """

    if allow_private:
        return True, ""
    name = _strip_host(host)
    if not name:
        return False, "empty-host"
    literal = _parse_ip_literal(name)
    if literal is not None:
        return (True, "") if is_public_ip(literal) else (False, f"blocked-address:{literal}")
    if is_blocked_host_name(name):
        return False, "blocked-name"
    try:
        addresses = list((resolver or default_resolver)(name))
    except (OSError, UnicodeError):
        addresses = []
    if not addresses:
        return (False, "unresolvable") if fail_closed_on_dns_error else (True, "")
    for address in addresses:
        if not is_public_ip(address):
            return False, f"blocked-address:{address}"
    return True, ""


def is_public_address(host: str, *, resolver: Resolver | None = None) -> bool:
    """True when ``host`` (name or IP literal) only resolves to public addresses.

    Unresolvable hosts are treated as not public (fail closed).
    """

    return check_host_allowed(host, False, resolver=resolver)[0]


def check_url_allowed(
    url: str,
    allow_private: bool = False,
    *,
    resolver: Resolver | None = None,
    schemes: Iterable[str] = DEFAULT_SCHEMES,
    fail_closed_on_dns_error: bool = True,
) -> tuple[bool, str]:
    """Validate an outbound URL; returns ``(allowed, reason)``.

    Rejects non-http(s) schemes, missing hosts and any host that resolves to a non-public address.  With
    ``allow_private=True`` only the scheme and host presence are enforced.
    """

    try:
        parts = urlsplit((url or "").strip())
        scheme = (parts.scheme or "").lower()
        host = parts.hostname or ""
        parts.port  # noqa: B018 - raises ValueError for an invalid port
    except ValueError:
        return False, "invalid-url"
    if scheme not in {item.lower() for item in schemes}:
        return False, f"blocked-scheme:{scheme or 'none'}"
    if not host:
        return False, "empty-host"
    return check_host_allowed(
        host,
        allow_private,
        resolver=resolver,
        fail_closed_on_dns_error=fail_closed_on_dns_error,
    )


# ---------------------------------------------------------------------------
# R145b: network policy for the validation engine + guarded requests session.
# ---------------------------------------------------------------------------
# The engine (validate_source_packages) makes every outbound request through a requests.Session.  A GuardedSession
# re-checks the target on every hop (initial request and every redirect, because requests re-enters the adapter for
# each hop) and pins the TCP connection to an address that was validated at connect time, which closes the
# check-then-connect (DNS rebinding) window for direct connections.
#
# Policy: CLI / GUI runs on the user's own machine, where a source on the LAN is legitimate (the App can reach it too),
# so the default allows private networks.  The server scopes every job with ``network_policy_scope(False)`` and the
# server entry point sets the process default to blocked, unless READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK=1.

BLOCKED_REASON_TEXT = "blocked: non-public address"

_policy_lock = threading.Lock()
_default_allow_private = True
_scoped_allow_private: contextvars.ContextVar[bool | None] = contextvars.ContextVar(
    "readori_net_allow_private", default=None
)


class BlockedAddressError(OSError):
    """Raised before any bytes are sent when a request target is not a public address."""

    def __init__(self, target: str, reason: str = ""):
        self.target = target
        self.reason = reason
        detail = f" ({reason})" if reason else ""
        super().__init__(f"{BLOCKED_REASON_TEXT}: {target}{detail}")


def set_network_policy(allow_private: bool) -> None:
    """Process-wide default.  ``True`` (initial value) = LAN / loopback targets are allowed."""

    global _default_allow_private
    with _policy_lock:
        _default_allow_private = bool(allow_private)


def network_allows_private() -> bool:
    """Policy in force for the calling context: the innermost ``network_policy_scope``, else the process default."""

    scoped = _scoped_allow_private.get()
    if scoped is not None:
        return bool(scoped)
    with _policy_lock:
        return _default_allow_private


@contextlib.contextmanager
def network_policy_scope(allow_private: bool) -> Iterator[None]:
    """Override the policy for this context.  Threads started from it must bind the context (copy_context().run)."""

    token = _scoped_allow_private.set(bool(allow_private))
    try:
        yield
    finally:
        _scoped_allow_private.reset(token)


# ---------------------------------------------------------------------------
# R326: per-hop request gate (context scoped).
# ---------------------------------------------------------------------------
# A gate is any object with ``before_hop(request)`` and ``after_hop(request, response)``.  GuardedHTTPAdapter.send
# calls ``before_hop`` for the first request and for every redirect hop BEFORE anything is sent (raising there means
# the hop never leaves this machine), and ``after_hop`` once the response headers are in (the body is not read yet,
# so the gate may refuse or cap it).  The gate lives in a ContextVar: only code running inside
# ``request_gate_scope`` sees it; other jobs, threads and the batch validator are untouched.  Threads started from the
# scope must bind the context (``contextvars.copy_context().run``), like ``network_policy_scope``.

_request_gate: contextvars.ContextVar[Any | None] = contextvars.ContextVar("readori_net_request_gate", default=None)


def active_request_gate() -> Any | None:
    """The gate of the calling context, or ``None`` (the normal case)."""

    return _request_gate.get()


@contextlib.contextmanager
def request_gate_scope(gate: Any) -> Iterator[Any]:
    """Route every hop of every guarded session used in this context through ``gate``."""

    token = _request_gate.set(gate)
    try:
        yield gate
    finally:
        _request_gate.reset(token)


def resolve_public_addresses(
    host: str,
    *,
    resolver: Resolver | None = None,
    limit: int = 4,
) -> list[str]:
    """Resolve ``host`` and return the validated addresses to connect to (at most ``limit``).

    Raises ``BlockedAddressError`` when the name, an IP literal or ANY resolved address is not public, and
    ``socket.gaierror`` when the name does not resolve (so the caller reports an ordinary DNS failure).
    """

    name = _strip_host(host)
    if not name:
        raise BlockedAddressError(host or "", "empty-host")
    literal = _parse_ip_literal(name)
    if literal is not None:
        if not is_public_ip(literal):
            raise BlockedAddressError(name, f"blocked-address:{literal}")
        return [str(literal)]
    if is_blocked_host_name(name):
        raise BlockedAddressError(name, "blocked-name")
    try:
        addresses = list((resolver or default_resolver)(name))
    except (OSError, UnicodeError) as exc:
        raise socket.gaierror(socket.EAI_NONAME, f"name resolution failed for {name}") from exc
    if not addresses:
        raise socket.gaierror(socket.EAI_NONAME, f"name resolution failed for {name}")
    for address in addresses:
        if not is_public_ip(address):
            raise BlockedAddressError(name, f"blocked-address:{address}")
    return addresses[: max(1, limit)]


_guarded_cache: dict[str, Any] = {}
_guarded_cache_lock = threading.Lock()


def _build_guarded_classes() -> dict[str, Any]:
    import requests
    from requests.adapters import HTTPAdapter
    from requests.utils import select_proxy
    from urllib3 import connectionpool
    from urllib3.exceptions import ConnectTimeoutError, NewConnectionError
    from urllib3.util import SKIP_HEADER

    class _PinnedConnectionMixin:
        """Dial a validated address instead of re-resolving the name (TLS name / Host header stay unchanged)."""

        def _new_conn(self):  # noqa: D401 - urllib3 hook
            if network_allows_private() or not hasattr(self, "_dns_host"):
                return super()._new_conn()  # type: ignore[misc]
            original = self._dns_host
            addresses = resolve_public_addresses(original)
            last_error: Exception | None = None
            for address in addresses:
                self._dns_host = address
                try:
                    return super()._new_conn()  # type: ignore[misc]
                except (NewConnectionError, ConnectTimeoutError) as exc:
                    last_error = exc
                finally:
                    self._dns_host = original
            assert last_error is not None
            raise last_error

    class _GuardedHTTPConnection(_PinnedConnectionMixin, connectionpool.HTTPConnection):
        pass

    class _GuardedHTTPSConnection(_PinnedConnectionMixin, connectionpool.HTTPSConnection):
        pass

    class _GuardedHTTPPool(connectionpool.HTTPConnectionPool):
        ConnectionCls = _GuardedHTTPConnection

    class _GuardedHTTPSPool(connectionpool.HTTPSConnectionPool):
        ConnectionCls = _GuardedHTTPSConnection

    class GuardedHTTPAdapter(HTTPAdapter):
        def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
            super().init_poolmanager(*args, **kwargs)
            self.poolmanager.pool_classes_by_scheme = {"http": _GuardedHTTPPool, "https": _GuardedHTTPSPool}

        def send(self, request: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: D401 - requests hook, runs per hop
            if not network_allows_private():
                proxied = bool(select_proxy(request.url, kwargs.get("proxies")))
                # Direct connections are validated at connect time (pinned); the name is only checked statically
                # here.  Through a proxy the proxy resolves the name, so resolve and check it now.
                ok, reason = check_url_allowed(
                    request.url,
                    False,
                    resolver=None if proxied else (lambda _host: []),
                    fail_closed_on_dns_error=False,
                )
                if not ok:
                    raise requests.exceptions.ConnectionError(
                        BlockedAddressError(request.url, reason), request=request
                    )
            gate = _request_gate.get()
            if gate is None:
                return super().send(request, *args, **kwargs)
            # R326: the gate decides before the hop is sent; requests re-enters here for every redirect.
            gate.before_hop(request)
            # R330: a gate may offer ``exchange(request, send)`` to choose how the hop is carried out (the maker reads
            # through the browser window the user verified).  Without it the request goes out as usual.
            exchange = getattr(gate, "exchange", None)
            direct = functools.partial(super().send, request, *args, **kwargs)
            response = direct() if exchange is None else exchange(request, direct)
            try:
                gate.after_hop(request, response)
            except BaseException:
                response.close()
                raise
            return response

    # URLSession ends a header value at the first character beyond Latin-1 (measured on a Mac); http.client raises there.  It matters for
    # the Referer: many sources write a mark or a Chinese word behind their address to tell it from another one of the same site.
    _APPLE_HEADER_VALUE = re.compile("[\\x00-\\xff]*")

    class GuardedSession(requests.Session):
        """requests.Session whose every hop obeys the active network policy."""

        def __init__(self) -> None:
            super().__init__()
            adapter = GuardedHTTPAdapter()
            self.mount("http://", adapter)
            self.mount("https://", adapter)
            self.headers["User-Agent"] = app_profiles.APP_DEFAULT_USER_AGENT  # not "python-requests/…"

        def prepare_request(self, request: Any) -> Any:
            """A source that sets User-Agent to "null" wants none sent (Legado HttpHelper; App BookSourceWebUserAgent.omitIfRequested)."""
            prepared = super().prepare_request(request)
            for name, value in list(prepared.headers.items()):
                if isinstance(value, str):
                    prepared.headers[name] = _APPLE_HEADER_VALUE.match(value).group()
            if prepared.headers.get("User-Agent") == "null":
                prepared.headers["User-Agent"] = SKIP_HEADER
            return prepared

        def get_redirect_target(self, resp: Any) -> str | None:
            """requests would join a relative `Location` with `urljoin`, which loses the empty segments of `https://proxy/https://site/…`."""
            target = super().get_redirect_target(resp)
            return app_profiles.join_url(resp.url, target) if target and not target.startswith("//") else target

    return {"GuardedSession": GuardedSession, "GuardedHTTPAdapter": GuardedHTTPAdapter}


def guarded_session_class() -> Any:
    """The (lazily built, so this module stays import-light) ``requests.Session`` subclass that enforces the policy."""

    with _guarded_cache_lock:
        if not _guarded_cache:
            _guarded_cache.update(_build_guarded_classes())
        return _guarded_cache["GuardedSession"]


def guarded_adapter_class() -> Any:
    guarded_session_class()
    return _guarded_cache["GuardedHTTPAdapter"]
