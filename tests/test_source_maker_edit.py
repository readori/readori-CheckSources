"""R344: editing a made source on the pages already read, and rules from pasted page code.

Local fixture sites only.  ``site.log`` counts what the site was asked, so "no request" is measured, not assumed."""

from __future__ import annotations

import copy
import json
import threading
from typing import Any
from urllib.parse import quote

import pytest
import requests

import maker_fixture_site as fixture_site
from validator import source_maker as sm
from validator import source_maker_paste as sp
from validator import workbench_cli as wb

GROUPS = ("ruleSearch", "ruleExplore", "ruleBookInfo", "ruleToc", "ruleContent")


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


class Desk:
    """The front end's side: one ``RpcServer`` and what it answered."""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []
        self.done = threading.Event()
        self.server = wb.RpcServer(self._take)
        self.count = 0

    def _take(self, frame: dict[str, Any]) -> None:
        self.frames.append(frame)
        if "done" in frame:
            self.done.set()

    def job(self, method: str, **params: Any) -> dict[str, Any]:
        self.done.clear()
        self.count += 1
        self.server.handle({"id": self.count, "method": method, "params": {"interval": 0, **params}})
        refused = next((frame["error"] for frame in self.frames if frame["id"] == self.count and "error" in frame), None)
        assert refused is None, refused
        assert self.done.wait(100)
        return self.frames[-1]["done"]

    def ask(self, method: str, **params: Any) -> dict[str, Any]:
        self.count += 1
        self.server.handle({"id": self.count, "method": method, "params": params})
        for thread in list(self.server.threads):
            thread.join(60)
        answer = next(frame for frame in self.frames if frame["id"] == self.count)
        return answer["result"] if "result" in answer else answer

    def look(self, source: dict[str, Any], *fields: str) -> list[dict[str, Any]]:
        found = self.ask("make_preview", source=source, fields=list(fields))["fields"]
        return [found[field] for field in fields]


def _filled(source: dict[str, Any]) -> list[str]:
    return [f"{group}.{name}" for group in GROUPS for name in source[group] if name != "checkKeyWord"] + ["searchUrl", "exploreUrl"]


def test_break_a_rule_see_it_take_a_candidate_validate_and_export(sites) -> None:
    site = sites.start("table")
    desk = Desk()
    made = desk.job("make", url=site.base + "/")
    assert made["status"] == "pass"
    source = made["draft"]
    before = len(site.log)
    for path, shown in desk.ask("make_preview", source=source, fields=_filled(source))["fields"].items():
        assert shown["values"] and not shown["issues"] and not shown["note"], (path, shown)
    path = "ruleBookInfo.name"
    good, title = source["ruleBookInfo"]["name"], desk.look(source, path)[0]["values"]
    source["ruleBookInfo"]["name"] = "@css:.no-such-block@text"
    broken = desk.look(source, path)[0]
    assert broken["values"] == [] and [issue["code"] for issue in broken["issues"]] == ["empty"]
    offered = desk.ask("make_candidates", source=source, field=path)["candidates"]
    assert good in [cand["rule"] for cand in offered] and all(cand["values"] == title for cand in offered[:1])
    source["ruleBookInfo"]["name"] = offered[0]["rule"]
    assert desk.look(source, path)[0]["values"] == title
    assert len(site.log) == before  # previews and candidates asked the site nothing
    checked = desk.job("make_verify", source=source)
    assert checked["status"] == "pass" and checked["requests"] > made["requests"] and len(site.log) > before
    assert checked["source"] == source
    text = desk.ask("make_text", source=source)
    assert text["blockers"] == [] and json.loads(text["text"]) == [source]


def test_an_unchanged_draft_is_exported_exactly_as_the_maker_wrote_it(sites) -> None:
    desk = Desk()
    made = desk.job("make", url=sites.start("div").base + "/")
    assert desk.ask("make_text", source=made["draft"])["text"] == made["sourceText"]


