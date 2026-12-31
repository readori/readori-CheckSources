"""R330: the real WebView2 verification window (hidden).  Skipped where there is no pywebview / WebView2."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import verify_window  # noqa: E402


def test_no_resolver_rules_in_front_of_a_proxy(monkeypatch) -> None:
    assert verify_window.browser_arguments(False, True) == "" == verify_window.browser_arguments(True)
    assert "--host-resolver-rules" in verify_window.browser_arguments(False, False)
    monkeypatch.setattr(verify_window.urllib.request, "getproxies", lambda: {"http": "http://127.0.0.1:7890"})
    assert verify_window.system_proxy() is True


def settings(**found):
    """A reader of Windows internet settings that holds only ``found``."""
    return lambda _path, name: found.get(name)


def flags(byte: int) -> bytes:
    return bytes([0x46, 0, 0, 0, 1, 0, 0, 0, byte, 0, 0, 0])


@pytest.mark.parametrize("found, expected", [
    ({}, (False, False)),
    ({"DefaultConnectionSettings": flags(0x09)}, (False, True)),  # what a fresh Windows has: detect only
    ({"DefaultConnectionSettings": flags(0x0B)}, (True, True)),
    ({"DefaultConnectionSettings": flags(0x05)}, (True, False)),
    ({"AutoConfigURL": "http://pac.example.test/a.pac"}, (True, False)),
    ({"ProxyEnable": 1, "ProxyServer": "127.0.0.1:1"}, (True, False)),
    ({"ProxyEnable": 0, "ProxyServer": "127.0.0.1:1"}, (False, False)),
    ({"AutoDetect": 1}, (False, True)),
])
def test_what_the_windows_settings_say(found, expected) -> None:
    assert verify_window.proxy_settings(settings(**found)) == expected


def test_detection_alone_counts_only_when_wpad_is_there(monkeypatch) -> None:
    monkeypatch.setattr(verify_window.urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(verify_window, "proxy_settings", lambda: (False, True))
    monkeypatch.setattr(verify_window, "_wpad", {"found": None, "until": 0.0, "looking": False})
    release, asked = threading.Event(), []

    def look_up(host, *_args):
        asked.append(host)
        release.wait(5)
        raise OSError("no such name")

    monkeypatch.setattr(verify_window.socket, "getaddrinfo", look_up)
    before = time.monotonic()
    assert verify_window.system_proxy() is True and verify_window.system_proxy() is True  # not known yet
    assert time.monotonic() - before < 2  # and nobody waited for the look-up
    release.set()
    while verify_window._wpad["looking"]:
        time.sleep(0.01)
    assert verify_window.system_proxy() is False and asked == ["wpad"]  # remembered
    verify_window._wpad.update(found=True)
    assert verify_window.system_proxy() is True
    monkeypatch.setattr(verify_window, "proxy_settings", lambda: (True, False))
    verify_window._wpad.update(found=False)
    assert verify_window.system_proxy() is True


def test_private_address_patterns_do_not_catch_public_names() -> None:
    def matched(host: str) -> bool:
        return any(fnmatchcase(host, pattern.replace("[", "[[]")) for pattern in verify_window._PRIVATE_HOST_PATTERNS)

    for host in ("127.0.0.1", "10.0.0.12", "0.0.0.0", "192.168.1.254", "169.254.169.254", "172.16.0.1", "172.31.255.9",
                 "100.64.0.1", "100.127.3.3", "100.100.1.0", "localhost", "a.lan"):
        assert matched(host), host
    for host in ("10.example.com", "0.cn", "127.books.net", "192.168.novel.org", "172.20.example.com", "8.8.8.8",
                 "100.63.0.1", "100.128.0.1", "172.32.0.1", "172.15.0.1"):
        assert not matched(host), host


def test_a_fake_ip_answer_behind_a_proxy_is_not_a_private_address(monkeypatch) -> None:
    def resolves_to(address: str):
        return lambda host, *a, **k: [(2, 1, 6, "", (address, k.get("port") or 0))]

    for address, proxied, blocked in (("198.18.0.7", True, False), ("198.18.0.7", False, True),
                                      ("192.168.1.2", True, True)):
        monkeypatch.setattr(verify_window.socket, "getaddrinfo", resolves_to(address))
        verify_window._dns_cache.clear()
        assert verify_window.host_blocked("http://fake.example.com/", False, proxied) is blocked, (address, proxied)
    verify_window._dns_cache.clear()


def test_the_hidden_window_reads_pages_and_keeps_the_boundaries() -> None:
    if sys.platform != "win32":
        pytest.skip("Windows only")
    pytest.importorskip("webview")
    run = subprocess.run([sys.executable, "-B", str(HERE / "verify_window_probe.py")], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=170)
    lines = [line for line in run.stdout.splitlines() if line.startswith("{")]
    assert lines, run.stderr[-2000:]
    out = json.loads(lines[-1])
    assert "error" not in out, out["error"]
    expected_true = ("opened", "nothing_done_for_the_user", "user_verified", "script_cannot_leave_site",
                     "read_bytes_gbk", "no_cookie_returned", "too_large", "gzip_bytes", "too_large_unannounced", "profile_private",
                     "user_agent_is_browsers", "profile_removed", "websocket_allowed_when_private_is",
                     "websocket_blocked", "lookup_settles", "lookup_cached",
                     "process_failure_ends_the_window", "process_failure_is_said", "proxy_window_loads")
    assert [name for name in expected_true if out.get(name) is not True] == [], out
    assert out["read_status"] == 200 and out["not_found"] == 404
    assert out["post"] == "<p>POST|k=%C4%E3&v=1|XMLHttpRequest</p>"
    assert out["redirect"][0] == 302 and out["redirect"][1].endswith("/") and out["redirect"][2] == 1  # not followed
    assert out["cross_redirect"][0] == 302 and out["cross_redirect"][2] == 0  # the other site never heard of us
    assert out["wall_again"] == [503, True, 1]  # the wall is handed back, nothing is solved on the user's behalf
    assert out["user_close_is_told"] == [1, False]
    assert out["fragment"] == [200, "/#top", 200]
    assert out["owner_hooks"] == 1
    assert out["proxy_read"] == [200, None, True], out["proxy_read"]
    # the whole way: bridge, maker child and window on a walled GBK site with a POST search
    assert out["run_continue"] == {} and out["run"][0] == "pass" and out["run"][2] == 1, out["run"]
    assert out["run_no_cookie_anywhere"] is True and out["run_window_gone"] is True
