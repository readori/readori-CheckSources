"""R340: what reading on a phone brought up, judged the same on the PC as in the App (R340RealReadingFixesTests.swift).

Made-up site on 127.0.0.1; it answers by path, `/search` by the word asked for, and may refuse by path and User-Agent.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

import pytest

from ui_bridge import RESULT_KEYS
from validator import app_profiles, debug_engine, fix_suggester, repair
from validator import validate_source_packages as vsp

TEXT = "山风从谷口吹来，带着松脂的气味。" * 20
HIT = '<html><body><ul><li class="hit"><a href="/book/1.html">山中客</a></li></ul></body></html>'
EMPTY = "<html><body><p>没有找到相关内容</p></body></html>"
WAIT_10 = "<html><body>10秒内只能搜索一次</body></html>"
WAIT_120 = '<script>alert("搜索间隔: 120 秒");history.back();</script>'
DROP, NOTHING = "drop", (200, "")
VERIFY = "<html><head><title>Just a moment...</title></head><body>请完成人机验证</body></html>"


class _Site(BaseHTTPRequestHandler):
    pages: dict[str, str] = {}
    search: Callable[[str, int], str] = staticmethod(lambda _word, _count: HIT)
    refuse: Callable[[str, str], Any] = staticmethod(lambda _path, _agent: None)
    log: list[tuple[str, str]] = []
    words: list[str] = []

    def log_message(self, *args: Any) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        parts, agent = urlsplit(self.path), self.headers.get("User-Agent", "")
        cls = type(self)
        cls.log.append((parts.path, agent))
        if parts.path == "/search":
            cls.words.append(parse_qs(parts.query).get("q", [""])[0])
        refusal = cls.refuse(parts.path, agent)
        if refusal == DROP:
            self.close_connection = True
            return
        if refusal is not None:
            status, body = refusal
        elif parts.path == "/search":
            status, body = 200, cls.search(cls.words[-1], len(cls.words))
        else:
            body = cls.pages.get(parts.path)
            status, body = (404, "not found") if body is None else (200, body)
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass


def _row(number: int) -> str:
    return f'<li><a href="/book/1/{number}.html">第{number}章 山路</a></li>'


def _book_page(rows: list[str], extra: str = "") -> str:
    return f'<html><body><h1>山中客</h1><ul class="chapters">{"".join(rows)}</ul>{extra}</body></html>'


@pytest.fixture(scope="module")
def server() -> Any:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture()
def base(server: str, monkeypatch) -> str:
    monkeypatch.setenv("READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK", "1")
    _Site.search, _Site.refuse = staticmethod(lambda _word, _count: HIT), staticmethod(lambda _path, _agent: None)
    chapter = f'<html><body><h1>山路</h1><div id="text">{TEXT}</div></body></html>'
    _Site.pages = {"/book/1.html": _book_page([_row(n) for n in range(1, 13)]), "/list.html": HIT,
                   **{f"/book/1/{n}.html": chapter for n in range(1, 201)}}
    _Site.log, _Site.words = [], []
    vsp._NEXT_SEARCH_AT.clear()
    return server


@pytest.fixture()
def waits(monkeypatch) -> list[float]:
    seen: list[float] = []
    monkeypatch.setattr(vsp, "_wait_for_next_search", lambda seconds: seen.append(round(seconds)))
    monkeypatch.setattr(repair, "_wait", lambda seconds, _controller: seen.append(round(seconds)))
    return seen


def _answer(search: Callable[[str, int], str]) -> None:
    _Site.search = staticmethod(search)


def _refuse(rule: Callable[[str, str], Any]) -> None:
    _Site.refuse = staticmethod(rule)


def _source(base: str, **changes: Any) -> dict[str, Any]:
    return {
        "bookSourceName": "山路书屋（虚构）", "bookSourceUrl": base, "bookSourceType": 0, "enabled": True, "searchUrl": "/search?q={{key}}",
        "ruleSearch": {"bookList": "class.hit", "name": "tag.a@text", "bookUrl": "tag.a@href"}, "ruleBookInfo": {"name": "tag.h1@text"},
        "ruleToc": {"chapterList": "class.chapters@tag.li", "chapterName": "tag.a@text", "chapterUrl": "tag.a@href"},
        "ruleContent": {"content": "id.text@text"}, **changes,
    }


def _with_discovery(base: str, address: str = "都市::/list.html", **changes: Any) -> dict[str, Any]:
    rule = {"bookList": "class.hit", "name": "tag.a@text", "bookUrl": "tag.a@href"}
    return _source(base, exploreUrl=address, ruleExplore=rule, **changes)


def _check(src: dict[str, Any], **limits: Any) -> dict[str, Any]:
    return debug_engine.validate_one(src, **{"quick_timeout": 60, "source_timeout": 60, **limits})


def _batch(sources: list[dict[str, Any]], quick: int = 8, full: int = 60) -> list[dict[str, Any]]:
    groups = vsp.group_sources(sources)
    return vsp.run_staged_pipeline(list(groups), groups, 2, 2, quick, full, 1, 1, 60)[0]["results"]


# ------------------------------------------------------------------------------------------------ 1: address lists

PAGER = '<div class="pager"><a href="/t_2.html">2</a><a href="/t_3.html">3</a><a href="/t_4.html">4</a></div>'


def _runtime() -> vsp.RuleRuntime:
    site = "https://www.lantern.example.test"
    return vsp.RuleRuntime(base_url=site, source_url=site + "/toc", book_source_url=site, headers={})


def _addresses(script: str, selector: str = "class.pager@tag.a@href", **options: Any) -> list[str]:
    return vsp.evaluate_rule(f"{selector}<js>{script}</js>", PAGER, _runtime(), "html", **{"scripts_receive_list": True, **options})


@pytest.mark.parametrize("script, expected", [
    ("result[0]", ["/t_2.html"]), ("result[result.length - 1]", ["/t_4.html"]), ("result.slice(1)", ["/t_3.html", "/t_4.html"]),
    ("result.slice(1)</js><js>result[0]", ["/t_3.html"]), ("result.indexOf('/t_3.html')", ["1"]), ("result.includes('t_3')", ["false"]),
    # taken for text
    (r"result.match(/t_(\d)/)[1]", ["2"]), (r"result.split('\n').length", ["3"]),
    ("String(result).indexOf('/t_3.html') > 0 ? 'yes' : 'no'", ["yes"]), (r"Array.from(result.matchAll(/t_(\d)/g)).length", ["3"]),
    (r"result.replaceAll('/t_', '/p_').split('\n')[2]", ["/p_4.html"]), ("throw new Error('no')", []),
])
def test_a_script_of_an_address_list_rule_gets_the_list(script: str, expected: list[str]) -> None:
    assert _addresses(script) == expected


def test_only_a_selector_before_the_script_and_only_these_rules_give_a_list() -> None:
    assert _addresses("result.length", "class.none@tag.a@href") == ["0"]
    assert _addresses("typeof result", scripts_receive_list=False) == ["string"]
    assert vsp.evaluate_rule("class.pager@tag.a@href@js:result[0]##t_##q_", PAGER, _runtime(), "html", scripts_receive_list=True) == ["/q_2.html"]


def test_the_catalogue_follows_the_first_address_a_script_picks(base: str) -> None:
    _Site.pages["/book/1.html"] = _book_page([_row(n) for n in range(1, 21)], '<div class="pager"><a href="/more.html">下一页</a></div>')
    _Site.pages["/more.html"] = _book_page([_row(n) for n in range(21, 41)])
    src = _source(base)
    src["ruleToc"]["nextTocUrl"] = "class.pager@tag.a@href<js>result[0]</js>"
    assert _check(src)["passed"]
    debug_engine.debug_source(src, base + "/book/1.html", lambda _event: None, timeout=30)
    assert "/more.html" in [path for path, _agent in _Site.log]


@pytest.mark.parametrize("rule, verdict", [
    ("class.files@tag.a@href", "pass"), ("class.files@tag.a@href<js>result[0]</js>", "pass"), ("class.gone@href", "invalid"), ("", "invalid"),
])
def test_a_file_source_needs_an_address_to_download(base: str, rule: str, verdict: str) -> None:
    _Site.pages["/book/1.html"] = '<h1>山中客</h1><p class="files"><a href="/f/1.txt">TXT</a></p>'
    result = _check(_source(base, bookSourceType=3, ruleBookInfo={"name": "tag.h1@text", "downloadUrls": rule}))
    assert result["verdict"] == verdict, result


# ------------------------------------------------------------------------------------------------ 2: latest chapters on top
# Only the reader of the App skips them. Its check (validationChapterSample) looks at 16 rows and drops those whose address comes again below;
# when none is left, or the address rule is a script, the first row of the page is the sample.

@pytest.mark.parametrize("repeated, total, script, first", [
    (9, 30, False, 1), (9, 119, False, 1), (9, 200, False, 1), (15, 200, False, 1),
    (16, 200, False, 200), (20, 200, False, 200), (9, 200, True, 200), (0, 200, False, 1), (0, 200, True, 1),
])
def test_the_sample_chapter_is_the_one_of_the_app_check(base: str, repeated: int, total: int, script: bool, first: int) -> None:
    latest = list(range(total, total - repeated, -1))
    _Site.pages["/book/1.html"] = _book_page([_row(n) for n in latest] + [_row(n) for n in range(1, total + 1)])
    src = _source(base)
    if script:
        src["ruleToc"]["chapterUrl"] = "tag.a@href@js:result"
    result = _check(src)
    assert result["passed"] and result["detail"]["firstChapterTitle"] == f"第{first}章 山路", result
    for number in latest:  # the newest chapters have no text yet
        _Site.pages[f"/book/1/{number}.html"] = '<h1>山路</h1><div id="text"></div>'
    result = _check(src)
    assert (result["verdict"], result["failureGroupZh"]) == (("pass", "") if first == 1 else ("invalid", "正文失效")), result


def test_a_list_given_twice_stays(base: str) -> None:
    rows = [_row(n) for n in range(1, 151)]
    _Site.pages["/book/1.html"] = _book_page(rows + rows)
    assert _check(_source(base))["detail"]["firstChapterTitle"] == "第1章 山路"


# ------------------------------------------------------------------------------------------------ 3: `&&` before `{$.…}`

@pytest.mark.parametrize("rule, expected", [
    ("$.words&&{$.score}分", ["12万字", "9分"]), ("$.missing||{$.score}分", ["9分"]), ("$.words%%{$.score}", ["12万字", "9"]),
    ("{$.state}·{$.score}分", ["连载·9分"]), ("{$.missing||$.score}", ["9"]), ("$.words&&{$.score}分<js>result + '!'</js>", ["12万字\n9分!"]),
])
def test_a_sequence_is_split_before_its_templates(rule: str, expected: list[str]) -> None:
    assert vsp.evaluate_rule(rule, '{"words":"12万字","score":9,"state":"连载"}', _runtime(), "json") == expected


# ------------------------------------------------------------------------------------------------ 4: tags in the text

@pytest.mark.parametrize("text", [
    '<divclass="con">山风', "<spanstyle='color:red'class=\"x\">山风</span>", '<main id="content" class="page" data-v-1a2b3c>山风</main>',
    "<bdo>山</bdo>风", '<bdo dir="rtl">山</bdo>风', '<aclass="x"href="/1">山风', "<input disabled>山风",
    '<iframesrc="https://a.example.test/x"width="1"allowfullscreenframeborder="0">山风',
    '<fontcolor="red">山风', '<fontsize="3">山风', "<fontface='a'>山风", '<fontcolor="red"size="2">山风', '<tablewidth="100%">山风',
])
def test_leftover_tags_are_removed(text: str) -> None:
    assert app_profiles.strip_html_tags(text) == "山风"


@pytest.mark.parametrize("text", [
    "<You have gained a level>", '<title="Skill">', "a <i class of 5> b", 'if a<b="c">d', "<a hidden agenda>", "<Title hidden>", "<b selected>",
    "<Option selected>", '<codename="Raven">', '<sid="7">', '<aid="kit">', '<fontsmall="1">', '<divwidth="1">',
])
def test_text_in_angle_brackets_stays(text: str) -> None:
    assert app_profiles.strip_html_tags(text) == text


def test_long_text_in_an_open_tag_is_no_trap() -> None:
    letters, pairs = "a" * 20_000, 'a="b"' * 4_000
    started = time.perf_counter()
    for text in ('<imgsrc="x"' + letters, '<imgsrc="x"' + pairs, "<div " + "data-a " * 4_000, "<iframe " + "allowfullscreen " * 4_000,
                 "<div" + " " * 4_000 + '="', "<fontcolor=" + letters):
        assert app_profiles.strip_html_tags(text) == text
    assert app_profiles.search_interval_seconds("搜索间隔" + " " * 4_000) == 0
    assert time.perf_counter() - started < 1


def test_a_chapter_of_nothing_but_tags_has_no_text(base: str) -> None:
    src = _source(base, ruleContent={"content": r"id.text@html##\s"})
    for number in (1, 2):
        _Site.pages[f"/book/1/{number}.html"] = '<div id="text"><div class="con"><br></div></div>'
    assert _check(src)["verdict"] == "invalid"
    for number in (1, 2):
        _Site.pages[f"/book/1/{number}.html"] = '<div id="text"><div class="con">&lt;You have gained a level&gt;</div></div>'
    assert _check(src)["verdict"] == "pass"


# ------------------------------------------------------------------------------------------------ 5: the name

def test_a_name_of_punctuation_gives_way_to_the_detail_page(base: str) -> None:
    _answer(lambda _word, _count: HIT.replace("山中客", "，"))
    result = _check(_source(base, ruleContent={"content": "id.text@text@js:book.name == '山中客' ? result : ''"}))
    assert result["passed"] and result["detail"]["detailBookName"] == "山中客", result


# ------------------------------------------------------------------------------------------------ 6: another word

def test_a_well_known_title_is_tried_when_the_word_finds_nothing(base: str) -> None:
    _answer(lambda word, _count: HIT if word == "斗罗大陆" else EMPTY)
    result = _check(_source(base))
    assert result["passed"] and result["detail"]["searchKeyword"] == "斗罗大陆", result
    assert "「我的」0 本，换「斗罗大陆」" in result["detail"]["searchNote"]
    assert _Site.words[:2] == ["我的", "斗罗大陆"]
    assert {"searchNote", "tocNote"} <= set(RESULT_KEYS)


def test_two_searches_without_a_book_still_fail(base: str) -> None:
    _answer(lambda _word, _count: EMPTY)
    result = _check(_source(base))
    assert (result["verdict"], result["failureGroupZh"]) == ("invalid", "搜索失效") and "searchKeyword" not in result["detail"]
    _Site.words = []
    batch = _batch([_source(base)])[0]
    assert batch["failureReason"] == "no search/explore result" and len(_Site.words) == 2


def test_the_other_word_is_never_the_one_in_use(base: str) -> None:
    assert (app_profiles.other_search_word("我的"), app_profiles.other_search_word(" 斗罗大陆 ")) == ("斗罗大陆", "凡人修仙传")
    _answer(lambda word, _count: HIT if word == "凡人修仙传" else EMPTY)
    src = _source(base)
    src["ruleSearch"]["checkKeyWord"] = "斗罗大陆"
    assert _check(src)["passed"] and _Site.words[:2] == ["斗罗大陆", "凡人修仙传"]


def test_a_search_that_breaks_is_not_asked_with_another_word(base: str) -> None:
    _refuse(lambda path, _agent: (429, "too many requests") if path == "/search" else None)
    assert not _check(_source(base))["passed"] and set(_Site.words) == {"我的"}


def test_no_other_word_once_half_of_the_time_is_gone(base: str) -> None:
    def slow(_word: str, _count: int) -> str:
        time.sleep(1.2)
        return EMPTY

    _answer(slow)
    src = app_profiles.app_decode_view(_source(base))[0]
    runtime = vsp.make_runtime(src)
    vsp.begin_source_validation_deadline(2)
    try:
        found, _base = vsp._fetch_first_book_candidates(vsp.make_source_session(src), src, runtime, modes=("search",))
    finally:
        vsp.clear_source_validation_deadline()
    assert not found and runtime.search_unsettled and _Site.words == ["我的"]


# ------------------------------------------------------------------------------------------------ 7: the search interval

@pytest.mark.parametrize("body, seconds", [
    (WAIT_120, 120), (WAIT_10, 10), ("<p>查詢間隔 15 秒</p>", 15), ("<p>没有找到相关内容，用时 3 秒</p>", 0),
    ("<p>没有找到相关内容，搜索间隔 30 秒</p>", 0), ("<p>暂无结果。10秒内只能搜索一次</p>", 0),
    ("<p>" + "山风从谷口吹来。" * 80 + "搜索间隔 30 秒</p>", 0),
])
def test_the_interval_a_page_names_is_read(body: str, seconds: int) -> None:
    assert app_profiles.search_interval_seconds(body) == seconds


def test_a_long_interval_is_named_and_not_waited_for(base: str, waits: list[float]) -> None:
    _answer(lambda _word, _count: WAIT_120)
    result = _check(_source(base), quick_timeout=0)
    assert (result["verdict"], result["failureGroupZh"], waits) == ("invalid", "搜索失效", []), result
    assert result["detail"]["searchInterval"] == 120 and "网站限制搜索间隔（120 秒）" in result["detail"]["error"]
    assert result["detail"]["hint"] == result["detail"]["error"] and set(_Site.words) == {"我的"}
    batch = _batch([_source(base)])[0]
    assert batch["searchInterval"] == 120 and "120 秒" in batch["hint"]


def test_a_short_interval_is_waited_out_once(base: str, waits: list[float]) -> None:
    _answer(lambda _word, count: WAIT_10 if count == 1 else HIT)
    assert _check(_source(base), quick_timeout=0)["passed"] and waits == [11] and _Site.words == ["我的", "我的"]
    _Site.words, waits[:] = [], []
    _answer(lambda _word, _count: WAIT_10)
    result = _check(_source(base), quick_timeout=0)
    assert result["detail"]["searchInterval"] == 10 and waits == [11] and len(_Site.words) == 2


def test_the_full_check_waits_when_the_quick_scan_has_no_time(base: str, waits: list[float]) -> None:
    _answer(lambda _word, count: WAIT_10 if count == 1 else HIT)
    assert _batch([_source(base)])[0]["appVerdict"] == "pass" and waits and max(waits) <= 11


def test_an_interval_on_the_other_word_is_waited_out_too(base: str, waits: list[float]) -> None:
    _answer(lambda word, count: EMPTY if word == "我的" else WAIT_10 if count == 2 else HIT)
    result = _check(_source(base), quick_timeout=0)
    assert result["passed"] and waits == [11] and _Site.words == ["我的", "斗罗大陆", "斗罗大陆"]


# ------------------------------------------------------------------------------------------------ 8: an incomplete table of contents

@pytest.mark.parametrize("rows, extra, noted", [
    ([_row(n) if n % 3 == 1 else f"<li>第{n}章 山路</li>" for n in range(1, 31)], "", True),
    (["<li>正文卷</li>"] + [_row(n) for n in range(1, 31)], "", False),
    ([_row(n) for n in range(1, 21)], '<div class="pager"><span>1/26</span><a href="/p2">2</a><a href="/p3">3</a><a href="/p26">尾页</a></div>', True),
    ([_row(n) for n in range(1, 21)], '<div class="pager"><span>1/3</span><a href="/p2">2</a><a href="/p3">3</a></div>', False),
])
def test_a_table_of_contents_with_gaps_passes_with_a_note(base: str, rows: list[str], extra: str, noted: bool) -> None:
    _Site.pages["/book/1.html"] = _book_page(rows, extra)
    src = _source(base)
    if extra:
        src["ruleToc"]["nextTocUrl"] = "class.pager@tag.a@href"
    result = _check(src)
    assert result["passed"] and (result["detail"].get("tocNote") == "目录可能不完整") is noted, result


# ------------------------------------------------------------------------------------------------ 9: the identity of a phone

PHONE = app_profiles.PHONE_USER_AGENT


@pytest.fixture()
def fix(base: str, tmp_path: Path, monkeypatch) -> Callable[..., dict[str, Any]]:
    """Checks a source, repairs what the check found, and gives back the entry with the record that was kept."""
    monkeypatch.setattr(repair, "extra", None)
    monkeypatch.setattr(fix_suggester, "suggest", lambda *_args, **_options: [])

    def run(src: dict[str, Any], between: Callable[[], None] = lambda: None) -> dict[str, Any]:
        result = _check(src)
        assert not result["passed"], result
        between()
        out = tmp_path / "output" / "run_20260101_000000"
        out.mkdir(parents=True)
        path = tmp_path / "in.json"
        path.write_text(json.dumps([src], ensure_ascii=False), encoding="utf-8")
        row = {**result["detail"], "bookSourceName": src["bookSourceName"], "bookSourceUrl": src["bookSourceUrl"], "ok": False,
               "appVerdict": result["verdict"]}
        (out / repair.RUN_REPORT_NAME).write_text(json.dumps({"summary": {}, "results": [row]}, ensure_ascii=False), encoding="utf-8")
        session = repair.Session.create(out, path)
        session.run(debug_engine.DebugController(), lambda _event: None, options={"workers": 2, "sourceTimeout": 20})
        return {**session.view()["items"][0], "written": json.loads(path.read_text(encoding="utf-8"))[0]}

    return run


def _phone_was_sent() -> bool:
    return any("iPhone" in agent for _path, agent in _Site.log)


def _desktop_gets(answer: Any, *paths: str) -> None:
    _refuse(lambda path, agent: answer if "iPhone" not in agent and (not paths or path in paths) else None)


@pytest.mark.parametrize("answer", [DROP, NOTHING])
def test_a_site_that_cuts_the_connection_gets_the_identity_of_a_phone(base: str, fix: Any, answer: Any) -> None:
    _desktop_gets(answer)
    src = _source(base, header='{"Referer": "https://www.lantern.example.test/"}')
    item = fix(src)
    assert item["status"] == "fixed" and item["changes"] == ["header"] and "手机版标识" in item["reason"], item
    assert item["written"]["header"] == '{"Referer": "https://www.lantern.example.test/","User-Agent":"' + PHONE + '"}'
    assert {**item["written"], "header": src["header"]} == src
    assert "iPhone" not in _Site.log[-1][1]  # asked once more with the old identity before it was written


def test_a_dropped_discovery_gets_it_too(base: str, fix: Any) -> None:
    _desktop_gets(DROP, "/list.html")
    item = fix(_with_discovery(base))
    assert item["status"] == "fixed" and json.loads(item["written"]["header"]) == {"User-Agent": PHONE}, item


REFUSALS = {
    "403": (403, "<h1>403 Forbidden</h1>"), "429": (429, "<p>too many requests</p>"), "403 verification": (403, VERIFY),
    "200 verification": (200, VERIFY), "200 login": (200, "<p>请先登录后再继续浏览本站</p>"), "200 interval": (200, WAIT_10),
    "200 paid": (200, "<p>付费章节，请先购买</p>"), "503": (503, "<h1>503 Service Temporarily Unavailable</h1>"), "500": (500, "<h1>oops</h1>"),
    "200 retry": (200, "<p>请求太频繁，请10秒后重试</p>"), "200 too fast": (200, "<p>太快了，请 5 秒后重试</p>"),
    "200 pause": (200, "<p>请间隔 5 秒</p>"), "200 long interval": (200, "<p>查询间隔 120 秒</p>"),
    "200 blocked": (200, "<h1>抱歉，您的请求已被拦截</h1>"), "200 blocked en": (200, "<h1>Sorry, You Have Been Blocked</h1>"),
}


@pytest.mark.parametrize("name", REFUSALS)
def test_a_site_that_refuses_is_never_asked_as_a_phone(base: str, fix: Any, waits: list[float], name: str) -> None:
    _desktop_gets(REFUSALS[name])
    item = fix(_source(base))
    assert item["status"] != "fixed" and "header" not in item["written"] and not _phone_was_sent(), item


@pytest.mark.parametrize("dropped, refused", [("/search", "/list.html"), ("/list.html", "/search"), ("/search", "/book/1/1.html")])
@pytest.mark.parametrize("name", REFUSALS)
def test_a_refusal_on_another_line_rules_it_out(base: str, fix: Any, waits: list[float], name: str, dropped: str, refused: str) -> None:
    _refuse(lambda path, agent: None if "iPhone" in agent else DROP if path == dropped else REFUSALS[name] if path == refused else None)
    item = fix(_with_discovery(base))
    assert item["status"] != "fixed" and "header" not in item["written"] and not _phone_was_sent(), item


def test_a_refusal_of_the_first_check_counts(base: str, fix: Any, waits: list[float]) -> None:
    _desktop_gets((200, WAIT_10))
    item = fix(_source(base), between=lambda: _desktop_gets(DROP))
    assert item["status"] == "failed" and not _phone_was_sent(), item


@pytest.mark.parametrize("status, body, refused", [
    (200, "<p>山风</p>", False), (200, "<p>请间隔 50 秒</p>", True), (200, "<p>用时 5 秒</p>", False),
    (200, "<p>" + "山风从谷口吹来。" * 100 + "请间隔 5 秒</p>", False), (200, "<script>alert('请 5 秒後再試')</script>", True), (404, "not found", False), (410, "gone", False), (302, "", True), (405, "", True), (503, "", True),
    *((200, f"<h1>{phrase}</h1>", True) for phrase in (
        "请求已被拦截", "請求已被攔截", "访问已被拦截", "訪問已被攔截", "访问被拦截", "网站防火墙", "網站防火牆", "You have been BLOCKED",
        "Request Blocked", "Your request has been blocked")),
])
def test_what_counts_as_a_refusal(status: int, body: str, refused: bool) -> None:
    assert bool(app_profiles.page_signal(status, body)) is refused


def _search_answers(*answers: Any, phone: tuple[Any, ...] = ()) -> None:
    """What `/search` answers, one after the other; the last one stays. None: the site's own answer."""
    left = {False: list(answers), True: list(phone) or [None]}

    def rule(path: str, agent: str) -> Any:
        if path != "/search":
            return None
        rest = left["iPhone" in agent]
        return rest.pop(0) if len(rest) > 1 else rest[0]

    _refuse(rule)


