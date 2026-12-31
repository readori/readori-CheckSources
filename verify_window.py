"""R330: the browser window in which the user passes a site's verification by hand while a source is being made.

A plain WinForms window with its own WebView2 control, not a pywebview window: nothing is injected into the page,
there is no host object and no web message, so the page cannot reach this program.  Its profile is private
(cookies stay in memory) in a temporary folder that is removed with the window.

The window has two states.  While it is shown the user operates it; the tool does not click, type or submit
anything.  After the user chooses to continue it is hidden and reads pages for the maker: one document per read,
scripts off, no subresources, redirects handed back instead of followed, the browser's own identity and cookies.
The answer is taken at the DevTools protocol's response stage (``Fetch``), where the body is still the server's own
bytes: the document WebView2 would hand out after loading has already been converted to UTF-8.  Nothing is rendered
(the request is dropped once read), and the interception is off while the user has the window.
"""

from __future__ import annotations

import base64
import ctypes
import ipaddress
import json
import logging
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urldefrag, urlsplit

from validator import net_guard

PROFILE_PREFIX = "readori-verify-"
STALE_SECONDS = 3600
# WebSocket connections never reach ``WebResourceRequested``; they are stopped in the browser's own resolver, which
# also sees addresses written out.  It matches the written host only: a public name that resolves to a private address
# is caught for HTTP requests, not for WebSocket.  Behind a proxy these rules are left out: they would also apply to
# the proxy's own address (very often 127.0.0.1 or a LAN one) and nothing would load at all.
# An address range is written as "starts like this AND ends in a digit": a public name never ends in one, so
# ``10.example.com`` is not caught.
_PRIVATE_V4_PREFIXES = (
    "0.", "10.", "127.", "169.254.", "192.168.",
    *(f"172.{n}." for n in range(16, 20)), "172.2?.", "172.30.", "172.31.",
    *(f"100.{n}." for n in range(64, 70)), "100.7?.", "100.8?.", "100.9?.", "100.10?.", "100.11?.",
    *(f"100.{n}." for n in range(120, 128)),
)
_PRIVATE_HOST_PATTERNS = (
    "localhost", "*.localhost", "*.local", "*.internal", "*.lan",
    *(f"{prefix}*{digit}" for prefix in _PRIVATE_V4_PREFIXES for digit in range(10)),
    "[::1]", "[::]", "[fc*", "[fd*", "[fe8*", "[fe9*", "[fea*", "[feb*", "[::ffff:*",
)
_FAKE_IP_RANGE = ipaddress.ip_network("198.18.0.0/15")  # what a local proxy's "fake-ip" DNS hands out
_INTERNET_SETTINGS = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


def _registry_value(path: str, name: str) -> Any:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def proxy_settings(value: Callable[[str, str], Any] | None = None) -> tuple[bool, bool]:
    """``(a fixed proxy or a PAC address is set, automatic detection is on)`` in the Windows settings."""
    if value is None:
        if sys.platform != "win32":
            return False, False
        value = _registry_value
    flags = value(_INTERNET_SETTINGS + r"\Connections", "DefaultConnectionSettings")
    # byte 8: 2 = fixed proxy, 4 = PAC address, 8 = detect automatically
    bits = flags[8] if isinstance(flags, bytes) and len(flags) > 8 else 0
    fixed = bool(value(_INTERNET_SETTINGS, "AutoConfigURL")) or bool(
        value(_INTERNET_SETTINGS, "ProxyEnable") and value(_INTERNET_SETTINGS, "ProxyServer")) or bool(bits & 0x06)
    return fixed, bool(value(_INTERNET_SETTINGS, "AutoDetect")) or bool(bits & 0x08)


WPAD_SECONDS = 300
_wpad_lock = threading.Lock()
_wpad: dict[str, Any] = {"found": None, "until": 0.0, "looking": False}


def _look_up_wpad() -> None:
    found = False
    try:
        found = bool(socket.getaddrinfo("wpad", None))
    except (OSError, UnicodeError):
        pass
    finally:
        with _wpad_lock:
            _wpad.update(found=found, until=time.monotonic() + WPAD_SECONDS, looking=False)


