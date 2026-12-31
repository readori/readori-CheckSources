"""Rules the App changed in its round R347, with the App's own cases (R347EngineFollowUpTests): which row of a table of contents is read, a
volume row whose page has no text, how long a search is waited for, and tags that lost their spaces."""
from __future__ import annotations

import json
import time
from typing import Any

import pytest
import requests

from validator import app_profiles, debug_engine, repair
from validator import validate_source_packages as vsp

SITE = "https://lighthouse.example.test"
CAPTCHA = '<script src="/js/captcha.js"></script>'
INJECTED = '<script src="/cdn-cgi/challenge-platform/scripts/main.js"></script>'
CHALLENGE = "<script>window._cf_chl_opt={}</script>"
LONG = "第一卷 山雨欲来，风满楼。" * 8


def _html(text: str) -> str:
    return f"<html><body><p>{text}</p></body></html>"


def _row(name: str, url: str, volume: bool = False) -> dict[str, Any]:
    return {"name": name, "url": url, "vol": volume}


def _toc(monkeypatch, *pages: list[dict[str, Any]], window: bool = True, toc: str = f"{SITE}/toc/1/", **rule: str) -> tuple[Any, tuple]:
    src = {"bookSourceName": "x", "bookSourceUrl": SITE, "ruleToc": {
        "chapterList": "$.list[*]", "chapterName": "$.name", "chapterUrl": "$.url", "isVolume": "$.vol", **rule}}
    answers = {toc if number == 0 else f"{SITE}/toc/{number + 1}": {"list": rows, "next": f"{SITE}/toc/{number + 2}" if number + 1 < len(pages) else ""}
               for number, rows in enumerate(pages)}
    monkeypatch.setattr(vsp, "fetch_text", lambda _session, url, **_options: (json.dumps(answers.get(url, {})), url, 200))
    runtime = vsp.make_runtime(src)
    out = vsp.resolve_toc_source(requests.Session(), src, runtime, f"{SITE}/book/1", toc, first_page_only=window)
    return runtime, (out[3], runtime.next_chapter_url.removeprefix(SITE)) if out[0] else None


# ------------------------------------------------------------------------------------------------ A: the row that is read

@pytest.mark.parametrize("window", [True, False])
@pytest.mark.parametrize("address", [
    "", "第一卷3", "#", "javascript:;", "mailto:a@example.test", "/toc/1/", f"{SITE}/toc/1/", "http://lighthouse.example.test/toc/1#list"])
def test_a_volume_row_without_a_page_is_not_read(monkeypatch, address: str, window: bool) -> None:
    rows = [_row("第一卷", address, True), _row("第一章", "/c/1"), _row("第二章", "/c/2")]
    assert _toc(monkeypatch, rows, window=window)[1] == ("第一章", "/c/2")
    assert _toc(monkeypatch, rows[:1], window=window)[1] is None


@pytest.mark.parametrize("window", [True, False])
@pytest.mark.parametrize("address", [
    "/v/1", "v1.html", "/toc/1/#/chapter/1", "/toc/1/#cid=1", '/toc/1/,{"method":"POST","body":"v=1"}', "/toc/1//", "data:text/plain,v1"])
def test_a_volume_row_with_a_page_is_read_like_a_chapter(monkeypatch, address: str, window: bool) -> None:
    runtime, sample = _toc(monkeypatch, [_row("第一卷", address, True), _row("第一章", "/c/1")], window=window)
    assert sample == ("第一卷", "/c/1") and runtime.chapter_is_volume


def test_the_toc_page_is_the_page_of_the_book_when_there_is_no_other(monkeypatch) -> None:
    rows = [_row("第一卷", "/book/1#top", True), _row("第一章", "/c/1")]
    assert _toc(monkeypatch, rows, toc=f"{SITE}/book/1")[1] == ("第一章", "/c/1")
    assert _toc(monkeypatch, rows)[1] == ("第一卷", "/c/1")


@pytest.mark.parametrize("address, toc, same", [
    ("https://a.test/t,{\"a\":1}", "https://a.test/t,{\"a\":1}", True),  # the same text
    ("https://a.test/t", "https://a.test/t,{\"a\":1}", True), ("https://a.test/t,{\"a\":1}", "https://a.test/t", False),
    ("http://a.test/t/", "https://a.test/t", True), ("https://a.test/t#卷-1_a", "https://a.test/t", True), ("https://a.test/T", "https://a.test/t", False),
])
def test_when_an_address_is_the_toc_page(address: str, toc: str, same: bool) -> None:
    runtime = vsp.make_runtime({"bookSourceUrl": "https://a.test"})
    runtime.chapter_is_volume = True
    row = vsp._TocRow(address, "第一卷", runtime, 0, 1, {}, toc)
    assert vsp._has_no_body_page(row, toc) is same
    runtime.chapter_is_volume = False
    assert not vsp._has_no_body_page(row, toc)