@pytest.mark.parametrize("kind", ["table", "div", "api"])
def test_every_candidate_gives_on_the_site_what_the_preview_showed(sites, kind: str) -> None:
    site = sites.start(kind)
    desk = Desk()
    source = desk.job("make", url=site.base + "/")["draft"]
    before = len(site.log)
    seen = 0
    for path in _filled(source):
        found = desk.ask("make_candidates", source=source, field=path)
        ranks = [{"高": 0, "中": 1, "低": 2}[cand["confidence"]] for cand in found["candidates"]]
        assert ranks == sorted(ranks)
        for cand in found["candidates"]:
            changed = copy.deepcopy(source)
            group, _, name = path.rpartition(".")
            (changed[group] if group else changed)[name] = cand["rule"]
            shown = desk.look(changed, path)[0]
            assert shown["values"] == cand["values"] and not shown["issues"]
            assert not sm.rule_violation(path, cand["rule"])
            seen += 1
    assert seen > len(_filled(source)) and len(site.log) == before


def test_the_preview_shows_what_the_validation_reads(sites) -> None:
    desk = Desk()
    source = desk.job("make", url=sites.start("div").base + "/")["draft"]
    source["ruleBookInfo"]["name"] = "tag.h1@text"
    done = desk.job("make_verify", source=source)
    assert done["ok"]
    name, chapter = desk.look(source, "ruleBookInfo.name", "ruleToc.chapterName")
    assert any(name["values"][0] in sample for sample in done["samples"])
    assert any(chapter["values"][0] in sample for sample in done["samples"]) or source["ruleToc"].get("nextTocUrl")


def test_a_changed_address_needs_one_request_of_the_user(sites) -> None:
    site = sites.start("table")
    desk = Desk()
    source = desk.job("make", url=site.base + "/")["draft"]
    before = len(site.log)
    source["ruleSearch"]["checkKeyWord"] = "长河落雪"
    stale = desk.look(source, "ruleSearch.name")[0]
    assert "需要重新试一次" in stale["note"] and stale["values"] == [] and len(site.log) == before
    assert "需要重新试一次" in desk.ask("make_candidates", source=source, field="ruleSearch.name")["note"]
    done = desk.job("make_try", source=source, stage="search")
    assert done["ok"] and len(site.log) == before + 1
    again = desk.look(source, "ruleSearch.name")[0]
    assert again["note"] == "" and all("长河落雪" in value for value in again["values"])


def test_stages_can_be_read_from_an_address_but_only_on_this_site(sites) -> None:
    site = sites.start("table")
    desk = Desk()
    source = desk.job("make", url=site.base + "/", verify=False)["draft"]
    assert desk.job("make_try", source=source, stage="info", address="/book/3/")["pages"]["info"] == site.base + "/book/3/"
    before = len(site.log)
    away = desk.job("make_try", source=source, stage="content", address="https://elsewhere.example.test/1.html")
    assert not away["ok"] and "不在这个网站上" in away["message"] and len(site.log) == before


def test_requests_count_against_the_same_cap(sites) -> None:
    site = sites.start("table")
    desk = Desk()
    made = desk.job("make", url=site.base + "/", maxRequests=20, verify=False)
    desk.server.making.maker.fetcher.count = 20
    before = len(site.log)
    for method, extra in (("make_try", {"stage": "info"}), ("make_verify", {})):
        done = desk.job(method, source=made["draft"], maxRequests=20, **extra)
        assert not done["ok"] and "请求次数用完了" in done["message"] and len(site.log) == before
    assert desk.job("make_try", source=made["draft"], maxRequests=30, stage="info")["ok"]


def test_a_wall_met_while_trying_is_said_and_nothing_is_repeated(sites) -> None:
    walls = {"on": False}

    def route(real, method, path, query, body):
        if walls["on"]:
            return fixture_site.html(fixture_site.page("x", "<p>slow down</p>"), status=429)
        return real(method, path, query, body)

    real = fixture_site.table_site()
    site = sites.serve(lambda method, path, query, body: route(real, method, path, query, body))
    desk = Desk()
    source = desk.job("make", url=site.base + "/", verify=False)["draft"]
    walls["on"], before = True, len(site.log)
    done = desk.job("make_try", source=source, stage="info", address="/book/2/")
    assert done["status"] == "blocked" and "频繁" in done["message"] and len(site.log) == before + 1
    done = desk.job("make_verify", source=source)
    assert done["status"] == "blocked" and len(site.log) == before + 2


