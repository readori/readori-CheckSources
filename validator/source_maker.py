"""R326 「规则生成」: one URL in, a Readori book source out, verified through the real validation chain.

How it works (no AI service, no key, nothing but the validator's own engine):

1. ``Fetcher`` reads a handful of pages of the site the user typed (and only that site) through the validator's own
   ``fetch_text`` (same decoding, same cookies, same SSRF guard), at reader pace: a hard request cap, a pause between
   requests, a cancel flag.  A verification page, a login wall, an anti-bot challenge or a script-rendered page stops
   the run with an explanation -- nothing is bypassed.
2. Heuristics only *propose* rules: repeated-block detection for lists, chapter-link clusters for the table of
   contents, text density for the chapter text, form / OpenSearch parsing for the search entry, metadata first for the
   detail page.
3. Every proposed rule is replayed offline with the real rule engine (``rule_tester.test_rule``) on the page that was
   fetched; a rule that does not return the expected sample is dropped and the next candidate is tried.
4. The assembled source goes through ``debug_engine.validate_one`` (search -> detail -> toc ->
   content on the live site).  A failed stage switches that stage to its next candidate and validates again (bounded).

``make_source`` never raises for site problems; it returns a ``dict`` (see ``MakeResult``) with the source JSON, the
per-stage outcome and samples, the confidence of every rule and the reasons for whatever could not be built.
"""

from __future__ import annotations

import codecs
import copy
import html as html_lib
import json
import re
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, quote, urldefrag, urlsplit

import requests
from bs4 import BeautifulSoup
from bs4.element import NavigableString, Tag

try:  # package import (CLI / PyInstaller) or top-level import (scripts / tests)
    from . import app_profiles, debug_engine, debug_trace, fix_suggester, net_guard, rule_tester, source_edit  # type: ignore[attr-defined]
    from . import validate_source_packages as vsp  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover - exercised only outside the package
    import app_profiles  # type: ignore[no-redef]
    import debug_engine  # type: ignore[no-redef]
    import debug_trace  # type: ignore[no-redef]
    import fix_suggester  # type: ignore[no-redef]
    import net_guard  # type: ignore[no-redef]
    import rule_tester  # type: ignore[no-redef]
    import source_edit  # type: ignore[no-redef]
    import validate_source_packages as vsp  # type: ignore[no-redef]

DEFAULT_MAX_REQUESTS = 40
HARD_MAX_REQUESTS = 80  # the front ends refuse anything above: this is a reader-paced tool, not a crawler
DEFAULT_INTERVAL = 0.8
DEFAULT_TIMEOUT = 20
VALIDATION_RESERVE = 9  # requests kept back for the live validation chain
MAX_VALIDATION_RUNS = 3
MAX_PAGE_BYTES = 3 * 1024 * 1024  # a page larger than this is not read to the end (book pages are far smaller)
# what a site answers when it does not want this kind of visitor: the whole run stops, nothing is retried
# R330: answers the user can get past by hand in a real browser window.  A rate limit is not one of them.
VERIFY_CODES = ("challenge", "captcha", "login", "forbidden")
MAX_VERIFY_ATTEMPTS = 3  # prompts in a row that changed nothing, then the run ends
VERIFY_ALLOWANCE = 3600  # seconds added to the validator's deadlines while the user may be reading a verification page
VERIFY_NOTE = "这个网站需要验证，首次使用时按提示完成。"
VERIFY_REJECTED = "网站没有接受这次验证（连续 3 次仍被拦下），已结束"
VERIFY_UNCOVERED_NOTE = "先在 App 里点这个连接器的登录，再搜索"
VERIFY_POST_NOTE = "验证只拦搜索提交，App 里可能过不了"
# The only executable text a made source may carry, written for a site that asked for verification while it was made.
# Both are constants: nothing from a page ever goes into them.  App: BookSourceEngine.applyLoginCheckIfNeeded binds
# ``result`` to the answer; JSEngine ``java.startBrowserAwait(url, title, false)`` shows the page to the user, and
# ``java.getStrResponse()`` sends the original request (GET or POST) again.  Same calls as Legado.
VERIFY_LOGIN_CHECK_JS = r"""(function () {
  var body = String(result.body() || "");
  var code = Number(result.code());
  var blocked = code === 403 || code === 503 || body.indexOf("_cf_chl_opt") >= 0
    || /<title[^>]*>[^<]*(just a moment|attention required|安全验证|人机验证)/i.test(body);
  if (!blocked || code === 429) {
    return result;
  }
  java.startBrowserAwait(String(result.url()), "请完成验证", false);
  return java.getStrResponse();
})()"""
VERIFY_HEADER = '@js:JSON.stringify({"User-Agent": String(java.getWebViewUA())})'
# the same condition as ``blocked`` in the script above: what it does not match never opens a page in the App
_TEMPLATE_TITLE_RE = re.compile(r"<title[^>]*>[^<]*(just a moment|attention required|安全验证|人机验证)", re.I)


def template_covers(status: int, body: str) -> bool:
    if status == 429:
        return False
    return status in (403, 503) or "_cf_chl_opt" in body or bool(_TEMPLATE_TITLE_RE.search(body))

STOP_BLOCK_CODES = ("challenge", "captcha", "login", "rate_limited", "forbidden")
USER_AGENT = vsp.DEFAULT_BROWSER_HEADERS["User-Agent"]

STAGE_LABELS = {
    "site": "打开网站", "book": "找一本书", "search": "搜索", "explore": "发现", "info": "详情", "toc": "目录",
    "content": "正文", "verify": "全链路验证",
}
REPORT_STAGES = ("search", "explore", "info", "toc", "content", "verify")
STATUS_MARK = {"ok": "✓", "warn": "△", "fail": "✗", "skip": "–", "running": "…"}
CONF_HIGH, CONF_MID, CONF_LOW = "高", "中", "低"

FIELD_LABELS = {
    "searchUrl": "搜索地址", "exploreUrl": "发现地址",
    "bookList": "书籍列表", "name": "书名", "author": "作者", "kind": "分类", "lastChapter": "最新章节",
    "intro": "简介", "coverUrl": "封面", "bookUrl": "详情页链接", "tocUrl": "目录链接",
    "chapterList": "目录列表", "chapterName": "章节名", "chapterUrl": "章节链接", "nextTocUrl": "目录下一页",
    "content": "正文", "nextContentUrl": "正文下一页", "replaceRegex": "正文净化（去广告）",
    "checkKeyWord": "校验用的搜索词",
}
RULE_GROUP_LABELS = {"ruleSearch": "搜索", "ruleExplore": "发现", "ruleBookInfo": "详情", "ruleToc": "目录",
                     "ruleContent": "正文"}

_CN_NUM = "0-9零〇一二两三四五六七八九十百千万"
CHAPTER_RE = re.compile(
    rf"第\s*[{_CN_NUM}]+\s*[章节回卷集话話篇幕部折]|chapter\s*[\divxlc]+|^\s*\d{{1,4}}\s*[\.、:：\-—]\s*\S"
    r"|^(?:序章?|楔子|引子|前言|后记|尾声|番外|终章|prologue|epilogue|preface|introduction)"
    r"|^(?:卷|volume|book|part|act|canto|section|letter|scene)\s*[\divxlc一二三四五六七八九十]+",
    re.I,
)
NEXT_PAGE_TEXTS = ("下一页", "下一頁", "下页", "下頁", "后一页", "next page", "next »", "next ›", "next")
NEXT_CHAPTER_RE = re.compile(r"下一[章节回篇话]|下一張|next\s*chapter", re.I)
PREV_NEXT_RE = re.compile(r"上一[章节回篇话页頁]|下一[章节回篇话页頁]|previous|next|返回目录|章节目录|回目录", re.I)
TOC_LINK_RE = re.compile(
    r"^(?:返回|回到|查看|点击)?(?:全部|完整|所有|更多)?(?:章节)?(?:目录|章节列表|全部章节|章节目录|更多章节)(?:列表)?$"
    r"|^(?:table of contents|contents|all chapters|chapter list|index)$", re.I)
PAGER_URL_RE = re.compile(r"[?&](?:page|p|pn|pg|pageno|pagenum|start|offset)=|/page[/_-]?\{n\}|index[_-]\{n\}", re.I)
READ_ONLINE_RE = re.compile(
    r"^(?:在线|立即|开始|点击|全文|免费)阅读$|^阅读全文$|^read(?: this book| it)?(?: online)?(?: now)?!?$|^read (?:the )?full text$",
    re.I)
DOWNLOAD_LINK_RE = re.compile(r"\.(?:epub|mobi|azw3|txt|pdf|zip|rar)(?:$|[?#.])", re.I)
FULL_TOC_HINT_RE = re.compile(r"全部|完整|所有|更多|查看|all\s", re.I)
NAV_STOP_RE = re.compile(
    r"^(?:首页|主页|书架|我的书架|登录|登陆|注册|搜索|帮助|关于|联系|客户端|下载|手机版|电脑版|充值|投稿|留言|收藏|繁體|繁体|简体"
    r"|阅读记录|阅读历史|最近阅读|临时书架|会员|作家专区|反馈|更多|more|home|login|log in|sign in|sign up|register|about"
    r"|help|contact|search|donate|rss|faq)$", re.I)
GENRE_RE = re.compile(
    r"玄幻|奇幻|武侠|仙侠|修真|都市|言情|历史|军事|科幻|游戏|网游|竞技|悬疑|灵异|恐怖|同人|女生|男生|全本|完本|完结|排行|榜"
    r"|穿越|耽美|轻小说|青春|校园|职场|其他|其它|分类|书库|最新|热门|推荐|fiction|fantasy|romance|mystery|adventure"
    r"|science|history|poetry|drama|popular|latest|genre|categor|bookshel", re.I)
CATEGORY_URL_HINT_RE = re.compile(
    r"sort|list|class|categor|fenlei|type|tag|channel|genre|shuku|rank|top|quanben|wanben|full|browse|finish|store|all",
    re.I)
BOOK_URL_HINT_RE = re.compile(r"book|novel|info|xiaoshuo|shu|txt|ebook|detail|work|title|manga|comic|story|read|html",
                              re.I)
NOT_BOOK_URL_HINT_RE = re.compile(
    r"sort|list|class|categor|fenlei|tag|author|writer|rank|top|user|login|regist|search|page|news|help|about|special",
    re.I)
CONTENT_HINT_RE = re.compile(r"content|chapter|article|booktext|read|txt|text|nr\b|neirong|zhengwen|htmlcontent|story",
                             re.I)
CONTENT_NEG_RE = re.compile(r"comment|footer|header|copyright|recommend|sidebar|intro|desc|nav|menu|tips|notice|share",
                            re.I)
PAYWALL_RE = re.compile(r"VIP\s*章节|订阅本章|购买本章|登录后(?:才能|可以)?阅读|付费阅读|需要订阅|本章为收费|开通会员后", re.I)
CAPTCHA_RE = re.compile(r"验证码|captcha|geetest|滑动验证|人机验证|安全验证|recaptcha|hcaptcha|turnstile", re.I)
MEDIA_RE = re.compile(r"<(?:audio|video)\b|\.m3u8\b|\.mp3\b|\.m4a\b|\.mp4\b", re.I)
SEARCH_INPUT_NAME_RE = re.compile(r"key|word|^q$|^s$|wd|search|kw|query|name|title|^k$", re.I)
SEARCH_FALLBACK_TEMPLATES = ("/search?q={{key}}", "/search.php?keyword={{key}}", "/search?keyword={{key}}")
LAZY_IMG_ATTRS = ("data-original", "data-src", "data-echo", "data-lazy", "data-url", "data-cover", "_src")
PLACEHOLDER_IMG_RE = re.compile(r"loading|blank|nocover|placeholder|lazy|grey|gray|spacer|data:image", re.I)
INLINE_TAGS = {"p", "br", "span", "font", "b", "i", "em", "strong", "u", "small", "big", "sub", "sup", "ruby", "rt"}
UNSTABLE_TOKEN_RE = re.compile(r"\d{3,}|^(?:css|sc|jsx|jss|styles?|svelte|emotion)-|__[A-Za-z0-9]{5,}$|^[a-z]{1,3}\d[a-z\d]{3,}$",
                               re.I)
STATE_TOKENS = {
    "active", "current", "on", "hover", "selected", "odd", "even", "first", "last", "clearfix", "cf", "fl", "fr",
    "left", "right", "hidden", "show", "hide", "visible", "open", "cur", "now", "lazy", "lazyload", "loaded", "row",
    "clear", "fix", "pull-left", "pull-right", "container", "wrap", "wrapper", "inner", "outer", "box", "item-first",
}
CHROME_TOKENS = {
    "nav", "navbar", "navigation", "menu", "header", "footer", "foot", "breadcrumb", "breadcrumbs", "crumbs",
    "crumb", "friendlink", "friendlinks", "copyright", "topbar", "toolbar", "pagination", "pager", "login",
}
# Suffixes under which unrelated owners register names: two hosts below one of them are the same site only when the
# label in front of the suffix is the same too.  A hand-kept extract (no dependency): country second levels, the
# provinces under .cn, and the hosting platforms that give every customer a sub-domain.
_CN_PROVINCES = ("bj sh tj cq he sx nm ln jl hl js zj ah fj jx sd ha hb hn gd gx hi sc gz yn xz sn gs qh nx xj tw hk "
                 "mo").split()
_COUNTRY_SECOND_LEVELS = {
    "cn": "com net org gov edu ac mil".split() + _CN_PROVINCES,
    "uk": "co org ac gov me net ltd plc sch".split(), "tw": "com org net edu idv gov".split(),
    "hk": "com org net edu idv gov".split(), "mo": "com org net edu gov".split(),
    "jp": "co ne or ac go ad ed gr lg".split(), "kr": "co or ne ac go re pe".split(),
    "au": "com net org edu gov id asn".split(), "nz": "co org net ac govt school".split(),
    "sg": "com org net edu gov per".split(), "my": "com org net edu gov".split(),
    "in": "co net org firm gen ind ac edu gov".split(), "id": "co or ac go web my".split(),
    "th": "co or ac go in".split(), "vn": "com net org edu gov".split(), "ph": "com net org edu gov".split(),
    "pk": "com net org edu gov".split(), "bd": "com net org edu gov".split(), "br": "com net org edu gov".split(),
    "mx": "com net org edu gob".split(), "ar": "com net org edu gob".split(), "co": "com net org edu gov".split(),
    "za": "co org net ac gov web".split(), "tr": "com org net edu gov".split(), "ru": "com net org pp".split(),
    "ua": "com net org edu gov".split(), "il": "co org net ac gov".split(), "sa": "com net org edu gov".split(),
    "eg": "com net org edu gov".split(), "es": "com org nom gob edu".split(), "pl": "com net org edu".split(),
    "at": "co or ac gv".split(), "it": "gov edu".split(), "fr": "com asso gouv".split(),
}
_HOSTING_SUFFIXES = (
    "github.io gitlab.io gitee.io pages.dev workers.dev r2.dev netlify.app vercel.app web.app firebaseapp.com "
    "appspot.com herokuapp.com onrender.com fly.dev deno.dev glitch.me surge.sh now.sh repl.co replit.app replit.dev "
    "blogspot.com wordpress.com wixsite.com weebly.com neocities.org readthedocs.io gitbook.io notion.site webflow.io "
    "framer.app framer.website myshopify.com azurewebsites.net cloudfront.net amazonaws.com pythonanywhere.com "
    "codeberg.page sourceforge.io js.org eu.org translate.goog altervista.org netlify.com vercel.dev"
).split()
PUBLIC_SUFFIXES = frozenset(
    [f"{second}.{country}" for country, seconds in _COUNTRY_SECOND_LEVELS.items() for second in seconds]
    + _HOSTING_SUFFIXES)
TWO_LEVEL_SUFFIXES = PUBLIC_SUFFIXES  # the earlier name


class MakerCancelled(Exception):
    """The user pressed stop."""