def test_a_changed_source_that_searches_too_soon_is_checked_once_more(base: str, fix: Any, waits: list[float]) -> None:
    _search_answers(DROP, phone=((200, WAIT_10), None))
    item = fix(_source(base))
    assert item["status"] == "fixed" and item["changes"] == ["header"] and item["interval"] == 10, item
    assert waits == [11, 11]  # before the second check, and before the last look with the old identity


def test_a_search_that_is_always_too_soon_gives_up_after_one_more(base: str, fix: Any, waits: list[float]) -> None:
    _search_answers(DROP, phone=((200, WAIT_10),))
    item = fix(_source(base))
    assert item["status"] == "failed" and waits == [11] and "header" not in item["written"], item


@pytest.mark.parametrize("last, status", [(DROP, "fixed"), ((200, WAIT_10), "failed")])
def test_the_last_look_with_the_old_identity_waits_too(base: str, fix: Any, waits: list[float], last: Any, status: str) -> None:
    def rule(path: str, agent: str) -> Any:
        if "iPhone" in agent or path != "/search":
            return None
        if not _phone_was_sent():
            return DROP
        later = [a for p, a in _Site.log if p == "/search"]
        return (200, WAIT_10) if "iPhone" in later[-2] else last

    _refuse(rule)
    item = fix(_source(base))
    assert item["status"] == status and waits == [11] and ("header" in item["written"]) is (status == "fixed"), item


