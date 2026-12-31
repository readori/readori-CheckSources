"""Readori App 的判定规则里与引擎无关的部分：版本号、时限、结论、字段解码和 CryptoJS。

验证器要回答的问题是「这条书源在 App 里能不能用」，所以只有一套规则：当前的 App（R334）。
App 换版本时，先对照 App 的改动更新规则和 tests/test_app_parity.py，再改下面的 `APP_VERSION`，别处不用改。

本模块只有纯函数和常量，不联网、不读文件；`cryptography` 只在原生桥里按需导入。
`APP_CRYPTOJS_BUILTIN` 由提取脚本从 `Readori/Core/Engine/JSEngineCryptoJS.swift` 的 `builtinSource` 原样生成，不能手改。
"""
from __future__ import annotations

import base64
import contextvars
import copy
import hashlib
import hmac
import html as html_module
import json
import re
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit, urlunsplit

from lxml import etree, html as lxml_html

APP_VERSION = "1.1.7"  # 当前 App 的版本号，全部界面、报告和提示都从这里取
APP_RULES_TEXT = f"按最新版 App（{APP_VERSION}）判定"
APP_VERSION_OPTION_NOTICE = f"--app-version 已取消，统一{APP_RULES_TEXT}，这个参数不起作用。"

# R143 S3：App 的 searchValidationTier / healthStatus 只认含「完整验证通过」的标签。
VALIDATED_PASS_TAG = "✅ 完整验证通过（书籍+详情+目录+正文）"
# R339 (BookSource.readableDiscoveryFailedTag): the search book can be read to its text, only the discovery is broken. Not a failure.
READABLE_TAG = "⚠️ 可以阅读，发现失效"
DISCOVERY_FAILURE_GROUPS = ("发现失效", "发现目录失效", "发现正文失效")
READABLE_ZH = "可以阅读，发现失效"
SLOW_SITE_HINT = "可能只是网站慢，建议单独再验证"

# R334：电脑端给不出与 App 相同结论的原因（写进 detail["appOnlyReasons"]，结论为「需在 App 确认」，不计入通过）。
APP_ONLY_WEBVIEW = "webView"  # 规则走 WebView 渲染 / webJs：电脑只拿得到未渲染的源码
APP_ONLY_TLS_CHAIN = "tlsChain"  # 服务器没有给全证书链：iOS 会自动补全中间证书，电脑端不会
APP_ONLY_BLOCKED = "blocked"  # 网站拒绝或要求验证（403 / 429 / 人机验证页）：对电脑和对手机的答复可能不同
APP_ONLY_BLANK_RULE = "blankRule"  # 有入口但没写书籍列表规则：App 会按常见结构猜，电脑端不猜
APP_ONLY_LARGE_PAGE = "largePage"  # 网页超过 APP_CHECK_RESPONSE_LIMIT：App 校验时放弃（网站失效），阅读时没有这个限制
APP_ONLY_LONG_HTML = "longHtml"  # HTML 超过 APP_CHECK_MARKUP_INPUT_LIMIT：App 校验时规则只看前一段，阅读时看全文
APP_ONLY_LONG_REGEX = "longRegex"  # 正则的输入（或正则本身）超过 App 校验的上限：只看前一段，或整条跳过
APP_ONLY_REGEX_SYNTAX = "regexSyntax"  # 正则用了 iPhone 认得、电脑端没有对应写法的语法（icu_regex.NotJudged）
APP_ONLY_LATE_RECHECK = "lateRecheck"  # 超时后第二次检查才通过，而 App 的超时复查排不到它（APP_RECHECK_MAX_SOURCES / APP_RECHECK_BUDGET_SECONDS）
APP_ONLY_NO_ENTRY = "noEntry"  # 没有搜索也没有发现入口：App 没有可查的步骤，记为通过，但实际搜不到书
APP_ONLY_REASON_ZH: dict[str, str] = {
    APP_ONLY_WEBVIEW: "规则要用网页渲染，电脑端拿不到渲染后的页面",
    APP_ONLY_TLS_CHAIN: "网站没有给全证书链，iPhone 会自动补全，电脑端不会",
    APP_ONLY_BLANK_RULE: "没有写书籍列表规则，App 会按常见网页结构去猜，电脑端不猜",
    APP_ONLY_BLOCKED: "网站拒绝了电脑端的访问或要求验证，手机上的结果可能不同",
    APP_ONLY_LARGE_PAGE: "网页超过 2 MB，App 校验会报网站失效，阅读不受影响",
    APP_ONLY_LONG_HTML: "网页超过 512K 字符，App 校验时规则只看前面这一段，结果可能不同，阅读不受影响",
    APP_ONLY_LONG_REGEX: "正则要处理的内容太长，App 校验时只看前 96K 字符（复杂的正则超过 12K 就跳过），结果可能不同，阅读不受影响",
    APP_ONLY_REGEX_SYNTAX: "规则里有一条正则用了电脑端没有的写法，电脑无法判断",
    APP_ONLY_LATE_RECHECK: "第一次检查超时，复查才通过；一批里超时的太多，App 只复查前 60 个、共 180 秒，可能仍显示超时，在 App 里单独校验它可以通过",
    APP_ONLY_NO_ENTRY: "没有搜索和发现入口，App 不会报错，但也搜不到、逛不了书",
}
NEEDS_APP_CHECK_REASON = "needs app check"

APP_IMPORT_REJECTED_REASON = "app import rejects source"

GSON_MAX_DEPTH = 64  # BookSource.swift LegadoGsonJSONText.maxDepth


# R334：App 校验的单源时限（BookSourceValidator.swift runBatches / bulkTimeoutCeilingSeconds / rateLimitedTimeoutSeconds）。
# 设置里默认的 180 秒只是上限：实际是 20 秒，一次 100 个以上 15 秒；单独校验一个也是 20 秒。
# 一次校验两个以上时，超时的会在低并发下再查一次，时限 45 秒。
APP_USER_TIMEOUT_SECONDS = 180
APP_TIMEOUT_SECONDS = 20
APP_TIMEOUT_LARGE_SECONDS = 15
APP_LARGE_COUNT = 100
APP_RECHECK_TIMEOUT_SECONDS = 45
APP_RECHECK_CONCURRENCY = 2
APP_RECHECK_MINIMUM_SOURCES = 2
APP_RECHECK_MAX_SOURCES = 60  # timeoutRecheckMaxCount
APP_RECHECK_BUDGET_SECONDS = 180  # timeoutRecheckBudgetSeconds：之后不再开始新的复查
APP_REPAIR_CHECK_TIMEOUT_SECONDS = 30  # SourceRepairCoordinator：改好的规则再校验一次
_APP_STAGES = 5  # 搜索 / 发现 / 详情 / 目录 / 正文


# R334：App 校验时同一个网站同时最多 2 个书源（BookSourceValidator.swift maxPerHostConcurrency）；电脑端超时复查时只留 1 个。
APP_PER_HOST_CONCURRENCY = 2
RECHECK_PER_HOST_CONCURRENCY = 1


def app_source_timeout_seconds(source_count: int) -> int:
    """The whole-chain time limit the App gives one source in a check of `source_count` sources."""
    return APP_TIMEOUT_LARGE_SECONDS if source_count >= APP_LARGE_COUNT else APP_TIMEOUT_SECONDS


def rate_limited_timeout_seconds(base: float, concurrent_rate: Any) -> float:
    """More time for a source that must wait between its own requests (`concurrentRate` = plain milliseconds)."""
    text = str(concurrent_rate or "").strip()
    if base <= 0 or not re.fullmatch(r"\+?[0-9]+", text, re.ASCII):
        return base  # "20/60000" (so many per window) gets no extra time in the App
    return max(base, min(base + (_APP_STAGES - 1) * int(text) / 1000, APP_USER_TIMEOUT_SECONDS, 60))


def group_timeout_seconds(base: float, candidates: list[dict[str, Any]] | None) -> float:
    """The limit of one group: the App checks every variant of a source on its own, the validator one after the other."""
    return sum(rate_limited_timeout_seconds(base, source.get("concurrentRate")) for source in candidates or []) or base


# R338，NetworkManager.defaultUserAgent（与 Legado 的默认值相同）：网页请求、脚本请求和 `source.getHeaderMap()` 都用它，书源自己写了就用书源的；
# 书源把 User-Agent 写成 "null" 时不发这个请求头（net_guard.GuardedSession）。
APP_DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
# BookSourceWebUserAgent.systemValue：`java.getWebViewUA()` / `java.getUserAgent()` 返回 iPhone 系统网页自己的标识，只有书源的脚本主动取用时才会发出去。
APP_WEB_VIEW_USER_AGENT = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"

APP_CHECK_RESPONSE_LIMIT = 2 * 1024 * 1024  # BookSourceValidationResourceBudget.maximumTextResponseBytes：只在 App 校验时限制，阅读不受影响
# maximumRegexInputUTF16Length：App 校验时正则只看前 96K 个字符（按 UTF-16 计，下同）。超过时记在 detail["largestRegexInputChars"]，
# 本来能通过的改为「需在 App 确认」（APP_ONLY_LONG_REGEX）。
APP_CHECK_REGEX_INPUT_LIMIT = 96 * 1024
APP_CHECK_RISKY_REGEX_INPUT_LIMIT = 12 * 1024  # maximumHighRiskRegexInputUTF16Length：取内容的正则属于 is_risky_regex 时，超过就没有结果
APP_CHECK_REGEX_PATTERN_LIMIT = 4096  # maximumRegexPatternUTF16Length：正则本身更长时，App 校验整条跳过
# maximumMarkupRuleInputUTF16Length（R337）：App 校验时其它规则只看 HTML 的前 512K 个字符，超过时记在 detail["largestHtmlInputChars"]，
# 本来能通过的改为「需在 App 确认」（APP_ONLY_LONG_HTML）。
# JSON 的上限与响应相同（maximumJSONRuleInputUTF16Length = 2 MB），已由 APP_CHECK_RESPONSE_LIMIT 管住。
APP_CHECK_MARKUP_INPUT_LIMIT = 512 * 1024
# RuleContext：规则 `@put` 写进书籍变量的上限（UTF-16）。超过时旧值作废，新值只在当前这一步里有效。
APP_PUT_VALUE_LIMIT = 10_000  # 单个值必须小于它
APP_PUT_TOTAL_LIMIT = 65_536  # 全部键和值合计不超过它


def utf16_length(text: str) -> int:
    """`String.utf16.count`: a character outside the BMP counts twice."""
    return len(text) + (0 if text.isascii() else sum(1 for char in text if char > "\uffff"))


def longer_than(text: str, limit: int) -> bool:
    """`utf16_length(text) > limit` without counting when the answer is clear."""
    return len(text) > limit or (len(text) * 2 > limit and utf16_length(text) > limit)


# ---------------------------------------------------------------------------
# R337：请求地址（BookSourceEngine.strippingDanglingBraceSuffix / hasGluedHosts / hasEmptyBracesInPath）
# ---------------------------------------------------------------------------

def join_url(base: str, url: str) -> str:
    """`urljoin` that keeps empty path segments, like the App's `URL(string:relativeTo:)`: next to `https://proxy/https://site/b/1.html`,
    `2.html` is `https://proxy/https://site/b/2.html` (`urljoin` makes `https:/site` of it)."""
    joined = urljoin(base, url)
    if not base or not url or not joined.lower().startswith(("http://", "https://")):
        return joined
    page, target = urlsplit(base), urlsplit(url)
    if target.scheme or target.netloc or not target.path or "//" not in (target.path if target.path.startswith("/") else page.path + target.path):
        return joined
    path = target.path if target.path.startswith("/") else (page.path.rpartition("/")[0] or "") + "/" + target.path
    kept: list[str] = []
    segments = path.split("/")[1:]
    for segment in segments:
        if segment == "..":
            kept = kept[:-1]
        elif segment != ".":
            kept.append(segment)
    if segments[-1] in (".", ".."):
        kept.append("")
    return urlunsplit((page.scheme, page.netloc, "/" + "/".join(kept), target.query, target.fragment))


def is_risky_regex(pattern: str) -> bool:
    """BulkValidationRegexBudget.isHighRisk: a back reference, a repeated group that repeats or branches inside, or two `.*`."""
    escaped = in_class = after_risky_group = False
    groups: list[bool] = []  # per open group: does it repeat something or branch
    previous = ""
    wildcards = 0
    for char in pattern:
        if escaped:
            if char.isnumeric():
                return True
            escaped = after_risky_group = False
            previous = char
        elif char == "\\":
            escaped = True
        elif in_class:
            in_class = char != "]"
        elif char in "*+{":
            if after_risky_group:
                return True
            if previous == ".":
                wildcards += 1
                if wildcards > 1:
                    return True
            if groups:
                groups[-1] = True
            previous = char
        elif char == ")":
            after_risky_group = groups.pop() if groups else False
            previous = char
        elif char == "|" and groups:
            groups[-1] = True
            after_risky_group = False
            previous = char
        elif not char.isspace():
            in_class = char == "["
            if char == "(":
                groups.append(False)
            after_risky_group = False
            previous = char
    return False


def strip_dangling_brace_suffix(raw: str) -> str:
    """Cut what a template left at the end of an address: `{`, `,{`, and a `}` that nothing opens. A pair is part of a parameter
    (`?data=%7B"a":1%7D`) and stays. Plain and percent-encoded braces count together, whatever their case."""
    text = raw.strip()
    unopened = len(re.findall(r"\}|%7d", text, re.I)) - len(re.findall(r"\{|%7b", text, re.I))
    while True:
        tail = text[-3:].lower()
        if tail == ",{}":
            drop = 3
        elif tail == ", {":
            drop, unopened = 3, unopened + 1
        elif tail.endswith(",{"):
            drop, unopened = 2, unopened + 1
        elif tail.endswith("{"):
            drop, unopened = 1, unopened + 1
        elif tail == "%7b":
            drop, unopened = 3, unopened + 1
        elif unopened > 0 and (tail.endswith("}") or tail == "%7d"):
            drop, unopened = 1 if tail.endswith("}") else 3, unopened - 1
        else:
            return text
        text = text[:-drop].rstrip()


def has_glued_hosts(url: str) -> bool:
    """`https://a.comhttps://b/…`: two addresses with nothing between them, so the outer host is not a host."""
    _scheme, mark, rest = url.lower().partition("://")
    return bool(mark) and re.split(r"[/?#]", rest, maxsplit=1)[0].endswith(("http:", "https:"))


def has_nested_scheme(url: str) -> bool:
    """Another `http(s)://` anywhere after the first one. Only a link the App guessed is refused for that."""
    lower = url.lower()
    if not lower.startswith(("http://", "https://")):
        return False
    rest = lower.partition("://")[2]
    return "http://" in rest or "https://" in rest


def has_empty_braces_in_path(decoded_url: str) -> bool:
    """`{}` in the path is a placeholder nobody filled in; in the query it is an empty JSON parameter."""
    return "{}" in decoded_url.partition("?")[0]


# ---------------------------------------------------------------------------
# R337：JS 段里的 `{{规则}}` / `@get:{变量}`（RuleEvaluator.expandScriptRuleTemplates）
# ---------------------------------------------------------------------------