@pytest.mark.parametrize("window", [True, False])
def test_rows_with_one_address_are_joined_before_volume_rows_go(monkeypatch, window: bool) -> None:
    # the last of two rows with one address stays, here a chapter: the volume row before it does not take its place
    shared = [_row("第一卷", "/c/1", True), _row("第一章", "/c/1"), _row("第二章", "/c/2")]
    assert _toc(monkeypatch, shared, window=window)[1] == ("第一章", "/c/2")
    # the last one is a volume row without a page: both are gone
    gone = [_row("第一章", "/toc/1/"), _row("第一卷", "/toc/1/", True), _row("第二章", "/c/2")]
    assert _toc(monkeypatch, gone, window=window)[1] == ("第二章", "/c/2")


@pytest.mark.parametrize("window", [True, False])
def test_the_window_alone_counts_when_all_its_rows_come_again(monkeypatch, window: bool) -> None:
    chapters = [_row(f"第{n}章", f"/c/{n}") for n in range(1, 16)]
    assert _toc(monkeypatch, [_row("第一卷", "", True), *chapters, *chapters], window=window)[1] == ("第1章", "/c/2")
    # one row of the window comes again further down: only that one goes
    assert _toc(monkeypatch, [_row("最新", "/c/40"), *chapters, _row("第16章", "/c/16"), _row("第40章", "/c/40")], window=window)[1] == ("第1章", "/c/2")


def test_a_reversed_list_keeps_the_last_row_too(monkeypatch) -> None:
    rows = [_row("第三章", "/c/3"), _row("第二章", "/c/2"), _row("最新", "/c/3")]
    assert _toc(monkeypatch, rows, chapterList="-$.list[*]")[1] == ("第二章", "/c/3")
    pages = ([_row("第四章", "/c/4"), _row("第三章", "/c/3")], [_row("第二章", "/c/2"), _row("第一章", "/c/1")])
    assert _toc(monkeypatch, *pages, chapterList="-$.list[*]", nextTocUrl="$.next")[1] == ("第一章", "/c/2")


def test_a_row_the_app_leaves_out_does_not_stand_for_a_chapter(monkeypatch) -> None:
    assert _toc(monkeypatch, [_row("求票", "ftp://a.example.test/1"), _row("第一章", "/c/1"), _row("第二章", "/c/2")])[1] == ("第一章", "/c/2")


# ------------------------------------------------------------------------------------------------ A: a volume row without a text

@pytest.mark.parametrize("status, body, title, kind", [
    (403, _html("第一卷"), "第一卷", "forbidden"), (404, _html("第一卷"), "第一卷", "notFound"), (410, _html("第一卷"), "第一卷", "notFound"),
    (502, _html("第一卷"), "第一卷", "serverError"), (503, _html("第一卷") + CAPTCHA, "第一卷", "verification"), (401, _html("第一卷"), "第一卷", "login"),
    (429, _html("第一卷"), "第一卷", "rateLimited"), (200, _html("第一卷"), "第一卷", ""), (200, _html("访问过于频繁，请稍后再来"), "第一卷", "rateLimited"),
    (200, _html("抱歉，页面不存在"), "第一卷", "notFound"), (200, _html("域名出售"), "第一卷", ""), (200, _html("订阅本章"), "第一卷", ""),
    # 1: the code of a verification page, whatever the page shows
    (200, _html("第一卷") + CHALLENGE, "第一卷", "verification"),
    # 2: a demand to log in, whatever the page shows
    (200, _html("第一卷 山雨，请先登录"), "第一卷", "login"), (200, _html("第一卷 PLEASE LOG IN"), "第一卷", "login"),
    (200, _html("搜索间隔 3 秒，请先登录"), "第一卷", "login"),
    (200, _html("第一卷") + '<div style="display: none">请先登录</div>', "第一卷", ""), (200, "<script>alert('请先登录')</script>", "第一卷", ""),
    # 3: the title is there
    (200, _html("第一卷 山雨") + INJECTED, "第一卷", ""), (200, _html("您还没有登录 第一卷"), "第一卷", ""),
    (200, _html("第 一 卷 山雨") + "<div>用户名 密码 验证码</div>", " 第一卷", ""), (200, _html(LONG) + CAPTCHA, "第一卷", ""),
    # 4: a short page that shows the words of a verification
    (200, _html("请完成验证后继续访问"), "第一卷", "verification"), (200, _html("山" * 60 + "验证码"), "第一卷", "verification"),
    # 5: enough text that is about something else
    (200, _html("山雨欲来" * 15) + CAPTCHA, "第一卷", ""), (200, _html("您还没有登录。" + "山雨欲来" * 15), "第一卷", ""),
    # 6: almost no text
    (200, f"<html><body>{CAPTCHA}</body></html>", "第一卷", "verification"), (200, _html("您还没有登录"), "第一卷", "login"),
    (200, _html("稍候") + INJECTED, "第一卷", "verification"), (200, _html("山雨") + CAPTCHA, "", "verification"),
    (200, _html("山雨") + CAPTCHA, "卷", "verification"), (200, _html("山雨") + INJECTED, " ", ""), (200, _html("您还没有登录"), "", ""),
])
def test_what_an_empty_page_of_a_volume_row_is(status: int, body: str, title: str, kind: str) -> None:
    assert app_profiles.refusal_kind(status, body, title) == kind


