"""R334: the validator and the App must reach the same verdict. Offline: a made-up book site on 127.0.0.1.

Every row of `CASES` is one difference that made the PC and the App disagree on a real source, reduced to a fictional site. The
expected verdict is what the App's 「校验书源」 answers; the Swift reference says where that is decided. When the App changes, change the
row and the rules together. Line numbers are those of App 1.1.7 (17), commit 54350d9f; rows marked R337 follow the App's round R337.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest

import ui_bridge
from validator import app_profiles, debug_engine
from validator import validate_source_packages as vsp

needs_js = pytest.mark.skipif(vsp.quickjs is None and not vsp.node_binary_path(), reason="no JS engine (QuickJS bridge or node)")
TEXT = "灯塔的看守人每天傍晚点亮油灯，海面上的渔船便知道离家不远了。" * 8
SHORT_TEXTS = ("灯亮了。", "请登录后阅读", "VIP 章节", "加载中")
SLOW_SECONDS = 1.6
LIST = '<ul class="list"><li><a class="n" href="%s">灯塔守夜人</a><span class="a">林舟</span></li></ul>'


def _page(body: str) -> str:
    return f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>t</title></head><body>{body}</body></html>"


def _two_books(first: str, second: str = "/book/1") -> str:
    row = '<li><a class="n" href="%s">%s</a><span class="a">林舟</span></li>'
    return _page('<ul class="list">' + row % (first, "灯塔守夜人") + row % (second, "潮汐信使") + "</ul>")


def _book(chapter: str, extra: str = "") -> str:
    return _page(f'<h1>灯塔守夜人</h1>{extra}<ol><li><a href="{chapter}">第一章</a></li></ol>')


SEARCH_RULES = {"bookList": ".list li", "name": ".n@text", "bookUrl": ".n@href"}
TOC_RULES = {"chapterList": "ol li", "chapterName": "a@text", "chapterUrl": "a@href"}
PUT = "@js:java.put('k',new Array(%d).join('x'));'林舟'"
MIRROR = "/proxy/https://harbour.example.test/b/"
GONE_PAGE = _page("<p>抱歉，这本书已下架</p>")
RETIRED_TEXT = "当前版本过低，已停止使用，请升级到新版 App 后继续阅读。"
# address -> (status, body); an address that is nowhere answers 404
PAGES: dict[str, tuple[int, str]] = {
    "/search/two-links": (200, _page(LIST % "/book/two-links")),
    "/book/two-links": (200, _page('<h1>灯塔守夜人</h1><ol><li><a href="/read/1">第一章</a><a href="/x">*</a></li></ol>')),
    "/read/1/x": (200, _page(f'<div id="c">{TEXT}</div>')), "/read/1": (200, _page(f'<div id="c">{TEXT}</div>')),
    "/two/404": (200, _two_books("/book/404")), "/two/410": (200, _two_books("/book/410")), "/book/410": (410, _page("gone")),
    "/two/gone": (200, _two_books("/book/gone")), "/book/gone": (200, GONE_PAGE),
    "/two/toc-404": (200, _two_books("/book/toc-404")), "/book/toc-404": (200, _page('<h1>灯塔守夜人</h1><a class="toc" href="/toc/404">目录</a>')),
    "/two/toc-gone": (200, _two_books("/book/toc-gone")), "/toc/gone": (200, GONE_PAGE),
    "/book/toc-gone": (200, _page('<h1>灯塔守夜人</h1><a class="toc" href="/toc/gone">目录</a>')),
    "/two/both": (200, _two_books("/book/404", "/book/410")), "/two/same": (200, _two_books("/book/404", "/book/404")),
    "/two/500": (200, _two_books("/book/500")), "/book/500": (500, _page("error")),
    "/two/empty": (200, _two_books("/book/empty")), "/two/second-empty": (200, _two_books("/book/404", "/book/empty")),
    "/two/last": (200, _two_books("/book/1", "/book/404")),
    "/search/retired": (200, _page(LIST % "/book/retired")), "/book/retired": (200, _book("/read/retired")),
    "/read/retired": (200, _page(f'<div id="c">{RETIRED_TEXT}</div>')),
    "/search/proxy": (200, _page(LIST % "/book/proxy")), "/book/proxy": (200, _book("/proxy/https://harbour.example.test/a/1")),
    "/proxy/https://harbour.example.test/a/1": (200, _page(f'<div id="c">{TEXT}</div>')),
    "/search/mirror": (200, _page(LIST % f"{MIRROR}1.html")), f"{MIRROR}1.html": (200, _book("2.html")),
    "/search/mirror-up": (200, _page(LIST % f"{MIRROR}3.html")), f"{MIRROR}3.html": (200, _book("../b/2.html")),
    f"{MIRROR}2.html": (200, _page(f'<div id="c">{TEXT}</div>')),
    "/search/mirror-moved": (200, _page(LIST % "/moved")),
    "/search/broken-line": (200, _page(LIST % "/book/broken-line")), "/book/broken-line": (200, _book("/re\nad/\t1")),
    "/search/glued": (200, _page(LIST % "/book/glued")), "/book/glued": (200, _book("https://a.example.testhttps://b.example.test/1")),
    "/search/stray": (200, _page(LIST % "/book/stray")), "/book/stray": (200, _book("/read/1%7D}")),
    "/search/lines": (200, _page(LIST % "/book/lines")),
    "/book/lines": (200, _book("#", '<b class="p">/read</b><b class="p">1</b>')),
    # long pages: 灯 is one UTF-16 unit
    "/search/long-text": (200, _page(LIST % "/book/long-text")), "/book/long-text": (200, _book("/read/long")),
    "/read/long": (200, _page(f'<div id="c">{TEXT}</div><!--{"灯" * 530_000}-->')),
    "/search/long-toc": (200, _page(LIST % "/book/long-toc")),
    "/book/long-toc": (200, _page('<h1>灯塔守夜人</h1><ol><li><a href="/read/1">第一章</a></li></ol><!--' + "灯" * 530_000 + '--><a class="next" href="/x">下一页</a>')),
    "/search/regex-toc": (200, _page(LIST % "/book/regex-toc")),
    "/book/regex-toc": (200, _page('<h1>灯塔守夜人</h1><ol><li><a href="/read/1">第一章</a></li></ol><!--' + "灯" * 20_000 + "-->")),
    "/search/newline": (200, _page(LIST % "/book/newline")), "/book/newline": (200, _book("/read/1?q=a%0Ab")),
    "/read": (200, _page('<div id="c"></div>')),
    "/search/jsonp": (200, 'show({"list": [{"n": "灯塔守夜人", "u": "/api/book"}]})'),
    "/api/book": (200, 'show({"name": "灯塔守夜人", "toc": "/book/1"})'),
}


class _Site(BaseHTTPRequestHandler):
    log: list[tuple[str, dict[str, str]]] = []

    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8")
        parts = urlsplit(self.path)
        path = parts.path
        self.log.append((self.path, {key.lower(): value for key, value in self.headers.items()}))
        status, body, kind = 200, "", "text/html; charset=utf-8"
        if path == "/echo":  # says what it was asked
            body = "|".join((self.command, self.headers.get("X-Own", ""), self.headers.get("Cookie", ""), sent, self.headers.get("Content-Type", "")))
        elif path in PAGES:
            status, body = PAGES[path]
        elif path == "/desktop-only/search" and "Windows NT" not in self.headers.get("User-Agent", ""):
            status, body = 500, _page("mobile")
        elif path == "/ref-only/search" and not self.headers.get("Referer"):
            status, body = 500, _page("no referer")
        elif path in ("/refused/search", "/refused/top"):
            status, body = 403, _page("Forbidden")
        elif path == "/slow/search":
            time.sleep(SLOW_SECONDS)
            body = _page(LIST % "/book/1")
        elif path == "/answers-404/search":
            status, body = 404, _page(LIST % "/book/1")
        elif path in ("/search", "/desktop-only/search", "/ref-only/search", "/top/all/", "/new/"):
            body = _page(LIST % "/book/1")
        elif path == "/search/param":
            body = _page(LIST % "/book/param")
        elif path == "/search/audio":
            body = _page(LIST % "/book/audio")
        elif path == "/search/comic":
            body = _page(LIST % "/book/comic")
        elif path == "/search/empty":
            body = _page(LIST % "/book/empty")
        elif path == "/search/classes":
            body = _page((LIST % "/book/1").replace('class="list"', 'class="list wide"'))
        elif path == "/search/more-classes":
            body = _page((LIST % "/book/1").replace('class="list"', 'class="list wide tall"'))
        elif path == "/search/put":
            body = _page(LIST % "/book/put")
        elif path == "/book/put":
            body = _page('<h1 data-n="/read/put/7">灯塔守夜人</h1><ol><li><a href="#">第一章</a></li></ol>')
        elif path == "/read/put/7":
            body = _page(f'<div id="c">{TEXT}</div>')
        elif path == "/search/huge":
            body = _page((LIST % "/book/1") + "<!--" + "x" * app_profiles.APP_CHECK_RESPONSE_LIMIT + "-->")
        elif path == "/book/1":
            body = _page('<h1>灯塔守夜人</h1><ol><li><a href="/read/1">第一章</a></li><li><a href="/read/2">第二章</a></li></ol>')
        elif path == "/book/param":
            body = _page('<h1>灯塔守夜人</h1><ol><li><a href="/read/json?data=%7B%22id%22%3A1%7D">第一章</a></li></ol>')
        elif path == "/search/nested":
            body = _page(LIST % "/book/nested")
        elif path == "/book/nested":
            body = _page('<h1>灯塔守夜人</h1><ol><li><a href="/read/1?from=https://harbour.example.test/a/1">第一章</a></li></ol>')
        elif path == "/search/none":
            body = _page('<p>没有找到</p>')
        elif path.startswith("/search/says-"):
            body = _page(LIST % ("/book/says-" + path.rpartition("-")[2]))
        elif path.startswith("/book/says-"):
            body = _page('<h1>灯塔守夜人</h1><ol><li><a href="/read/says-%s">第一章</a></li></ol>' % path.rpartition("-")[2])
        elif path.startswith("/read/says-"):
            body = _page('<div id="c">%s</div>' % SHORT_TEXTS[int(path.rpartition("-")[2])])
        elif path == "/book/audio":
            body = _page('<h1>灯塔守夜人</h1><ol><li><a href="/top/voice/1.m4a">第一章</a></li></ol>')
        elif path == "/book/comic":
            body = _page('<h1>灯塔守夜人</h1><ol><li><a href="/read/comic">第一话</a></li></ol>')
        elif path == "/book/empty":
            body = _page("<h1>灯塔守夜人</h1>")
        elif path in ("/read/1", "/read/2"):
            body = _page(f'<div id="c">{TEXT}</div>')
        elif path == "/read/json":
            try:
                ok = json.loads(unquote(parts.query.partition("=")[2])).get("id") == 1
            except ValueError:
                ok = False
            body = _page(f'<div id="c">{TEXT if ok else ""}</div>')
        elif path == "/read/comic":
            body = _page('<div id="pages"><img src="/img/001.jpg"><img src="/img/002.jpg"></div>')
        else:
            status, body = 404, _page("not found")
        data = body.encode("utf-8")
        if path == "/moved":
            status = 302
        self.send_response(status)
        if path == "/moved":
            self.send_header("Location", MIRROR + "1.html")
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:  # the client gave up (timeout cases)
            pass


@pytest.fixture(scope="module")
def base() -> Any:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def _local(monkeypatch) -> None:
    monkeypatch.setenv("READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK", "1")
    _Site.log.clear()


def _source(base: str, search: str = "/search?q={{key}}", **changes: Any) -> dict[str, Any]:
    src: dict[str, Any] = {
        "bookSourceName": "灯塔书屋（虚构）", "bookSourceUrl": base, "bookSourceType": 0, "enabled": True, "searchUrl": search,
        "ruleSearch": {"bookList": ".list li", "name": ".n@text", "author": ".a@text", "bookUrl": ".n@href"},
        "ruleBookInfo": {"name": "h1@text"},
        "ruleToc": {"chapterList": "ol li", "chapterName": "a@text", "chapterUrl": "a@href"},
        "ruleContent": {"content": "#c@text"},
    }
    src.update(changes)
    return src


def _check(src: dict[str, Any], *, quick: int = 8, full: int = -1) -> dict[str, Any]:
    return debug_engine.validate_one(src, quick_timeout=quick, source_timeout=full)


# name -> (source changes, App verdict, failure group, Swift reference)
CASES: dict[str, tuple[dict[str, Any], str, str]] = {
    # --- the App passes, the PC used to fail ---
    "plain": ({}, "pass", ""),
    # performWithRetry hands an HTTP error body to the rules (search only needs a list)
    "search answers 404 with a list": ({"search": "/answers-404/search?q={{key}}"}, "pass", ""),
    # NetworkManager.swift:369-401 default headers, defaultUserAgent (R338)
    "site serves desktop browsers only": ({"search": "/desktop-only/search?q={{key}}"}, "pass", ""),
    "site serves desktop browsers only, asked by a script": ({"search": "@js:java.ajax('/desktop-only/search');'/desktop-only/search'"}, "pass", ""),
    "site wants a Referer": ({"search": "/ref-only/search?q={{key}}"}, "pass", ""),
    # getContent :10080-10100, whole-page image fallback of image sources
    "comic rule selects no image": ({"search": "/search/comic?q={{key}}", "bookSourceType": 2, "ruleContent": {"content": ".gone@html"}}, "pass", ""),
    # getContent isDirectMediaURL: no request, so neither the content rule nor the URL filter matters
    "chapter address is an audio file": ({"search": "/search/audio?q={{key}}", "bookSourceType": 1, "ruleContent": {"content": "@js:baseUrl"}}, "pass", ""),
    # doCheckSource looks at a source whatever its switch says
    "disabled source": ({"enabled": False}, "pass", ""),
    # validateCandidate :3160 a file source ends after the detail page
    "file source without a table of contents": ({"search": "/search/empty?q={{key}}", "bookSourceType": 3, "ruleBookInfo": {"downloadUrls": "h1@text"}}, "pass", ""),
    # 发现规则为空 is a label, not a failure
    "discovery without a link": ({"exploreUrl": "[]"}, "pass", ""),
    # sanitizeLegadoURLFragment -> isPlausibleTocPaginationUrl: a category address is a good request (R333)
    "discovery address contains /top/": ({"exploreUrl": "热门::/top/all/"}, "pass", ""),
    # RuleEvaluator `class.a b`: the whole class attribute, like Jsoup getElementsByClass (R333)
    "list rule with two class names": (
        {"search": "/search/classes?q={{key}}", "ruleSearch": {"bookList": "class.List Wide@li", "name": ".n@text", "bookUrl": ".n@href"}},
        "pass", ""),
    # R337 isPlausibleRuleAuthoredUrl: an address inside the address is an ordinary parameter, or a proxy
    "chapter address contains another address": ({"search": "/search/nested?q={{key}}"}, "pass", ""),
    "chapter address goes through a proxy": ({"search": "/search/proxy?q={{key}}"}, "pass", ""),
    # URL(string:relativeTo:): the empty segment of the address behind the proxy stays
    "relative chapter address on a proxied page": ({"search": "/search/mirror?q={{key}}"}, "pass", ""),
    "chapter address with .. on a proxied page": ({"search": "/search/mirror-up?q={{key}}"}, "pass", ""),
    "redirect to a proxied page": ({"search": "/search/mirror-moved?q={{key}}"}, "pass", ""),
    # R338: plain line breaks and tabs are left out, as Legado does
    "chapter address has a plain line break and a tab": ({"search": "/search/broken-line?q={{key}}"}, "pass", ""),
    "a script makes a chapter address with a tab": (
        {"ruleToc": {"chapterList": "ol li", "chapterName": "a@text", "chapterUrl": "@js:'/re\\tad/1'"}}, "pass", ""),
    "a script asks for an address with a line break": ({"ruleContent": {"content": "@js:java.ajax('/re\\nad/\\t1')"}}, "pass", ""),
    # evaluateToArray + absoluteRuleUrl: what a script returns is one address, whatever lines it is on
    "a script makes a chapter address on two lines": ({"ruleToc": {**TOC_RULES, "chapterUrl": "@js:'/re\\r\\nad/1'"}}, "pass", ""),
    "a script tag makes a chapter address on two lines": ({"ruleToc": {**TOC_RULES, "chapterUrl": "<js>'/re\\nad/1'</js>"}}, "pass", ""),
    "a script makes a whole chapter address on two lines": ({"ruleToc": {**TOC_RULES, "chapterUrl": "@js:baseUrl.split('/book')[0]+'/re\\nad/1'"}}, "pass", ""),
    "a script makes a book address on two lines": ({"ruleSearch": {**SEARCH_RULES, "bookUrl": "@js:'/bo\\r\\nok/1'"}}, "pass", ""),
    "a script makes a contents address on two lines": ({"ruleBookInfo": {"name": "h1@text", "tocUrl": "<js>'/bo\\nok/1'</js>"}}, "pass", ""),
    "a script returns two chapter addresses": ({"ruleToc": {**TOC_RULES, "chapterUrl": "@js:'/read/1\\n/read/2'"}}, "invalid", ""),
    "two links and a script": ({"search": "/search/two-links?q={{key}}", "ruleToc": {**TOC_RULES, "chapterUrl": "a@href@js:result"}}, "pass", ""),
    "two links and a script tag": ({"search": "/search/two-links?q={{key}}", "ruleToc": {**TOC_RULES, "chapterUrl": "a@href<js>result</js>"}}, "pass", ""),
    # preprocessUrlTemplate (R338)
    "search address on several lines": ({"search": "/sea\n   rch\n  ?q={{key}}"}, "pass", ""),
    "a second search address": ({"search": "/search?q={{key}}\nhttps://harbour.example.test/search?q={{key}}"}, "pass", ""),
    # RuleContext.serializedItemVariables / putRuleVariableOnBook: too long to be kept with the book, a later step does not find it
    "a search result puts a long text": ({"ruleSearch": {**SEARCH_RULES, "author": PUT % 10_001}}, "pass", ""),
    "a later step needs the long text": (
        {"ruleSearch": {**SEARCH_RULES, "author": PUT % 10_001}, "ruleContent": {"content": "@js:java.get('k')"}}, "invalid", "正文失效"),
    "a later step needs the shorter text": (
        {"ruleSearch": {**SEARCH_RULES, "author": PUT % 10_000}, "ruleContent": {"content": "@js:java.get('k')"}}, "pass", ""),
    "a search result puts a text just short enough": ({"ruleSearch": {**SEARCH_RULES, "author": PUT % 10_000}}, "pass", ""),
    # R337 hasRefusedLineBreak: an encoded line break is sent
    "chapter address has an encoded line break": ({"search": "/search/newline?q={{key}}"}, "pass", ""),
    # R337 plainObjectJSON: the next segment reads the object a script made
    "chapter address comes from a script object": (
        {"ruleToc": {"chapterList": "ol li", "chapterName": "a@text", "chapterUrl": "<js>var o={u:'/read/1'};o</js>$.u"}}, "pass", ""),
    # R337 strippingDanglingBraceSuffix: a pair of braces is part of a parameter, one that nothing opened is not
    "chapter address ends with an encoded brace": ({"search": "/search/param?q={{key}}"}, "pass", ""),
    "chapter address ends with stray braces": ({"search": "/search/stray?q={{key}}"}, "pass", ""),
    # R337 putRuleVariableOnBook: what a detail rule puts stays with the book
    "chapter address uses a detail page @put": (
        {"search": "/search/put?q={{key}}", "ruleBookInfo": {"name": "h1@text@put:{n:h1@data-n}"},
         "ruleToc": {"chapterList": "ol li", "chapterName": "a@text", "chapterUrl": "@get:{n}"}},
        "pass", ""),
    "chapter text uses a detail page @put": (
        {"ruleBookInfo": {"name": "h1@text@put:{n:h1@text}"}, "ruleContent": {"content": "@js:'@get:{n}' == '灯塔守夜人' ? '灯亮了。' : ''"}},
        "pass", ""),
    # ... every match of its rule, one per line
    "a detail page @put with two matches": (
        {"search": "/search/lines?q={{key}}", "ruleBookInfo": {"name": "h1@text@put:{n:.p@text}"},
         "ruleToc": {"chapterList": "ol li", "chapterName": "a@text", "chapterUrl": "@js:'@get:{n}'.split('\\n').join('/')"}},
        "pass", ""),
    # R337 expandScriptRuleTemplates
    "chapter address script uses a rule": (
        {"ruleToc": {"chapterList": "ol li", "chapterName": "a@text", "chapterUrl": "@js:'{{//a/@href}}'"}}, "pass", ""),
    # R337 ruleStartsWithJavaScript: such a rule gets the `callback(…)`, the others the JSON inside
    "JSONP read by scripts": (
        {"search": "/search/jsonp?q={{key}}",
         "ruleSearch": {"bookList": "@js:var show=function(o){return o.list};JSON.stringify(eval(result))", "name": "$.n", "bookUrl": "$.u"},
         "ruleBookInfo": {"name": "@js:var show=function(o){return o.name};eval(result)", "tocUrl": "$.toc"}},
        "pass", ""),
    "JSONP read by paths": (
        {"search": "/search/jsonp?q={{key}}", "ruleSearch": {"bookList": "$.list[*]", "name": "$.n", "bookUrl": "$.u"},
         "ruleBookInfo": {"name": "$.name", "tocUrl": "$.toc"}},
        "pass", ""),
    # the limits of the check only count where the verdict depends on them: list rules see the whole page, and neither the name on the detail
    # page nor the next page decides anything
    "table of contents over 512K": (
        {"search": "/search/long-toc?q={{key}}",
         "ruleToc": {"chapterList": "ol li", "chapterName": "a@text", "chapterUrl": "a@href", "nextTocUrl": ".next@href"}}, "pass", ""),
    "simple regex list on a page over 12K": (
        {"search": "/search/regex-toc?q={{key}}",
         "ruleToc": {"chapterList": ':<a href="(/read/[0-9]+)">([^<]+)</a>', "chapterName": "$2", "chapterUrl": "$1"}}, "pass", ""),
    # R337 nextSample: the first book is gone, the second one shows that the rules work
    "first book answers 404": ({"search": "/two/404?q={{key}}"}, "pass", ""),
    "first book answers 410": ({"search": "/two/410?q={{key}}"}, "pass", ""),
    "first book is off the shelf": ({"search": "/two/gone?q={{key}}"}, "pass", ""),
    "table of contents of the first book answers 404": (
        {"search": "/two/toc-404?q={{key}}", "ruleBookInfo": {"name": "h1@text", "tocUrl": ".toc@href"}}, "pass", ""),
    "first book of the discovery answers 404": ({"exploreUrl": "热门::/two/404"}, "pass", ""),
    "first book answers 404, discovery only": ({"search": "", "exploreUrl": "热门::/two/404"}, "pass", ""),
    # legadoSplitBookListReverse: a `-` list is reversed after the App took its books, so the sample is the first of the page
    "reversed list, last book gone": (
        {"search": "/two/last?q={{key}}", "ruleSearch": {"bookList": "-.list li", "name": ".n@text", "bookUrl": ".n@href"}}, "pass", ""),
    "reversed list, first book gone": (
        {"search": "/two/404?q={{key}}", "ruleSearch": {"bookList": "-.list li", "name": ".n@text", "bookUrl": ".n@href"}}, "pass", ""),
    # validateCandidate: any text that is not blank is a chapter
    "very short chapter": ({"search": "/search/says-0?q={{key}}"}, "pass", ""),
    "chapter says log in": ({"search": "/search/says-1?q={{key}}"}, "pass", ""),
    "chapter says VIP": ({"search": "/search/says-2?q={{key}}"}, "pass", ""),
    "chapter says loading": ({"search": "/search/says-3?q={{key}}"}, "pass", ""),
    # --- the App fails, the PC used to pass (App defects included) ---
    # doCheckSource :3001 a category script that throws is js失效, whatever the search does
    "discovery script throws": ({"exploreUrl": "@js:throw new Error('boom')"}, "readable", "发现失效"),
    "discovery script uses an unknown name": ({"exploreUrl": "<js>notDefined.x</js>"}, "readable", "发现失效"),
    "discovery script lists one error title": ({"exploreUrl": "@js:'ERROR:boom'"}, "readable", "发现失效"),
    "only a discovery script and it throws": ({"search": "", "exploreUrl": "@js:throw new Error('boom')"}, "invalid", "js失效"),
    # ... so an element with one more class is not a match
    "two class names on an element with three": (
        {"search": "/search/more-classes?q={{key}}", "ruleSearch": {"bookList": "class.list wide@li", "name": ".n@text", "bookUrl": ".n@href"}},
        "invalid", "搜索失效"),
    # R337 hasGluedHosts: two addresses with nothing between them
    "chapter address is two addresses glued together": ({"search": "/search/glued?q={{key}}"}, "invalid", ""),
    # R337 isRetiredClientNotice
    "chapter says the version is retired": ({"search": "/search/retired?q={{key}}"}, "invalid", "正文失效"),
    "chapter of the discovery says the version is retired": ({"exploreUrl": "热门::/search/retired"}, "readable", "发现正文失效"),
    # R337 nextSample: only a missing book is replaced, once, and only when the second one tells more
    "both books are gone": ({"search": "/two/both?q={{key}}"}, "invalid", ""),
    "the same book twice": ({"search": "/two/same?q={{key}}"}, "invalid", ""),
    "first book answers 500": ({"search": "/two/500?q={{key}}"}, "invalid", ""),
    "first book has no chapters": ({"search": "/two/empty?q={{key}}"}, "invalid", "目录失效"),
    "second book has no chapters": ({"search": "/two/second-empty?q={{key}}"}, "invalid", "目录失效"),
    "off the shelf on a page of its own": (
        {"search": "/two/toc-gone?q={{key}}", "ruleBookInfo": {"name": "h1@text", "tocUrl": ".toc@href"}}, "invalid", "目录失效"),
    "both books of the discovery are gone": ({"exploreUrl": "热门::/two/both"}, "readable", "发现失效"),
    # R339: a failing discovery does not make a source unreadable
    "discovery finds nothing": ({"exploreUrl": "热门::/read/comic"}, "readable", "发现失效"),
    "empty table of contents": ({"search": "/search/empty?q={{key}}"}, "invalid", "目录失效"),
    # the search failed for certain: what only the App could tell about the discovery does not matter
    "search finds nothing, discovery needs a web view": (
        {"search": "/search/none?q={{key}}", "exploreUrl": '热门::/top/all/,{"webView": true}'}, "invalid", "搜索失效"),
    "search finds nothing, discovery refuses the PC": ({"search": "/search/none?q={{key}}", "exploreUrl": "热门::/refused/top"}, "invalid", "搜索失效"),
    # the search page needs a web view, so only the App can tell whether the source can be read; the discovery is not asked
    "search needs a web view, discovery finds nothing": (
        {"search": '/search?q={{key}},{"webView": true}', "exploreUrl": "热门::/read/comic"}, "needsAppCheck", ""),
    # --- the PC cannot know: never a pass, never a failure ---
    # both chains need a web view: the discovery's own reason counts although the search already had it
    "search and a failing discovery need a web view": (
        {"search": '/search?q={{key}},{"webView": true}', "exploreUrl": '热门::/read/comic,{"webView": true}'}, "needsAppCheck", ""),
    "search and a good discovery, search needs a web view": (
        {"search": '/search?q={{key}},{"webView": true}', "exploreUrl": "热门::/top/all/"}, "needsAppCheck", ""),
    "search finds nothing in a web view page, discovery works": (
        {"search": '/search/none?q={{key}},{"webView": true}', "exploreUrl": "热门::/top/all/"}, "needsAppCheck", ""),
    "discovery refuses the PC": ({"exploreUrl": "热门::/refused/top"}, "readable", "发现失效"),
    # the App's check stops at 2 MB (maximumTextResponseBytes), reading does not
    "page over 2 MB": ({"search": "/search/huge?q={{key}}"}, "needsAppCheck", ""),
    # R337 validationBoundedContent: the check's field rules see 512K of an HTML page
    "chapter page over 512K": ({"search": "/search/long-text?q={{key}}"}, "needsAppCheck", ""),
    # ... its regexes 96K of anything, a risky one nothing beyond 12K
    "regex list on a page over 96K": (
        {"search": "/search/long-toc?q={{key}}",
         "ruleToc": {"chapterList": ':<a href="(/read/[0-9]+)">([^<]+)</a>', "chapterName": "$2", "chapterUrl": "$1"}}, "needsAppCheck", ""),
    "risky regex list on a page over 12K": (
        {"search": "/search/regex-toc?q={{key}}",
         "ruleToc": {"chapterList": ':<a href="(.*?)">(.*?)</a>', "chapterName": "$2", "chapterUrl": "$1"}}, "needsAppCheck", ""),
    # nothing to check: the App reports no failure, but there is no way to a book
    "neither search nor discovery": ({"search": ""}, "needsAppCheck", ""),
    "no search and a discovery without a link": ({"search": "", "exploreUrl": "[]"}, "needsAppCheck", ""),
    "search page needs a web view": ({"search": '/search?q={{key}},{"webView": true}'}, "needsAppCheck", ""),
    "site refuses the PC": ({"search": "/refused/search?q={{key}}"}, "needsAppCheck", ""),
    "no list rule": ({"ruleSearch": {"name": ".n@text", "bookUrl": ".n@href"}}, "needsAppCheck", ""),
}


@needs_js
@pytest.mark.parametrize("name", list(CASES))
def test_the_pc_verdict_is_the_app_verdict(base: str, name: str) -> None:
    changes, verdict, group = CASES[name]
    result = _check(_source(base, **changes))
    assert (result["verdict"], result["failureGroupZh"]) == (verdict, group or result["failureGroupZh"]), result
    if verdict == "needsAppCheck":
        assert result["detail"]["appOnlyReasons"] and not result.get("ok")


@needs_js
def test_a_discovery_script_that_wraps_elements_finds_the_same_first_category(base: str) -> None:
    """Jsoup `Elements.eq(n)` keeps the element's HTML (JSEngine.swift `_readoriJsoupElements`), so the script finds /top/ like the App."""
    script = (
        "@js:var d=org.jsoup.Jsoup.parse(\"<div class='r'><a href='/new/'>新</a></div><div class='r'><a href='/top/all/'>榜</a></div>\");"
        "var a=org.jsoup.Jsoup.parse(d.select('.r').eq(1)).select('a');"
        "JSON.stringify([{title:a[0]?a[0].text():'新',url:a[0]?a[0].attr('href'):'/new/'}])"
    )
    assert _check(_source(base, exploreUrl=script))["verdict"] == "pass"
    assert any(path == "/top/all/" for path, _headers in _Site.log) and not any(path == "/new/" for path, _headers in _Site.log)