_SCRIPT_REGEX_KEYWORDS = frozenset(
    ("return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "else", "do", "instanceof", "yield", "await")
)
_SCRIPT_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_NEWLINES = "\n\r\x0b\x0c\x85\u2028\u2029"


def script_may_contain_templates(script: str) -> bool:
    return "{{@" in script or "{{//" in script or "@get:{" in script.lower()


def _script_template_at(text: str, start: int) -> tuple[str, str, int] | None:
    """The placeholder at `start`: ("rule" | "variable", its content, the position after it)."""
    if text[start] == "@":
        if text[start:start + 6].lower() != "@get:{":
            return None
        close = text.find("}", start + 6)
        name = text[start + 6:close] if close > start + 6 else ""
        return ("variable", name, close + 1) if name and not any(char in _NEWLINES for char in name) else None
    if not text.startswith("{{", start):
        return None
    inner_start = start + 2
    is_xpath = text.startswith("//", inner_start)
    if not is_xpath and not text.startswith("@", inner_start):
        return None
    if is_xpath and text[inner_start + 2:inner_start + 3].isspace():
        return None  # `{{// a comment` is a code block
    close = text.find("}}", inner_start)
    inner = text[inner_start:close] if close > 0 else ""
    if len(inner) <= (2 if is_xpath else 1) or any(char in _NEWLINES for char in inner) or inner.lower().startswith("@get:{"):
        return None
    return "rule", inner, close + 2


def replace_script_templates(script: str, replace: Callable[[str, str, bool], str]) -> str:
    """Every `{{@rule}}` / `{{//xpath}}` / `@get:{name}` of a script, replaced by `replace(kind, content, inside_a_literal)`.

    Comments and regex literals are left alone, and so is everything after a `##` in the code (the replacement tail)."""
    if not script_may_contain_templates(script):
        return script
    count = len(script)
    output: list[str] = []
    copied = index = 0
    template_depth: list[int] = []
    previous = ""  # the last character that is not white space, and the word it ends
    word = ""
    after_space = False

    def is_word(char: str) -> bool:
        return char.isalnum() or char in "_$"

    def consume(inside_literal: bool) -> bool:
        nonlocal copied, index
        if script[index] not in "@{":
            return False
        found = _script_template_at(script, index)
        if found is None:
            return False
        kind, content, end = found
        output.append(script[copied:index])
        output.append(replace(kind, content, inside_literal))
        copied = index = end
        return True

    def skip_literal(quote: str) -> None:
        """A quoted string or the text of a template literal, up to its end (or up to `${`)."""
        nonlocal index
        while index < count:
            char = script[index]
            if char == "\\":
                index += 2
            elif char == quote:
                index += 1
                return
            elif quote != "`" and char in _NEWLINES:
                return
            elif quote == "`" and script.startswith("${", index):
                index += 2
                template_depth.append(0)
                return
            elif not consume(True):
                index += 1

    while index < count:
        char = script[index]
        was_space, after_space = after_space, False
        if not template_depth and script.startswith("##", index):
            break
        if consume(False):
            previous, word = ")", ""
        elif char in "'\"`":
            index += 1
            skip_literal(char)
            previous, word = char, ""
        elif script.startswith("//", index):
            while index < count and script[index] not in _NEWLINES:
                index += 1
        elif script.startswith("/*", index):
            end = script.find("*/", index + 2)
            index = count if end < 0 else end + 2
        elif char == "/":
            regex_allowed = word in _SCRIPT_REGEX_KEYWORDS if previous and is_word(previous) else previous not in (")", "]", "}")
            index += 1
            inside_class = False
            while regex_allowed and index < count:
                item = script[index]
                if item == "\\":
                    index += 2
                    continue
                if item in _NEWLINES:
                    break
                index += 1
                if item == "/" and not inside_class:
                    break
                inside_class = item == "[" or (inside_class and item != "]")
            previous, word = "/", "x" if regex_allowed else ""
        elif char == "}" and template_depth and template_depth[-1] == 0:
            template_depth.pop()
            index += 1
            skip_literal("`")
            previous, word = "`", ""
        elif char.isspace():
            after_space = True
            index += 1
        else:
            if template_depth and char in "{}":
                template_depth[-1] += 1 if char == "{" else -1
            if not is_word(char):
                word = ""
            elif not was_space and previous and is_word(previous) and word:
                word += char
            else:
                word = char
            previous = char
            index += 1
    if not copied:
        return script
    output.append(script[copied:])
    return "".join(output)


def escaped_for_script_literal(value: str) -> str:
    """Text for the inside of a JS string: everything but letters and digits as `\\uXXXX`, so no value can end the literal."""
    output: list[str] = []
    for char in value:
        if (char.isalnum() if char.isascii() else char.isalpha()):
            output.append(char)
        else:
            units = char.encode("utf-16-be", "surrogatepass")
            output.extend(f"\\u{units[at]:02x}{units[at + 1]:02x}" for at in range(0, len(units), 2))
    return "".join(output)


def script_value_expression(value: str) -> str:
    """A value in a place where the script has code: always data, whatever the page says."""
    text = value.strip()
    if text in ("true", "false", "null"):
        return text
    if _SCRIPT_NUMBER.fullmatch(text):
        return f"({text})" if text.startswith("-") else text
    if (text[:1], text[-1:]) in (("{", "}"), ("[", "]")):
        try:
            json.loads(text, parse_constant=lambda _name: 1 / 0)
        except (ValueError, ZeroDivisionError, RecursionError):
            pass
        else:
            return f'JSON.parse("{escaped_for_script_literal(text)}")'
    return f'"{escaped_for_script_literal(value)}"'


def rule_starts_with_javascript(rule: Any) -> bool:
    """BookSourceEngine.ruleStartsWithJavaScript: such a rule gets a `callback(…)` body as it is."""
    text = str(rule or "").strip()
    if text[:1] in ("-", "+"):
        text = text[1:].strip()
    return text[:4].lower() in ("<js>", "@js:")


# ---------------------------------------------------------------------------
# R337：已下架的样本书、接口的升级提示（SourceRepairPageAnalysis / BookSourceValidator）
# ---------------------------------------------------------------------------

REPLACED_SAMPLE_NOTE = "第 1 本已下架，改用第 2 本"
RETIRED_CLIENT_NOTICE = "接口提示版本过低、已停用，不是章节内容"
_SHORT_PAGE = 200
_PAGE_PREFIX = 120_000
_REMOVED_BOOK_MARKERS = (
    "已下架", "已被下架", "已经下架", "已經下架", "小说不存在", "小說不存在", "书籍不存在", "書籍不存在", "作品不存在",
    "图书不存在", "圖書不存在", "该书不存在", "該書不存在", "此书不存在", "此書不存在", "本书不存在", "本書不存在",
)
_MISSING_PAGE_MARKERS = (
    "页面不存在", "頁面不存在", "网页不存在", "網頁不存在", "页面未找到", "頁面未找到", "找不到页面", "找不到頁面",
    "404 not found", "page not found",
)
_ERROR_HEADLINE_MARKERS = ("出错", "出錯", "错误", "錯誤", "抱歉", "对不起", "對不起", "404", "page not found")
_PARKED_MARKERS = (
    "域名出售", "域名转让", "域名轉讓", "域名交易", "此域名可出售", "本域名出售", "域名停放", "域名已过期", "域名已過期",
    "this domain is for sale", "buy this domain", "domain is for sale", "domain for sale", "正在出售中", "purchase this domain",
    "domain is available for purchase", "domain has expired", "parked domain", "domain parking", "domain may be for sale")
_VERIFICATION_MARKERS = (
    "cf-chl", "cf_chl", "challenge-platform", "just a moment", "checking your browser", "cf-browser-verification",
    "attention required", "ddos-guard", "captcha", "geetest", "turnstile", "verify you are human", "are you a robot", "access denied",
    "人机验证", "人機驗證", "安全验证", "安全驗證", "滑动验证", "滑動驗證", "请完成验证", "請完成驗證", "验证码", "驗證碼", "安全检查", "安全檢查")
_RATE_LIMIT_MARKERS = (
    "访问过于频繁", "請求過於頻繁", "请求过于频繁", "操作过于频繁", "搜索间隔", "搜索时间间隔", "秒内只能", "系统限制的搜索",
    "too many requests", "rate limit")
_LOGIN_DEMANDS = (
    "请先登录", "请登录后", "登录后才能", "登录后阅读", "需要登录", "請先登入", "請先登錄", "請登入後",
    "please log in", "please sign in", "login required")
_LOGIN_MARKERS = (*_LOGIN_DEMANDS, "您还没有登录", "尚未登录", "尚未登入")  # these three may be no more than the head of a page for guests
_PAID_MARKERS = (
    "vip章节", "vip章節", "订阅本章", "訂閱本章", "付费章节", "付費章節", "购买本章", "購買本章", "请先购买", "請先購買",
    "需要订阅", "需要訂閱", "余额不足", "餘額不足", "purchase this chapter", "subscribe to read")
# The kinds of short page that say nothing about the book, and where their words are looked for.
_OTHER_PAGE_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("source", _PARKED_MARKERS), ("source", _VERIFICATION_MARKERS), ("notice", _RATE_LIMIT_MARKERS), ("text", (*_LOGIN_MARKERS, *_PAID_MARKERS)))
_ALERT = re.compile(r"""\balert\s*\(\s*(?:"([^"\r\n]{1,200})"|'([^'\r\n]{1,200})')""", re.I)
_LANDER = re.compile(r"""location(?:\.href)?\s*(?:=|\.replace\(|\.assign\()\s*["']/lander(?:[/?"'])""", re.I)
_INVISIBLE_TAG = re.compile(r"<(script|style|noscript|template)(?![\w-])", re.I | re.ASCII)


def page_visible_text(html: str) -> str:
    """The text a reader sees in the first part of a page. An unclosed script or comment hides everything after it."""
    text = html[:_PAGE_PREFIX]
    lower = text.lower() if len(text.lower()) == len(text) else text
    output: list[str] = []
    index = 0
    while index < len(text):
        start = text.find("<", index)
        if start < 0:
            output.append(text[index:])
            break
        output.append(text[index:start])
        hidden = _INVISIBLE_TAG.match(text, start)
        if text.startswith("<!--", start):
            close = text.find("-->", start + 4)
            end = close + 2 if close >= 0 else -1
        elif hidden:
            close = lower.find("</" + hidden.group(1).lower(), hidden.end())
            end = text.find(">", close) if close >= 0 else -1
        else:
            end = text.find(">", start)
            if end < 0 or end - start > 4_000:
                output.append("<")
                index = start + 1
                continue
        if end < 0:
            break
        output.append(" ")
        index = end + 1
    return " ".join("".join(output).replace("&nbsp;", " ").replace("&amp;", "&").split())


def _notice_text(visible: str, body: str) -> str:
    """What the page tells the reader: its text and, on a nearly empty page, what a script pops up with `alert("…")`. Nothing is run."""
    alert = _ALERT.search(body[:4_000]) if len(visible) < _SHORT_PAGE else None
    return visible + (" " + "".join(alert.groups("")) if alert else "")


def _has_any(text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in text for marker in markers)


def page_kind(status: int, body: str) -> str:
    """SourceRepairPageAnalysis.classify, in its order: "parked", "verification", "rateLimited", "login", "paid", "forbidden", "notFound",
    "serverError"; "" for an ordinary page. A limit that also says 「请先登录」 is a login: waiting does not help."""
    head = body[:_PAGE_PREFIX].lower()
    visible = page_visible_text(body)
    text = visible.lower()
    if (_has_any(head, _PARKED_MARKERS) and len(text) < 3_000) or (len(text) < 50 and _LANDER.search(head[:4_000])):
        return "parked"
    if (status in (403, 429, 503) or len(text) < 800) and _has_any(head, _VERIFICATION_MARKERS):
        return "verification"
    notice = _notice_text(visible, body).lower()
    limited = len(text) < 800 and _has_any(notice, _RATE_LIMIT_MARKERS)
    wants_login = limited and _has_any(notice, _LOGIN_DEMANDS)
    if status == 429 or (limited and not wants_login):
        return "rateLimited"
    if status == 401 or wants_login or (len(text) < 800 and _has_any(text, _LOGIN_MARKERS)):
        return "login"
    if len(text) < 1_500 and _has_any(text, _PAID_MARKERS):
        return "paid"
    if status == 403:
        return "forbidden"
    if status in (404, 410):
        return "notFound"
    if status >= 500:
        return "serverError"
    if len(text) < _SHORT_PAGE and _has_any(text, _MISSING_PAGE_MARKERS) and _has_any(text, _ERROR_HEADLINE_MARKERS):
        return "notFound"
    return ""


# Only a verification page has this code. `challenge-platform` is on ordinary pages too, `captcha` often belongs to a login box.
_CHALLENGE_CODE = ("cf-chl", "cf_chl", "cf-browser-verification")
_HIDES_SOMETHING = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|\shidden[\s=>/]", re.I)
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)


def _shown_notice(body: str) -> str:
    """`_notice_text`, lowercase, without the elements that are marked as hidden. What a style sheet hides cannot be told."""
    head = body[:_PAGE_PREFIX]
    if _HIDES_SOMETHING.search(head):
        try:
            page = lxml_html.document_fromstring(head.encode("utf-8", "replace"), parser=lxml_html.HTMLParser(encoding="utf-8"))
            for node in page.xpath("//*[@hidden or @style]"):
                if "hidden" in node.attrib or _HIDDEN_STYLE.search(node.get("style", "")):
                    if node.getparent() is not None:
                        node.drop_tree()
            body = lxml_html.tostring(page, encoding="unicode")
        except (ValueError, etree.LxmlError):
            pass
    return _notice_text(page_visible_text(body), body).lower()


def _demands_something(notice: str, body: str) -> bool:
    return len(notice) < 800 and (_has_any(notice, _LOGIN_DEMANDS) or _has_any(notice, _VERIFICATION_MARKERS)
                                  or _has_any(body[:_PAGE_PREFIX].lower(), _CHALLENGE_CODE))


def asks_for_user(body: str) -> bool:
    """R347 (SourceRepairPageAnalysis.asksForUser): a short page wants a login or a verification first, however long one waits. Only words a
    reader sees count, not those of a script or a hidden login box."""
    return _demands_something(_shown_notice(body), body)


def refusal_kind(status: int, body: str, volume_title: str) -> str:
    """R347 (refusalSignal, confirmsUserDemand): a volume row may have no text of its own, unless the page that came is a verification, a
    login, a limit or an error. A page of kind "verification" or "login" with a good status is looked at once more: one that shows the title of
    the volume and does not ask for a login is the page of the volume, whatever its scripts and its head say."""
    kind = page_kind(status, body)
    if kind in ("rateLimited", "forbidden", "notFound", "serverError"):
        return kind
    if kind not in ("verification", "login"):
        return ""
    if not 200 <= status < 300:
        return kind
    head = body[:_PAGE_PREFIX].lower()
    notice = _shown_notice(body)
    if _has_any(head, _CHALLENGE_CODE) or _has_any(notice, _LOGIN_DEMANDS):
        return kind
    title = "".join(volume_title.lower().split())  # one letter is on a page by chance too easily: no title
    if len(title) >= 2 and title in "".join(notice.split()):
        return ""
    if _demands_something(notice, body):
        return kind
    if len(page_visible_text(body)) >= 50:
        return ""
    if len(title) >= 2:
        return kind
    return kind if kind == "verification" and _has_any(
        head, tuple(marker for marker in _VERIFICATION_MARKERS if marker != "challenge-platform")) else ""


REFUSED_VOLUME_NOTES = {
    "verification": "卷章节的页面要求完成验证", "login": "卷章节的页面要求先登录", "rateLimited": "卷章节的页面说访问太频繁",
    "forbidden": "网站拒绝打开卷章节的页面", "notFound": "卷章节的页面不存在", "serverError": "打开卷章节的页面时网站出错"}
EMPTY_VOLUME_NOTE = "卷章节无正文"


# What a firewall says with an ordinary status (SourceRepairMobileIdentity.blockedPagePhrases).
_BLOCKED_PAGE_PHRASES = (
    "请求已被拦截", "請求已被攔截", "访问已被拦截", "訪問已被攔截", "访问被拦截", "网站防火墙", "網站防火牆",
    "you have been blocked", "request blocked", "request has been blocked",
)


_SEARCH_COOLDOWN = re.compile(
    r"(?:间隔|間隔)[^0-9]{0,12}([0-9]{1,5})\s*秒|([0-9]{1,5})\s*秒(?:之?[内內])?(?:只能|后再|後再|后重试|後重試)")


def asks_to_slow_down(body: str) -> bool:
    """R340 (SourceRepairPageAnalysis.retryNoticeSeconds): a short page that says 「请间隔 5 秒」 or 「请10秒后重试」, however long. Only a
    refusal; what the check waits for is the strict `search_interval_seconds`."""
    text = _notice_text(page_visible_text(body), body)
    match = _SEARCH_COOLDOWN.search(text) if len(text) < 800 else None
    return match is not None and int(match.group(1) or match.group(2)) >= 1