def _site(monkeypatch, body: str, volume: bool = True, **content: str) -> dict[str, Any]:
    pages = {
        f"{SITE}/s": json.dumps({"list": [{"name": "山中客", "url": "/book/1"}]}), f"{SITE}/book/1": json.dumps({"name": "山中客"}),
        f"{SITE}/toc/1": json.dumps({"list": [_row("第一卷", "/v/1", volume), _row("第一章", "/c/1")]}), f"{SITE}/v/1": body,
    }
    monkeypatch.setattr(vsp, "fetch_text", lambda _session, url, **_options: (pages[url], url, 200))
    return {
        "bookSourceName": "x", "bookSourceUrl": SITE, "bookSourceType": 0, "enabled": True, "searchUrl": "/s",
        "ruleSearch": {"bookList": "$.list[*]", "name": "$.name", "bookUrl": "$.url"}, "ruleBookInfo": {"name": "$.name", "tocUrl": "/toc/1"},
        "ruleToc": {"chapterList": "$.list[*]", "chapterName": "$.name", "chapterUrl": "$.url", "isVolume": "$.vol"},
        "ruleContent": {"content": "id.text@text", **content}}


def test_a_volume_row_without_a_text_passes_and_says_so(monkeypatch) -> None:
    result = debug_engine.validate_one(_site(monkeypatch, _html("第一卷 山雨")))
    assert result["passed"] and result["detail"]["contentNote"] == "卷章节无正文", result
    result = debug_engine.validate_one(_site(monkeypatch, _html("第一卷 山雨"), volume=False))
    assert not result["passed"] and "contentNote" not in result["detail"]


@pytest.mark.parametrize("body, kind, group", [
    (_html("请完成验证后继续访问"), "verification", "denied"), (_html("请先登录后继续阅读"), "login", "denied"),
    (_html("访问过于频繁，请稍后再来"), "rateLimited", "rate"), (_html("抱歉，页面不存在"), "notFound", "moved")])
def test_a_volume_row_whose_page_is_refused_fails(monkeypatch, body: str, kind: str, group: str) -> None:
    result = debug_engine.validate_one(_site(monkeypatch, body))
    detail = result["detail"]
    assert result["verdict"] == "invalid" and result["failureGroupZh"] == "正文失效", result
    assert detail["contentRefusal"] == kind and detail["error"] == app_profiles.REFUSED_VOLUME_NOTES[kind] and "contentNote" not in detail
    assert repair.classify({**detail, "appVerdict": "invalid"}) == group


# ------------------------------------------------------------------------------------------------ B, C: waiting

HIDDEN = [CAPTCHA, INJECTED, '<input name="captcha" placeholder="验证码">', '<div class="login" style="display: none"><b>请先登录</b> 验证码</div>',
          "<div hidden>验证码</div>", '<p style="visibility:hidden">请先登录</p>']


@pytest.mark.parametrize("body, asks", [
    (_html("系统限制的搜索时间间隔为 3 秒，请先登录"), True), (_html("搜索间隔 3 秒，请输入验证码"), True), (_html("搜索间隔 3 秒") + CHALLENGE, True),
    ("<script>alert('搜索间隔 3 秒，请先登录')</script>", True), (_html("您还没有登录。系统限制的搜索时间间隔为 3 秒"), False),
    (_html("山" * 800 + "请先登录"), False), *((f"<html><body><p>搜索间隔 3 秒</p>{hidden}</body></html>", False) for hidden in HIDDEN)])