def test_after_a_failed_run_the_rest_can_be_written_by_hand(sites) -> None:
    real = fixture_site.table_site()

    def route(method, path, query, body):
        answer = real(method, path, query, body)
        if path.count("/") == 3 and path.endswith(".html"):  # chapter pages without anything the maker recognises
            answer = fixture_site.html('<html><body><div class="odd"><i>' + "山" * 90 + "</i></div><a href='/book/1/'>目录</a></body></html>")
        return answer

    site = sites.serve(route)
    desk = Desk()
    made = desk.job("make", url=site.base + "/book/1/")
    assert made["status"] == "failed" and made["draft"]["ruleToc"]["chapterList"] and made["sourceText"] == ""
    source = made["draft"]
    refused = desk.ask("make_text", source=source)
    assert refused["text"] == "" and "ruleContent.content" in [entry["field"] for entry in refused["blockers"]]
    assert desk.job("make_verify", source=source)["blockers"]
    source["ruleContent"]["content"] = "class.odd@html"
    shown = desk.look(source, "ruleContent.content")[0]
    assert shown["values"] and not shown["issues"]
    assert desk.ask("make_text", source=source)["blockers"] == []


def test_fields_the_run_had_nothing_for_get_candidates_from_the_page(sites) -> None:
    desk = Desk()
    source = desk.job("make", url=sites.start("table").base + "/")["draft"]
    desk.server.making.maker.considered.clear()
    for path in ("ruleToc.chapterList", "ruleToc.chapterUrl", "ruleContent.content", "ruleContent.title", "ruleBookInfo.author", "ruleSearch.name", "ruleSearch.bookList"):
        group, name = path.split(".")
        source[group][name] = "" if name != "bookList" and name != "chapterList" else source[group][name]
        found = desk.ask("make_candidates", source=source, field=path)["candidates"]
        assert found and all(cand["values"] for cand in found), path
    assert desk.ask("make_candidates", source=source, field="ruleToc.isVip")["note"]


def test_bad_rules_and_scripts_never_reach_the_site(sites) -> None:
    site = sites.start("table")
    desk = Desk()
    source = desk.job("make", url=site.base + "/", verify=False)["draft"]
    before = len(site.log)
    source["ruleBookInfo"]["name"] = f"@js:java.ajax('{site.base}/book/2/')"
    source["ruleToc"]["chapterName"] = "tag.a@txt"
    source["ruleContent"]["content"] = "id.content@html##(x"
    name, chapter, content = desk.look(source, "ruleBookInfo.name", "ruleToc.chapterName", "ruleContent.content")
    assert name["values"] == [] and len(site.log) == before
    assert chapter["issues"][0]["fix"]["rule"] == "tag.a@text" and content["issues"][0]["code"] == "regex"


def test_a_lost_process_is_picked_up_with_the_next_try(sites) -> None:
    site = sites.start("table")
    source = Desk().job("make", url=site.base + "/")["draft"]
    desk = Desk()  # a new child process
    assert "还没有这一步的网页" in desk.look(source, "ruleBookInfo.name")[0]["note"]
    assert desk.job("make_try", source=source, stage="info", address="/book/1/")["ok"]
    assert desk.look(source, "ruleBookInfo.name")[0]["values"]
    assert desk.job("make_verify", source=source)["status"] == "pass"


def test_cancelled_and_moved_runs_leave_nothing_to_edit(sites) -> None:
    site = sites.start("table")
    maker = sm.Maker(site.base + "/", interval=0, cancelled=lambda: True)
    from validator.source_maker_edit import draft_of

    assert draft_of(maker, maker.run()) is None
    assert draft_of(maker, {"status": "blocked", "blockCode": "moved"}) is None


# ---------------------------------------------------------------------------
# pasted pages
# ---------------------------------------------------------------------------

def _copy(site: Any, *paths: str, encoding: str = "utf-8") -> list[dict[str, str]]:
    pages = []
    for path in paths:
        answer = requests.get(site.base + path, timeout=10)
        answer.encoding = encoding
        pages.append({"url": site.base + path, "text": answer.text})
    return pages