def page_signal(status: int, body: str, requested: str = "", landed: str = "") -> str:
    """R340 (SourceRepairMobileIdentity.isRefusal): does the site refuse, or want something of the user? "verification", "forbidden",
    "rateLimited", "login" (or paid), "interval" (statedSearchInterval: a 2xx page that only names the 1 to 30 seconds between two searches), or
    "status" for any other answer that is neither 2xx nor 「页面不存在」 (a 503 is often a limit). "" for an
    ordinary page."""
    if landed and landed != requested and any(
            hint in landed.lower().partition("?")[0] for hint in ("captcha", "verify", "challenge", "antibot", "anti-bot")):
        return "verification"
    head = body[:_PAGE_PREFIX].lower()
    visible = page_visible_text(body)
    text = visible.lower()
    if (status in (403, 429, 503) or len(text) < 800) and _has_any(head, _VERIFICATION_MARKERS):
        return "verification"
    if status == 403 or any(phrase in body.lower() for phrase in _BLOCKED_PAGE_PHRASES):
        return "forbidden"
    interval = search_interval_seconds(body)
    only_interval = 200 <= status < 300 and 1 <= interval <= LONGEST_SEARCH_WAIT
    notice = _notice_text(visible, body).lower()
    if status == 429 or (len(text) < 800 and _has_any(notice, _RATE_LIMIT_MARKERS)):
        if status != 429 and _has_any(notice, _LOGIN_DEMANDS):
            return "login"
        return "interval" if only_interval else "rateLimited"
    if status in (401, 402) or (len(text) < 800 and _has_any(text, _LOGIN_MARKERS)) or (len(text) < 1_500 and _has_any(text, _PAID_MARKERS)):
        return "login"
    if only_interval:
        return "interval"
    if interval or asks_to_slow_down(body):
        return "rateLimited"
    return "" if 200 <= status < 300 or status in (404, 410) else "status"


_SEARCH_INTERVAL = re.compile(
    r"(?:搜索|搜尋|查询|查詢)[^0-9。！!]{0,12}(?:间隔|間隔)[^0-9。！!]{0,12}([0-9]{1,5})\s*秒"
    r"|([0-9]{1,5})\s*秒(?:之?[内內])?(?:只能|仅能|僅能)(?:搜索|搜尋|查询|查詢)", re.I)
_EMPTY_SEARCH_MARKERS = (
    "没有找到", "沒有找到", "没有搜索到", "沒有搜尋到", "未找到", "找不到", "无结果", "無結果", "没有结果", "沒有結果", "暂无", "暫無",
)


def search_interval_seconds(body: str) -> int:
    """R340: a search page that only says 「搜索间隔 120 秒」: the seconds. 0 for anything else; a page that also says nothing was found did
    carry out the search."""
    if len(body.encode("utf-8", "ignore")) >= 20_000:
        return 0
    text = _notice_text(page_visible_text(body), body)
    if len(text) >= _SHORT_PAGE + 200 or any(marker in text for marker in _EMPTY_SEARCH_MARKERS):
        return 0
    match = _SEARCH_INTERVAL.search(text)
    return int(match.group(1) or match.group(2)) if match else 0


LONGEST_SEARCH_WAIT = 30  # seconds between two searches the check waits for, once
SEARCH_SAMPLE_WORDS = ("斗罗大陆", "凡人修仙传", "诡秘之主")  # BookSourceValidator.repairCheckKeywords
INCOMPLETE_TOC_NOTE = "目录可能不完整"


def search_interval_note(seconds: int, needs_user: bool = False) -> str:
    return f"网站限制搜索间隔（{seconds} 秒），过一会儿再单独验证" + ("；网站还要求先登录或完成验证" if needs_user else "")


def other_search_word(used: str) -> str:
    """The well-known title that is tried when the first word finds no book."""
    return next(word for word in SEARCH_SAMPLE_WORDS if word != used.strip())


# ---------------------------------------------------------------------------
# R340：正文里的标签（ContentCleaner.stripHTMLTags）
# ---------------------------------------------------------------------------

_HTML_TAGS = (
    "a|abbr|article|aside|b|bdi|bdo|big|blockquote|body|br|button|center|cite|code|dd|del|dfn|div|dl|dt|em|figcaption|figure|font|footer|form"
    "|h[1-6]|head|header|hr|html|i|iframe|img|image|input|ins|kbd|label|li|link|main|mark|meta|nav|o:p|ol|option|p|pre|q|rp|rt|ruby|s|samp"
    "|script|section|select|small|source|span|strike|strong|style|sub|sup|svg|table|tbody|td|textarea|tfoot|th|thead|time|title|tr|tt|u|ul"
    "|video|wbr"
)
_HTML_ATTRIBUTE = (
    r"""\s+[A-Za-z_:@][A-Za-z0-9_:.@-]*\s*=\s*(?:"[^"]*"(?:\s*[;,"'])*|'[^']*'(?:\s*[;,"'])*|[^\s"'<>=`]+)"""
    r"""|\s+data-[A-Za-z0-9_-]+(?=[\s/>])"""
)
_HTML_SWITCH = r"\s+(?:allowfullscreen|async|checked|controls|defer|disabled|readonly|selected)(?=[\s/>])"
# Only real tags: English text such as `<You have gained a level>` or `<b selected>` stays.
_HTML_TAG = re.compile(
    rf"</?(?:(?:{_HTML_TAGS})(?=[\s/>])(?:{_HTML_ATTRIBUTE})*"
    rf"|(?:iframe|input|script|textarea|video)(?=[\s/>])(?:{_HTML_ATTRIBUTE}|{_HTML_SWITCH})*)\s*/?>", re.I)
_QUOTED = r"""(?:"[^"<>]*"|'[^'<>]*')"""
# A tag whose spaces a `##\s` in the rule took away: `<divclass="con">`. Short names that make up ordinary words need class / style / href.
_GLUED_TAG = re.compile(
    r"<(?!(?:a|b|i|p|q|s|u|em|sub|sup|tt)(?:id|align|src|data-))"
    rf"(?:(?:{_HTML_TAGS})(?:class|id|style|align|src|href|data-[a-z0-9_-]+)|(?:img|iframe)(?:alt|width|height|title|name)"
    rf"|font(?:color|size|face)|tablewidth)={_QUOTED}[a-z0-9_:.@-]*(?:={_QUOTED}[a-z0-9_:.@-]*)*/?>", re.I)
# ContentCleaner.gluedBlockTagPattern: the same for a value without quotes, or with more attributes after it: `<divclass=con>`.
_GLUED_BLOCK_TAG = re.compile(
    r"""<(?:(?:div|article|h[1-6]|hr|br|dd|dl)(?:(?:class|style|align|title)=|id=(?=["'a-z]))|p(?:class|style|align|title)=)"""
    rf"""(?:{_QUOTED}|[^\s<>"'])*>""", re.I)
_HIDDEN_BLOCKS = re.compile(
    r"<script[^>]*>[\s\S]*?</script>|<style[^>]*>[\s\S]*?</style>|<!\[CDATA\[[\s\S]*?\]\]>|<\?xml[^>]*\?>"
    r"|<!--[\s\S]*?-->|<(?:!(?:DOCTYPE|\[)|\?xml)[^<>]*>|[\ufeff\u2060\u200b]", re.I)


def strip_html_tags(text: str) -> str:
    text = _HTML_TAG.sub("", text)
    if '="' in text or "='" in text:
        text = _GLUED_TAG.sub("", text)
    return _GLUED_BLOCK_TAG.sub("", text) if "=" in text and "<" in text else text


def content_text(text: str) -> str:
    """The text of a chapter as the App shows it, to tell a chapter from one that holds nothing but markup."""
    return html_module.unescape(strip_html_tags(_HIDDEN_BLOCKS.sub("", text))).strip()


# ---------------------------------------------------------------------------
# R340：修复时改用手机版标识（SourceRepairMobileIdentity）
# ---------------------------------------------------------------------------

# iOS 18.5 的 Safari；App 用同一写法，版本号跟着系统走。
PHONE_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/18.5 Mobile/15E148 Safari/604.1"
)
_CREDENTIAL_MARKERS = (
    "cookie", "authorization", "bearer", "token", "x-api-key", "apikey", "api-key", "api_key", "signature", "secret", "session", "cache.get",
    "passw", "getlogininfo", "getloginheader", "putloginheader", "source.getvariable", "source.putvariable", "source.variable",
)
_SIGN_PARAMETER = re.compile(r"""(?<![A-Za-z])(?:sign|SIGN|Sign)(?![A-Za-z])|[a-z0-9]Sign(?![a-z])|[Ss]ign["']?\s*[=:]""")


def with_phone_identity(record: dict[str, Any]) -> dict[str, Any] | None:
    """The record with one more request header, the User-Agent of a phone; the header text it had stays as it was. None when the source names
    a User-Agent itself (header or addresses), or its header is a script, a template, no plain JSON object, or carries something personal."""
    header = record.get("header")
    if header is not None and not isinstance(header, str):
        return None
    if any("user-agent" in str(record.get(key) or "").lower() for key in ("header", "searchUrl", "exploreUrl")):
        return None
    old = (header or "").strip()
    low = old.lower()
    if any(mark in low for mark in ("@js:", "<js>", "{{", "java.", "@webjs", "eval(", *_CREDENTIAL_MARKERS)) or _SIGN_PARAMETER.search(old):
        return None
    entry = f'"User-Agent":"{PHONE_USER_AGENT}"'
    combined = "{" + entry + "}"
    if old:
        try:
            present = json.loads(old)
            if not isinstance(present, dict):
                return None
            if present:
                combined = old[:-1] + "," + entry + "}"
            if len(json.loads(combined)) != len(present) + 1:
                return None
        except (ValueError, RecursionError):
            return None
    return {**record, "header": combined}


def is_removed_book_page(status: int, body: str) -> bool:
    """The book is gone: 404 / 410, or a page with nothing but a short 「已下架」/「不存在」. A parked domain, a verification, a rate limit,
    a login and a paid page say nothing about the book."""
    if status in (404, 410):
        return True
    if not 200 <= status < 300:
        return False
    visible = page_visible_text(body)
    if len(visible) >= _SHORT_PAGE:
        return False
    notice = _notice_text(visible, body)
    head = body[:_PAGE_PREFIX].lower()
    if len(visible) < 50 and _LANDER.search(head[:4_000]):
        return False
    text = visible.lower()
    places = {"source": head, "notice": notice.lower(), "text": text}
    if any(marker in places[place] for place, markers in _OTHER_PAGE_MARKERS for marker in markers):
        return False
    if any(marker in text for marker in _MISSING_PAGE_MARKERS) and any(marker in text for marker in _ERROR_HEADLINE_MARKERS):
        return True
    return len(notice) < _SHORT_PAGE and any(marker in notice for marker in _REMOVED_BOOK_MARKERS)


def is_retired_client_notice(content: str) -> bool:
    """「版本过低，已停止使用，请升级」 sent in place of a chapter. All four signs are needed; the caller makes sure there is no picture."""
    text = content.strip().lower()
    if not text or len(text) > 300:
        return False
    head = text[:40]
    retired = ("停用", "停止使用")
    return (
        "版本" in head
        and any(word in head for word in ("过低", "過低", "太低", "过旧", "過舊", *retired))
        and any(word in text for word in ("升级", "升級", "更新"))
        and any(word in text for word in (*retired, "无法使用", "無法使用", "不能使用", "app"))
    )


def bind_context(fn: Callable[..., Any]) -> Callable[..., Any]:
    """现在就捕获当前上下文，返回可以交给 `threading.Thread(target=...)` 的包装函数。

    线程不会继承 contextvar；必须在「创建线程的那一侧」调用本函数，包装函数在线程里用的是捕获时的上下文。
    每个线程各调用一次：同一个 Context 对象不能被多个线程同时进入。
    """
    ctx = contextvars.copy_context()

    def runner(*args: Any, **kwargs: Any) -> Any:
        return ctx.run(fn, *args, **kwargs)

    return runner


# ---------------------------------------------------------------------------
# String 字段的 JSON 数组 / 对象（App 解码视图）
# ---------------------------------------------------------------------------

BOOK_SOURCE_STRING_FIELDS: tuple[str, ...] = (
    "bookSourceUrl",
    "bookSourceName",
    "bookSourceGroup",
    "bookSourceComment",
    "variableComment",
    "bookUrlPattern",
    "loginUrl",
    "loginUi",
    "loginCheckJs",
    "coverDecodeJs",
    "concurrentRate",
    "jsLib",
    "searchUrl",
    "exploreUrl",
    "exploreScreen",
    "audioSearchUrl",
    "ruleAudioUrl",
    "customTag",
)

RULE_STRING_FIELDS: dict[str, tuple[str, ...]] = {
    "ruleSearch": (
        "init", "bookList", "name", "author", "intro", "kind", "lastChapter",
        "updateTime", "bookUrl", "coverUrl", "wordCount", "checkKeyWord",
    ),
    "ruleExplore": (
        "bookList", "name", "author", "intro", "kind", "lastChapter",
        "updateTime", "bookUrl", "coverUrl", "wordCount",
    ),
    "ruleBookInfo": (
        "init", "name", "author", "intro", "kind", "lastChapter", "updateTime",
        "coverUrl", "tocUrl", "wordCount", "isEnd", "canReToc", "canReName", "downloadUrls",
    ),
    "ruleToc": (
        "chapterList", "chapterName", "chapterUrl", "isVolume", "isVip", "isPay",
        "updateTime", "formatJs", "preUpdateJs", "nextTocUrl",
    ),
    "ruleContent": (
        "content", "title", "nextContentUrl", "webJs", "sourceRegex", "replaceRegex",
        "imageStyle", "imageDecode", "imageDecrypt", "payAction",
    ),
    "ruleReview": (
        "reviewUrl", "avatarRule", "contentRule", "postTimeRule", "reviewQuoteUrl",
        "voteUpUrl", "voteDownUrl", "postReviewUrl", "postQuoteUrl", "deleteUrl",
    ),
}

# decodeSerializedRuleObject 失败后的简写：整段字符串当作哪个字段（ruleReview 的简写在验证器里用不到，丢弃）。
RULE_SHORTHAND_FIELD: dict[str, str | None] = {
    "ruleSearch": "bookList",
    "ruleExplore": "bookList",
    "ruleBookInfo": "init",
    "ruleToc": "chapterList",
    "ruleContent": "content",
    "ruleReview": None,
}


class _GsonUnrepresentable(Exception):
    pass


def _gson_norm(value: Any, depth: int) -> Any:
    if depth > GSON_MAX_DEPTH:
        raise _GsonUnrepresentable("too deep")
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise _GsonUnrepresentable("non-finite")
        if value == int(value) and abs(value) < 1e15:
            return int(value)
        return value
    if isinstance(value, list):
        return [_gson_norm(item, depth + 1) for item in value]
    if isinstance(value, dict):
        return {str(key): _gson_norm(item, depth + 1) for key, item in value.items()}
    raise _GsonUnrepresentable(type(value).__name__)


def gson_json_text(value: Any, depth: int = 0) -> str | None:
    """Legado `JsonElement.toString()` 的等价物（BookSource.swift LegadoGsonJSONText）。

    只接受 list / dict；嵌套超过 64 层、含非有限数字时返回 None（整个字段视为缺失）。
    紧凑输出，键名排序，不转义斜杠和中文，整数值的浮点数写成整数。
    """
    if depth > GSON_MAX_DEPTH or not isinstance(value, (list, dict)):
        return None
    try:
        normalized = _gson_norm(value, depth)
        return json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (_GsonUnrepresentable, ValueError, TypeError, RecursionError):
        return None


def _lenient_string(value: Any) -> str | None:
    """`decodeLenientStringIfPresent`：String / 数字 / 布尔 → String；数组 / 对象 → 紧凑 JSON 文本；null 与其它类型 → None（缺失）。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        if -(2**63) <= value < 2**63:
            return str(value)
        value = float(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        if value == int(value) and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    if isinstance(value, (list, dict)):
        return gson_json_text(value)
    return None


def _decode_serialized_rule_object(raw: str) -> dict[str, Any] | None:
    """`decodeSerializedRuleObject`：规则对象被存成 JSON 字符串（最多再套一层）时解开，失败返回 None。"""
    candidate = raw.strip()
    if not candidate:
        return None
    for _ in range(2):
        try:
            parsed = json.loads(candidate)
        except (ValueError, RecursionError):
            return None
        if isinstance(parsed, dict):
            return parsed
        if not isinstance(parsed, str):
            return None
        unwrapped = parsed.strip()
        if not unwrapped or unwrapped == candidate:
            return None
        candidate = unwrapped
    return None


def _decode_rule_value(rule_key: str, value: Any) -> dict[str, Any] | None:
    """规则字段在 App 里的解码结果（dict）；缺失 / 类型不对返回 None。字符串值先解开再套简写。"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value != "":
        parsed = _decode_serialized_rule_object(value)
        if parsed is not None:
            return parsed
        field = RULE_SHORTHAND_FIELD.get(rule_key)
        if field:
            return {field: value}
    return None


