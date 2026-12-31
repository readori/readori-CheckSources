"""What a regex and an XPath rule mean in the App (ICU, XPathEngine.swift), checked on the desktop evaluator."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

import pytest

from test_app_parity import base, _check, _source  # noqa: F401 - `base` is the fixture site
from validator import app_profiles, icu_regex, rule_tester
from validator import validate_source_packages as vsp

regex_module = pytest.mark.skipif(icu_regex._regex is None, reason="the regex module is not installed")


def _runtime() -> vsp.RuleRuntime:
    return vsp.make_runtime({"bookSourceUrl": "https://books.example.test"})


# --- regular expressions ------------------------------------------------------------------------------
TRUTH = json.loads((Path(__file__).parent / "fixtures" / "icu_regex_truth.json").read_text(encoding="utf-8"))
#: Patterns this computer cannot judge although it has the `regex` module.  Every other recorded pattern is judged, and judged alike.
NOT_JUDGED = frozenset({r"(?i)\p{Lu}"})
CASES = [(pattern, table["texts"], app) for table in TRUTH["tables"] for pattern, app in table["cases"]]


def _utf16(text: str, start: int, end: int) -> str:
    return f"{app_profiles.utf16_length(text[:start])},{app_profiles.utf16_length(text[start:end])}"


@pytest.mark.filterwarnings("error::FutureWarning")
@pytest.mark.parametrize("pattern, texts, app", CASES, ids=[ascii(case[0]) for case in CASES])
def test_every_pattern_does_what_apples_engine_did_with_it(pattern: str, texts: list[str], app: object) -> None:
    try:
        compiled = icu_regex.compile(pattern)
    except icu_regex.NotJudged:
        assert pattern in NOT_JUDGED or icu_regex._regex is None
        return
    except re.error:
        assert app == "ERR"
        return
    assert pattern not in NOT_JUDGED
    found = {}
    for number, text in enumerate(texts):
        matches = [_utf16(text, *match.span()) for match in compiled.finditer(text)][:40]
        if matches:
            found[str(number)] = " ".join(matches)
    assert found == app
    if icu_regex._regex is not None and isinstance(compiled, re.Pattern):  # long texts are given to the `regex` module
        twin = vsp._regex_module_pattern(compiled.pattern, compiled.flags)
        assert [[match.span() for match in twin.finditer(text)] for text in texts] == [[match.span() for match in compiled.finditer(text)] for text in texts]


@pytest.mark.parametrize("pattern, text, value", [
    ("()|a", "ab", "-a-b-"), (r"^|\s", "a b", "-a-b"), (r"(?:|x)", "xx", "-x-x-"), (r"\s*$", "a \r\n", "a--"), ("$", "a\r\n", "a-\r\n-"),
    (r"(?s)<.*?>", "<a\r\nb>c", "-c"), (r"(?s)a.(?=\n)", "a\r\n", "a\r\n"),
])
def test_replacing_walks_through_a_text_like_the_app(pattern: str, text: str, value: str) -> None:
    compiled = icu_regex.compile(pattern)
    assert vsp.regex_sub(compiled, lambda _match: "-", text) == value
    long = "z" * (vsp.REGEX_LARGE_INPUT_CHARS + 1)  # ... and in the `regex` module, which takes over for long texts
    if pattern in ("$", r"\s*$", r"(?s)<.*?>"):
        assert vsp.regex_sub(compiled, lambda _match: "-", long + text) == long + value
    elif pattern == r"^|\s":
        assert vsp.regex_sub(compiled, lambda _match: "-", long + text) == "-" + long + "a-b"


@pytest.mark.parametrize("pattern", ["a{", "a{,3}", "}", "{{x}}", r"\{a}"])
def test_a_brace_the_app_refuses_makes_the_pattern_plain_text(pattern: str) -> None:
    """RuleEvaluator.legadoReplaceRegex: a pattern it cannot compile is replaced letter by letter; a `:regex` list finds nothing."""
    text = f"x{pattern}y aa }}"
    assert vsp.legado_replace_regex(text, pattern + "##-") == text.replace(pattern, "-")
    assert vsp.legado_replace_regex(text, pattern + "##-###") == "-"
    assert vsp.evaluate_book_list(":" + pattern, text, _runtime()) == []


def test_a_source_that_relies_on_a_refused_brace_fails_here_too(base: str) -> None:  # noqa: F811
    rules = {"chapterList": r':<a href="(/read/\d{1})">([^<{]+)</a>', "chapterName": "$2", "chapterUrl": "$1"}
    assert _check(_source(base, ruleToc=rules))["verdict"] == "pass"
    rules["chapterList"] = r':<a href="(/read/\d{,3})">([^<{]+)</a>'
    assert _check(_source(base, ruleToc=rules))["verdict"] == "invalid"


@pytest.mark.parametrize("pattern, text, found", [
    (r"\h+", "a\u3000 b", "\u3000 "), (r"\H+", "\u3000b", "b"), (r"a\Rb", "a\r\nb", "a\r\nb"), (r"\Qa.b\E.", "axb a.bc", "a.bc"),
    (r"b\z", "ab", "b"), (r"b\z", "ab\n", None), (r"b\Z", "ab\r\n", "b"), (r"(?<n>\d)\k<n>", "1233", "33"),
    (r"\x{4e00}\x41", "一A", "一A"), (r"\uD83D\uDE00", "😀", "😀"), (r"a(?i)b|c", "C", "C"), (r"a(?i)b|c", "AB", None),
    (r"(x(?i)y)z", "xYz", "xYz"), (r"(x(?i)y)z", "xYZ", None), (r"a.b", "a\rb", None), (r"(?s)a.b", "a\nb", "a\nb"),
    pytest.param(r"\p{P}+", "ab，。c", "，。", marks=regex_module), pytest.param(r"\p{IsHan}+", "ab中文c", "中文", marks=regex_module),
    pytest.param(r"(?<=a|bc)d", "bcd", "d", marks=regex_module), pytest.param(r"[\p{P}&&[^，]]+", "，。", "。", marks=regex_module),
])
def test_an_icu_pattern_finds_what_it_finds_in_the_app(pattern: str, text: str, found: str | None) -> None:
    match = icu_regex.compile(pattern).search(text)
    assert (match.group(0) if match else None) == found


@pytest.mark.parametrize("pattern", ["(?|a)", "a**", "a{2}{3}", "a{3,2}", r"[a-\d]", "[a&&]", r"\u12", r"\x{110000}", r"\12(a)\2", "(?<n>a)(?<n>b)"])
def test_a_pattern_the_app_cannot_use_either_is_an_error(pattern: str) -> None:
    with pytest.raises(re.error) as error:
        icu_regex.compile(pattern)
    assert not isinstance(error.value, icu_regex.NotJudged)


@pytest.mark.parametrize("pattern", [r"(?w)\ba", r"(?i)\p{Lu}", r"[a-[b]]", "[:graph:]", r"(\1a)"])
def test_a_pattern_only_this_computer_cannot_read_is_not_judged(pattern: str) -> None:
    with pytest.raises(icu_regex.NotJudged):
        icu_regex.compile(pattern)


@pytest.mark.parametrize("rule, value", [
    (r"tag.p@text##\h+##-", "一-二"), (r"tag.p@text##(?<a>一)\h*##$1、", "一、二"), (r"tag.p@text##二\z", "一\u3000"),
])
def test_a_replacement_reads_the_same_regex(rule: str, value: str) -> None:
    assert vsp.evaluate_rule(rule, "<p>一\u3000 二</p>".replace("\u3000 ", "\u3000"), _runtime(), "html")[0].strip() == value.strip()


@pytest.mark.parametrize("changes", [
    {"ruleToc": {"chapterList": r':(?w)\b?<a href="(.*?)">(.*?)</a>', "chapterName": "$2", "chapterUrl": "$1"}},
    {"ruleContent": {"content": r"#c@html##(?w)\b[\s\S]*"}},
])
def test_a_verdict_never_rests_on_a_regex_this_computer_cannot_read(base: str, changes: dict) -> None:  # noqa: F811
    result = _check(_source(base, **changes))
    assert result["verdict"] == "needsAppCheck", result
    assert result["detail"]["appOnlyReasons"] == [app_profiles.APP_ONLY_REGEX_SYNTAX]
    assert "电脑无法判断" in app_profiles.APP_ONLY_REASON_ZH[app_profiles.APP_ONLY_REGEX_SYNTAX]


def test_a_regex_wrong_in_the_app_too_is_a_failure(base: str) -> None:  # noqa: F811
    rules = {"chapterList": r':<a href="(.*?">(.*?)</a>', "chapterName": "$2", "chapterUrl": "$1"}
    assert _check(_source(base, ruleToc=rules))["verdict"] == "invalid"


def test_the_word_table_is_what_unicode_says() -> None:
    if unicodedata.unidata_version != "15.0.0":
        pytest.skip("the table was made for Unicode 15.0")
    circled = [(0x24B6, 0x24E9), (0x1F130, 0x1F149), (0x1F150, 0x1F169), (0x1F170, 0x1F189)]  # Other_Alphabetic that is no mark
    words = {code for low, high in icu_regex._WORD_RANGES for code in range(low, high + 1)}
    for code in range(0x110000):
        category = unicodedata.category(chr(code))
        if category != "Cn":
            word = category[0] in "LM" or category in ("Nd", "Nl", "Pc") or code in (0x200C, 0x200D) or any(low <= code <= high for low, high in circled)
            assert (code in words) == word, hex(code)


# --- XPath ----------------------------------------------------------------------------------------------
PAGE = ('<html><body><div class="a"> 第12章 <b>粗 体</b><br>尾<p>段</p></div><div class="b"><i>9</i>x -3.5元</div>'
        '<a href="/1.html">Next</a><a href="/2.HTM">Prev</a></body></html>')


@pytest.mark.parametrize("path, values", [
    # XPathEngine.swift stepFunctions
    ("//div/allText()", ["第12章 粗 体 尾 段", "9x -3.5元"]), ("//div[1]/b/html()", ["粗 体"]), ("//div[1]/b/outerHtml()", ["<b>粗 体</b>"]),
    ("//div/num()", ["12", "-3.5"]), ("//div[num()>5]/@class", ["a"]), ("//div[contains(allText(),'段')]/@class", ["a"]),
    ("//a[@title='html()']", []),
    # ... string operators
    ("//div[allText()^='第']/@class", ["a"]), ("//a[@href$='.html']/@href", ["/1.html"]), ("//a[@href*='2']/@href", ["/2.HTM"]),
    ("//a[@href~='(?i)\\.htm$']/@href", ["/2.HTM"]), ("//a[@href!~'^/1']/@href", ["/2.HTM"]), ("//a[@rel^=@title]/text()", ["Next", "Prev"]),
    ("//a[@href*='1' and html()='Next']/@href", ["/1.html"]),
    # ... parts of a union stay in the written order
    ("//a | //div[1]/b", ["Next", "Prev", "粗 体"]), ("//b/text()|//a/allText()", ["粗 体", "Next", "Prev"]),
    # ... values that are no nodes
    ("count(//a)", ["2"]), ("string(//a)", ["Next"]), ("count(//a)>1", ["true"]),
])
def test_xpath_functions_and_operators(path: str, values: list[str]) -> None:
    found = vsp.xpath_extract(PAGE, path, None, "https://books.example.test")
    assert [re.sub(r"<[^>]+>", "", value) if path == "//a | //div[1]/b" else value for value in found] == values


XPATH_TRUTH = json.loads((Path(__file__).parent / "fixtures" / "app_xpath_truth.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("path, app", XPATH_TRUTH["cases"], ids=[path for path, _app in XPATH_TRUTH["cases"]])
def test_every_xpath_finds_what_it_found_in_the_app(path: str, app: list[str]) -> None:
    found = vsp.evaluate_rule("@XPath:" + path, XPATH_TRUTH["html"], _runtime(), "html")

    def plain(values: list[str]) -> list[str]:  # the App breaks and indents the lines of markup
        return [re.sub(r"\s*\n\s*", "", value) for value in values]
    assert plain(found) == plain(app)


@pytest.mark.parametrize("html, path, values", [
    # a page is what an HTML parser makes of it; the source of a script is no text
    ("<html><body><table><tr><td>一</td></tr></table></body></html>", "//table/tbody/tr/td/text()", ["一"]),
    ("<html><body><table><tr><td>一</td></tr></table></body></html>", "//table/tr/td/text()", []),
    ("<html><body><script>var a=1;</script></body></html>", "//script/text()", []),
    ("<html><body><P>一</P><A HREF='/1'>二</A></body></html>", "//a/@href", ["/1"]), ("<html><body><p> 一\n二 </p></body></html>", "//p[text()='一 二']/text()", ["一 二"]),
    # an item of a list is the start of a relative path and, when nothing else fits, of `/`
    ("<li><a href='/1'>一</a></li>", "a/text()", ["一"]), ("<li><a href='/1'>一</a></li>", "li/a/text()", []), ("<li><a href='/1'>一</a></li>", "/a/@href", ["/1"]),
    ("<li><a href='/1'>一</a></li>", "/li/a/@href", ["/1"]), ("<tr><td>一</td><td>二</td></tr>", "td[2]/text()", ["二"]),
    # after `html()` there is nothing to go to
    ("<p>一</p>", "(//p/html())[1]/text()", []), ("<p>一</p>", "//p/html()/..", []), ("<p>一</p>", "//p/allText()[.='一']", ["一"]),
    # the older way: conditions other than `[@name]` and `[@name='value']` are overlooked; XML always goes it
    ("<html><body><p class='a'>一</p><p>二</p></body></html>", "//p[re:test(@class,'a')]/text()", ["一", "二"]),
    ("<html><body><p class='a'>一<p>二</body></html>", "//p[@class='a'][re:test(.,'x')]", []),
    ("<?xml version='1.0'?><rss><item><title>一</title><guid>/1</guid></item></rss>", "//item/guid/text()", ["/1"]),
    ("<?xml version='1.0'?><rss><item id='1'><title>一</title></item><item id='2'><title>二</title></item></rss>", "//item[@id='2']/title", ["二"]),
])
def test_an_xpath_reads_a_page_like_the_app(html: str, path: str, values: list[str]) -> None:
    assert vsp.evaluate_rule("@XPath:" + path, html, _runtime(), "html") == values


def test_an_xpath_source_passes(base: str) -> None:  # noqa: F811
    result = _check(_source(base, ruleToc={"chapterList": "//ol/li[a/@href^='/read']", "chapterName": "//a/allText()", "chapterUrl": "//a/@href"},
                            ruleContent={"content": "//*[@id~='^c$']/html()"}))
    assert result["verdict"] == "pass", result


# --- a list written as a regex ------------------------------------------------------------------------------
LIST = ':<a href="(.*?)">(.*?)</a>'
ROWS = '<ul><li><a href="/b/1">灯塔</a></li><li><a href="/b/2">渡口</a></li></ul>'


@pytest.mark.parametrize("group, name", [("ruleSearch", "name"), ("ruleToc", "chapterName")])
@pytest.mark.parametrize("rule, second", [("$2", "渡口"), ("《$2》", "《渡口》"), ("$2##口##头", "渡头"), ("<js>'$2'+1</js>", "渡口1")])
def test_the_preview_of_a_regex_list_is_what_the_validation_reads(group: str, name: str, rule: str, second: str) -> None:
    if "<js>" in rule:
        pytest.importorskip("quickjs")
    source = {"bookSourceUrl": "https://books.example.test", "bookSourceName": "x", "searchUrl": "/s?q={{key}}",
              group: {("bookList" if group == "ruleSearch" else "chapterList"): LIST, name: rule, "bookUrl": "$1", "chapterUrl": "$1"}}
    seen = [rule_tester.test_rule(source, f"{group}.{name}", body=ROWS, base_url="https://books.example.test/s", item_index=index) for index in (0, 1)]
    runtime = vsp.make_runtime(source)
    items = vsp.evaluate_book_list(LIST, ROWS, runtime)
    assert [result.value for result in seen] == [vsp.first_result_to_text(item, rule, runtime) for item in items]
    assert seen[1].value == second and seen[1].items_count == 2
    address = rule_tester.test_rule(source, f"{group}." + ("bookUrl" if group == "ruleSearch" else "chapterUrl"), body=ROWS,
                                    base_url="https://books.example.test/s", item_index=1)
    assert address.value == "https://books.example.test/b/2"


def test_a_search_with_a_regex_list_passes_like_in_the_app(base: str) -> None:  # noqa: F811
    result = _check(_source(base, ruleSearch={"bookList": ':<a class="n" href="(.*?)">(.*?)</a>', "name": "$2", "bookUrl": "$1"}))
    assert result["verdict"] == "pass", result


def test_the_options_after_a_book_address_may_hold_braces_of_their_own() -> None:
    runtime = _runtime()
    source = {"bookSourceUrl": "https://books.example.test"}
    address = vsp.first_result_to_book_url(source, '<a href="/b/1">x</a>', 'a@href##$##,{"headers":{"a":"{{b}}"}}', runtime)
    assert address.startswith("https://books.example.test/b/1,{") and '"headers"' in address


@pytest.mark.parametrize("pattern", [r"(?=a)*", r"(?!a)+", r"(?<=a)?", r"(?<!a){2}", r'x:(?="cid")+"cid"'])
def test_a_repeated_lookaround_is_refused_as_icu_refuses_it(pattern: str) -> None:
    with pytest.raises(re.error):
        vsp.app_regex(pattern)


@pytest.mark.parametrize("pattern, text, found", [
    (r"^*a", "ba", ["a"]), (r"^+a", "aa", ["a"]), (r"^?a", "ba", ["a"]), (r"^{2}a", "ba\na", []), (r"a$*", "ab", ["a"]),
    (r"a$+", "aba", ["a"]), (r"(?m)^+b", "a\nb b", ["b"]), (r".*$?b", "abc", ["ab"]), (r'^*"c":(\d+)', '{"c":7}', ['"c":7']),
])
def test_a_repeated_start_or_end_is_taken_as_icu_takes_it(pattern: str, text: str, found: list[str]) -> None:
    assert [match.group(0) for match in vsp.app_regex(pattern).finditer(text)] == found


def test_a_unix_line_starts_behind_the_last_line_end_too() -> None:
    assert [match.start() for match in vsp.app_regex("(?dm)^").finditer("a\r\nb\n")] == [0, 3, 5]  # measured on a Mac
    with pytest.raises(re.error):
        vsp.app_regex(r"\p{L&}")
    with pytest.raises(icu_regex.NotJudged):
        vsp.app_regex("^*+a")
