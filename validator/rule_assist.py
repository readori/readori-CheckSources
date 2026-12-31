"""R344: what the rule boxes suggest and what they warn about -- one table and one checker for every window.

``SYNTAX`` lists only forms that both the App (``Readori/Core/Engine/RuleType.swift``, ``RuleEvaluator.swift``) and this
tool's evaluator run.  Every entry carries an example for ``SAMPLE_HTML`` / ``SAMPLE_JSON`` and the text it gives; the tests
run each one, so nothing is suggested that does not work.

``check`` looks at one rule without a page, ``check_result`` at what it gave on one.  Both only advise: an issue is
``{"code", "level": "bad" | "warn", "text", "fix"?: {"label", "rule"}}``.
"""

from __future__ import annotations

import difflib
import json
import re
from typing import Any
from urllib.parse import unquote, urlsplit

try:  # package import (CLI / PyInstaller) or top-level import (scripts / tests)
    from . import app_xpath, debug_trace, icu_regex, rule_tester  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover - exercised only outside the package
    import debug_trace  # type: ignore[no-redef]
    import app_xpath  # type: ignore[no-redef]
    import icu_regex  # type: ignore[no-redef]
    import rule_tester  # type: ignore[no-redef]

SAMPLE_URL = "https://books.example.test/list/1.html"
SAMPLE_HTML = """<html><head><meta property="og:title" content="山海旧事"></head><body>
<h1 id="title" class="name">山海旧事</h1>
<div class="info"><p class="author">作者：<b>林一</b></p><img class="cover" src="/c/1.jpg" data-original="/big/1.jpg"></div>
<ul class="list"><li><a href="/book/1/1.html">第一章 渡口</a><i>昨天</i></li><li><a href="/book/1/2.html">第二章 夜雨</a><i>今天</i></li>
<li><a href="/book/1/3.html">第三章 远山</a><i>今天</i></li></ul>
<div id="content"><p>风从渡口吹来。</p>他没有回头。<script>ad()</script></div>
<select id="pages"><option value="/list/2.html">2</option></select>
<a class="next" href="/list/2.html">下一页</a></body></html>"""
SAMPLE_JSON = '{"data":{"total":2,"list":[{"id":7,"name":"山海旧事","author":"林一"},{"id":8,"name":"远山","author":"周二"}]}}'

ITEM_KINDS = ("string", "url", "urlList", "content")
RULE_KINDS = ("list",) + ITEM_KINDS
LINK_KINDS = ("url", "urlList")
TEXT_KINDS = ("string", "content")