def test_pasted_pages_give_the_rules_the_online_run_makes(sites) -> None:
    site = sites.start("table")
    online = Desk().job("make", url=site.base + "/")["draft"]
    word = quote(online["ruleSearch"]["checkKeyWord"])
    pages = _copy(site, f"/search?searchkey={word}", "/book/1/", "/book/1/1.html", "/book/1/2.html")
    before = len(site.log)
    desk = Desk()
    done = desk.job("make_paste", pages=pages)
    assert done["status"] == "unverified" and done["requests"] == 0 and len(site.log) == before
    assert [page["stage"] for page in done["pasted"]] == ["search", "info", "content", "content"]
    draft = done["draft"]
    assert draft["searchUrl"] == online["searchUrl"]
    for group in ("ruleSearch", "ruleBookInfo", "ruleToc", "ruleContent"):
        assert draft[group] == online[group], group
    assert "未联网验证" in draft["bookSourceComment"] and done["sourceText"] == ""
    assert not desk.look(draft, "ruleSearch.name")[0]["note"]
    checked = desk.job("make_verify", source=draft)  # only now, and only because it was asked for
    assert checked["status"] == "pass" and "未联网验证" not in checked["source"]["bookSourceComment"]
    assert len(site.log) > before


def test_separate_toc_posted_search_and_gbk(sites) -> None:
    site = sites.start("div")
    online = Desk().job("make", url=site.base + "/")["draft"]
    pages = _copy(site, "/novel/1.html", "/novel/1/chapters.html", "/novel/1/1.html", encoding="gb18030")
    answer = requests.post(site.base + "/e/search/", data={"show": b"title", "keyboard": online["ruleSearch"]["checkKeyWord"].encode("gbk")}, timeout=10)
    answer.encoding = "gb18030"
    done = Desk().job("make_paste", pages=[{"url": site.base + "/e/search/", "text": answer.text}, *pages])
    assert [page["stage"] for page in done["pasted"]] == ["search", "info", "toc", "content"] and done["problems"] == []
    for key in ("searchUrl", "ruleSearch", "ruleBookInfo", "ruleToc"):
        assert done["draft"][key] == online[key], key


def test_one_chapter_alone_gives_the_rules_of_the_text(sites) -> None:
    desk = Desk()
    done = desk.job("make_paste", pages=_copy(sites.start("table"), "/book/1/1.html"))
    assert done["draft"]["ruleContent"]["content"] == "@css:#content@html" and done["status"] == "unverified"
    assert desk.look(done["draft"], "ruleContent.content")[0]["values"]
    assert desk.ask("make_text", source=done["draft"])["blockers"]


def test_pages_that_do_not_lead_to_each_other_still_give_rules(sites) -> None:
    site = sites.start("div")
    pages = _copy(site, "/novel/1.html", "/novel/2/chapters.html", encoding="gb18030")
    done = Desk().job("make_paste", pages=pages)
    assert done["draft"]["ruleBookInfo"]["tocUrl"] and done["draft"]["ruleToc"]["chapterList"]
    assert any("请核对" in problem for problem in done["problems"])


@pytest.mark.parametrize("text, note", [
    ("<html><head><title>x</title></head><body><div id='app'></div><script src='/a.js'></script></body></html>", "元素"),
    ("<html><body><form><p>请输入验证码</p><input name='captcha'><img src='/captcha.png'></form></body></html>", "验证"),
    ("<html><body><form><input name='user'><input type='password' name='pw'></form></body></html>", "登录"),
])
def test_pages_without_content_are_explained(text: str, note: str) -> None:
    done = Desk().job("make_paste", pages=[{"url": "https://books.example.test/1.html", "text": text}])
    assert done["status"] == "failed" and note in done["pasted"][0]["note"] and done["requests"] == 0


