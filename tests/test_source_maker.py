"""R326: source_maker -- one URL in, one verified book source out.

Everything runs against the local fixture sites of ``maker_fixture_site`` (made-up names, 127.0.0.1 only); no
external network.  Each end-to-end case lets the maker analyse a site and then checks the generated source again with
the batch validator (``debug_engine.validate_one``).
"""

from __future__ import annotations

import copy
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

import maker_fixture_site as fixture_site
import source_validator_cli
from validator import debug_engine
from validator import net_guard
from validator import source_maker as sm
from validator import source_maker_cli as smc
from validator import workbench_cli as wb

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module", autouse=True)
def _allow_loopback():
    patch = pytest.MonkeyPatch()
    patch.setenv("READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK", "1")
    yield
    patch.undo()


@pytest.fixture
def site():
    """``site(kind)`` starts a fixture site and returns ``SimpleNamespace(base, log)``; all are stopped afterwards."""
    stops = []

    def start(kind: str) -> SimpleNamespace:
        base, stop, log = fixture_site.start(kind)
        stops.append(stop)
        return SimpleNamespace(base=base, log=log)

    yield start
    for stop in stops:
        stop()


def make(url: str, **options):
    options.setdefault("interval", 0)
    return sm.make_source(url, **options)


def stage(result: dict, name: str) -> dict:
    return next(item for item in result["stages"] if item["stage"] == name)


def rule(result: dict, field: str) -> dict:
    return next(item for item in result["rules"] if item["field"] == field)


def page_of(html: str, url: str = "http://127.0.0.1:9/book/7/") -> sm.Page:
    return sm.Page(url=url, final_url=url, status=200, text=html)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("127.0.0.1:8080/a", "https://127.0.0.1:8080/a"),
    ("  http://127.0.0.1:8080/a#top ", "http://127.0.0.1:8080/a"),
    ("HTTPS://LOCALHOST/x?y=1", "HTTPS://LOCALHOST/x?y=1"),
])
def test_normalize_input_url_accepts_plain_addresses(raw: str, expected: str) -> None:
    assert sm.normalize_input_url(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "ftp://127.0.0.1/a", "file:///c:/x", "http://", "not a url",
                                 "http://" + "user:pw@" + "127.0.0.1/", "javascript:alert(1)", "http://127.0.0.1:99999999/"])
def test_normalize_input_url_rejects_everything_else(raw: str) -> None:
    with pytest.raises(ValueError):
        sm.normalize_input_url(raw)


def test_same_site_means_same_registrable_domain_or_same_local_host_and_port() -> None:
    assert sm.same_site("https://www.books.test/a", "https://m.books.test/b")
    assert not sm.same_site("https://www.books.test/a", "https://www.other.test/a")
    # a two-level public suffix is not a site: the label in front of it decides (made-up labels, nothing is fetched)
    first, second = "readori-fixture-one" + ".com.cn", "readori-fixture-two" + ".com.cn"
    assert sm.base_domain("www." + first) == first and sm.base_domain("m." + second) == second
    assert sm.same_site("https://" + "www." + first + "/", "http://" + "api." + first + "/x")
    assert not sm.same_site("https://" + first + "/", "https://" + second + "/")
    assert sm.same_site("http://127.0.0.1:8000/a", "http://127.0.0.1:8000/b")
    assert not sm.same_site("http://127.0.0.1:8000/a", "http://127.0.0.1:8001/a")
    assert not sm.same_site("http://127.0.0.1:8000/a", "http://127.0.0.2:8000/a")


@pytest.mark.parametrize("suffix", ["github.io", "gitlab.io", "pages.dev", "workers.dev", "netlify.app", "vercel.app",
                                    "gd.cn", "bj.cn", "sh.cn", "zj.cn", "ac.cn", "org.tw", "ne.jp", "co.nz", "com.br"])
def test_tenants_of_a_public_suffix_are_different_sites(suffix: str) -> None:
    # hosting platforms and regional registries hand out sub-domains to unrelated owners (made-up labels, no request)
    one, two = "readori-fixture-one." + suffix, "readori-fixture-two." + suffix
    assert suffix in sm.PUBLIC_SUFFIXES
    assert sm.base_domain("www." + one) == one and sm.base_domain(two) == two
    assert sm.same_site("https://" + "www." + one + "/a", "https://" + "m." + one + "/b")
    assert not sm.same_site("https://" + one + "/", "https://" + two + "/")
    assert not sm.same_site("https://" + one + "/", "https://" + suffix + "/")  # the platform itself is not the tenant


def test_url_shapes_group_book_links() -> None:
    assert sm.url_shape("http://h/book/123/45.html?id=6") == "/book/{n}/{n}.html?id"
    assert sm.slug_shape("http://h/novel/some-title.html") == "/novel/{s}.html"
    numbered = sm.BookShape.of("http://h/book/12/")
    assert numbered.kind == "num" and numbered.matches("http://h/book/9981/") and not numbered.matches("http://h/sort/3/")
    named = sm.BookShape.of("http://h/works/quiet-river")
    assert named.kind == "slug" and named.matches("http://h/works/other-tale") and not named.matches("http://h/works/a/b")


