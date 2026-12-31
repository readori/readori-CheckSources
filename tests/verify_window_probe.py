"""R330: the real verification window, hidden, against local fixture sites.  Run by ``test_verify_window.py`` as its
own process (WebView2 needs a main thread and a message loop).  Prints one JSON line; nothing is ever on screen."""

from __future__ import annotations

import base64
import gzip
import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.environ["READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK"] = "1"

import maker_fixture_site as fixture_site  # noqa: E402
import app_window  # noqa: E402
import verify_window  # noqa: E402
from ui_bridge import Bridge  # noqa: E402

out: dict = {}


def wait(condition, seconds: float = 20.0) -> bool:
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def _is_utf8(raw: bytes) -> bool:
    try:
        raw.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def second_window(out: dict, browser, spec: dict, main_window) -> None:
    """A second window of the same object, WebSocket to a local address, and a browser process that dies."""
    import socket

    from System import Func, Object

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(5)
    hits: list[bytes] = []

    def accept() -> None:
        while True:
            try:
                connection, _address = server.accept()
            except OSError:
                return
            hits.append(connection.recv(200))
            connection.close()

    threading.Thread(target=accept, daemon=True).start()
    port = server.getsockname()[1]

    def socket_from_the_window(allow_private: bool) -> int:
        before = len(hits)
        browser.show({**spec, "url": "about:blank", "allowPrivate": allow_private}, lambda: closed.append(True))
        wait(lambda: browser._core is not None)
        browser.hide()
        time.sleep(0.7)
        main_window.native.Invoke(Func[Object](lambda: browser._core.ExecuteScriptAsync(
            f"new WebSocket('ws://127.0.0.1:{port}/a'); new WebSocket('ws://localhost:{port}/b')") and None))
        time.sleep(2.0)
        return len(hits) - before

    closed: list[bool] = []
    out["websocket_allowed_when_private_is"] = socket_from_the_window(True) > 0
    out["owner_hooks"] = browser.owner_hooks
    browser.close()
    wait(lambda: not browser.is_open)
    out["websocket_blocked"] = socket_from_the_window(False) == 0
    # a host that only a lookup can judge: the request waits for it off the window's thread, then is let go
    browser.show({**spec, "url": "about:blank", "allowPrivate": False}, lambda: closed.append(True))
    time.sleep(1.0)
    answer: list[str] = []

    def title() -> str:
        answer.clear()
        main_window.native.Invoke(Func[Object](lambda: answer.append(str(browser._core.DocumentTitle))))
        return answer[0]

    main_window.native.Invoke(Func[Object](lambda: browser._core.ExecuteScriptAsync(
        "fetch('http://lookup.example.test/x', {mode: 'no-cors'}).finally(() => { document.title = 'settled'; })")
        and None))
    out["lookup_settles"] = wait(lambda: title() == "settled", 25)
    out["lookup_cached"] = "lookup.example.test" in verify_window._dns_cache
    # the browser process of this window (ours) dies: the window goes and the run is told
    pid: list[int] = []
    main_window.native.Invoke(Func[Object](lambda: pid.append(int(browser._core.BrowserProcessId))))
    os.kill(pid[0], 9)
    out["process_failure_ends_the_window"] = wait(lambda: closed == [True] and not browser.is_open, 20)
    out["process_failure_is_said"] = "意外退出" in browser.failure
    browser.wait_removed(15)
    server.close()


