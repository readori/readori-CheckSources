"""R330: the user passes a site's verification in a browser window and the source maker goes on from there.

The window is played by ``FakeWindow`` (its own HTTP client with its own identity and cookie) so these tests cover
the maker, the rpc protocol and the bridge; the real WebView2 window is covered by ``test_verify_window.py``.
Local fixture sites only.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import requests

import maker_fixture_site as fixture_site
from maker_fixture_site import Guard, redirect
from validator import net_guard
from validator import source_maker as sm
from validator import source_maker_cli as smc
from validator import validate_source_packages as vsp
from validator import workbench_cli as wb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import verify_window  # noqa: E402
from ui_bridge import Bridge  # noqa: E402

BROWSER_UA = "Mozilla/5.0 (FixtureBrowser)"


@pytest.fixture(scope="module", autouse=True)
def _allow_loopback():
    patch = pytest.MonkeyPatch()
    patch.setenv("READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK", "1")
    yield
    patch.undo()


@pytest.fixture
def sites():
    group = fixture_site.Sites()
    yield group
    group.close()


class FakeWindow:
    """The browser window and the person in front of it."""

    def __init__(self, guard: Guard | None, *, give_up: bool = False) -> None:
        self.guard, self.give_up = guard, give_up
        self.session = requests.Session()
        self.session.headers["User-Agent"] = BROWSER_UA
        self.prompts: list[dict] = []
        self.reads: list[dict] = []

    def verify(self) -> None:
        if self.guard is not None:
            name, _, value = self.guard.pass_cookie(BROWSER_UA).partition("=")
            self.session.cookies.set(name, value)

    def read(self, url: str, method: str, headers: dict, body: bytes | None) -> dict:
        self.reads.append({"url": url, "method": method, "headers": headers, "body": body})
        response = self.session.request(method, url, headers=headers, data=body, allow_redirects=False, timeout=10)
        kept = {k: v for k, v in response.headers.items() if k.lower() not in ("set-cookie", "content-length")}
        return {"status": response.status_code, "headers": kept, "body": response.content}

    # the maker's side of the window
    def wait_for_user(self, **prompt) -> bool:
        self.prompts.append(prompt)
        if self.give_up:
            return False
        self.verify()
        return True

    def fetch(self, *, url, method, headers, body, **_options) -> dict:
        return self.read(url, method, smc._forwarded(headers), body)


def make(site: fixture_site.Site, window=None, **options):
    events: list[dict] = []
    options.setdefault("interval", 0)
    options.setdefault("max_requests", 60)
    result = sm.make_source(site.base + "/", verification=window, on_event=events.append, **options)
    return result, events


def waits(events: list[dict]) -> list[str]:
    return [e["stage"] for e in events if e.get("kind") == "make.stage" and e.get("status") == "wait"]


def no_secret(guard: Guard, *things) -> None:
    text = json.dumps(things, ensure_ascii=False, default=repr)
    assert guard.secrets and not any(secret in text for secret in guard.secrets) and "fx_pass" not in text


# ---------------------------------------------------------------------------
# the pipeline
# ---------------------------------------------------------------------------

def test_blocked_then_verified_by_the_user_then_made(sites) -> None:
    guard = Guard("table")
    site, window = sites.serve(guard), None
    window = FakeWindow(guard)
    result, events = make(site, window)
    assert result["status"] == "pass", (result["message"], result["problems"])
    assert len(window.prompts) == 1 and waits(events) == ["site"]
    assert window.prompts[0]["url"] == site.base + "/" and window.prompts[0]["code"] == "challenge"
    source = result["source"]
    assert source["loginCheckJs"] == sm.VERIFY_LOGIN_CHECK_JS and source["header"] == sm.VERIFY_HEADER
    assert source["bookSourceComment"].endswith(sm.VERIFY_NOTE)
    # after the verification every request left through the window, under the window's identity
    after = site.log[1:]  # the first request was the tool's own; every later one left through the window
    assert after and all(entry["ua"] == BROWSER_UA for entry in after)
    no_secret(guard, result, events, sm.render_report(result), sm.dumps_source(result))


def test_without_a_window_nothing_changes_and_nothing_is_added(sites) -> None:
    guard = Guard("table")
    result, events = make(sites.serve(guard))
    assert (result["status"], result["blockCode"], result["source"]) == ("blocked", "challenge", None)
    assert guard.verified == 0 and not waits(events)
    plain, _events = make(sites.start("table"), FakeWindow(None))
    assert plain["status"] == "pass" and "loginCheckJs" not in plain["source"]
    assert json.loads(plain["source"]["header"]) and sm.VERIFY_NOTE not in plain["source"]["bookSourceComment"]


def test_a_wall_before_the_post_search_and_a_gbk_site(sites) -> None:
    guard = Guard("div", only="/e/search/")
    site = sites.serve(guard)
    window = FakeWindow(guard)
    result, events = make(site, window)
    # only the search post is walled, so the App's GET would never meet it: made, but said to be in doubt
    assert result["status"] == "partial" and result["caveats"] == [sm.VERIFY_POST_NOTE], result["message"]
    assert result["site"]["charset"] == "gbk" and len(window.prompts) == 1
    prompt = window.prompts[0]
    assert prompt["method"] == "POST" and prompt["url"].endswith("/e/search/") and prompt["body"]
    first = window.reads[0]  # asked again from the window: the same request, byte for byte
    assert (first["method"], first["url"], first["body"]) == ("POST", prompt["url"], prompt["body"])
    assert result["source"]["searchUrl"] and "gbk" in result["source"]["searchUrl"].lower()
    no_secret(guard, result, events)


def test_the_wall_comes_back_and_the_user_is_asked_again(sites) -> None:
    guard = Guard("table", every=7)
    window = FakeWindow(guard)
    result, events = make(sites.serve(guard), window)
    assert result["status"] == "pass", (result["message"], result["problems"])
    assert len(window.prompts) >= 2 and len(waits(events)) == len(window.prompts)
    assert [p["attempt"] for p in window.prompts] == [1] * len(window.prompts)


def test_a_wall_during_the_final_validation_pauses_it(sites) -> None:
    guard = Guard("table")
    window = FakeWindow(guard)
    site = sites.serve(guard)
    events: list[dict] = []

    def on_event(event) -> None:
        events.append(event)
        if event.get("kind") == "make.stage" and event.get("stage") == "verify" and event.get("status") == "running":
            if len(window.prompts) == 1:
                guard.passes.clear()

    result = sm.make_source(site.base + "/", verification=window, on_event=on_event, interval=0, max_requests=60)
    assert result["status"] == "pass", (result["message"], result["problems"])
    assert waits(events) == ["site", "verify"]


def test_three_verifications_that_change_nothing_end_the_run(sites) -> None:
    guard = Guard("table", accept=False)
    site, window = sites.serve(guard), FakeWindow(guard)
    result, _events = make(site, window)
    assert (result["status"], result["source"]) == ("blocked", None)
    assert result["message"] == sm.VERIFY_REJECTED and len(window.prompts) == sm.MAX_VERIFY_ATTEMPTS == 3


def test_closing_the_window_ends_the_run(sites) -> None:
    guard = Guard("table")
    site = sites.serve(guard)
    result, events = make(site, FakeWindow(guard, give_up=True))
    assert (result["status"], result["source"]) == ("cancelled", None)
    assert waits(events) == ["site"] and len(site.log) == 1


def test_a_rate_limit_offers_nothing_to_continue(sites) -> None:
    site = sites.serve(lambda *_a: fixture_site.html("<title>Just a moment</title><script>_cf_chl_opt</script>",
                                                     status=429))
    window = FakeWindow(None)
    result, _events = make(site, window)
    assert result["status"] == "blocked" and not window.prompts and len(site.log) == 1


def test_the_window_keeps_to_the_site_and_the_limits(sites) -> None:
    guard = Guard("table")
    other = sites.other()
    away = other.base.replace("127.0.0.1", "localhost")

    def route(method, path, query, body, headers):
        if path == "/sort/1/":
            return redirect(away + "/elsewhere")
        return guard(method, path, query, body, headers)

    route.wants_headers = True
    site, window = sites.serve(route), FakeWindow(guard)
    fetched: list[float] = []
    original = window.read

    def read(*args):
        fetched.append(time.monotonic())
        return original(*args)

    window.read = read
    result, _events = make(site, window, interval=0.2, max_requests=8)
    assert not other.log
    assert result["requests"] <= 8
    pages = [e for e in site.log if not e["path"].startswith("/__verify")]
    assert len(pages) <= 8
    assert len(fetched) > 2 and min(b - a for a, b in zip(fetched, fetched[1:])) >= 0.18


def test_stop_while_waiting_for_the_user(sites) -> None:
    site = sites.serve(Guard("table"))
    stopped = threading.Event()
    link = smc.RpcVerification(lambda event: stopped.set() if event["kind"] == "make.verify" else None, stopped.is_set)
    started = time.monotonic()
    result, _events = make(site, link, cancelled=stopped.is_set)
    assert result["status"] == "cancelled" and time.monotonic() - started < 10


def test_the_command_line_says_to_use_the_window(sites, tmp_path, capsys) -> None:
    site = sites.serve(Guard("table"))
    code = wb.main(["make", site.base + "/", "--out", str(tmp_path / "x.json"), "--interval", "0"])
    assert code == wb.EXIT_INTERACTION and "请改用图形界面" in capsys.readouterr().err


@pytest.mark.parametrize("wall", ["login", "captcha", "widget", "unauthorized"])
def test_a_wall_the_app_would_not_notice_is_said_not_papered_over(sites, wall: str) -> None:
    guard = Guard("table", wall=wall)
    window = FakeWindow(guard)
    result, events = make(sites.serve(guard), window)
    assert len(window.prompts) == 1 and result["usable"], (result["message"], result["problems"])
    assert result["status"] == "partial" and not result["ok"]
    assert sm.VERIFY_UNCOVERED_NOTE in result["message"] and sm.VERIFY_UNCOVERED_NOTE in result["problems"]
    source = result["source"]
    assert "loginCheckJs" not in source and source["header"] != sm.VERIFY_HEADER
    assert sm.VERIFY_UNCOVERED_NOTE in source["bookSourceComment"] and sm.VERIFY_NOTE not in source["bookSourceComment"]
    blocked = window.prompts[0]["url"]
    assert source["loginUrl"] == sm.login_address(blocked) and source["loginUrl"].startswith(source["bookSourceUrl"])
    assert "#" not in source["loginUrl"] and sm.source_violations(source) == []
    no_secret(guard, result, events)


@pytest.mark.parametrize("url, expected", [
    ("http://a.test/s?q=%E5%B1%B1&page=2#x", "http://a.test/s?q=%E5%B1%B1&page=2"),
    ("http://a.test/s?q=1&token=abc", "http://a.test/s"),
    ("http://a.test/s?uid=42", "http://a.test/s"),
    ("http://a.test/s?sessionid=1", "http://a.test/s"),
    ("http://a.test/s?r=0123456789abcdef0123", "http://a.test/s"),
    ("http://u.test:pw@a.test/s;jsessionid=AB12", "http://a.test/s"),
    ("http://a.test/a{b}?q=1", "http://a.test"),
])
def test_the_login_address_carries_nothing_of_the_users(url: str, expected: str) -> None:
    assert sm.login_address(url) == expected


def test_a_captcha_page_the_script_does_match_gets_the_template(sites) -> None:
    guard = Guard("table", wall="captcha_titled")
    result, _events = make(sites.serve(guard), FakeWindow(guard))
    assert result["status"] == "pass", (result["message"], result["problems"])
    assert result["source"]["loginCheckJs"] == sm.VERIFY_LOGIN_CHECK_JS and "loginUrl" not in result["source"]
    assert sm.VERIFY_UNCOVERED_NOTE not in result["source"]["bookSourceComment"]


def test_a_wall_that_only_stops_the_search_post_is_not_called_done(sites) -> None:
    guard = Guard("div", method="POST")
    window = FakeWindow(guard)
    result, events = make(sites.serve(guard), window)
    assert window.prompts and {p["method"] for p in window.prompts} == {"POST"}, result["message"]
    assert result["status"] == "partial" and not result["ok"] and result["usable"], result["message"]
    assert sm.VERIFY_POST_NOTE in result["message"] and result["caveats"] == [sm.VERIFY_POST_NOTE]
    source = result["source"]
    assert source["loginCheckJs"] == sm.VERIFY_LOGIN_CHECK_JS and sm.VERIFY_POST_NOTE in source["bookSourceComment"]
    no_secret(guard, result, events)


@pytest.mark.parametrize("failure", ["验证窗口的浏览器进程意外退出，本次生成已结束", ""])
def test_a_broken_window_is_not_reported_as_stopped_by_the_user(sites, bridge_for, failure: str) -> None:
    guard = Guard("table")
    site, window = sites.serve(guard), BridgeWindow(guard)
    window.failure = failure
    bridge, events = bridge_for(window), []
    bridge.rpc_send(1, "make", {"url": site.base + "/", "interval": 0})
    poll_until(bridge, events, is_verify)
    bridge.verify_open()
    window.on_closed()
    closed = poll_until(bridge, events, lambda e: e.get("type") == "verify_closed")
    done = poll_until(bridge, events, is_done)["message"]["done"]
    assert closed["failure"] == failure
    if failure:
        assert done["status"] == "error" and done["message"] == failure and not done["sourceText"]
    else:
        assert done["status"] == "cancelled"


def test_template_covers_follows_the_script() -> None:
    assert sm.template_covers(403, "") and sm.template_covers(503, "") and sm.template_covers(200, "_cf_chl_opt")
    assert sm.template_covers(200, "<TITLE>Just a Moment...</TITLE>")
    assert not sm.template_covers(401, "") and not sm.template_covers(429, "_cf_chl_opt")
    assert not sm.template_covers(200, '<title>会员登录</title><input type="password">')
    for part in ("code === 403 || code === 503", '"_cf_chl_opt"', "code === 429",
                 sm._TEMPLATE_TITLE_RE.pattern):
        assert part in sm.VERIFY_LOGIN_CHECK_JS, part


WIDGETS = ['<div class="h-captcha" data-sitekey="k"></div>', '<div class="cf-turnstile"></div>',
           '<div class="g-recaptcha"></div>', '<iframe src="https://challenges.cloudflare.com/x"></iframe>']


@pytest.mark.parametrize("widget", WIDGETS)
def test_a_200_page_that_is_only_a_widget_is_a_challenge(widget: str) -> None:
    body = f"<title>One more step</title><body><h1>One more step</h1>{widget}{JSD}"
    assert sm.detect_block(page(body))[0] == "challenge"


@pytest.mark.parametrize("widget", WIDGETS)
def test_a_comment_form_or_a_book_with_a_widget_is_not_a_challenge(widget: str) -> None:
    comment = f"<title>留言</title><body><a href='/'>首页</a><form><textarea></textarea>{widget}</form>{JSD}"
    assert (sm.detect_block(page(comment)) or ("",))[0] not in sm.VERIFY_CODES
    story = "天色将晚的时候，巷口的风忽然停了，檐下的铜铃却还在轻轻地响。" * 12
    chapter = f"<title>第一章</title><body><div id='content'>{story}</div>{widget}{JSD}"
    assert sm.detect_block(page(chapter)) is None
    loaded_only = "<title>小站</title><body><p>" + "今日更新。" * 40 + '</p><script src="https://js.hcaptcha.com/1.js">'
    assert (sm.detect_block(page(loaded_only + "</script>")) or ("",))[0] != "challenge"


# ---------------------------------------------------------------------------
# the window's own rules, without a window
# ---------------------------------------------------------------------------

def test_old_profiles_of_a_running_instance_are_left_alone(tmp_path) -> None:
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    folders = {name: tmp_path / f"{verify_window.PROFILE_PREFIX}{name}" for name in
               (f"{os.getpid()}-live", f"{dead.pid}-dead", "oldstyle", "newstyle")}
    for name, folder in folders.items():
        folder.mkdir()
        if name != "newstyle":
            os.utime(folder, (time.time() - 10 * verify_window.STALE_SECONDS,) * 2)
    verify_window.sweep_profiles(tmp_path)
    left = sorted(name for name, folder in folders.items() if folder.exists())
    assert left == sorted([f"{os.getpid()}-live", "newstyle"]) or sys.platform != "win32"


def test_a_host_is_looked_up_once_and_never_on_the_window_thread(monkeypatch) -> None:
    asked: list[str] = []

    def resolve(host: str) -> list[str]:
        asked.append(host)
        return ["10.0.0.8"]

    monkeypatch.setattr(net_guard, "default_resolver", resolve)
    monkeypatch.setattr(verify_window, "_dns_cache", {})
    for url in ("http://inside.example.test/a", "wss://inside.example.test/s"):
        if not asked:
            assert verify_window.blocked_without_lookup(url, False) is None and not asked
        assert verify_window.host_blocked(url, False) is True
    assert asked == ["inside.example.test"]
    assert verify_window.blocked_without_lookup("ws://127.0.0.1:8/x", False) is True
    assert verify_window.blocked_without_lookup("ws://127.0.0.1:8/x", True) is False
    rules = verify_window.browser_arguments(False)
    assert "MAP 127.*1 ~NOTFOUND" in rules and "MAP 172.31.*0 ~NOTFOUND" in rules and "172.32." not in rules
    assert verify_window.browser_arguments(True) == ""


# ---------------------------------------------------------------------------
# what counts as a verification page, and the template
# ---------------------------------------------------------------------------

def page(text: str, status: int = 200) -> sm.Page:
    return sm.Page(url="http://s.test/", final_url="http://s.test/", status=status, text=text)


JSD = '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'


@pytest.mark.parametrize("extra", [JSD, '<div class="h-captcha"></div><script src="https://js.hcaptcha.com/1.js">'
                                   "</script>"])
def test_a_short_normal_page_with_a_weak_mark_is_not_a_challenge(extra: str) -> None:
    body = "<title>小站</title><body>" + "".join(f'<a href="/b/{i}">书{i}</a>' for i in range(10)) + extra
    assert (sm.detect_block(page(body)) or ("",))[0] != "challenge"
    assert sm.detect_block(page(body, 503))[0] == "challenge"


@pytest.mark.parametrize("body", ["<title>Just a moment...</title>" + JSD, "<script>window._cf_chl_opt={}</script>"])
def test_the_real_challenge_is_still_seen_at_200(body: str) -> None:
    assert sm.detect_block(page(body))[0] == "challenge"


def test_only_the_exact_template_is_allowed_into_a_source() -> None:
    source = {"loginCheckJs": sm.VERIFY_LOGIN_CHECK_JS, "header": sm.VERIFY_HEADER}
    assert sm.source_violations(source) == []
    for key in source:
        assert sm.source_violations({**source, key: source[key] + " "}), key
        assert sm.source_violations({**source, key: "@js:java.ajax('http://x.test/')"}), key


def test_the_template_leaves_a_normal_answer_alone() -> None:
    """The engine-level reading of the fixed script.  Opening the page and asking again (``startBrowserAwait`` /
    ``getStrResponse``) is App behaviour, checked on a device."""
    src = {"bookSourceUrl": "http://s.test", "bookSourceName": "t", "loginCheckJs": sm.VERIFY_LOGIN_CHECK_JS}
    runtime = vsp.make_runtime(src)
    ok, body, url = vsp.apply_login_check_js(src, runtime, "<p>正文</p>", "http://s.test/a", "http://s.test/a")
    assert (ok, body, url) == (True, "<p>正文</p>", "http://s.test/a")
    script = sm.VERIFY_LOGIN_CHECK_JS
    assert 'java.startBrowserAwait(String(result.url()), "请完成验证", false)' in script
    assert "return java.getStrResponse();" in script and "429" in script


# ---------------------------------------------------------------------------
# the rpc job and the bridge (a real child process)
# ---------------------------------------------------------------------------

class BridgeWindow(FakeWindow):
    """What ``ui_bridge`` talks to (``verify_window.VerifyWindow``'s public methods)."""

    def __init__(self, guard: Guard) -> None:
        super().__init__(guard)
        self.is_open = False
        self.calls: list[str] = []
        self.shown: dict = {}
        self.on_closed = None

    def available(self) -> bool:
        return True

    def show(self, spec, on_closed) -> None:
        self.calls.append("show")
        self.is_open, self.shown, self.on_closed = True, spec, on_closed

    def hide(self) -> None:
        self.calls.append("hide")

    def fetch(self, spec, done) -> None:
        def work() -> None:
            answer = self.read(spec["url"], spec["method"], spec["headers"], base64.b64decode(spec["body"]) or None)
            done({**answer, "body": base64.b64encode(answer["body"]).decode()})

        threading.Thread(target=work, daemon=True).start()

    def close(self) -> None:
        if self.is_open:
            self.calls.append("close")
        self.is_open = False


@pytest.fixture
def bridge_for(tmp_path, monkeypatch):
    made: list[Bridge] = []

    def make_bridge(window) -> Bridge:
        bridge = Bridge(child_command=lambda: [sys.executable, "-B", str(ROOT / "source_validator_cli.py")],
                        app_dir=ROOT, settings_path=tmp_path / "s.json", maker_available=lambda: True)
        bridge.browser = window
        made.append(bridge)
        return bridge

    yield make_bridge
    for bridge in made:
        bridge.shutdown()


def poll_until(bridge: Bridge, events: list, condition, seconds: float = 60.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        events.extend(bridge.poll())
        found = next((e for e in events if condition(e)), None)
        if found is not None:
            return found
        time.sleep(0.05)
    raise AssertionError(f"timed out: {events[-5:]}")


def is_verify(event) -> bool:
    return event.get("message", {}).get("event", {}).get("kind") == "make.verify"


def is_done(event) -> bool:
    return "done" in event.get("message", {})


def test_bridge_from_the_block_to_the_finished_source(sites, bridge_for) -> None:
    guard = Guard("table")
    site, window = sites.serve(guard), BridgeWindow(guard)
    bridge, events = bridge_for(window), []
    assert bridge.verify_open()["error"] and bridge.verify_continue()["error"]
    assert bridge.rpc_send(1, "make", {"url": site.base + "/", "interval": 0, "maxRequests": 60}) == {}
    asked = poll_until(bridge, events, is_verify)["message"]["event"]
    assert set(asked) == {"kind", "url", "code", "message", "attempt"}
    time.sleep(0.5)
    assert window.calls == [] and len(site.log) == 1  # waits for the user, for as long as it takes
    assert bridge.verify_continue() == {"error": "请先点「打开网页完成验证」。"}
    assert bridge.rpc_send(2, "make_continue", {})["error"] and bridge.rpc_send(3, "make_fetched", {})["error"]
    assert bridge.verify_open() == {}
    assert window.shown["url"] == site.base + "/" and window.shown["site"] and window.calls == ["show"]
    window.verify()  # the user
    assert bridge.verify_continue() == {}
    done = poll_until(bridge, events, is_done)["message"]["done"]
    assert done["status"] == "pass", (done["message"], done["problems"])
    assert window.calls == ["show", "hide", "close"] and window.reads
    no_secret(guard, done, events)
    assert not any((e.get("message", {}).get("id") or 0) < 0 for e in events)
    assert "fx_pass" not in (bridge._settings_path.read_text(encoding="utf-8") if bridge._settings_path.exists() else "")


def test_bridge_validating_pasted_rules_on_a_site_that_asks_for_verification(sites, bridge_for) -> None:
    """The source gets what the App needs there, like one made online; a second validation does not add it twice."""
    import requests

    guard = Guard("table")
    site, open_site, window = sites.serve(guard), sites.start("table"), BridgeWindow(guard)
    pages = [{"url": site.base + path, "text": requests.get(open_site.base + path, timeout=10).content.decode("utf-8").replace(open_site.base, site.base)}
             for path in ("/search?searchkey=%E9%95%BF%E6%B2%B3", "/book/2/", "/book/2/1.html")]
    bridge, events = bridge_for(window), []
    bridge.rpc_send(1, "make_paste", {"pages": pages, "interval": 0})
    draft = poll_until(bridge, events, is_done)["message"]["done"]["draft"]
    assert site.log == [] and "loginCheckJs" not in draft
    for number in (2, 3):
        events.clear()
        bridge.rpc_send(number, "make_verify", {"source": draft, "interval": 0, "maxRequests": 80})
        poll_until(bridge, events, is_verify)
        bridge.verify_open()
        window.verify()
        assert bridge.verify_continue() == {}
        done = poll_until(bridge, events, is_done)["message"]["done"]
        assert done["ok"], done["message"]
        no_secret(guard, done, events)
        draft = done["source"]
        assert draft["loginCheckJs"] == sm.VERIFY_LOGIN_CHECK_JS and draft["header"] == sm.VERIFY_HEADER
        assert draft["bookSourceComment"].count(sm.VERIFY_NOTE) == 1
        assert not window.is_open


@pytest.mark.parametrize("how", ["closed", "stop"])
def test_bridge_closing_the_window_or_stopping_ends_the_job(sites, bridge_for, how: str) -> None:
    guard = Guard("table")
    site, window = sites.serve(guard), BridgeWindow(guard)
    bridge, events = bridge_for(window), []
    bridge.rpc_send(1, "make", {"url": site.base + "/", "interval": 0})
    poll_until(bridge, events, is_verify)
    bridge.verify_open()
    if how == "closed":
        window.is_open = False
        window.on_closed()
        poll_until(bridge, events, lambda e: e.get("type") == "verify_closed")
    else:
        bridge.rpc_send(2, "cancel", {})
    done = poll_until(bridge, events, is_done)["message"]["done"]
    assert done["status"] == "cancelled" and not window.is_open and len(site.log) == 1
    assert bridge.verify_open()["error"]


@pytest.mark.parametrize("how", ["shutdown", "restart", "crash"])
def test_bridge_leaves_no_window_behind(sites, bridge_for, how: str) -> None:
    guard = Guard("table")
    site, window = sites.serve(guard), BridgeWindow(guard)
    bridge, events = bridge_for(window), []
    bridge.rpc_send(1, "make", {"url": site.base + "/", "interval": 0})
    poll_until(bridge, events, is_verify)
    bridge.verify_open()
    child = bridge._rpc.process
    if how == "shutdown":
        bridge.shutdown()
    elif how == "restart":
        bridge.rpc_restart()
    else:
        child.kill()
        poll_until(bridge, events, lambda e: e.get("type") == "exit")
    assert window.calls == ["show", "close"] and not window.is_open
    assert child.wait(10) is not None


def test_a_page_cannot_ask_for_a_window_the_bridge_does_not_have(sites, bridge_for) -> None:
    site = sites.serve(Guard("table"))
    bridge, events = bridge_for(None), []
    bridge.rpc_send(1, "make", {"url": site.base + "/", "interval": 0, "browser": True})
    done = poll_until(bridge, events, is_done)["message"]["done"]
    assert done["status"] == "blocked" and not any(is_verify(e) for e in events)


@pytest.mark.parametrize("path, kept", [
    ("/go/8fK2mQ9xLr4TzB7nWc3Yd6/login", "/go/"),
    ("/s/0123456789abcdef0123456789abcdef", "/s/"),
    ("/x-Ab3-Cd9-Ef2-Gh7-Jk4-Lm8-Np/p", "/"),
    ("/book/the-chapter-list-of-volume-2.html", "/book/the-chapter-list-of-volume-2.html"),
    ("/n/1234567890123456789/index.html", "/n/1234567890123456789/index.html"),
])
def test_the_login_address_drops_a_path_that_looks_like_a_token(path: str, kept: str) -> None:
    assert sm.login_address("http://u.test" + path) == "http://u.test" + kept