# where: start = first thing of a rule or of a part after && || %%; end = after a selector; index = after a class. / tag. / id. step;
# op = between parts; any = anywhere.  back: how far the caret goes back into the inserted text.
# (id, where, kinds, insert, back, label, what it does, example, field of the example, sample, result)
_TABLE: tuple[tuple[Any, ...], ...] = (
    ("class", "start", RULE_KINDS, "class.", 0, "class.名字", "按 class 找", "class.author@text", "ruleBookInfo.author", "html", "作者：林一"),
    ("id", "start", RULE_KINDS, "id.", 0, "id.名字", "按 id 找", "id.title@text", "ruleBookInfo.name", "html", "山海旧事"),
    ("tag", "start", RULE_KINDS, "tag.", 0, "tag.标签", "按标签找", "tag.h1@text", "ruleBookInfo.name", "html", "山海旧事"),
    ("text", "start", LINK_KINDS, "text.", 0, "text.文字", "找写着这几个字的链接", "text.下一页@href", "ruleToc.nextTocUrl", "html", "https://books.example.test/list/2.html"),
    ("css", "start", RULE_KINDS, "@css:", 0, "@css:选择器", "标准 CSS 选择器，取值写在最后一个 @ 后面", "@css:.info > p b@text", "ruleBookInfo.author", "html", "林一"),
    ("xpath", "start", RULE_KINDS, "@XPath:", 0, "@XPath:路径", "XPath，也可以直接以 // 开头", "@XPath://h1/text()", "ruleBookInfo.name", "html", "山海旧事"),
    ("xpathBare", "start", RULE_KINDS, "//", 0, "//路径", "XPath", "//img/@src", "ruleBookInfo.coverUrl", "html", "https://books.example.test/c/1.jpg"),
    ("json", "start", RULE_KINDS, "$.", 0, "$.字段", "接口返回 JSON 时用", "$.data.list[1].name", "ruleBookInfo.name", "json", "远山"),
    ("jsonAll", "start", ("list",), "$..", 0, "$..字段", "JSON 里不管在第几层，都找出来", "$..list[*]", "ruleSearch.bookList", "json", '{"id": 7, "name": "山海旧事", "author": "林一"}'),
    ("js", "start", RULE_KINDS, "@js:", 0, "@js:脚本", "用脚本处理，result 是上一步的结果", "tag.h1@text\n@js:result + \"（全本）\"", "ruleBookInfo.name", "html", "山海旧事（全本）"),
    ("jsTag", "start", RULE_KINDS, "<js></js>", 5, "<js>脚本</js>", "夹在规则中间的脚本", "tag.h1@text<js>result.length</js>", "ruleBookInfo.name", "html", "4"),
    ("reverse", "start", ("list",), "-", 0, "-规则", "把列表倒过来，用在新章节排在前面的目录", "-class.list@tag.li", "ruleToc.chapterList", "html", '<li><a href="/book/1/3.html">第三章 远山</a><i>今天</i></li>'),
    ("allInOne", "start", ("list",), ":", 0, ":正则", "用一条正则切出列表，字段里用 $1、$2 取分组", ":href=\"(/book[^\"]+)\">([^<]+)", "ruleToc.chapterList", "html", 'href="/book/1/1.html">第一章 渡口'),

    ("attrHref", "end", LINK_KINDS, "@href", 0, "@href", "链接地址", "class.next@href", "ruleToc.nextTocUrl", "html", "https://books.example.test/list/2.html"),
    ("attrSrc", "end", LINK_KINDS, "@src", 0, "@src", "图片地址", "class.cover@src", "ruleBookInfo.coverUrl", "html", "https://books.example.test/c/1.jpg"),
    ("attrLazy", "end", LINK_KINDS, "@data-original", 0, "@data-original", "延迟加载的图片地址；任何属性都可以这样写", "class.cover@data-original", "ruleBookInfo.coverUrl", "html", "https://books.example.test/big/1.jpg"),
    ("attrText", "end", TEXT_KINDS, "@text", 0, "@text", "全部文字，包括里面的标签", "class.author@text", "ruleBookInfo.author", "html", "作者：林一"),
    ("attrOwn", "end", TEXT_KINDS, "@ownText", 0, "@ownText", "只要自己的文字，不含里面的标签", "class.author@ownText", "ruleBookInfo.author", "html", "作者："),
    ("attrNodes", "end", TEXT_KINDS, "@textNodes", 0, "@textNodes", "自己的文字，一段一行", "id.content@textNodes", "ruleBookInfo.intro", "html", "他没有回头。"),
    ("attrHtml", "end", TEXT_KINDS, "@html", 0, "@html", "保留段落和图片，去掉脚本；正文一般用它", "id.content@html", "ruleContent.content", "html", '<div id="content"><p>风从渡口吹来。</p>他没有回头。</div>'),
    ("attrAll", "end", TEXT_KINDS, "@all", 0, "@all", "整段网页代码，脚本也在", "tag.i.0@all", "ruleBookInfo.kind", "html", "<i>昨天</i>"),
    ("attrContent", "end", ("string", "url"), "@content", 0, "@content", "网页信息标签的内容", "@css:meta[property=\"og:title\"]@content", "ruleBookInfo.name", "html", "山海旧事"),
    ("attrValue", "end", LINK_KINDS, "@value", 0, "@value", "下拉框选项的值", "id.pages@tag.option@value", "ruleToc.nextTocUrl", "html", "https://books.example.test/list/2.html"),

    ("indexFirst", "index", RULE_KINDS, ".0", 0, ".0", "第 1 个，从 0 数起", "tag.li.0@tag.a@text", "ruleBookInfo.lastChapter", "html", "第一章 渡口"),
    ("indexLast", "index", RULE_KINDS, ".-1", 0, ".-1", "最后一个", "tag.li.-1@tag.a@text", "ruleBookInfo.lastChapter", "html", "第三章 远山"),
    ("indexNot", "index", RULE_KINDS, "!0", 0, "!0", "去掉第 1 个，其余都要", "tag.li!0@tag.a@text", "ruleBookInfo.intro", "html", "第二章 夜雨\n第三章 远山"),
    ("indexRange", "index", RULE_KINDS, "[0:1]", 0, "[0:1]", "第 1 个到第 2 个，两头都算", "tag.li[0:1]@tag.a@text", "ruleBookInfo.intro", "html", "第一章 渡口\n第二章 夜雨"),
    ("indexEnd", "index", RULE_KINDS, "[-1]", 0, "[-1]", "最后一个", "tag.li[-1]@tag.a@text", "ruleBookInfo.lastChapter", "html", "第三章 远山"),

    ("or", "op", RULE_KINDS, "||", 0, "规则 || 规则", "前面取不到才用后面的", "class.missing@text||tag.h1@text", "ruleBookInfo.name", "html", "山海旧事"),
    ("and", "op", RULE_KINDS, "&&", 0, "规则 && 规则", "几条都取，接在一起", "tag.h1@text&&class.author@text", "ruleBookInfo.kind", "html", "山海旧事\n作者：林一"),
    ("zip", "op", RULE_KINDS, "%%", 0, "规则 %% 规则", "几条的结果轮流排", "tag.li@tag.a@text%%tag.li@tag.i@text", "ruleBookInfo.intro", "html", "第一章 渡口\n昨天\n第二章 夜雨\n今天\n第三章 远山\n今天"),
    ("replace", "op", ITEM_KINDS, "##", 0, "##正则##换成", "替换；不写「换成」就是删掉", "class.author@text##作者：", "ruleBookInfo.author", "html", "林一"),
    ("replaceFirst", "op", ITEM_KINDS, "###", 0, "##正则##换成###", "只取第一处匹配，换好后作为结果", "class.next@href##.*/(\\d+)\\.html##$1###", "ruleBookInfo.wordCount", "html", "2"),

    ("template", "any", ITEM_KINDS, "{{}}", 2, "{{规则或脚本}}", "把取到的内容拼进文字里；规则以 $. 或 @@ 开头", "/book/{{$.data.list[0].id}}/", "ruleBookInfo.tocUrl", "json", "https://books.example.test/book/7/"),
    ("put", "any", RULE_KINDS, "@put:{}", 1, "@put:{名字:规则}", "记下一个值，后面的规则用 @get 取", "@put:{n:tag.h1@text}@get:{n}", "ruleBookInfo.name", "html", "山海旧事"),
    ("get", "any", RULE_KINDS, "@get:{}", 1, "@get:{名字}", "取 @put 记下的值", "@put:{a:class.author@ownText}@get:{a}", "ruleBookInfo.author", "html", "作者："),

    ("key", "any", ("search",), "{{key}}", 0, "{{key}}", "用户搜索的词", "/s?q={{key}}", "searchUrl", "", "https://books.example.test/s?q=abc"),
    ("page", "any", ("search", "explore"), "{{page}}", 0, "{{page}}", "第几页，从 1 开始", "/s?q={{key}}&p={{page}}", "searchUrl", "", "https://books.example.test/s?q=abc&p=1"),
    ("pageFirst", "any", ("search", "explore"), "<,{{page}}>", 0, "<第一页,其他页>", "第一页的地址和后面几页不一样时用", "/s/{{key}}<,_{{page}}>.html", "searchUrl", "", "https://books.example.test/s/abc.html"),
    ("charset", "any", ("search", "explore"), ',{"charset":"gbk"}', 0, ',{"charset":"gbk"}', "GBK 网站：关键词按 GBK 编码", '/s?q={{key}},{"charset":"gbk"}', "searchUrl", "", "https://books.example.test/s?q=abc"),
    ("post", "any", ("search",), ',{"method":"POST","body":"q={{key}}"}', 0, ',{"method":"POST",…}', "用提交表单的方式搜索", '/s,{"method":"POST","body":"q={{key}}"}', "searchUrl", "", "https://books.example.test/s"),

    ("purify", "start", ("replace",), "##", 0, "##要删的正则", "从正文里删掉", "##没有.*", "ruleContent.replaceRegex", "html", "风从渡口吹来。\n他"),
    ("purifyMore", "op", ("replace",), "|", 0, "##正则|正则", "几种一起删，用 | 隔开", "##渡口|回头", "ruleContent.replaceRegex", "html", "风从吹来。\n他没有。"),
)
SYNTAX: list[dict[str, Any]] = [
    dict(zip(("id", "where", "kinds", "insert", "back", "label", "text", "example", "field", "sample", "gives"), row)) for row in _TABLE]