def test_only_the_strict_wording_is_waited_for(base: str, waits: list[float]) -> None:
    for notice in ("请求太频繁，请10秒后重试", "太快了，请 5 秒后重试", "请间隔 5 秒"):
        assert app_profiles.search_interval_seconds(notice) == 0 and app_profiles.page_signal(200, notice) == "rateLimited"
        _answer(lambda _word, _count, notice=notice: f"<p>{notice}</p>")
        assert "searchInterval" not in _check(_source(base))["detail"]
    assert not waits and app_profiles.page_signal(200, WAIT_10) == "interval"
    for status, body in ((503, WAIT_10), (429, WAIT_10), (200, WAIT_120), (200, "<p>您的请求已被拦截，搜索间隔 3 秒</p>")):
        assert app_profiles.page_signal(status, body) not in ("", "interval")


@pytest.mark.parametrize("notice", [(503, WAIT_10), (200, "<p>您的请求已被拦截，搜索间隔 3 秒</p>")])
def test_an_interval_on_a_page_that_refuses_ends_it(base: str, fix: Any, waits: list[float], notice: Any) -> None:
    def rule(path: str, agent: str) -> Any:
        if "iPhone" in agent or path != "/search":
            return None
        later = [a for p, a in _Site.log if p == "/search"]
        return notice if len(later) > 1 and "iPhone" in later[-2] else DROP

    _refuse(rule)
    item = fix(_source(base))
    assert _phone_was_sent() and item["status"] == "failed" and "header" not in item["written"], item