def through_a_proxy(out: dict, main_window) -> None:
    """A proxy on 127.0.0.1 (the usual local proxy tools) while private addresses are blocked: the window must still
    load and read.  The system proxy is stood in for by the engine's own switch."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    asked: list[str] = []

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            body = b"<html><head><title>via proxy</title></head><body>through the proxy</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_CONNECT(self) -> None:
            self.send_error(502)

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = verify_window.system_proxy
    verify_window.system_proxy = lambda: True
    browser = verify_window.VerifyWindow(lambda: main_window.native, hidden=True)
    browser.extra_arguments = f'--proxy-server="http://127.0.0.1:{server.server_address[1]}"'
    site = "http://reader.example.com/"
    try:
        browser.show({"url": site, "method": "GET", "headers": {}, "body": "", "site": site, "siteSuffix": "",
                      "allowPrivate": False}, lambda: None)
        out["proxy_window_loads"] = wait(lambda: site in asked)
        time.sleep(0.7)
        browser.hide()
        got: list[dict] = []
        browser.fetch({"url": site + "page", "method": "GET", "headers": {}, "body": "", "timeout": 20}, got.append)
        wait(lambda: bool(got), 25)
        answer = got[0] if got else {"error": "no answer"}
        out["proxy_read"] = [answer.get("status"), answer.get("error"),
                             b"through the proxy" in base64.b64decode(answer.get("body") or "")]
    finally:
        browser.close()
        browser.wait_removed(15)
        verify_window.system_proxy = real
        server.shutdown()


def whole_run(out: dict, main_window) -> None:
    """The bridge, the child process and the real window together: a GBK site with a POST search behind the wall."""
    import tempfile

    guard = fixture_site.Guard("div")
    base, stop, log = fixture_site.serve(guard)
    scratch = tempfile.TemporaryDirectory()
    bridge = Bridge(child_command=lambda: [sys.executable, "-B", str(ROOT / "source_validator_cli.py")], app_dir=ROOT,
                    settings_path=Path(scratch.name) / "s.json", maker_available=lambda: True)
    bridge.browser = browser = verify_window.VerifyWindow(lambda: main_window.native, hidden=True)
    events: list = []

    def until(condition, seconds: float = 60.0):
        def found():
            events.extend(bridge.poll())
            return next((e for e in events if condition(e)), None)

        wait(lambda: found() is not None, seconds)
        return found()

    try:
        bridge.rpc_send(1, "make", {"url": base + "/", "interval": 0, "maxRequests": 60})
        until(lambda e: e.get("message", {}).get("event", {}).get("kind") == "make.verify")
        bridge.verify_open()
        wait(lambda: browser._core is not None and len(log) >= 2)
        time.sleep(1.0)
        from System import Func, Object

        main_window.native.Invoke(Func[Object](
            lambda: browser._core.ExecuteScriptAsync("document.getElementById('go').click()") and None))
        wait(lambda: guard.verified == 1)
        time.sleep(1.0)
        out["run_continue"] = bridge.verify_continue()
        done = until(lambda e: "done" in e.get("message", {}), 90)
        result = done["message"]["done"] if done else {}
        out["run"] = [result.get("status"), result.get("message"), guard.verified]
        text = json.dumps([result, events], ensure_ascii=False, default=repr)
        out["run_no_cookie_anywhere"] = not any(secret in text for secret in guard.secrets)
        out["run_window_gone"] = wait(lambda: not browser.is_open, 10)
    finally:
        bridge.shutdown()
        browser.wait_removed(15)
        stop()
        scratch.cleanup()


def main() -> None:
    verify_window.system_proxy = lambda: False
    webview = app_window.load_webview()
    other_base, stop_other, other_log = fixture_site.serve(lambda *a: fixture_site.html("<p>other</p>"))
    other_base = other_base.replace("127.0.0.1", "localhost")  # another site as far as the window is concerned
    guard = fixture_site.Guard("div")

    def route(method, path, query, body, headers):
        if path == "/__away":
            return fixture_site.redirect(other_base + "/stolen")
        if path == "/__moved":
            return fixture_site.redirect("/", 302)
        if path == "/__gzip":
            return (
                200, "text/html; charset=gbk", gzip.compress(("长" * (4000 if query else 3)).encode("gbk")),
                {"Content-Encoding": "gzip", "X-Fixture-No-Length": "1"} if query else {"Content-Encoding": "gzip"})
        if path == "/__hash":
            return fixture_site.redirect("/#top")
        if path == "/__big":
            return fixture_site.html("x" * 5000)
        if path == "/__echo":
            return fixture_site.html(f"<p>{method}|{body.decode('latin-1')}|{headers.get('X-Requested-With')}</p>")
        return guard(method, path, query, body, headers)

    route.wants_headers = True
    base, stop, log = fixture_site.serve(route)
    site = base + "/"
    main_window = webview.create_window("probe", html="<p>probe</p>", hidden=True, x=-32000, y=-32000)
    browser = verify_window.VerifyWindow(lambda: main_window.native, hidden=True)
    closed: list[bool] = []

    def read(path: str, method: str = "GET", body: bytes = b"", headers=None, **extra) -> dict:
        got: list[dict] = []
        browser.fetch({"url": base + path, "method": method, "body": base64.b64encode(body).decode(),
                       "headers": headers or {}, "timeout": 20, **extra}, got.append)
        wait(lambda: bool(got), 25)
        answer = got[0] if got else {"error": "no answer"}
        if "body" in answer:
            answer["body"] = base64.b64decode(answer["body"])
        return answer

    def script(text: str) -> None:
        from System import Func, Object

        main_window.native.Invoke(Func[Object](lambda: browser._core.ExecuteScriptAsync(text) and None))

    def current() -> str:
        from System import Func, Object

        got: list[str] = []
        main_window.native.Invoke(Func[Object](lambda: got.append(str(browser._core.Source))))
        return got[0]

    def work() -> None:
        try:
            spec = {"url": site, "method": "GET", "headers": {}, "body": "", "site": site, "siteSuffix": "",
                    "allowPrivate": True}
            main_window.events.loaded.wait(20)
            browser.show(spec, lambda: closed.append(True))
            out["opened"] = wait(lambda: browser.is_open and bool(log))
            wait(lambda: browser._core is not None)
            time.sleep(1.0)
            out["nothing_done_for_the_user"] = guard.verified == 0
            # the test plays the user: a click on the link
            script("document.getElementById('go').click()")
            out["user_verified"] = wait(lambda: guard.verified == 1) and wait(lambda: len(log) >= 3)
            time.sleep(0.5)
            script("location.href = '" + other_base + "/leave'")
            time.sleep(0.7)
            script("window.open('" + other_base + "/popup')")
            time.sleep(0.5)
            out["script_cannot_leave_site"] = not other_log and current().startswith(base)
            script("window.__host = typeof window.pywebview + '|' + typeof (window.chrome.webview || {}).hostObjects")
            browser.hide()  # the maker reads at once after the user continues: no pause here either

            page = read("/")
            out["read_status"] = page.get("status")
            raw = page.get("body", b"")  # the server's own GBK bytes, not a re-encoded document
            out["read_bytes_gbk"] = b'charset="gbk"' in raw and not _is_utf8(raw) and bool(raw.decode("gbk"))
            out["no_cookie_returned"] = not any("cookie" in k.lower() for k in page.get("headers", {}))
            out["content_type"] = page.get("headers", {}).get("Content-Type", "")
            posted = read("/__echo", "POST", b"k=%C4%E3&v=1",
                          {"Content-Type": "application/x-www-form-urlencoded", "X-Requested-With": "XMLHttpRequest"})
            out["post"] = posted.get("body", b"").decode("latin-1")
            missing = read("/no/such/page")
            out["not_found"] = missing.get("status")
            # an address with a fragment (a redirect may carry one) is the same request, not a blocked one
            out["fragment"] = [read("/#part").get("status"), read("/__hash").get("headers", {}).get("Location"),
                               read("/#top").get("status")]
            before = len(log)
            moved = read("/__moved")
            out["redirect"] = [moved.get("status"), moved.get("headers", {}).get("Location"), len(log) - before]
            away = read("/__away")
            time.sleep(0.5)
            out["cross_redirect"] = [away.get("status"), away.get("headers", {}).get("Location"), len(other_log)]
            out["too_large"] = bool(read("/__big", maxBytes=1000).get("tooLarge"))
            out["gzip_bytes"] = read("/__gzip").get("body") == ("长" * 3).encode("gbk")
            out["too_large_unannounced"] = bool(read("/__gzip?big", maxBytes=1000).get("tooLarge"))
            guard.passes.clear()
            again = read("/")
            out["wall_again"] = [again.get("status"), "_cf_chl_opt" in again.get("body", b"").decode("utf-8", "replace"),
                                 guard.verified]
            profile = browser._profile
            from System import Func, Object

            private: list[bool] = []
            main_window.native.Invoke(Func[Object](
                lambda: private.append(bool(browser._core.Profile.IsInPrivateModeEnabled))))
            out["profile_private"] = private == [True]
            out["user_agent_is_browsers"] = all("Edg" in e["ua"] or "Chrome" in e["ua"] for e in log)

            # the user closes the window while verifying
            browser.show(spec, lambda: closed.append(True))
            time.sleep(1.0)
            def user_close() -> None:
                browser._form.Close()  # hidden window: stands for the close button

            main_window.native.Invoke(Func[Object](user_close))
            out["user_close_is_told"] = [len(closed), browser.is_open]
            browser.wait_removed(15)
            out["profile_removed"] = not profile.exists()
            browser.close()
            second_window(out, browser, spec, main_window)
            through_a_proxy(out, main_window)
            whole_run(out, main_window)
        except Exception as exc:  # noqa: BLE001
            import traceback

            out["error"] = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
        finally:
            browser.close()
            time.sleep(0.3)
            main_window.destroy()

    guard_timer = threading.Timer(120, lambda: (print(json.dumps({**out, "error": "timeout"})), sys.stdout.flush(),
                                                os._exit(1)))
    guard_timer.daemon = True
    guard_timer.start()
    try:
        webview.start(work, gui="edgechromium", debug=False)
    finally:
        stop()
        stop_other()
    print(json.dumps(out, ensure_ascii=False, default=repr))


if __name__ == "__main__":
    main()