REQUIRED = ("bookSourceUrl", "bookSourceName", "ruleToc.chapterList", "ruleToc.chapterName", "ruleContent.content")


def field_kind(path: str) -> str:
    """list | string | url | urlList | content | replace | webjs, or search | explore | header | home, or ``""`` (plain text)."""
    if path in rule_tester.FIELD_KIND:
        return rule_tester.FIELD_KIND[path][0]
    return {"searchUrl": "search", "exploreUrl": "explore", "header": "header", "bookSourceUrl": "home"}.get(path, "")


def syntax() -> dict[str, Any]:
    paths = [*rule_tester.FIELD_KIND, "searchUrl", "exploreUrl", "header", "bookSourceUrl"]
    return {"entries": [{key: list(value) if isinstance(value, tuple) else value for key, value in entry.items()
                         if key not in ("field", "sample")} for entry in SYNTAX],
            "kinds": {path: field_kind(path) for path in paths}, "required": list(REQUIRED)}


def required_fields(source: dict[str, Any]) -> list[str]:
    """What a source needs before it can be handed out: the reading fields, and those of every entry it offers."""
    fields = list(REQUIRED)
    if _get(source, "searchUrl"):
        fields += [f"ruleSearch.{name}" for name in ("bookList", "name", "bookUrl")]
    if _get(source, "exploreUrl") and _get(source, "ruleExplore.bookList"):  # else the App uses the search rules
        fields += [f"ruleExplore.{name}" for name in ("name", "bookUrl")]
    return fields