def test_an_interval_that_was_waited_out_is_not_waited_for_again(base: str, fix: Any, waits: list[float]) -> None:
    _desktop_gets((200, WAIT_10), "/search")
    item = fix(_source(base), between=waits.clear)
    assert item["status"] == "failed" and waits == [11], item


def test_a_known_interval_is_waited_out_before_the_second_test(base: str, fix: Any, waits: list[float]) -> None:
    _desktop_gets((200, WAIT_10), "/search")

    def back() -> None:
        waits.clear()
        _refuse(lambda _path, _agent: None)

    item = fix(_source(base), between=back)
    assert item["status"] == "fixed" and not item["changes"] and waits == [11], item


@pytest.mark.parametrize("changes", [
    {"header": '{"user-agent":"FixtureAgent/1.0"}'}, {"header": '{"Cookie":"sid=fixture"}'}, {"header": '{"X-Token":"fixture"}'},
    {"header": '{"Referer":"{{baseUrl}}"}'}, {"header": "@js:JSON.stringify({})"}, {"header": "Referer: https://a.example.test/"},
    {"searchUrl": '/search?q={{key}},{"headers":{"User-Agent":"FixtureAgent/1.0"}}'},
])
def test_a_source_with_its_own_identity_or_anything_personal_is_left_alone(base: str, fix: Any, changes: dict[str, str]) -> None:
    _desktop_gets(DROP)
    src = _source(base, **changes)
    item = fix(src)
    assert item["status"] != "fixed" and item["written"] == src and not _phone_was_sent(), item