def test_a_page_over_the_check_limit_says_so(base: str) -> None:
    result = _check(_source(base, "/search/huge?q={{key}}"))
    assert result["detail"]["appOnlyReasons"] == [app_profiles.APP_ONLY_LARGE_PAGE]
    assert result["detail"]["error"] == "网页超过 2 MB，App 校验会报网站失效，阅读不受影响"
    assert result["detail"]["largestResponseBytes"] > app_profiles.APP_CHECK_RESPONSE_LIMIT
    assert "largestResponseBytes" not in _check(_source(base))["detail"]


def test_the_page_size_of_an_abandoned_check_is_not_the_next_sources(base: str) -> None:
    vsp._thread_local.largest_response = app_profiles.APP_CHECK_RESPONSE_LIMIT * 2  # left behind by a check that ended with an exception
    vsp._thread_local.largest_markup_input = app_profiles.APP_CHECK_MARKUP_INPUT_LIMIT * 2
    vsp._thread_local.largest_regex_input = app_profiles.APP_CHECK_REGEX_INPUT_LIMIT * 2
    result = _check(_source(base))
    assert result["verdict"] == "pass" and not {"largestResponseBytes", "largestHtmlInputChars", "largestRegexInputChars"} & set(result["detail"])


def test_what_the_check_cannot_see_is_named(base: str) -> None:
    for name, reason, field, words in (("chapter page over 512K", app_profiles.APP_ONLY_LONG_HTML, "largestHtmlInputChars", "512K"),
                                       ("risky regex list on a page over 12K", app_profiles.APP_ONLY_LONG_REGEX, "largestRegexInputChars", "12K")):
        detail = _check(_source(base, **CASES[name][0]))["detail"]
        assert detail["appOnlyReasons"] == [reason] and words in detail["error"] and detail[field] > 12 * 1024
    failed = _check(_source(base, "/search/long-text?q={{key}}", ruleContent={"content": ".gone@text"}))
    assert failed["verdict"] == "invalid" and failed["failureGroupZh"] == "正文失效"  # a failure stays one