def test_json_answers() -> None:
    home = "https://books.example.test"
    chapters = {"data": {"chapters": [{"cid": 900 + n, "title": f"第{n}章 渡口"} for n in range(1, 9)]}}
    pages = [
        {"url": f"{home}/api/search?q=%E5%B1%B1%E6%B5%B7&page=1&token=abcdef0123456789abcdef",
         "text": json.dumps({"data": {"list": [{"name": "山海旧事", "author": "林一", "url": "/api/book/7"}, {"name": "山海新事", "author": "周二", "url": "/api/book/8"}]}})},
        {"url": f"{home}/api/book/7", "text": json.dumps({"data": {"name": "山海旧事", "author": "林一", "intro": "一段旧事"}})},
        {"url": f"{home}/api/book/7/chapters", "text": json.dumps(chapters)},
        {"url": f"{home}/api/book/7/read/901", "text": json.dumps({"data": {"content": "风从渡口吹来，他没有回头。" * 20}})}]
    done = Desk().job("make_paste", pages=pages)
    draft = done["draft"]
    assert [page["stage"] for page in done["pasted"]] == ["search", "info", "toc", "content"]
    assert draft["searchUrl"] == home + "/api/search?q={{key}}&page={{page}}"  # without the token
    assert draft["ruleSearch"]["bookUrl"] == "$.url" and draft["ruleBookInfo"]["name"] == "$.data.name"
    assert draft["ruleToc"] == {"chapterList": "$.data.chapters[*]", "chapterName": "$.title", "chapterUrl": home + "/api/book/7/read/{{$.cid}}"}
    assert draft["ruleContent"]["content"] == "$.data.content"


@pytest.mark.parametrize("url, charset, template, word", [
    ("https://a.test/s?q=%E5%B1%B1", "utf-8", "https://a.test/s?q={{key}}", "山"),
    ("https://a.test/s?wd=%C9%BD&p=1", "gbk", 'https://a.test/s?wd={{key}}&p={{page}},{"charset":"gbk"}', "山"),
    ("https://a.test/s?sid=8f3a2b1c9d8e7f6a5b4c&type=1&searchkey=lantern", "utf-8", "https://a.test/s?type=1&searchkey={{key}}", "lantern"),
    ("https://a.test/search/%E5%B1%B1.html", "utf-8", "https://a.test/search/{{key}}.html", "山"),
    ("https://a.test/search/lantern/", "utf-8", "https://a.test/search/{{key}}/", "lantern"),
    ("https://a.test/e/search/index.php", "utf-8", "", ""),
    ("https://a.test/list?id=3", "utf-8", "", ""),
])
def test_the_search_address_comes_from_a_result_page(url: str, charset: str, template: str, word: str) -> None:
    assert sp.search_template(url, charset) == (template, word)


def test_a_search_page_whose_address_says_nothing_asks_for_one(sites) -> None:
    site = sites.start("table")
    page = _copy(site, f"/search?searchkey={quote('长河')}")[0]  # one book found
    bare = {"url": site.base + "/result.html", "text": page["text"].replace("<form", "<div").replace("</form", "</div"), "stage": "search"}
    desk = Desk()
    done = desk.job("make_paste", pages=[bare])
    assert done["status"] == "failed" and "详情页" in done["message"]  # which link is the book is a guess without the word
    done = desk.job("make_paste", pages=[bare, _copy(site, "/book/2/")[0] | {"text": _copy(site, "/book/2/")[0]["text"].replace("<form", "<div")}])
    assert done["needsSearchUrl"] and done["draft"]["searchUrl"] == "" and done["draft"]["ruleSearch"]["bookList"]
    done = desk.job("make_paste", pages=[bare], searchUrl=site.base + f"/find?kw={quote('长河')}&uid=12345")
    assert done["draft"]["searchUrl"] == site.base + "/find?kw={{key}}" and not done["needsSearchUrl"]


def test_a_blocked_run_goes_on_with_a_pasted_page(sites) -> None:
    real = fixture_site.table_site()
    walls = {"on": True}

    def route(method, path, query, body):
        if walls["on"] and path.count("/") == 3 and path.endswith(".html"):
            return fixture_site.html(fixture_site.page("x", "<form><input name='user'><input type='password' name='pw'></form>"))
        return real(method, path, query, body)

    site = sites.serve(route)
    desk = Desk()
    made = desk.job("make", url=site.base + "/")
    assert made["status"] == "blocked" and made["blockCode"] == "login" and made["sourceText"] == ""
    source = made["draft"]
    assert source["ruleBookInfo"]["name"] and source["ruleToc"]["chapterList"] and not source["ruleContent"]
    source["ruleBookInfo"]["name"] = "tag.h1@text"  # an edit of the user
    walls["on"] = False
    chapter = _copy(site, "/book/1/1.html")
    before = len(site.log)
    done = desk.job("make_paste", source=source, pages=chapter)
    assert len(site.log) == before and done["requests"] == made["requests"]
    merged = done["draft"]
    assert merged["ruleContent"]["content"] == "@css:#content@html"
    assert merged["ruleBookInfo"]["name"] == "tag.h1@text" and merged["ruleToc"] == source["ruleToc"]
    assert desk.look(merged, "ruleBookInfo.name", "ruleToc.chapterName", "ruleContent.content")[2]["values"]
    assert desk.job("make_verify", source=merged)["requests"] > made["requests"]