def wpad_found() -> bool:
    """Whether automatic detection has anything to find.  Never waits: the look-up runs behind and is remembered;
    until the first answer is in, the answer is yes (a window that opens matters more)."""
    with _wpad_lock:
        if not _wpad["looking"] and time.monotonic() >= _wpad["until"]:
            _wpad["looking"] = True
            threading.Thread(target=_look_up_wpad, daemon=True).start()
        return _wpad["found"] is not False


def system_proxy() -> bool:
    """The browser will go through a proxy: a fixed one, a PAC address, or one that automatic detection (on by
    default in Windows) can actually find."""
    try:
        if urllib.request.getproxies():
            return True
    except OSError:
        pass
    fixed, detect = proxy_settings()
    return fixed or (detect and wpad_found())


def browser_arguments(allow_private: bool, proxied: bool = False) -> str:
    if allow_private or proxied:
        return ""
    rules = ", ".join(f"MAP {pattern} ~NOTFOUND" for pattern in _PRIVATE_HOST_PATTERNS)
    return f'--host-resolver-rules="{rules}"'


DNS_SECONDS = 30  # how long one host's answer (private or not) is reused
TITLE = "完成验证后，回到主界面点「继续生成」"
DROPPED_RESPONSE_HEADERS = ("set-cookie", "set-cookie2", "content-encoding", "content-length", "transfer-encoding")
log = logging.getLogger("readori.verify")


def same_site(url: str, site: str, suffix: str) -> bool:
    """``url`` belongs to the site being made: its host and port, or (with ``suffix``, the registrable domain) a
    sibling host name of it."""
    try:
        target, home = urlsplit(url), urlsplit(site)
        host = (target.hostname or "").lower()
        if not host:
            return False
        if suffix:
            return host == suffix or host.endswith("." + suffix)
        return host == (home.hostname or "").lower() and target.port == home.port
    except ValueError:
        return False


def navigation_allowed(url: str, site: str, suffix: str, user_initiated: bool) -> bool:
    """Top level navigation in the verification window: the site itself, or an https page the user went to (a
    verification or sign-in step).  A redirect or script cannot take the window elsewhere."""
    if url == "about:blank":
        return True
    scheme = url.split(":", 1)[0].lower()
    if scheme not in ("http", "https"):
        return False
    return same_site(url, site, suffix) or (scheme == "https" and user_initiated)


_dns_cache: dict[str, tuple[float, bool]] = {}
_dns_lock = threading.Lock()


def _as_http(url: str) -> str:
    scheme = url.split(":", 1)[0].lower()
    return "http" + url[2:] if scheme in ("ws", "wss") else url


def blocked_without_lookup(url: str, allow_private: bool) -> bool | None:
    """What can be said at once, on the window's thread: ``None`` when only a DNS lookup can tell."""
    target = _as_http(url)
    if allow_private or target.split(":", 1)[0].lower() not in ("http", "https"):
        return False
    if not net_guard.check_url_allowed(target, False, resolver=lambda _host: [], fail_closed_on_dns_error=False)[0]:
        return True  # an address or a local name written out
    with _dns_lock:
        known = _dns_cache.get(urlsplit(target).hostname or "")
    return known[1] if known and known[0] > time.monotonic() else None


def _only_fake_addresses(host: str) -> bool:
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, None)}
        return bool(found) and all(ipaddress.ip_address(address) in _FAKE_IP_RANGE for address in found)
    except (OSError, ValueError):
        return False


def host_blocked(url: str, allow_private: bool, proxied: bool = False) -> bool:
    """Private and local addresses are refused inside the window as everywhere else.  May look the name up."""
    quick = blocked_without_lookup(url, allow_private)
    if quick is not None:
        return quick
    target = _as_http(url)
    blocked = not net_guard.check_url_allowed(target, False, fail_closed_on_dns_error=False)[0]
    host = urlsplit(target).hostname or ""
    if blocked and proxied and _only_fake_addresses(host):
        blocked = False  # the proxy resolves the real address; the local answer is a placeholder
    with _dns_lock:
        _dns_cache[host] = (time.monotonic() + DNS_SECONDS, blocked)
    return blocked