@pytest.mark.parametrize("title, number", [
    ("第12章 风起", 12), ("第一百二十三章", 123), ("第十章 归来", 10), ("第二十回", 20), ("Chapter 7", 7),
    ("3. 夜行", 3), ("楔子", None),
])
def test_chapter_number_reads_arabic_and_chinese_numerals(title: str, number: int | None) -> None:
    assert sm._chapter_number(title) == number


def test_descending_detection_needs_a_clear_trend() -> None:
    assert sm._is_descending([24, 23, 22, 21, 20])
    assert not sm._is_descending([1, 2, 3, 4, 5])
    assert not sm._is_descending([5, 1, 4, 2, 3])


def test_suffix_pattern_generalises_brackets_and_separators_only() -> None:
    bracket = sm._suffix_pattern(" (某某作者)")
    assert re.sub(bracket, "", "另一本书 (别的作者)") == "另一本书"
    separator = sm._suffix_pattern(" - 某某作者")
    assert re.sub(separator, "", "另一本书 - 别人") == "另一本书"
    fixed = sm._suffix_pattern("最新章节")
    assert re.sub(fixed, "", "另一本书最新章节") == "另一本书" and re.sub(fixed, "", "另一本书全文阅读") == "另一本书全文阅读"


@pytest.mark.parametrize("status, html, code", [
    (503, "<html><title>Just a moment...</title><div id='cf-challenge-running'>Checking your browser</div></html>", "challenge"),
    (429, "<html>slow down</html>", "rate_limited"),
    (404, "<html>nothing here</html>", "not_found"),
    (200, "<html><body><form><input name='code'><img src='/captcha.png'>请输入验证码</form></body></html>", "captcha"),
    (200, "<html><body><form>账号<input name='u'>密码<input type='password' name='p'></form></body></html>", "login"),
    (200, "<html><body><div id='app'></div><script src='/app.js'></script></body></html>", "js_render"),
])
def test_detect_block_names_what_stops_the_tool(status: int, html: str, code: str) -> None:
    page = sm.Page(url="http://127.0.0.1:9/", final_url="http://127.0.0.1:9/", status=status, text=html)
    found = sm.detect_block(page)
    assert found is not None and found[0] == code and re.search(r"[\u4e00-\u9fff]", found[1])


def test_detect_block_leaves_an_ordinary_page_alone() -> None:
    links = "".join(f'<li><a href="/book/{n}/">第{n}本书的名字</a></li>' for n in range(1, 30))
    html = f"<html><body><form action='/s'><input name='q'><input type='password' name='p'></form><ul>{links}</ul></body></html>"
    assert sm.detect_block(page_of(html, "http://127.0.0.1:9/")) is None


def test_unique_selector_prefers_ids_and_stable_classes() -> None:
    html = ('<html><body><div class="wrap"><div class="css-1q2w3e4 intro-box"><p id="intro">简介</p></div>'
            '<div class="row"><span class="author">某人</span></div><div class="row"><span>别的</span></div></div></body></html>')
    page = page_of(html)
    soup = page.soup
    assert sm.unique_selector(soup, soup.find(id="intro")) == ("#intro", "id")
    author = sm.unique_selector(soup, soup.find("span", class_="author"))
    assert author is not None and author[0] == "span.author" and author[1] == "class"
    box = sm.unique_selector(soup, soup.find("div", class_="intro-box"))
    assert box is not None and "css-1q2w3e4" not in box[0] and "intro-box" in box[0]  # hashed class names are skipped


def test_title_source_finds_the_title_inside_a_card_link() -> None:
    html = ('<html><body><a id="card" href="/book/1/" title="整张卡片"><img src="/c.jpg" alt="">'
            '<span class="book-title">山间小记</span><span class="meta">1234 人读过</span></a>'
            '<a id="plain" href="/book/2/">平常的链接</a><a id="pic" href="/book/3/"><img src="/d.jpg" alt="只有图片"></a></body></html>')
    soup = page_of(html).soup
    element, attribute, text = sm.title_source(soup.find(id="card"))
    assert (element.name, attribute, text) == ("span", "text", "山间小记")
    assert sm.title_source(soup.find(id="plain"))[1:] == ("text", "平常的链接")
    assert sm.title_source(soup.find(id="pic"))[1:] == ("alt", "只有图片")