def _get(source: Any, path: str) -> str:
    value = rule_tester.get_path(source, path)
    return value.strip() if isinstance(value, str) else ""


# ---------------------------------------------------------------------------
# checks without a page
# ---------------------------------------------------------------------------

_JS_RE = re.compile(r"<js>|@js:", re.I)
_PREFIXES = {"css": "@css:", "xpath": "@XPath:", "json": "@Json:", "js": "@js:"}
_VALUE_NAMES = ("text", "textNodes", "ownText", "html", "href", "src")
_ALIASES = {"innertext": "text", "textcontent": "text"}  # `@url`, `@link` may be attributes of the page
_WIDE = str.maketrans("＠：｛｝＃｜＆％＄", "@:{}#|&%$")
_WIDE_RE = re.compile(r"^\s*＠|@(?:css|xpath|json|js|put|get)：|｛｛|｝｝|＃＃|｜｜|＆＆|％％|^\s*＄", re.I)
_INDEX_TAIL_RE = re.compile(r"(?:[.!]-?\d+(?::-?\d+)*|\[!?\s*-?\d*\s*(?:[:,]\s*-?\d*\s*)*\])$")
_CLOSE = {"(": ")", "[": "]", "{": "}"}
_GROUP_RE = re.compile(r"\$(?!00?(?!\d))\d{1,2}")  # `$1` … of a `:regex` list; the rule is a template then
_REGEX_ERRORS = (
    ("unterminated character set", "[ 没有配对的 ]"), ("missing )", "( 没有配对的 )"), ("unbalanced parenthesis", "多了一个 )"),
    ("repeat count", "{ 要写成 \\{，或写成次数，比如 {2,5}"), ("} without {", "} 要写成 \\}"), ("unknown extension", "(? 后面的写法不认识"),
    ("operator", "[ ] 里的 && 或 -- 少了一边"), ("nothing to repeat", "* + ? 前面没有内容"), ("multiple repeat", "* + ? 连着写了两个"), ("bad escape", "反斜杠后面的字符不认识"),
    ("bad character range", "[ ] 里的范围写反了"), ("look-behind", "(?<= ) 里不能用 * 和 +"), ("(?P is Python", "命名分组要写成 (?<名字>…)"),
    ("group reference", "\\ 后面的数字比括号还多"), ("group name", "分组的名字不对"), ("min repeat", "{ } 里的次数写反了"))
_JSON_ERRORS = (("Expecting property name", "名字要用引号括起来，最后一项后面不要有逗号"), ("Expecting ':'", "名字后面少了冒号"), ("Expecting ','", "少了逗号或引号"),
                ("Unterminated string", "引号没有配对"), ("Expecting value", "冒号后面少了内容"), ("Extra data", "} 后面还有多余的内容"),
                ("Invalid control character", "引号里不能换行"), ("Invalid \\escape", "反斜杠后面的字符不对"))


def _issue(code: str, text: str, *, bad: bool = True, fix: str | None = None, label: str = "") -> dict[str, Any]:
    issue: dict[str, Any] = {"code": code, "level": "bad" if bad else "warn", "text": text}
    if fix is not None:
        issue["fix"] = {"label": label or "改成 " + (fix if len(fix) <= 48 else fix[:47] + "…"), "rule": fix}
    return issue


