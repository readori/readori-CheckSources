"""Local fixture websites for the R326 source maker tests (offline, 127.0.0.1 only, every name is made up).

``start(kind)`` serves one site on its own port and returns ``(base, stop, log)``; ``log`` collects one entry per
request (``method``, ``path``, ``body``).  Tests must set ``READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK=1``.
``serve(route)`` does the same for any route function (tests wrap a site to make single pages misbehave); a response
header ``X-Fixture-No-Length`` sends the body without ``Content-Length`` (the client learns the size only by
reading); ``X-Fixture-Drop`` closes the connection without any answer (a failed request).

Sites (``kind``):

``table``     UTF-8; update / category lists are tables with a header row; GET search form; detail page with
              ``og:novel`` metadata; table of contents on the detail page in the dl / dt / dd layout with a "latest
              chapters" block in front; chapter text in ``#content`` with ``<br>`` lines and site ads; categories
              with ``/sort/<n>/<page>/`` paging.
``div``       GBK; book cards (cover lazy-loaded, ``作者：`` label); POST search form; detail page without metadata;
              table of contents on its own page, newest first, two pages; every chapter split over two pages.
``api``       search is a JSON interface announced through OpenSearch (items carry an id, no link); book links are
              bare ``<a>`` in a list; chapters are bare ``<a>`` in a block; text in ``<article>``; word-style URLs.
``captcha``   the ``table`` site, but the search form asks for a captcha (discovery still works).
``nosearch``  the ``table`` site without any search form and without categories (the home list is the only entry).
``comic``     picture chapters (``<img>`` only).
``paywall``   chapters answer with a "subscribe to read" notice.
``challenge`` every page answers 503 with an anti-bot challenge.
``login``     every page is a login form.
``script``    every page is an empty shell filled in by a script.
``audio``     chapters are an ``<audio>`` player.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import quote, unquote_to_bytes, urlsplit

BOOKS = [
    ("青石巷的灯", "顾北舟"), ("雪落长河", "闻一弦"), ("第九座钟楼", "苏迟"), ("山海无名客", "陆听澜"),
    ("纸鸢与旧城", "江照晚"), ("半亩星光", "叶拾"), ("归雁录", "沈南乔"), ("雾中摆渡人", "许知远山"),
    ("长夜问茶", "温以宁"), ("北窗听雨记", "周行简"), ("白马过溪", "林疏月"), ("槐序小札", "秦未央"),
    ("松风入梦来", "程砚秋水"), ("渡口无人", "姜晚舟"), ("旧书店的猫", "何其芳草"), ("十里春衫", "谢朝雨"),
    ("夜航船纪事", "方既白"), ("檐下燕归", "宋清和"),
]
CATEGORIES = [("玄幻", 1), ("都市", 2), ("历史", 3)]
CHAPTER_COUNT = 24
SENTENCES = [
    "天色将晚的时候，巷口的风忽然停了，檐下的铜铃却还在轻轻地响。",
    "他把灯芯拨亮了一些，纸上的墨迹便显得更深，像一道还没有愈合的旧伤。",
    "远处传来船夫的号子，一声长一声短，隔着雾气听不真切。",
    "她没有回头，只是把手里的伞又握紧了几分，雨水顺着伞骨滑落下来。",
    "桌上的茶已经凉透，杯沿留着一圈浅浅的水痕，谁也没有再去碰它。",
    "钟楼的指针停在三点一刻，据说已经很多年没有人上去修过。",
    "山路比想象中更长，转过第七个弯之后，终于看见了那片灯火。",
    "老人说完这句话便不再开口，屋里只剩下炉火噼啪作响的声音。",
    "信纸折了三折，塞进门缝的时候，他听见里面有人轻轻叹了一口气。",
    "河面结了薄冰，孩子们蹲在岸边，用树枝一下一下地去敲。",
]
AD_LINES = ["请记住本站最新网址，方便下次阅读。", "喜欢本书请加入书架，天天更新不断章。"]
CN_DIGITS = "零一二三四五六七八九"


def cn_number(value: int) -> str:
    if value < 10:
        return CN_DIGITS[value]
    tens, ones = divmod(value, 10)
    return ("" if tens == 1 else CN_DIGITS[tens]) + "十" + (CN_DIGITS[ones] if ones else "")


def chapter_title(number: int, *, chinese: bool = False) -> str:
    label = cn_number(number) if chinese else str(number)
    return f"第{label}章 {SENTENCES[(number * 3) % len(SENTENCES)][:6]}"


def paragraphs(book: int, chapter: int, count: int = 9) -> list[str]:
    out = []
    for index in range(count):
        a = SENTENCES[(book * 7 + chapter * 3 + index) % len(SENTENCES)]
        b = SENTENCES[(book * 5 + chapter * 11 + index * 2 + 1) % len(SENTENCES)]
        out.append(f"{a}{b}这是第{book}本书第{chapter}章的第{index + 1}段。")
    return out


def page(title: str, body: str, *, charset: str = "utf-8", head: str = "") -> str:
    return (f'<!DOCTYPE html><html><head><meta charset="{charset}"><title>{title}</title>{head}</head>'
            f"<body>{body}</body></html>")


Response = tuple[int, str, bytes, dict[str, str]]


def html(text: str, *, status: int = 200, charset: str = "utf-8", headers: dict[str, str] | None = None) -> Response:
    content_type = "text/html" if charset != "utf-8" else "text/html; charset=utf-8"
    return status, content_type, text.encode("gb18030" if charset == "gbk" else "utf-8", errors="replace"), headers or {}


def not_found() -> Response:
    return html(page("404", "<h1>404 Not Found</h1>"), status=404)


def query_value(query: str, name: str, codec: str = "utf-8") -> str:
    for part in query.split("&"):
        key, _, value = part.partition("=")
        if key == name:
            return unquote_to_bytes(value.replace("+", " ")).decode(codec, errors="replace")
    return ""


# ---------------------------------------------------------------------------
# table site (also: captcha / nosearch / paywall / audio / comic variants)
# ---------------------------------------------------------------------------

def table_site(variant: str = "table") -> Callable[[str, str, str, bytes], Response]:
    site = "墨池书屋"

    def nav() -> str:
        if variant == "nosearch":
            return '<div class="nav"><a href="/">首页</a><a href="/bookcase/">书架</a></div>'
        links = "".join(f'<a href="/sort/{number}/">{name}</a>' for name, number in CATEGORIES)
        captcha = '<input type="text" name="captcha" placeholder="验证码"><img src="/captcha.png">' if variant == "captcha" else ""
        return (f'<div class="header"><form action="/search" method="get"><input type="text" name="searchkey">{captcha}'
                f'<input type="submit" value="搜索"></form></div>'
                f'<div class="nav"><a href="/">首页</a>{links}<a href="/bookcase/">书架</a><a href="/login/">登录</a></div>')

    def rows(indexes: list[int]) -> str:
        out = ['<tr><th>书名</th><th>最新章节</th><th>作者</th></tr>']
        for index in indexes:
            name, author = BOOKS[index]
            out.append(f'<tr><td class="odd"><a href="/book/{index + 1}/">{name}</a></td>'
                       f'<td class="even"><a href="/book/{index + 1}/{CHAPTER_COUNT}.html">{chapter_title(CHAPTER_COUNT)}</a></td>'
                       f'<td class="odd">{author}</td></tr>')
        return f'<table class="grid">{"".join(out)}</table>'

    def chapter_body(book: int, number: int) -> str:
        if variant == "paywall":
            return '<div id="content"><p>本章为收费章节，订阅本章后才能继续阅读。</p></div><a href="/login/">登录</a>'
        if variant == "audio":
            return f'<div id="player"><audio controls src="/media/{book}/{number}.mp3"></audio></div>'
        if variant == "comic":
            images = "".join(f'<img src="/pic/{book}/{number}/{index}.jpg">' for index in range(1, 9))
            return f'<div id="images">{images}</div>'
        text = "<br><br>".join("&nbsp;&nbsp;&nbsp;&nbsp;" + p for p in paragraphs(book, number))
        return f'<div id="content">{text}<br><br>{AD_LINES[0]}<br><br>{AD_LINES[1]}</div>'

    def route(method: str, path: str, query: str, body: bytes) -> Response:
        if path == "/":
            return html(page(f"{site}-好看的小说", nav() + '<div id="main"><h2>最近更新</h2>' + rows(list(range(len(BOOKS)))) + "</div>"))
        if path.startswith("/sort/") and variant != "nosearch":
            parts = [p for p in path.split("/") if p]
            if len(parts) in (2, 3) and parts[1].isdigit():
                category = int(parts[1])
                number = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else 1
                mine = [i for i in range(len(BOOKS)) if i % len(CATEGORIES) == category - 1]
                shown = mine[:4] if number == 1 else mine[4:]
                pager = f'<div class="pages"><a href="/sort/{category}/2/">下一页</a></div>' if number == 1 else ""
                return html(page(f"{site}-分类", nav() + '<div id="main">' + rows(shown) + pager + "</div>"))
        if path == "/search" and variant not in ("nosearch",):
            if variant == "captcha":
                return html(page("搜索", nav() + '<div id="main"><p>请输入验证码后再搜索。</p><img src="/captcha.png"></div>'))
            keyword = query_value(query, "searchkey")
            found = [i for i, (name, _author) in enumerate(BOOKS) if keyword and keyword in name]
            inner = rows(found) if found else "<p>没有找到相关书籍</p>"
            return html(page("搜索结果", nav() + '<div id="main">' + inner + "</div>"))
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "book" and parts[1].isdigit() and 1 <= int(parts[1]) <= len(BOOKS):
            book = int(parts[1])
            name, author = BOOKS[book - 1]
            if len(parts) == 2:
                head = (f'<meta property="og:type" content="novel"><meta property="og:novel:book_name" content="{name}">'
                        f'<meta property="og:novel:author" content="{author}"><meta property="og:description" content="{name}讲的是一段旧事，慢慢读来别有滋味。">'
                        f'<meta property="og:image" content="/cover/{book}.jpg"><meta property="og:novel:category" content="玄幻">')
                latest = "".join(f'<dd><a href="/book/{book}/{n}.html">{chapter_title(n)}</a></dd>' for n in range(CHAPTER_COUNT, CHAPTER_COUNT - 3, -1))
                full = "".join(f'<dd><a href="/book/{book}/{n}.html">{chapter_title(n)}</a></dd>' for n in range(1, CHAPTER_COUNT + 1))
                body_html = (nav() + f'<div id="info"><h1>{name}</h1><p>作者：{author}</p></div>'
                             f'<div id="list"><dl><dt>《{name}》最新章节</dt>{latest}<dt>《{name}》正文</dt>{full}</dl></div>')
                return html(page(f"{name}最新章节-{site}", body_html, head=head))
            if len(parts) == 3 and parts[2].endswith(".html") and parts[2][:-5].isdigit():
                number = int(parts[2][:-5])
                if 1 <= number <= CHAPTER_COUNT:
                    links = (f'<div class="bottem"><a href="/book/{book}/{max(1, number - 1)}.html">上一章</a>'
                             f'<a href="/book/{book}/">章节目录</a><a href="/book/{book}/{min(CHAPTER_COUNT, number + 1)}.html">下一章</a></div>')
                    return html(page(f"{chapter_title(number)}-{name}", nav() + f"<h1>{chapter_title(number)}</h1>" + chapter_body(book, number) + links))
        return not_found()

    return route


# ---------------------------------------------------------------------------
# div site (GBK, POST search, separate reversed TOC with paging, chapters in two pages)
# ---------------------------------------------------------------------------

def div_site() -> Callable[[str, str, str, bytes], Response]:
    site = "听松阁"
    slugs = [("xuanhuan", "玄幻奇幻"), ("dushi", "都市生活"), ("lishi", "历史军事")]
    per_page = 16

    def nav() -> str:
        links = "".join(f'<li><a href="/list/{slug}.html">{name}</a></li>' for slug, name in slugs)
        return (f'<div class="top"><form name="searchform" method="post" action="/e/search/">'
                f'<input type="hidden" name="show" value="title"><input type="text" name="keyboard" class="search-key">'
                f'<button type="submit">搜索</button></form></div><ul class="menu"><li><a href="/">首页</a></li>{links}</ul>')

    def cards(indexes: list[int]) -> str:
        out = []
        for index in indexes:
            name, author = BOOKS[index]
            out.append(f'<div class="book-item"><a class="pic" href="/novel/{index + 1}.html"><img src="/static/loading.gif" data-original="/cover/{index + 1}.jpg" alt="{name}"></a>'
                       f'<h3><a href="/novel/{index + 1}.html">{name}</a></h3><p class="author">作者：{author}</p>'
                       f'<p class="intro">{name}的故事从一个雨夜开始，后来的事谁也没有料到。</p></div>')
        return f'<div class="book-list">{"".join(out)}</div>'

    def g(text: str, status: int = 200) -> Response:
        return html(text, status=status, charset="gbk")

    def route(method: str, path: str, query: str, body: bytes) -> Response:
        if path == "/":
            return g(page(f"{site}_免费小说", nav() + cards(list(range(len(BOOKS)))), charset="gbk"))
        if path.startswith("/list/") and path.endswith(".html"):
            slug = path[len("/list/"):-5]
            order = [s for s, _n in slugs]
            if slug in order:
                mine = [i for i in range(len(BOOKS)) if i % len(slugs) == order.index(slug)]
                return g(page(f"{site}_分类", nav() + cards(mine), charset="gbk"))
        if path == "/e/search/":
            if method != "POST":
                return g(page("搜索", nav() + "<p>请使用搜索框。</p>", charset="gbk"))
            fields = dict(pair.split(b"=", 1) for pair in body.split(b"&") if b"=" in pair)
            keyword = unquote_to_bytes(fields.get(b"keyboard", b"").replace(b"+", b" ")).decode("gb18030", errors="replace")
            found = [i for i, (name, _a) in enumerate(BOOKS) if keyword and keyword in name] if fields.get(b"show") == b"title" else []
            inner = cards(found) if found else "<p>没有搜索到相关的内容</p>"
            return g(page("搜索结果", nav() + inner, charset="gbk"))
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2 and parts[0] == "novel" and parts[1].endswith(".html") and parts[1][:-5].isdigit():
            book = int(parts[1][:-5])
            if 1 <= book <= len(BOOKS):
                name, author = BOOKS[book - 1]
                latest = "".join(f'<li><a href="/novel/{book}/{n}.html">{chapter_title(n, chinese=True)}</a></li>'
                                 for n in range(CHAPTER_COUNT, CHAPTER_COUNT - 3, -1))
                body_html = (nav() + f'<div class="detail"><img class="cover" src="/static/loading.gif" data-original="/cover/{book}.jpg">'
                             f'<h1>{name}</h1><p class="author">作者：{author}</p><div id="intro">{name}的故事从一个雨夜开始，后来的事谁也没有料到，读到最后才明白。</div>'
                             f'<a class="btn" href="/novel/{book}/1.html">开始阅读</a><a class="btn" href="/novel/{book}/chapters.html">查看全部章节</a></div>'
                             f'<div class="latest"><h2>最新章节</h2><ul>{latest}</ul></div>')
                return g(page(f"{name}_{site}", body_html, charset="gbk"))
        if len(parts) == 3 and parts[0] == "novel" and parts[1].isdigit() and 1 <= int(parts[1]) <= len(BOOKS):
            book = int(parts[1])
            name, _author = BOOKS[book - 1]
            leaf = parts[2]
            if leaf in ("chapters.html", "chapters_2.html"):
                numbers = list(range(CHAPTER_COUNT, 0, -1))
                shown = numbers[:per_page] if leaf == "chapters.html" else numbers[per_page:]
                items = "".join(f'<li><a href="/novel/{book}/{n}.html">{chapter_title(n, chinese=True)}</a></li>' for n in shown)
                pager = f'<div class="pagebar"><a href="/novel/{book}/chapters_2.html">下一页</a></div>' if leaf == "chapters.html" else \
                    f'<div class="pagebar"><a href="/novel/{book}/chapters.html">上一页</a></div>'
                return g(page(f"{name}章节目录_{site}", nav() + f'<div class="crumbs"><a href="/">首页</a> &gt; <a href="/novel/{book}.html">{name}</a> &gt; 章节目录</div>'
                              + f"<h1>{name}</h1>" + f'<ul class="chapter-list">{items}</ul>' + pager, charset="gbk"))
            stem = leaf[:-5] if leaf.endswith(".html") else ""
            number_text, _, part_text = stem.partition("_")
            if number_text.isdigit() and 1 <= int(number_text) <= CHAPTER_COUNT and part_text in ("", "2"):
                number = int(number_text)
                paras = paragraphs(book, number, 10)
                shown = paras[:5] if not part_text else paras[5:]
                text = "".join(f"<p>{p}</p>" for p in shown) + f'<p class="tip">{AD_LINES[1]}</p>'
                if not part_text:
                    links = f'<a id="next_url" href="/novel/{book}/{number}_2.html">下一页</a>'
                else:
                    links = f'<a id="next_url" href="/novel/{book}/{min(CHAPTER_COUNT, number + 1)}.html">下一章</a>'
                bar = f'<div class="read-nav"><a href="/novel/{book}/{max(1, number - 1)}.html">上一章</a><a href="/novel/{book}/chapters.html">目录</a>{links}</div>'
                return g(page(f"{chapter_title(number, chinese=True)}_{name}", nav() + f"<h1>{chapter_title(number, chinese=True)}</h1>"
                              + f'<div class="read-content">{text}</div>' + bar, charset="gbk"))
        return g(page("404", "<h1>404 Not Found</h1>", charset="gbk"), 404)

    return route


# ---------------------------------------------------------------------------
# api site (JSON search through OpenSearch, word-style URLs, bare anchors)
# ---------------------------------------------------------------------------

API_BOOKS = [
    ("lantern-in-the-lane", "The Lantern in the Lane", "Mara Ellison"),
    ("snow-over-the-river", "Snow over the Long River", "Tobias Wren"),
    ("ninth-bell-tower", "The Ninth Bell Tower", "Ines Calloway"),
    ("nameless-traveller", "A Nameless Traveller", "Hugh Maddern"),
    ("kites-and-old-town", "Kites and the Old Town", "Lena Fairbrook"),
    ("half-acre-of-stars", "Half an Acre of Stars", "Owen Pryce"),
]
API_PARAGRAPH = ("The wind dropped at the mouth of the lane just before dusk, though the brass bell under the eaves kept "
                 "ringing softly. He turned the wick a little higher and the ink on the page looked darker for it. ")


def api_site() -> Callable[[str, str, str, bytes], Response]:
    site = "Quiet Shelf Library"
    numerals = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII"]

    def nav() -> str:
        return ('<header><a href="/">Home</a><a href="/browse/fiction">Fiction</a><a href="/browse/poetry">Poetry</a>'
                '<a href="/about">About</a></header>')

    def book_list(indexes: list[int]) -> str:
        items = "".join(f'<li><a href="/works/{API_BOOKS[i][0]}">{API_BOOKS[i][1]}</a> <span class="by">{API_BOOKS[i][2]}</span></li>' for i in indexes)
        return f'<ul class="works">{items}</ul>'

    def route(method: str, path: str, query: str, body: bytes) -> Response:
        head = '<link rel="search" type="application/opensearchdescription+xml" href="/opensearch.xml" title="Quiet Shelf">'
        if path == "/":
            return html(page(site, nav() + "<main><h2>Recently added</h2>" + book_list(list(range(len(API_BOOKS)))) + "</main>", head=head))
        if path == "/opensearch.xml":
            xml = ('<?xml version="1.0" encoding="UTF-8"?><OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">'
                   '<ShortName>Quiet Shelf</ShortName><Url type="application/x-suggestions+json" template="/api/suggest?q={searchTerms}"/>'
                   '<Url type="text/html" template="/api/search?q={searchTerms}&amp;start={startIndex?}"/></OpenSearchDescription>')
            return 200, "application/opensearchdescription+xml", xml.encode("utf-8"), {}
        if path == "/api/search":
            keyword = query_value(query, "q").lower()
            found = [{"slug": slug, "title": title, "writer": author, "pic": f"/covers/{slug}.jpg"}
                     for slug, title, author in API_BOOKS if keyword and keyword in title.lower()]
            return 200, "application/json; charset=utf-8", json.dumps({"code": 0, "data": {"total": len(found), "list": [
                dict(item, id=item.pop("slug")) for item in found]}}).encode("utf-8"), {}
        if path in ("/browse/fiction", "/browse/poetry"):
            mine = [i for i in range(len(API_BOOKS)) if (i % 2 == 0) == path.endswith("fiction")]
            return html(page(f"Browse - {site}", nav() + "<main>" + book_list(mine) + "</main>", head=head))
        parts = [p for p in path.split("/") if p]
        slugs = [slug for slug, _t, _a in API_BOOKS]
        if len(parts) >= 2 and parts[0] == "works" and parts[1] in slugs:
            slug, title, author = API_BOOKS[slugs.index(parts[1])]
            if len(parts) == 2:
                chapters = "".join(f'<a href="/works/{slug}/chapter-{n}">Chapter {numerals[n - 1]}</a>' for n in range(1, 9))
                body_html = (nav() + f'<main><h1>{title}</h1><p>by <span itemprop="author">{author}</span></p>'
                             f'<p class="summary">A short tale set in a town of narrow lanes, told over eight brief chapters.</p>'
                             f'<div class="chapters">{chapters}</div></main>')
                return html(page(f"{title} - {site}", body_html, head=head))
            if len(parts) == 3 and parts[2].startswith("chapter-") and parts[2][8:].isdigit() and 1 <= int(parts[2][8:]) <= 8:
                number = int(parts[2][8:])
                text = "".join(f"<p>{API_PARAGRAPH}This is paragraph {i} of chapter {number} of {title}.</p>" for i in range(1, 7))
                links = f'<p class="pager"><a href="/works/{slug}">Contents</a> <a href="/works/{slug}/chapter-{min(8, number + 1)}">Next chapter</a></p>'
                return html(page(f"Chapter {numerals[number - 1]} - {title}", nav() + f"<main><h1>Chapter {numerals[number - 1]}</h1><article>{text}</article>{links}</main>", head=head))
        return not_found()

    return route


# ---------------------------------------------------------------------------
# sites that cannot be read
# ---------------------------------------------------------------------------

def challenge_site() -> Callable[[str, str, str, bytes], Response]:
    def route(method: str, path: str, query: str, body: bytes) -> Response:
        text = page("Just a moment...", '<div id="cf-challenge-running">Just a moment...</div>'
                                         '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/jsch/v1"></script>')
        return html(text, status=503, headers={"Server": "fixture-shield"})
    return route


def login_site() -> Callable[[str, str, str, bytes], Response]:
    def route(method: str, path: str, query: str, body: bytes) -> Response:
        return html(page("会员登录", '<form action="/login" method="post"><input type="text" name="user">'
                                   '<input type="password" name="pass"><input type="submit" value="登录"></form><p>请先登录后再阅读。</p>'))
    return route


def script_site() -> Callable[[str, str, str, bytes], Response]:
    def route(method: str, path: str, query: str, body: bytes) -> Response:
        return html(page("加载中", '<div id="app"></div><script src="/static/app.3f9a1c.js"></script>'))
    return route


SITES: dict[str, Callable[[], Callable[[str, str, str, bytes], Response]]] = {
    "table": lambda: table_site("table"), "captcha": lambda: table_site("captcha"),
    "nosearch": lambda: table_site("nosearch"), "comic": lambda: table_site("comic"),
    "paywall": lambda: table_site("paywall"), "audio": lambda: table_site("audio"),
    "div": div_site, "api": api_site, "challenge": challenge_site, "login": login_site, "script": script_site,
}


def start(kind: str) -> tuple[str, Callable[[], None], list[dict[str, Any]]]:
    """Serve site ``kind`` on a free port: ``(base URL, stop, request log)``."""
    return serve(SITES[kind]())


def serve(route: Callable[[str, str, str, bytes], Response]) -> tuple[str, Callable[[], None], list[dict[str, Any]]]:
    """Serve ``route(method, path, query, body)`` on a free port: ``(base URL, stop, request log)``."""
    log: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        server_version = "MakerFixture/1.0"

        def log_message(self, *args: Any) -> None:
            return

        def _answer(self, method: str, body: bytes) -> None:
            parts = urlsplit(self.path)
            log.append({"method": method, "path": self.path, "body": body, "ua": self.headers.get("User-Agent", ""),
                        "cookie": self.headers.get("Cookie", "")})
            extra = (self.headers,) if getattr(route, "wants_headers", False) else ()
            status, content_type, payload, headers = route(method, parts.path, parts.query, body, *extra)
            headers = dict(headers)
            if headers.pop("X-Fixture-Drop", ""):
                self.close_connection = True
                return
            no_length = headers.pop("X-Fixture-No-Length", "")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            if no_length:
                self.send_header("Connection", "close")
                self.close_connection = True
            else:
                self.send_header("Content-Length", str(len(payload)))
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(payload)
            except OSError:  # the client stopped reading (an oversized page is cut off on purpose)
                pass

        def do_GET(self) -> None:  # noqa: N802
            self._answer("GET", b"")

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            self._answer("POST", self.rfile.read(length) if length else b"")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    def stop() -> None:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        try:
            from validator import validate_source_packages as vsp

            vsp.begin_network_stage()
            getattr(vsp._thread_local, "__dict__", {}).pop("session", None)
        except Exception:  # noqa: BLE001
            pass

    return f"http://127.0.0.1:{server.server_address[1]}", stop, log


class Site:
    """A running fixture site: its base URL and the log of every request it received."""

    def __init__(self, base: str, log: list[dict[str, Any]]) -> None:
        self.base = base
        self.log = log

    @property
    def paths(self) -> list[str]:
        return [entry["path"] for entry in self.log]


class Sites:
    """Starts fixture sites for one test and stops them all in ``close`` (meant for a pytest fixture)."""

    def __init__(self) -> None:
        self._stops: list[Callable[[], None]] = []

    def serve(self, route: Callable[[str, str, str, bytes], Response]) -> Site:
        base, stop, log = serve(route)
        self._stops.append(stop)
        return Site(base, log)

    def start(self, kind: str) -> Site:
        return self.serve(SITES[kind]())

    def wrapped(self, kind: str, wrap: Callable[..., Response]) -> Site:
        """Site ``kind`` with ``wrap(inner, method, path, query, body)`` in front of it."""
        inner = SITES[kind]()
        return self.serve(lambda method, path, query, body: wrap(inner, method, path, query, body))

    def other(self) -> Site:
        """A second site that must never be contacted: a test asserts that its log stays empty."""
        text = page("别的网站", '<div id="content">' + "别站内容。" * 100 + "</div>")
        return self.serve(lambda method, path, query, body: html(text))

    def close(self) -> None:
        for stop in self._stops:
            stop()
        self._stops = []


# wall -> (status, title, body): the Cloudflare style one, and those the App's fixed script cannot see
WALLS = {
    "challenge": (503, "Just a moment...", '<div id="challenge-running">Checking</div>'
                  "<script>window._cf_chl_opt={}</script>"),
    "login": (200, "会员登录", '<form><input name="u"><input type="password" name="p"></form>'),
    "captcha": (200, "访问确认", '<p>请输入验证码</p><input type="text" name="captcha">'),
    "captcha_titled": (200, "安全验证", '<p>请输入验证码</p><input type="text" name="captcha">'),
    "widget": (200, "One more step", '<div class="cf-turnstile" data-sitekey="k"></div>'),
    "unauthorized": (401, "401", "<p>Unauthorized</p>"),
}


class Guard:
    """R330: a verification wall in front of another site.  Pages are served only to a visitor whose ``fx_pass``
    cookie was issued to the same User-Agent; anyone else gets a challenge page (503) with a link to ``/__verify``
    that a person would click.  ``every``: a pass is good for that many pages, then the wall comes back.
    ``accept=False``: verifying never helps.  ``wall``: what stands in the way (a key of ``WALLS``)."""

    wants_headers = True

    def __init__(self, kind: str, *, every: int = 0, accept: bool = True, only: str = "",
                 wall: str = "challenge", method: str = "") -> None:
        self.wall = wall
        self.inner = SITES[kind]()
        self.every, self.accept, self.only = every, accept, only
        self.method = method  # guard only requests made this way ("": all)
        self.passes: dict[str, list[Any]] = {}  # token -> [User-Agent, pages left]
        self.secrets: list[str] = []
        self.verified = 0

    def __call__(self, method: str, path: str, query: str, body: bytes, headers: Any) -> Response:
        if path == "/__verify":
            token = f"SECRET-{uuid.uuid4().hex}"
            self.secrets.append(token)
            self.verified += 1
            if self.accept:
                self.passes[token] = [headers.get("User-Agent", ""), self.every or 10 ** 9]
            target = unquote_to_bytes(query.partition("next=")[2]).decode() or "/"
            if target.startswith("//"):
                return not_found()
            status, content_type, payload, extra = redirect(target)
            if self.accept:
                extra = {**extra, "Set-Cookie": f"fx_pass={token}; Path=/; HttpOnly"}
            return status, content_type, payload, extra
        if (self.only and not path.startswith(self.only)) or (self.method and method != self.method):
            return self.inner(method, path, query, body)
        match = re.search(r"fx_pass=([\w-]+)", headers.get("Cookie", ""))
        entry = self.passes.get(match.group(1)) if match else None
        if entry and entry[0] == headers.get("User-Agent", "") and entry[1] > 0:
            entry[1] -= 1
            status, content_type, payload, extra = self.inner(method, path, query, body)
            return status, content_type, payload, {**extra, "Cache-Control": "no-store"}
        link = f"/__verify?next={quote(path + ('?' + query if query else ''), safe='')}"
        status, title, body = WALLS[self.wall]
        return html(page(title, body + f'<a id="go" href="{link}">I am a person</a>'), status=status,
                    headers={"Set-Cookie": "fx_seen=1; Path=/", "Cache-Control": "no-store"})

    def pass_cookie(self, user_agent: str) -> str:
        """What a browser would hold after its user verified (for a fake browser in tests)."""
        _status, _type, _payload, _headers = self("GET", "/__verify", "next=/", b"", {"User-Agent": user_agent})
        return f"fx_pass={self.secrets[-1]}"


def edited(response: Response, old: str, new: str) -> Response:
    """``response`` with ``old`` replaced by ``new`` in its UTF-8 body (``old`` must be there)."""
    status, content_type, payload, headers = response
    text = payload.decode("utf-8")
    if old not in text:
        raise AssertionError(f"fixture text not found: {old!r}")
    return status, content_type, text.replace(old, new).encode("utf-8"), headers


def redirect(location: str, status: int = 302) -> Response:
    return status, "text/html; charset=utf-8", b"", {"Location": location}


__all__ = ["start", "serve", "Site", "Sites", "edited", "redirect", "page", "html", "not_found", "BOOKS", "API_BOOKS",
           "CATEGORIES", "CHAPTER_COUNT", "AD_LINES", "SITES"]