def test_chapter_cluster_ignores_page_numbers_and_cover_cards() -> None:
    pager = "".join(f'<a href="/list?page={n}">{n}</a>' for n in range(2, 40))
    cards = "".join(f'<li><a href="/list/b{n}"><img src="/c{n}.jpg"></a><p><a href="/list/b{n}">第{n}本书名</a></p></li>'
                    for n in range(1, 13))
    catalogue = page_of(f"<html><body><ol>{cards}</ol><nav class='pagination'>{pager}</nav></body></html>",
                        "http://127.0.0.1:9/list")
    assert sm.find_chapter_cluster(catalogue) is None
    assert sm.classify_page(catalogue)[0] == "list"
    chapters = "".join(f'<dd><a href="/book/7/{n}.html">第{n}章 标题{n}</a></dd>' for n in range(1, 31))
    book = page_of(f"<html><body><h1>书名</h1><dl>{chapters}</dl></body></html>")
    cluster = sm.find_chapter_cluster(book)
    assert cluster is not None and len(cluster.items) == 30 and not cluster.reversed_order
    assert sm.classify_page(book)[0] == "book"


def test_content_block_is_the_prose_not_the_navigation() -> None:
    prose = "".join(f"<p>这是第{n}段正文，写得不长不短，刚好够用来判断哪一块是正文。</p>" for n in range(1, 12))
    links = "".join(f'<a href="/book/{n}/">推荐的书{n}</a>' for n in range(1, 25))
    html = (f'<html><body><div class="nav">{links}</div><div id="chaptercontent">{prose}</div>'
            f'<div class="bar"><a href="/book/7/1.html">上一章</a><a href="/book/7/">目录</a><a href="/book/7/3.html">下一章</a></div>'
            f"</body></html>")
    page = page_of(html, "http://127.0.0.1:9/book/7/2.html")
    block = sm.find_content_block(page)
    assert block is not None and block.el.get("id") == "chaptercontent"
    assert sm.classify_page(page)[0] == "chapter"


# ---------------------------------------------------------------------------
# end to end: sites the tool can finish
# ---------------------------------------------------------------------------

def _assert_verified(result: dict, site_log: list, *, search: bool = True) -> dict:
    assert result["status"] == "pass" and result["ok"] and result["usable"], sm.render_report(result)
    assert result["appVersion"] == sm.app_profiles.APP_VERSION
    assert result["requests"] <= result["maxRequests"] == sm.DEFAULT_MAX_REQUESTS
    assert len(site_log) == result["requests"]  # every request, the validation's included, is counted
    assert all("Chrome/" in entry["ua"] for entry in site_log)  # the same browser-like header the source carries
    for name in ("explore", "info", "toc", "content", "verify"):
        assert stage(result, name)["status"] in ("ok", "warn"), (name, stage(result, name))
    assert stage(result, "search")["status"] == ("ok" if search else "fail")
    source = result["source"]
    for key in ("bookSourceUrl", "bookSourceName", "ruleBookInfo", "ruleToc", "ruleContent", "header"):
        assert source.get(key), key
    assert source["bookSourceGroup"] == "规则生成" and source["enabled"] is True
    assert json.loads(source["header"])["User-Agent"].startswith("Mozilla/5.0")
    # the generated source passes the batch validator on its own, too
    again = debug_engine.validate_one(copy.deepcopy(source), quick_timeout=8, source_timeout=30)
    assert again["passed"], again.get("failureReason")
    return source


def test_table_site_from_the_home_page(site) -> None:
    table = site("table")
    result = make(table.base + "/")
    source = _assert_verified(result, table.log)
    assert result["site"] == {"name": "墨池书屋", "origin": table.base, "charset": "utf-8", "type": "文字", "inputKind": "list"}
    assert source["searchUrl"] == table.base + "/search?searchkey={{key}}"
    assert source["ruleSearch"]["checkKeyWord"] == "青石巷的灯"
    explore = source["exploreUrl"].splitlines()
    assert explore == [f"{name}::{table.base}/sort/{number}/{{{{page}}}}/" for name, number in fixture_site.CATEGORIES]
    info = source["ruleBookInfo"]
    assert info["name"] == '@css:meta[property="og:novel:book_name"]@content'
    assert info["author"] == '@css:meta[property="og:novel:author"]@content' and "tocUrl" not in info
    toc = source["ruleToc"]
    assert toc["chapterList"].endswith("dt:nth-of-type(2) ~ dd")  # the "latest chapters" block in front is skipped
    assert not toc["chapterList"].startswith("-") and "nextTocUrl" not in toc
    assert stage(result, "toc")["message"] == f"取到 {fixture_site.CHAPTER_COUNT} 个章节"
    content = source["ruleContent"]
    assert content["content"] == "@css:#content@html" and "nextContentUrl" not in content
    for line in fixture_site.AD_LINES:  # both site slogans are removed as whole lines
        assert re.escape(line) in content["replaceRegex"]
    assert source["ruleSearch"]["bookList"] == source["ruleExplore"]["bookList"]
    assert source["ruleSearch"]["author"] and source["ruleSearch"]["lastChapter"]
    assert rule(result, "ruleContent.content")["confidence"] == "高"
    assert not [item for item in result["rules"] if item["confidence"] == "低"]
    for item in result["rules"]:  # stable ids / classes, never a long positional chain
        assert item["rule"].count("nth-of-type") + item["rule"].count("nth-child") <= 1, item
        assert item["label"] and item["basis"] and re.search(r"[\u4e00-\u9fff]", item["label"])