def split_parts(rule: str) -> list[tuple[str, str]]:
    """``[(part, the && || %% after it)]``, connectors inside brackets and quotes left alone."""
    parts, start, depth, quote, at = [], 0, 0, "", 0
    while at < len(rule):
        char = rule[at]
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'" and depth:
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif not depth and rule[at:at + 2] in ("&&", "||", "%%"):
            parts.append((rule[start:at], rule[at:at + 2]))
            at += 2
            start = at
            continue
        at += 1
    return parts + [(rule[start:], "")]


def _open_brackets(text: str) -> tuple[str, bool, bool]:
    """``(closers that are missing, a closer too many, a quote not closed)``."""
    stack: list[str] = []
    quote = ""
    for char in text:
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'" and stack:
            quote = char
        elif char in _CLOSE:
            stack.append(_CLOSE[char])
        elif char in ")]}":
            if not stack or stack.pop() != char:
                return "", True, False
    return "".join(reversed(stack)), False, bool(quote)


def _regex_error(pattern: str) -> str:
    """Why the App cannot use ``pattern``; ``""`` when it can, and also when this computer cannot tell."""
    try:
        # `{{…}}` and `@get:{…}` are replaced before the App reads the regex; any other brace that is no repeat count is an error
        icu_regex.compile(re.sub(r"\{\{[\w\W]*?\}\}|@get:\{[^{}]*\}", "x", pattern))
    except icu_regex.NotJudged:
        return ""
    except re.error as exc:
        return next((text for needle, text in _REGEX_ERRORS if needle in str(exc.msg)), "写法不完整")
    return ""


def _regex_issues(pattern: str) -> list[dict[str, Any]]:
    """This computer has no way to run ``pattern``, which says nothing about the App."""
    try:
        icu_regex.compile(re.sub(r"\{\{[\w\W]*?\}\}|@get:\{[^{}]*\}", "x", pattern))
    except icu_regex.NotJudged:
        return [_issue("unjudged", icu_regex.UNJUDGED, bad=False)]
    except re.error:
        pass
    return []


def _braces(text: str) -> str:
    """``"open"`` for a ``{{`` without its ``}}``, ``"close"`` for a ``}}`` too many.  The two are read as pairs, as the engines do:
    the ``}}`` at the end of ``{"headers":{"a":"{{key}}"}}`` belongs to the JSON."""
    rest = re.sub(r"\{\{[\w\W]*?\}\}", "", text)
    if "{{" in rest:
        return "open"
    return "close" if "}}" in rest and rest.count("}") > rest.count("{") else ""


def _header_error(text: str) -> str:
    """Why nothing usable comes out of a request header, asked of the function that reads it for a request."""
    vsp = rule_tester._vsp()
    text = text.strip()
    if text.startswith("{") and vsp.parse_json_dict(text) is None:
        if not text.endswith("}"):
            return "请求头的 JSON 最后少了 }"
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            reason = next((words for needle, words in _JSON_ERRORS if needle in exc.msg), "写法不对")
            return f"请求头的 JSON 第 {exc.lineno} 行第 {exc.colno} 个字附近有问题：{reason}"
        return "请求头的 JSON 要写成 { } 这种，里面是名字和值"
    with debug_trace.tracing(lambda _event: None, offline=True):
        headers = vsp.parse_headers(text, vsp.make_runtime({"bookSourceUrl": SAMPLE_URL}))
    if not headers:
        return "" if text.startswith("{") else '请求头写成 JSON（{"User-Agent":"…"}），或每行一条「名字: 值」'
    odd = next((name for name in headers if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)), "")
    return f"请求头的名字只能用英文字母、数字和 -，「{odd[:20]}」不行" if odd else ""


def _outside(text: str) -> str:
    """``text`` with everything in brackets and quotes blanked out, so that places keep their number."""
    out, depth, quote = [], 0, ""
    for char in text:
        shown = not depth and not quote
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'" and depth:
            quote = char
        elif char in "([{":
            depth += 1
            shown = False
        elif char in ")]}":
            depth = max(0, depth - 1)
        out.append(char if shown else " ")
    return "".join(out)


_XPATH_ERRORS = {
    "any attribute": "App 不认 @*，取不到；要写出属性的名字，比如 @href", "namespace": "App 不认带冒号的函数和名字，写了等于没有这个条件",
    "function": "里面有 App 不认识的函数（id() 可以写成 //*[@id='名字']），取不到", "axis": "App 不认识 :: 前面的名字，取不到"}