def response_headers(pairs: Any) -> dict[str, str]:
    """What goes back to the maker: everything but the cookies and what no longer describes the decoded body."""
    out: dict[str, str] = {}
    for name, value in pairs:
        if str(name).lower() not in DROPPED_RESPONSE_HEADERS:
            out[str(name)] = str(value)
    return out


def process_alive(pid: int) -> bool:
    if sys.platform != "win32":
        return True  # nothing is swept where this window does not run
    # not ``os.kill(pid, 0)``: on Windows that ends the process
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return kernel.GetLastError() == 5  # access denied: there is such a process
    try:
        return kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102  # still running
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def sweep_profiles(folder: Path | None = None) -> None:
    """Profiles an earlier session could not remove.  A folder carries its owner's process id; one whose owner is
    running is left alone, however old."""
    try:
        for path in (folder or Path(tempfile.gettempdir())).glob(PROFILE_PREFIX + "*"):
            owner = path.name[len(PROFILE_PREFIX):].partition("-")
            if owner[1] and owner[0].isdigit():
                stale = not process_alive(int(owner[0]))
            else:
                stale = time.time() - path.stat().st_mtime > STALE_SECONDS
            if stale:
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


class VerifyWindow:
    """One window for one making run.  Every public method may be called from any thread."""

    def __init__(self, owner: Callable[[], Any], *, hidden: bool = False) -> None:
        self._owner = owner  # the main window's form: its thread runs this window too
        self._hidden = hidden
        self._form: Any = None
        self._view: Any = None
        self._core: Any = None
        self._profile: Path | None = None
        self._pending: list[Callable[[], None]] = []
        self._mode = "idle"  # idle | verify | fetch
        self._spec: dict[str, Any] = {}
        self._read: dict[str, Any] | None = None
        self._on_closed: Callable[[], None] | None = None
        self._lock = threading.Lock()
        self.refused: list[str] = []  # navigations the window did not allow (self test)
        self._cancelled: set[str] = set()
        self.remover: threading.Thread | None = None
        self._events: Any = None
        self._allow_private = False  # of the run this window belongs to; decides the engine's arguments
        self.owner_hooks = 0  # the main window's FormClosed is subscribed once, not per window
        self.failure = ""  # why the window ended without the user closing it
        self.extra_arguments = ""  # engine arguments added by the self test
        self._proxied = False
        sweep_profiles()
        system_proxy()  # starts the automatic-detection look-up well before a window is wanted

    # -- public ----------------------------------------------------------------------------------
    def available(self) -> bool:
        return self._owner() is not None

    @property
    def is_open(self) -> bool:
        return self._form is not None

    def show(self, spec: dict[str, Any], on_closed: Callable[[], None]) -> None:
        """Show the window on the blocked request.  The user takes it from there."""
        self._allow_private = bool(spec.get("allowPrivate"))
        self.failure = ""
        def act() -> None:
            self._finish_read({"error": "已停止"})
            self._mode, self._spec, self._on_closed = "verify", dict(spec), on_closed
            self._core.Settings.IsScriptEnabled = True
            self._core.Settings.AreDefaultScriptDialogsEnabled = True

            def go(_result: Any) -> None:  # only once nothing intercepts the user's browsing
                if self._mode == "verify":
                    self._navigate(spec)
                    if not self._hidden:
                        self._form.Show()
                        self._form.Activate()

            self._devtools("Fetch.disable", {}, go)

        self._ui(lambda: self._ready(act))

    def hide(self) -> None:
        def act() -> None:
            self._mode = "idle"
            self._form.Hide()
            self._core.Stop()
            self._core.Navigate("about:blank")

        self._ui(lambda: self._ready(act))

    def fetch(self, spec: dict[str, Any], done: Callable[[dict[str, Any]], None]) -> None:
        """Read one document; ``done`` gets ``{status, headers, body}`` (body in base64) or ``{error}``, once."""
        def fail() -> None:
            done({"error": "验证窗口已关闭"})

        spec = {**spec, "url": urldefrag(str(spec.get("url")))[0]}  # a fragment is never sent to the server

        def act() -> None:
            self._finish_read({"error": "被新的读取替换"})
            self._core.Stop()
            self._mode, self._spec = "fetch", {**self._spec, **spec}
            self._core.Settings.IsScriptEnabled = False
            self._core.Settings.AreDefaultScriptDialogsEnabled = False
            read = {"done": done, "nav": None, "uri": "", "seen": False,
                    "max": int(spec.get("maxBytes") or 0) or 3 * 1024 * 1024}
            self._read = read
            timer = threading.Timer(float(spec.get("timeout") or 20),
                                    lambda: self._ui(lambda: self._finish_read({"error": "连接超时"}, read)))
            timer.daemon = True
            read["timer"] = timer
            timer.start()

            def go(result: Any) -> None:
                if self._read is not read:
                    return
                if result is None:
                    self._finish_read({"error": "浏览器窗口不支持读取页面"}, read)
                else:
                    self._navigate(spec)

            self._devtools("Network.setCacheDisabled", {"cacheDisabled": True}, lambda _result: self._devtools(
                "Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Response"}]}, go))

        def run() -> None:
            if self._form is None:
                fail()
            else:
                self._ready(act)

        if not self._ui(run):
            fail()

    def close(self) -> None:
        self._ui(self._dispose)

    def wait_removed(self, seconds: float = 6.0) -> None:
        """Before the process ends: give the removal of the profile folder its time."""
        if self.remover is not None:
            self.remover.join(seconds)

    # -- window thread ---------------------------------------------------------------------------
    def _ui(self, action: Callable[[], None]) -> bool:
        owner = self._owner()
        if owner is None:
            return False

        def guarded() -> None:
            try:
                action()
            except Exception:  # noqa: BLE001 - an exception must not reach the message loop
                log.exception("verification window")

        try:
            from System import Action

            if owner.IsDisposed or not owner.IsHandleCreated:
                return False
            if owner.InvokeRequired:
                owner.BeginInvoke(Action(guarded))
            else:
                guarded()
            return True
        except Exception:  # noqa: BLE001 - the main window is going away
            log.exception("verification window")
            return False

    def _ready(self, action: Callable[[], None]) -> None:
        """Run ``action`` once the engine exists, creating the window first when needed."""
        if self._core is not None:
            action()
            return
        self._pending.append(action)
        if self._form is None:
            self._create()

    def _create(self) -> None:
        from Microsoft.Web.WebView2.WinForms import CoreWebView2CreationProperties, WebView2
        from System.Drawing import Point, Size
        from System.Windows.Forms import DockStyle, Form, FormStartPosition

        self._profile = Path(tempfile.mkdtemp(prefix=f"{PROFILE_PREFIX}{os.getpid()}-"))
        form = Form()
        form.Text = TITLE
        form.Size = Size(980, 760)
        if self._hidden:
            form.StartPosition = FormStartPosition.Manual
            form.Location = Point(-32000, -32000)
            form.ShowInTaskbar = False
        else:
            form.StartPosition = FormStartPosition.CenterScreen
        view = WebView2()
        properties = CoreWebView2CreationProperties()
        properties.UserDataFolder = str(self._profile)
        properties.IsInPrivateModeEnabled = True
        self._proxied = system_proxy()
        properties.AdditionalBrowserArguments = " ".join(filter(None, (
            browser_arguments(self._allow_private, self._proxied), self.extra_arguments)))
        view.CreationProperties = properties
        view.Dock = DockStyle.Fill
        form.Controls.Add(view)
        form.FormClosing += self._on_form_closing
        view.CoreWebView2InitializationCompleted += self._on_engine
        self._form, self._view = form, view
        if not self.owner_hooks:  # never outlives the main window
            self._owner().FormClosed += lambda _sender, _args: self._dispose()
            self.owner_hooks += 1
        _handles = (form.Handle, view.Handle)  # the engine needs them, and a hidden window has none by itself
        view.EnsureCoreWebView2Async(None)

    def _on_engine(self, _sender: Any, args: Any) -> None:
        try:
            if not args.IsSuccess:
                log.warning("verification window: engine failed %s", args.InitializationException)
                self.failure = "验证窗口打不开（浏览器组件没有启动），本次生成已结束"
                callback = self._on_closed
                self._dispose()
                if callback:
                    callback()
                return
            from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext

            core = self._view.CoreWebView2
            settings = core.Settings
            settings.AreDevToolsEnabled = False
            settings.AreHostObjectsAllowed = False
            settings.IsWebMessageEnabled = False
            settings.IsGeneralAutofillEnabled = False
            settings.IsPasswordAutosaveEnabled = False
            core.NavigationStarting += self._on_navigation
            core.NavigationCompleted += self._on_completed
            core.NewWindowRequested += self._on_new_window
            core.DownloadStarting += self._on_download
            core.PermissionRequested += self._on_permission
            core.BasicAuthenticationRequested += self._on_authentication
            core.SourceChanged += self._on_source
            core.ProcessFailed += self._on_process_failed
            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All)
            core.WebResourceRequested += self._on_request
            self._events = core.GetDevToolsProtocolEventReceiver("Fetch.requestPaused")
            self._events.DevToolsProtocolEventReceived += self._on_paused
            self._core = core
            pending, self._pending = self._pending, []
            for action in pending:
                action()
        except Exception:  # noqa: BLE001
            log.exception("verification window setup")

    def _navigate(self, spec: dict[str, Any]) -> None:
        from System import Array, Byte
        from System.IO import MemoryStream

        method = str(spec.get("method") or "GET").upper()
        body = base64.b64decode(str(spec.get("body") or ""))
        stream = MemoryStream(Array[Byte](body)) if method == "POST" else None
        headers = "".join(f"{name}: {value}\r\n" for name, value in (spec.get("headers") or {}).items()
                          if "\r" not in f"{name}{value}" and "\n" not in f"{name}{value}")
        request = self._core.Environment.CreateWebResourceRequest(str(spec.get("url")), method, stream, headers)
        self._core.NavigateWithWebResourceRequest(request)

    # -- rules ------------------------------------------------------------------------------------
    def _on_navigation(self, _sender: Any, args: Any) -> None:
        url = urldefrag(str(args.Uri))[0]
        read = self._read
        if url == "about:blank":
            return
        if self._mode == "fetch":
            if read is not None and read["nav"] is None and not args.IsRedirected:
                read["nav"], read["uri"] = args.NavigationId, url
                return
            args.Cancel = True
            if read is not None and args.NavigationId == read["nav"] and args.IsRedirected:
                # not followed here: the maker judges the new address like every other hop
                self._finish_read({"status": 302, "headers": {"Location": url}, "body": ""}, read)
            return
        if self._mode != "verify" or not navigation_allowed(
                url, str(self._spec.get("site") or ""), str(self._spec.get("siteSuffix") or ""),
                bool(args.IsUserInitiated)) or blocked_without_lookup(url, bool(self._spec.get("allowPrivate"))):
            args.Cancel = True
            self.refused.append(url[:200])
            self._cancelled.add(url)
        else:
            self._cancelled.discard(url)

    def _on_request(self, _sender: Any, args: Any) -> None:
        url = urldefrag(str(args.Request.Uri))[0]
        allow_private = bool(self._spec.get("allowPrivate"))
        address = blocked_without_lookup(url, allow_private)
        if self._mode == "fetch":
            blocked = self._read is None or url != self._read["uri"]
        elif self._mode == "idle":
            blocked = url != "about:blank"
        else:
            # cancelling a navigation does not always keep its request from leaving: refuse that as well
            blocked = url in self._cancelled
        if blocked or address:
            self._refuse_request(args)
        elif address is None:
            self._look_up_then_decide(url, allow_private, args)

    def _refuse_request(self, args: Any) -> None:
        args.Response = self._core.Environment.CreateWebResourceResponse(None, 403, "Blocked", "")

    def _look_up_then_decide(self, url: str, allow_private: bool, args: Any) -> None:
        """The request waits; the window does not."""
        deferral = args.GetDeferral()
        core = self._core

        def decide(blocked: bool) -> None:
            try:
                if blocked and self._core is core:
                    self._refuse_request(args)
            finally:
                deferral.Complete()  # or the request (and with it the page) hangs for good

        def look_up() -> None:
            blocked = True
            try:
                blocked = host_blocked(url, allow_private, self._proxied)
            finally:
                self._ui(lambda: decide(blocked))

        threading.Thread(target=look_up, daemon=True).start()

    def _on_process_failed(self, _sender: Any, args: Any) -> None:
        from Microsoft.Web.WebView2.Core import CoreWebView2ProcessFailedKind as Kind

        kind = args.ProcessFailedKind
        if kind == Kind.BrowserProcessExited:
            self.failure = "验证窗口的浏览器进程意外退出，本次生成已结束"
            callback = self._on_closed  # nothing is left to read through: the run ends
            self._ui_later(lambda: (self._dispose(), callback and callback()))
        elif kind in (Kind.RenderProcessExited, Kind.FrameRenderProcessExited):
            self._finish_read({"error": "浏览器页面进程意外退出"})

    def _ui_later(self, action: Callable[[], None]) -> None:
        """After the running event handler has returned (a control is not disposed from inside its own event)."""
        from System import Action

        owner = self._owner()
        if owner is not None and owner.IsHandleCreated and not owner.IsDisposed:
            owner.BeginInvoke(Action(action))

    def _devtools(self, method: str, params: dict[str, Any], then: Callable[[Any], None] | None = None) -> None:
        """One DevTools protocol call on the window thread; ``then`` gets the result, ``None`` when it failed."""
        from System import Action, String
        from System.Threading.Tasks import Task, TaskScheduler

        def done(task: Any) -> None:
            if then is None or self._core is None:
                return
            try:
                then(None if task.IsFaulted else json.loads(str(task.Result) or "{}"))
            except Exception:  # noqa: BLE001
                log.exception("verification window: %s", method)

        self._core.CallDevToolsProtocolMethodAsync(method, json.dumps(params)).ContinueWith(
            Action[Task[String]](done), TaskScheduler.FromCurrentSynchronizationContext())

    def _on_paused(self, _sender: Any, args: Any) -> None:
        try:
            paused = json.loads(str(args.ParameterObjectAsJson))
            request_id = paused["requestId"]
            read = self._read
            if (self._mode != "fetch" or read is None or read["seen"]
                    or urldefrag(str(paused.get("request", {}).get("url") or ""))[0] != read["uri"]):
                self._drop(request_id) if self._mode == "fetch" else self._devtools(
                    "Fetch.continueRequest", {"requestId": request_id})
                return
            read["seen"] = True
            status = int(paused.get("responseStatusCode") or 0)
            pairs = [(item.get("name"), item.get("value")) for item in paused.get("responseHeaders") or []]
            lowered = {str(name).lower(): str(value) for name, value in pairs}
            headers = response_headers(pairs)
            if not status:
                self._finish_read({"error": f"读取失败（{paused.get('responseErrorReason') or '没有响应'}）"}, read)
                self._drop(request_id)
            elif 300 <= status < 400 and "location" in lowered:
                # not followed here: the maker judges the new address like every other hop
                self._finish_read({"status": status, "headers": headers, "body": ""}, read)
                self._drop(request_id)
            elif lowered.get("content-length", "").strip().isdigit() and int(lowered["content-length"]) > read["max"]:
                self._finish_read({"tooLarge": True}, read)
                self._drop(request_id)
            else:
                self._read_body(request_id, read, status, headers)
        except Exception:  # noqa: BLE001
            log.exception("verification window: reading a page")
            self._finish_read({"error": "页面内容读不出来"})

    def _drop(self, request_id: str) -> None:
        self._devtools("Fetch.failRequest", {"requestId": request_id, "errorReason": "Aborted"})

    def _read_body(self, request_id: str, read: dict[str, Any], status: int, headers: dict[str, str]) -> None:
        """The body in pieces, so an endless one stops at the size cap."""
        chunks: list[bytes] = []

        def fail() -> None:
            self._finish_read({"error": "页面内容读不出来"}, read)
            self._drop(request_id)

        def opened(result: Any) -> None:
            if not result or "stream" not in result:
                fail()
                return
            handle = result["stream"]

            def finish(answer: dict[str, Any]) -> None:
                self._finish_read(answer, read)
                self._devtools("IO.close", {"handle": handle})
                self._drop(request_id)

            def piece(part: Any) -> None:
                if self._read is not read:
                    return
                if part is None:
                    fail()
                    return
                data = str(part.get("data") or "")
                chunks.append(base64.b64decode(data) if part.get("base64Encoded") else data.encode("utf-8"))
                if sum(map(len, chunks)) > read["max"]:
                    finish({"tooLarge": True})
                elif part.get("eof"):
                    finish({"status": status, "headers": headers,
                            "body": base64.b64encode(b"".join(chunks)).decode("ascii")})
                else:
                    self._devtools("IO.read", {"handle": handle, "size": 65536}, piece)

            self._devtools("IO.read", {"handle": handle, "size": 65536}, piece)

        self._devtools("Fetch.takeResponseBodyAsStream", {"requestId": request_id}, opened)

    def _on_completed(self, _sender: Any, args: Any) -> None:
        read = self._read
        if (self._mode == "fetch" and read is not None and args.NavigationId == read["nav"] and not args.IsSuccess
                and not read["seen"]):
            self._finish_read({"error": f"读取失败（{args.WebErrorStatus}）"}, read)

    def _finish_read(self, answer: dict[str, Any], read: dict[str, Any] | None = None) -> None:
        with self._lock:
            current = self._read
            if current is None or (read is not None and read is not current):
                return
            self._read = None
        if current.get("timer") is not None:
            current["timer"].cancel()
        current["done"](answer)

    def _on_new_window(self, _sender: Any, args: Any) -> None:
        args.Handled = True
        self.refused.append(str(args.Uri)[:200])

    def _on_download(self, _sender: Any, args: Any) -> None:
        args.Cancel = True
        self._finish_read({"error": "这个地址是一个下载文件，没有读取"})

    def _on_permission(self, _sender: Any, args: Any) -> None:
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState

        args.State = CoreWebView2PermissionState.Deny

    def _on_authentication(self, _sender: Any, args: Any) -> None:
        args.Cancel = True

    def _on_source(self, _sender: Any, _args: Any) -> None:
        # the address the user is really on, in a place the page cannot write
        host = urlsplit(str(self._core.Source)).hostname or ""
        self._form.Text = f"{host} —— {TITLE}" if host else TITLE

    # -- closing ----------------------------------------------------------------------------------
    def _on_form_closing(self, _sender: Any, args: Any) -> None:
        if self._form is None:  # closed by ``_dispose``
            return
        from System.Windows.Forms import CloseReason

        by_user = args.CloseReason == CloseReason.UserClosing
        callback = self._on_closed if by_user and self._mode == "verify" else None
        self._forget()
        if callback:
            callback()

    def _dispose(self) -> None:
        form = self._form
        if form is None:
            return
        self._forget()
        form.Close()
        form.Dispose()

    def _forget(self) -> None:
        """Drop the window: its cookies go with it (private profile), then the folder."""
        core, view, profile = self._core, self._view, self._profile
        self._finish_read({"error": "验证窗口已关闭"})
        self._form = self._view = self._core = self._profile = None
        self._mode, self._spec, self._pending, self._on_closed = "idle", {}, [], None
        for step in (lambda: core.CookieManager.DeleteAllCookies() if core is not None else None,
                     lambda: view.Dispose() if view is not None else None):
            try:  # a browser process that has died refuses the first; the second still has to happen
                step()
            except Exception:  # noqa: BLE001
                log.exception("verification window: closing")
        if profile is not None:
            remover = threading.Thread(target=remove_folder, args=(profile,), daemon=True)
            remover.start()
            self.remover = remover


def remove_folder(path: Path, seconds: float = 15.0) -> None:
    """The browser process lets go of its folder a moment after the control is gone."""
    end = time.monotonic() + seconds
    while path.exists() and time.monotonic() < end:
        shutil.rmtree(path, ignore_errors=True)
        time.sleep(0.2)