@pytest.mark.parametrize("path, kind", [("/book/3/", "book"), ("/book/3/5.html", "chapter"), ("/sort/2/", "list")])
def test_table_site_from_other_entry_pages(site, path: str, kind: str) -> None:
    table = site("table")
    result = make(table.base + path)
    source = _assert_verified(result, table.log)
    assert result["site"]["inputKind"] == kind
    assert source["bookSourceUrl"] == table.base  # always the site, whatever page was typed in
    assert source["searchUrl"].endswith("/search?searchkey={{key}}") and "{{page}}" in source["exploreUrl"]


def test_gbk_site_with_post_search_reversed_paged_toc_and_split_chapters(site) -> None:
    div = site("div")
    result = make(div.base + "/")
    source = _assert_verified(result, div.log)
    assert result["site"]["charset"] == "gbk" and result["site"]["name"] == "听松阁"
    url, _, options = source["searchUrl"].partition(",")
    assert url == div.base + "/e/search/"
    assert json.loads(options) == {"method": "POST", "body": "keyboard={{key}}&show=title", "charset": "gbk"}
    posts = [entry for entry in div.log if entry["method"] == "POST"]
    keyword = source["ruleSearch"]["checkKeyWord"]
    assert posts and all(quote(keyword.encode("gbk")).encode("ascii") in entry["body"] for entry in posts)
    assert source["ruleSearch"]["coverUrl"].endswith("@data-original")  # lazy-loaded covers
    assert source["ruleSearch"]["author"].startswith("@css:p.author@text##")  # 「作者：」 label stripped
    info = source["ruleBookInfo"]
    assert info["tocUrl"] == "text.查看全部章节@href"  # the chapter list lives on its own page
    toc = source["ruleToc"]
    assert toc["chapterList"] == "-@css:ul.chapter-list li" and toc["nextTocUrl"] == "text.下一页@href"
    assert "倒序" in " ".join(stage(result, "toc")["samples"])
    content = source["ruleContent"]
    assert content["content"] == "@css:div.read-content@html" and content["nextContentUrl"] == "text.下一页@href"
    assert result["validation"]["detail"]["tocPagesWalked"] == 2 and result["validation"]["detail"]["contentPages"] == 2
    assert len(source["exploreUrl"].splitlines()) == 3


def test_gbk_site_from_a_chapter_page_finds_the_book_above_the_chapter_list(site) -> None:
    div = site("div")
    result = make(div.base + "/novel/4/3.html")
    source = _assert_verified(result, div.log)
    assert result["site"]["inputKind"] == "chapter"
    assert source["ruleBookInfo"]["tocUrl"] and source["ruleSearch"]["checkKeyWord"] == fixture_site.BOOKS[3][0]


def test_site_with_a_json_search_interface_and_word_style_addresses(site) -> None:
    api = site("api")
    result = make(api.base + "/")
    source = _assert_verified(result, api.log)
    assert source["searchUrl"] == api.base + "/api/search?q={{key}}"  # from the OpenSearch description
    search = source["ruleSearch"]
    assert search["bookList"] == "$.data.list[*]" and search["name"] == "$.title" and search["author"] == "$.writer"
    assert search["bookUrl"] == api.base + "/works/{{$.id}}"  # the interface has no link: built from the id
    assert source["ruleToc"] == {"chapterList": "@css:div.chapters a", "chapterName": "text", "chapterUrl": "href"}
    assert source["ruleContent"]["content"] == "@css:article@html"
    assert stage(result, "search")["message"].endswith("（数据接口）")


def test_json_interface_site_from_a_chapter_page(site) -> None:
    api = site("api")
    result = make(api.base + "/works/ninth-bell-tower/chapter-2")
    source = _assert_verified(result, api.log)
    assert source["ruleSearch"]["checkKeyWord"] == "The Ninth Bell Tower"


def test_picture_site_becomes_an_image_source(site) -> None:
    comic = site("comic")
    result = make(comic.base + "/")
    source = _assert_verified(result, comic.log)
    assert source["bookSourceType"] == 2 and result["site"]["type"] == "图片"
    assert source["ruleContent"] == {"content": "@css:#images@html"}
    assert stage(result, "content")["message"] == "取到了图片"


def test_search_behind_a_captcha_is_left_alone_and_the_rest_still_works(site) -> None:
    captcha = site("captcha")
    result = make(captcha.base + "/")
    source = _assert_verified(result, captcha.log, search=False)
    assert source["searchUrl"] == "" and "验证码" in stage(result, "search")["message"]
    assert not [entry for entry in captcha.log if entry["path"].startswith("/search")]  # the form was never submitted
    assert "搜索没做成" in result["message"] and any("验证码" in problem for problem in result["problems"])
    assert stage(result, "verify")["message"].startswith("发现 → 详情 → 目录 → 正文")


