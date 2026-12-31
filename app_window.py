"""The web window: ``ui/index.html`` from disk in the system's WebView2, talking to ``ui_bridge.Bridge``.

No port is opened (the page is a ``file://`` document), only that document may be shown, and developer tools,
downloads and new windows are off.  ``run`` returns a sentence when this window cannot be used, so the caller can
fall back to the tkinter one.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from rpc_client import application_dir
from source_validator_gui import child_command, maker_available, resource_dir
from ui_bridge import API_METHODS, Bridge, api_functions
from verify_window import VerifyWindow

TITLE = "Readori 书源验证工具"
SIZE = (1180, 780)
MIN_SIZE = (920, 640)
LOAD_SECONDS = 30
NO_PYWEBVIEW = "没有安装界面组件 pywebview"
NO_WEBVIEW2 = "这台电脑没有可用的 Microsoft Edge WebView2 运行时"
NOT_LOADED = "新界面没有加载出来"
log = logging.getLogger("readori.window")


def ui_index() -> Path:
    return resource_dir() / "ui" / "index.html"


def page_url() -> str:
    return ui_index().resolve().as_uri()


def same_page(url: str, page: str) -> bool:
    """Whether ``url`` is our own document (the only place the window may navigate to)."""
    return unquote(url.split("#", 1)[0]).lower() == unquote(page).lower()


def load_webview() -> Any:
    """The ``webview`` module, set up and confirmed to use WebView2; raises ``RuntimeError`` with the reason."""
    if sys.platform != "win32":
        raise RuntimeError("新界面只支持 Windows")
    if not ui_index().is_file():
        raise RuntimeError("缺少界面文件 ui/index.html")
    # an inherited environment must not switch on remote debugging or another browser build
    for name in ("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "WEBVIEW2_BROWSER_EXECUTABLE_FOLDER"):
        os.environ.pop(name, None)
    try:
        import webview
        from webview.platforms import winforms
    except Exception as exc:  # ImportError, or pythonnet failing to load .NET
        log.warning("pywebview unavailable: %s", exc)
        raise RuntimeError(NO_PYWEBVIEW) from exc
    if winforms.renderer != "edgechromium":
        raise RuntimeError(NO_WEBVIEW2)
    webview.settings["ALLOW_DOWNLOADS"] = False
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False
    webview.settings["REMOTE_DEBUGGING_PORT"] = None
    return webview


class Dialogs:
    def __init__(self, webview: Any, window: Any) -> None:
        self._webview = webview
        self._window = window

    def _ask(self, kind: Any, **options: Any) -> str | None:
        answer = self._window.create_file_dialog(kind, **options)
        if not answer:
            return None
        return str(answer if isinstance(answer, str) else answer[0])

    def open_file(self) -> str | None:
        return self._ask(self._webview.FileDialog.OPEN, file_types=("书源 (*.json;*.json5)", "所有文件 (*.*)"))

    def open_folder(self, title: str = "") -> str | None:
        return self._ask(self._webview.FileDialog.FOLDER)

    def save_file(self, default_name: str) -> str | None:
        return self._ask(self._webview.FileDialog.SAVE, save_filename=default_name)


def _fit_to_screen(form: Any) -> None:
    """At 150 % scaling on a small screen the wanted size does not fit; shrink instead of hanging over the edge."""
    from System.Drawing import Point, Size
    from System.Windows.Forms import Screen

    area = Screen.FromControl(form).WorkingArea
    if form.Width <= area.Width and form.Height <= area.Height:
        return
    width, height = min(form.Width, area.Width), min(form.Height, area.Height)
    form.MinimumSize = Size(min(form.MinimumSize.Width, width), min(form.MinimumSize.Height, height))
    form.Size = Size(width, height)
    form.Location = Point(area.X + (area.Width - width) // 2, area.Y + (area.Height - height) // 2)


def build_window(webview: Any, bridge: Bridge, *, hidden: bool = False) -> Any:
    page = page_url()
    window = webview.create_window(
        TITLE, url=page, width=SIZE[0], height=SIZE[1], min_size=MIN_SIZE, hidden=hidden,
        x=-32000 if hidden else None, y=-32000 if hidden else None,  # the self-test is never on a screen
        background_color="#F4F6FA", text_select=True, zoomable=True)
    window.expose(*api_functions(bridge))
    bridge.dialogs = Dialogs(webview, window)
    if bridge.browser is None:
        bridge.browser = VerifyWindow(lambda: window.native, hidden=hidden)
    state: dict[str, Any] = {"blocked": []}
    window.readori_state = state

    def on_navigate(_sender: Any, args: Any) -> None:
        url = str(args.Uri)
        if not same_page(url, page):
            args.Cancel = True
            state["blocked"].append(url[:200])

    def before_show() -> None:
        form = window.native
        # Subscribed before the engine starts, so there is no moment without the rule.  It also stops new
        # windows (pywebview redirects them into this one) and files dragged onto the page.
        form.browser.webview.NavigationStarting += on_navigate
        # pywebview injects its bridge after every navigation, also a cancelled one, which would drop the calls
        # that are waiting for an answer: only a navigation that happened is passed on.
        completed = form.browser.on_navigation_completed

        def on_completed(sender: Any, args: Any) -> None:
            if args.IsSuccess:
                completed(sender, args)

        form.browser.webview.NavigationCompleted -= completed
        form.browser.webview.NavigationCompleted += on_completed
        state["handler"] = (on_navigate, on_completed)
        try:
            from System.Drawing import Icon

            icon = resource_dir() / "assets" / "readori-icon.ico"
            if icon.is_file():
                form.Icon = Icon(str(icon))
            if not hidden:
                _fit_to_screen(form)
        except Exception:  # noqa: BLE001 - cosmetics only
            log.exception("window setup")

    def on_loaded() -> None:
        from webview.dom import DOMEventHandler

        state["loads"] = state.get("loads", 0) + 1

        def on_drop(event: dict[str, Any]) -> None:
            files = (event.get("dataTransfer") or {}).get("files") or []
            bridge.dropped([f["pywebviewFullPath"] for f in files if f.get("pywebviewFullPath")])

        try:
            window.dom.document.events.drop += DOMEventHandler(on_drop, prevent_default=True)
            state["drop"] = True
        except Exception:  # noqa: BLE001 - dropping then does nothing; the buttons still work
            log.exception("drag and drop is not available")

    def on_closing() -> None:
        # pywebview shows its own confirmation right after this handler when the flag is set
        question = bridge.busy()
        window.confirm_close = bool(question)
        if question:
            window.localization["global.quitConfirmation"] = question

    window.events.before_show += before_show
    window.events.loaded += on_loaded
    window.events.closing += on_closing
    window.events.closed += bridge.shutdown
    return window


def make_bridge(**overrides: Any) -> Bridge:
    options: dict[str, Any] = {"child_command": child_command, "app_dir": application_dir(),
                               "maker_available": maker_available}
    options.update(overrides)
    return Bridge(**options)


def run(bridge: Bridge | None = None) -> str | None:
    """Show the window until the user closes it.  Returns why it could not be used, or ``None``."""
    bridge = bridge or make_bridge()
    try:
        webview = load_webview()
        window = build_window(webview, bridge)
    except RuntimeError as exc:
        return str(exc)
    failed: list[str] = []

    def watch() -> None:
        if not bridge.page_ready.wait(LOAD_SECONDS):
            failed.append(NOT_LOADED)
            window.destroy()

    try:
        child_command()  # fail early if the CLI executable is missing
        webview.start(watch, gui="edgechromium", debug=False)
    except FileNotFoundError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001
        log.exception("window failed")
        return f"{NOT_LOADED}（{type(exc).__name__}）"
    finally:
        bridge.shutdown()
        if bridge.browser is not None:
            bridge.browser.wait_removed()
    return failed[0] if failed else None


# ---------------------------------------------------------------------------
# Hidden-window self test (no visible window, no dialog; the result goes to a log file)
# ---------------------------------------------------------------------------

def wait_js(window: Any, expression: str, seconds: float = 20.0) -> Any:
    """Evaluate ``expression`` until it is truthy."""
    import time

    end = time.monotonic() + seconds
    while True:
        value = window.evaluate_js(expression)
        if value or time.monotonic() > end:
            return value
        time.sleep(0.1)


def self_test_checks(webview: Any, window: Any, bridge: Bridge) -> dict[str, Any]:
    import time

    checks: dict[str, Any] = {}
    checks["renderer"] = webview.guilib.renderer == "edgechromium"
    checks["page_loaded"] = bool(bridge.page_ready.wait(20) and wait_js(window, "!!(window.RV && window.RV.ready)"))
    checks["no_http_server"] = webview.http.global_server is None and str(window.get_current_url()).startswith("file:")
    window.evaluate_js("window.__probe = ''; RV.bridge.inspect_input('Z:/nowhere.json')"
                       ".then((r) => { window.__probe = JSON.stringify(r); }); 1")
    checks["round_trip"] = "error" in str(wait_js(window, "window.__probe"))
    exposed = window.evaluate_js("Object.keys(window.pywebview.api).sort().join(',')")
    checks["only_contract_exposed"] = exposed == ",".join(sorted(API_METHODS))
    native = window.native
    from System import Func, Object

    settings: list[bool] = []

    def read_settings() -> None:
        core = native.browser.webview.CoreWebView2.Settings
        settings.append(not (core.AreDevToolsEnabled or core.AreDefaultContextMenusEnabled
                             or core.AreBrowserAcceleratorKeysEnabled))

    native.Invoke(Func[Object](read_settings))
    checks["devtools_off"] = bool(settings and settings[0])
    window.evaluate_js("location.href = 'https://blocked.example.test/'; 1")
    time.sleep(0.7)
    window.evaluate_js("window.open('https://popup.example.test/'); 1")
    time.sleep(0.7)
    blocked = window.readori_state["blocked"]
    checks["navigation_blocked"] = (any("blocked.example.test" in u for u in blocked)
                                    and same_page(str(window.get_current_url()), page_url()))
    checks["drop_registered"] = bool(window.readori_state.get("drop"))
    checks["loaded_once"] = window.readori_state.get("loads") == 1
    return checks


def self_test(log_path: str = "") -> int:
    """Start WebView2 in a window that is never shown, check page and backend, quit.  0 = passed."""
    import tempfile

    target = Path(log_path) if log_path else application_dir() / "output" / "self_test_window.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {"ok": False}

    def finish() -> None:
        target.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    def give_up() -> None:
        result["error"] = result.get("error") or "timed out"
        finish()
        os._exit(1)

    guard = threading.Timer(90, give_up)
    guard.daemon = True
    guard.start()
    with tempfile.TemporaryDirectory() as scratch:
        bridge = make_bridge(settings_path=Path(scratch) / "settings.json")
        try:
            webview = load_webview()
            window = build_window(webview, bridge, hidden=True)

            def work() -> None:
                try:
                    result["checks"] = self_test_checks(webview, window, bridge)
                    result["ok"] = all(result["checks"].values())
                except Exception as exc:  # noqa: BLE001
                    result["error"] = f"{type(exc).__name__}: {exc}"
                finally:
                    window.destroy()

            webview.start(work, gui="edgechromium", debug=False)
        except Exception as exc:  # noqa: BLE001 - never a dialog here
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            bridge.shutdown()
    guard.cancel()
    finish()
    if sys.stdout is not None:
        print("WINDOW_SELF_TEST_" + ("OK " if result["ok"] else "FAILED ") + str(target))
    return 0 if result["ok"] else 1
