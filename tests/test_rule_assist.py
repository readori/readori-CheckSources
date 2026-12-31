"""R344: everything the rule boxes suggest works, and every warning fits (validator/rule_assist.py)."""
from __future__ import annotations

from typing import Any

import pytest

from validator import debug_trace, rule_tester
from validator import rule_assist as ra
from validator import validate_source_packages as vsp

SOURCE = {"bookSourceUrl": "https://books.example.test", "bookSourceName": "示例", "bookSourceType": 0,
          "ruleContent": {"content": "id.content@html"}}


def _run(entry: dict[str, Any]) -> str:
    if entry["field"] == "searchUrl":
        with debug_trace.tracing(lambda _event: None, offline=True):
            runtime = vsp.make_runtime(SOURCE)
            answer = vsp.request_search_or_explore(None, {**SOURCE, "searchUrl": entry["example"]}, runtime, "abc", 1, "search")
        return answer[0] if answer else ""
    body = ra.SAMPLE_JSON if entry["sample"] == "json" else ra.SAMPLE_HTML
    result = rule_tester.test_rule(SOURCE, entry["field"], body=body, base_url=ra.SAMPLE_URL, rule=entry["example"])
    assert result.ok, result.error
    return result.value.replace("\u3000", "")


@pytest.mark.parametrize("entry", ra.SYNTAX, ids=lambda entry: entry["id"])
def test_every_example_gives_what_it_says(entry: dict[str, Any]) -> None:
    assert _run(entry) == entry["gives"]
    assert entry["insert"].rstrip("}>") [:2] in entry["example"] or entry["insert"] in entry["example"]
    assert ra.check(entry["field"], entry["example"]) == []


def test_post_and_charset_options_reach_the_request() -> None:
    runtime = vsp.make_runtime(SOURCE)
    for option, want in (("post", ("POST", "q=abc", None)), ("charset", ("GET", None, "gbk"))):
        example = next(e["example"] for e in ra.SYNTAX if e["id"] == option)
        _url, method, options = vsp.request_search_or_explore(None, {**SOURCE, "searchUrl": example}, runtime, "abc", 1, "search")
        assert (method, options["body"], options["charset"]) == want


def test_the_table_is_plain_data() -> None:
    table = ra.syntax()
    assert len({entry["id"] for entry in table["entries"]}) == len(table["entries"]) == len(ra.SYNTAX)
    assert table["kinds"]["ruleToc.chapterList"] == "list" and table["kinds"]["searchUrl"] == "search"
    assert all(entry["text"] and entry["back"] <= len(entry["insert"]) for entry in table["entries"])


L, N, U, C = "ruleToc.chapterList", "ruleBookInfo.name", "ruleSearch.bookUrl", "ruleBookInfo.coverUrl"


@pytest.mark.parametrize("path, rule, code, fix", [
    (N, "css:h1@text", "prefix", "@css:h1@text"), (N, "@ccs:h1@text", "prefix", "@css:h1@text"), (N, "@xpth://h1", "prefix", "@XPath://h1"),
    (N, "@css：h1@text", "wide", "@css:h1@text"), (N, "tag.h1@text＃＃a", "wide", "tag.h1@text##a"),
    (N, "@css:meta[name=a@content", "bracket", "@css:meta[name=a]@content"), (N, "@css:p:nth-child(2@text", "bracket", "@css:p:nth-child(2)@text"),
    (N, "tag.p)@text", "bracket", None), (N, "@css:a[title=\"x]@text", "bracket", None),
    (N, "tag.h1@text##(作者", "regex", "tag.h1@text##\\(作者"), (N, "tag.h1@text##a##b##c##d", "chain", None),
    (N, "tag.h1@text|tag.h2@text", "joint", "tag.h1@text||tag.h2@text"), (N, "tag.h1@txt", "value", "tag.h1@text"),
    (N, "tag.h1@innerText", "value", "tag.h1@text"), (N, "tag.h1@text||", "part", None), (N, "$name", "json", "$.name"),
    (N, "$.a[0", "bracket", "$.a[0]"), (N, "//h1[", "xpath", None), (N, "//p/following-sibling-one::a", "xpath", None), (U, "//a/@*", "xpath", None),
    (N, "//li[re:test(@class,'ch')]/a", "xpath", "//li[@class~='ch']/a"), (N, "@XPath:id('c')/p", "xpath", "@XPath://*[@id='c']/p"),
    (N, "//p/html()/text()", "xpath", "//p/html()"), (N, "@css:li.0@text", "index", "li.0@text"),
    (N, "@css:tag.li[0:1]@text", "index", "tag.li[0:1]@text"), (N, "{{$.a", "brace", "{{$.a}}"), (N, "<js>result", "js", "<js>result</js>"),
    (L, "class.list@tag.li@text", "element", "class.list@tag.li"), (L, "-@css:li a@href", "element", "-@css:li a"), (L, ":(a", "regex", None),
    (U, "tag.a.0@text", "link", "tag.a.0@href"), (C, "tag.img@text", "link", "tag.img@src"), (U, "//a/text()", "link", "//a/@href"),
    (U, "tag.a@herf", "value", "tag.a@href"), ("ruleContent.replaceRegex", "请收藏.*", "purify", "##请收藏.*"),
    ("ruleContent.replaceRegex", "##[广告", "regex", "##\\[广告"),
    ("searchUrl", "/s?q={key}", "brace", "/s?q={{key}}"), ("searchUrl", "/s?q=", "key", None), ("searchUrl", "/s,{\"method\":POST q={{key}}", "options", None),
    ("exploreUrl", "/sort/1", "explore", None), ("bookSourceUrl", "books.example.test", "home", None),
])
def test_a_wrong_rule_is_named_and_put_right(path: str, rule: str, code: str, fix: str | None) -> None:
    issues = ra.check(path, rule)
    assert [issue["code"] for issue in issues] == [code], issues
    assert issues[0].get("fix", {}).get("rule") == fix
    if fix is not None:
        assert ra.check(path, fix) == []