def _xpath_problem(expression: str) -> tuple[str, str | None]:
    """Why the App finds nothing with ``expression`` and, when it can be told, what to write instead; ``("", None)`` when it can use it."""
    try:
        parsed = app_xpath.parse(expression)
    except app_xpath.XPathSyntaxError as error:
        reason = str(error)
        fixed = re.sub(r"\bre:test\(\s*([^,()]+?)\s*,\s*('[^']*'|\"[^\"]*\")\s*\)", r"\1~=\2", expression) if reason == "namespace" else expression
        fixed = re.sub(r"(^|(?<=[(|]))\s*id\(\s*('[^']*'|\"[^\"]*\")\s*\)", r"//*[@id=\2]", fixed) if reason == "function" else fixed
        return _XPATH_ERRORS.get(reason, "XPath 的写法不对"), fixed if fixed != expression else None
    if app_xpath.goes_on_behind_a_text(parsed):
        fixed = re.sub(r"(/(?:allText|html|outerHtml|num)\(\))//?(?:text|allText|html|outerHtml|node)\(\)$", r"\1", expression)
        return "html()、allText() 这些取到的是文字，后面不能再接一步，App 取不到", fixed if fixed != expression else None
    return "", None


def _literal(pattern: str) -> str:
    return re.sub(r"([\\^$.|?*+()\[\]{}])", r"\\\1", pattern)


def check(path: str, rule: Any, *, required: bool = False) -> list[dict[str, Any]]:
    """What is wrong with ``rule`` in the field ``path``, as far as it can be told without a page."""
    text = rule if isinstance(rule, str) else ""
    if not text.strip():
        return [_issue("required", "这一项必须填")] if required else []
    kind = field_kind(path)
    if kind in ("search", "explore", "header", "home"):
        issues = _check_address(kind, text)
    elif kind in RULE_KINDS + ("replace",):
        issues = _check_rule(kind, path, text)
    else:
        return []
    kept = []
    for issue in issues:
        fix = issue.get("fix")
        # a suggestion that would still be wrong in the same way is no suggestion
        if fix and any(other["code"] == issue["code"] for other in check(path, fix["rule"])):
            issue = {key: value for key, value in issue.items() if key != "fix"}
        kept.append(issue)
    return kept


def _check_address(kind: str, text: str) -> list[dict[str, Any]]:
    script = bool(_JS_RE.search(text))
    if kind == "home":
        return [] if re.match(r"https?://[^/\s]+", text.strip(), re.I) else [_issue("home", "网址要以 http:// 或 https:// 开头")]
    if kind == "header":
        if script:
            return []
        reason = _header_error(text)
        return [_issue("json", reason)] if reason else []
    issues = []
    lone = re.compile(r"(?<!\{)\{(key|page)\}(?!\})")
    if lone.search(text):
        issues.append(_issue("brace", "变量要用两层花括号", fix=lone.sub(r"{{\1}}", text)))
    elif _braces(text):
        issues.append(_issue("brace", "{{ 和 }} 没有配对"))
    if script:
        return issues
    vsp = rule_tester._vsp()
    if kind == "search":
        if "{{" not in text and "searchKey" not in text and not issues:
            issues.append(_issue("key", "地址里没有 {{key}}，搜什么都是同一页", bad=False))
        if re.search(r",\s*\{(?!\{)", text) and not vsp.parse_url_options(text)[1]:
            issues.append(_issue("options", "地址后面 { } 里的选项不是正确的 JSON"))
        return issues
    if text.lstrip().startswith("["):
        try:
            json.loads(text)
        except ValueError:
            if not vsp.parse_explore_urls(text, ""):
                issues.append(_issue("json", "发现地址以 [ 开头时，要是正确的 JSON 数组"))
        return issues
    lines = [line for line in re.split(r"&&|\n", text) if line.strip()]
    if any("::" not in line for line in lines) and len(lines) > 1 or "::" not in text:
        issues.append(_issue("explore", "每个入口写成「名字::地址」，一行一个", bad=False))
    return issues