def _apply_string_fields(target: dict[str, Any], fields: tuple[str, ...]) -> None:
    for field in fields:
        if field not in target:
            continue
        text = _lenient_string(target[field])
        if text is None:
            del target[field]
        else:
            target[field] = text


def app_decode_view(src: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """生成「App 解码视图」，在规则求值之前使用；不修改入参。返回 `(view, error)`，error 为空表示导入成功。

    - String 字段是 list / dict：变成紧凑 JSON 文本；
    - 数字 / 布尔按 App 转字符串；null 删除；
    - header 是对象时保持对象不变，是数组时按 String 字段处理；
    - 规则字段写成 JSON 字符串时解开，仍不是对象时按简写（bookList / init / chapterList / content）；
    - bookSourceUrl 处理后不是字符串（缺失、null）：`app import rejects source: bookSourceUrl`。
    """
    view: dict[str, Any] = copy.deepcopy(src) if isinstance(src, dict) else {}

    _apply_string_fields(view, BOOK_SOURCE_STRING_FIELDS)

    if "header" in view:
        header = view["header"]
        if not isinstance(header, dict):
            text = _lenient_string(header)
            if text is None:
                del view["header"]
            else:
                view["header"] = text

    for rule_key, fields in RULE_STRING_FIELDS.items():
        if rule_key not in view:
            continue
        rule = _decode_rule_value(rule_key, view[rule_key])
        if rule is None:
            del view[rule_key]
            continue
        rule = dict(rule)
        _apply_string_fields(rule, fields)
        if rule_key == "ruleContent" and "imageDecode" not in rule and "imageDecrypt" in rule:
            rule["imageDecode"] = rule["imageDecrypt"]
        view[rule_key] = rule

    if not isinstance(view.get("bookSourceUrl"), str):
        return view, f"{APP_IMPORT_REJECTED_REASON}: bookSourceUrl"
    return view, ""


# ---------------------------------------------------------------------------
# CryptoJS（脚本文本由提取脚本生成，禁止手改）
# ---------------------------------------------------------------------------

APP_CRYPTOJS_BUILTIN = r"""
(function (root) {
    if (typeof root.CryptoJS !== 'undefined') { return; }

    // Native bridge (hex strings only). Failures come back as "!" + reason.
    var N = {
        cipher: root.__readoriCryptoJSCipher,
        digest: root.__readoriCryptoJSDigest,
        hmac: root.__readoriCryptoJSHmac,
        random: root.__readoriCryptoJSRandom,
        pbkdf2: root.__readoriCryptoJSPBKDF2
    };

    function nativeResult(value, what) {
        if (typeof value !== 'string' || value.charAt(0) === '!') {
            throw new Error(what + ' failed' + (typeof value === 'string' && value.length > 1 ? ': ' + value.substring(1) : ''));
        }
        return value;
    }

    var C = {};
    var lib = C.lib = {};
    var enc = C.enc = {};
    var algo = C.algo = {};
    var mode = C.mode = {};
    var pad = C.pad = {};
    var format = C.format = {};

    // ---------------------------------------------------------------- WordArray
    function WordArray(words, sigBytes) {
        this.words = words || [];
        this.sigBytes = (sigBytes === undefined) ? this.words.length * 4 : sigBytes;
    }
    WordArray.create = function (words, sigBytes) {
        if (words && typeof ArrayBuffer !== 'undefined') {
            var view = null;
            if (words instanceof ArrayBuffer) {
                view = new Uint8Array(words);
            } else if (ArrayBuffer.isView && ArrayBuffer.isView(words)) {
                view = new Uint8Array(words.buffer, words.byteOffset, words.byteLength);
            }
            if (view) {
                var fromBytes = [];
                for (var i = 0; i < view.length; i++) {
                    fromBytes[i >>> 2] |= view[i] << (24 - (i % 4) * 8);
                }
                return new WordArray(fromBytes, view.length);
            }
        }
        return new WordArray(words, sigBytes);
    };
    WordArray.random = function (nBytes) {
        var hex = '';
        var left = nBytes;
        while (left > 0) {
            var chunk = left > 1024 ? 1024 : left;
            hex += nativeResult(N.random(chunk), 'random');
            left -= chunk;
        }
        return Hex.parse(hex);
    };
    WordArray.prototype.toString = function (encoder) {
        return (encoder || Hex).stringify(this);
    };
    WordArray.prototype.clamp = function () {
        var words = this.words;
        var sigBytes = this.sigBytes;
        words[sigBytes >>> 2] &= 0xffffffff << (32 - (sigBytes % 4) * 8);
        words.length = Math.ceil(sigBytes / 4);
        return this;
    };
    WordArray.prototype.clone = function () {
        return new WordArray(this.words.slice(0), this.sigBytes);
    };
    WordArray.prototype.concat = function (wordArray) {
        var thisWords = this.words;
        var thatWords = wordArray.words;
        var thisSigBytes = this.sigBytes;
        var thatSigBytes = wordArray.sigBytes;
        this.clamp();
        if (thisSigBytes % 4) {
            for (var i = 0; i < thatSigBytes; i++) {
                var thatByte = (thatWords[i >>> 2] >>> (24 - (i % 4) * 8)) & 0xff;
                thisWords[(thisSigBytes + i) >>> 2] |= thatByte << (24 - ((thisSigBytes + i) % 4) * 8);
            }
        } else {
            for (var j = 0; j < thatSigBytes; j += 4) {
                thisWords[(thisSigBytes + j) >>> 2] = thatWords[j >>> 2];
            }
        }
        this.sigBytes += thatSigBytes;
        return this;
    };
    lib.WordArray = WordArray;

    function toWordArray(value) {
        if (value === null || value === undefined) { return new WordArray([], 0); }
        if (typeof value === 'string') { return Utf8.parse(value); }
        if (typeof value === 'object' && typeof value.sigBytes === 'number' && value.words) { return value; }
        if (typeof ArrayBuffer !== 'undefined' &&
            (value instanceof ArrayBuffer || (ArrayBuffer.isView && ArrayBuffer.isView(value)))) {
            return WordArray.create(value);
        }
        return Utf8.parse(String(value));
    }
    function hexOf(value) {
        return Hex.stringify(toWordArray(value));
    }

    // ----------------------------------------------------------------- encoders
    var Hex = enc.Hex = {
        stringify: function (wordArray) {
            var words = wordArray.words;
            var sigBytes = wordArray.sigBytes;
            var out = [];
            for (var i = 0; i < sigBytes; i++) {
                var bite = (words[i >>> 2] >>> (24 - (i % 4) * 8)) & 0xff;
                out.push((bite >>> 4).toString(16));
                out.push((bite & 0x0f).toString(16));
            }
            return out.join('');
        },
        parse: function (hexStr) {
            hexStr = String(hexStr);
            var len = hexStr.length;
            var words = [];
            for (var i = 0; i < len; i += 2) {
                words[i >>> 3] |= parseInt(hexStr.substr(i, 2), 16) << (24 - (i % 8) * 4);
            }
            return new WordArray(words, Math.ceil(len / 2));
        }
    };

    var Latin1 = enc.Latin1 = {
        stringify: function (wordArray) {
            var words = wordArray.words;
            var sigBytes = wordArray.sigBytes;
            var out = [];
            for (var i = 0; i < sigBytes; i++) {
                out.push(String.fromCharCode((words[i >>> 2] >>> (24 - (i % 4) * 8)) & 0xff));
            }
            return out.join('');
        },
        parse: function (latin1Str) {
            latin1Str = String(latin1Str);
            var len = latin1Str.length;
            var words = [];
            for (var i = 0; i < len; i++) {
                words[i >>> 2] |= (latin1Str.charCodeAt(i) & 0xff) << (24 - (i % 4) * 8);
            }
            return new WordArray(words, len);
        }
    };

    var Utf8 = enc.Utf8 = {
        stringify: function (wordArray) {
            try {
                return decodeURIComponent(escape(Latin1.stringify(wordArray)));
            } catch (e) {
                throw new Error('Malformed UTF-8 data');
            }
        },
        parse: function (utf8Str) {
            return Latin1.parse(unescape(encodeURIComponent(String(utf8Str))));
        }
    };

    var B64_MAP = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=';
    var B64URL_MAP = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';

    function base64Stringify(wordArray, map) {
        var words = wordArray.words;
        var sigBytes = wordArray.sigBytes;
        var out = [];
        wordArray.clamp();
        for (var i = 0; i < sigBytes; i += 3) {
            var b1 = (words[i >>> 2] >>> (24 - (i % 4) * 8)) & 0xff;
            var b2 = (words[(i + 1) >>> 2] >>> (24 - ((i + 1) % 4) * 8)) & 0xff;
            var b3 = (words[(i + 2) >>> 2] >>> (24 - ((i + 2) % 4) * 8)) & 0xff;
            var triplet = (b1 << 16) | (b2 << 8) | b3;
            for (var j = 0; j < 4 && i + j * 0.75 < sigBytes; j++) {
                out.push(map.charAt((triplet >>> (6 * (3 - j))) & 0x3f));
            }
        }
        var padChar = map.charAt(64);
        if (padChar) {
            while (out.length % 4) { out.push(padChar); }
        }
        return out.join('');
    }

    function base64Parse(str, map) {
        str = String(str).replace(/\s+/g, '');
        var len = str.length;
        var padChar = map.charAt(64);
        if (padChar) {
            var padIndex = str.indexOf(padChar);
            if (padIndex !== -1) { len = padIndex; }
        }
        var reverse = {};
        for (var r = 0; r < 64; r++) { reverse[map.charCodeAt(r)] = r; }
        var words = [];
        var nBytes = 0;
        for (var i = 0; i < len; i++) {
            if (i % 4) {
                var bits1 = reverse[str.charCodeAt(i - 1)] << ((i % 4) * 2);
                var bits2 = reverse[str.charCodeAt(i)] >>> (6 - (i % 4) * 2);
                words[nBytes >>> 2] |= (bits1 | bits2) << (24 - (nBytes % 4) * 8);
                nBytes++;
            }
        }
        return new WordArray(words, nBytes);
    }

    var Base64 = enc.Base64 = {
        stringify: function (wordArray) { return base64Stringify(wordArray, B64_MAP); },
        parse: function (str) { return base64Parse(str, B64_MAP); }
    };
    enc.Base64url = {
        stringify: function (wordArray) { return base64Stringify(wordArray, B64URL_MAP); },
        parse: function (str) { return base64Parse(str, B64URL_MAP); }
    };

    // Readori legacy (non-standard) helpers: plain string in, plain string out.
    function legacyBase64Encode(text) {
        return base64Stringify(Utf8.parse(String(text)), B64_MAP);
    }
    function legacyBase64Decode(text) {
        var parsed = base64Parse(text, B64_MAP);
        try {
            return Utf8.stringify(parsed);
        } catch (e) {
            return Latin1.stringify(parsed);
        }
    }
    Base64.encode = legacyBase64Encode;
    Base64.decode = legacyBase64Decode;
    C.Base64 = { encode: legacyBase64Encode, decode: legacyBase64Decode };

    // ------------------------------------------------------------------ hashing
    var HASH_NAMES = ['MD5', 'SHA1', 'SHA224', 'SHA256', 'SHA384', 'SHA512'];

    function digestWordArray(name, message) {
        return Hex.parse(nativeResult(N.digest(name, hexOf(message)), name));
    }
    function hmacWordArray(name, message, key) {
        return Hex.parse(nativeResult(N.hmac(name, hexOf(key), hexOf(message)), 'Hmac' + name));
    }
    function algoName(hasher, fallback) {
        if (!hasher) { return fallback; }
        if (typeof hasher === 'string') { return hasher.toUpperCase().replace('-', ''); }
        return hasher.__readoriAlgo || fallback;
    }

    function Hasher(name) {
        this.__name = name;
        this.__hex = '';
    }
    Hasher.prototype.reset = function () { this.__hex = ''; return this; };
    Hasher.prototype.update = function (message) { this.__hex += hexOf(message); return this; };
    Hasher.prototype.finalize = function (message) {
        if (message) { this.update(message); }
        var result = Hex.parse(nativeResult(N.digest(this.__name, this.__hex), this.__name));
        this.__hex = '';
        return result;
    };

    function Hmac(name, key) {
        this.__name = name;
        this.__key = hexOf(key);
        this.__hex = '';
    }
    Hmac.prototype.reset = function () { this.__hex = ''; return this; };
    Hmac.prototype.update = function (message) { this.__hex += hexOf(message); return this; };
    Hmac.prototype.finalize = function (message) {
        if (message) { this.update(message); }
        var result = Hex.parse(nativeResult(N.hmac(this.__name, this.__key, this.__hex), 'Hmac' + this.__name));
        this.__hex = '';
        return result;
    };

    HASH_NAMES.forEach(function (name) {
        C[name] = function (message) { return digestWordArray(name, message); };
        C['Hmac' + name] = function (message, key) { return hmacWordArray(name, message, key); };
        algo[name] = {
            __readoriAlgo: name,
            create: function () { return new Hasher(name); }
        };
    });
    algo.HMAC = {
        create: function (hasher, key) { return new Hmac(algoName(hasher, 'MD5'), key); }
    };

    // ----------------------------------------------------------------------- KDF
    // OpenSSL EVP_BytesToKey: block = H(block || password || salt), repeated.
    function evpDerive(password, salt, keySizeWords, ivSizeWords, hasherName, iterations) {
        var passwordHex = hexOf(password);
        var saltHex = salt ? hexOf(salt) : '';
        var totalWords = keySizeWords + ivSizeWords;
        var derivedHex = '';
        var blockHex = '';
        var guard = 0;
        while (derivedHex.length < totalWords * 8) {
            blockHex = nativeResult(N.digest(hasherName, blockHex + passwordHex + saltHex), 'EvpKDF');
            for (var i = 1; i < iterations; i++) {
                blockHex = nativeResult(N.digest(hasherName, blockHex), 'EvpKDF');
            }
            derivedHex += blockHex;
            if (++guard > 64) { break; }
        }
        return {
            key: Hex.parse(derivedHex.substring(0, keySizeWords * 8)),
            iv: Hex.parse(derivedHex.substring(keySizeWords * 8, totalWords * 8))
        };
    }

    C.EvpKDF = function (password, salt, cfg) {
        cfg = cfg || {};
        var keySize = cfg.keySize === undefined ? 4 : cfg.keySize;
        var iterations = cfg.iterations === undefined ? 1 : cfg.iterations;
        return evpDerive(password, salt, keySize, 0, algoName(cfg.hasher, 'MD5'), iterations).key;
    };

    // crypto-js 4.1 defaults: SHA1, 1 iteration, 128-bit key (4.2 changed them).
    C.PBKDF2 = function (password, salt, cfg) {
        cfg = cfg || {};
        var keySize = cfg.keySize === undefined ? 4 : cfg.keySize;
        var iterations = cfg.iterations === undefined ? 1 : cfg.iterations;
        var hasher = algoName(cfg.hasher, 'SHA1');
        var hex = nativeResult(
            N.pbkdf2(hasher, hexOf(password), hexOf(salt), iterations, keySize * 4),
            'PBKDF2'
        );
        return Hex.parse(hex);
    };

    // -------------------------------------------------------------- cipher bits
    mode.CBC = { __readoriMode: 'CBC' };
    mode.ECB = { __readoriMode: 'ECB' };
    mode.CFB = { __readoriMode: 'CFB' };
    mode.OFB = { __readoriMode: 'OFB' };
    mode.CTR = { __readoriMode: 'CTR' };

    function padBlockBytes(blockSizeWords) { return blockSizeWords * 4; }

    pad.Pkcs7 = {
        pad: function (data, blockSize) {
            var blockSizeBytes = padBlockBytes(blockSize);
            var nPaddingBytes = blockSizeBytes - data.sigBytes % blockSizeBytes;
            var paddingWord = (nPaddingBytes << 24) | (nPaddingBytes << 16) | (nPaddingBytes << 8) | nPaddingBytes;
            var paddingWords = [];
            for (var i = 0; i < nPaddingBytes; i += 4) { paddingWords.push(paddingWord); }
            data.concat(new WordArray(paddingWords, nPaddingBytes));
        },
        unpad: function (data) {
            var nPaddingBytes = data.words[(data.sigBytes - 1) >>> 2] & 0xff;
            data.sigBytes -= nPaddingBytes;
            if (data.sigBytes < 0) { data.sigBytes = 0; }
        }
    };
    pad.ZeroPadding = {
        pad: function (data, blockSize) {
            var blockSizeBytes = padBlockBytes(blockSize);
            data.clamp();
            data.sigBytes += blockSizeBytes - ((data.sigBytes % blockSizeBytes) || blockSizeBytes);
        },
        unpad: function (data) {
            var words = data.words;
            var i = data.sigBytes - 1;
            while (i >= 0 && !((words[i >>> 2] >>> (24 - (i % 4) * 8)) & 0xff)) { i--; }
            data.sigBytes = i + 1;
        }
    };
    pad.NoPadding = {
        pad: function () {},
        unpad: function () {}
    };
    pad.AnsiX923 = {
        pad: function (data, blockSize) {
            var blockSizeBytes = padBlockBytes(blockSize);
            var nPaddingBytes = blockSizeBytes - data.sigBytes % blockSizeBytes;
            var lastBytePos = data.sigBytes + nPaddingBytes - 1;
            data.clamp();
            data.words[lastBytePos >>> 2] |= nPaddingBytes << (24 - (lastBytePos % 4) * 8);
            data.sigBytes += nPaddingBytes;
        },
        unpad: function (data) {
            var nPaddingBytes = data.words[(data.sigBytes - 1) >>> 2] & 0xff;
            data.sigBytes -= nPaddingBytes;
            if (data.sigBytes < 0) { data.sigBytes = 0; }
        }
    };
    pad.Iso10126 = {
        pad: function (data, blockSize) {
            var blockSizeBytes = padBlockBytes(blockSize);
            var nPaddingBytes = blockSizeBytes - data.sigBytes % blockSizeBytes;
            data.concat(WordArray.random(nPaddingBytes - 1)).concat(new WordArray([nPaddingBytes << 24], 1));
        },
        unpad: function (data) {
            var nPaddingBytes = data.words[(data.sigBytes - 1) >>> 2] & 0xff;
            data.sigBytes -= nPaddingBytes;
            if (data.sigBytes < 0) { data.sigBytes = 0; }
        }
    };
    pad.Iso97971 = {
        pad: function (data, blockSize) {
            data.concat(new WordArray([0x80000000], 1));
            pad.ZeroPadding.pad(data, blockSize);
        },
        unpad: function (data) {
            pad.ZeroPadding.unpad(data);
            data.sigBytes--;
            if (data.sigBytes < 0) { data.sigBytes = 0; }
        }
    };

    function CipherParams(cfg) {
        if (cfg) {
            for (var key in cfg) {
                if (Object.prototype.hasOwnProperty.call(cfg, key)) { this[key] = cfg[key]; }
            }
        }
    }
    CipherParams.create = function (cfg) { return new CipherParams(cfg); };
    CipherParams.prototype.toString = function (formatter) {
        return (formatter || this.formatter || format.OpenSSL).stringify(this);
    };
    lib.CipherParams = CipherParams;

    // OpenSSL format: Base64("Salted__" + 8-byte salt + ciphertext); 0x53616c74 0x65645f5f is "Salted__".
    format.OpenSSL = {
        stringify: function (cipherParams) {
            var ciphertext = cipherParams.ciphertext;
            var salt = cipherParams.salt;
            var wordArray;
            if (salt) {
                wordArray = new WordArray([0x53616c74, 0x65645f5f]).concat(salt).concat(ciphertext);
            } else {
                wordArray = ciphertext;
            }
            return wordArray.toString(Base64);
        },
        parse: function (openSSLStr) {
            var ciphertext = Base64.parse(openSSLStr);
            var words = ciphertext.words;
            var salt;
            if (words[0] === 0x53616c74 && words[1] === 0x65645f5f) {
                salt = new WordArray(words.slice(2, 4));
                words.splice(0, 4);
                ciphertext.sigBytes -= 16;
            }
            return CipherParams.create({ ciphertext: ciphertext, salt: salt });
        }
    };
    format.Hex = {
        stringify: function (cipherParams) {
            return cipherParams.ciphertext.toString(Hex);
        },
        parse: function (input) {
            return CipherParams.create({ ciphertext: Hex.parse(input) });
        }
    };

    var SPECS = {
        AES: { keySize: 8, ivSize: 4, blockSize: 4 },
        DES: { keySize: 2, ivSize: 2, blockSize: 2 },
        TripleDES: { keySize: 6, ivSize: 2, blockSize: 2 }
    };

    // Returns { name, keyHex } for the native cipher; throws on unusable key lengths.
    function nativeKey(specName, keyWordArray) {
        var keyHex = Hex.stringify(keyWordArray);
        var bytes = keyHex.length / 2;
        if (specName === 'AES') {
            if (bytes !== 16 && bytes !== 24 && bytes !== 32) { throw new Error('Invalid key length'); }
            return { name: 'AES', keyHex: keyHex };
        }
        if (bytes < 8) { throw new Error('Invalid key length'); }
        var k1 = keyHex.substr(0, 16);
        if (specName === 'DES') {
            return { name: 'DES', keyHex: k1 };
        }
        if (bytes < 16) {
            // K1 = K2 = K3: EDE collapses to single DES.
            return { name: 'DES', keyHex: k1 };
        }
        var k2 = keyHex.substr(16, 16);
        var k3 = bytes >= 24 ? keyHex.substr(32, 16) : k1;
        return { name: '3DES', keyHex: k1 + k2 + k3 };
    }

    function runCipher(encrypt, specName, input, key, cfg) {
        cfg = cfg || {};
        var spec = SPECS[specName];
        var modeObject = cfg.mode || mode.CBC;
        var modeName = (modeObject && modeObject.__readoriMode) || 'CBC';
        var padding = cfg.padding || pad.Pkcs7;
        var fmt = cfg.format || format.OpenSSL;
        var ivWordArray = cfg.iv ? toWordArray(cfg.iv) : null;
        var salt;
        var parsed = null;

        if (!encrypt) {
            if (typeof input === 'string') {
                parsed = fmt.parse(input);
            } else if (input && input.ciphertext) {
                parsed = input;
            } else {
                parsed = { ciphertext: toWordArray(input) };
            }
        }

        var keyWordArray;
        if (typeof key === 'string') {
            if (encrypt) {
                salt = cfg.salt ? toWordArray(cfg.salt) : WordArray.random(8);
            } else {
                salt = parsed.salt;
            }
            var derived = evpDerive(key, salt, spec.keySize, spec.ivSize, 'MD5', 1);
            keyWordArray = derived.key;
            ivWordArray = derived.iv;
        } else {
            keyWordArray = toWordArray(key);
        }
        var nativeKeyInfo = nativeKey(specName, keyWordArray);
        var ivHex = ivWordArray ? Hex.stringify(ivWordArray) : '';

        if (encrypt) {
            var data = toWordArray(input).clone();
            padding.pad(data, spec.blockSize);
            var encrypted = nativeResult(
                N.cipher('e', nativeKeyInfo.name, modeName, nativeKeyInfo.keyHex, ivHex, Hex.stringify(data)),
                specName + ' encrypt'
            );
            return CipherParams.create({
                ciphertext: Hex.parse(encrypted),
                key: keyWordArray,
                iv: ivWordArray,
                salt: salt,
                algorithm: specName,
                mode: modeObject,
                padding: padding,
                blockSize: spec.blockSize,
                formatter: fmt
            });
        }

        var ciphertextHex = Hex.stringify(toWordArray(parsed.ciphertext));
        var decrypted = N.cipher('d', nativeKeyInfo.name, modeName, nativeKeyInfo.keyHex, ivHex, ciphertextHex);
        if (typeof decrypted !== 'string' || decrypted.charAt(0) === '!') {
            return new WordArray([], 0);
        }
        var plain = Hex.parse(decrypted);
        padding.unpad(plain);
        return plain;
    }

    function cipherApi(specName) {
        var spec = SPECS[specName];
        return {
            keySize: spec.keySize,
            ivSize: spec.ivSize,
            blockSize: spec.blockSize,
            encrypt: function (message, key, cfg) { return runCipher(true, specName, message, key, cfg); },
            decrypt: function (ciphertext, key, cfg) { return runCipher(false, specName, ciphertext, key, cfg); }
        };
    }
    C.AES = cipherApi('AES');
    C.DES = cipherApi('DES');
    C.TripleDES = cipherApi('TripleDES');

    root.CryptoJS = C;
})(this);
"""

# 提取时已核对的摘要（UTF-8，LF；`""" + 换行` 之间的内容）。守卫 / 测试会重新计算。
APP_CRYPTOJS_BUILTIN_SHA256 = "2e812c99be8f324c9f7030e2aa3ff80c324ac39a5ba61025ac9f5e89e9799b28"


# 上面的 r""" 字面量按文件格式首尾各带一个换行，真正的脚本去掉它们（与 Swift 多行字符串的内容一致）。
APP_CRYPTOJS_BUILTIN = APP_CRYPTOJS_BUILTIN[1:-1]

_CRYPTOJS_NAME = "CryptoJS"
_CRYPTOJS_SELF_DEFINITION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![\w$])CryptoJS\s*=(?![=>])"),
    re.compile(r"[\"']CryptoJS[\"']\s*\]\s*=(?![=>])"),
    re.compile(r"\bfunction\s+CryptoJS\b"),
)