@pytest.mark.parametrize("path, rule", [
    (N, "class.a b c@text"), (N, "text.下一页(@text"), (N, "@css:li:contains(作者：)@text"), (N, "@css:a[href~=x|y]@title"), (N, "@href"), (N, "@@.thumb@a@text"),
    (N, "tag.h1@data-name"), (N, "h1@title"), (N, "//a[@id='x']|//b"), (N, "$.a[?(@.b && @.c)]"), (N, "@js:var a = [1; result"), (N, "tag.h1@text##[a-z]+|\\d+##$1"),
    (N, "@put:{a:tag.h1@text}tag.h1@text"), (N, "《{{$.name}}》"), (N, "name"), (L, "+tag.li"), (L, "$.data[*]"), (L, "@css:ul > li:has(a)"), (L, "class.a.1@tag.li!0:1"),
    (L, "<js>JSON.parse(result)</js>$.list"), (U, "/book/{{$.id}}"), (U, "$.url"), (U, "tag.a@href##^/##https://x.test/"), (U, "tag.a@abs:href"),
    ("ruleContent.replaceRegex", "##a|b##c"), ("ruleContent.replaceRegex", "@js:result"), ("searchUrl", "@js:'/s?q=' + key"), ("searchUrl", "/s?q=searchKey"),
    ("exploreUrl", "玄幻::/1\n都市::/2"), ("exploreUrl", '[{"title":"a","url":"/1"}]'), ("header", '{"User-Agent":"x"}'), ("bookSourceComment", "随便{写("), (N, ""),
])
def test_ordinary_rules_are_left_alone(path: str, rule: str) -> None:
    assert ra.check(path, rule) == []


@pytest.mark.parametrize("path, rule", [
    # the groups of a `:regex` list, the whole JSON document
    (N, "$1"), (N, "《$2》"), (U, "/book/$1.html"), (U, "https://x.test/$1/$12?a=1&b=2"), (N, "$"), (N, "$..name"), (N, "$1##第##"),
    # what XPathEngine.swift knows beyond XPath 1.0
    (N, "//h1/allText()"), (N, "//h1/html()"), (N, "//h1/outerHtml()"), (N, "//h1/num()"), (N, "//a[@href^='/b']/text()"), (N, "//a[@href*=\"b\"]"),
    (N, "//a[@href~='\\d+$']"), (N, "//a[@href!~'^/b']"), (N, "//li[contains(allText(),'章') and num()>1]"), (N, "@XPath:string(//h1)"),
    (N, "//a[ends-with(@href,'.html')]"),
    # `}}` of a JSON inside a JSON
    ("searchUrl", '/s,{"method":"POST","body":{"q":"{{key}}","o":{"p":1}}}'), ("searchUrl", '/s?q={{key}},{"headers":{"Referer":"/"}}'),
    (U, '/b/{{$.id}},{"headers":{"a":"b"}}'), (U, 'tag.a@href##$##,{"headers":{"a":"{{baseUrl}}"}}'),
    # full-width signs, `&` and `|` as ordinary text; attributes called url / link
    (N, "tag.h1@text##＃＃.*|％％"), ("ruleContent.replaceRegex", "##｛｛广告｝｝"), (N, "@css:p:contains(％％)@text"), (L, ":＃＃(.*?)＆＆"),
    (N, "a&b"), (N, "tag.p:contains(a|b)@text"), (U, "tag.a@url"), (U, "tag.a@link"), (U, "https://x.test/?a=1&b=2"),
    ("header", "{'User-Agent': 'x', 'Referer': '/'}"), ("header", "User-Agent: x\nReferer: https://x.test/"), ("header", "Mozilla/5.0 (iPhone)"), ("header", "{}"),
    ("header", "@js:JSON.stringify({})"), ("header", '{"Referer":"{{baseUrl}}"}'),
])
def test_what_the_app_reads_is_no_mistake(path: str, rule: str) -> None:
    assert ra.check(path, rule) == []