def test_site_without_search_still_gets_a_browsable_source(site) -> None:
    plain = site("nosearch")
    result = make(plain.base + "/")
    source = _assert_verified(result, plain.log, search=False)
    assert source["searchUrl"] == "" and source["exploreUrl"] and source["enabledExplore"] is True
    assert "没有找到搜索框" in stage(result, "search")["message"]


# ---------------------------------------------------------------------------
# end to end: sites the tool must stop at
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind, code, words", [
    ("challenge", "challenge", "人机验证"),
    ("login", "login", "登录"),
    ("script", "js_render", "脚本"),
])
def test_blocked_sites_stop_after_one_request_with_a_plain_reason(site, kind: str, code: str, words: str) -> None:
    blocked = site(kind)
    result = make(blocked.base + "/")
    assert (result["status"], result["blockCode"], result["ok"], result["usable"]) == ("blocked", code, False, False)
    assert words in result["message"] and result["source"] is None and sm.dumps_source(result) == ""
    assert len(blocked.log) == result["requests"] == 1  # no retry, no second address, no workaround
    assert smc.make_exit_code(result) == (wb.EXIT_INTERACTION if code in sm.STOP_BLOCK_CODES else wb.EXIT_FAIL)
    assert all(item["status"] == "skip" for item in result["stages"])
    assert result["problems"] == [result["message"]]


@pytest.mark.parametrize("kind, words", [("paywall", "付费"), ("audio", "音频")])
def test_unsupported_content_is_reported_not_guessed(site, kind: str, words: str) -> None:
    other = site(kind)
    result = make(other.base + "/")
    assert result["status"] == "failed" and not result["usable"] and sm.dumps_source(result) == ""
    assert stage(result, "content")["status"] == "fail" and words in stage(result, "content")["message"]
    assert stage(result, "verify")["status"] == "skip" and stage(result, "toc")["status"] == "ok"
    assert words in result["message"]
    assert len(other.log) <= 8  # it does not keep trying chapters behind the wall


def test_unreachable_site_and_blocked_private_network(site) -> None:
    table = site("table")
    with net_guard.network_policy_scope(False):
        result = make(table.base + "/")
    assert result["status"] == "blocked" and "内网" in result["message"] and table.log == []
    gone = make("http://127.0.0.1:9/")  # nothing listens on the discard port
    assert gone["status"] == "blocked" and gone["blockCode"] == "network" and gone["source"] is None


# ---------------------------------------------------------------------------
# limits: request cap, pacing, cancel, same site only
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cap", [4, 8, 14])
def test_request_cap_is_never_exceeded(site, cap: int) -> None:
    table = site("table")
    result = make(table.base + "/", max_requests=cap)
    assert result["maxRequests"] == cap and len(table.log) == result["requests"] <= cap
    # 4 leaves too little for the live chain; from 8 on the chain runs and passes (search is left out to afford it)
    assert result["status"] == ("partial" if cap == 4 else "pass")
    assert stage(result, "verify")["status"] == ("warn" if cap == 4 else "ok")
    assert result["requests"] == {4: 3, 8: 7, 14: 9}[cap]
    assert sm.source_violations(result["source"]) == []
    if stage(result, "search")["status"] == "fail":
        assert "上限" in stage(result, "search")["message"]  # says why, not "no results"


def test_request_cap_is_clamped_to_the_hard_limit(site) -> None:
    table = site("table")
    assert make(table.base + "/", max_requests=5000)["maxRequests"] == sm.HARD_MAX_REQUESTS <= 80
    assert make(table.base + "/", max_requests=0)["maxRequests"] == 4
    assert sm.DEFAULT_MAX_REQUESTS <= 40 and sm.DEFAULT_INTERVAL >= 0.5


def test_requests_are_spaced_by_the_interval(site) -> None:
    table = site("table")
    fetcher = sm.Fetcher(table.base + "/", max_requests=10, interval=0.25, timeout=5, cancelled=lambda: False,
                         on_fetch=lambda *_args: None)
    started = time.monotonic()
    for path in ("/", "/book/1/", "/book/1/1.html"):
        assert fetcher.get(table.base + path, stage="site").ok
    assert time.monotonic() - started >= 0.5 and len(table.log) == 3
    assert fetcher.get(table.base + "/", stage="site").ok and len(table.log) == 3  # a page is fetched once


def test_cancel_stops_between_requests_and_returns_nothing(site) -> None:
    table = site("table")
    events: list[dict] = []
    result = make(table.base + "/", on_event=events.append,
                  cancelled=lambda: sum(1 for event in events if event["kind"] == "make.fetch") >= 3)
    assert result["status"] == "cancelled" and result["source"] is None and not result["usable"]
    assert len(table.log) == result["requests"] == 3 and result["message"] == "已停止"
    assert sm.dumps_source(result) == "" and smc.make_exit_code(result) == wb.EXIT_INTERRUPTED