def cryptojs_references(text: str) -> bool:
    """文本里出现 CryptoJS 才考虑安装（ReadoriCryptoJS.referencesCryptoJS）。"""
    return _CRYPTOJS_NAME in (text or "")


def cryptojs_self_defines(text: str) -> bool:
    """书源自己定义 CryptoJS 时不安装内置对象（ReadoriCryptoJS.selfDefinesCryptoJS，3 条正则）。"""
    if not cryptojs_references(text):
        return False
    return any(pattern.search(text) is not None for pattern in _CRYPTOJS_SELF_DEFINITION_PATTERNS)


def app_js_setup_plan(js_lib: str, code: str) -> dict[str, bool]:
    """JS 运行时在 java prelude 之后要装什么：jsLib / 规则脚本引用 CryptoJS 且没有自定义时才装内置的（已存在就不装由脚本自身保证）。"""
    js_lib = js_lib or ""
    code = code or ""
    return {
        "appGlobals": True,
        "cryptoJSBeforeJsLib": cryptojs_references(js_lib) and not cryptojs_self_defines(js_lib),
        "cryptoJSBeforeCode": cryptojs_references(code) and not cryptojs_self_defines(code),
    }


# ---- 原生桥（语义照 JSEngineCryptoJS.swift：十六进制进出，失败一律返回 "!" + 原因） ----

_HEX_RE = re.compile(r"(?:[0-9a-fA-F]{2})*")


def _hex_bytes(text: str) -> bytes | None:
    if not isinstance(text, str) or _HEX_RE.fullmatch(text) is None:
        return None
    return bytes.fromhex(text)


def _normalize_hash_name(name: str) -> str:
    return str(name).upper().replace("-", "")


_HASHLIB_NAMES = {
    "MD5": "md5",
    "SHA1": "sha1",
    "SHA224": "sha224",
    "SHA256": "sha256",
    "SHA384": "sha384",
    "SHA512": "sha512",
}
_PBKDF2_HASHES = frozenset(_HASHLIB_NAMES) - {"MD5"}


def cryptojs_cipher_hex(
    operation: str, algorithm: str, mode: str, key_hex: str, iv_hex: str, data_hex: str
) -> str:
    """operation "e" 加密 / 其它解密；AES 16/24/32 字节密钥，DES 8，3DES 24；CBC/ECB/CFB(=CFB128)/OFB/CTR；固定 NoPadding。"""
    key = _hex_bytes(key_hex)
    iv_raw = _hex_bytes(iv_hex)
    data = _hex_bytes(data_hex)
    if key is None or iv_raw is None or data is None:
        return "!invalid hex"
    alg = str(algorithm).upper()
    if alg == "AES":
        if len(key) not in (16, 24, 32):
            return "!Invalid key length"
        block_size = 16
    elif alg == "DES":
        if len(key) != 8:
            return "!Invalid key length"
        block_size = 8
        key = key * 3  # OpenSSL 3 默认 provider 不含单 DES：K‖K‖K 的 3DES 与单 DES 等价
    elif alg == "3DES":
        if len(key) != 24:
            return "!Invalid key length"
        block_size = 8
    else:
        return "!unsupported algorithm"

    mode_name = str(mode).upper()
    needs_aligned = True
    if mode_name in ("CBC", "ECB"):
        pass
    elif mode_name in ("CFB", "OFB", "CTR"):
        needs_aligned = False
    else:
        return "!unsupported mode"
    if alg != "AES" and mode_name == "CTR":
        return "!unsupported mode"  # 已知偏差：CommonCrypto 支持 DES/3DES CTR，cryptography 不支持
    if needs_aligned and len(data) % block_size != 0:
        return "!data not block aligned"
    if not data:
        return ""

    iv = iv_raw[:block_size]
    if len(iv) < block_size:
        iv = iv + bytes(block_size - len(iv))

    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, modes

        if alg == "AES":
            from cryptography.hazmat.primitives.ciphers.algorithms import AES

            cipher_algorithm: Any = AES(key)
        else:
            try:
                from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
            except ImportError:
                from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES  # type: ignore[attr-defined,no-redef]
            cipher_algorithm = TripleDES(key)

        mode_object: Any
        if mode_name == "CBC":
            mode_object = modes.CBC(iv)
        elif mode_name == "ECB":
            mode_object = modes.ECB()
        elif mode_name in ("CFB", "OFB"):
            try:  # cryptography >= 48 moved the legacy stream modes to decrepit
                from cryptography.hazmat.decrepit.ciphers import modes as legacy_modes
            except ImportError:
                legacy_modes = modes
            mode_object = (legacy_modes.CFB if mode_name == "CFB" else legacy_modes.OFB)(iv)
        else:
            mode_object = modes.CTR(iv)
        cipher = Cipher(cipher_algorithm, mode_object)
        worker = cipher.encryptor() if operation == "e" else cipher.decryptor()
        return (worker.update(data) + worker.finalize()).hex()
    except Exception:
        return "!cipher init failed"


def cryptojs_digest_hex(algorithm: str, data_hex: str) -> str:
    data = _hex_bytes(data_hex)
    if data is None:
        return "!invalid hex"
    name = _HASHLIB_NAMES.get(_normalize_hash_name(algorithm))
    if name is None:
        return "!unsupported algorithm"
    return hashlib.new(name, data).hexdigest()


def cryptojs_hmac_hex(algorithm: str, key_hex: str, data_hex: str) -> str:
    key = _hex_bytes(key_hex)
    data = _hex_bytes(data_hex)
    if key is None or data is None:
        return "!invalid hex"
    name = _HASHLIB_NAMES.get(_normalize_hash_name(algorithm))
    if name is None:
        return "!unsupported algorithm"
    return hmac.new(key, data, name).hexdigest()


def cryptojs_random_hex(byte_count: int | float) -> str:
    try:
        count = int(byte_count)
    except (TypeError, ValueError, OverflowError):
        return "!invalid length"
    if count < 0 or count > 1024:
        return "!invalid length"
    if count == 0:
        return ""
    import os

    return os.urandom(count).hex()