@pytest.mark.parametrize("pattern", [
    r"\p{P}+", r"\P{L}", r"[\p{Han}\s]+", r"\h+", r"[\h　]", r"\R", r"\Q(a\E", r"end\z", r"(?<n>\d)\k<n>", r"\x{4e00}", r"第.*?章(?i)vip", r"(?<=第|番外)\d", r"a++b",
    r"(?<!第\d{1,3})章", r"(?>a|b)", r"[[:alpha:]]", r"\uD83D\uDE00", r"(?w)\bx", r"\{a\}", r"\y", "a{2,}", "{{key}}a",
])
def test_a_regex_the_app_can_use_is_no_mistake(pattern: str) -> None:
    for issues in (ra.check(N, f"tag.h1@text##{pattern}"), ra.check(L, f":{pattern}")):
        assert [issue for issue in issues if issue["code"] != "unjudged"] == []


def test_a_regex_this_computer_cannot_run_is_said_to_be_open() -> None:
    for path, rule in ((N, r"tag.h1@text##(?w)\bx"), (L, r":(?w)\bx")):
        (issue,) = ra.check(path, rule)
        assert issue["level"] == "warn" and "电脑无法判断" in issue["text"] and "fix" not in issue


@pytest.mark.parametrize("pattern, words", [
    ("(广告", "( 没有配对"), ("广告)", "多了一个 )"), ("[广告", "[ 没有配对"), ("*广告", "前面没有内容"), ("a**", "连着写了两个"), ("[z-a]", "写反"), ("a\\", "反斜杠"),
    (r"(a)\2", "比括号还多"), (r"(?<=a+)b", "不能用 * 和 +"), ("(?P<n>a)", "(?<名字>…)"), ("a{3,1}", "次数写反"), ("a{", "{ 要写成 \\{"), ("广告{,3}", "{ 要写成 \\{"),
    ("a}", "} 要写成 \\}"), ("(?U)a", "(? 后面"), ("[a&&]", "少了一边"),
])
def test_a_regex_wrong_on_both_sides_is_named(pattern: str, words: str) -> None:
    issue = ra.check(N, f"tag.h1@text##{pattern}")[0]
    assert issue["code"] == "regex" and words in issue["text"]


@pytest.mark.parametrize("header, words", [
    ('{"User-Agent":"x"', "少了 }"), ('{"User-Agent" "x"}', "第 1 行第 15 个字附近"), ('{User-Agent:"x"}', "名字要用引号"), ("只有文字", "名字: 值"), ("名字：值: x", "名字：值"),
])
def test_a_header_nobody_can_read_is_explained(header: str, words: str) -> None:
    issue = ra.check("header", header)
    assert [one["code"] for one in issue] == ["json"] and words in issue[0]["text"]


def test_what_is_required_depends_on_the_entries() -> None:
    assert ra.check(L, " ", required=True)[0]["code"] == "required"
    assert set(ra.required_fields({"searchUrl": "/s"})) - set(ra.REQUIRED) == {"ruleSearch.bookList", "ruleSearch.name", "ruleSearch.bookUrl"}
    assert ra.required_fields({"exploreUrl": "a::/b"}) == list(ra.REQUIRED)


@pytest.mark.parametrize("path, values, codes", [
    (N, ["山"], []), (N, ["", " "], ["empty"]), (L, ["<li>a</li>"], []), (L, ["第一章"], ["element"]), (L, ['{"a":1}'], []),
    (U, ["https://a.test/1.html"], []), (U, ["https://a.test/第一章 渡口"], ["link"]), (U, ["https://a.test/<a"], ["link"]), (U, ["https://a.test/s?q=山,{\"a\":1}"], []),
])
def test_results_that_do_not_fit_the_field(path: str, values: list[str], codes: list[str]) -> None:
    assert [issue["code"] for issue in ra.check_result(path, values)] == codes