class UnsafeRule(Exception):
    """Something a page said would have become executable in the generated source; nothing is written out."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


class BudgetExceeded(Exception):
    """The request cap of this run is used up."""


class _Halt(debug_trace.DebugCancelled):
    """Raised inside the network layer to stop the run before the next request leaves.  A ``BaseException`` (like the
    engine's own cancel signal) so that none of the engine's ``except Exception`` handlers can swallow it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Refused(OSError):
    """One request this run will not make or will not read to the end (another site, an oversized page)."""


class SiteBlocked(Exception):
    """The site cannot be read without something this tool will not do (verification, login, script rendering)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Inert rules: nothing a page says may become something the engine runs
# ---------------------------------------------------------------------------
# The rule engine runs ``{{...}}``, ``<js>...</js>`` and ``@js:...``, expands ``@get:{}`` / ``@put:{}`` / ``{$.x}`` and
# reads request options after ``url,{``.  Everything this tool writes into a rule is built from what a web page says
# (addresses, parameter names, class names, link captions, titles, repeated lines), so a page could otherwise plant
# code that the App would run for whoever imports the source.  Two layers, one check:
#   * on the way in, page strings pass ``page_text`` / ``page_url`` / ``page_regex`` (dropped, or percent-encoded);
#   * on the way out, ``rule_violation`` looks at the finished rule: before it is replayed offline, before a search
#     request is built from it, when it is recorded, and once more over the whole source (``source_violations``).
# The only templates that may remain are the ones this tool writes itself: ``{{key}}`` / ``{{page}}`` in addresses,
# ``{{$.field}}`` in rules for JSON answers, and the fixed request options it serialises itself.

_EXEC_RE = re.compile(r"\{\{|\}\}|<\s*/?\s*js\s*>|@\s*(?:js|put|get)\s*:|@\s*web(?:js|view)|\{\s*\$\s*[.\[]", re.I)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_OWN_URL_TEMPLATE_RE = re.compile(r"\{\{(?:key|page)\}\}")
_OWN_JSON_TEMPLATE_RE = re.compile(r"\{\{\$(?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])+\}\}")
_URL_UNSAFE_RE = re.compile(r"[{}<>\"`^|\\\s\x00-\x1f\x7f]")
_RULE_SYNTAX_RE = re.compile(r"[@#{}<>]|&&|\|\||%%")
_RULE_GROUPS = ("ruleSearch", "ruleExplore", "ruleBookInfo", "ruleToc", "ruleContent")
_RULE_FIELDS = frozenset(FIELD_LABELS) - {"searchUrl", "exploreUrl"}
_OPTION_KEYS = frozenset({"method", "body", "charset"})
_TEXT_KEYS = ("bookSourceName", "bookSourceGroup", "bookSourceComment")
_PLAIN_KEYS = {"bookSourceType": int, "enabled": bool, "enabledExplore": bool, "enabledCookieJar": bool,
               "lastUpdateTime": int, "customOrder": int, "weight": int}


def exec_fragment(text: Any, allow: str = "") -> str:
    """The first piece of ``text`` the rule engine would run or expand; ``""`` when the text is inert.

    ``allow="url"`` keeps the tool's own ``{{key}}`` / ``{{page}}``; ``allow="json"`` keeps its ``{{$.field}}``."""
    value = "" if text is None else str(text)
    control = _CONTROL_RE.search(value)
    if control is not None:
        return repr(control.group(0))
    if allow == "url":
        value = _OWN_URL_TEMPLATE_RE.sub(" ", value)
    elif allow == "json":
        value = _OWN_JSON_TEMPLATE_RE.sub(" ", value)
    found = _EXEC_RE.search(value)
    return found.group(0) if found is not None else ""


def page_text(value: Any, *, rule_part: bool = False) -> str:
    """Words taken from a page (a site name, a link caption, a category title) as they may appear in the source;
    ``""`` when they carry something the engine would run.  ``rule_part``: the words go inside a rule
    (``text.xxx@href``), where rule punctuation is not allowed either."""
    text = " ".join(str(value or "").split())
    if not text or exec_fragment(text):
        return ""
    if rule_part and _RULE_SYNTAX_RE.search(text):
        return ""
    return text


def category_title(text: Any) -> str:
    """A category name from a page as the title of an exploreUrl entry; ``""`` when it cannot be one.  An entry is a
    ``title::url`` line: a title may not contain ``::``, may not start like a JSON list (``[``) or a script (``@``),
    and may carry no rule punctuation (``&&`` ``||`` and the like would be read as separators)."""
    title = " ".join(str(text or "").replace("::", " ").split())
    if exec_fragment(title):
        return ""  # looked at before anything is trimmed: "@js:..." must not survive as "js:..."
    if title.startswith(("[", "【")) and title.endswith(("]", "】")):
        title = title[1:-1]
    return page_text(title.lstrip("[@ ").strip(), rule_part=True)


def page_url(url: Any) -> str:
    """An address taken from a page, safe to write into a rule: ``""`` when it carries an executable fragment; stray
    braces, angle brackets, quotes and blanks are percent-encoded, so ``,{`` can never start request options."""
    text = str(url or "").strip()
    if not text or exec_fragment(text):
        return ""
    return _URL_UNSAFE_RE.sub(lambda m: "".join(f"%{byte:02X}" for byte in m.group(0).encode("utf-8")), text)


def page_regex(text: Any) -> str:
    """A regular expression that matches ``text`` literally; ``""`` when the text carries an executable fragment.
    ``re.escape`` puts a backslash in front of ``#`` ``{`` ``}`` ``|`` ``&``, so nothing of the text is rule syntax."""
    value = str(text or "")
    if not value or exec_fragment(value):
        return ""
    return re.escape(value)


def _options_violation(tail: str) -> str:
    try:
        options = json.loads("{" + tail)
    except ValueError:
        return "请求选项不是工具自己写的"
    if not isinstance(options, dict) or set(options) - _OPTION_KEYS:
        return "请求选项里有工具不会写的项"
    if options.get("method", "POST") not in ("GET", "POST"):
        return "请求方式不对"
    charset = options.get("charset", "utf-8")
    if not isinstance(charset, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,24}", charset):
        return "编码名不对"
    body = options.get("body", "")
    if not isinstance(body, str):
        return "请求内容不是文字"
    fragment = exec_fragment(body, "url")
    if fragment:
        return f"请求内容里有可执行片段 {fragment}"
    if _URL_UNSAFE_RE.search(_OWN_URL_TEMPLATE_RE.sub("", body)):
        return "请求内容里有没编码的字符"
    return ""


def _url_violation(value: Any, allow: str = "url") -> str:
    if not isinstance(value, str):
        return "不是文字"
    head, sep, tail = value.partition(",{")
    if sep:
        reason = _options_violation(tail)
        if reason:
            return reason
    fragment = exec_fragment(head, allow)
    if fragment:
        return f"地址里有可执行片段 {fragment}"
    if _URL_UNSAFE_RE.search(_OWN_URL_TEMPLATE_RE.sub("", head) if allow == "url" else head):
        return "地址里有没编码的特殊字符"
    if not re.match(r"https?://[^/\s]", head, re.I):
        return "不是 http(s) 地址"
    return ""


# a query name that says the value is somebody's: such a query never goes into a source
_PERSONAL_QUERY_RE = re.compile(
    r"token|auth|sess|sid$|^sid|(^|_)key|key$|secret|sign|sig$|ticket|jwt|cred|pass|pwd|user|uid|account|acct|member|"
    r"login|email|mail|phone|mobile|code|nonce|state|otp", re.I)
_OPAQUE_VALUE_RE = re.compile(r"(?=[^0-9]*[0-9])(?=[^A-Za-z]*[A-Za-z])[A-Za-z0-9+/=_.\-]{20,}|[0-9a-fA-F]{16,}")


def _personal_query(query: str) -> bool:
    return any(_PERSONAL_QUERY_RE.search(name) or _OPAQUE_VALUE_RE.fullmatch(value)
               for name, value in parse_qsl(query, keep_blank_values=True))


def _token_segment(segment: str) -> bool:
    """A path segment that looks like a key or session made for one visitor, not like a page name."""
    if any(len(word) >= 16 and re.search(r"[A-Za-z]", word) and re.search(r"[0-9]", word)
           and (len(word) >= 20 or re.fullmatch(r"[0-9a-fA-F]+", word)) for word in re.split(r"[-_.:~]", segment)):
        return True
    return len(segment) >= 24 and all(re.search(kind, segment) for kind in ("[a-z]", "[A-Z]", "[0-9]"))


def login_address(url: str) -> str:
    """The page that was stopped, as the source's ``loginUrl``: a plain address of that site, without fragment,
    user name, path parameters or a query that looks like somebody's account or token."""
    parts = urlsplit(url)
    host = parts.netloc.rpartition("@")[2]
    path = parts.path.partition(";")[0]
    segments = path.split("/")
    for position, segment in enumerate(segments):
        if _token_segment(segment):
            path = "/".join(segments[:position]) + "/"  # stop before it
            break
    query = "" if _personal_query(parts.query) else parts.query
    for candidate in (query, ""):
        address = f"{parts.scheme}://{host}{path}" + (f"?{candidate}" if candidate else "")
        if not rule_violation("loginUrl", address):
            return address
    return origin_of(url)


def rule_violation(path: str, rule: Any) -> str:
    """Why ``rule`` may not be stored under ``path`` or given to the engine; ``""`` when it is fine.

    This is the one check every generated rule passes (see the note above): rule fields may carry no executable
    fragment at all, addresses only the tool's own templates and options, and fields this tool never writes are
    refused outright."""
    group, _, name = path.rpartition(".")
    if group:
        if group not in _RULE_GROUPS or name not in _RULE_FIELDS:
            return "工具不会写这个字段"
        if not isinstance(rule, str):
            return "不是文字"
        fragment = exec_fragment(rule, "" if name == "checkKeyWord" else "json")
        return f"有可执行片段 {fragment}" if fragment else ""
    if path == "searchUrl":
        return _url_violation(rule) if rule else ""
    if path == "exploreUrl":
        if not isinstance(rule, str):
            return "不是文字"
        for line in rule.split("\n"):
            if not line.strip():
                continue
            title, sep, url = line.partition("::")
            if not sep or exec_fragment(title) or title.lstrip().startswith(("@", "[")) or "&&" in title or "||" in title:
                return "发现入口的名字或格式不对"
            reason = _url_violation(url)
            if reason:
                return reason
        return ""
    if path == "bookSourceUrl":
        return _url_violation(rule, "")
    if path == "loginUrl":
        reason = _url_violation(rule, "")
        if reason:
            return reason
        parts = urlsplit(rule)
        if ",{" in rule or "#" in rule or "@" in parts.netloc or _personal_query(parts.query):
            return "登录地址只能是不带账号或令牌的网址"
        return ""
    if path == "loginCheckJs":
        return "" if rule == VERIFY_LOGIN_CHECK_JS else "不是工具自己的固定模板"
    if path == "header":
        if rule == VERIFY_HEADER:
            return ""
        try:
            header = json.loads(rule) if isinstance(rule, str) else None
        except ValueError:
            header = None
        if not isinstance(header, dict) or set(header) - {"User-Agent"} or exec_fragment(header.get("User-Agent")):
            return "请求头不是工具自己写的"
        return ""
    if path in _TEXT_KEYS:
        fragment = exec_fragment(rule) if isinstance(rule, str) else "不是文字"
        return f"有可执行片段 {fragment}" if fragment else ""
    if path in _PLAIN_KEYS:
        return "" if isinstance(rule, _PLAIN_KEYS[path]) else "类型不对"
    return "工具不会写这个字段"


def source_violations(source: Any) -> list[tuple[str, str]]:
    """Every ``(path, reason)`` that keeps ``source`` from being written out (empty = the whole source is inert)."""
    if not isinstance(source, dict):
        return [("", "不是书源")]
    out: list[tuple[str, str]] = []
    for key, value in source.items():
        if key in _RULE_GROUPS:
            if not isinstance(value, dict):
                out.append((key, "不是规则组"))
                continue
            for name, rule in value.items():
                reason = rule_violation(f"{key}.{name}", rule)
                if reason:
                    out.append((f"{key}.{name}", reason))
        else:
            reason = rule_violation(str(key), value)
            if reason:
                out.append((str(key), reason))
    return out


# ---------------------------------------------------------------------------
# URL helpers
# ---------------------------------------------------------------------------

def normalize_input_url(raw: str) -> str:
    """``example.com/a`` -> ``https://example.com/a``; raises ``ValueError`` for anything that is not http(s)."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("请输入网址")
    if exec_fragment(text):
        # said at once, not after a whole run: such an address could only end up in a rule the tool refuses to write
        raise ValueError("网址里有会被当成脚本执行的内容（例如 @js:、{{ }}、<js>），请只输入普通的网页地址")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", text):
        text = "https://" + text
    try:
        parts = urlsplit(text)
        host = parts.hostname or ""
        _port = parts.port
    except ValueError:
        raise ValueError("网址格式不对，请检查后再试") from None
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise ValueError("只支持 http:// 或 https:// 开头的网址")
    if re.search(r"[\s<>\"'{}|\\^`]", text) or not re.fullmatch(r"[^\s/?#@]+", host) or (parts.username or parts.password):
        raise ValueError("网址格式不对，请检查后再试")
    return urldefrag(text)[0]


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _is_ip_or_local(host: str) -> bool:
    return bool(re.fullmatch(r"[\d.]+|\[?[0-9a-fA-F:]+\]?", host)) or host == "localhost" or "." not in host


def base_domain(host: str) -> str:
    """The registrable name of ``host``: the public suffix plus one label (``a.b.co.uk`` -> ``b.co.uk``).  A host that
    is itself a public suffix (a hosting platform's own name) stays as it is."""
    host = (host or "").lower().strip(".")
    if _is_ip_or_local(host):
        return host
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    if ".".join(labels[-2:]) in PUBLIC_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def same_site(a: str, b: str) -> bool:
    """Same host, or two hosts of the same registrable domain (``www.`` / ``m.`` variants of one site)."""
    pa, pb = urlsplit(a), urlsplit(b)
    ha, hb = (pa.hostname or "").lower(), (pb.hostname or "").lower()
    if not ha or not hb:
        return False
    if _is_ip_or_local(ha) or _is_ip_or_local(hb):
        return ha == hb and (pa.port or 0) == (pb.port or 0)
    return base_domain(ha) == base_domain(hb)


def site_suffix(url: str) -> str:
    """The registrable domain ``same_site`` compares, ``""`` for an address or a local name."""
    host = (urlsplit(url).hostname or "").lower()
    return "" if not host or _is_ip_or_local(host) else base_domain(host)


def url_shape(url: str) -> str:
    """``/book/123/45.html?id=6`` -> ``/book/{n}/{n}.html?id``: the URL with every number replaced."""
    parts = urlsplit(url)
    path = re.sub(r"\d+", "{n}", parts.path or "/")
    keys = sorted({key for key, _value in parse_qsl(parts.query, keep_blank_values=True)})
    return path + ("?" + "&".join(keys) if keys else "")


def slug_shape(url: str) -> str:
    """``/novel/some-title.html`` -> ``/novel/{s}.html`` (for sites whose book links carry a name, not a number)."""
    parts = urlsplit(url)
    path = parts.path or "/"
    trailing = path.endswith("/")
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        return "/"
    last = segments[-1]
    stem, dot, ext = last.rpartition(".")
    segments[-1] = "{s}" + (dot + ext if dot and len(ext) <= 5 and stem else "")
    return "/" + "/".join(segments) + ("/" if trailing else "")


def dir_of(url: str) -> str:
    path = urlsplit(url).path or "/"
    return path if path.endswith("/") else path.rsplit("/", 1)[0] + "/"


def stem_of(url: str) -> str:
    """Path without a trailing slash / ``index.*`` / extension: the prefix the sub-pages of a page share."""
    path = urlsplit(url).path or "/"
    path = re.sub(r"/index\.[a-z0-9]{2,5}$", "/", path, flags=re.I)
    if path.endswith("/"):
        return path.rstrip("/")
    last = path.rsplit("/", 1)[-1]
    if "." in last and len(last.rsplit(".", 1)[-1]) <= 5:
        return path.rsplit(".", 1)[0]
    return path


@dataclass
class BookShape:
    kind: str  # "num" | "slug"
    pattern: str

    @classmethod
    def of(cls, url: str) -> "BookShape":
        shape = url_shape(url)
        return cls("num", shape) if "{n}" in shape else cls("slug", slug_shape(url))

    def matches(self, url: str) -> bool:
        if self.kind == "num":
            return url_shape(url) == self.pattern
        return slug_shape(url) == self.pattern and "{n}" not in url_shape(url).split("?")[0].rsplit("/", 2)[0]


# ---------------------------------------------------------------------------
# Pages and fetching
# ---------------------------------------------------------------------------

_RAW_TEXT_TAGS = ("script", "style", "noscript", "template")


def strip_markup(markup: str) -> str:
    """``markup`` without tags, comments and script / style bodies.

    One forward pass with ``str.find``: a regular expression for the same job backtracks quadratically on a page
    full of unclosed ``<`` (a megabyte of them took minutes), and a page is whatever a server decides to send."""
    text = markup or ""
    if "<" not in text:
        return text
    low = text.lower()
    out: list[str] = []
    pos, size = 0, len(text)
    while pos < size:
        lt = text.find("<", pos)
        if lt < 0:
            out.append(text[pos:])
            break
        if lt > pos:
            out.append(text[pos:lt])
        if low.startswith("!--", lt + 1):
            end = text.find("-->", lt + 4)
            if end < 0:
                break  # an unclosed comment hides the rest of the page
            pos = end + 3
            out.append(" ")
            continue
        follow = text[lt + 1: lt + 2]
        if not (follow.isalpha() or follow in "/!?"):
            out.append("<")  # "1 < 2": not a tag
            pos = lt + 1
            continue
        gt = text.find(">", lt + 1)
        if gt < 0:
            out.append(text[lt:])  # a tag that never ends: what follows is text
            break
        pos = gt + 1
        out.append(" ")
        for name in _RAW_TEXT_TAGS:
            after = lt + 1 + len(name)
            if low.startswith(name, lt + 1) and not low[after:after + 1].isalnum():
                close = low.find("</" + name, pos)
                end = text.find(">", close) if close >= 0 else -1
                pos = size if end < 0 else end + 1  # never closed: it hides the rest of the page, as in a browser
                break
    return "".join(out)


def iter_tags(markup: str, name: str, limit: int = 2000) -> Iterable[str]:
    """Every ``<name ...>`` start tag of ``markup`` (any case), each at most ``limit`` characters.  Linear on junk:
    the search for the closing ``>`` never looks further than ``limit``, and a start without one is passed over."""
    low = (markup or "").lower()
    needle = "<" + name.lower()
    pos = 0
    while True:
        at = low.find(needle, pos)
        if at < 0:
            return
        follow = low[at + len(needle): at + len(needle) + 1]
        end = low.find(">", at, at + limit)
        if end < 0:
            pos = at + len(needle)  # only this start is given up: a real tag may follow right behind it
            continue
        pos = end + 1
        if follow and (follow.isalnum() or follow in "-_:"):
            continue  # a longer tag name that merely starts the same way
        yield markup[at:end + 1]


_PASSWORD_INPUT_RE = re.compile(r"type\s*=\s*['\"]?password", re.I)


@dataclass
class Page:
    url: str
    final_url: str
    status: int
    text: str
    charset: str = ""
    content_type: str = ""
    method: str = "GET"
    error: str = ""
    unknown_charset: str = ""  # a declared encoding this tool cannot decode (the text is then not trustworthy)
    refused: bool = False  # not read on purpose (another site, an oversized answer); ``error`` says which
    _soup: Any = field(default=None, repr=False)
    _visible: str | None = field(default=None, repr=False)

    @property
    def soup(self) -> BeautifulSoup:
        if self._soup is None:
            self._soup = BeautifulSoup(self.text or "", "lxml")
        return self._soup

    @property
    def is_json(self) -> bool:
        head = (self.text or "").lstrip()[:1]
        return head in ("{", "[") and vsp.is_json_content(self.text)

    @property
    def visible_text(self) -> str:
        if self._visible is None:
            self._visible = " ".join(html_lib.unescape(strip_markup(self.text or "")).split())
        return self._visible

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 400 and bool((self.text or "").strip())


_CAPTCHA_CONTROL_TAGS = ("input", "img", "iframe", "form", "div", "span", "button", "canvas", "label")
_CAPTCHA_CONTROL_RE = re.compile(r"captcha|verif|vcode|checkcode|validatecode|authcode|yzm|sitekey|geetest|turnstile|验证", re.I)
PROSE_MIN_CHARS = 200  # this much running text in one block is a chapter (or an introduction), not a gate


def _has_captcha_control(lowered: str) -> bool:
    """A control to pass a verification with: a code field, a code picture, a widget container, a verify form.
    Only element tags are looked at, never script bodies or ``<script src>``."""
    for name in _CAPTCHA_CONTROL_TAGS:
        for seen, tag in enumerate(iter_tags(lowered, name, 400)):
            if seen >= 500:
                break
            if _CAPTCHA_CONTROL_RE.search(tag):
                return True
    return False


def _reads_as_content(page: Page) -> bool:
    """The page visibly carries a book: book metadata, a chapter list, or a stretch of running text.  Such a page is
    read, whatever else is on it (a login box in the header, a comment form with a verification widget)."""
    try:
        if Maker._has_book_metadata(page):
            return True
        cluster = find_chapter_cluster(page)
        if cluster is not None and len(cluster.items) >= 3:
            return True
        block = find_content_block(page)
        return block is not None and block.text_len >= PROSE_MIN_CHARS and len(block.el.find_all("a")) <= 5
    except Exception:  # noqa: BLE001 - a page nothing can be read from is not content
        return False


# Marks a normal page carries too: Cloudflare's background "jsd" script, a captcha widget on a comment form.
_WEAK_ANTI_BOT_MARKERS = ("challenge-platform", "challenges.cloudflare.com", "hcaptcha", "cf-turnstile",
                          "g-recaptcha", "recaptcha")
_CHALLENGE_TITLE_RE = re.compile(r"<title[^>]*>[^<]*(just a moment|attention required|安全验证|人机验证)")
# a verification widget placed on the page (an element, not a script that is only loaded)
_WIDGET_TAGS = ("div", "iframe", "form")
_WIDGET_RE = re.compile(r"h-captcha|cf-turnstile|g-recaptcha|data-sitekey|challenges\.cloudflare\.com|hcaptcha\.com/|"
                        r"recaptcha/api2")


# a widget drawn by script leaves no element in the page as it is served
_WIDGET_SCRIPT_RE = re.compile(r"challenges\.cloudflare\.com/turnstile|(?:turnstile|hcaptcha|grecaptcha)\.render\s*\(")
_GATE_WORDS_RE = re.compile(r"验证|verify|verification|human|robot|security check|one more step", re.I)
_DECORATION_RE = re.compile(r"captcha|logo|icon|avatar|loading|spacer|blank|favicon")


def _has_text_box(lowered: str) -> bool:
    """A sign-in, search, comment or contact form."""
    if next(iter(iter_tags(lowered, "textarea", 400)), None) is not None:
        return True
    for _seen, tag in zip(range(500), iter_tags(lowered, "input", 400)):
        kind = re.search(r"\stype\s*=\s*[\"']?([a-z]+)", tag)
        if kind is None or kind.group(1) in ("text", "search", "password"):
            return True
    return False


def _content_images(lowered: str) -> int:
    return sum(1 for _seen, tag in zip(range(50), iter_tags(lowered, "img", 1000)) if not _DECORATION_RE.search(tag))


def _is_widget_gate(page: Page, lowered: str) -> bool:
    """A page that is nothing but a verification widget (``One more step``): no text box (sign-in, search, comment),
    no pictures to look at, and nothing on it reads as a book."""
    placed = bool(_WIDGET_SCRIPT_RE.search(lowered)) or any(
        _WIDGET_RE.search(tag) for name in _WIDGET_TAGS
        for _seen, tag in zip(range(500), iter_tags(lowered, name, 400)))
    if not placed or _has_text_box(lowered) or _content_images(lowered) >= 2:
        return False
    return not _reads_as_content(page)


def detect_block(page: Page) -> tuple[str, str] | None:
    """``(code, Chinese explanation)`` when ``page`` is not readable content, else ``None``."""
    if page.status == 0:
        return ("refused", page.error) if page.refused else ("network", f"无法连接网站（{page.error or '请求失败'}）")
    lowered = (page.text or "").lower()
    visible = page.visible_text
    marked = [marker for marker in vsp._HTTP_ANTI_BOT_MARKERS if marker in lowered]
    if marked and (page.status in (403, 429, 503) or (len(visible) < 800 and (
            any(marker not in _WEAK_ANTI_BOT_MARKERS for marker in marked)
            or _CHALLENGE_TITLE_RE.search(lowered[:4000])))):
        return "challenge", "网站开启了人机验证（Cloudflare 一类的防护），工具不会绕过它"
    if page.status in (401, 403):
        return "forbidden", f"网站拒绝访问（HTTP {page.status}），可能需要登录或限制了访问来源"
    if page.status == 429:
        return "rate_limited", "网站提示访问过于频繁（HTTP 429），请过一段时间再试"
    if page.status == 404:
        return "not_found", "页面不存在（HTTP 404），请检查网址"
    if page.status >= 400:
        return "http_error", f"网站返回错误（HTTP {page.status}）"
    if page.is_json:
        return None
    sparse = len(visible) < 1500 and lowered.count("<a ") < 8  # a gate page: little text, hardly any links
    if sparse:
        # A gate asks for the code in words the visitor can read AND shows the control to enter it.  The word alone
        # may be part of a story, the control alone (or a script that is merely loaded) may belong to a comment form.
        wants_code = bool(CAPTCHA_RE.search(visible)) and _has_captcha_control(lowered)
        wants_login = any(_PASSWORD_INPUT_RE.search(tag) for tag in iter_tags(lowered, "input", 400))
        if (wants_code or wants_login) and not _reads_as_content(page):
            if wants_code:
                return "captcha", "网站要求输入验证码 / 完成安全验证，工具不会绕过它"
            return "login", "网站要求先登录才能访问，工具不处理登录"
    # a verification widget with no words the rules above know (``One more step``)
    # A Turnstile gate may keep the site's navigation; with that many links it also has to say what it wants.
    linked_gate = len(visible) < 800 and ("cf-turnstile" in lowered or "challenges.cloudflare.com/turnstile" in lowered
                                          or "turnstile.render" in lowered) and bool(_GATE_WORDS_RE.search(visible))
    if (sparse or linked_gate) and _is_widget_gate(page, lowered):
        return "challenge", "网站要求先完成人机验证，工具不会绕过它"
    if len(visible) < 120 and "<script" in lowered:
        return "js_render", "页面内容由脚本生成（需要 JS 渲染），普通抓取拿不到书籍内容"
    if len(visible) < 20:
        return "empty", "页面是空的，没有可分析的内容"
    return None


class Fetcher:
    """Every request of one run: same site only, counted, paced, cancellable, size-capped.

    The fetcher is also the run's request gate (``net_guard.request_gate_scope``): ``before_hop`` is called by the
    guarded HTTP adapter for the first request and for every redirect hop of every session used inside the scope,
    whoever created it (this class, the offline rule replay, a script of the engine, the final validation chain).
    The rules live there, so they hold for requests this class never sees:

    * another site is refused before anything is sent (a redirect is judged hop by hop);
    * every hop counts against ``max_requests`` and waits ``interval`` seconds after the previous one, failed ones
      included; when the cap is used up or the user presses stop while waiting, the hop is not sent;
    * once the run has stopped (``halt_reason``) no further hop leaves, whatever the caller does with the exception;
    * a response larger than ``MAX_PAGE_BYTES`` is not read to the end.
    """

    def __init__(self, start_url: str, *, max_requests: int, interval: float, timeout: int,
                 cancelled: Callable[[], bool], on_fetch: Callable[[Page, int, str], None],
                 verification: Any = None) -> None:
        # R330: ``verification`` is the link to a browser window the user operates (``None``: no window, as before)
        self.verification = verification
        self.verified = False  # the user completed a verification: every later hop goes through that window
        self.verify_prompts = 0  # prompts since the last answer that was not blocked
        self.walls: list[tuple[int, str, bool, str, str]] = []  # (status, kind, template_covers, address, method) passed
        self.verify_lock = threading.RLock()
        self.site_url = start_url
        self.max_requests = min(HARD_MAX_REQUESTS, max(4, int(max_requests)))
        self.interval = max(0.0, float(interval))
        self.timeout = max(3, int(timeout))
        self.cancelled = cancelled
        self.on_fetch = on_fetch
        self.header = json.dumps({"User-Agent": USER_AGENT}, ensure_ascii=False)
        self.count = 0
        self.last_at = 0.0
        self.cache: dict[tuple[str, str, str], Page] = {}
        self.halt_reason = ""  # "" | cancel | budget | blocked: set once, then nothing more is sent
        self.halt_block: tuple[str, str] | None = None
        self.offsite: list[str] = []  # addresses on other sites that were refused (never requested)
        self.oversize: list[str] = []  # addresses whose answer was larger than MAX_PAGE_BYTES
        self.rebind(start_url)

    def rebind(self, url: str) -> None:
        self.site_url = url
        self.stub = {"bookSourceUrl": origin_of(url), "bookSourceName": "maker", "header": self.header,
                     "enabledCookieJar": True}
        self.session = vsp.make_source_session(self.stub)
        self.runtime = vsp.make_runtime(self.stub)

    @property
    def left(self) -> int:
        return self.max_requests - self.count

    def allows(self, url: str) -> bool:
        return same_site(self.site_url, url)

    # -- stopping ---------------------------------------------------------------------------------
    def _stop(self, reason: str) -> None:
        if not self.halt_reason:
            self.halt_reason = reason
        raise _Halt(self.halt_reason)

    def block(self, code: str, message: str) -> None:
        """The site answered with a verification / login / rate limit: from now on nothing more is sent."""
        if not self.halt_reason:
            self.halt_reason, self.halt_block = "blocked", (code, message)

    def raise_halt(self) -> None:
        """Turn a stop that happened in the network layer into the exception the pipeline handles."""
        if self.halt_reason == "cancel":
            raise MakerCancelled()
        if self.halt_reason == "blocked" and self.halt_block is not None:
            raise SiteBlocked(*self.halt_block)
        if self.halt_reason == "budget":
            raise BudgetExceeded()

    def check_cancel(self) -> None:
        if self.cancelled():
            if not self.halt_reason:
                self.halt_reason = "cancel"
            raise MakerCancelled()
        self.raise_halt()

    def pace(self) -> None:
        """Wait until ``interval`` seconds have passed since the previous request; stop is checked all the while."""
        while True:
            if self.cancelled():
                self._stop("cancel")
            wait = self.last_at + self.interval - time.monotonic()
            if wait <= 0:
                return
            time.sleep(min(wait, 0.05))

    # -- the gate (called by net_guard for every hop) ------------------------------------------------
    def before_hop(self, request: Any) -> None:
        url = str(getattr(request, "url", "") or "")
        if self.halt_reason:
            raise _Halt(self.halt_reason)
        if not self.allows(url):
            self.offsite.append(url)
            raise requests.exceptions.ConnectionError(_Refused(f"another site, not requested: {origin_of(url)}"),
                                                      request=request)
        if self.left <= 0:
            self._stop("budget")
        self.pace()
        self.count += 1
        self.last_at = time.monotonic()

    # -- verification by the user (R330) ------------------------------------------------------------
    def exchange(self, request: Any, send: Callable[[], Any]) -> Any:
        """Carry out one hop.  When the answer asks for something only a person can do, wait for the user to do it in
        the browser window, then ask again for the same request from that window."""
        if self.verification is None:
            return send()
        with self.verify_lock:
            while True:
                response = self.browser_send(request) if self.verified else send()
                self.after_hop(request, response)  # the size cap, before the answer is read
                found = self.verification_needed(request, response)
                if found is None:
                    if response.status_code < 400:
                        self.verify_prompts = 0
                    return response
                if self.verify_prompts >= MAX_VERIFY_ATTEMPTS:
                    self.block(found[0], VERIFY_REJECTED)
                    return response
                self.verify_prompts += 1
                response.close()
                body = request.body.encode("utf-8") if isinstance(request.body, str) else request.body
                done = self.verification.wait_for_user(
                    url=request.url, method=request.method, headers=dict(request.headers), body=body,
                    site=self.site_url, code=found[0], message=found[1], attempt=self.verify_prompts,
                    cancelled=self.cancelled)
                if not done or self.cancelled():
                    self._stop("cancel")
                self.verified = True
                self.walls.append((int(response.status_code), found[0],
                                   template_covers(int(response.status_code), vsp.decode_response_text(response)),
                                   request.url, str(request.method or "GET").upper()))
                if self.left <= 0:
                    self._stop("budget")
                self.pace()
                self.count += 1
                self.last_at = time.monotonic()

    def verification_needed(self, request: Any, response: Any) -> tuple[str, str] | None:
        status = int(response.status_code)
        if status == 429 or 300 <= status < 400:
            return None
        url = str(request.url)
        page = Page(url=url, final_url=url, status=status, text=vsp.decode_response_text(response),
                    content_type=str(response.headers.get("Content-Type") or ""), method=str(request.method))
        blocked = detect_block(page)
        return blocked if blocked is not None and blocked[0] in VERIFY_CODES else None

    def browser_send(self, request: Any) -> Any:
        """The hop, sent by the verified browser window.  It does not follow redirects: a 3xx comes back here and
        requests walks it through ``before_hop`` like any other."""
        allow_private = net_guard.network_allows_private()
        ok, reason = net_guard.check_url_allowed(request.url, allow_private)
        if not ok:
            raise requests.exceptions.ConnectionError(net_guard.BlockedAddressError(request.url, reason),
                                                      request=request)
        body = request.body.encode("utf-8") if isinstance(request.body, str) else request.body
        answer = self.verification.fetch(url=request.url, method=request.method, headers=dict(request.headers),
                                         body=body, timeout=self.timeout, max_bytes=MAX_PAGE_BYTES,
                                         cancelled=self.cancelled)
        if self.cancelled():
            self._stop("cancel")
        if answer.get("tooLarge"):
            self.oversize.append(request.url)
            raise requests.exceptions.ConnectionError(_Refused("response too large"), request=request)
        if answer.get("error"):
            raise requests.exceptions.ConnectionError(_Refused(str(answer["error"])), request=request)
        response = requests.Response()
        response.status_code = int(answer.get("status") or 0)
        response.headers = requests.structures.CaseInsensitiveDict(answer.get("headers") or {})
        response.url = request.url
        response.request = request
        response.encoding = requests.utils.get_encoding_from_headers(response.headers)
        response._content = bytes(answer.get("body") or b"")
        response._content_consumed = True
        return response

    def after_hop(self, request: Any, response: Any) -> None:
        if getattr(response, "_readori_capped", False):
            return
        response._readori_capped = True
        self.last_at = time.monotonic()
        url = str(getattr(request, "url", "") or "")
        declared = str(response.headers.get("Content-Length") or "").strip()
        if declared.isdigit() and int(declared) > MAX_PAGE_BYTES:
            self.oversize.append(url)
            raise requests.exceptions.ConnectionError(_Refused("response too large"), request=request)
        raw = getattr(response, "raw", None)
        stream = getattr(raw, "stream", None)
        if stream is None:
            return

        def capped(amt: int | None = 2 ** 16, decode_content: bool | None = None) -> Iterable[bytes]:
            total = 0
            for chunk in stream(amt, decode_content=decode_content):
                total += len(chunk)  # counted after decompression: a small gzip of a huge page is still huge
                if total > MAX_PAGE_BYTES:
                    self.oversize.append(url)
                    response.close()
                    raise requests.exceptions.ConnectionError(_Refused("response too large"), request=request)
                yield chunk

        raw.stream = capped

    # -- reading a page -----------------------------------------------------------------------------
    def get(self, url: str, *, stage: str, method: str = "GET", body: str | None = None,
            charset: str | None = None, headers: dict[str, str] | None = None, reserve: int = 0) -> Page:
        url = urldefrag(url)[0]
        key = (method.upper(), url, body or "")
        if key in self.cache:
            return self.cache[key]
        self.check_cancel()
        if not self.allows(url):
            self.offsite.append(url)
            return Page(url=url, final_url=url, status=0, text="", error="不是这个网站的地址，没有访问", refused=True)
        if self.left - reserve <= 0:
            raise BudgetExceeded()
        meta: dict[str, Any] = {}
        vsp.begin_network_stage()
        request_headers = dict(headers) if headers is not None else dict(getattr(self.runtime, "headers", {}) or {})
        refused, too_large = len(self.offsite), len(self.oversize)
        text, final_url, status = "", url, 0
        try:
            if net_guard.active_request_gate() is self:
                text, final_url, status = vsp.fetch_text(self.session, url, method=method, headers=request_headers,
                                                         body=body, charset=charset, timeout=self.timeout,
                                                         response_meta=meta)
            else:  # used on its own (outside Maker.run): the rules of the gate still apply to this read
                with net_guard.request_gate_scope(self):
                    text, final_url, status = vsp.fetch_text(self.session, url, method=method,
                                                             headers=request_headers, body=body, charset=charset,
                                                             timeout=self.timeout, response_meta=meta)
        except _Halt:
            pass  # the reason is in halt_reason; raised properly just below
        finally:
            self.last_at = time.monotonic()
        self.check_cancel()
        error = ""
        was_refused = len(self.oversize) > too_large or len(self.offsite) > refused
        if len(self.oversize) > too_large:
            text, final_url, status = "", url, 0
            error = f"页面超过 {MAX_PAGE_BYTES // (1024 * 1024)} MB，工具不读这么大的页面"
        elif len(self.offsite) > refused:
            text, final_url, status = "", url, 0
            error = f"这个链接跳到了别的网站（{origin_of(self.offsite[-1])}），没有访问"
        elif status == 0:
            event = vsp.first_network_event() or {}
            category = str(event.get("category") or "")
            error = {"dns": "域名解析失败", "tls": "HTTPS 证书错误", "timed out": "连接超时",
                     "connection refused": "连接被拒绝", "connection reset": "连接被重置",
                     "too many redirects": "重定向次数过多"}.get(category, category or "请求失败")
            if net_guard.BLOCKED_REASON_TEXT in category:
                error = "目标是内网 / 本机地址，已按安全设置拦截"
        response_headers = {str(k).lower(): str(v) for k, v in (meta.get("headers") or {}).items()}
        content_type = response_headers.get("content-type", "")
        declared = vsp._charset_from_content_type(content_type) or vsp._charset_from_html_meta((text or "")[:3000])
        name = _charset_name(declared)
        page = Page(url=url, final_url=urldefrag(final_url or url)[0], status=int(status or 0), text=text or "",
                    charset=name or "utf-8", content_type=content_type, method=method.upper(), error=error,
                    unknown_charset="" if name else str(declared or ""), refused=was_refused)
        self.cache[key] = page
        self.on_fetch(page, self.count, stage)
        blocked = detect_block(page)
        if blocked is not None and blocked[0] in STOP_BLOCK_CODES:
            # verification, login, rate limit, refusal: the site does not want this visitor; stop the whole run
            self.block(*blocked)
            self.raise_halt()
        return page


_IANA_CHARSETS = {"gb18030": "gbk", "gbk": "gbk", "gb2312": "gbk", "hz": "gbk", "big5": "big5", "big5hkscs": "big5",
                  "cp950": "big5", "utf-8": "utf-8", "utf-8-sig": "utf-8", "ascii": "utf-8", "shift_jis": "shift_jis",
                  "cp932": "shift_jis", "shift_jisx0213": "shift_jis", "shift_jis_2004": "shift_jis",
                  "euc_jp": "euc-jp", "euc_kr": "euc-kr", "cp949": "euc-kr", "iso2022_jp": "iso-2022-jp",
                  "iso8859-1": "iso-8859-1", "latin-1": "iso-8859-1"}


# labels of the WHATWG encoding list that Python has no alias for
_WEB_CHARSET_ALIASES = {"x-sjis": "shift_jis", "windows-31j": "cp932", "ms_kanji": "cp932", "x-euc-jp": "euc_jp",
                        "x-gbk": "gbk", "x-big5": "big5", "windows-949": "cp949", "ksc5601": "euc_kr",
                        "unicode-1-1-utf-8": "utf-8"}


def _charset_name(declared: str | None) -> str:
    """The name written into the source for a page's declared encoding: what the App understands (an IANA name) and
    Python can encode a search word with.  ``utf-8`` when nothing is declared, ``""`` for a name nobody knows."""
    if not declared or not str(declared).strip():
        return "utf-8"
    wanted = str(declared).strip().lower()
    wanted = _WEB_CHARSET_ALIASES.get(wanted) or vsp._encoding_from_charset(wanted) or wanted
    try:
        python_name = codecs.lookup(wanted.strip()).name
    except (LookupError, TypeError, ValueError):
        return ""
    if python_name in _IANA_CHARSETS:
        return _IANA_CHARSETS[python_name]
    match = re.fullmatch(r"cp(125\d|874)", python_name)
    if match:
        return f"windows-{match.group(1)}"
    match = re.fullmatch(r"iso8859-(\d+)", python_name)
    if match:
        return f"iso-8859-{match.group(1)}"
    return python_name.replace("_", "-")


def _python_codec(charset: str) -> str:
    """The Python codec for a name ``_charset_name`` returned (``gbk`` is encoded as its superset gb18030)."""
    if charset == "gbk":
        return "gb18030"
    try:
        return codecs.lookup(charset).name
    except LookupError:
        return "utf-8"


# ---------------------------------------------------------------------------
# DOM helpers
# ---------------------------------------------------------------------------

def clean_text(node: Any) -> str:
    if node is None:
        return ""
    text = node.get_text(" ", strip=True) if isinstance(node, Tag) else str(node)
    return " ".join(text.split())


def _tokens(el: Tag) -> list[str]:
    out: list[str] = []
    for value in (el.get("id") or "",):
        if value:
            out.append(str(value))
    classes = el.get("class") or []
    out.extend(str(c) for c in (classes if isinstance(classes, list) else str(classes).split()))
    return out


def is_stable_token(token: str) -> bool:
    # the fullmatch already keeps rule punctuation out of selectors; exec_fragment is the shared check on top of it
    return bool(re.fullmatch(r"[A-Za-z_][\w-]{0,39}", token)) and not UNSTABLE_TOKEN_RE.search(token) \
        and not exec_fragment(token)


def stable_classes(el: Tag) -> list[str]:
    classes = el.get("class") or []
    classes = classes if isinstance(classes, list) else str(classes).split()
    return [c for c in classes if is_stable_token(c) and c.lower() not in STATE_TOKENS]


def stable_id(el: Tag) -> str:
    value = str(el.get("id") or "")
    return value if value and is_stable_token(value) else ""


def in_chrome(el: Tag, depth: int = 5) -> bool:
    """Inside navigation / header / footer / breadcrumb / pager (looked up at most ``depth`` ancestors)."""
    node: Any = el
    for _ in range(depth):
        if not isinstance(node, Tag) or node.name in ("body", "html"):
            return False
        if node.name in ("nav", "header", "footer"):
            return True
        for token in _tokens(node):
            parts = {part for part in re.split(r"[^a-z]+", token.lower()) if part}
            if parts & CHROME_TOKENS or token.lower() in CHROME_TOKENS:
                return True
        node = node.parent
    return False


def _select(root: Any, selector: str) -> list[Tag]:
    try:
        return list(root.select(selector))
    except Exception:  # noqa: BLE001 - an odd class name can make an invalid selector; treat as no match
        return []


def simple_selectors(el: Tag) -> list[tuple[str, str]]:
    """Candidate simple selectors of ``el``, best first: ``(selector, quality)`` with quality id | class | tag."""
    out: list[tuple[str, str]] = []
    ident = stable_id(el)
    if ident:
        out.append((f"#{ident}", "id"))
    classes = stable_classes(el)
    if classes:
        if len(classes) >= 2:
            out.append((f"{el.name}.{classes[0]}.{classes[1]}", "class"))
        for cls in classes[:3]:
            out.append((f"{el.name}.{cls}", "class"))
    out.append((el.name, "tag"))
    return out


def unique_selector(soup: BeautifulSoup, el: Tag) -> tuple[str, str] | None:
    """A selector that matches exactly ``el`` in the document: ``(selector, quality)``, quality id | class | path | nth."""
    own = simple_selectors(el)
    if el.name in ("h1", "article", "main") and len(_select(soup, el.name)) == 1 and not stable_id(el):
        return el.name, "class"
    for selector, quality in own:
        if quality == "tag":
            continue
        found = _select(soup, selector)
        if len(found) == 1 and found[0] is el:
            return selector, quality
    # prefix with the nearest ancestors that have a stable id / class
    ancestor: Any = el.parent
    for _ in range(5):
        if not isinstance(ancestor, Tag) or ancestor.name in ("html", "[document]"):
            break
        for a_sel, a_quality in simple_selectors(ancestor):
            if a_quality == "tag" and ancestor.name != "body":
                continue
            if a_quality == "tag":
                continue
            for selector, quality in own:
                combined = f"{a_sel} {selector}"
                found = _select(soup, combined)
                if len(found) == 1 and found[0] is el:
                    return combined, ("class" if quality != "tag" or a_quality == "id" else "path")
        ancestor = ancestor.parent
    found = _select(soup, el.name)
    if len(found) == 1 and found[0] is el:
        return el.name, "tag"
    # last resort: nth-of-type below the nearest identifiable ancestor
    path: list[str] = []
    node: Any = el
    for _ in range(6):
        parent = node.parent
        if not isinstance(parent, Tag):
            break
        same = [child for child in parent.find_all(node.name, recursive=False)]
        index = next((i for i, child in enumerate(same, start=1) if child is node), 1)
        path.insert(0, f"{node.name}:nth-of-type({index})" if len(same) > 1 else node.name)
        anchor = next(((s, q) for s, q in simple_selectors(parent) if q != "tag"), None)
        if anchor is not None or parent.name == "body":
            prefix = anchor[0] if anchor is not None else "body"
            combined = prefix + " > " + " > ".join(path)
            found = _select(soup, combined)
            if len(found) == 1 and found[0] is el:
                return combined, "nth"
        node = parent
    return None


def quality_confidence(quality: str) -> str:
    return {"id": CONF_HIGH, "meta": CONF_HIGH, "class": CONF_MID, "path": CONF_MID, "tag": CONF_MID}.get(quality, CONF_LOW)


def list_selectors(soup: BeautifulSoup, items: list[Tag], is_item: Callable[[Tag], bool]) -> list[tuple[str, str]]:
    """Selectors for a set of repeated blocks, best first.  ``is_item`` says whether a matched element is a wanted block
    (used for precision: a selector that also matches unrelated blocks is rejected)."""
    if not items:
        return []
    wanted = {id(item) for item in items}
    first = items[0]
    container = first.parent if isinstance(first.parent, Tag) else None
    item_forms: list[tuple[str, str]] = []
    classes = stable_classes(first)
    shared = [c for c in classes if all(c in (it.get("class") or []) for it in items[: min(len(items), 12)])]
    if shared:
        item_forms.append((f"{first.name}.{shared[0]}", "class"))
    item_forms.append((first.name, "tag"))
    candidates: list[tuple[str, str]] = []
    if shared:
        candidates.append((f"{first.name}.{shared[0]}", "class"))
    container_sel = unique_selector(soup, container) if container is not None and container.name != "body" else None
    scopes: list[tuple[str, str]] = []
    if container_sel is not None:
        scopes.append(container_sel)
    # a class shared by several sibling containers (one list per section / volume) covers all of them
    if container is not None:
        for cls in stable_classes(container)[:2]:
            scopes.append((f"{container.name}.{cls}", "class"))
        node: Any = container.parent
        for _ in range(3):
            if not isinstance(node, Tag) or node.name in ("body", "html", "[document]"):
                break
            found = unique_selector(soup, node)
            if found is not None and found[1] in ("id", "class"):
                scopes.append(found)
                break
            node = node.parent
    table_like = container is not None and container.name in ("table", "tbody", "thead")
    for scope, scope_quality in scopes:
        for form, form_quality in item_forms:
            quality = "id" if scope_quality == "id" else ("class" if "class" in (scope_quality, form_quality) else scope_quality)
            candidates.append((f"{scope} {form}", quality))
            if not table_like:
                candidates.append((f"{scope} > {form}", quality))
            candidates.append((f"{scope} {form}:has(a)", quality))
    scored: list[tuple[float, int, int, str, str]] = []
    seen: set[str] = set()
    for order, (selector, quality) in enumerate(candidates):
        if selector in seen:
            continue
        seen.add(selector)
        found = _select(soup, selector)
        if not found:
            continue
        hits = sum(1 for el in found if id(el) in wanted)
        good = sum(1 for el in found if id(el) in wanted or is_item(el))
        precision = good / len(found)
        recall = hits / len(items)
        if precision < 0.9 or recall < 0.9:
            continue
        rank = {"id": 0, "class": 1, "path": 2, "tag": 2}.get(quality, 3)  # a positional path is the last resort
        scored.append((round(-(precision + recall), 2), rank, order, selector, quality))
    scored.sort()
    return [(selector, quality) for _score, _rank, _order, selector, quality in scored]


def relative_forms(item: Tag, el: Tag) -> list[tuple[str, str]]:
    """Ways to address ``el`` from inside ``item``: ``(rule prefix, quality)``.  The prefix is ``""`` when ``el`` is the
    item itself, an ``@css:`` selector that matches only ``el`` inside the item, or a Legado ``tag.x.N`` index form."""
    if el is item:
        return [("", "tag")]
    out: list[tuple[str, str]] = []

    def unique(selector: str) -> bool:
        found = _select(item, selector)
        return len(found) == 1 and found[0] is el

    for cls in stable_classes(el)[:2]:
        if unique(f"{el.name}.{cls}"):
            out.append((f"@css:{el.name}.{cls}", "class"))
    parent: Any = el.parent
    hops = 0
    while isinstance(parent, Tag) and parent is not item and hops < 3:
        for cls in stable_classes(parent)[:2]:
            if unique(f"{parent.name}.{cls} {el.name}"):
                out.append((f"@css:{parent.name}.{cls} {el.name}", "class"))
        if re.fullmatch(r"h[1-6]|dt|dd|strong|b", parent.name) and unique(f"{parent.name} {el.name}"):
            out.append((f"@css:{parent.name} {el.name}", "path"))
        if parent.name == "td" and isinstance(parent.parent, Tag):
            cells = parent.parent.find_all(["td", "th"], recursive=False)
            index = next((i for i, cell in enumerate(cells, start=1) if cell is parent), 0)
            if index and unique(f"td:nth-child({index}) {el.name}"):
                out.append((f"@css:td:nth-child({index}) {el.name}", "path"))
        parent = parent.parent
        hops += 1
    if el.name == "td" and isinstance(el.parent, Tag):
        cells = el.parent.find_all(["td", "th"], recursive=False)
        index = next((i for i, cell in enumerate(cells, start=1) if cell is el), 0)
        if index and unique(f"td:nth-child({index})"):
            out.append((f"@css:td:nth-child({index})", "path"))
    if unique(el.name):
        out.append((f"@css:{el.name}", "tag"))
    same = item.find_all(el.name)
    index = next((i for i, node in enumerate(same) if node is el), -1)
    if index >= 0:
        out.append((f"tag.{el.name}.{index}", "nth"))
    return out


def with_attr(prefix: str, attr: str) -> str:
    """``("@css:h3 a", "text")`` -> ``@css:h3 a@text``; the bare item form is just the attribute name."""
    return f"{prefix}@{attr}" if prefix else attr


def image_attr(img: Tag) -> str:
    src = str(img.get("src") or "")
    for attr in LAZY_IMG_ATTRS:
        if img.get(attr) and (not src or PLACEHOLDER_IMG_RE.search(src)):
            return attr
    return "src"


def abs_links(page: Page) -> list[tuple[Tag, str]]:
    """Every ``<a href>`` of the page that points to the same site: ``(element, absolute URL without fragment)``."""
    out: list[tuple[Tag, str]] = []
    base = page.final_url
    base_tag = page.soup.find("base", href=True)
    if isinstance(base_tag, Tag):
        base = app_profiles.join_url(base, str(base_tag.get("href")))
    for a in page.soup.find_all("a", href=True):
        href = str(a.get("href") or "").strip()
        if not href or href.startswith("#") or href.lower().startswith(("javascript:", "mailto:", "tel:", "data:")):
            continue
        absolute = urldefrag(app_profiles.join_url(base, href))[0]
        if absolute.lower().startswith(("http://", "https://")) and same_site(page.final_url, absolute):
            out.append((a, absolute))
    return out


TITLE_TOKEN_RE = re.compile(r"(?:^|[-_])(?:title|name|bookname|book-?title)(?:$|[-_])|^h[1-6]$", re.I)


def title_source(a: Tag) -> tuple[Tag, str, str]:
    """Where the title of a book link lives: ``(element, attribute, text)``; attribute is text | title | alt.

    A plain text link is its own title.  A link that wraps a whole card (cover, title, author, counters) carries the
    title in an inner heading / ``.title`` element, else in its ``title`` attribute, else in the cover's ``alt``."""
    text = clean_text(a)
    wraps = a.find(["img", "div", "p", "h1", "h2", "h3", "h4", "h5", "h6"]) is not None or len(a.find_all("span")) >= 2
    if wraps:
        for el in a.find_all(True):
            if (re.fullmatch(r"h[1-6]", el.name) or any(TITLE_TOKEN_RE.search(token) for token in _tokens(el))) and clean_text(el):
                return el, "text", clean_text(el)
        attr_title = " ".join(str(a.get("title") or "").split())
        if attr_title:
            return a, "title", attr_title
    if text:
        return a, "text", text
    img = a.find("img")
    if isinstance(img, Tag) and (img.get("alt") or img.get("title")):
        attr = "alt" if img.get("alt") else "title"
        return img, attr, " ".join(str(img.get(attr)).split())
    return a, "title", " ".join(str(a.get("title") or "").split())


def anchor_title(a: Tag) -> str:
    return title_source(a)[2]


def _squash(text: Any) -> str:
    """Whitespace-free form for comparing what two HTML parsers consider the same text."""
    return re.sub(r"\s+", "", str(text or ""))


def _suffix_pattern(suffix: str) -> str:
    """Regex that removes what a page appends to the book title.  What follows a bracket or a separator differs from
    book to book (author, category), so it is matched by shape; anything else is taken as the site's fixed wording.
    ``""`` when the wording carries something the engine would run (the caller then has no trimmed rule)."""
    if exec_fragment(suffix):
        return ""
    if re.fullmatch(r"\s*[(（\[【][^()（）\[\]【】]*[)）\]】]\s*", suffix):
        return r"\s*[(（\[【][^()（）\[\]【】]*[)）\]】]\s*$"
    lead = re.match(r"\s*(?:[-_|—–:：,，/·]|by\b)\s*", suffix, re.I)
    if lead and lead.group(0).strip():
        return r"\s*" + re.escape(lead.group(0).strip()) + r"\s.*$" if lead.group(0).strip().lower() == "by" \
            else r"\s*" + re.escape(lead.group(0).strip()) + r".*$"
    return re.escape(suffix) + "$"


def looks_like_title(text: str) -> bool:
    if not (2 <= len(text) <= 90):
        return False
    return not (CHAPTER_RE.search(text) or NAV_STOP_RE.match(text) or PREV_NEXT_RE.search(text))


# ---------------------------------------------------------------------------
# Page analysis: chapter clusters, chapter text, page kind
# ---------------------------------------------------------------------------

@dataclass
class Cluster:
    container: Tag
    items: list[Tag]
    urls: list[str]
    titles: list[str]
    reversed_order: bool = False
    split_selector: str = ""  # ``dt:nth-of-type(k) ~ dd`` tail when a "latest chapters" block shares the container
    total_links: int = 0


def _block_items(soup: BeautifulSoup, anchors: list[tuple[Tag, str]]) -> dict[int, tuple[Tag, list[tuple[Tag, str]]]]:
    """Group anchors into repeated blocks.

    The block of an anchor is its largest ancestor that still holds only this one target URL; the blocks are returned
    grouped by their parent: ``{id(container): (container, [(block, url), ...])}`` (document order, one entry per URL
    and block)."""
    first: dict[int, str] = {}
    multi: set[int] = set()
    for a, url in anchors:
        node: Any = a
        while isinstance(node, Tag):
            key = id(node)
            if key not in first:
                first[key] = url
            elif first[key] != url:
                multi.add(key)
            node = node.parent
    groups: dict[int, tuple[Tag, list[tuple[Tag, str]]]] = {}
    seen_items: set[int] = set()
    for a, url in anchors:
        item: Tag = a
        while isinstance(item.parent, Tag) and id(item.parent) not in multi and item.parent.name not in ("body", "html"):
            item = item.parent
        if id(item) in seen_items or not isinstance(item.parent, Tag):
            continue
        seen_items.add(id(item))
        container = item.parent
        groups.setdefault(id(container), (container, []))[1].append((item, url))
    return groups


def _chapter_number(title: str) -> int | None:
    match = re.search(rf"第\s*([{_CN_NUM}]+)\s*[章节回卷集话話篇幕部折]", title) or re.search(r"chapter\s*(\d+)", title, re.I) \
        or re.match(r"\s*(\d{1,5})\b", title)
    if not match:
        return None
    raw = match.group(1)
    if raw.isdigit():
        return int(raw)
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    units = {"十": 10, "百": 100, "千": 1000, "万": 10000}
    total, current = 0, 0
    for ch in raw:
        if ch.isdigit():
            current = current * 10 + int(ch)
        elif ch in digits:
            current = digits[ch]
        elif ch in units:
            total += (current or 1) * units[ch]
            current = 0
    return total + current


def _is_descending(values: list[int]) -> bool:
    pairs = [(a, b) for a, b in zip(values, values[1:]) if a != b]
    if len(pairs) < 2:
        return False
    down = sum(1 for a, b in pairs if a > b)
    return down / len(pairs) >= 0.8 and values[0] > values[-1]


def find_chapter_cluster(page: Page) -> Cluster | None:
    """The table of contents on ``page``: the largest block of links that all belong to one book."""
    links = [(a, url) for a, url in abs_links(page) if clean_text(a) and url != page.final_url]
    by_shape: dict[str, list[tuple[Tag, str]]] = defaultdict(list)
    for a, url in links:
        by_shape[url_shape(url)].append((a, url))
    stem = stem_of(page.final_url)
    pictured = {url for a, url in abs_links(page) if a.find("img") is not None}
    best: tuple[float, list[tuple[Tag, str]]] | None = None
    for shape, members in by_shape.items():
        urls = list(dict.fromkeys(url for _a, url in members))
        if len(urls) < 3:
            continue
        count = len(members)
        chapterish = sum(1 for a, _u in members if CHAPTER_RE.search(clean_text(a)))
        if chapterish < 0.3 * count and sum(1 for url in urls if url in pictured) >= 0.3 * len(urls):
            continue  # links with a picture each are book cards (a catalogue page), not chapters
        numeric = sum(1 for a, _u in members if re.fullmatch(r"\d{1,5}", clean_text(a)))
        if numeric >= 0.6 * count and (PAGER_URL_RE.search(shape) or sum(1 for a, _u in members if in_chrome(a)) >= 0.6 * count):
            continue  # "1 2 3 ..." page links of a catalogue
        dirs = Counter(dir_of(url) for _a, url in members)
        if dirs.most_common(1)[0][1] / count < 0.8:
            continue  # links into many books: an update list, not one book's chapters
        if "?" in shape:
            varying = sum(1 for key in shape.split("?", 1)[1].split("&")
                          if len({dict(parse_qsl(urlsplit(u).query)).get(key) for u in urls}) > 1)
            if varying > 1:
                continue
        child = sum(1 for _a, url in members if len(stem) > 1 and (urlsplit(url).path or "/").startswith(stem))
        if not (chapterish >= max(2, 0.3 * count) or (child >= 0.6 * count and len(urls) >= 5)):
            continue
        score = len(urls) + 2 * chapterish + child
        if best is None or score > best[0]:
            best = (score, members)
    if best is None:
        return None
    members = best[1]
    groups = _block_items(page.soup, members)
    container, entries = max(groups.values(), key=lambda pair: len(pair[1]))
    items = [item for item, _url in entries]
    urls = [url for _item, url in entries]
    split_selector = ""
    if len(set(urls)) < len(urls):
        # a "latest chapters" block and the full list share one container (the dl / dt / dd layout): keep the longest
        # run of blocks between two separators
        wanted = {id(item): url for item, url in entries}
        runs: list[tuple[Tag | None, list[Tag]]] = [(None, [])]
        for child in container.find_all(True, recursive=False):
            if id(child) in wanted:
                runs[-1][1].append(child)
            else:
                runs.append((child, []))
        separator, run = max(runs, key=lambda pair: len(pair[1]))
        if separator is not None and len(run) >= 3 and len(run) < len(items):
            same = container.find_all(separator.name, recursive=False)
            index = next((i for i, node in enumerate(same, start=1) if node is separator), 0)
            if index and run[0].name != separator.name:
                split_selector = f"{separator.name}:nth-of-type({index}) ~ {run[0].name}"
                items = run
                urls = [wanted[id(item)] for item in run]
    titles = []
    for item in items:
        anchor = item if item.name == "a" else item.find("a", href=True)
        titles.append(clean_text(anchor) if isinstance(anchor, Tag) else clean_text(item))
    numbers = [n for n in (_chapter_number(t) for t in titles[:15] + titles[-15:]) if n is not None]
    reversed_order = _is_descending(numbers) if len(numbers) >= 4 else False
    return Cluster(container=container, items=items, urls=urls, titles=titles, reversed_order=reversed_order,
                   split_selector=split_selector, total_links=len(members))


@dataclass
class ContentBlock:
    el: Tag
    text: str
    text_len: int
    images: int


def find_content_block(page: Page) -> ContentBlock | None:
    """The element that holds the chapter text: the container with the most text that is not link text."""
    soup = page.soup
    body = soup.body or soup
    direct: dict[int, int] = defaultdict(int)
    total: dict[int, int] = defaultdict(int)
    nodes: dict[int, Tag] = {}
    for string in body.find_all(string=True):
        if not isinstance(string, NavigableString) or type(string) is not NavigableString:
            continue  # comments / CDATA / doctype
        length = len(string.strip())
        if not length:
            continue
        parent = string.parent
        if not isinstance(parent, Tag):
            continue
        chain: list[Tag] = []
        node: Any = parent
        skip = False
        while isinstance(node, Tag):
            if node.name in ("script", "style", "noscript", "template", "a", "button", "select", "option", "textarea"):
                skip = True
                break
            chain.append(node)
            if node.name == "body":
                break
            node = node.parent
        if skip:
            continue
        holder = next((n for n in chain if n.name not in INLINE_TAGS), None)
        if holder is not None:
            direct[id(holder)] += length
            nodes[id(holder)] = holder
        for n in chain:
            total[id(n)] += length
            nodes[id(n)] = n
    if not direct:
        return None

    def weight(el: Tag) -> float:
        tokens = " ".join(_tokens(el))
        factor = 1.0
        if tokens and CONTENT_HINT_RE.search(tokens):
            factor *= 1.3
        if tokens and CONTENT_NEG_RE.search(tokens):
            factor *= 0.4
        if el.name in ("body", "html"):
            factor *= 0.5
        return direct[id(el)] * factor

    best = max((nodes[key] for key in direct), key=weight)
    # paragraphs wrapped one by one in their own block: step up to the element that holds all of them
    for _ in range(3):
        parent = best.parent
        if not isinstance(parent, Tag) or parent.name == "html":
            break
        siblings = sum(direct[id(child)] for child in parent.find_all(best.name, recursive=False)) + direct[id(parent)]
        if parent.name == "body" and (siblings < 3 * direct[id(best)] or siblings < 0.8 * total[id(parent)]):
            break
        if siblings >= 1.5 * direct[id(best)] and siblings >= 0.7 * total[id(parent)]:
            best = parent
            direct[id(best)] = siblings
        else:
            break
    text = "\n".join(line.strip() for line in best.get_text("\n").splitlines() if line.strip())
    return ContentBlock(el=best, text=text, text_len=max(direct[id(best)], 0), images=len(best.find_all("img")))


def find_image_block(page: Page) -> ContentBlock | None:
    """Comic pages: the smallest element that holds most of the page's large images."""
    soup = page.soup
    images = [img for img in soup.find_all("img") if not in_chrome(img)]
    if len(images) < 3:
        return None
    counts: dict[int, int] = defaultdict(int)
    nodes: dict[int, Tag] = {}
    for img in images:
        node: Any = img.parent
        while isinstance(node, Tag) and node.name not in ("html", "[document]"):
            counts[id(node)] += 1
            nodes[id(node)] = node
            node = node.parent
    need = max(3, int(len(images) * 0.6))
    candidates = [nodes[key] for key, value in counts.items() if value >= need and nodes[key].name != "body"]
    if not candidates:
        return None
    best = min(candidates, key=lambda el: len(el.find_all(True)))
    if len(best.find_all("a")) > len(best.find_all("img")):
        return None  # a cover wall (every image is a link), not a chapter
    text = clean_text(best)
    return ContentBlock(el=best, text=text, text_len=len(text), images=counts[id(best)])


def classify_page(page: Page) -> tuple[str, Cluster | None, ContentBlock | None]:
    """``chapter`` | ``book`` | ``list``, with what was found on the way."""
    cluster = find_chapter_cluster(page)
    block = find_content_block(page)
    nav = sum(1 for a in page.soup.find_all("a") if PREV_NEXT_RE.search(clean_text(a)[:12] or ""))
    cluster_size = len(cluster.items) if cluster else 0
    # prose has few links; a catalogue "block" (cards, filters, page numbers) has far more links than sentences
    prose = block is not None and len(block.el.find_all("a")) <= 5 + block.text_len / 150
    if block is not None and block.text_len >= 300 and nav >= 1 and cluster_size < 5 and prose:
        return "chapter", cluster, block
    image_block = find_image_block(page) if nav >= 1 and cluster_size < 5 else None
    if image_block is not None and image_block.images >= 3 and (block is None or block.text_len < 300):
        return "chapter", cluster, image_block
    if cluster_size >= 3:
        return "book", cluster, block
    return "list", cluster, block


# ---------------------------------------------------------------------------
# The maker
# ---------------------------------------------------------------------------

@dataclass
class Cand:
    rule: str
    confidence: str
    basis: str


def _strip_tags(value: str) -> str:
    return " ".join(html_lib.unescape(strip_markup(value or "")).split())


def _short(text: Any, limit: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split())


def _same_url(a: str, b: str) -> bool:
    return urldefrag(a or "")[0].rstrip("/") == urldefrag(b or "")[0].rstrip("/")


# names JSON answers use, compared without case and underscores
JSON_KEYS: dict[str, tuple[str, ...]] = {
    "name": ("name", "title", "bookname", "booktitle", "novelname", "articlename"),
    "author": ("author", "authorname", "writer", "zuozhe"),
    "coverUrl": ("cover", "coverurl", "img", "image", "pic", "thumb", "bookimg"),
    "intro": ("intro", "desc", "description", "summary", "synopsis"),
    "kind": ("category", "categoryname", "kind", "sortname", "typename", "genre"),
    "lastChapter": ("lastchapter", "latestchapter", "lastchaptername", "newchapter", "updatechapter"),
    "bookUrl": ("url", "link", "href", "bookurl", "detailurl", "novelurl"),
    "id": ("id", "bookid", "bid", "novelid", "articleid", "aid", "nid"),
}


def key_of(entry: dict[str, Any], names: tuple[str, ...]) -> str:
    """The key of ``entry`` that goes by one of ``names`` and holds something."""
    lowered = {str(k).lower().replace("_", ""): str(k) for k in entry}
    return next((lowered[n] for n in names if n in lowered and entry[lowered[n]] not in (None, "", [], {})), "")


def json_arrays(data: Any) -> list[tuple[str, list[dict[str, Any]]]]:
    """Every array of objects in ``data`` with the rule that addresses it."""
    arrays: list[tuple[str, list[dict[str, Any]]]] = []

    def walk(node: Any, path: str, depth: int) -> None:
        if depth > 6:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                if re.fullmatch(r"[A-Za-z_]\w*", str(key)):
                    walk(value, f"{path}.{key}", depth + 1)
        elif isinstance(node, list) and node and all(isinstance(entry, dict) for entry in node):
            arrays.append((f"{path}[*]", node))

    walk(data, "$", 0)
    return arrays


class _Staged:
    """The verification link of one run, with the run's progress told around each wait (R330)."""

    def __init__(self, inner: Any, maker: "Maker") -> None:
        self.inner, self.maker = inner, maker
        self.fetch = inner.fetch

    def wait_for_user(self, **prompt: Any) -> bool:
        maker, stage = self.maker, self.maker.stage_now
        label = STAGE_LABELS[stage]
        maker.emit("stage", f"‖ {label}：等你验证 —— {prompt['message']}", stage=stage, status="wait", label=label,
                   message="等你验证", samples=[])
        done = self.inner.wait_for_user(**prompt)
        if done:
            maker.emit("stage", f"▶ {label}：继续生成", stage=stage, status="running", label=label, message="", samples=[])
        return done


class Maker:
    """One run of the pipeline.  Use ``make_source`` unless you need the object."""

    def __init__(self, url: str, *, on_event: Callable[[dict[str, Any]], None] | None = None,
                 cancelled: Callable[[], bool] | None = None, max_requests: int = DEFAULT_MAX_REQUESTS,
                 interval: float = DEFAULT_INTERVAL, timeout: int = DEFAULT_TIMEOUT, keyword: str = "",
                 name: str = "", verify: bool = True, verification: Any = None) -> None:
        self.input_url = normalize_input_url(url)
        self.on_event = on_event
        self.cancelled = cancelled or (lambda: False)
        self.keyword_override = keyword.strip()
        self.name_override = name.strip()
        self.verify = verify
        self.timeout = timeout
        self.stage_now = "site"
        self.fetcher = Fetcher(self.input_url, max_requests=max_requests, interval=interval, timeout=timeout,
                               cancelled=self.cancelled, on_fetch=self._on_fetch,
                               verification=None if verification is None else _Staged(verification, self))
        # where the analysis takes its pages from: the site, or (R344) what the user pasted (source_maker_paste)
        self.reader: Any = self.fetcher
        self.pasted: list[Page] = []
        self.content_urls: list[str] = []  # pasted chapter pages; empty: the first chapters of the table of contents
        self.origin = origin_of(self.input_url)
        self.stages: dict[str, dict[str, Any]] = {
            stage: {"stage": stage, "label": STAGE_LABELS[stage], "status": "skip", "message": "没有做到这一步",
                    "samples": []} for stage in REPORT_STAGES}
        self.rules: list[dict[str, Any]] = []
        self.problems: list[str] = []
        self.alternatives: dict[str, list[tuple[str, Cand]]] = defaultdict(list)
        self.source: dict[str, Any] | None = None
        self.validation: dict[str, Any] | None = None
        self.started = time.perf_counter()
        # what the analysis learns on the way
        self.input_page: Page | None = None
        self.root_page: Page | None = None
        self.list_page: Page | None = None
        self.book_page: Page | None = None
        self.toc_page: Page | None = None
        self.input_kind = ""
        self.charset = "utf-8"
        self.site_name = ""
        self.source_type = 0
        self.shape: BookShape | None = None
        self.book_url = ""
        self.book_title = ""
        self.chapter_urls: list[str] = []
        self.chapter_titles: list[str] = []
        self.search_url = ""
        self.explore_url = ""
        self.rule_search: dict[str, str] = {}
        self.rule_explore: dict[str, str] = {}
        self.rule_info: dict[str, str] = {}
        self.rule_toc: dict[str, str] = {}
        self.rule_content: dict[str, str] = {}
        # R344: kept for editing afterwards (source_maker_edit): the page each stage was read from and every rule considered
        self.stage_pages: dict[str, Page] = {}
        self.considered: dict[str, list[Cand]] = {}
        self.search_tried: tuple[str, str] = ("", "")  # (template, keyword) of the kept search page
        self.trace: Any = None  # the last validation run
        self.tainted = False  # the run ended with UnsafeRule: nothing of it is handed out
        self._classified: dict[int, tuple[str, Cluster | None, ContentBlock | None]] = {}
        self._refused: set[tuple[str, str]] = set()

    # -- events ---------------------------------------------------------------------------
    def emit(self, kind: str, text: str, **fields: Any) -> None:
        if self.on_event is None:
            return
        event = {"kind": f"make.{kind}", "text": text, "t": round(time.perf_counter() - self.started, 2)}
        event.update(fields)
        try:
            self.on_event(event)
        except (MakerCancelled, debug_trace.DebugCancelled):
            raise
        except Exception:  # noqa: BLE001 - a broken listener must not stop the run
            pass

    def log(self, text: str, level: str = "info") -> None:
        self.emit("log", text, level=level)

    def _on_fetch(self, page: Page, count: int, stage: str) -> None:
        status = page.status or page.error or "失败"
        self.emit("fetch", f"  ↓ [{count}/{self.fetcher.max_requests}] {status} {page.url}", stage=stage,
                  url=page.url, status=page.status, count=count, max=self.fetcher.max_requests)

    def begin(self, stage: str) -> None:
        self.fetcher.check_cancel()
        self.stage_now = stage
        self.emit("stage", f"▶ {STAGE_LABELS[stage]}…", stage=stage, status="running", label=STAGE_LABELS[stage],
                  message="", samples=[])

    def finish(self, stage: str, status: str, message: str, samples: Iterable[str] = ()) -> None:
        samples = [str(s) for s in samples if str(s).strip()]
        if stage in self.stages:
            self.stages[stage].update(status=status, message=message, samples=samples)
        lines = [f"{STATUS_MARK.get(status, '·')} {STAGE_LABELS[stage]}：{message}"] + [f"    {s}" for s in samples]
        self.emit("stage", "\n".join(lines), stage=stage, status=status, label=STAGE_LABELS[stage], message=message,
                  samples=samples)
        if status == "fail" and stage in self.stages:
            self.problems.append(f"{STAGE_LABELS[stage]}没做成：{message}")

    # -- engine replay ------------------------------------------------------------------------
    def _stub(self) -> dict[str, Any]:
        return {"bookSourceUrl": self.origin, "bookSourceName": "maker", "bookSourceType": self.source_type,
                "header": self.fetcher.header, "ruleSearch": {}, "ruleExplore": {}, "ruleBookInfo": {}, "ruleToc": {},
                "ruleContent": {}}

    def unsafe(self, path: str, rule: Any) -> bool:
        """True when ``rule`` must not reach the engine or the source (``rule_violation``); said once per rule."""
        reason = rule_violation(path, rule)
        if not reason:
            return False
        key = (path, str(rule))
        if key not in self._refused:
            self._refused.add(key)
            self.log(f"丢弃了一条候选规则（{FIELD_LABELS.get(path.rpartition('.')[2], path)}）：页面内容里{reason}，"
                     "写进书源会被当成脚本执行", "warn")
        return True

    def replay(self, path: str, rule: str, page: Page, *, list_rule: str = "", item: int = 0,
               content_rule: str = "") -> Any:
        """Run ``rule`` for ``path`` on ``page`` with the real engine, offline.  A rule that is not inert is not run
        at all: the answer is a failed result, so the candidate is simply dropped."""
        src = self._stub()
        group = path.split(".", 1)[0]
        list_field = "chapterList" if group == "ruleToc" else "bookList"
        if self.unsafe(path, rule) or (list_rule and self.unsafe(f"{group}.{list_field}", list_rule)) \
                or (content_rule and self.unsafe("ruleContent.content", content_rule)):
            return rule_tester.RuleTestResult(ok=False, field=path, rule=str(rule), error="unsafe rule")
        if list_rule and group in src:
            src[group][list_field] = list_rule
        if content_rule:
            src["ruleContent"]["content"] = content_rule
        return rule_tester.test_rule(src, path, body=page.text, base_url=page.final_url, rule=rule, item_index=item)

    def replay_content(self, rule: str, page: Page) -> str:
        """The whole text the engine returns for a content rule (``rule_tester`` clips long values for display)."""
        if self.unsafe("ruleContent.content", rule):
            return ""
        try:
            with debug_trace.tracing(lambda _event: None, offline=True):
                base = vsp.make_runtime(self._stub())
                runtime = vsp.RuleRuntime(**{**base.__dict__, "source_url": page.final_url, "base_url": page.final_url,
                                             "variables": {}, "script_error_sink": [], "book_binding": "bound"})
                ctype = "json" if vsp.is_json_content(page.text) else "html"
                return vsp.evaluate_content_rule_with_inline_replace_guard(rule, page.text, runtime, ctype) or ""
        except Exception:  # noqa: BLE001 - a rule the engine rejects is simply not a candidate
            return ""

    def remember(self, path: str, cands: Iterable[Cand], *, fresh: bool = False) -> None:
        known = {} if fresh else {cand.rule: cand for cand in self.considered.get(path, [])}
        for cand in cands:
            known.setdefault(cand.rule, cand)
        self.considered[path] = list(known.values())

    def note(self, path: str, cand: Cand, sample: str = "") -> None:
        reason = rule_violation(path, cand.rule)
        if reason:
            raise UnsafeRule(path, reason)  # every rule was checked before it got here; this is the backstop
        self.remember(path, [cand])
        group, _, name = path.rpartition(".")
        label = (RULE_GROUP_LABELS.get(group, "") + "·" if group else "") + FIELD_LABELS.get(name, name)
        self.rules = [r for r in self.rules if r["field"] != path]
        self.rules.append({"field": path, "label": label, "rule": cand.rule, "confidence": cand.confidence,
                           "basis": cand.basis, "sample": _short(sample, 80)})

    def pick(self, path: str, cands: list[Cand], page: Page, check: Callable[[str], bool], *,
             keep_alternatives: bool = False) -> tuple[Cand, str] | None:
        """First candidate whose replayed value passes ``check``: ``(candidate, value)``."""
        chosen: tuple[Cand, str] | None = None
        self.remember(path, cands)
        seen: set[str] = set()
        for cand in cands:
            if cand.rule in seen:
                continue
            seen.add(cand.rule)
            result = self.replay(path, cand.rule, page)
            value = _norm(result.value)
            if not result.ok or not value or not check(value):
                continue
            if chosen is None:
                chosen = (cand, value)
                if not keep_alternatives:
                    break
            else:
                self.alternatives[path].append((path, cand))
        if chosen is not None:
            self.note(path, chosen[0], chosen[1])
        return chosen

    def classify(self, page: Page) -> tuple[str, Cluster | None, ContentBlock | None]:
        key = id(page)
        if key not in self._classified:
            self._classified[key] = classify_page(page)
        return self._classified[key]

    # -- 1. open the site -----------------------------------------------------------------------
    def open_site(self) -> None:
        self.begin("site")
        page = self.reader.get(self.input_url, stage="site")
        if page.refused and self.fetcher.offsite:
            # the address answers with a redirect to another site: say where, and do not go there uninvited
            raise SiteBlocked("moved", f"这个网址会跳转到另一个网站（{origin_of(self.fetcher.offsite[-1])}），工具没有访问它。"
                                       "如果那就是你要的网站，请直接输入它的地址再试")
        if page.status and origin_of(page.final_url) != self.origin:
            # same site under another host name or scheme (www. / m. / https)
            self.origin = origin_of(page.final_url)
            self.fetcher.rebind(page.final_url)
        blocked = detect_block(page)
        if blocked is not None:
            raise SiteBlocked(*blocked)
        if page.unknown_charset:
            raise SiteBlocked("charset", f"网页声明的编码「{_short(page.unknown_charset, 20)}」工具不认识，读出来的文字不可靠，没有继续")
        if page.is_json:
            raise SiteBlocked("json_api", "这个地址返回的是数据接口（JSON），不是网页。请输入网站首页或一本书的页面地址")
        self.input_page = page
        self.charset = page.charset or "utf-8"
        kind, _cluster, _block = self.classify(page)
        if kind == "list" and not _same_url(page.final_url, self.origin) and self._has_book_metadata(page):
            kind = "book"  # a detail page without a chapter list on it (the list is on another page)
        self.input_kind = kind
        if _same_url(page.final_url, self.origin):
            self.root_page = page
        else:
            root = self.reader.get(self.origin + "/", stage="site")
            if root.ok and detect_block(root) is None and not root.is_json:
                self.root_page = root
            else:
                self.log("网站首页打不开或不是普通网页，搜索和发现只能从输入的页面里找", "warn")
        self.site_name = self.name_override or self._site_name()
        kind_zh = {"chapter": "章节页", "book": "书籍页", "list": "首页 / 列表页"}[kind]
        self.finish("site", "ok", f"{self.site_name}（{self.origin}），编码 {self.charset}，输入的是{kind_zh}")

    def _site_name(self) -> str:
        page = self.root_page or self.input_page
        host = urlsplit(self.origin).hostname or self.origin
        if page is None:
            return host
        meta = page.soup.find("meta", attrs={"property": "og:site_name"})
        if isinstance(meta, Tag) and page_text(_short(_norm(meta.get("content")), 24)):
            return page_text(_short(_norm(meta.get("content")), 24))
        title = clean_text(page.soup.title) if page.soup.title else ""
        parts = [part.strip() for part in re.split(r"\s*[-_|–—·,，:：]\s*", title) if part.strip()]
        parts = [part for part in parts if 2 <= len(part) <= 24 and not re.fullmatch(r"首页|主页|home|index", part, re.I)]
        parts = [part for part in parts if page_text(part)]  # the name goes into the source: only inert words
        return parts[0] if parts else host

    # -- 2. find one book -------------------------------------------------------------------------
    def find_book(self) -> None:
        self.begin("book")
        page = self.input_page
        assert page is not None
        if self.input_kind == "chapter":
            toc = self._toc_link(page, from_chapter=True)
            if toc is None:
                raise SiteBlocked("no_book", "从章节页找不到返回目录的链接。请改输入这本书的详情页或网站首页地址")
            book = self.reader.get(toc[1], stage="book")
            if not book.ok or detect_block(book) is not None or self.classify(book)[0] != "book":
                raise SiteBlocked("no_book", "从章节页回到目录后没有认出章节列表。请改输入这本书的详情页地址")
            self._set_book(self._detail_above(book) or book, "")
        elif self.input_kind == "book":
            self._set_book(page, "")
        else:
            pages = [page] + ([self.root_page] if self.root_page is not None and self.root_page is not page else [])
            tried = 0
            for list_page in pages:
                for shape, url, title in self._book_candidates(list_page):
                    if tried >= 3:
                        break
                    tried += 1
                    self.log(f"试一本书：《{_short(title, 30)}》 {url}")
                    book = self.reader.get(url, stage="book")
                    if not book.ok or detect_block(book) is not None:
                        continue
                    kind = self.classify(book)[0]
                    if kind == "book" or (kind == "list" and self._looks_like_detail(book)):
                        self.list_page = list_page
                        self._set_book(book, title, shape)
                        break
                if self.book_page is not None or tried >= 3:
                    break
            if self.book_page is None:
                raise SiteBlocked("no_book", "在页面上没有认出书籍链接（可能是脚本加载的列表，或页面结构比较特别）。"
                                             "请直接输入一本书的详情页地址再试")
        self.emit("stage", f"✓ {STAGE_LABELS['book']}：{self.book_url}", stage="book", status="ok",
                  label=STAGE_LABELS["book"], message=self.book_url, samples=[])

    def _detail_above(self, toc_page: Page) -> Page | None:
        """The book's own page when ``toc_page`` is a separate chapter-list page under it
        (``/novel/4/chapters.html`` -> ``/novel/4.html`` or ``/novel/4/``)."""
        if self._has_book_metadata(toc_page):
            return None
        folder = dir_of(toc_page.final_url).rstrip("/")
        if folder.count("/") < 1 or not folder.strip("/"):
            return None
        for _a, url in abs_links(toc_page):
            path = urlsplit(url).path or "/"
            if _same_url(url, toc_page.final_url) or urlsplit(url).query:
                continue
            if path.rstrip("/") != folder and not (stem_of(url) == folder and "/" not in path[len(folder):]):
                continue
            page = self.reader.get(url, stage="book")
            if not page.ok or detect_block(page) is not None:
                return None
            link = self._toc_link(page)
            if self._has_book_metadata(page) or (link is not None and _same_url(link[1], toc_page.final_url)):
                return page
            return None
        return None

    def _set_book(self, page: Page, title: str, shape: BookShape | None = None) -> None:
        self.book_page = self.stage_pages["info"] = page
        self.book_url = page.final_url
        self.book_title = _norm(title)
        self.shape = shape or BookShape.of(page.final_url)

    @staticmethod
    def _has_book_metadata(page: Page) -> bool:
        soup = page.soup
        if soup.find("meta", attrs={"property": re.compile(r"^og:novel:|^book:", re.I)}):
            return True
        og_type = soup.find("meta", attrs={"property": "og:type"})
        return isinstance(og_type, Tag) and bool(re.search(r"novel|book", str(og_type.get("content") or ""), re.I))

    def _looks_like_detail(self, page: Page) -> bool:
        return self._has_book_metadata(page) or self._toc_link(page) is not None

    def _book_candidates(self, page: Page) -> list[tuple[BookShape, str, str]]:
        """Link groups that look like "one link per book", best first: ``(shape, sample URL, sample title)``."""
        groups: dict[tuple[str, str], list[tuple[Tag, str, str]]] = defaultdict(list)
        for a, url in abs_links(page):
            if _same_url(url, page.final_url) or _same_url(url, self.origin):
                continue
            shape = BookShape.of(url)
            groups[(shape.kind, shape.pattern)].append((a, url, anchor_title(a)))
        pictured = {url for a, url in abs_links(page) if a.find("img") is not None}
        scored: list[tuple[float, BookShape, str, str]] = []
        for (kind, pattern), members in groups.items():
            urls = list(dict.fromkeys(url for _a, url, _t in members))
            if len(urls) < 3:
                continue
            titled = [(a, url, title) for a, url, title in members if looks_like_title(title)]
            by_url = {url for _a, url, _t in titled}
            if len(by_url) / len(urls) < 0.5:
                continue
            distinct = len({title for _a, _u, title in titled}) / max(1, len(by_url))
            if distinct < 0.5:
                continue
            chrome = sum(1 for a, _u, _t in members if in_chrome(a)) / len(members)
            genre = sum(1 for _a, _u, title in titled if len(title) <= 5 and GENRE_RE.search(title)) / max(1, len(titled))
            score = min(len(urls), 30) + 10 * (len(by_url) / len(urls)) - 15 * chrome - 12 * genre
            score += 8 * sum(1 for url in urls if url in pictured) / len(urls)  # a cover per link: book cards
            if BOOK_URL_HINT_RE.search(pattern):
                score += 6
            if NOT_BOOK_URL_HINT_RE.search(pattern):
                score -= 8
            if kind == "slug" and pattern.count("/") <= 1:
                score -= 6
            sample = next(((url, title) for a, url, title in titled if not in_chrome(a)), None) or (titled[0][1], titled[0][2])
            scored.append((score, BookShape(kind, pattern), sample[0], sample[1]))
        scored.sort(key=lambda entry: -entry[0])
        return [(shape, url, title) for score, shape, url, title in scored if score > 0][:4]

    def _toc_link(self, page: Page, *, from_chapter: bool = False) -> tuple[Tag, str] | None:
        best: tuple[int, Tag, str] | None = None
        for a, url in abs_links(page):
            text = clean_text(a)
            if not text or len(text) > 16 or _same_url(url, page.final_url):
                continue
            if not TOC_LINK_RE.match(text):
                continue
            score = 2 if FULL_TOC_HINT_RE.search(text) else 1
            if from_chapter and (urlsplit(page.final_url).path or "/").startswith(stem_of(url) or "/"):
                score += 2
            if best is None or score > best[0]:
                best = (score, a, url)
        if best is not None:
            return best[1], best[2]
        if from_chapter:
            parent = app_profiles.join_url(page.final_url, dir_of(page.final_url))
            if not _same_url(parent, self.origin) and not _same_url(parent, page.final_url):
                for a, url in abs_links(page):
                    if _same_url(url, parent):
                        return a, url
        return None

    # -- 3. detail page ---------------------------------------------------------------------------
    def analyze_info(self) -> None:
        self.begin("info")
        page = self.book_page
        assert page is not None
        soup = page.soup
        samples: list[str] = []

        def meta(prop: str, attr: str = "property") -> list[Cand]:
            tag = soup.find("meta", attrs={attr: prop})
            if isinstance(tag, Tag) and _norm(tag.get("content")):
                return [Cand(f'@css:meta[{attr}="{prop}"]@content', CONF_HIGH, "网页自带的书籍信息（元数据）")]
            return []

        def by_tokens(pattern: str, attr: str = "text", limit: int = 400, tags: tuple[str, ...] = ()) -> list[Cand]:
            out: list[Cand] = []
            regex = re.compile(pattern, re.I)
            for el in soup.find_all(tags or True):
                if not isinstance(el, Tag) or el.name in ("html", "body", "head", "meta", "script", "style", "link"):
                    continue
                tokens = " ".join(_tokens(el))
                if not tokens or not regex.search(tokens) or in_chrome(el):
                    continue
                text = clean_text(el)
                if not text or len(text) > limit:
                    continue
                found = unique_selector(soup, el)
                if found is not None:
                    out.append(Cand(f"@css:{found[0]}@{attr}", quality_confidence(found[1]), "页面上名字对应的区块"))
                if len(out) >= 4:
                    break
            return out

        # name
        expected = self.book_title
        name_cands = meta("og:novel:book_name") + meta("og:title") + meta("book:title")
        headings = [h for h in soup.find_all("h1") if clean_text(h)]
        for heading in headings[:2]:
            found = unique_selector(soup, heading)
            if found is not None:
                name_cands.append(Cand(f"@css:{found[0]}@text", CONF_HIGH if len(headings) == 1 else CONF_MID, "页面大标题"))
        name_cands += by_tokens(r"book-?name|book-?title|\btitle\b|\bname\b", limit=60, tags=("h1", "h2", "h3", "div", "span", "strong", "p"))

        def name_exact(value: str) -> bool:
            return _squash(value) == _squash(expected) if expected else 1 <= len(value) <= 120

        picked = self.pick("ruleBookInfo.name", name_cands, page, name_exact)
        if picked is None and expected:
            for cand in name_cands:
                value = _norm(self.replay("ruleBookInfo.name", cand.rule, page).value)
                if expected in value and len(value) <= len(expected) + 30:
                    before, _, after = value.partition(expected)
                    parts = [("^" + page_regex(before)) if before else "", _suffix_pattern(after) if after else ""]
                    if (before and not page_regex(before)) or (after and not parts[1]):
                        continue  # the extra words carry something the engine would run: no trimmed rule from them
                    trimmed = Cand(cand.rule + "##" + "|".join(p for p in parts if p), CONF_MID, cand.basis + "，去掉了多余的字")
                    picked = self.pick("ruleBookInfo.name", [trimmed], page, lambda v: v == expected)
                    if picked is not None:
                        break
        if picked is None and expected:
            picked = self.pick("ruleBookInfo.name", [Cand(c.rule, CONF_MID, c.basis + "（与列表页上的写法不完全一样）") for c in name_cands
                                                     if "meta[" in c.rule or "大标题" in c.basis], page, lambda v: 1 <= len(v) <= 120)
            if picked is not None:
                self.book_title = picked[1]
        if picked is not None:
            self.rule_info["name"] = picked[0].rule
            if not self.book_title:
                self.book_title = picked[1]
            samples.append(f"书名：{picked[1]}")

        # author
        author_cands = meta("og:novel:author") + meta("book:author")
        for selector, basis in (('[itemprop="author"]', "作者标记"), ('a[rel="author"]', "作者标记"), ('[itemprop="creator"]', "作者标记")):
            if _select(soup, selector):
                author_cands.append(Cand(f"@css:{selector}@text", CONF_HIGH, basis))
        author_cands += by_tokens(r"author|writer|zuozhe", limit=40)
        label_re = re.compile(r"^(?:作\s*者|著\s*者|by)\s*[:：]?\s*(\S.{0,28})$", re.I)
        for string in soup.find_all(string=re.compile(r"作\s*者\s*[:：]")):
            el = string.parent
            while isinstance(el, Tag) and el.name in ("b", "strong", "em", "i", "label"):
                el = el.parent
            if isinstance(el, Tag) and label_re.match(clean_text(el)) and not in_chrome(el):
                found = unique_selector(soup, el)
                if found is not None:
                    author_cands.append(Cand(f"@css:{found[0]}@text", quality_confidence(found[1]), "页面上「作者：」后面的文字"))
                break
        strip_label = r"##^\s*(?:作\s*者|著\s*者)\s*[:：]?\s*"
        author_cands = [variant for c in author_cands
                        for variant in ((c,) if "meta[" in c.rule else (c, Cand(c.rule + strip_label, c.confidence, c.basis)))]
        picked = self.pick("ruleBookInfo.author", author_cands, page,
                           lambda v: 1 <= len(v) <= 40 and v != self.book_title and not re.search(r"作\s*者\s*[:：]", v))
        if picked is not None:
            self.rule_info["author"] = picked[0].rule
            samples.append(f"作者：{picked[1]}")

        # intro / cover / kind / last chapter
        intro_cands = meta("og:description") + [
            Cand(c.rule, c.confidence, c.basis) for c in by_tokens(r"intro|synopsis|summary|jianjie|book-?desc|description", limit=3000)
        ] + meta("description", "name")
        picked = self.pick("ruleBookInfo.intro", intro_cands, page, lambda v: len(v) >= 10)
        if picked is not None:
            self.rule_info["intro"] = picked[0].rule
            samples.append(f"简介：{_short(picked[1], 50)}")
        cover_cands = meta("og:image")
        for img in soup.find_all("img"):
            tokens = " ".join(_tokens(img) + (_tokens(img.parent) if isinstance(img.parent, Tag) else [])
                              + (_tokens(img.parent.parent) if isinstance(img.parent, Tag) and isinstance(img.parent.parent, Tag) else []))
            if in_chrome(img) or not re.search(r"cover|pic|fmimg|thumb|bookimg|book-?img|photo|poster|img", tokens, re.I):
                continue
            found = unique_selector(soup, img)
            if found is not None:
                cover_cands.append(Cand(f"@css:{found[0]}@{image_attr(img)}", quality_confidence(found[1]), "页面上的封面图片"))
            if len(cover_cands) >= 4:
                break
        picked = self.pick("ruleBookInfo.coverUrl", cover_cands, page, lambda v: v.lower().startswith(("http://", "https://")))
        if picked is not None:
            self.rule_info["coverUrl"] = picked[0].rule
            samples.append(f"封面：{_short(picked[1], 70)}")
        for name, prop in (("kind", "og:novel:category"), ("lastChapter", "og:novel:latest_chapter_name")):
            picked = self.pick(f"ruleBookInfo.{name}", meta(prop), page, lambda v: 1 <= len(v) <= 80)
            if picked is not None:
                self.rule_info[name] = picked[0].rule
        if "name" in self.rule_info:
            self.finish("info", "ok" if "author" in self.rule_info else "warn",
                        "取到了书名" + ("和作者" if "author" in self.rule_info else "，没有认出作者"), samples)
        else:
            self.finish("info", "fail", "详情页上没有认出书名（没有元数据，也没有明确的大标题）", samples)

    # -- 4. table of contents ---------------------------------------------------------------------
    def analyze_toc(self) -> None:
        self.begin("toc")
        page = self.book_page
        assert page is not None
        cluster = self.classify(page)[1]
        toc_page = page
        link = self._toc_link(page)
        if link is not None and (cluster is None or (len(cluster.items) < 30 and FULL_TOC_HINT_RE.search(clean_text(link[0])))):
            other = self.reader.get(link[1], stage="toc")
            other_cluster = self.classify(other)[1] if other.ok and detect_block(other) is None else None
            if other_cluster is not None and (cluster is None or len(other_cluster.items) > len(cluster.items)):
                if not self._toc_url_rule(page, link[0], (other.url, other.final_url)):
                    self.finish("toc", "fail", "找到了单独的目录页，但写不出从详情页到目录页的规则")
                    return
                toc_page, cluster = other, other_cluster
        single_page = False
        if cluster is None:
            cluster = self._single_page_book(page)
            single_page = cluster is not None
        if cluster is None:
            reason = "详情页上没有章节列表，也没有找到通往目录页的链接"
            if any(DOWNLOAD_LINK_RE.search(url) for _a, url in abs_links(page)):
                reason = "这个站提供的是整本下载（epub / txt 一类的文件），没有逐章的网页，做不成文字书源"
            elif detect_block(page) is None and len(page.visible_text) < 400:
                reason += "（目录可能由脚本加载）"
            self.finish("toc", "fail", reason)
            return
        self.toc_page = self.stage_pages["toc"] = toc_page
        soup = toc_page.soup
        chapter_shape = url_shape(cluster.urls[0])
        wanted = {id(item) for item in cluster.items}

        def is_item(el: Tag) -> bool:
            if id(el) in wanted:
                return True
            anchors = [el] if el.name == "a" else el.find_all("a", href=True)
            return any(url_shape(app_profiles.join_url(toc_page.final_url, str(a.get("href") or ""))) == chapter_shape for a in anchors)

        prefix = "-" if cluster.reversed_order else ""
        list_cands: list[Cand] = []
        if cluster.split_selector:
            scope = unique_selector(soup, cluster.container)
            if scope is not None:
                list_cands.append(Cand(f"{prefix}@css:{scope[0]} {cluster.split_selector}", quality_confidence(scope[1]),
                                       "章节列表（跳过了前面重复的「最新章节」）"))
        for selector, quality in list_selectors(soup, cluster.items, is_item):
            list_cands.append(Cand(f"{prefix}@css:{selector}", quality_confidence(quality), "章节链接最集中的列表"))
        self.remember("ruleToc.chapterList", list_cands)
        expected_count = len(cluster.items)
        order = list(range(expected_count))
        if cluster.reversed_order:
            order.reverse()
        chosen: Cand | None = None
        name_rule = url_rule = ""
        for cand in list_cands:
            result = self.replay("ruleToc.chapterList", cand.rule, toc_page)
            count = result.items_count if result.items_count is not None else result.count
            if not result.ok or abs(count - expected_count) > max(1, expected_count // 10):
                continue
            rules = self._chapter_field_rules(toc_page, cand.rule, cluster, order)
            if rules is None:
                continue
            if chosen is None:
                chosen, (name_rule, url_rule) = cand, rules
            else:
                self.alternatives["toc"].append(("ruleToc.chapterList", cand))
        if chosen is None:
            self.finish("toc", "fail", f"认出了 {expected_count} 个章节链接，但没有一条列表规则能在引擎里取回同样的结果")
            return
        self.rule_toc = {"chapterList": chosen.rule, "chapterName": name_rule, "chapterUrl": url_rule}
        self.note("ruleToc.chapterList", chosen, f"{expected_count} 章")
        self.chapter_urls = [cluster.urls[i] for i in order]
        self.chapter_titles = [cluster.titles[i] for i in order]
        self.note("ruleToc.chapterName", Cand(name_rule, CONF_HIGH, "列表里每一项的链接文字"), self.chapter_titles[0])
        self.note("ruleToc.chapterUrl", Cand(url_rule, CONF_HIGH, "列表里每一项的链接地址"), self.chapter_urls[0])
        notes = []
        if cluster.reversed_order:
            notes.append("网页是倒序，已反转成正序")
        next_rule = self._next_toc_rule(toc_page, chapter_shape)
        if next_rule:
            self.rule_toc["nextTocUrl"] = next_rule
            notes.append("目录有分页，已加上翻页规则")
        samples = [f"共 {expected_count} 章" + ("（仅第一页）" if next_rule else "") + ("；" + "；".join(notes) if notes else "")]
        if single_page:
            samples = ["这个站把整本书放在一个网页里，目录只有一项（就是「在线阅读」那个链接）"]
        if next_rule and cluster.reversed_order:
            samples.append("下面是第一页反转后的样子；App 会把所有分页接起来再整体反转，最终从第一章开始")
        samples += [f"第 {i + 1} 项：{title}" for i, title in enumerate(self.chapter_titles[:3])]
        if expected_count > 3:
            samples.append(f"最后一项：{self.chapter_titles[-1]}")
        self.finish("toc", "ok", f"取到 {expected_count} 个章节" + ("（第一页）" if next_rule else ""), samples)

    def _toc_url_rule(self, page: Page, anchor: Tag, urls: tuple[str, ...]) -> bool:
        """The rule from the detail page to the separate table of contents at one of ``urls``."""
        cands: list[Cand] = []
        found = unique_selector(page.soup, anchor)
        if found is not None and found[1] in ("id", "class"):
            cands.append(Cand(f"@css:{found[0]}@href", quality_confidence(found[1]), "详情页上的目录链接"))
        text = page_text(clean_text(anchor), rule_part=True)
        if text:
            cands.append(Cand(f"text.{text}@href", CONF_MID, f"详情页上写着「{text}」的链接"))
        if found is not None:
            cands.append(Cand(f"@css:{found[0]}@href", quality_confidence(found[1]), "详情页上的目录链接"))
        picked = self.pick("ruleBookInfo.tocUrl", cands, page, lambda v: any(_same_url(v, url) for url in urls))
        if picked is not None:
            self.rule_info["tocUrl"] = picked[0].rule
        return picked is not None

    def _single_page_book(self, page: Page) -> Cluster | None:
        """A site that puts the whole book on one page: the "read online" link is the only chapter."""
        for a, url in abs_links(page):
            text = clean_text(a)
            if not READ_ONLINE_RE.match(text) or in_chrome(a) or self.reader.left <= VALIDATION_RESERVE:
                continue
            target = self.reader.get(url, stage="toc", reserve=VALIDATION_RESERVE)
            if not target.ok or detect_block(target) is not None:
                continue
            if any(NEXT_CHAPTER_RE.search(clean_text(link)) for link in target.soup.find_all("a")):
                return None  # the first chapter of many, and nothing lists the others
            block = find_content_block(target)
            if block is not None and block.text_len >= 2000:
                container = a.parent if isinstance(a.parent, Tag) else a
                return Cluster(container=container, items=[a], urls=[url], titles=[text], total_links=1)
            return None
        return None

    def _chapter_field_rules(self, page: Page, list_rule: str, cluster: Cluster, order: list[int]) -> tuple[str, str] | None:
        item = cluster.items[0]
        anchor = item if item.name == "a" else item.find("a", href=True)
        if not isinstance(anchor, Tag):
            return None
        probes = sorted({0, len(order) // 2, len(order) - 1})
        forms = relative_forms(item, anchor)
        for name, attr, basis in (("chapterName", "text", "列表里每一项的链接文字"), ("chapterUrl", "href", "列表里每一项的链接地址")):
            self.remember(f"ruleToc.{name}", [Cand(with_attr(form, attr), quality_confidence(quality), basis) for form, quality in forms])
        for form, _quality in forms:
            name_rule, url_rule = with_attr(form, "text"), with_attr(form, "href")
            good = True
            for position in probes:
                source_index = order[position]
                name = _norm(self.replay("ruleToc.chapterName", name_rule, page, list_rule=list_rule, item=position).value)
                url = _norm(self.replay("ruleToc.chapterUrl", url_rule, page, list_rule=list_rule, item=position).value)
                if _squash(name) != _squash(cluster.titles[source_index]) or not _same_url(url, cluster.urls[source_index]):
                    good = False
                    break
            if good:
                return name_rule, url_rule
        return None

    def _next_link(self, page: Page, accept: Callable[[str, str], bool]) -> tuple[Tag, str] | None:
        for a, url in abs_links(page):
            text = clean_text(a).lower().strip(" >»›")
            if text not in NEXT_PAGE_TEXTS and clean_text(a).lower() not in NEXT_PAGE_TEXTS:
                continue
            if _same_url(url, page.final_url) or not accept(text, url):
                continue
            return a, url
        return None

    def _link_rule(self, path: str, page: Page, anchor: Tag, url: str, basis: str) -> str:
        text = page_text(clean_text(anchor), rule_part=True)
        cands = [Cand(f"text.{text}@href", CONF_MID, f"{basis}（按「{text}」这几个字找）")] if text else []
        found = unique_selector(page.soup, anchor)
        if found is not None:
            cands.append(Cand(f"@css:{found[0]}@href", quality_confidence(found[1]), basis))
        self.remember(path, cands)
        for cand in cands:
            result = self.replay(path, cand.rule, page)
            values = [_norm(v) for v in (result.values or [result.value]) if _norm(v)]
            if result.ok and values and all(_same_url(v, url) for v in values):
                self.note(path, cand, values[0])
                return cand.rule
        return ""

    def _next_toc_rule(self, page: Page, chapter_shape: str) -> str:
        soup = page.soup
        for select in soup.find_all("select"):
            options = [app_profiles.join_url(page.final_url, str(o.get("value") or "")) for o in select.find_all("option") if o.get("value")]
            options = [o for o in options if o.lower().startswith("http") and same_site(page.final_url, o)]
            if len(options) >= 2 and url_shape(options[1]) != chapter_shape and any(_same_url(o, page.final_url) or stem_of(o).startswith(stem_of(page.final_url)) for o in options):
                found = unique_selector(soup, select)
                if found is not None:
                    cand = Cand(f"@css:{found[0]} option@value", quality_confidence(found[1]), "目录的分页下拉框（一次取全部分页）")
                    result = self.replay("ruleToc.nextTocUrl", cand.rule, page)
                    if result.ok and result.count >= 2:
                        self.note("ruleToc.nextTocUrl", cand, f"{result.count} 页")
                        return cand.rule
        link = self._next_link(page, lambda _text, url: url_shape(url) != chapter_shape)
        if link is None:
            return ""
        return self._link_rule("ruleToc.nextTocUrl", page, link[0], link[1], "目录的「下一页」链接")

    # -- 5. chapter text ----------------------------------------------------------------------------
    def analyze_content(self) -> None:
        self.begin("content")
        urls = self.content_urls or self.chapter_urls
        if not urls:
            self.finish("content", "skip", "没有目录，无法取到章节页")
            return
        first = self.reader.get(urls[0], stage="content")
        if first.ok:
            self.stage_pages["content"] = first
        blocked = detect_block(first)
        if blocked is not None and blocked[0] != "js_render":
            self.finish("content", "fail", "章节页打不开：" + blocked[1])
            return
        text_block = find_content_block(first) if first.ok else None
        image_block = find_image_block(first) if first.ok else None
        paywall = PAYWALL_RE.search(first.visible_text)
        if text_block is not None and text_block.text_len >= 150 and not (paywall and text_block.text_len < 400):
            block, is_image = text_block, False
        elif image_block is not None and image_block.images >= 3:
            block, is_image = image_block, True
        else:
            if paywall:
                reason = "章节正文需要登录或付费才能看，工具不处理"
            elif MEDIA_RE.search(first.text):
                reason = "这是音频 / 视频站，目前只支持文字和图片，不能自动生成"
            elif blocked is not None or "<script" in first.text.lower():
                reason = "章节页里没有成段的正文文字，内容可能由脚本加载（需要 JS 渲染）"
            else:
                reason = "章节页里没有找到成段的正文文字"
            self.finish("content", "fail", reason)
            return
        if is_image:
            self.source_type = 2
        soup = first.soup
        cands: list[Cand] = []
        found = unique_selector(soup, block.el)
        if found is not None:
            whole_page = found[0] == "body"
            cands.append(Cand(f"@css:{found[0]}@html", CONF_LOW if whole_page else quality_confidence(found[1]),
                              "整个网页都是正文，没有单独的正文区块" if whole_page
                              else ("图片最集中的区块" if is_image else "文字最集中、链接最少的区块")))
        parent = block.el.parent
        if isinstance(parent, Tag) and parent.name not in ("body", "html"):
            found_parent = unique_selector(soup, parent)
            if found_parent is not None and found_parent[1] in ("id", "class"):
                cands.append(Cand(f"@css:{found_parent[0]}@html", CONF_LOW, "正文区块的外层（范围偏大）"))
        self.remember("ruleContent.content", cands)
        need = 3 if is_image else max(100, int(block.text_len * 0.6))

        def good(page: Page, rule: str, minimum: int) -> str:
            value = self.replay_content(rule, page)
            if not value.strip():
                return ""
            if is_image:
                return value if len(re.findall(r"<img\b", value, re.I)) >= minimum else ""
            return value if len(_strip_tags(value)) >= minimum else ""

        working = [cand for cand in cands if good(first, cand.rule, need)]
        if not working:
            self.finish("content", "fail", "认出了正文区块，但规则在引擎里取不回正文")
            return
        second: Page | None = None
        if len(urls) > 1 and self.reader.left > VALIDATION_RESERVE:
            candidate = self.reader.get(urls[1], stage="content", reserve=VALIDATION_RESERVE)
            if candidate.ok and detect_block(candidate) is None:
                second = candidate
        confirmed = working
        if second is not None:
            both = [cand for cand in working if good(second, cand.rule, 3 if is_image else 80)]
            if both:
                confirmed = both
            else:
                self.problems.append("正文规则只在第一章上核对通过，第二章的页面结构不一样，可能需要手动调整")
                confirmed = [Cand(working[0].rule, CONF_LOW, working[0].basis + "（第二章没核对上）")] + working[1:]
        chosen = confirmed[0]
        if second is not None and chosen.confidence == CONF_MID and chosen in working:
            chosen = Cand(chosen.rule, CONF_HIGH if "@css:#" in chosen.rule else CONF_MID, chosen.basis + "，两章都核对过")
        self.rule_content["content"] = chosen.rule
        value = good(first, chosen.rule, 0) or ""
        self.note("ruleContent.content", chosen, _strip_tags(value)[:80])
        for cand in confirmed[1:]:
            self.alternatives["content"].append(("ruleContent.content", cand))
        samples = [f"{len(re.findall(r'<img', value, re.I))} 张图片" if is_image else f"第一章 {len(_strip_tags(value))} 字：{_short(_strip_tags(value), 60)}"]
        # in-chapter pagination
        chapter_stem = stem_of(first.final_url)
        link = self._next_link(first, lambda text, url: not NEXT_CHAPTER_RE.search(text) and self._same_chapter(chapter_stem, first.final_url, url))
        if link is not None:
            rule = self._link_rule("ruleContent.nextContentUrl", first, link[0], link[1], "正文的「下一页」链接")
            if rule:
                self.rule_content["nextContentUrl"] = rule
                samples.append("一章分成多页，已加上翻页规则")
        # purification
        if not is_image:
            purify = self._purify_rule(first, second, block, chosen.rule)
            if purify:
                self.rule_content["replaceRegex"] = purify[0]
                samples.append("去广告：" + "、".join(purify[1][:4]))
        self.finish("content", "ok", "取到了图片" if is_image else "取到了正文", samples)

    @staticmethod
    def _same_chapter(chapter_stem: str, chapter_url: str, url: str) -> bool:
        path = urlsplit(url).path or "/"
        if path == (urlsplit(chapter_url).path or "/"):
            return urlsplit(url).query != urlsplit(chapter_url).query
        return len(chapter_stem) > 1 and any(path.startswith(chapter_stem + sep) for sep in ("_", "-", "/", "p", "."))\
            and stem_of(url) != chapter_stem

    def _purify_rule(self, first: Page, second: Page | None, block: ContentBlock, content_rule: str) -> tuple[str, list[str]] | None:
        lines_first = [line for line in block.text.splitlines() if line.strip()]
        text = block.text
        repeated: list[str] = []
        if second is not None:
            other = find_content_block(second)
            if other is not None:
                other_lines = {line.strip() for line in other.text.splitlines()}
                text += "\n" + other.text
                repeated = [line.strip() for line in dict.fromkeys(lines_first)
                            if 6 <= len(line.strip()) <= 80 and line.strip() in other_lines]
        patterns: list[str] = []
        names: list[str] = []
        # whole lines first: in an alternation the earlier branch wins, and a full line leaves nothing behind
        repeated = [line for line in repeated if page_regex(line)][:6]  # a line that reads like a script is left alone
        for line in repeated:
            patterns.append(page_regex(line))
            names.append(f"每章都重复的「{_short(line, 16)}」")
        # site slogans are short lines of their own; a long paragraph that merely mentions an address is the book
        leftover = "\n".join(line for line in text.splitlines() if len(line.strip()) <= 120)
        for line in repeated[:6]:
            leftover = leftover.replace(line, "")
        for name, regex in fix_suggester._AD_PATTERNS:
            if re.search(regex, leftover, flags=re.I):
                patterns.append(regex)
                names.append(name)
        host = base_domain(urlsplit(self.origin).hostname or "")
        if host and "." in host and not _is_ip_or_local(host) and host in leftover.lower() and page_regex(host):
            patterns.append(r"[^\n<]{0,30}" + page_regex(host) + r"[^\n<]{0,30}")
            names.append("本站网址")
        if not patterns:
            return None
        rule = "##" + "|".join(patterns)
        result = self.replay("ruleContent.replaceRegex", rule, first, content_rule=content_rule)
        before, after = int(result.data.get("before") or 0), int(result.data.get("after") or 0)
        if not result.ok or after >= before or after < 0.6 * before:
            return None  # the rule changed nothing, or ate too much of the chapter
        self.note("ruleContent.replaceRegex", Cand(rule, CONF_MID if repeated else CONF_HIGH,
                                                    "常见的站点广告语" + ("，加上两章里一模一样的行" if repeated else "")),
                  "、".join(names))
        return rule, names

    # -- lists (search results, category pages) ------------------------------------------------------
    def _name_anchor(self, item: Tag, base: str) -> tuple[Tag | None, str, str]:
        """The link inside ``item`` that carries the book title: ``(anchor, title, absolute URL)``."""
        assert self.shape is not None
        best: tuple[Tag, str, str] | None = None
        fallback: tuple[Tag, str, str] | None = None
        anchors = [item] if item.name == "a" else item.find_all("a", href=True)
        for a in anchors:
            url = urldefrag(app_profiles.join_url(base, str(a.get("href") or "")))[0]
            if not self.shape.matches(url):
                continue
            title = anchor_title(a)
            if title and looks_like_title(title) and clean_text(a):
                if best is None:
                    best = (a, title, url)
            elif fallback is None and title:
                fallback = (a, title, url)
        chosen = best or fallback
        return chosen if chosen is not None else (None, "", "")

    def analyze_list(self, page: Page, group: str, *, expect_url: str = "", min_items: int = 3) -> dict[str, str] | None:
        """Rules for the repeated book blocks of ``page`` (``group`` = ruleSearch | ruleExplore)."""
        assert self.shape is not None
        shape = self.shape
        base = page.final_url
        anchors = [(a, url) for a, url in abs_links(page) if shape.matches(url) and not _same_url(url, page.final_url)]
        main = [(a, url) for a, url in anchors if not in_chrome(a)]
        if main:
            anchors = main
        if not anchors:
            return None
        groups = _block_items(page.soup, anchors)
        container, entries = max(groups.values(), key=lambda pair: (any(_same_url(u, expect_url) for _i, u in pair[1]) if expect_url else False, len(pair[1])))
        if len(entries) < min_items:
            return None
        items = [item for item, _url in entries]
        if len({url for _a, url in anchors}) == 1:
            # one result only: nothing stops the "largest ancestor with one book" climb, so take the nearest
            # list-like ancestor of the link instead
            node: Any = anchors[0][0]
            lone: Tag | None = None
            for _ in range(5):
                if not isinstance(node, Tag) or node.name in ("body", "html"):
                    break
                if node.name in ("li", "tr", "dd", "article") or (node.name in ("div", "section", "dl") and stable_classes(node) and node is not anchors[0][0]):
                    lone = node
                    break
                node = node.parent
            if lone is None:
                return None
            items = [lone]
        if any(len(clean_text(item)) > 3000 for item in items[:3]):
            return None  # a "block" that is most of the page: there is no repeated structure to describe

        def is_item(el: Tag) -> bool:
            return self._name_anchor(el, base)[0] is not None

        selectors = list_selectors(page.soup, items, is_item)
        self.remember(f"{group}.bookList", [Cand(f"@css:{selector}", quality_confidence(quality), "页面上重复出现的书籍块")
                                            for selector, quality in selectors], fresh=True)
        for selector, quality in selectors:
            list_rule = f"@css:{selector}"
            result = self.replay(f"{group}.bookList", list_rule, page)
            matched = _select(page.soup, selector)
            count = result.items_count if result.items_count is not None else result.count
            if not result.ok or not matched or abs(count - len(matched)) > max(1, len(matched) // 10):
                continue
            rules = self._list_field_rules(page, group, list_rule, matched)
            if rules is None:
                continue
            rules["bookList"] = list_rule
            self.note(f"{group}.bookList", Cand(list_rule, quality_confidence(quality), "页面上重复出现的书籍块"), f"{len(matched)} 本")
            return rules
        return None

    def _list_field_rules(self, page: Page, group: str, list_rule: str, matched: list[Tag]) -> dict[str, str] | None:
        base = page.final_url
        expected = [self._name_anchor(item, base) for item in matched]
        probes = sorted({0, len(matched) // 2, len(matched) - 1})
        probes = [i for i in probes if expected[i][0] is not None]
        if not probes:
            return None
        lead = probes[0]
        item, (anchor, _title, _url) = matched[lead], expected[lead]
        assert anchor is not None
        rules: dict[str, str] = {}

        def remember(field_name: str, forms: list[tuple[str, str]], attr: str, basis: str, tail: str = "") -> None:
            self.remember(f"{group}.{field_name}", [Cand(with_attr(form, attr) + tail, quality_confidence(quality), basis)
                                                    for form, quality in forms], fresh=True)

        def verify(field_name: str, rule: str, want: Callable[[int, str], bool], need: int | None = None) -> str:
            hits, value_first = 0, ""
            for position in probes:
                value = _norm(self.replay(f"{group}.{field_name}", rule, page, list_rule=list_rule, item=position).value)
                if value and want(position, value):
                    hits += 1
                    value_first = value_first or value
            return value_first if hits >= (len(probes) if need is None else min(need, len(probes))) else ""

        # name + link (must be right on every probed block)
        name_el, name_attr, _text = title_source(anchor)
        forms = relative_forms(item, name_el)
        remember("name", forms, name_attr, "书籍块里指向书页的链接文字")
        for form, quality in forms:
            rule = with_attr(form, name_attr)
            sample = verify("name", rule, lambda i, v: _squash(v) == _squash(expected[i][1]))
            if sample:
                rules["name"] = rule
                self.note(f"{group}.name", Cand(rule, quality_confidence(quality), "书籍块里指向书页的链接文字"), sample)
                break
        forms = relative_forms(item, anchor)
        remember("bookUrl", forms, "href", "书籍块里指向书页的链接")
        for form, quality in forms:
            rule = with_attr(form, "href")
            sample = verify("bookUrl", rule, lambda i, v: _same_url(v, expected[i][2]))
            if sample:
                rules["bookUrl"] = rule
                self.note(f"{group}.bookUrl", Cand(rule, quality_confidence(quality), "书籍块里指向书页的链接"), sample)
                break
        if "name" not in rules or "bookUrl" not in rules:
            return None

        # optional fields: a wrong guess is worse than a missing one, so each must hold on most probed blocks
        need = max(1, len(probes) - 1)
        author = self._find_author(item)
        if author is not None:
            el, strip = author
            forms, tail = relative_forms(item, el), r"##^\s*(?:作\s*者|著\s*者)\s*[:：]?\s*" if strip else ""
            remember("author", forms, "text", "书籍块里的作者", tail)
            for form, quality in forms:
                rule = with_attr(form, "text") + tail
                sample = verify("author", rule, lambda _i, v: 1 <= len(v) <= 30 and not re.search(r"作\s*者\s*[:：]", v), need)
                if sample:
                    rules["author"] = rule
                    self.note(f"{group}.author", Cand(rule, quality_confidence(quality), "书籍块里的作者"), sample)
                    break
        img = next((i for i in item.find_all("img")), None)
        if isinstance(img, Tag):
            forms = relative_forms(item, img)
            remember("coverUrl", forms, image_attr(img), "书籍块里的图片")
            for form, quality in forms:
                rule = with_attr(form, image_attr(img))
                sample = verify("coverUrl", rule, lambda _i, v: v.lower().startswith(("http://", "https://")), need)
                if sample:
                    rules["coverUrl"] = rule
                    self.note(f"{group}.coverUrl", Cand(rule, quality_confidence(quality), "书籍块里的图片"), sample)
                    break
        intro = next((el for el in item.find_all(True) if re.search(r"intro|desc|summary|jianjie|review|synopsis", " ".join(_tokens(el)), re.I)
                      and len(clean_text(el)) >= 15), None)
        if isinstance(intro, Tag):
            forms = relative_forms(item, intro)
            remember("intro", forms, "text", "书籍块里的简介")
            for form, quality in forms:
                rule = with_attr(form, "text")
                sample = verify("intro", rule, lambda _i, v: len(v) >= 8, need)
                if sample:
                    rules["intro"] = rule
                    self.note(f"{group}.intro", Cand(rule, quality_confidence(quality), "书籍块里的简介"), sample)
                    break
        last = next((a for a in item.find_all("a", href=True) if a is not anchor and CHAPTER_RE.search(clean_text(a))), None)
        if isinstance(last, Tag):
            forms = relative_forms(item, last)
            remember("lastChapter", forms, "text", "书籍块里的最新章节链接")
            for form, quality in forms:
                rule = with_attr(form, "text")
                sample = verify("lastChapter", rule, lambda _i, v: len(v) <= 80, need)
                if sample:
                    rules["lastChapter"] = rule
                    self.note(f"{group}.lastChapter", Cand(rule, quality_confidence(quality), "书籍块里的最新章节链接"), sample)
                    break
        return rules

    def _find_author(self, item: Tag) -> tuple[Tag, bool] | None:
        """``(element, needs the 「作者：」 label stripped)`` inside one book block."""
        for el in item.find_all(True):
            if el.get("itemprop") == "author" or re.search(r"author|writer|zuozhe", " ".join(_tokens(el)), re.I):
                text = clean_text(el)
                if 1 <= len(text) <= 40:
                    return el, bool(re.match(r"\s*(?:作\s*者|著\s*者)", text))
        for a in item.find_all("a", href=True):
            if re.search(r"author|writer|zuozhe", str(a.get("href")), re.I) and 1 <= len(clean_text(a)) <= 30:
                return a, False
        for string in item.find_all(string=re.compile(r"作\s*者\s*[:：]")):
            el = string.parent
            while isinstance(el, Tag) and el is not item and el.name in ("b", "strong", "em", "i", "label"):
                el = el.parent
            if isinstance(el, Tag) and el is not item and len(clean_text(el)) <= 40:
                return el, True
        # a table whose header row names the column
        if item.name == "tr":
            table = item.find_parent("table")
            header = table.find("tr") if isinstance(table, Tag) else None
            if isinstance(header, Tag) and header is not item:
                cells = header.find_all(["th", "td"], recursive=False)
                index = next((i for i, cell in enumerate(cells) if re.fullmatch(r"作\s*者|author", clean_text(cell), re.I)), -1)
                own = item.find_all(["td", "th"], recursive=False)
                if 0 <= index < len(own) and 1 <= len(clean_text(own[index])) <= 30:
                    return own[index], False
        return None

    def analyze_json_list(self, page: Page, group: str) -> dict[str, str] | None:
        """A search / category answer that is JSON: find the array of books and name its fields."""
        try:
            data = json.loads(vsp.extract_json(page.text) or page.text)
        except (ValueError, TypeError):
            return None
        arrays = json_arrays(data)
        arrays = [(path, rows) for path, rows in arrays if key_of(rows[0], JSON_KEYS["name"])]
        if not arrays:
            return None
        path, rows = max(arrays, key=lambda pair: len(pair[1]))
        first = rows[0]
        rules: dict[str, str] = {"bookList": path}
        for field_name in ("name", "author", "coverUrl", "intro", "kind", "lastChapter"):
            key = key_of(first, JSON_KEYS[field_name])
            if key:
                rules[field_name] = f"$.{key}"
        url_key = key_of(first, JSON_KEYS["bookUrl"])
        if url_key:
            rules["bookUrl"] = f"$.{url_key}"
        else:
            id_key = key_of(first, JSON_KEYS["id"])
            name_key = rules["name"][2:]
            mine = next((row for row in rows if _norm(row.get(name_key)) == self.book_title), None)
            if not id_key or mine is None:
                return None
            book_url = self.own_address(self.book_url)
            token = str(mine.get(id_key))
            pattern = re.compile(rf"(?<![0-9A-Za-z]){re.escape(token)}(?![0-9A-Za-z])")
            if not token or len(pattern.findall(book_url)) != 1:
                return None
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", id_key) or not page_url(book_url):
                return None
            rules["bookUrl"] = pattern.sub("{{$." + id_key + "}}", page_url(book_url))
        self.note(f"{group}.bookList", Cand(path, CONF_HIGH, "接口返回的书籍数组"), f"{len(rows)} 本")
        for field_name, rule in list(rules.items()):
            if field_name == "bookList":
                continue
            value = _norm(self.replay(f"{group}.{field_name}", rule, page, list_rule=path, item=0).value)
            if not value:
                if field_name in ("name", "bookUrl"):
                    return None
                del rules[field_name]
                continue
            self.note(f"{group}.{field_name}", Cand(rule, CONF_HIGH if rule.startswith("$.") else CONF_MID,
                                                    "接口字段" if rule.startswith("$.") else "按接口里的编号拼出书页地址"), value)
        return rules

    def _list_samples(self, page: Page, group: str, rules: dict[str, str], limit: int = 3) -> tuple[int, list[str]]:
        result = self.replay(f"{group}.bookList", rules["bookList"], page)
        count = result.items_count if result.items_count is not None else result.count
        samples = []
        for index in range(min(limit, count)):
            name = _norm(self.replay(f"{group}.name", rules["name"], page, list_rule=rules["bookList"], item=index).value)
            url = _norm(self.replay(f"{group}.bookUrl", rules["bookUrl"], page, list_rule=rules["bookList"], item=index).value)
            author = _norm(self.replay(f"{group}.author", rules["author"], page, list_rule=rules["bookList"], item=index).value) if rules.get("author") else ""
            samples.append(f"《{_short(name, 30)}》" + (f" {author}" if author else "") + f" → {url}")
        return count, samples

    # -- 6. discovery -------------------------------------------------------------------------------
    def _categories(self, page: Page) -> list[tuple[str, str]]:
        assert self.shape is not None
        groups: dict[str, list[tuple[Tag, str, str]]] = defaultdict(list)
        for a, url in abs_links(page):
            text = clean_text(a)
            if not (1 <= len(text) <= 16) or NAV_STOP_RE.match(text) or CHAPTER_RE.search(text) or PREV_NEXT_RE.search(text):
                continue
            if self.shape.matches(url) or _same_url(url, self.origin) or (_same_url(url, page.final_url) and not self.pasted):
                continue
            shape = url_shape(url)
            groups[shape if "{n}" in shape else slug_shape(url)].append((a, url, text))
        best: tuple[float, list[tuple[Tag, str, str]]] | None = None
        for shape, members in groups.items():
            unique = list({url: (a, url, text) for a, url, text in members}.values())
            if len(unique) < 2 or len({text for _a, _u, text in unique}) < len(unique) * 0.8:
                continue
            genre = sum(1 for _a, _u, text in unique if GENRE_RE.search(text))
            if shape.count("/") <= 1 and "{n}" not in shape and genre < 2:
                continue  # assorted top-level pages (about, help ...), not a family of category pages
            chrome = sum(1 for a, _u, _t in unique if in_chrome(a))
            score = genre * 3 + chrome * 1.5 + (4 if CATEGORY_URL_HINT_RE.search(shape) else 0) + min(len(unique), 12) * 0.5
            if genre == 0 and not CATEGORY_URL_HINT_RE.search(shape):
                continue
            if len(unique) > 40:
                continue
            if best is None or score > best[0]:
                best = (score, unique)
        if best is None:
            return []
        # names and addresses of the categories go into exploreUrl as they are: only inert ones are kept
        entries = [(category_title(text), page_url(url)) for _a, url, text in best[1]
                   if not (self.pasted and _personal_query(urlsplit(url).query))]  # a page copied while signed in
        return [(title, url) for title, url in entries if title and url][:12]

    def analyze_explore(self) -> None:
        self.begin("explore")
        home = self.root_page or self.list_page or self.input_page
        categories = self._categories(home) if home is not None else []
        rules: dict[str, str] | None = None
        used: Page | None = None
        tried = 0
        entries: list[tuple[str, str]] = []
        for title, url in categories:
            if self.pasted and self.reader.find(url) is None:
                continue  # only the pasted category can be looked at
            if tried >= 2 or self.reader.left <= VALIDATION_RESERVE:
                break
            tried += 1
            page = self.reader.get(url, stage="explore", reserve=VALIDATION_RESERVE)
            if not page.ok or detect_block(page) is not None:
                continue
            self.stage_pages["explore"] = page
            found = self.analyze_json_list(page, "ruleExplore") if page.is_json else self.analyze_list(page, "ruleExplore")
            if found is not None:
                rules, used = found, page
                start = categories.index((title, url))
                entries = categories[start:] + categories[:start]
                break
        note = ""
        if rules is None:
            for page in [p for p in (self.list_page, self.root_page, self.input_page) if p is not None]:
                found = self.analyze_json_list(page, "ruleExplore") if page.is_json else self.analyze_list(page, "ruleExplore")
                if found is not None:
                    rules, used = found, page
                    address = page_url(self.own_address(page.final_url))
                    if not address:
                        continue
                    entries = [("首页推荐" if _same_url(page.final_url, self.origin) else "书籍列表", address)]
                    note = "没有找到可用的分类页，用现成的书籍列表页做发现"
                    break
        if rules is None or used is None:
            self.finish("explore", "fail", "没有找到分类页，首页上也没有能认出来的书籍列表" if not categories
                        else "找到了分类链接，但分类页上没有认出书籍列表")
            return
        self.stage_pages["explore"] = used
        self.rule_explore = rules
        template = self._page_template(used, entries[0][1]) if len(entries) >= 1 and not note else None
        lines = []
        for title, url in entries:
            if template is not None and url.endswith(template[0]):
                url = url[: len(url) - len(template[0])] + template[1]
            lines.append(f"{title}::{url}")
        if self.unsafe("exploreUrl", "\n".join(lines)):
            self.rule_explore = {}
            self.rules = [r for r in self.rules if not r["field"].startswith("ruleExplore")]
            self.finish("explore", "fail", "分类地址里有会被当成脚本执行的内容，没有写进书源")
            return
        self.explore_url = "\n".join(lines)
        basis = "首页导航里的分类链接" if not note else note
        self.note("exploreUrl", Cand(self.explore_url, CONF_MID if len(entries) > 1 else CONF_HIGH,
                                     basis + ("；只核对了第一个分类，其余沿用同一套规则" if len(entries) > 1 else "")),
                  "、".join(title for title, _url in entries[:6]))
        count, samples = self._list_samples(used, "ruleExplore", rules)
        head = f"{len(entries)} 个入口：" + "、".join(title for title, _u in entries[:8])
        self.finish("explore", "ok", f"「{entries[0][0]}」里取到 {count} 本书" + ("（可翻页）" if template else ""), [head] + samples)

    def own_address(self, url: str) -> str:
        """``url`` as it may stand in a rule.  Pasted pages may have been read while signed in and leave parts out."""
        return url

    def _page_template(self, page: Page, category_url: str) -> tuple[str, str] | None:
        """``(suffix of the category URL, replacement with {{page}})`` when the list has a verified next page."""
        assert self.shape is not None
        link = self._next_link(page, lambda _text, url: not self.shape.matches(url))
        if link is None or self.reader.left <= VALIDATION_RESERVE:
            return None
        current, following = page.final_url, page_url(link[1])
        if not following:
            return None
        if not _same_url(current, category_url):
            return None
        common = 0
        while common < min(len(current), len(following)) and current[common] == following[common]:
            common += 1
        while common > 0 and current[common - 1].isdigit() and common < len(following) and following[common].isdigit():
            common -= 1
        rest_current, rest_next = current[common:], following[common:]
        match = re.search(r"(?<!\d)2(?!\d)", rest_next)
        if match is None or len(rest_current) > 12:
            return None
        rest_template = rest_next[: match.start()] + "{{page}}" + rest_next[match.end():]
        first_url = current[:common] + rest_template.replace("{{page}}", "1")
        check = self.reader.get(first_url, stage="explore", reserve=VALIDATION_RESERVE)
        if not check.ok or detect_block(check) is not None:
            return None
        mine = {url for _a, url in abs_links(page) if self.shape.matches(url)}
        theirs = {url for _a, url in abs_links(check) if self.shape.matches(url)}
        if not mine or len(mine & theirs) / len(mine) < 0.5:
            return None
        return rest_current, rest_template

    # -- 7. search ----------------------------------------------------------------------------------
    def _keyword(self) -> str:
        if self.keyword_override:
            return page_text(self.keyword_override)
        title = self.book_title
        runs = re.findall(r"[\u4e00-\u9fff]{2,}", title)
        if runs:
            return max(runs, key=len)[:10]
        words = re.findall(r"[A-Za-z0-9']+", re.split(r"\s+by\s+", title, maxsplit=1, flags=re.I)[0])
        return " ".join(words[:4]) if words else page_text(title[:10])

    def _search_templates(self) -> tuple[list[Cand], str]:
        """Search URL templates from the pages already read, best first, and a note when a form needs a captcha."""
        out: list[Cand] = []
        note = ""
        seen: set[str] = set()
        for page in [p for p in (self.root_page, self.input_page, self.book_page, *self.pasted) if p is not None and not p.is_json]:
            for form in page.soup.find_all("form"):
                inputs = [i for i in form.find_all(["input", "select"]) if i.get("name")]
                if any(str(i.get("type") or "").lower() == "password" for i in inputs):
                    continue
                texts = [i for i in inputs if i.name == "input" and str(i.get("type") or "text").lower() in ("text", "search")]
                if not texts:
                    continue
                named = [i for i in texts if SEARCH_INPUT_NAME_RE.search(str(i.get("name")))]
                marks = " ".join([str(form.get("action") or ""), " ".join(_tokens(form)), clean_text(form),
                                  " ".join(str(i.get("placeholder") or "") + str(i.get("value") or "") for i in form.find_all("input"))])
                if not (named or re.search(r"search|query|find|搜|找书", marks, re.I)) or (not named and len(texts) != 1):
                    continue
                if any(re.search(r"captcha|verify|vcode|checkcode|yzm|验证码", str(i.get("name")) + str(i.get("placeholder") or ""), re.I) for i in inputs):
                    note = "搜索框要求输入验证码，工具不会绕过"
                    continue
                key_input = (named or texts)[0]
                # the form's address is page data: an executable fragment drops the form, stray braces are encoded
                raw_action = app_profiles.join_url(page.final_url, str(form.get("action") or "") or page.final_url)
                action = page_url(self.own_address(raw_action))
                if not action:
                    note = "搜索框的地址里有会被当成脚本执行的内容，没有使用这个搜索"
                    continue
                if not same_site(self.origin, action):
                    continue
                charset = _charset_name(str(form.get("accept-charset") or "").split(",")[0].strip() or page.charset) \
                    or page.charset or "utf-8"
                codec = _python_codec(charset)
                pairs = [f"{quote(str(key_input.get('name')), safe='')}=" + "{{key}}"]
                planted = bool(exec_fragment(key_input.get("name")))
                for other in inputs:
                    if other is key_input:
                        continue
                    kind = str(other.get("type") or "text").lower()
                    if other.name == "select":
                        option = other.find("option", selected=True) or other.find("option")
                        value = str(option.get("value") or "") if isinstance(option, Tag) else ""
                    elif kind in ("hidden",) or (kind in ("radio", "checkbox") and other.has_attr("checked")) \
                            or (kind == "submit" and other.get("value")):
                        value = str(other.get("value") or "")
                    else:
                        continue
                    if self.pasted and _personal_query(f"{quote(str(other.get('name')))}={quote(value)}"):
                        continue  # the page may have been copied while signed in
                    # parameter names and default values are page data too: percent-encoding would make them
                    # harmless, but a form that carries script text is not one to build a search on
                    planted = planted or bool(exec_fragment(other.get("name")) or exec_fragment(value))
                    pairs.append(f"{quote(str(other.get('name')), safe='')}={quote(value, safe='', encoding=codec, errors='ignore')}")
                if planted:
                    note = "搜索框的参数里有会被当成脚本执行的内容，没有使用这个搜索"
                    continue
                query = "&".join(pairs)
                options: dict[str, Any] = {}
                if str(form.get("method") or "get").lower() == "post":
                    options = {"method": "POST", "body": query}
                    template = action
                else:
                    template = action.split("?", 1)[0] + "?" + query if "?" not in action else action + "&" + query
                if charset != "utf-8":
                    options["charset"] = charset
                if options:
                    template += "," + json.dumps(options, ensure_ascii=False, separators=(",", ":"))
                if template not in seen and not self.unsafe("searchUrl", template):
                    seen.add(template)
                    method = "POST" if options.get("method") else "GET"
                    out.append(Cand(template, CONF_HIGH, f"网页上的搜索框（{method}" + (f"，{charset.upper()} 编码" if charset != "utf-8" else "") + "）"))
        return out, note

    def _opensearch_templates(self) -> list[Cand]:
        page = self.root_page or self.input_page
        if page is None:
            return []
        link = page.soup.find("link", attrs={"rel": re.compile("search", re.I), "type": re.compile("opensearch", re.I)})
        if not isinstance(link, Tag) or not link.get("href") or self.reader.left <= VALIDATION_RESERVE:
            return []
        url = app_profiles.join_url(page.final_url, str(link.get("href")))
        described = self.reader.get(url, stage="search", reserve=VALIDATION_RESERVE)
        if not described.ok:
            return []
        out = []
        for tag in iter_tags(described.text, "url"):
            if not re.search(r"type\s*=\s*['\"]text/html", tag, re.I):
                continue
            match = re.search(r"template\s*=\s*['\"]([^'\"]+)", tag, re.I)
            if not match or "{searchTerms}" not in match.group(1):
                continue
            # the description is page data.  Checked raw first (an executable fragment drops it), then the one
            # OpenSearch placeholder this tool understands is set aside, optional ones are removed, whatever braces
            # remain are percent-encoded, and only then the tool's own {{key}} is put in.
            declared = html_lib.unescape(match.group(1))
            if exec_fragment(declared):
                continue
            declared = re.sub(r"&[^=&{}]+=\{[^{}]*\?\}", "", declared)
            declared = re.sub(r"\{[^{}]*\?\}", "", declared)
            head, _, tail = declared.partition("{searchTerms}")
            if "{searchTerms}" in tail:
                continue
            template = page_url(app_profiles.join_url(page.final_url, head)) + "{{key}}" + page_url(tail)
            if not page_url(app_profiles.join_url(page.final_url, head)) or (tail and not page_url(tail)):
                continue
            if same_site(self.origin, template.split("{{key}}", 1)[0]) and not self.unsafe("searchUrl", template):
                out.append(Cand(template, CONF_HIGH, "网站声明的搜索接口（OpenSearch）"))
        return out

    def _search_page(self, template: str, keyword: str) -> Page | None:
        if self.unsafe("searchUrl", template) or self.unsafe("ruleSearch.checkKeyWord", keyword):
            return None  # the engine expands templates while it builds the request: only inert ones get that far
        stub = dict(self.fetcher.stub, searchUrl=template)
        request = vsp.request_search_or_explore(self.fetcher.session, stub, self.fetcher.runtime, keyword, 1, "search")
        if request is None:
            return None
        url, method, options = request
        if not str(url).lower().startswith(("http://", "https://")):
            return None
        return self.reader.get(url, stage="search", method=str(method or "GET"), body=options.get("body"),
                                charset=options.get("charset"), headers=options.get("headers"), reserve=VALIDATION_RESERVE)

    def analyze_search(self) -> None:
        self.begin("search")
        assert self.shape is not None
        if not self.book_title:
            self.finish("search", "fail", "没有取到书名，无法确定用什么词去试搜索")
            return
        keyword = self._keyword()
        if not keyword:
            self.finish("search", "fail", "搜索词里有不能写进书源的内容，没有去试搜索")
            return
        templates, note = self._search_templates()
        if note and not templates:
            # the site's own search asks for a verification code (or its form is not safe to copy): do not look for
            # another way in
            self.finish("search", "fail", note)
            return
        templates += self._opensearch_templates()
        guessed = False
        if not templates:
            templates = [Cand(self.origin + path, CONF_LOW, "常见的搜索地址（试出来的）") for path in SEARCH_FALLBACK_TEMPLATES[:2]]
            guessed = True
        reasons: list[str] = []
        attempts = 0
        for cand in templates:
            if attempts >= 4 or self.reader.left <= VALIDATION_RESERVE:
                break
            attempts += 1
            page = self._search_page(cand.rule, keyword)
            if page is None:
                continue
            self.remember("searchUrl", [cand])
            if page.ok and detect_block(page) is None:
                self.stage_pages["search"], self.search_tried = page, (cand.rule, keyword)
            outcome = self._judge_search(page, keyword)
            if isinstance(outcome, str):
                if outcome not in reasons:
                    reasons.append(outcome)
                if "验证" in outcome or "频繁" in outcome:
                    break  # never hammer a search that asks for verification
                continue
            rules, samples, count, basis = outcome
            rules["checkKeyWord"] = keyword
            self.search_url = cand.rule
            self.rule_search = rules
            self.note("searchUrl", cand, f"用「{keyword}」搜到 {count} 本")
            self.note("ruleSearch.checkKeyWord", Cand(keyword, CONF_HIGH, "这个站上真实存在的一本书的书名"), keyword)
            self.finish("search", "ok", f"用「{keyword}」搜到 {count} 本书（{basis}）", samples)
            return
        if not attempts and self.reader.left <= VALIDATION_RESERVE:
            reasons = [f"请求次数快到上限了（{self.fetcher.max_requests} 次），剩下的留给全链路验证，没有再去试搜索"]
        elif guessed:
            reasons = [note or "页面上没有找到搜索框，试了常见的搜索地址也不对"]
        elif not reasons:
            reasons.append(note or "搜索没有返回可用的结果")
        elif note:
            reasons.append(note)
        self.finish("search", "fail", "；".join(reasons))

    def _judge_search(self, page: Page, keyword: str) -> str | tuple[dict[str, str], list[str], int, str]:
        assert self.shape is not None
        blocked = detect_block(page)
        if blocked is not None:
            return "搜索" + blocked[1] if blocked[0] in ("captcha", "challenge", "login") else f"搜索地址不可用（{blocked[1]}）"
        if page.is_json:
            rules = self.analyze_json_list(page, "ruleSearch")
            if rules is None:
                return "搜索接口返回了数据，但认不出书名或书页地址"
            count, samples = self._list_samples(page, "ruleSearch", rules)
            return rules, samples, count, "数据接口"
        lowered = page.text.lower()
        if vsp.contains_anti_bot_or_rate_limit_signals(page.text) and not any(self.shape.matches(u) for _a, u in abs_links(page)):
            return "搜索有验证或频率限制（" + ("需要验证码" if CAPTCHA_RE.search(lowered) else "访问过于频繁") + "），工具不会绕过"
        home = self.root_page
        if home is not None and clean_text(home.soup.title) == clean_text(page.soup.title) and abs(len(home.text) - len(page.text)) < 0.03 * max(1, len(home.text)):
            return "搜索地址没有生效（返回的还是首页）"
        links = [(a, url) for a, url in abs_links(page) if self.shape.matches(url)]
        hit = any(_same_url(url, self.book_url) or keyword.lower() in anchor_title(a).lower() for a, url in links)
        if self.rule_explore and not _looks_json_rule(self.rule_explore.get("bookList", "")):
            # the same template usually renders category pages and search results
            reuse = dict(self.rule_explore)
            result = self.replay("ruleSearch.bookList", reuse["bookList"], page)
            count = result.items_count if result.items_count is not None else result.count
            if result.ok and count >= 1:
                names = [_norm(self.replay("ruleSearch.name", reuse["name"], page, list_rule=reuse["bookList"], item=i).value)
                         for i in range(min(count, 5))]
                if any(keyword.lower() in name.lower() for name in names):
                    for field_name, rule in reuse.items():
                        self.remember(f"ruleSearch.{field_name}", self.considered.get(f"ruleExplore.{field_name}", []))
                        self.note(f"ruleSearch.{field_name}", Cand(rule, CONF_HIGH, "与发现页是同一套列表结构"), "")
                    count, samples = self._list_samples(page, "ruleSearch", reuse)
                    return reuse, samples, count, "列表结构与发现页相同"
        if not hit:
            if self.shape.matches(page.final_url) and not self.shape.matches(page.url):
                return "搜索直接跳到了书页（只有一个结果时常见），认不出结果列表的结构"
            return f"搜索结果里没有出现《{_short(self.book_title, 20)}》"
        rules = self.analyze_list(page, "ruleSearch", expect_url=self.book_url, min_items=2) \
            or self.analyze_list(page, "ruleSearch", expect_url=self.book_url, min_items=1)
        if rules is None:
            return "搜到了书，但结果列表的结构认不出来"
        count, samples = self._list_samples(page, "ruleSearch", rules)
        return rules, samples, count, "结果列表"

    # -- 8. assemble + verify -------------------------------------------------------------------------
    def assemble(self) -> dict[str, Any] | None:
        if not (self.rule_info or self.rule_toc or self.rule_content or (self.pasted and (self.rule_search or self.rule_explore))):
            return None
        now_text = source_edit.format_la_time()
        missing = [STAGE_LABELS[s] for s in ("search", "explore", "toc", "content") if self.stages[s]["status"] in ("fail", "skip")]
        comment = f"由 Readori「规则生成」自动生成（{now_text}）。入口：{self.input_url}" if not self.pasted \
            else f"由 Readori「规则生成」从粘贴的页面代码生成（{now_text}），未联网验证"
        if missing:
            comment += "\n未做成：" + "、".join(missing)
        source: dict[str, Any] = {
            "bookSourceUrl": self.origin,
            "bookSourceName": page_text(self.site_name) or (urlsplit(self.origin).hostname or self.origin),
            "bookSourceGroup": "规则生成",
            "bookSourceType": self.source_type,
            "bookSourceComment": comment,
            "enabled": True,
            "enabledExplore": bool(self.explore_url),
            "enabledCookieJar": True,
            "header": self.fetcher.header,
            "searchUrl": self.search_url,
            "exploreUrl": self.explore_url,
            "ruleSearch": dict(self.rule_search),
            "ruleExplore": dict(self.rule_explore),
            "ruleBookInfo": dict(self.rule_info),
            "ruleToc": dict(self.rule_toc),
            "ruleContent": dict(self.rule_content),
            "lastUpdateTime": int(time.time() * 1000),
            "customOrder": 0,
            "weight": 0,
        }
        self.check_source(source)
        self.source = source
        return source

    def _add_verification(self, source: dict[str, Any]) -> None:
        """Only for a site that did ask for verification.  Added after the validation chain: the batch validator
        counts a source that opens a page for the user as one it cannot judge.

        The fixed script is written only when it would fire on something the user actually passed; anything it
        cannot see in the App is said in the source's note instead."""
        notes = []
        if any(wall[2] for wall in self.fetcher.walls):
            source["loginCheckJs"] = VERIFY_LOGIN_CHECK_JS
            source["header"] = VERIFY_HEADER
            notes.append(VERIFY_NOTE)
        if self._post_only():
            notes.append(VERIFY_POST_NOTE)
            self.problems.append(VERIFY_POST_NOTE)
        if self._uncovered():
            # with a loginUrl the App shows its "login" entry, so the user can sign in there first
            source["loginUrl"] = login_address(next(wall[3] for wall in self.fetcher.walls
                                                    if not wall[2] and same_site(wall[3], self.origin)))
            notes.append(VERIFY_UNCOVERED_NOTE)
            self.problems.append(VERIFY_UNCOVERED_NOTE)
        source["bookSourceComment"] = "\n".join([str(source.get("bookSourceComment") or ""), *notes])

    def _uncovered(self) -> bool:
        return not all(wall[2] for wall in self.fetcher.walls)

    def _post_only(self) -> bool:
        """Only a form post was ever stopped: the App opens its verification page with a plain GET, which the site
        lets through without asking."""
        return bool(self.fetcher.walls) and all(wall[4] == "POST" for wall in self.fetcher.walls)

    def caveats(self) -> list[str]:
        """Why a source that passed here may still not work by itself in the App."""
        return ([VERIFY_UNCOVERED_NOTE] if self._uncovered() else []) + ([VERIFY_POST_NOTE] if self._post_only() else [])

    def check_source(self, source: dict[str, Any]) -> None:
        """The last look before a source is used or handed out: the whole document must be inert."""
        found = source_violations(source)
        if found:
            raise UnsafeRule(found[0][0], found[0][1])

    def run_verify(self) -> bool:
        """Live validation with the batch validator; a failed stage switches to its next candidate.

        Every request of the chain goes through the same gate as the analysis (``Fetcher.before_hop``): same site
        only, counted, paced, stopped by the stop button.  A verification / login / rate limit answer ends the whole
        run (``SiteBlocked``); it is never answered with another attempt."""
        self.begin("verify")
        source = self.source
        if source is None or not self.rule_toc or not self.rule_content:
            self.finish("verify", "skip", "规则不完整（缺目录或正文），没有做全链路验证")
            return False
        if not self.verify:
            self.finish("verify", "skip", "按要求跳过了全链路验证")
            return False
        entry = bool(self.search_url and self.rule_search) or bool(self.explore_url and self.rule_explore)
        for attempt in range(1, MAX_VALIDATION_RUNS + 1):
            if self.fetcher.left < 4:
                self.finish("verify", "warn", "请求数接近上限，没有做完全链路验证；规则已在抓到的页面上逐条核对过")
                return False
            self.check_source(source)  # a rule swapped in after a failed attempt is looked at again
            outcome = self._validate_once(source, entry)
            self.validation = outcome
            if outcome["passed"]:
                self.finish("verify", "ok", outcome["message"], outcome["samples"])
                return True
            switched = "" if outcome["reason"] == "request budget" else self._switch(outcome["failedStage"], source)
            if not switched or attempt == MAX_VALIDATION_RUNS:
                self.finish("verify", "fail", outcome["message"], outcome["samples"])
                return False
            self.log(f"全链路验证没过（{outcome['message']}），{switched}，再验证一次", "warn")
        return False

    def watched(self, stage: str) -> Any:
        """A debug session of the engine on this site: its requests are shown, and looked at for "the site says stop"."""
        fetcher = self.fetcher
        controller = debug_engine.DebugController()

        def on_event(event: dict[str, Any]) -> None:
            # counting, pacing and the stop button are handled per hop by the gate, before a request leaves;
            # here the answers are only shown, and looked at for "the site says stop"
            kind = event.get("kind")
            if kind not in ("fetch", "fetch_error"):
                return
            fetcher.last_at = time.monotonic()  # the pause runs from the end of a request, failed ones included
            code = int(event.get("status") or 0) if kind == "fetch" else 0
            self.emit("fetch", f"  ↓ [{fetcher.count}/{fetcher.max_requests}] {code or '失败'} {event.get('url') or ''}",
                      stage=stage, url=event.get("url"), status=code, count=fetcher.count, max=fetcher.max_requests)
            if kind != "fetch":
                return
            # the session keeps the answer itself in its raw store and hands on a slim event (raw_id + data)
            data = event.get("data") or {}
            entry = trace.raw.get(event.get("raw_id"))
            body = str(getattr(entry, "body", "") or "")
            if data.get("binary") or not body:
                # an image, or an answer without text: only the status can say "stop"
                blocked = detect_block(Page(url=str(event.get("url") or ""), final_url=str(data.get("final_url") or ""),
                                            status=code, text="")) if code in (401, 403, 429) else None
            else:
                blocked = detect_block(Page(url=str(event.get("url") or ""), final_url=str(data.get("final_url") or ""),
                                            status=code, text=body))
            if blocked is not None and blocked[0] in STOP_BLOCK_CODES:
                fetcher.block(*blocked)  # nothing more is sent from here on
                controller.cancel()

        trace = debug_engine.DebugSession(on_event=on_event, controller=controller)
        return trace

    def patience(self) -> int:
        """Seconds the gate may spend waiting between requests, on top of a time limit of the engine."""
        pace = int(self.fetcher.interval * (self.fetcher.left + 2)) + 1
        if self.fetcher.verification is not None:
            pace += VERIFY_ALLOWANCE  # stop and the window being closed still end a wait at once
        return pace

    def _validate_once(self, source: dict[str, Any], entry: bool) -> dict[str, Any]:
        fetcher = self.fetcher
        refused = len(fetcher.offsite)
        trace = self.trace = self.watched("verify")
        controller, pace = trace.controller, self.patience()
        result: dict[str, Any] = {}
        stages: dict[str, Any] = {}
        detail: dict[str, Any] = {}
        passed, reason, group = False, "", ""
        try:
            if entry:
                result = debug_engine.validate_one(copy.deepcopy(source),
                                                   quick_timeout=max(10, self.timeout) + pace,
                                                   source_timeout=app_profiles.APP_REPAIR_CHECK_TIMEOUT_SECONDS + pace, trace=trace)
                stages = dict(result.get("stages") or {})
                detail = result.get("detail") or {}
                passed = bool(result.get("passed"))
                reason = str(result.get("failureReason") or "")
                group = str(result.get("failureGroupZh") or "")
            else:
                debug = debug_engine.debug_source(copy.deepcopy(source), self.book_url, None,
                                                  timeout=max(60, self.timeout * 3) + pace, controller=controller, session=trace)
                done = {str(e.get("stage")) for e in trace.events if e.get("kind") == "end"}
                stages = {"search": False, "detail": "info" in done, "toc": "toc" in done, "content": bool(debug.ok)}
                reason = "" if debug.ok else debug.message
        except debug_trace.DebugCancelled:
            pass  # why it stopped is in fetcher.halt_reason, looked at just below
        if self.cancelled() or fetcher.halt_reason == "cancel":
            raise MakerCancelled()
        if fetcher.halt_reason == "blocked":
            fetcher.raise_halt()
        if fetcher.halt_reason == "budget":
            return {"passed": False, "failedStage": "", "message": "请求数达到上限，全链路验证中途停下了", "samples": [],
                    "stages": {}, "reason": "request budget", "detail": {}}
        blocked = _engine_block(str(result.get("verdict") or ""), reason)
        if blocked is not None:
            fetcher.block(*blocked)
            raise SiteBlocked(*blocked)
        samples = []
        books = [str(e.get("value") or "") for e in trace.events if e.get("kind") == "item" and e.get("stage") in ("search", "explore")]
        if detail.get("detailBookName"):
            samples.append(f"书：《{detail.get('detailBookName')}》" + (f" {detail.get('detailBookAuthor')}" if detail.get("detailBookAuthor") else ""))
        elif books:
            samples.append("书：" + _short(books[0], 60))
        if detail.get("tocFirstPageItemCount") or detail.get("tocUniqueChapterCount"):
            samples.append(f"目录：第一页 {detail.get('tocFirstPageItemCount') or detail.get('tocUniqueChapterCount')} 章"
                           f"（验证时走了 {detail.get('tocPagesWalked') or 1} 页），首章「{_short(detail.get('firstChapterTitle'), 30)}」")
        if detail.get("contentPreviewChars"):
            samples.append(f"正文：{detail.get('contentPreviewChars')} 字（{detail.get('contentPages') or 1} 页）")
        if passed:
            via = "搜索" if stages.get("search") and self.search_url else "发现"
            return {"passed": True, "failedStage": "", "message": f"{via} → 详情 → 目录 → 正文 在真实网站上全部跑通（{app_profiles.APP_RULES_TEXT}）",
                    "samples": samples, "stages": stages, "reason": "", "detail": _slim_detail(detail)}
        failed = "search"
        if result.get("verdict") == "readable":
            failed = "explore"
        elif not entry:
            failed = "info" if not stages.get("detail") else ("toc" if not stages.get("toc") else ("content" if not stages.get("content") else ""))
        elif stages.get("search") or "explore" in reason:
            failed = "info" if not stages.get("detail") else ("toc" if not stages.get("toc") else "content")
        label = {"search": "搜索 / 发现", "explore": "发现", "info": "详情", "toc": "目录", "content": "正文", "": ""}[failed]
        if not entry and not failed:
            message = "详情 → 目录 → 正文 在真实网站上跑通了，但没有搜索和发现入口，App 里找不到书"
        else:
            message = f"{label}这一步在真实验证里没跑通" + (f"（{group or reason}）" if (group or reason) else "")
            if failed == "explore":
                message += "，搜索到正文都正常"
        if len(fetcher.offsite) > refused:
            away = "、".join(dict.fromkeys(origin_of(url) for url in fetcher.offsite[refused:]))
            message += f"；有链接指向别的网站（{_short(away, 80)}），工具没有访问"
        return {"passed": False, "failedStage": failed, "message": message, "samples": samples, "stages": stages,
                "reason": reason, "detail": _slim_detail(detail)}

    def _switch(self, stage: str, source: dict[str, Any]) -> str:
        """Move ``stage`` to its next candidate; returns what was changed (empty = nothing left to try)."""
        if stage in ("toc", "content") and self.alternatives[stage]:
            path, cand = self.alternatives[stage].pop(0)
            group, _, name = path.partition(".")
            source[group][name] = cand.rule
            self.note(path, Cand(cand.rule, CONF_LOW, cand.basis + "（首选规则没过真实验证后换上的）"), "")
            return f"换用另一条{STAGE_LABELS[stage]}规则"
        if stage == "search" and self.search_url and self.explore_url and self.rule_explore:
            source["searchUrl"] = ""
            source["ruleSearch"] = {}
            self.search_url, self.rule_search = "", {}
            self.rules = [r for r in self.rules if not r["field"].startswith(("searchUrl", "ruleSearch"))]
            self.stages["search"].update(status="fail", message="离线核对通过，但真实验证里搜索没跑通，已去掉搜索，只保留发现")
            self.problems.append("搜索没做成：真实验证里没跑通，已去掉搜索规则")
            return "去掉搜索、只用发现"
        return ""

    # -- run ------------------------------------------------------------------------------------------
    def run(self) -> dict[str, Any]:
        status, message, passed, block_code = "failed", "", False, ""
        try:
            # everything below, the engine's own requests included, goes through the fetcher's per-hop gate
            with net_guard.request_gate_scope(self.fetcher):
                try:
                    self.open_site()
                    self.find_book()
                    self.analyze_info()
                    self.analyze_toc()
                    self.analyze_content()
                    self.analyze_explore()
                    self.analyze_search()
                except BudgetExceeded:
                    self.problems.append(f"请求数达到上限（{self.fetcher.max_requests} 次），后面的步骤没有做")
                self.assemble()
                try:
                    passed = self.run_verify()
                except BudgetExceeded:
                    self.finish("verify", "warn", "请求数达到上限，没有做完全链路验证")
                if self.source is not None:
                    if self.fetcher.verified:
                        self._add_verification(self.source)
                    self.check_source(self.source)
        except MakerCancelled:
            status, message = "cancelled", "已停止"
        except debug_trace.DebugCancelled:
            # a stop raised in the network layer that no step turned into its own exception
            status, message = "cancelled", "已停止"
            if self.fetcher.halt_reason == "blocked" and self.fetcher.halt_block is not None:
                status, (block_code, message) = "blocked", self.fetcher.halt_block
                self.problems.append(message)
            elif self.fetcher.halt_reason == "budget":
                status, message = "failed", f"请求数达到上限（{self.fetcher.max_requests} 次），没有做完"
                self.problems.append(message)
        except SiteBlocked as exc:
            status, message, block_code = "blocked", exc.message, exc.code
            self.problems.append(exc.message)
            self.emit("stage", f"✗ {exc.message}", stage="site", status="fail", label=STAGE_LABELS["site"], message=exc.message, samples=[])
        except UnsafeRule as exc:
            # a page planted something executable and it got as far as a finished rule: nothing is handed out
            status = "failed"
            self.tainted = True
            message = (f"没有输出书源：生成的规则里出现了会被当成脚本执行的内容（{FIELD_LABELS.get(exc.path.rpartition('.')[2], exc.path)}：{exc.reason}）。"
                       "这通常说明网页内容有问题，请不要使用这个网站的书源")
            self.problems.append(message)
            self.source = None
            self.emit("stage", f"✗ {message}", stage="verify", status="fail", label=STAGE_LABELS["verify"], message=message, samples=[])
        else:
            usable = bool(self.source and self.rule_toc and self.rule_content)
            if passed and self.caveats():
                status = "partial"  # it works here, but the App may not get past the wall by itself
                message = "书源已生成，全链路验证通过；但" + "；".join(self.caveats())
            elif passed:
                status = "pass"
                missing = [STAGE_LABELS[s] for s in ("search", "explore") if self.stages[s]["status"] != "ok"]
                message = "书源已生成，全链路验证通过" + ("；" + "、".join(missing) + "没做成" if missing else "")
            elif usable:
                status = "partial"
                message = "书源已生成，但没有通过全链路验证，导入前请先看下面的问题"
            else:
                status = "failed"
                message = "没能生成可用的书源：" + ("；".join(self.problems[:2]) or "页面结构没有认出来")
        if status in ("cancelled", "blocked"):
            self.source = None  # a run that was stopped hands out nothing
        return self.outcome(status, message, passed=passed, block_code=block_code)

    def outcome(self, status: str, message: str, *, passed: bool = False, block_code: str = "") -> dict[str, Any]:
        if self.fetcher.oversize:
            self.problems.append(f"有 {len(set(self.fetcher.oversize))} 个页面超过 {MAX_PAGE_BYTES // (1024 * 1024)} MB，没有读完")
        return {
            "ok": status == "pass",
            "status": status,
            "usable": status in ("pass", "partial") and self.source is not None,
            "blockCode": block_code,
            "caveats": self.caveats() if passed else [],
            "message": message,
            "url": self.input_url,
            "appVersion": app_profiles.APP_VERSION,
            "site": {"name": self.site_name, "origin": self.origin, "charset": self.charset,
                     "type": {0: "文字", 2: "图片"}.get(self.source_type, "文字"), "inputKind": self.input_kind},
            "source": self.source,
            "stages": [dict(self.stages[stage]) for stage in REPORT_STAGES],
            "rules": list(self.rules),
            "problems": list(dict.fromkeys(self.problems)),
            "requests": self.fetcher.count,
            "maxRequests": self.fetcher.max_requests,
            "elapsedMs": int((time.perf_counter() - self.started) * 1000),
            "validation": self.validation,
        }


_ENGINE_BLOCK_REASONS = (
    ("rate limited", "rate_limited", "网站提示访问过于频繁，请过一段时间再试"),
    ("access temporarily blocked", "rate_limited", "网站暂时拦住了访问，请过一段时间再试"),
    ("challenge", "challenge", "网站开启了人机验证，工具不会绕过它"),
    ("verification required", "captcha", "网站要求完成验证，工具不会绕过它"),
    ("login required", "login", "网站要求先登录才能访问，工具不处理登录"),
    ("forbidden", "forbidden", "网站拒绝访问，可能需要登录或限制了访问来源"),
)


def _engine_block(verdict: str, reason: str) -> tuple[str, str] | None:
    """``(code, message)`` when the validation chain itself concluded that the site asks for verification / login or
    limits the visitor (its own page checks see more than ``detect_block``)."""
    lowered = (reason or "").lower()
    for needle, code, message in _ENGINE_BLOCK_REASONS:
        if needle in lowered:
            return code, message
    if verdict == "needsInteraction":
        return "captcha", "网站要求登录或完成验证后才能继续，工具不会代为操作"
    return None


def _looks_json_rule(rule: str) -> bool:
    return rule.strip().startswith("$")


def _slim_detail(detail: dict[str, Any]) -> dict[str, Any]:
    keys = ("detailBookName", "detailBookAuthor", "sampleBookUrl", "detailTocUrl", "tocFirstPageItemCount", "tocUniqueChapterCount",
            "tocPagesWalked", "firstChapterTitle", "contentPreviewChars", "contentPages", "failureReason", "error")
    return {key: detail.get(key) for key in keys if detail.get(key) not in (None, "")}


def make_source(url: str, *, on_event: Callable[[dict[str, Any]], None] | None = None,
                cancelled: Callable[[], bool] | None = None, max_requests: int = DEFAULT_MAX_REQUESTS,
                interval: float = DEFAULT_INTERVAL, timeout: int = DEFAULT_TIMEOUT, keyword: str = "", name: str = "",
                verify: bool = True, verification: Any = None) -> dict[str, Any]:
    """Build a book source for the site behind ``url``.  Raises ``ValueError`` only for an unusable URL; every site
    problem is reported in the returned dict (``status``: pass | partial | failed | blocked | cancelled)."""
    maker = Maker(url, on_event=on_event, cancelled=cancelled, max_requests=max_requests, interval=interval,
                  timeout=timeout, keyword=keyword, name=name, verify=verify, verification=verification)
    return maker.run()


STATUS_ZH = {"pass": "成功", "partial": "部分完成", "failed": "没做成", "blocked": "无法生成", "cancelled": "已停止", "unverified": "未联网验证"}


def render_report(result: dict[str, Any]) -> str:
    """The human readable summary both front ends show (plain text, Chinese)."""
    site = result.get("site") or {}
    lines = [f"结果：{STATUS_ZH.get(str(result.get('status')), result.get('status'))} —— {result.get('message')}",
             f"网站：{site.get('name') or ''}  {site.get('origin') or ''}  编码 {site.get('charset') or ''}  类型 {site.get('type') or ''}",
             f"用了 {result.get('requests')} / {result.get('maxRequests')} 次请求，{(result.get('elapsedMs') or 0) / 1000:.1f} 秒",
             "", "各阶段："]
    for stage in result.get("stages") or []:
        lines.append(f"  {STATUS_MARK.get(stage['status'], '·')} {stage['label']}：{stage['message']}")
        lines.extend(f"      {sample}" for sample in stage.get("samples") or [])
    rules = result.get("rules") or []
    if rules:
        lines += ["", "每条规则的把握（高 = 来自元数据 / 固定 id；中 = 按 class 或文字；低 = 按位置，网站改版容易失效）："]
        for rule in rules:
            lines.append(f"  [{rule['confidence']}] {rule['label']}：{_short(rule['rule'], 90)}")
            lines.append(f"        依据：{rule['basis']}" + (f"；样例：{rule['sample']}" if rule.get("sample") else ""))
    problems = result.get("problems") or []
    if problems:
        lines += ["", "需要注意："] + [f"  · {problem}" for problem in problems]
    return "\n".join(lines)


def dumps_source(result: dict[str, Any]) -> str:
    """The generated source as an importable JSON array (empty string when nothing was generated).

    The document is scanned once more on the way out (``source_violations``): a source with anything the engine would
    run that this tool did not write itself is never serialised, whoever built the ``result``."""
    source = result.get("source")
    usable = result.get("usable", result.get("status") in ("pass", "partial"))
    if not isinstance(source, dict) or not usable or source_violations(source):
        return ""
    return source_edit.dumps_sources([source])