def test_cancel_also_stops_the_validation_chain(site) -> None:
    table = site("table")
    events: list[dict] = []
    result = make(table.base + "/", on_event=events.append,
                  cancelled=lambda: any(e["kind"] == "make.fetch" and e.get("stage") == "verify" for e in events))
    assert result["status"] == "cancelled" and result["source"] is None
    # seven requests of analysis, the first of the live chain, and then nothing: the stop is seen before the next one
    assert len(table.log) == result["requests"] == 8


def test_only_the_site_that_was_typed_in_is_fetched(site) -> None:
    table, other = site("table"), site("nosearch")
    fetcher = sm.Fetcher(table.base + "/", max_requests=10, interval=0, timeout=5, cancelled=lambda: False,
                         on_fetch=lambda *_args: None)
    page = fetcher.get(other.base + "/book/1/", stage="book")
    assert not page.ok and page.refused and "不是这个网站" in page.error
    assert other.log == [] and fetcher.count == 0 and fetcher.offsite == [other.base + "/book/1/"]


# ---------------------------------------------------------------------------
# events, report, options
# ---------------------------------------------------------------------------

def test_events_tell_the_story_in_plain_chinese(site) -> None:
    table = site("table")
    events: list[dict] = []
    result = make(table.base + "/", on_event=events.append)
    assert {event["kind"] for event in events} == {"make.stage", "make.fetch", "make.log"}
    assert all(event["text"] for event in events)
    finished = {event["stage"]: event["status"] for event in events if event["kind"] == "make.stage" and event["status"] != "running"}
    assert finished == {name: "ok" for name in ("site", "book", "info", "toc", "content", "explore", "search", "verify")}
    fetches = [event for event in events if event["kind"] == "make.fetch"]
    assert [event["count"] for event in fetches] == list(range(1, result["requests"] + 1))
    assert all(event["max"] == sm.DEFAULT_MAX_REQUESTS for event in fetches)
    report = sm.render_report(result)
    for words in ("结果：成功", "搜索", "发现", "详情", "目录", "正文", "全链路验证", "每条规则的把握", "[高]"):
        assert words in report
    exported = json.loads(sm.dumps_source(result))
    assert isinstance(exported, list) and len(exported) == 1 and exported[0] == result["source"]


def test_keyword_name_and_no_verify_options(site) -> None:
    table = site("table")
    named = make(table.base + "/", keyword="雪落长河", name="我的书屋")
    assert named["status"] == "pass" and named["source"]["bookSourceName"] == "我的书屋"
    assert named["source"]["ruleSearch"]["checkKeyWord"] == "雪落长河"
    del table.log[:]
    quick = make(table.base + "/", verify=False)
    assert quick["status"] == "partial" and quick["usable"] and stage(quick, "verify")["status"] == "skip"
    assert len(table.log) == quick["requests"] == 7 and sm.dumps_source(quick)


def test_a_failed_live_validation_switches_to_the_next_candidate_with_a_limit(site, monkeypatch) -> None:
    table = site("table")
    real = sm.Maker._validate_once
    calls: list[str] = []

    def search_fails_once(self, source, entry):
        calls.append(source["searchUrl"])
        if len(calls) == 1:
            return {"passed": False, "failedStage": "search", "message": "搜索 / 发现这一步在真实验证里没跑通", "samples": [],
                    "stages": {}, "reason": "simulated", "detail": {}}
        return real(self, source, entry)

    monkeypatch.setattr(sm.Maker, "_validate_once", search_fails_once)
    result = make(table.base + "/")
    assert calls == [table.base + "/search?searchkey={{key}}", ""]  # second try: search dropped, discovery kept
    assert result["status"] == "pass" and result["source"]["searchUrl"] == "" and result["source"]["ruleSearch"] == {}
    assert stage(result, "search")["status"] == "fail" and "搜索没做成" in result["message"]
    assert not [item for item in result["rules"] if item["field"].startswith("ruleSearch")]

    calls.clear()

    def always_fails(self, source, entry):
        calls.append("x")
        return {"passed": False, "failedStage": "content", "message": "正文这一步在真实验证里没跑通", "samples": [],
                "stages": {}, "reason": "simulated", "detail": {}}

    monkeypatch.setattr(sm.Maker, "_validate_once", always_fails)
    stubborn = make(table.base + "/")
    assert 1 <= len(calls) <= sm.MAX_VALIDATION_RUNS == 3
    assert stubborn["status"] == "partial" and stubborn["usable"] and not stubborn["ok"]
    assert stage(stubborn, "verify")["status"] == "fail" and "导入前请先看" in stubborn["message"]


# ---------------------------------------------------------------------------
# command line and rpc
# ---------------------------------------------------------------------------