@pytest.mark.parametrize("pages, reason", [
    ([], "至少一页"), ([{"url": "", "text": "x"}], "网址"), ([{"url": "abc", "text": "x"}], "网址"), ([{"url": "https://a.test/", "text": " "}], "代码"),
    ([{"url": "https://a.test/", "text": "x" * (sm.MAX_PAGE_BYTES + 1)}], "3 MB"),
    ([{"url": "https://a.test/", "text": "x"}, {"url": "https://b.test/", "text": "x"}], "第 2 页"),
])
def test_unusable_pastes_are_refused_at_once(pages: list[dict[str, str]], reason: str) -> None:
    desk = Desk()
    desk.server.handle({"id": 1, "method": "make_paste", "params": {"pages": pages}})
    assert reason in desk.frames[0]["error"] and desk.server.job is None


def test_nothing_executable_or_personal_of_a_pasted_page_gets_into_the_source(sites) -> None:
    site = sites.start("table")
    page = _copy(site, "/sort/1/")[0]
    page["text"] = page["text"].replace('href="/sort/2/"', 'href="/sort/2/?token=abcdef0123456789abcdef"').replace(">历史<", ">{{java.ajax(1)}}<")
    page["url"] += "?uid=12345"
    draft = Desk().job("make_paste", pages=[page])["draft"]
    text = json.dumps(draft, ensure_ascii=False)
    assert draft["ruleExplore"]["bookList"] and not sm.source_violations(draft)
    assert "token" not in text and "java.ajax" not in text and "uid" not in text


def test_a_page_pasted_later_leaves_what_the_user_changed_or_cleared(sites) -> None:
    site = sites.start("table")
    desk = Desk()
    made = desk.job("make_paste", pages=_copy(site, "/book/1/", "/book/1/1.html"))
    auto, source = made["draft"], copy.deepcopy(made["draft"])
    source["ruleContent"]["content"] = "@css:body@html"  # changed
    source["ruleBookInfo"]["author"] = ""  # cleared
    source["ruleToc"]["chapterName"] = ""
    other = _copy(site, "/book/1/2.html")[0]
    other["text"] = other["text"].replace('id="content"', 'id="story"')
    other["url"] = made["pages"]["content"]
    done = desk.job("make_paste", source=source, auto=auto, pages=[other])
    merged = done["draft"]
    assert merged["ruleContent"]["content"] == "@css:body@html" and merged["ruleBookInfo"]["author"] == "" == merged["ruleToc"]["chapterName"]
    assert done["auto"]["ruleContent"]["content"] == "@css:#story@html" and done["kept"] == ["ruleContent.content"]
    assert "你改过的 1 处没有动" in done["message"] and "候选" in done["message"]
    offered = [cand["rule"] for cand in desk.ask("make_candidates", source=merged, field="ruleContent.content")["candidates"]]
    assert "@css:#story@html" in offered
    source["ruleContent"]["content"] = auto["ruleContent"]["content"]  # back to the generated rule: no longer the user's own
    again = desk.job("make_paste", source=source, auto=auto, pages=[other])
    assert again["draft"]["ruleContent"]["content"] == "@css:#story@html" and again["kept"] == []