def _check_rule(kind: str, path: str, text: str) -> list[dict[str, Any]]:
    # full-width signs are ordinary text in a regex, in brackets and in quotes
    start = len(text) - len(text.lstrip())
    if not (text.startswith((":", "-:", "+:"), start) and kind == "list") and not text.startswith("##", start):
        found = list(_WIDE_RE.finditer(_outside(text.partition("##")[0])))
        if found:
            fixed = text
            for match in reversed(found):
                fixed = fixed[:match.start()] + match.group(0).translate(_WIDE) + fixed[match.end():]
            return [_issue("wide", "用了中文（全角）符号，要换成英文的", fix=fixed)]
    if text.lower().count("<js>") > text.lower().count("</js>"):
        return [_issue("js", "<js> 后面少了 </js>", fix=text + "</js>")]
    script = _JS_RE.search(text)
    head = text[:script.start()].rstrip() if script else text  # what comes after the script is not looked at
    if not head.strip():
        return []
    issues: list[dict[str, Any]] = []
    lead = re.match(r"\s*[-+]?\s*", head).group(0) if kind == "list" else head[: len(head) - len(head.lstrip())]  # type: ignore[union-attr]
    body = head[len(lead):]
    tail = text[len(head):]

    braces = _braces(head)
    if braces:
        issues.append(_issue("brace", "{{ 和 }} 没有配对", fix=head + "}}" + tail if braces == "open" and "##" not in head and "@put" not in head else None))
        return issues
    if kind == "replace":
        if not body.startswith("##"):
            issues.append(_issue("purify", "净化规则要以 ## 开头，不然会被当成取内容的规则", fix="##" + body + tail))
            return issues
    elif kind == "list" and body.startswith(":"):
        for pattern in body[1:].split("&&"):
            reason = _regex_error(pattern)
            if reason:
                issues.append(_issue("regex", f"正则写错了：{reason}"))
            elif not issues:
                issues += _regex_issues(pattern)
        return issues

    base, hashes, chain = body.partition("##")
    if hashes:
        pieces = chain.split("##")
        reason = _regex_error(pieces[0])
        if reason:
            fixed = lead + base + "##" + "##".join([_literal(pieces[0]), *pieces[1:]]) + tail
            issues.append(_issue("regex", f"## 后面的正则写错了：{reason}。App 会把它当成普通文字", fix=fixed, label="当成普通文字查找"))
        else:
            issues += _regex_issues(pieces[0])
        if len(pieces) > 3 or (len(pieces) == 3 and pieces[2].strip("#")):
            issues.append(_issue("chain", "一条规则只认一组 ##正则##换成，后面多写的不起作用；几种要一起处理时，用 | 写在同一条正则里", bad=False))
    if kind == "replace" or not base.strip():
        return issues
    # @put:{…} may sit anywhere and is taken out before the rest is read
    plain = re.sub(r"@put:\{[^}]+\}", "", base, flags=re.I)
    if "{{" in plain or "@get:{" in plain.lower() or _GROUP_RE.search(plain):
        return issues
    rest = hashes + chain + tail
    parts = split_parts(base) if plain == base else [(plain, "")]
    for at, (part, _joint) in enumerate(parts):
        found = _check_part(kind, path, part.strip())
        if found is None:
            continue
        code, message, bad, fixed = found
        fix = None
        if fixed is not None and plain == base:
            fix = lead + "".join((fixed if i == at else p) + j for i, (p, j) in enumerate(parts)) + rest
        issues.append(_issue(code, message, bad=bad, fix=fix))
        break
    return issues