def test_make_is_a_workbench_sub_command() -> None:
    assert "make" in wb.SUBCOMMANDS and "make" in source_validator_cli.WORKBENCH_COMMANDS
    assert "make" in wb.RpcServer.JOB_METHODS
    assert smc.make_exit_code({"status": "pass"}) == wb.EXIT_OK
    assert smc.make_exit_code({"status": "partial"}) == smc.make_exit_code({"status": "failed"}) == wb.EXIT_FAIL
    for code in ("captcha", "challenge", "login", "rate_limited", "forbidden"):  # the site says stop: exit code 3
        assert smc.make_exit_code({"status": "blocked", "blockCode": code}) == wb.EXIT_INTERACTION == 3
    for code in ("network", "not_found", "js_render", "moved", "charset", "no_book"):
        assert smc.make_exit_code({"status": "blocked", "blockCode": code}) == wb.EXIT_FAIL
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "HTTP 429" in readme and "退出码 3" in readme
    assert smc.make_exit_code({"status": "blocked", "blockCode": "network"}) == wb.EXIT_FAIL
    assert smc.make_exit_code({"status": "cancelled"}) == wb.EXIT_INTERRUPTED
    assert smc.default_make_out("http://127.0.0.1:8080/a").name == "127.0.0.1.readori-source.json"


def test_cli_make_writes_the_source_and_the_report(site, tmp_path: Path, capsys) -> None:
    table = site("table")
    out, report = tmp_path / "made.json", tmp_path / "report.json"
    code = wb.main(["make", table.base + "/", "--interval", "0", "--out", str(out), "--report", str(report)])
    printed = capsys.readouterr().out
    assert code == wb.EXIT_OK
    assert "▶ 打开网站" in printed and "结果：成功" in printed and str(out) in printed
    made = json.loads(out.read_text(encoding="utf-8"))
    assert isinstance(made, list) and made[0]["bookSourceUrl"] == table.base
    saved = json.loads(report.read_text(encoding="utf-8"))
    assert saved["status"] == "pass" and saved["source"] == made[0] and saved["rules"]


def test_cli_make_json_keeps_stdout_machine_readable(site, tmp_path: Path, capsys) -> None:
    table = site("table")
    code = wb.main(["make", table.base + "/book/2/", "--interval", "0", "--out", str(tmp_path / "o.json"), "--json", "--quiet"])
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert code == wb.EXIT_OK and data["exitCode"] == 0 and data["status"] == "pass" and data["out"].endswith("o.json")


def test_cli_make_exit_codes_for_blocked_and_bad_input(site, tmp_path: Path, capsys) -> None:
    blocked = site("challenge")
    out = tmp_path / "none.json"
    assert wb.main(["make", blocked.base + "/", "--interval", "0", "--out", str(out)]) == wb.EXIT_INTERACTION
    assert not out.exists() and "没有生成书源文件" in capsys.readouterr().out
    assert wb.main(["make", "not a url"]) == wb.EXIT_USAGE
    assert wb.main(["make", blocked.base + "/", "--max-requests", "500"]) == wb.EXIT_USAGE
    assert wb.main(["make", blocked.base + "/", "--block-private-network", "--out", str(out)]) == wb.EXIT_FAIL
    assert len(blocked.log) == 1


def _rpc() -> tuple[wb.RpcServer, list[dict]]:
    messages: list[dict] = []
    return wb.RpcServer(messages.append), messages


def _wait_done(messages: list[dict], request_id: int, timeout: float = 30) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for message in list(messages):
            if message.get("id") == request_id and "done" in message:
                return message["done"]
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_rpc_make_streams_events_and_returns_the_source_without_a_loaded_file(site) -> None:
    table = site("table")
    server, messages = _rpc()
    server.handle({"id": 1, "method": "make", "params": {"url": table.base + "/", "interval": 0}})
    done = _wait_done(messages, 1)
    assert {"id": 1, "result": {"started": True, "kind": "make"}} in messages
    kinds = {message["event"]["kind"] for message in messages if "event" in message}
    assert kinds == {"make.stage", "make.fetch", "make.log"}
    assert done["status"] == "pass" and done["ok"] and "结果：成功" in done["report"]
    assert json.loads(done["sourceText"])[0]["bookSourceUrl"] == table.base
    assert server.job is None
    # the text the window saves can be loaded back into the workbench as an ordinary source file
    json.dumps(done)  # the whole payload is JSON serialisable


def test_rpc_make_rejects_a_bad_url_and_can_be_cancelled(site) -> None:
    table = site("table")
    server, messages = _rpc()
    server.handle({"id": 1, "method": "make", "params": {"url": "ftp://127.0.0.1/"}})
    assert messages[-1] == {"id": 1, "error": "只支持 http:// 或 https:// 开头的网址"} and server.job is None
    server.handle({"id": 2, "method": "make", "params": {"url": table.base + "/", "interval": 0.3}})
    server.handle({"id": 3, "method": "make", "params": {"url": table.base + "/"}})
    assert {"id": 3, "error": "正在运行"} in messages
    time.sleep(0.5)
    server.handle({"id": 4, "method": "cancel", "params": {}})
    done = _wait_done(messages, 2)
    assert done["status"] == "cancelled" and done["sourceText"] == "" and len(table.log) == done["requests"] < 12