def test_a_page_that_cannot_be_used_is_not_said_to_be_used(sites) -> None:
    site = sites.start("table")
    desk = Desk()
    source = desk.job("make_paste", pages=_copy(site, "/book/1/", "/book/1/1.html"))["draft"]
    wall = {"url": site.base + "/book/1/3.html", "text": "<html><body><form><input name='user'><input type='password' name='pw'></form></body></html>"}
    done = desk.job("make_paste", source=source, auto=source, pages=[wall])
    assert done["used"] is False and done["draft"] == source and "已经用上" not in done["message"] and done["pasted"][0]["note"]


@pytest.mark.parametrize("query, stage", [
    ("wd=%E5%B1%B1%E6%B5%B7", "search"), ("q=lantern", "search"), ("bookname=lantern", "search"),
    ("typename=xuanhuan", "explore"), ("keyid=12", "explore"), ("wd=", "explore"), ("page=2", "explore"),
])
def test_a_result_page_is_known_by_the_name_of_its_word(query: str, stage: str) -> None:
    rows = json.dumps({"list": [{"name": "山海旧事", "url": "/b/7"}, {"name": "山海新事", "url": "/b/8"}]})
    page = {"url": "https://books.example.test/data?" + query, "text": rows}
    assert Desk().job("make_paste", pages=[page])["pasted"][0]["stage"] == stage


def test_half_an_address_does_not_take_the_other_previews_down(sites) -> None:
    site = sites.start("table")
    desk = Desk()
    source = desk.job("make_paste", pages=_copy(site, "/book/1/", "/book/1/1.html"))["draft"]
    for field in ("searchUrl", "exploreUrl", "bookSourceUrl"):
        half = {**source, field: "http://["}
        look = desk.look(half, field, "ruleBookInfo.name")
        assert look[1]["values"], field
    lost = Desk().look({**source, "bookSourceUrl": "http://["}, "ruleBookInfo.name")[0]  # and no run to look at
    assert lost["values"] == [] and "书源网址" in lost["note"]


def test_a_script_without_an_end_is_said_to_take_too_long(sites) -> None:
    pytest.importorskip("quickjs")
    site = sites.start("table")
    desk = Desk()
    source = desk.job("make_paste", pages=_copy(site, "/book/1/", "/book/1/1.html"))["draft"]
    source["ruleToc"]["chapterList"] = "@js:while(true){}"
    looks = desk.look(source, "ruleToc.chapterName", "ruleToc.chapterList", "ruleBookInfo.name")
    assert [issue["code"] for issue in looks[1]["issues"]] == ["endless"] and "太久" in looks[1]["issues"][0]["text"]
    assert "太久" in looks[0]["note"] and not looks[0]["issues"]  # not run again: it would wait as long
    assert looks[2]["values"]


def test_requests_already_used_still_count_after_a_lost_process(sites) -> None:
    site = sites.start("table")
    source = Desk().job("make", url=site.base + "/")["draft"]
    before = len(site.log)
    done = Desk().job("make_try", source=source, stage="info", address=site.base + "/book/1/", maxRequests=20, usedRequests=20)
    assert done["requests"] == 20 and "用完" in done["message"] and len(site.log) == before
    done = Desk().job("make_try", source=source, stage="info", address=site.base + "/book/1/", maxRequests=20, usedRequests=7)
    assert done["ok"] and done["requests"] == 7 + len(site.log) - before


def test_a_header_the_app_can_read_does_not_stop_the_export() -> None:
    source = {"bookSourceUrl": "https://books.example.test", "bookSourceName": "x", "searchUrl": "/s?q={{key}}",
              "ruleSearch": {"bookList": "li", "name": "a@text", "bookUrl": "a@href"}, "ruleBookInfo": {"name": "h1@text"},
              "ruleToc": {"chapterList": "li", "chapterName": "a@text", "chapterUrl": "a@href"}, "ruleContent": {"content": "#c@html"}}
    for header in ("{'User-Agent': 'Reader/1.0'}", '{"User-Agent": "Reader/1.0"}', "User-Agent: Reader/1.0\nReferer: https://books.example.test/"):
        assert Desk().ask("make_text", source={**source, "header": header})["blockers"] == [], header
    blockers = Desk().ask("make_text", source={**source, "header": '{"User-Agent": "Reader/1.0"'})["blockers"]
    assert [entry["field"] for entry in blockers] == ["header"] and "格式" not in blockers[0]["text"][:2] and len(blockers[0]["text"]) > 6