def _check_part(kind: str, path: str, part: str) -> tuple[str, str, bool, str | None] | None:
    """``(code, message, bad, the part put right)`` for one rule between connectors."""
    if not part:
        return "part", "&&、|| 或 %% 的一边是空的", True, None
    named = re.match(r"(@?)([A-Za-z]+)(\s*:)(?!:)", part)
    if named and not part.lower().startswith(tuple(value.lower() for value in _PREFIXES.values())):
        name = named.group(2).lower()
        close = name if name in _PREFIXES else next(iter(difflib.get_close_matches(name, _PREFIXES, 1, 0.6)), "")
        if close and (named.group(1) or name in _PREFIXES):
            return "prefix", f"前缀应该写成 {_PREFIXES[close]}", True, _PREFIXES[close] + part[named.end():].lstrip()
    lower = part.lower()
    if lower.startswith(("@xpath:", "/")):
        expression = part[7:] if lower.startswith("@xpath:") else part
        wrong, fixed = _xpath_problem(expression)
        if wrong:
            missing, _many, _quote = _open_brackets(expression)
            return "xpath", wrong, True, part + missing if missing else part[: len(part) - len(expression)] + fixed if fixed else None
        if kind in LINK_KINDS and re.search(r"/(?:text|allText)\(\)$", expression):
            return "link", "这一项要的是网址，这样取到的是文字", False, re.sub(r"/(?:text|allText)\(\)$", "/@" + _link_attr(path), part)
        return None
    if part.startswith("$") or lower.startswith("@json:"):
        if re.match(r"\$[^.\[]", part):
            return "json", "JSON 规则要以 $. 或 $[ 开头", True, "$." + part[1:] if re.match(r"\$\w", part) else None
        missing, many, _quote = _open_brackets(part)
        return ("bracket", "括号没有配对", True, part + missing if missing else None) if missing or many else None

    steps = _steps(part)
    css = lower.startswith("@css:")
    value = steps[-1] if len(steps) > 1 and re.fullmatch(r"[A-Za-z_][\w:\-]*", steps[-1]) else ""
    if not value:  # an open bracket swallows the value that follows it
        swallowed = re.search(r"@(%s)$" % "|".join(_VALUE_NAMES + ("content",)), part, re.I)
        value = swallowed.group(1) if swallowed and _open_brackets(part[: swallowed.start()])[0] else ""
    bare = part[: len(part) - len(value) - 1] if value else part
    looked_at = "@".join(step for step in _steps(bare) if not step.lower().startswith("text."))
    missing, many, quote = _open_brackets(looked_at)
    if quote:
        return "bracket", "引号没有配对", True, None
    if missing or many:
        return "bracket", "括号没有配对", True, (bare + missing + ("@" + value if value else "") if missing else None)
    joint = re.search(r"@[A-Za-z][\w-]*\s*([|&])(?=[^|&@]*@)", _outside(part))  # `a&b` is text; `…@text|…@text` are two rules
    if joint and part[joint.start(1) - 1] != joint.group(1):
        return "joint", "两条规则之间要写 || 或 &&，一个不算", True, part[:joint.start(1)] + joint.group(1) + part[joint.start(1):]
    if css and _INDEX_TAIL_RE.search(bare[5:]) and not re.search(r"\.[A-Za-z_][\w-]*$", bare[5:]):
        return "index", "@css: 后面不能写 .0、!0、[0:1] 这种序号，去掉 @css: 就可以", True, part[5:].lstrip()
    if not value:
        return None
    if kind == "list":
        if value.lower() in ("text", "textnodes", "owntext", "html", "href", "src"):
            return "element", f"列表要取到一个个区块，后面不要写 @{value}", True, bare
        return None
    known = value.lower()
    if known in _ALIASES:
        return "value", f"没有 @{value} 这种取值", True, f"{bare}@{_ALIASES[known]}"
    if known not in {name.lower() for name in _VALUE_NAMES}:
        close = next(iter(difflib.get_close_matches(value, _VALUE_NAMES, 1, 0.74)), "")
        if close:
            return "value", f"@{value} 会被当成属性名，是不是想写 @{close}", False, f"{bare}@{close}"
    if kind in LINK_KINDS and known in ("text", "textnodes", "owntext", "html"):
        return "link", "这一项要的是网址，这样取到的是文字", False, f"{bare}@{_link_attr(path)}"
    return None


def _link_attr(path: str) -> str:
    return "src" if path.endswith("coverUrl") else "href"


def _steps(part: str) -> list[str]:
    """``part`` split at the ``@`` between steps (not those inside brackets, nor the one of a prefix)."""
    prefix = re.match(r"@css:|@@|@", part, re.I)
    start = prefix.end() if prefix else 0
    steps, depth, last = [], 0, 0
    for at in range(start, len(part)):
        if part[at] in "[(":
            depth += 1
        elif part[at] in "])":
            depth = max(0, depth - 1)
        elif part[at] == "@" and not depth:
            steps.append(part[last:at])
            last = at + 1
    return steps + [part[last:]]


# ---------------------------------------------------------------------------
# checks of what a rule gave
# ---------------------------------------------------------------------------

def check_result(path: str, values: list[str]) -> list[dict[str, Any]]:
    kind = field_kind(path)
    first = next((value.strip() for value in values if value and value.strip()), "")
    if not first:
        return [_issue("empty", "取不到内容", bad=False)]
    if kind == "list" and first[0] not in "<{[" and not re.search(r"<[a-z]|href=", first, re.I):
        return [_issue("element", "取到的是文字，不是一个个区块", bad=False)]
    if kind in LINK_KINDS:
        address = first.split(",{")[0]
        tail = unquote(urlsplit(address).path).rpartition("/")[2] if address.lower().startswith("http") else address
        if not address.lower().startswith(("http://", "https://", "data:")) or re.search(r"[<>\s]", address) \
                or (re.search(r"[\u4e00-\u9fff]", tail) and "." not in tail):
            return [_issue("link", "取到的不像网址", bad=False)]
    return []