# ---------------------------------------------------------------------------
# window (static) and housekeeping
# ---------------------------------------------------------------------------

def test_workbench_has_the_make_page_and_the_batch_window_a_button() -> None:
    page = (ROOT / "workbench_maker_page.py").read_text(encoding="utf-8")
    assert 'text="规则生成"' in page and "def show_maker" in page
    for words in ('"▶ 开始生成"', '"■ 停止生成"', '"复制书源 JSON"', '"导出 JSON…"', "＋ 规则生成"):
        assert words in page, words
    assert 'self.client.send("make"' in page and "on_done=self._on_make_done" in page
    assert "不会绕过验证码" in page  # the page says what the tool will not do
    assert "on_loaded=select_new" in page  # the made source lands in the list, where its rules can be edited
    assert not re.search(r"^\s*(?:from|import)\s+validator\b", page, re.M)  # like the window: rpc only
    workbench = (ROOT / "workbench_gui.py").read_text(encoding="utf-8")
    assert "self.result_tabs.select(5)" in workbench  # the page was added after 「对比」, older tab positions hold
    # the window only hooks the page in; nothing of it is written out in the window's own file
    assert "import workbench_maker_page as maker_page" in workbench and workbench.count("if HAS_MAKER:") >= 6
    assert "＋ 规则生成" not in workbench and "make_tree" not in workbench and '"make"' not in workbench
    gui = (ROOT / "source_validator_gui.py").read_text(encoding="utf-8")
    assert "规则生成…" in gui and "_open_workbench(maker=True)" in gui and "if maker_available():" in gui
    cli = (ROOT / "validator" / "workbench_cli.py").read_text(encoding="utf-8")
    assert "source_maker_cli" in cli and "def cmd_make" not in cli and "make_source(" not in cli


def test_build_scripts_and_the_readme_know_the_maker() -> None:
    assert r"validator\source_maker.py" in (ROOT / "verify_standalone.ps1").read_text(encoding="utf-8")
    build = (ROOT / "build_windows.ps1").read_text(encoding="utf-8")
    assert "validator.source_maker_cli" in build and "workbench_maker_page" in build and build.count("--add-data") == 3  # icons (2), page files (1)
    assert "Test-Path" in build.split("validator.source_maker_cli")[0].splitlines()[-2]  # bundled only when present
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "规则生成" in readme and "source_validator_cli.py make" in readme
    for name in ("validator/source_maker.py", "validator/source_maker_cli.py", "workbench_maker_page.py"):
        assert name in readme and (ROOT / name).is_file()  # the README names the files of the optional add-on


def test_no_real_site_appears_in_the_maker_files() -> None:
    allowed = {"127.0.0.1", "localhost", "a9.com"}  # a9.com: the OpenSearch XML namespace, not a site that is fetched
    for path in (ROOT / "validator" / "source_maker.py", ROOT / "validator" / "source_maker_cli.py",
                 ROOT / "workbench_maker_page.py", ROOT / "tests" / "maker_fixture_site.py", Path(__file__),
                 ROOT / "tests" / "test_source_maker_guard.py", ROOT / "tests" / "test_source_maker_optional.py"):
        text = path.read_text(encoding="utf-8")
        hosts = {host.lower() for host in re.findall(r"https?://([A-Za-z0-9][A-Za-z0-9.-]*)", text)}
        hosts = {host for host in hosts if not host.endswith((".test", ".invalid", ".example"))
                 and host not in ("h", "example.com") and not re.fullmatch(r"127\.0\.0\.\d+", host)}
        assert hosts <= allowed, (path.name, sorted(hosts - allowed))
        assert b"\r\n" not in path.read_bytes() or path.read_bytes().count(b"\r\n") == path.read_bytes().count(b"\n")


def test_maker_needs_no_key_and_no_new_dependency() -> None:
    text = (ROOT / "validator" / "source_maker.py").read_text(encoding="utf-8")
    imports = set(re.findall(r"^(?:from|import)\s+([A-Za-z_][\w.]*)", text, re.M))
    third_party = {name.split(".")[0] for name in imports} - {
        "__future__", "codecs", "copy", "html", "json", "re", "threading", "time", "collections", "dataclasses", "typing",
        "urllib"}
    assert third_party == {"bs4", "requests"}
    required = (ROOT / "requirements-validate-sources.txt").read_text(encoding="utf-8").lower().split()
    assert "beautifulsoup4" in required and "requests" in required  # both were requirements before this tool
    assert not re.search(r"api[_-]?key|openai|anthropic|authorization", text, re.I)