def cryptojs_pbkdf2_hex(
    hasher: str, password_hex: str, salt_hex: str, iterations: int | float, key_bytes: int | float
) -> str:
    password = _hex_bytes(password_hex)
    salt = _hex_bytes(salt_hex)
    if password is None or salt is None:
        return "!invalid hex"
    name = _normalize_hash_name(hasher)
    if name not in _PBKDF2_HASHES:
        return "!unsupported hasher"  # CommonCrypto 的 PBKDF2 不支持 MD5 作 PRF
    try:
        size = int(key_bytes)
        rounds = max(1, min(int(iterations), 2**31 - 1))
    except (TypeError, ValueError, OverflowError):
        return "!invalid key size"
    if size <= 0 or size > 1024:
        return "!invalid key size"
    try:
        return hashlib.pbkdf2_hmac(_HASHLIB_NAMES[name], password, salt, rounds, size).hex()
    except Exception:
        return "!pbkdf2 failed"


# ---- App 全局函数（btoa / atob / md5 / sha256） ----

def app_btoa(text: str) -> str:
    """字符都不超过 0xFF 时按单字节编码，否则取 UTF-8 字节（JSEngine.webBtoa）。"""
    raw = str(text)
    data = raw.encode("latin-1") if all(ord(char) <= 0xFF for char in raw) else raw.encode("utf-8")
    return base64.b64encode(data).decode("ascii")


def app_atob(text: str) -> str:
    """返回单字节串；忽略空白、可省略 `=`；任何失败都返回原文（JSEngine.webAtob）。"""
    raw = str(text)
    compact = "".join(raw.split())
    if len(compact) % 4 > 1:
        compact += "=" * (4 - len(compact) % 4)
    try:
        return base64.b64decode(compact.encode("ascii"), validate=True).decode("latin-1")
    except (ValueError, UnicodeError):
        return raw


def app_md5(text: str) -> str:
    return hashlib.md5(str(text).encode("utf-8")).hexdigest()