def test_a_site_that_is_back_by_then_keeps_the_rules(base: str, fix: Any) -> None:
    _refuse(lambda _path, _agent: None if _phone_was_sent() else DROP)
    item = fix(_source(base))
    assert _phone_was_sent() and item["status"] == "fixed" and not item["changes"] and "header" not in item["written"], item
    assert "重测恢复" in item["reason"]


def test_a_phone_that_cannot_read_a_chapter_changes_nothing(base: str, fix: Any) -> None:
    _desktop_gets(DROP)
    _Site.pages.update({f"/book/1/{n}.html": "<h1>山路</h1>" for n in range(1, 13)})
    item = fix(_source(base))
    assert _phone_was_sent() and item["status"] == "failed" and "header" not in item["written"], item


def test_the_header_gains_exactly_one_entry() -> None:
    def added(header: Any) -> Any:
        return (app_profiles.with_phone_identity({"header": header}) or {}).get("header")

    entry = f'"User-Agent":"{PHONE}"'
    assert added(None) == added("") == added(" {} ") == "{" + entry + "}"
    assert added('{"Referer":"https://a.example.test/"}') == '{"Referer":"https://a.example.test/",' + entry + "}"
    for header in ("<js>JSON.stringify({})</js>", '{"Authorization":"x"}', '{"X":"sign=1"}', "[]", '{"a":1', {"Referer": "x"}):
        assert added(header) is None, header


def test_a_repair_goes_on_with_the_word_that_found_the_book(base: str, fix: Any, monkeypatch) -> None:
    _answer(lambda word, _count: HIT if word == "斗罗大陆" else EMPTY)
    seen: list[str] = []
    checked = vsp.checking_a_repair
    monkeypatch.setattr(vsp, "checking_a_repair", lambda word="": (seen.append(word), checked(word))[1])
    _desktop_gets(DROP, "/list.html")
    item = fix(_with_discovery(base))
    assert item["status"] == "fixed" and set(seen) == {"斗罗大陆"}, item
    assert "checkKeyWord" not in item["written"]["ruleSearch"]