def test_a_long_regex_input_is_marked(base: str) -> None:
    source = _source(base, "/search/huge?q={{key}}", ruleSearch={"bookList": ".list li", "name": ".n@text", "bookUrl": ".n@href"})
    vsp.begin_app_limit_marks()
    vsp.legado_replace_regex("x" * (app_profiles.APP_CHECK_REGEX_INPUT_LIMIT + 1), "y##z")
    detail: dict[str, Any] = {}
    vsp.attach_app_only_reasons(detail, None)
    assert detail == {"largestRegexInputChars": app_profiles.APP_CHECK_REGEX_INPUT_LIMIT + 1}
    assert "largestRegexInputChars" not in _check(source)["detail"]


def test_long_html_is_marked_and_long_json_is_not() -> None:
    limit = app_profiles.APP_CHECK_MARKUP_INPUT_LIMIT
    runtime = vsp.RuleRuntime(source_url="", base_url="", book_source_url="", headers={})
    for content, marked in (("<p>" + "灯" * limit + "</p>", True), ("<p>" + "😀" * (limit // 2) + "</p>", True),
                            ("<p>" + "灯" * (limit - 7) + "</p>", False), ('{"a": "' + "灯" * limit + '"}', False)):
        vsp.begin_app_limit_marks()
        vsp.evaluate_rule("$.a" if content.startswith("{") else "p@class", content, runtime, "json" if content.startswith("{") else "html")
        detail: dict[str, Any] = {}
        vsp.attach_app_only_reasons(detail, None)
        assert ("largestHtmlInputChars" in detail) is marked, (content[:5], detail)


def test_the_second_sample_is_reported_and_asked_for_once(base: str) -> None:
    result = _check(_source(base, "/two/gone?q={{key}}"))
    assert result["detail"]["replacedSample"] == app_profiles.REPLACED_SAMPLE_NOTE and result["detail"]["sampleBookUrl"].endswith("/book/1")
    paths = [path.partition("?")[0] for path, _headers in _Site.log]
    assert (paths.count("/two/gone"), paths.count("/book/1")) == (2, 2)  # the detail page of the second is its table of contents too
    _Site.log.clear()
    result = _check(_source(base, "/two/both?q={{key}}"))
    paths = [path.partition("?")[0] for path, _headers in _Site.log]
    assert (paths.count("/two/both"), paths.count("/book/404"), paths.count("/book/410")) == (2, 1, 1)
    assert "replacedSample" not in result["detail"] and result["detail"]["sampleBookUrl"].endswith("/book/404")
    assert _check(_source(base, exploreUrl="热门::/two/404"))["detail"]["exploreCandidate"]["replacedSample"]


def test_no_second_sample_when_half_the_time_is_gone(base: str) -> None:
    def check(*_args: Any) -> bool:
        raise AssertionError("not asked")

    source = _source(base, "/two/404?q={{key}}")
    try:
        vsp.begin_source_validation_deadline(20)
        vsp._thread_local.source_validation_deadline = time.monotonic() + 9
        assert vsp._second_sample(vsp.make_source_session(source), source, vsp.make_runtime(source), {}, {}, "search", False, check) is None
        assert not _Site.log
        # the second book gets a share of what is left; when that is not enough, the source is not a timeout
        deadline = vsp._thread_local.source_validation_deadline = time.monotonic() + 15
        limits: list[float] = []

        def slow(*_args: Any) -> bool:
            limits.append(vsp._thread_local.source_validation_deadline - time.monotonic())
            raise vsp.SourceValidationDeadlineExceeded("cut")

        detail = {"failureReason": "detail failed"}
        assert vsp._second_sample(vsp.make_source_session(source), source, vsp.make_runtime(source), detail, {}, "search", True, slow) is None
        assert detail == {"failureReason": "detail failed"} and limits[0] < 7.6 and vsp._thread_local.source_validation_deadline == deadline
    finally:
        vsp.clear_source_validation_deadline()


def test_a_certain_failure_is_not_requested_twice(base: str) -> None:
    result = _check(_source(base, "/search/none?q={{key}}"))
    assert result["verdict"] == "invalid" and len([path for path, _ in _Site.log if path.startswith("/search/none")]) == 2  # one per word (R340)
    _Site.log.clear()
    groups = vsp.group_sources([_source(base, "/search/none?q={{key}}"), _source(base.replace("127.0.0.1", "localhost"))])
    report, passed = vsp.run_staged_pipeline(list(groups), groups, 2, 2, 8, -1, 1, 1, 30)
    assert len(passed) == 1 and len([path for path, _ in _Site.log if path.startswith("/search/none")]) == 2
    summary = report["summary"]
    assert (summary["failed"], summary["failedForSure"], summary["timedOut"], summary["needsAppCheck"], summary["needsInteraction"]) == (1, 1, 0, 0, 0)


def test_one_site_gets_two_checks_at_a_time() -> None:
    lock, running, most = threading.Lock(), {}, {}
    urls = [f"https://{site}.example.test/{number}" for site in ("a", "b") for number in range(5)]

    def handler(url: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        host = url.split("/")[2]
        with lock:
            running[host] = running.get(host, 0) + 1
            most[host] = max(most.get(host, 0), running[host])
        time.sleep(0.05)
        with lock:
            running[host] -= 1
        return url, {}, {}

    groups = {url: [{"bookSourceUrl": url}] for url in urls}
    for limit in (2, 1):
        most.clear()
        passed, _records, _details, timed_out = vsp.run_parallel_stage("full-validation", urls, groups, 8, 30, 30, handler, limit)
        assert len(passed) == 10 and timed_out == 0 and set(most.values()) == {limit}
    assert (app_profiles.APP_PER_HOST_CONCURRENCY, app_profiles.RECHECK_PER_HOST_CONCURRENCY) == (2, 1)


def test_audio_chapter_is_not_downloaded(base: str) -> None:
    changes, _verdict, _group = CASES["chapter address is an audio file"]
    assert _check(_source(base, **changes))["verdict"] == "pass"
    assert not [path for path, _headers in _Site.log if path.endswith(".m4a")]


def test_requests_look_like_the_app(base: str) -> None:
    _check(_source(base))
    headers = _Site.log[0][1]
    assert headers["user-agent"] == app_profiles.APP_DEFAULT_USER_AGENT and "Chrome/128.0.0.0 Safari" in headers["user-agent"]
    assert all(sent["user-agent"] == headers["user-agent"] for _path, sent in _Site.log) and headers["referer"].startswith(base) and headers["accept"]
    _Site.log.clear()
    _check(_source(base, header='{"User-Agent": "Own/1.0", "Referer": "https://own.example/"}'))
    assert (_Site.log[0][1]["user-agent"], _Site.log[0][1]["referer"]) == ("Own/1.0", "https://own.example/")


@needs_js
@pytest.mark.parametrize("script, own, of_source", [
    ("java.ajax('/read/1')", None, "yes"), ("java.connect('/read/1').body()", None, "yes"),
    ("java.get('/read/1', {'X-Own': 'yes'}).body()", "yes", None), ("java.getResponse('/read/1', {'X-Own': 'yes'}).body()", "yes", None),
    ("java.get('/read/1', {}).body()", None, None), ("java.connect('/read/1', JSON.stringify({'X-Own': 'yes'})).body()", "yes", None),
    ("java.connect('/read/1', {'X-Own': 'yes'}).body()", "yes", None), ("java.connect('/read/1', 'none').body()", None, "yes"),
    ("var h={}; h['x-source']='changed'; java.get('/read/1', h).body()", None, "changed"),
    ("java.get('/read/1', source.getHeaderMap()).body()", None, "yes"),
])
def test_a_script_request_has_its_own_headers(base: str, script: str, own: str | None, of_source: str | None) -> None:
    """JSEngine getFn / postFn / headFn: only the caller's headers; syncAnalyzeUrlProxy (ajax, connect): those of the source."""
    assert _check(_source(base, header='{"X-Source": "yes"}', ruleContent={"content": "@js:" + script}))["verdict"] == "pass"
    path, sent = _Site.log[-1]
    assert (path, sent.get("x-own"), sent.get("x-source")) == ("/read/1", own, of_source)
    assert "referer" not in sent  # only a page request gets the default one
    assert not [name for name in sent if "readori" in name]
    assert len([path for path, _headers in _Site.log if path == "/read/1"]) == 2  # the chapter and the script


FORM = "application/x-www-form-urlencoded"


@needs_js
@pytest.mark.parametrize("engine", ["quickjs", "node"])
@pytest.mark.parametrize("script, answer, requests", [
    ("java.ajax('/echo'); java.post('/echo','a=1',{'X-Own':'1'}).body()", f"POST|1||a=1|{FORM}", 2),
    ("java.ajax('/echo'); java.get('/echo',{'X-Own':'1'}).body()", "GET|1|||", 2),
    ("java.ajax('/echo'); java.connect('/echo',{'X-Own':'1'}).body()", "GET|1|||", 2),
    ("var c = java.get('/echo',{}).body().length; java.get('/echo',{'Cookie':'sid=' + c}).body()", "GET||sid=7||", 2),
    ("java.post('/echo','a=1',{}); java.post('/echo','a=' + (1 + 1),{}).body()", f"POST|||a=2|{FORM}", 2),
    ("var u = '/ec' + 'ho'; java.ajax(u) + ' ' + java.post(u,'a=1',{}).body()", f"GET|||| POST|||a=1|{FORM}", 2),
    ("var u = '/ec' + 'ho'; java.get(u,{'X-Own':'1'}).body() + ' ' + java.get(u,{'X-Own':'2'}).body()", "GET|1||| GET|2|||", 2),
    ("java.ajax(['/echo', '/read/2'])", "GET||||", 1),
    ("java.post('/echo','[1]',{}).body()", f"POST|||[1]|{FORM}", 1), ("java.post('/echo','<a/>',{}).body()", f"POST|||<a/>|{FORM}", 1),
    ("java.post('/echo','{}',{}).body()", "POST|||{}|application/json", 1),
])
def test_an_answer_belongs_to_one_request(base: str, monkeypatch, engine: str, script: str, answer: str, requests: int) -> None:
    """Another method, body or header is another request, even at an address that was asked before."""
    if engine == "node":
        monkeypatch.setattr(vsp, "quickjs", None)
    if not (vsp.quickjs if engine == "quickjs" else vsp.node_binary_path()):
        pytest.skip(f"no {engine}")
    runtime = vsp.RuleRuntime(source_url=base, base_url=base + "/", book_source_url=base, headers={}, variables={})
    assert vsp.evaluate_js(script, "", runtime) == answer
    assert [path for path, _headers in _Site.log] == ["/echo"] * requests


@needs_js
def test_the_length_of_a_dropped_variable_is_in_the_detail(base: str) -> None:
    result = _check(_source(base, ruleSearch={**SEARCH_RULES, "author": PUT % 10_001}))
    assert result["detail"]["droppedVariableChars"] == 10_000 and "appOnlyReasons" not in result["detail"]


def test_only_a_request_that_is_known_beforehand_is_fetched_beforehand() -> None:
    def known(script: str) -> list[tuple[str, str, str, bool]]:
        return vsp.collect_static_js_request_urls(script)

    assert known("java.post('/s', 'k=1', {})") == [("POST", "/s", "k=1", False)] and known("java.get('/s', null)") == [("GET", "/s", "", False)]
    assert known("java.connect('/s', {})") == [] and known("java.connect('/s')") == [("GET", "/s", "", True)]
    assert known("java.ajax('/s')") == [("GET", "/s", "", True)] and known("java.get('k')") == []
    for script in ("java.post('/s', 'k=' + key, {})", "java.post('/s', body)", "java.post('/s', 'k=1', headers)", "java.get('/s', {a: 1})",
                   "java.ajax('/s?k=' + key)", "java.head('/s', headers)", "java.connect('/s', headers)", "java.get('https://a.example.test/' + key)"):
        assert known(script) == [], script


@needs_js
@pytest.mark.parametrize("header, script, sent", [
    (None, "java.ajax('/read/1')", app_profiles.APP_DEFAULT_USER_AGENT),
    (None, "java.get('/read/1', {'X-Own': '1'}).body()", app_profiles.APP_DEFAULT_USER_AGENT),
    (None, "java.get('/read/1', {'User-Agent': 'Own/2'}).body()", "Own/2"),
    (None, "java.get('/read/1', {'user-agent': 'null'}).body()", None),
    (None, "java.get('/read/1', {'User-Agent': String(source.getHeaderMap()['User-Agent'])}).body()", app_profiles.APP_DEFAULT_USER_AGENT),
    (None, "java.get('/read/1', {'User-Agent': String(java.getWebViewUA())}).body()", app_profiles.APP_WEB_VIEW_USER_AGENT),
    ('{"User-Agent": "Own/1"}', "java.ajax('/read/1')", "Own/1"), ('{"user-agent": "null"}', "java.ajax('/read/1')", None),
])
def test_which_browser_a_request_names(base: str, header: str | None, script: str, sent: str | None) -> None:
    changes = {"header": header} if header else {}
    assert _check(_source(base, ruleContent={"content": "@js:" + script}, **changes))["verdict"] == "pass"
    assert _Site.log[-1][0] == "/read/1" and _Site.log[-1][1].get("user-agent") == sent
    page = {"Own/1": "Own/1", None: None if header else app_profiles.APP_DEFAULT_USER_AGENT}.get(sent, app_profiles.APP_DEFAULT_USER_AGENT)
    assert _Site.log[0][1].get("user-agent") == page


def test_a_bare_session_names_the_same_browser(base: str) -> None:
    vsp.fetch_text(vsp.make_source_session({}), base + "/read/1")
    assert _Site.log[-1][1]["user-agent"] == app_profiles.APP_DEFAULT_USER_AGENT


# ------------------------------------------------------------------------------------------------ time limits and quick scan


def test_a_slow_site_is_not_failed_by_the_quick_scan(base: str) -> None:
    slow = _source(base, "/slow/search?q={{key}}")
    assert _check(slow, quick=1)["verdict"] == "pass"


@pytest.mark.parametrize("name, limit", [("APP_RECHECK_MAX_SOURCES", 0), ("APP_RECHECK_BUDGET_SECONDS", 0)])
def test_a_repeat_the_app_does_not_get_to_is_no_pass(base: str, monkeypatch, name: str, limit: int) -> None:
    monkeypatch.setattr(app_profiles, "APP_RECHECK_TIMEOUT_SECONDS", 20)
    monkeypatch.setattr(app_profiles, name, limit)
    groups = vsp.group_sources([_source(base, "/slow/search?q={{key}}"), _source(base.replace("127.0.0.1", "localhost"))])
    report, passed = vsp.run_staged_pipeline(list(groups), groups, 2, 2, 1, 1, 1, 1, 30)
    late = [row for row in report["results"] if row["appVerdict"] == "needsAppCheck"]
    assert late and len(passed) + len(late) == 2 and not late[0]["ok"] and report["summary"]["needsAppCheck"] == len(late)
    assert late[0]["appOnlyReasons"] == [app_profiles.APP_ONLY_LATE_RECHECK] and "单独校验" in late[0]["error"]


def test_the_repeat_limits_are_the_apps() -> None:
    assert (app_profiles.APP_RECHECK_MAX_SOURCES, app_profiles.APP_RECHECK_BUDGET_SECONDS) == (60, 180)


@pytest.mark.parametrize("details, final", [
    (("no search/explore result", "no search/explore result"), True), (("exception", "no search/explore result"), False),
    (("full-validation timeout", "no search/explore result"), False), (("no search/explore result", "exception"), False),
])
def test_one_unclear_variant_leaves_the_group_open(monkeypatch, details: tuple[str, str], final: bool) -> None:
    answers = iter(details)
    monkeypatch.setattr(vsp, "quick_scan_single_source", lambda src: (False, None, {"failureReason": next(answers), "quickScan": {}}))
    _url, _seed, detail = vsp.quick_scan_group("https://a.example.test", [{"bookSourceUrl": "https://a.example.test"}] * 2)
    assert vsp.quick_scan_is_final(detail) is final


@pytest.mark.parametrize("explore, shared", [("热门::/two/404", True), ("热门::/top/all/", True)])
def test_the_second_book_shares_its_time_only_with_another_book(base: str, monkeypatch, explore: str, shared: bool) -> None:
    more: list[bool] = []
    monkeypatch.setattr(vsp, "_second_sample", lambda *args: more.append(args[6]))
    _check(_source(base, "/two/404?q={{key}}", exploreUrl=explore))
    assert more == [shared]


def test_batch_checks_every_source_and_repeats_a_timeout(base: str, monkeypatch) -> None:
    monkeypatch.setattr(app_profiles, "APP_RECHECK_TIMEOUT_SECONDS", 20)
    other = base.replace("127.0.0.1", "localhost")
    groups = vsp.group_sources([_source(base, "/slow/search?q={{key}}"), _source(other)])
    report, passed = vsp.run_staged_pipeline(list(groups), groups, 2, 2, 1, 1, 1, 1, 30)
    assert len(passed) == 2, report["summary"]  # quick scan 1 s and full check 1 s are both too short for the slow site


def test_limits_are_the_apps() -> None:
    limits = [app_profiles.app_source_timeout_seconds(count) for count in (1, 2, 99, 100, 5000)]
    assert limits == [20, 20, 20, 15, 15]  # bulkTimeoutCeilingSeconds; the 180 s of the settings page are only an upper limit
    assert (app_profiles.APP_RECHECK_TIMEOUT_SECONDS, app_profiles.APP_RECHECK_CONCURRENCY) == (45, 2)
    assert vsp.APP_REQUEST_TIMEOUT == 30


def test_a_source_that_waits_between_requests_gets_more_time() -> None:
    """rateLimitedTimeoutSeconds: four waits between the five steps, 60 s at most; only for plain milliseconds."""
    limit = app_profiles.rate_limited_timeout_seconds
    assert [limit(20, rate) for rate in (None, "", "0", "1000", " 5000 ", "60000")] == [20, 20, 20, 24, 40, 60]
    assert limit(20, "20/60000") == 20 and limit(20, "abc") == 20 and limit(0, "5000") == 0 and limit(100, "5000") == 100
    assert app_profiles.group_timeout_seconds(20, [{"concurrentRate": "1000"}, {}]) == 44  # two variants, each with its own limit


def test_a_source_on_its_own_has_no_second_check(base: str, monkeypatch) -> None:
    monkeypatch.setattr(app_profiles, "APP_TIMEOUT_SECONDS", 1)
    slow = _source(base, "/slow/search?q={{key}}")
    assert _check(slow, quick=1)["verdict"] == "timeout"
    groups = vsp.group_sources([slow])
    report, passed = vsp.run_staged_pipeline(list(groups), groups, 1, 1, 1, -1, 1, 1, 30)
    assert not passed and report["summary"]


# ------------------------------------------------------------------------------------------------ 「需在 App 确认」


def test_incomplete_certificate_chain_needs_the_app() -> None:
    def reasons(message: str) -> list[str]:
        detail: dict[str, Any] = {"failureReason": "network error: tls", "networkError": {"category": "tls", "message": message}}
        vsp.attach_app_only_reasons(detail, None)
        return detail.get("appOnlyReasons") or []

    assert reasons("certificate verify failed: unable to get local issuer certificate") == [app_profiles.APP_ONLY_TLS_CHAIN]
    assert reasons("certificate has expired") == []  # iOS refuses it too


def test_a_certain_failure_wins_over_needs_app_check(base: str) -> None:
    result = _check(_source(base, '/search/empty?q={{key}},{"webView": true}', exploreUrl="热门::/top/all/"))
    assert result["verdict"] == "needsAppCheck"  # the page itself needed the App
    result = _check(_source(base, "/search/empty?q={{key}}", exploreUrl='热门::/top/all/,{"webView": true}'))
    assert result["verdict"] == "invalid" and "/top/all/" not in [path for path, _headers in _Site.log]


def test_needs_app_check_never_reaches_the_passed_file(base: str) -> None:
    groups = vsp.group_sources([_source(base, '/search?q={{key}},{"webView": true}')])
    report, passed = vsp.run_staged_pipeline(list(groups), groups, 1, 1, 8, 20, 1, 1, 30)
    assert passed == [] and report["results"][0]["appVerdict"] == "needsAppCheck" and not report["results"][0]["ok"]


# ------------------------------------------------------------------------------------------------ one set of rules everywhere


def test_a_version_saved_by_an_older_window_is_ignored(tmp_path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"options": {"appVersion": "1.1.1", "workers": 4}, "versionDefault": "1.1.7"}), encoding="utf-8")
    bridge = ui_bridge.Bridge(child_command=lambda: [], app_dir=tmp_path, settings_path=path)
    saved = bridge.settings_get()
    assert saved["options"]["workers"] == 4 and "appVersion" not in saved["options"] and "versionDefault" not in saved
    assert bridge.info()["appRules"] == app_profiles.APP_RULES_TEXT