def test_when_a_page_wants_something_of_the_user(body: str, asks: bool) -> None:
    assert app_profiles.asks_for_user(body) is asks


@pytest.mark.parametrize("notice, waited", [
    ("系统限制的搜索时间间隔为 3 秒", [4]), ("系统限制的搜索时间间隔为 3 秒，请先登录", []), ("搜索间隔 3 秒，请输入验证码", []),
    ("您还没有登录。搜索间隔 3 秒", [4]), ("搜索间隔 30 秒", [31]), ("搜索间隔 31 秒", [])])
def test_a_search_is_waited_for_only_when_that_helps(monkeypatch, notice: str, waited: list[int]) -> None:
    waits: list[int] = []
    monkeypatch.setattr(vsp, "_wait_for_next_search", lambda seconds: waits.append(round(seconds)))
    src = _site(monkeypatch, "")
    monkeypatch.setattr(vsp, "fetch_text", lambda _session, url, **_options: (_html(notice), url, 200))
    detail = debug_engine.validate_one(src, quick_timeout=0, source_timeout=90)["detail"]
    asks = "请" in notice
    assert waits == waited and detail["error"].endswith("；网站还要求先登录或完成验证") is asks and bool(detail.get("searchNeedsUser")) is asks
    failed = {**detail, "appVerdict": "invalid"}
    assert repair.classify(failed) == ("denied" if asks else "retest" if waited else "rate")


def test_an_interval_that_needs_the_user_starts_no_second_check() -> None:
    result = {"bookSourceUrl": SITE, "bookSourceName": "x", "appVerdict": "invalid", "searchInterval": 3, "searchNeedsUser": True}
    entry = repair._failed({"results": [result]}, [(0, 1, {"bookSourceUrl": SITE, "bookSourceName": "x"})], None)[0]
    assert entry["refused"] and "interval" not in entry and entry["group"] == "denied"


@pytest.mark.parametrize("status, text, signal", [
    (200, "系统限制的搜索时间间隔为 3 秒，请先登录", "login"), (429, "系统限制的搜索时间间隔为 3 秒，请先登录", "rateLimited"),
    (200, "访问过于频繁，请先登录", "login"), (200, "您还没有登录。系统限制的搜索时间间隔为 3 秒", "interval"),
    (200, "请60秒后重试", "rateLimited"), (200, "请 5 秒后重试", "rateLimited"), (200, "120秒后再试", "rateLimited"), (200, "请间隔 3600 秒", "rateLimited"),
    (200, "没有找到相关内容，用时 3 秒", ""), (200, "请间隔 0 秒", ""), (200, "山风从谷口吹来，带着松脂的气味。" * 80 + "请60秒后重试", ""),
    (200, "山" * 900 + "请先登录", ""), (200, "山" * 900 + "订阅本章", "login")])
def test_what_a_notice_means(status: int, text: str, signal: str) -> None:
    assert app_profiles.page_signal(status, _html(text)) == signal


# ------------------------------------------------------------------------------------------------ D: tags that lost their spaces

def test_glued_block_tags_are_markup() -> None:
    for tag in ('<ptitle="x">', "<divclass=con>", "<h2class=t>", "<pclass=a1>", "<ddtitle='x'>", '<ptitle="第一章 山风">', '<divclass="a"id=b>',
                "<divid=con>", '<h1id="3">'):
        assert app_profiles.strip_html_tags(tag + "山风") == "山风", tag
    for text in ("<divid=5>", "<h1id=3>", "<pid=7>", "<pride>", '<title="Skill">', '<sid="7">', "<codename=Raven>", "if a<b=c>d", '<ptitle="x"'):
        assert app_profiles.strip_html_tags(text) == text
    started = time.perf_counter()
    app_profiles.strip_html_tags("<ptitle=" + "a=b" * 20_000)
    app_profiles.strip_html_tags("<ptitle=" * 5_000)
    assert time.perf_counter() - started < 1


@pytest.mark.parametrize("rule, box", [("#content@html", ""), ("#content@all", ""), ("#content@html", "<p></p><br>&nbsp;")])
def test_a_volume_row_that_holds_nothing_but_markup_is_an_empty_one(monkeypatch, rule: str, box: str) -> None:
    body = f"<html><body><h1>第一卷 山雨</h1><div id=content>{box}</div></body></html>"
    result = debug_engine.validate_one(_site(monkeypatch, body, content=rule))
    assert result["passed"] and result["detail"]["contentNote"] == "卷章节无正文", result