def app_sha256(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()



# ---- QuickJS 路径：纯 JS 版全局函数与原生桥 ----
# python-quickjs 在设了执行时限的 Context 里禁止回调 Python（"Can not call into Python with a time limit set."），
# 而验证器的 QuickJS 一直带时限，所以 btoa / atob / md5 / sha256 与 __readoriCryptoJS* 在 QuickJS 里必须是 JS 自己算。
# 语义与上面的 Python 版（以及 Node 路径的 __readoriAppNatives）逐字节一致：十六进制进出，失败返回 "!" + 原因。
# 同时提供拦截交互的 JS 侧记录（__readoriSuppressedInteractionLog），由验证器在每次求值后取走。
QUICKJS_APP_NATIVES_JS = r"""
(function () {
  'use strict';
  var root = globalThis;

  // ---- bytes / text helpers ------------------------------------------------------------------------------------
  function utf8Bytes(text) {
    var s = String(text), out = [];
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      if (c >= 0xD800 && c <= 0xDBFF && i + 1 < s.length) {
        var d = s.charCodeAt(i + 1);
        if (d >= 0xDC00 && d <= 0xDFFF) { c = 0x10000 + ((c - 0xD800) << 10) + (d - 0xDC00); i++; } else { c = 0xFFFD; }
      } else if (c >= 0xD800 && c <= 0xDFFF) {
        c = 0xFFFD;
      }
      if (c < 0x80) out.push(c);
      else if (c < 0x800) out.push(0xC0 | (c >> 6), 0x80 | (c & 63));
      else if (c < 0x10000) out.push(0xE0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
      else out.push(0xF0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    }
    return out;
  }

  // Strict UTF-8 (no overlongs, no surrogates, nothing above U+10FFFF); null when the bytes are not valid UTF-8.
  var B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  function b64Encode(bytes) {
    var out = [];
    for (var i = 0; i < bytes.length; i += 3) {
      var hasB = i + 1 < bytes.length, hasC = i + 2 < bytes.length;
      var n = (bytes[i] << 16) | ((hasB ? bytes[i + 1] : 0) << 8) | (hasC ? bytes[i + 2] : 0);
      out.push(B64.charAt((n >> 18) & 63), B64.charAt((n >> 12) & 63), hasB ? B64.charAt((n >> 6) & 63) : '=', hasC ? B64.charAt(n & 63) : '=');
    }
    return out.join('');
  }
  var STRICT_B64 = /^(?:[A-Za-z0-9+\/]{4})*(?:[A-Za-z0-9+\/]{2}==|[A-Za-z0-9+\/]{3}=)?$/;
  function b64DecodeStrict(text) {
    if (!STRICT_B64.test(text)) return null;
    var out = [], acc = 0, bits = 0;
    for (var i = 0; i < text.length; i++) {
      var ch = text.charAt(i);
      if (ch === '=') break;
      acc = (acc << 6) | B64.indexOf(ch);
      bits += 6;
      if (bits >= 8) { bits -= 8; out.push((acc >> bits) & 255); acc &= (1 << bits) - 1; }
    }
    return out;
  }

  var HEX_RE = /^(?:[0-9a-fA-F]{2})*$/;
  function hexBytes(value) {
    if (typeof value !== 'string' || !HEX_RE.test(value)) return null;
    var out = new Array(value.length / 2);
    for (var i = 0; i < out.length; i++) out[i] = parseInt(value.substr(i * 2, 2), 16);
    return out;
  }
  function toHex(bytes) {
    var out = [];
    for (var i = 0; i < bytes.length; i++) out.push((bytes[i] < 16 ? '0' : '') + bytes[i].toString(16));
    return out.join('');
  }
  function textOf(value) { return (value === undefined || value === null) ? '' : String(value); }

  // ---- hashes (byte array in, byte array out) ----------------------------------------------------------------------
  var md5Table = null;
  var MD5_SHIFTS = [7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20,
    4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21];
  function md5(bytes) {
    if (!md5Table) {
      md5Table = new Int32Array(64);
      for (var t = 0; t < 64; t++) md5Table[t] = Math.floor(Math.abs(Math.sin(t + 1)) * 4294967296) | 0;
    }
    var n = bytes.length, blocks = ((n + 8) >> 6) + 1, words = new Int32Array(blocks * 16);
    for (var i = 0; i < n; i++) words[i >> 2] |= bytes[i] << ((i & 3) * 8);
    words[n >> 2] |= 0x80 << ((n & 3) * 8);
    words[blocks * 16 - 2] = (n * 8) | 0;
    words[blocks * 16 - 1] = Math.floor(n / 536870912) | 0;
    var a0 = 0x67452301, b0 = 0xefcdab89 | 0, c0 = 0x98badcfe | 0, d0 = 0x10325476;
    for (var blk = 0; blk < blocks; blk++) {
      var o = blk * 16, a = a0, b = b0, c = c0, d = d0;
      for (var r = 0; r < 64; r++) {
        var f, g;
        if (r < 16) { f = (b & c) | (~b & d); g = r; }
        else if (r < 32) { f = (d & b) | (~d & c); g = (5 * r + 1) & 15; }
        else if (r < 48) { f = b ^ c ^ d; g = (3 * r + 5) & 15; }
        else { f = c ^ (b | ~d); g = (7 * r) & 15; }
        var x = (a + f + md5Table[r] + words[o + g]) | 0, s = MD5_SHIFTS[r];
        a = d; d = c; c = b;
        b = (b + ((x << s) | (x >>> (32 - s)))) | 0;
      }
      a0 = (a0 + a) | 0; b0 = (b0 + b) | 0; c0 = (c0 + c) | 0; d0 = (d0 + d) | 0;
    }
    var out = [], state = [a0, b0, c0, d0];
    for (var k = 0; k < 4; k++) for (var j = 0; j < 4; j++) out.push((state[k] >>> (j * 8)) & 255);
    return out;
  }

  // Big-endian padded message (block = 64 or 128 bytes, length field = 8 or 16 bytes).
  function padBE(bytes, block, lengthBytes, prefix) {
    var n = bytes.length, total = Math.ceil((n + 1 + lengthBytes) / block) * block, out = new Uint8Array(total);
    for (var i = 0; i < n; i++) out[i] = bytes[i];
    out[n] = 0x80;
    var allBytes = n + (prefix || 0), bitsLow = (allBytes * 8) >>> 0, bitsHigh = Math.floor(allBytes / 536870912);
    out[total - 4] = bitsLow >>> 24; out[total - 3] = (bitsLow >>> 16) & 255; out[total - 2] = (bitsLow >>> 8) & 255; out[total - 1] = bitsLow & 255;
    out[total - 8] = bitsHigh >>> 24; out[total - 7] = (bitsHigh >>> 16) & 255; out[total - 6] = (bitsHigh >>> 8) & 255; out[total - 5] = bitsHigh & 255;
    return out;
  }
  function wordsToBytes(words, count) {
    var out = [];
    for (var i = 0; i < count; i++) out.push((words[i] >>> 24) & 255, (words[i] >>> 16) & 255, (words[i] >>> 8) & 255, words[i] & 255);
    return out;
  }

  var SHA1_INIT = [0x67452301, 0xefcdab89 | 0, 0x98badcfe | 0, 0x10325476, 0xc3d2e1f0 | 0];
  function sha1Blocks(hh, p) {
    var h0 = hh[0], h1 = hh[1], h2 = hh[2], h3 = hh[3], h4 = hh[4], w = new Int32Array(80);
    for (var o = 0; o < p.length; o += 64) {
      var t;
      for (t = 0; t < 16; t++) w[t] = (p[o + t * 4] << 24) | (p[o + t * 4 + 1] << 16) | (p[o + t * 4 + 2] << 8) | p[o + t * 4 + 3];
      for (t = 16; t < 80; t++) { var v = w[t - 3] ^ w[t - 8] ^ w[t - 14] ^ w[t - 16]; w[t] = (v << 1) | (v >>> 31); }
      var a = h0, b = h1, c = h2, d = h3, e = h4;
      for (t = 0; t < 80; t++) {
        var f, k;
        if (t < 20) { f = (b & c) | (~b & d); k = 0x5a827999; }
        else if (t < 40) { f = b ^ c ^ d; k = 0x6ed9eba1; }
        else if (t < 60) { f = (b & c) | (b & d) | (c & d); k = 0x8f1bbcdc | 0; }
        else { f = b ^ c ^ d; k = 0xca62c1d6 | 0; }
        var tmp = (((a << 5) | (a >>> 27)) + f + e + k + w[t]) | 0;
        e = d; d = c; c = (b << 30) | (b >>> 2); b = a; a = tmp;
      }
      h0 = (h0 + a) | 0; h1 = (h1 + b) | 0; h2 = (h2 + c) | 0; h3 = (h3 + d) | 0; h4 = (h4 + e) | 0;
    }
    hh[0] = h0; hh[1] = h1; hh[2] = h2; hh[3] = h3; hh[4] = h4;
  }
  function sha1(bytes) {
    var hh = Int32Array.from(SHA1_INIT);
    sha1Blocks(hh, padBE(bytes, 64, 8));
    return wordsToBytes(hh, 5);
  }

  // SHA-2 constants are derived exactly (BigInt integer roots of the first primes) the first time they are needed.
  var sha2Constants = null;
  function isqrt(n) {
    var x = BigInt(Math.floor(Math.sqrt(Number(n)))), y;
    for (;;) { y = (x + n / x) >> 1n; if (y === x || y === x + 1n || y === x - 1n) break; x = y; }
    while (x * x > n) x -= 1n;
    while ((x + 1n) * (x + 1n) <= n) x += 1n;
    return x;
  }
  function icbrt(n) {
    var x = BigInt(Math.floor(Math.cbrt(Number(n)))), y;
    for (var i = 0; i < 200; i++) { y = (2n * x + n / (x * x)) / 3n; if (y === x) break; x = y; }
    while (x * x * x > n) x -= 1n;
    while ((x + 1n) * (x + 1n) * (x + 1n) <= n) x += 1n;
    return x;
  }
  function loadSha2Constants() {
    if (sha2Constants) return sha2Constants;
    var primes = [], candidate = 2;
    while (primes.length < 80) {
      var isPrime = true;
      for (var i = 0; i < primes.length && primes[i] * primes[i] <= candidate; i++) if (candidate % primes[i] === 0) { isPrime = false; break; }
      if (isPrime) primes.push(candidate);
      candidate++;
    }
    var mask64 = (1n << 64n) - 1n;
    var sqrtFrac = function (p) { return isqrt(BigInt(p) << 128n) & mask64; };
    var cbrtFrac = function (p) { return icbrt(BigInt(p) << 192n) & mask64; };
    var split = function (v) { return [Number(v >> 32n) | 0, Number(v & 0xffffffffn) | 0]; };
    var k512 = new Int32Array(160), init512 = new Int32Array(16), init384 = new Int32Array(16);
    var k256 = new Int32Array(64), init256 = new Int32Array(8), init224 = new Int32Array(8);
    for (var t = 0; t < 80; t++) {
      var kk = cbrtFrac(primes[t]), pair = split(kk);
      k512[t * 2] = pair[0]; k512[t * 2 + 1] = pair[1];
      if (t < 64) k256[t] = pair[0];
    }
    for (var h = 0; h < 8; h++) {
      var s1 = sqrtFrac(primes[h]), s2 = sqrtFrac(primes[h + 8]), p1 = split(s1), p2 = split(s2);
      init512[h * 2] = p1[0]; init512[h * 2 + 1] = p1[1];
      init384[h * 2] = p2[0]; init384[h * 2 + 1] = p2[1];
      init256[h] = p1[0];
      init224[h] = p2[1];
    }
    sha2Constants = { k256: k256, k512: k512, init256: init256, init224: init224, init512: init512, init384: init384 };
    return sha2Constants;
  }

  function sha256Blocks(hh, p) {
    var kt = loadSha2Constants().k256, w = new Int32Array(64);
    for (var o = 0; o < p.length; o += 64) {
      var t;
      for (t = 0; t < 16; t++) w[t] = (p[o + t * 4] << 24) | (p[o + t * 4 + 1] << 16) | (p[o + t * 4 + 2] << 8) | p[o + t * 4 + 3];
      for (t = 16; t < 64; t++) {
        var x15 = w[t - 15], x2 = w[t - 2];
        var s0 = ((x15 >>> 7) | (x15 << 25)) ^ ((x15 >>> 18) | (x15 << 14)) ^ (x15 >>> 3);
        var s1 = ((x2 >>> 17) | (x2 << 15)) ^ ((x2 >>> 19) | (x2 << 13)) ^ (x2 >>> 10);
        w[t] = (w[t - 16] + s0 + w[t - 7] + s1) | 0;
      }
      var a = hh[0], b = hh[1], c = hh[2], d = hh[3], e = hh[4], f = hh[5], g = hh[6], h = hh[7];
      for (t = 0; t < 64; t++) {
        var S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
        var t1 = (h + S1 + ((e & f) ^ (~e & g)) + kt[t] + w[t]) | 0;
        var S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
        var t2 = (S0 + ((a & b) ^ (a & c) ^ (b & c))) | 0;
        h = g; g = f; f = e; e = (d + t1) | 0; d = c; c = b; b = a; a = (t1 + t2) | 0;
      }
      hh[0] = (hh[0] + a) | 0; hh[1] = (hh[1] + b) | 0; hh[2] = (hh[2] + c) | 0; hh[3] = (hh[3] + d) | 0;
      hh[4] = (hh[4] + e) | 0; hh[5] = (hh[5] + f) | 0; hh[6] = (hh[6] + g) | 0; hh[7] = (hh[7] + h) | 0;
    }
  }
  function sha256Family(bytes, initial, outWords) {
    var hh = Int32Array.from(initial);
    sha256Blocks(hh, padBE(bytes, 64, 8));
    return wordsToBytes(hh, outWords);
  }
  function sha256(bytes) { return sha256Family(bytes, loadSha2Constants().init256, 8); }
  function sha224(bytes) { return sha256Family(bytes, loadSha2Constants().init224, 7); }

  // 64-bit lanes are (hi, lo) pairs of int32.
  function sha512Blocks(hh, p) {
    var kt = loadSha2Constants().k512, w = new Int32Array(160);
    for (var o = 0; o < p.length; o += 128) {
      var t;
      for (t = 0; t < 32; t++) w[t] = (p[o + t * 4] << 24) | (p[o + t * 4 + 1] << 16) | (p[o + t * 4 + 2] << 8) | p[o + t * 4 + 3];
      for (t = 16; t < 80; t++) {
        var h15 = w[(t - 15) * 2], l15 = w[(t - 15) * 2 + 1], h2 = w[(t - 2) * 2], l2 = w[(t - 2) * 2 + 1];
        var s0h = ((h15 >>> 1) | (l15 << 31)) ^ ((h15 >>> 8) | (l15 << 24)) ^ (h15 >>> 7);
        var s0l = ((l15 >>> 1) | (h15 << 31)) ^ ((l15 >>> 8) | (h15 << 24)) ^ ((l15 >>> 7) | (h15 << 25));
        var s1h = ((h2 >>> 19) | (l2 << 13)) ^ ((l2 >>> 29) | (h2 << 3)) ^ (h2 >>> 6);
        var s1l = ((l2 >>> 19) | (h2 << 13)) ^ ((h2 >>> 29) | (l2 << 3)) ^ ((l2 >>> 6) | (h2 << 26));
        var lo = (w[(t - 16) * 2 + 1] >>> 0) + (s0l >>> 0) + (w[(t - 7) * 2 + 1] >>> 0) + (s1l >>> 0);
        w[t * 2 + 1] = lo | 0;
        w[t * 2] = (w[(t - 16) * 2] + s0h + w[(t - 7) * 2] + s1h + Math.floor(lo / 4294967296)) | 0;
      }
      var ah = hh[0], al = hh[1], bh = hh[2], bl = hh[3], ch = hh[4], cl = hh[5], dh = hh[6], dl = hh[7];
      var eh = hh[8], el = hh[9], fh = hh[10], fl = hh[11], gh = hh[12], gl = hh[13], hhh = hh[14], hhl = hh[15];
      for (t = 0; t < 80; t++) {
        var S1h = ((eh >>> 14) | (el << 18)) ^ ((eh >>> 18) | (el << 14)) ^ ((el >>> 9) | (eh << 23));
        var S1l = ((el >>> 14) | (eh << 18)) ^ ((el >>> 18) | (eh << 14)) ^ ((eh >>> 9) | (el << 23));
        var chH = (eh & fh) ^ (~eh & gh), chL = (el & fl) ^ (~el & gl);
        var l1 = (hhl >>> 0) + (S1l >>> 0) + (chL >>> 0) + (kt[t * 2 + 1] >>> 0) + (w[t * 2 + 1] >>> 0);
        var t1l = l1 | 0;
        var t1h = (hhh + S1h + chH + kt[t * 2] + w[t * 2] + Math.floor(l1 / 4294967296)) | 0;
        var S0h = ((ah >>> 28) | (al << 4)) ^ ((al >>> 2) | (ah << 30)) ^ ((al >>> 7) | (ah << 25));
        var S0l = ((al >>> 28) | (ah << 4)) ^ ((ah >>> 2) | (al << 30)) ^ ((ah >>> 7) | (al << 25));
        var majH = (ah & bh) ^ (ah & ch) ^ (bh & ch), majL = (al & bl) ^ (al & cl) ^ (bl & cl);
        var l2s = (S0l >>> 0) + (majL >>> 0);
        var t2l = l2s | 0;
        var t2h = (S0h + majH + Math.floor(l2s / 4294967296)) | 0;
        hhh = gh; hhl = gl; gh = fh; gl = fl; fh = eh; fl = el;
        var ne = (dl >>> 0) + (t1l >>> 0);
        el = ne | 0; eh = (dh + t1h + Math.floor(ne / 4294967296)) | 0;
        dh = ch; dl = cl; ch = bh; cl = bl; bh = ah; bl = al;
        var na = (t1l >>> 0) + (t2l >>> 0);
        al = na | 0; ah = (t1h + t2h + Math.floor(na / 4294967296)) | 0;
      }
      var vars = [ah, al, bh, bl, ch, cl, dh, dl, eh, el, fh, fl, gh, gl, hhh, hhl];
      for (var i = 0; i < 16; i += 2) {
        var sum = (hh[i + 1] >>> 0) + (vars[i + 1] >>> 0);
        hh[i + 1] = sum | 0;
        hh[i] = (hh[i] + vars[i] + Math.floor(sum / 4294967296)) | 0;
      }
    }
  }
  function sha512Family(bytes, initial, outBytes) {
    var hh = Int32Array.from(initial);
    sha512Blocks(hh, padBE(bytes, 128, 16));
    return wordsToBytes(hh, 16).slice(0, outBytes);
  }
  function sha512(bytes) { return sha512Family(bytes, loadSha2Constants().init512, 64); }
  function sha384(bytes) { return sha512Family(bytes, loadSha2Constants().init384, 48); }

  // Big-endian Merkle-Damgard hashes also expose their block function so HMAC / PBKDF2 can reuse the key blocks.
  var HASHES = {
    MD5: { fn: md5, block: 64, size: 16 },
    SHA1: { fn: sha1, block: 64, size: 20, lengthBytes: 8, init: function () { return Int32Array.from(SHA1_INIT); }, blocks: sha1Blocks },
    SHA224: { fn: sha224, block: 64, size: 28, lengthBytes: 8, init: function () { return Int32Array.from(loadSha2Constants().init224); }, blocks: sha256Blocks },
    SHA256: { fn: sha256, block: 64, size: 32, lengthBytes: 8, init: function () { return Int32Array.from(loadSha2Constants().init256); }, blocks: sha256Blocks },
    SHA384: { fn: sha384, block: 128, size: 48, lengthBytes: 16, init: function () { return Int32Array.from(loadSha2Constants().init384); }, blocks: sha512Blocks },
    SHA512: { fn: sha512, block: 128, size: 64, lengthBytes: 16, init: function () { return Int32Array.from(loadSha2Constants().init512); }, blocks: sha512Blocks }
  };
  function hashKey(name) { return String(name).toUpperCase().replace(/-/g, ''); }
  function lookupHash(name) {
    var key = hashKey(name);
    return Object.prototype.hasOwnProperty.call(HASHES, key) ? HASHES[key] : null;
  }

  function hmacFactory(hash, keyBytes) {
    var key = keyBytes.length > hash.block ? hash.fn(keyBytes) : keyBytes.slice();
    while (key.length < hash.block) key.push(0);
    var ipad = [], opad = [];
    for (var i = 0; i < hash.block; i++) { ipad.push(key[i] ^ 0x36); opad.push(key[i] ^ 0x5c); }
    if (!hash.blocks) return function (message) { return hash.fn(opad.concat(hash.fn(ipad.concat(message)))); };
    var innerState = hash.init(), outerState = hash.init();
    hash.blocks(innerState, Uint8Array.from(ipad));
    hash.blocks(outerState, Uint8Array.from(opad));
    var finish = function (state, message) {
      var st = Int32Array.from(state);
      hash.blocks(st, padBE(message, hash.block, hash.lengthBytes, hash.block));
      return st;
    };
    var wordCount = hash.block === 64 ? 8 : 16;
    return function (message) {
      var inner = finish(innerState, message), digest = wordsToBytes(inner, wordCount).slice(0, hash.size);
      return wordsToBytes(finish(outerState, digest), wordCount).slice(0, hash.size);
    };
  }

  // ---- AES ---------------------------------------------------------------------------------------------------
  var aes = null;
  function aesTables() {
    if (aes) return aes;
    var sbox = new Uint8Array(256), inv = new Uint8Array(256), p = 1, q = 1, i;
    do {
      p = (p ^ (p << 1) ^ ((p & 0x80) ? 0x1b : 0)) & 0xff;
      q = (q ^ (q << 1)) & 0xff; q = (q ^ (q << 2)) & 0xff; q = (q ^ (q << 4)) & 0xff;
      if (q & 0x80) q ^= 0x09;
      var x = q ^ (((q << 1) | (q >> 7)) & 0xff) ^ (((q << 2) | (q >> 6)) & 0xff) ^ (((q << 3) | (q >> 5)) & 0xff) ^ (((q << 4) | (q >> 4)) & 0xff);
      sbox[p] = (x ^ 0x63) & 0xff;
    } while (p !== 1);
    sbox[0] = 0x63;
    for (i = 0; i < 256; i++) inv[sbox[i]] = i;
    var xtime = function (v) { return ((v << 1) ^ ((v & 0x80) ? 0x1b : 0)) & 0xff; };
    var mul = function (a, b) {
      var r = 0;
      while (b) { if (b & 1) r ^= a; a = xtime(a); b >>= 1; }
      return r;
    };
    var m = {};
    [1, 2, 3, 9, 11, 13, 14].forEach(function (c) {
      var table = new Uint8Array(256);
      for (var v = 0; v < 256; v++) table[v] = mul(v, c);
      m[c] = table;
    });
    aes = { sbox: sbox, inv: inv, m: m };
    return aes;
  }
  function aesCipher(key) {
    var T = aesTables(), sbox = T.sbox, m = T.m, nk = key.length / 4, rounds = nk + 6, total = 4 * (rounds + 1);
    var rk = new Uint8Array(total * 4), i, j, rcon = 1;
    for (i = 0; i < key.length; i++) rk[i] = key[i];
    for (i = nk; i < total; i++) {
      var t0 = rk[4 * (i - 1)], t1 = rk[4 * (i - 1) + 1], t2 = rk[4 * (i - 1) + 2], t3 = rk[4 * (i - 1) + 3];
      if (i % nk === 0) {
        var r = t0;
        t0 = sbox[t1] ^ rcon; t1 = sbox[t2]; t2 = sbox[t3]; t3 = sbox[r];
        rcon = ((rcon << 1) ^ ((rcon & 0x80) ? 0x1b : 0)) & 0xff;
      } else if (nk > 6 && i % nk === 4) {
        t0 = sbox[t0]; t1 = sbox[t1]; t2 = sbox[t2]; t3 = sbox[t3];
      }
      rk[4 * i] = rk[4 * (i - nk)] ^ t0; rk[4 * i + 1] = rk[4 * (i - nk) + 1] ^ t1;
      rk[4 * i + 2] = rk[4 * (i - nk) + 2] ^ t2; rk[4 * i + 3] = rk[4 * (i - nk) + 3] ^ t3;
    }
    function addKey(s, round) { for (var n = 0; n < 16; n++) s[n] ^= rk[round * 16 + n]; }
    function shiftRows(s) {
      var t;
      t = s[1]; s[1] = s[5]; s[5] = s[9]; s[9] = s[13]; s[13] = t;
      t = s[2]; s[2] = s[10]; s[10] = t; t = s[6]; s[6] = s[14]; s[14] = t;
      t = s[15]; s[15] = s[11]; s[11] = s[7]; s[7] = s[3]; s[3] = t;
    }
    function invShiftRows(s) {
      var t;
      t = s[13]; s[13] = s[9]; s[9] = s[5]; s[5] = s[1]; s[1] = t;
      t = s[2]; s[2] = s[10]; s[10] = t; t = s[6]; s[6] = s[14]; s[14] = t;
      t = s[3]; s[3] = s[7]; s[7] = s[11]; s[11] = s[15]; s[15] = t;
    }
    function mix(s, c0, c1, c2, c3) {
      var m0 = m[c0], m1 = m[c1], m2 = m[c2], m3 = m[c3];
      for (var col = 0; col < 16; col += 4) {
        var a = s[col], b = s[col + 1], c = s[col + 2], d = s[col + 3];
        s[col] = m0[a] ^ m1[b] ^ m2[c] ^ m3[d];
        s[col + 1] = m3[a] ^ m0[b] ^ m1[c] ^ m2[d];
        s[col + 2] = m2[a] ^ m3[b] ^ m0[c] ^ m1[d];
        s[col + 3] = m1[a] ^ m2[b] ^ m3[c] ^ m0[d];
      }
    }
    return {
      size: 16,
      encrypt: function (block) {
        var s = Uint8Array.from(block), round, n;
        addKey(s, 0);
        for (round = 1; round < rounds; round++) {
          for (n = 0; n < 16; n++) s[n] = sbox[s[n]];
          shiftRows(s);
          mix(s, 2, 3, 1, 1);
          addKey(s, round);
        }
        for (n = 0; n < 16; n++) s[n] = sbox[s[n]];
        shiftRows(s);
        addKey(s, rounds);
        return Array.from(s);
      },
      decrypt: function (block) {
        var s = Uint8Array.from(block), round, n;
        addKey(s, rounds);
        for (round = rounds - 1; round >= 1; round--) {
          invShiftRows(s);
          for (n = 0; n < 16; n++) s[n] = T.inv[s[n]];
          addKey(s, round);
          mix(s, 14, 11, 13, 9);
        }
        invShiftRows(s);
        for (n = 0; n < 16; n++) s[n] = T.inv[s[n]];
        addKey(s, 0);
        return Array.from(s);
      }
    };
  }

  // ---- DES / 3DES (EDE, three keys; a single DES key runs as K||K||K) ----------------------------------------------
  var IP = [58, 50, 42, 34, 26, 18, 10, 2, 60, 52, 44, 36, 28, 20, 12, 4, 62, 54, 46, 38, 30, 22, 14, 6, 64, 56, 48, 40, 32, 24, 16, 8,
    57, 49, 41, 33, 25, 17, 9, 1, 59, 51, 43, 35, 27, 19, 11, 3, 61, 53, 45, 37, 29, 21, 13, 5, 63, 55, 47, 39, 31, 23, 15, 7];
  var DES_E = [32, 1, 2, 3, 4, 5, 4, 5, 6, 7, 8, 9, 8, 9, 10, 11, 12, 13, 12, 13, 14, 15, 16, 17,
    16, 17, 18, 19, 20, 21, 20, 21, 22, 23, 24, 25, 24, 25, 26, 27, 28, 29, 28, 29, 30, 31, 32, 1];
  var DES_P = [16, 7, 20, 21, 29, 12, 28, 17, 1, 15, 23, 26, 5, 18, 31, 10, 2, 8, 24, 14, 32, 27, 3, 9, 19, 13, 30, 6, 22, 11, 4, 25];
  var PC1 = [57, 49, 41, 33, 25, 17, 9, 1, 58, 50, 42, 34, 26, 18, 10, 2, 59, 51, 43, 35, 27, 19, 11, 3, 60, 52, 44, 36,
    63, 55, 47, 39, 31, 23, 15, 7, 62, 54, 46, 38, 30, 22, 14, 6, 61, 53, 45, 37, 29, 21, 13, 5, 28, 20, 12, 4];
  var PC2 = [14, 17, 11, 24, 1, 5, 3, 28, 15, 6, 21, 10, 23, 19, 12, 4, 26, 8, 16, 7, 27, 20, 13, 2,
    41, 52, 31, 37, 47, 55, 30, 40, 51, 45, 33, 48, 44, 49, 39, 56, 34, 53, 46, 42, 50, 36, 29, 32];
  var DES_SHIFTS = [1, 1, 2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1];
  var SBOXES = [
    [14, 4, 13, 1, 2, 15, 11, 8, 3, 10, 6, 12, 5, 9, 0, 7, 0, 15, 7, 4, 14, 2, 13, 1, 10, 6, 12, 11, 9, 5, 3, 8,
      4, 1, 14, 8, 13, 6, 2, 11, 15, 12, 9, 7, 3, 10, 5, 0, 15, 12, 8, 2, 4, 9, 1, 7, 5, 11, 3, 14, 10, 0, 6, 13],
    [15, 1, 8, 14, 6, 11, 3, 4, 9, 7, 2, 13, 12, 0, 5, 10, 3, 13, 4, 7, 15, 2, 8, 14, 12, 0, 1, 10, 6, 9, 11, 5,
      0, 14, 7, 11, 10, 4, 13, 1, 5, 8, 12, 6, 9, 3, 2, 15, 13, 8, 10, 1, 3, 15, 4, 2, 11, 6, 7, 12, 0, 5, 14, 9],
    [10, 0, 9, 14, 6, 3, 15, 5, 1, 13, 12, 7, 11, 4, 2, 8, 13, 7, 0, 9, 3, 4, 6, 10, 2, 8, 5, 14, 12, 11, 15, 1,
      13, 6, 4, 9, 8, 15, 3, 0, 11, 1, 2, 12, 5, 10, 14, 7, 1, 10, 13, 0, 6, 9, 8, 7, 4, 15, 14, 3, 11, 5, 2, 12],
    [7, 13, 14, 3, 0, 6, 9, 10, 1, 2, 8, 5, 11, 12, 4, 15, 13, 8, 11, 5, 6, 15, 0, 3, 4, 7, 2, 12, 1, 10, 14, 9,
      10, 6, 9, 0, 12, 11, 7, 13, 15, 1, 3, 14, 5, 2, 8, 4, 3, 15, 0, 6, 10, 1, 13, 8, 9, 4, 5, 11, 12, 7, 2, 14],
    [2, 12, 4, 1, 7, 10, 11, 6, 8, 5, 3, 15, 13, 0, 14, 9, 14, 11, 2, 12, 4, 7, 13, 1, 5, 0, 15, 10, 3, 9, 8, 6,
      4, 2, 1, 11, 10, 13, 7, 8, 15, 9, 12, 5, 6, 3, 0, 14, 11, 8, 12, 7, 1, 14, 2, 13, 6, 15, 0, 9, 10, 4, 5, 3],
    [12, 1, 10, 15, 9, 2, 6, 8, 0, 13, 3, 4, 14, 7, 5, 11, 10, 15, 4, 2, 7, 12, 9, 5, 6, 1, 13, 14, 0, 11, 3, 8,
      9, 14, 15, 5, 2, 8, 12, 3, 7, 0, 4, 10, 1, 13, 11, 6, 4, 3, 2, 12, 9, 5, 15, 10, 11, 14, 1, 7, 6, 0, 8, 13],
    [4, 11, 2, 14, 15, 0, 8, 13, 3, 12, 9, 7, 5, 10, 6, 1, 13, 0, 11, 7, 4, 9, 1, 10, 14, 3, 5, 12, 2, 15, 8, 6,
      1, 4, 11, 13, 12, 3, 7, 14, 10, 15, 6, 8, 0, 5, 9, 2, 6, 11, 13, 8, 1, 4, 10, 7, 9, 5, 0, 15, 14, 2, 3, 12],
    [13, 2, 8, 4, 6, 15, 11, 1, 10, 9, 3, 14, 5, 0, 12, 7, 1, 15, 13, 8, 10, 3, 7, 4, 12, 5, 6, 11, 0, 14, 9, 2,
      7, 11, 4, 1, 9, 12, 14, 2, 0, 6, 10, 13, 15, 3, 5, 8, 2, 1, 14, 7, 4, 10, 8, 13, 15, 12, 9, 0, 3, 5, 6, 11]
  ];
  var FP = null;
  function toBits(bytes) {
    var bits = new Uint8Array(bytes.length * 8);
    for (var i = 0; i < bytes.length; i++) for (var j = 0; j < 8; j++) bits[i * 8 + j] = (bytes[i] >> (7 - j)) & 1;
    return bits;
  }
  function fromBits(bits) {
    var out = new Array(bits.length / 8);
    for (var i = 0; i < out.length; i++) {
      var v = 0;
      for (var j = 0; j < 8; j++) v = (v << 1) | bits[i * 8 + j];
      out[i] = v;
    }
    return out;
  }
  function permute(bits, table) {
    var out = new Uint8Array(table.length);
    for (var i = 0; i < table.length; i++) out[i] = bits[table[i] - 1];
    return out;
  }
  function desSubkeys(key8) {
    var cd = permute(toBits(key8), PC1), keys = [];
    var c = Array.prototype.slice.call(cd, 0, 28), d = Array.prototype.slice.call(cd, 28, 56);
    for (var round = 0; round < 16; round++) {
      for (var s = 0; s < DES_SHIFTS[round]; s++) { c.push(c.shift()); d.push(d.shift()); }
      keys.push(permute(c.concat(d), PC2));
    }
    return keys;
  }
  function desBlock(block, subkeys, decrypt) {
    if (!FP) { FP = new Array(64); for (var n = 0; n < 64; n++) FP[IP[n] - 1] = n + 1; }
    var bits = permute(toBits(block), IP), l = bits.subarray(0, 32), r = bits.subarray(32, 64);
    for (var round = 0; round < 16; round++) {
      var k = subkeys[decrypt ? 15 - round : round], e = permute(r, DES_E), f = new Uint8Array(32), i, j;
      for (i = 0; i < 48; i++) e[i] ^= k[i];
      for (i = 0; i < 8; i++) {
        var o = i * 6, row = (e[o] << 1) | e[o + 5], col = (e[o + 1] << 3) | (e[o + 2] << 2) | (e[o + 3] << 1) | e[o + 4];
        var v = SBOXES[i][row * 16 + col];
        for (j = 0; j < 4; j++) f[i * 4 + j] = (v >> (3 - j)) & 1;
      }
      var pf = permute(f, DES_P), next = new Uint8Array(32);
      for (i = 0; i < 32; i++) next[i] = l[i] ^ pf[i];
      l = r; r = next;
    }
    var pre = new Uint8Array(64);
    pre.set(r, 0); pre.set(l, 32);
    return fromBits(permute(pre, FP));
  }
  function tripleDesCipher(key) {
    var k1 = desSubkeys(key.slice(0, 8)), k2 = desSubkeys(key.slice(8, 16)), k3 = desSubkeys(key.slice(16, 24));
    return {
      size: 8,
      encrypt: function (block) { return desBlock(desBlock(desBlock(block, k1, false), k2, true), k3, false); },
      decrypt: function (block) { return desBlock(desBlock(desBlock(block, k3, true), k2, false), k1, true); }
    };
  }

  // ---- modes (padding is the caller's business, like the App bridge: NoPadding) ------------------------------------
  function xorInto(data, offset, stream, length) {
    var out = [];
    for (var i = 0; i < length; i++) out.push(data[offset + i] ^ stream[i]);
    return out;
  }
  function runMode(cipher, mode, encrypt, iv, data) {
    var size = cipher.size, out = [], i, block;
    if (mode === 'ECB' || mode === 'CBC') {
      var prev = iv;
      for (i = 0; i < data.length; i += size) {
        block = data.slice(i, i + size);
        if (mode === 'ECB') {
          out = out.concat(encrypt ? cipher.encrypt(block) : cipher.decrypt(block));
        } else if (encrypt) {
          prev = cipher.encrypt(xorInto(block, 0, prev, size));
          out = out.concat(prev);
        } else {
          out = out.concat(xorInto(cipher.decrypt(block), 0, prev, size));
          prev = block;
        }
      }
      return out;
    }
    var feedback = iv.slice();
    if (mode === 'CFB') {
      for (i = 0; i < data.length; i += size) {
        var n = Math.min(size, data.length - i), keystream = cipher.encrypt(feedback), chunk = xorInto(data, i, keystream, n);
        out = out.concat(chunk);
        if (n === size) feedback = encrypt ? chunk : data.slice(i, i + size);
      }
      return out;
    }
    if (mode === 'OFB') {
      for (i = 0; i < data.length; i += size) {
        feedback = cipher.encrypt(feedback);
        out = out.concat(xorInto(data, i, feedback, Math.min(size, data.length - i)));
      }
      return out;
    }
    var counter = iv.slice(); // CTR: big-endian increment over the whole block
    for (i = 0; i < data.length; i += size) {
      out = out.concat(xorInto(data, i, cipher.encrypt(counter), Math.min(size, data.length - i)));
      for (var pos = size - 1; pos >= 0; pos--) { counter[pos] = (counter[pos] + 1) & 255; if (counter[pos] !== 0) break; }
    }
    return out;
  }

  // ---- natives: hex in, hex out, failures come back as "!" + reason (same contract as the Node / Python bridges) ----
  function cipherHex(operation, algorithm, mode, keyHex, ivHex, dataHex) {
    var key = hexBytes(keyHex), ivRaw = hexBytes(ivHex), data = hexBytes(dataHex);
    if (!key || !ivRaw || !data) return '!invalid hex';
    var alg = String(algorithm).toUpperCase(), size, makeCipher;
    if (alg === 'AES') {
      if (key.length !== 16 && key.length !== 24 && key.length !== 32) return '!Invalid key length';
      size = 16;
      makeCipher = function () { return aesCipher(key); };
    } else if (alg === 'DES') {
      if (key.length !== 8) return '!Invalid key length';
      size = 8;
      makeCipher = function () { return tripleDesCipher(key.concat(key, key)); };
    } else if (alg === '3DES') {
      if (key.length !== 24) return '!Invalid key length';
      size = 8;
      makeCipher = function () { return tripleDesCipher(key); };
    } else {
      return '!unsupported algorithm';
    }
    var modeName = String(mode).toUpperCase(), needsAligned = true;
    if (modeName === 'CBC' || modeName === 'ECB') needsAligned = true;
    else if (modeName === 'CFB' || modeName === 'OFB' || modeName === 'CTR') needsAligned = false;
    else return '!unsupported mode';
    if (alg !== 'AES' && modeName === 'CTR') return '!unsupported mode';
    if (needsAligned && data.length % size !== 0) return '!data not block aligned';
    if (data.length === 0) return '';
    var iv = ivRaw.slice(0, size);
    while (iv.length < size) iv.push(0);
    try {
      return toHex(runMode(makeCipher(), modeName, operation === 'e', iv, data));
    } catch (error) {
      return '!cipher init failed';
    }
  }
  function digestHex(algorithm, dataHex) {
    var data = hexBytes(dataHex);
    if (!data) return '!invalid hex';
    var hash = lookupHash(algorithm);
    if (!hash) return '!unsupported algorithm';
    return toHex(hash.fn(data));
  }
  function hmacHex(algorithm, keyHex, dataHex) {
    var key = hexBytes(keyHex), data = hexBytes(dataHex);
    if (!key || !data) return '!invalid hex';
    var hash = lookupHash(algorithm);
    if (!hash) return '!unsupported algorithm';
    return toHex(hmacFactory(hash, key)(data));
  }
  function randomHex(byteCount) {
    var count = Math.trunc(Number(byteCount));
    if (!isFinite(count) || count < 0 || count > 1024) return '!invalid length';
    var out = [];
    for (var i = 0; i < count; i++) out.push(Math.floor(Math.random() * 256));
    return toHex(out);
  }
  function pbkdf2Hex(hasher, passwordHex, saltHex, iterations, keyBytes) {
    var password = hexBytes(passwordHex), salt = hexBytes(saltHex);
    if (!password || !salt) return '!invalid hex';
    var key = hashKey(hasher), hash = lookupHash(hasher);
    if (!hash || key === 'MD5') return '!unsupported hasher';
    var size = Math.trunc(Number(keyBytes)), rounds = Math.max(1, Math.min(Math.trunc(Number(iterations)), 2147483647));
    if (!isFinite(size) || !isFinite(rounds)) return '!invalid key size';
    if (size <= 0 || size > 1024) return '!invalid key size';
    try {
      var prf = hmacFactory(hash, password), out = [];
      for (var block = 1; out.length < size; block++) {
        var u = prf(salt.concat([(block >>> 24) & 255, (block >>> 16) & 255, (block >>> 8) & 255, block & 255]));
        var acc = u.slice();
        for (var round = 1; round < rounds; round++) {
          u = prf(u);
          for (var i = 0; i < acc.length; i++) acc[i] ^= u[i];
        }
        out = out.concat(acc);
      }
      return toHex(out.slice(0, size));
    } catch (error) {
      return '!pbkdf2 failed';
    }
  }

  // ---- App globals: btoa / atob / md5 / sha256 -------------------------------------------------------------------
  // Web semantics on binary strings (JSEngine.webBtoa / webAtob); UTF-8 only when a character is above 0xFF.
  root.btoa = function (value) {
    var text = textOf(value), bytes = [], i;
    for (i = 0; i < text.length && text.charCodeAt(i) <= 255; i++) bytes.push(text.charCodeAt(i));
    return b64Encode(bytes.length === text.length ? bytes : utf8Bytes(text));
  };
  root.atob = function (value) {
    var raw = textOf(value), bytes, i, out;
    var compact = raw.replace(/\s+/g, '');
    while (compact.length % 4 > 1) compact += '=';
    bytes = b64DecodeStrict(compact);
    if (bytes === null) return raw;
    out = '';
    for (i = 0; i < bytes.length; i++) out += String.fromCharCode(bytes[i]);
    return out;
  };
  root.md5 = function (value) { return toHex(md5(utf8Bytes(textOf(value)))); };
  root.sha256 = function (value) { return toHex(sha256(utf8Bytes(textOf(value)))); };
  root.__readoriCryptoJSCipher = cipherHex;
  root.__readoriCryptoJSDigest = digestHex;
  root.__readoriCryptoJSHmac = hmacHex;
  root.__readoriCryptoJSRandom = randomHex;
  root.__readoriCryptoJSPBKDF2 = pbkdf2Hex;

  // ---- blocked-interaction log: QuickJS cannot call back into Python while a time limit is set, so the runtime
  // collects the kinds here and the validator drains them after each evaluation.
  root.__readoriSuppressedInteractionLog = [];
  root.__readoriRecordSuppressedInteraction = function (kind) {
    var name = String(kind);
    if (root.__readoriSuppressedInteractionLog.indexOf(name) < 0) root.__readoriSuppressedInteractionLog.push(name);
    return '';
  };
})();
"""

# ---------------------------------------------------------------------------
# 结论
# ---------------------------------------------------------------------------

_LEGACY_STATUS_GROUPS = frozenset({
    "✅ 验证通过", "✅验证通过", "⚠️ 抓取异常", "⚠️ 详情异常", "⚠️ 正文异常", "❌ 无法访问", "❌无法访问",
})


GROUP_SEPARATORS = r"[,;，；]"  # BookSourceService.bookSourceGroupNames
STATUS_GROUPS = _LEGACY_STATUS_GROUPS | {"校验超时", "搜索链接规则为空", "发现规则为空"}


def group_names(raw: Any) -> list[str]:
    """BookSourceService.bookSourceGroupNames：拆成分组名，去空格、去空、去重，保持原顺序。"""
    parts = re.split(GROUP_SEPARATORS, raw) if isinstance(raw, str) else []
    return list(dict.fromkeys(part.strip() for part in parts if part.strip()))


def is_validation_group(name: str) -> bool:
    """校验写进来的状态分组（App `mergingValidationGroups` 会清掉的那些）。"""
    return "失效" in name or name in STATUS_GROUPS


def without_validation_marks(source: dict[str, Any]) -> dict[str, Any]:
    """R339（BookSourceService.removingValidationMarks）：去掉校验写进来的分组（含「失效」、「校验超时」、「…规则为空」）和 `// Error:` 注释块。
    用户自己的分组和备注保留；没有这些内容时原样返回。"""
    cleaned = source
    groups = source.get("bookSourceGroup")
    if isinstance(groups, str):
        names = [part.strip() for part in re.split(GROUP_SEPARATORS, groups) if part.strip()]
        kept = [name for name in names if not is_validation_group(name)]
        if kept != names:
            cleaned = {**cleaned, "bookSourceGroup": ",".join(kept)}
    comment = source.get("bookSourceComment")
    if isinstance(comment, str) and "// Error: " in comment:
        blocks = [block for block in comment.split("\n\n") if not block.strip().startswith("// Error: ")]
        cleaned = {**cleaned, "bookSourceComment": "\n\n".join(blocks).strip()}
    return cleaned


def app_verdict(detail: dict[str, Any], passed: bool) -> str:
    """`"pass" | "readable" | "invalid" | "needsInteraction" | "needsAppCheck" | "timeout"`。

    `detail["discoveryFailure"]`（搜索到正文都通过、只有发现出错）→ readable，不算失败；passed → pass；failureReason 含 timeout → timeout；运行时记录到被拦下的交互、且拦截之前没有真实失败 → needsInteraction；
    `detail["appOnlyReasons"]` 非空（电脑端无法得出与 App 相同的结论）→ needsAppCheck，不算通过也不算失效；其余 → invalid。
    """
    if isinstance((detail or {}).get("discoveryFailure"), dict):
        return "readable"
    if passed:
        return "pass"
    detail = detail or {}
    if "timeout" in str(detail.get("failureReason") or "").lower():
        return "timeout"
    if detail.get("suppressedInteractions") and not detail.get("failureBeforeInteraction"):
        return "needsInteraction"
    if detail.get("appOnlyReasons"):
        return "needsAppCheck"
    return "invalid"
