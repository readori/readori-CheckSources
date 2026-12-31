"""R326: what the source maker must never do (review fixes).

* a page cannot plant anything executable in a rule (form action, OpenSearch, category links and names, class / id
  names, repeated lines, the site title);
* only the site that was typed in is contacted: redirects are judged hop by hop, the same holds for the engine's own
  requests and for the final validation chain;
* a verification / login / rate limit anywhere stops the whole run;
* the request cap, the pause between requests and the stop button also hold during validation;
* huge or hostile pages cost neither minutes nor memory.

Everything runs against local fixture sites (made-up names, 127.0.0.1 only).  Each test that says "the other site was
not contacted" starts a second server and checks that its request log is empty.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
import requests as real_requests

import maker_fixture_site as fixture_site
from maker_fixture_site import edited, redirect
from validator import net_guard
from validator import rule_tester
from validator import source_maker as sm
from validator import source_maker_cli as smc
from validator import validate_source_packages as vsp
from validator import workbench_cli as wb

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = "java.ajax"  # what a planted script would call; must never show up in a source or in a request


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


def make(url: str, **options):
    options.setdefault("interval", 0)
    return sm.make_source(url, **options)


def stage(result: dict, name: str) -> dict:
    return next(item for item in result["stages"] if item["stage"] == name)


def fetcher_for(site: fixture_site.Site, **options) -> sm.Fetcher:
    options = {"max_requests": 10, "interval": 0, "timeout": 5, "cancelled": lambda: False,
               "on_fetch": lambda *_args: None, **options}
    return sm.Fetcher(site.base + "/", **options)


def page_of(html: str, url: str = "http://127.0.0.1:9/book/7/") -> sm.Page:
    return sm.Page(url=url, final_url=url, status=200, text=html)


# ---------------------------------------------------------------------------
# inert rules: the one check
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "{{java.ajax('x')}}", "a{{b", "a}}b", "<js>1</js>", "</js>", "< JS >", "</ js>", "@js:1", "@JS : 1", "x@js:y",
    "@put:{a:b}", "@get:{a}", "@Get:{a}", "@webjs", "@webJs:1", "@webview", "{$.a}", "{ $.a }", "{$[0]}", "a\x00b",
    "a\x1bb",
])
def test_exec_fragment_finds_what_the_engine_would_run(text: str) -> None:
    assert sm.exec_fragment(text)
    assert sm.page_text(text) == "" and sm.page_url("http://a.test/" + text) == "" and sm.page_regex(text) == ""
    assert sm.rule_violation("ruleContent.content", "div@text" + text)
    assert sm.rule_violation("ruleContent.replaceRegex", "##" + text)
    assert sm.rule_violation("searchUrl", "http://a.test/s?q={{key}}&x=" + text)
    assert sm.rule_violation("exploreUrl", "玄幻::http://a.test/sort/" + text)
    assert sm.rule_violation("exploreUrl", "玄幻" + text + "::http://a.test/sort/1/")
    assert sm.rule_violation("bookSourceName", "书屋" + text)


@pytest.mark.parametrize("text", ["", "墨池书屋", "a{b}c", "$10", "js", "a@b.c", "{key}", "<b>bold</b>", "put: get:",
                                  "div.content@html", "第1章 (上)", "a|b", "a&&b"])
def test_exec_fragment_leaves_ordinary_text_alone(text: str) -> None:
    assert sm.exec_fragment(text) == ""


def test_only_the_tools_own_templates_are_allowed_and_only_where_it_writes_them() -> None:
    assert sm.exec_fragment("http://a.test/s?q={{key}}&p={{page}}", "url") == ""
    assert sm.exec_fragment("http://a.test/s?q={{key}}&p={{page}}") == "{{"
    assert sm.exec_fragment("http://a.test/s?q={{key }}", "url") and sm.exec_fragment("{{keyword}}", "url")
    assert sm.exec_fragment("http://a.test/book/{{$.id}}", "json") == ""
    assert sm.exec_fragment("{{$.data[0].id}}", "json") == "" and sm.exec_fragment("{{$.a}}", "url")
    for planted in ("{{$.id;java.ajax(1)}}", "{{$.a+b}}", "{{$..a}}", "{{$.a}}{{b}}", "{{ $.a }}"):
        assert sm.exec_fragment(planted, "json"), planted
    assert sm.rule_violation("searchUrl", "http://a.test/s?q={{key}}&page={{page}}") == ""
    assert sm.rule_violation("ruleSearch.bookUrl", "http://a.test/book/{{$.id}}") == ""
    assert sm.rule_violation("ruleSearch.bookUrl", "http://a.test/book/{{key}}")  # an address template is not a rule
    assert sm.rule_violation("ruleSearch.checkKeyWord", "{{$.id}}")  # a search word is never a template
    assert sm.rule_violation("bookSourceUrl", "http://a.test/{{key}}")


def test_page_strings_are_dropped_or_encoded_on_the_way_in() -> None:
    assert sm.page_text("  墨池   书屋\n") == "墨池 书屋"
    assert sm.page_text("玄幻{{x}}") == "" and sm.page_text("a<js>b") == ""
    assert sm.page_text("最新章节") == "最新章节" and sm.page_text("最新章节", rule_part=True) == "最新章节"
    for words in ("a@b", "a#b", "a{b", "a}b", "a<b", "a>b", "a&&b", "a||b", "a%%b"):
        assert sm.page_text(words) == words and sm.page_text(words, rule_part=True) == "", words
    # a URL: braces, angle brackets, quotes and blanks are percent-encoded, so ",{" can never start request options
    assert sm.page_url('http://a.test/s,{"webView":true}') == "http://a.test/s,%7B%22webView%22:true%7D"
    assert sm.page_url("http://a.test/a b<c>") == "http://a.test/a%20b%3Cc%3E"
    assert sm.page_url("http://a.test/s?q={x}") == "http://a.test/s?q=%7Bx%7D"
    assert sm.page_url("http://a.test/{{x}}") == "" and sm.page_url("http://a.test/@js:1") == ""
    assert sm.page_url("http://a.test/书/1.html") == "http://a.test/书/1.html"
    # a literal for replaceRegex: escaped, so none of it is rule syntax
    escaped = sm.page_regex("喜欢本书请加入书架 (a|b) #1 {2} &&")
    assert escaped and not sm.exec_fragment(escaped)
    for mark in ("#", "{", "}", "|", "&"):
        assert "\\" + mark in escaped and escaped.count(mark) == escaped.count("\\" + mark)
    assert sm._suffix_pattern("{{java.ajax(1)}}") == "" and sm._suffix_pattern("<js>1</js>") == ""
    assert sm._suffix_pattern("-墨池书屋") and not sm.exec_fragment(sm._suffix_pattern("-墨池书屋"))
    assert not sm.is_stable_token("{{x}}") and not sm.is_stable_token("@js:x") and sm.is_stable_token("grid")


@pytest.mark.parametrize("path, rule, fine", [
    ("searchUrl", 'http://a.test/s,{"method":"POST","body":"k={{key}}&t=1","charset":"gbk"}', True),
    ("searchUrl", 'http://a.test/s?q={{key}},{"charset":"shift_jis"}', True),
    ("searchUrl", "", True),
    ("searchUrl", 'http://a.test/s?q={{key}},{"webView":true}', False),
    ("searchUrl", 'http://a.test/s?q={{key}},{"method":"POST","body":"k={{key}}","js":"java.ajax(1)"}', False),
    ("searchUrl", 'http://a.test/s?q={{key}},{"headers":{"Cookie":"a=b"}}', False),
    ("searchUrl", 'http://a.test/s,{"method":"POST","body":"k={{key}}&x={{java.ajax(1)}}"}', False),
    ("searchUrl", 'http://a.test/s,{"method":"DELETE","body":"k={{key}}"}', False),
    ("searchUrl", 'http://a.test/s,{"method":"POST","body":"k={{key}}","charset":"gbk\\"}@js:1"}', False),
    ("searchUrl", 'http://a.test/s?q={{key}},{not json', False),
    ("searchUrl", "http://a.test/s?q={{key}}&x={y}", False),
    ("searchUrl", "javascript:alert(1)//{{key}}", False),
    ("searchUrl", "data:text/html,{{key}}", False),
    ("exploreUrl", "玄幻::http://a.test/sort/1/{{page}}/\n都市::http://a.test/sort/2/", True),
    ("exploreUrl", "玄幻::http://a.test/sort/1/\n<js>java.ajax(1)</js>", False),
    ("exploreUrl", "http://a.test/sort/1/", False),
    ("exploreUrl", '[{"title":"玄幻","url":"http://a.test/sort/1/"}]', False),
    ("exploreUrl", '玄幻::http://a.test/sort/1/,{"webView":true}', False),
    ("exploreUrl", "玄幻[完本]::http://a.test/sort/1/", True),
    ("exploreUrl", "[玄幻]::http://a.test/sort/1/", False),  # a line that starts like a JSON list
    ("exploreUrl", "@玄幻::http://a.test/sort/1/", False),
    ("exploreUrl", "都市::http://a.test/sort/2/\n @历史::http://a.test/sort/3/", False),
    ("exploreUrl", "玄幻&&都市::http://a.test/sort/1/", False),  # separators of the rule language
    ("exploreUrl", "玄幻||都市::http://a.test/sort/1/", False),
    ("bookSourceUrl", "http://a.test", True),
    ("bookSourceUrl", "http://a.test,{\"webView\":true}", False),
    ("header", '{"User-Agent":"Mozilla/5.0"}', True),
    ("header", '{"User-Agent":"Mozilla/5.0","Cookie":"a=b"}', False),
    ("header", "@js:JSON.stringify({})", False),
    ("header", '{"User-Agent":"{{java.ajax(1)}}"}', False),
    ("ruleContent.content", "div#content@html", True),
    ("ruleContent.replaceRegex", "##请记住本站最新网址|喜欢本书", True),
    ("ruleToc.chapterList", "div#list dd a", True),
    ("ruleSearch.checkKeyWord", "山河故人", True),
    ("ruleContent.webJs", "document.title", False),  # fields this tool never writes are refused outright
    ("ruleContent.sourceRegex", ".*", False),
    ("ruleBookInfo.init", "div", False),
    ("ruleToc.preUpdateJs", "1", False),
    ("ruleNope.name", "div", False),
    ("loginUrl", "http://a.test/login", True),
    ("loginUrl", "http://a.test/search?q=%E5%B1%B1&page=1", True),
    ("loginUrl", "http://a.test/login?token=abc", False),
    ("loginUrl", "http://a.test/login#top", False),
    ("loginUrl", "http://u.test:pw@a.test/login", False),
    ("loginUrl", "http://a.test/login,{\"webView\":true}", False),
    ("loginUrl", "@js:java.startBrowser('http://a.test')", False),
    ("loginCheckJs", "1", False),
    ("jsLib", "function a(){}", False),
    ("bookUrlPattern", ".*", False),
    ("concurrentRate", "1", False),
    ("enabledCookieJar", True, True),
    ("enabledCookieJar", "<js>true</js>", False),
    ("bookSourceType", 0, True),
    ("bookSourceType", "0", False),
])
def test_rule_violation_is_the_single_gate(path: str, rule, fine: bool) -> None:
    assert (sm.rule_violation(path, rule) == "") is fine


def test_the_replay_gate_never_hands_an_unsafe_rule_to_the_engine(monkeypatch) -> None:
    calls: list[str] = []
    real = rule_tester.test_rule

    def spy(source, path, **options):
        calls.append(str(options.get("rule")))
        return real(source, path, **options)

    evaluated: list[str] = []
    real_content = vsp.evaluate_content_rule_with_inline_replace_guard

    def content_spy(rule, *args, **options):
        evaluated.append(str(rule))
        return real_content(rule, *args, **options)

    monkeypatch.setattr(rule_tester, "test_rule", spy)
    monkeypatch.setattr(vsp, "evaluate_content_rule_with_inline_replace_guard", content_spy)
    maker = sm.Maker("http://127.0.0.1:9/")
    page = page_of('<html><body><div id="content">' + "正文。" * 80 + "</div><dl><dd><a href='/1.html'>第1章</a></dd></dl></body></html>")
    assert maker.replay("ruleContent.content", "div#content@text", page).ok and calls == ["div#content@text"]
    assert maker.replay_content("div#content@text", page).startswith("正文。")
    seen = list(evaluated)
    assert seen and set(seen) == {"div#content@text"}
    for path, rule, extra in (
            ("ruleContent.content", "div#content@text@js:java.ajax('http://127.0.0.1:9/x')", {}),
            ("ruleContent.content", "<js>java.ajax('http://127.0.0.1:9/x')</js>", {}),
            ("ruleBookInfo.name", "{{java.ajax('http://127.0.0.1:9/x')}}", {}),
            ("ruleContent.replaceRegex", "##a", {"content_rule": "@js:1"}),
            ("ruleToc.chapterName", "text", {"list_rule": "dd a@js:1"}),
            ("ruleContent.webJs", "1", {})):
        result = maker.replay(path, rule, page, **extra)
        assert not result.ok and result.error == "unsafe rule"
    assert maker.replay_content("div#content@text@js:1", page) == ""
    assert calls == ["div#content@text"] and evaluated == seen  # none of the unsafe ones reached the engine
    with pytest.raises(sm.UnsafeRule):
        maker.note("ruleContent.content", sm.Cand("<js>1</js>", sm.CONF_HIGH, "x"))
    with pytest.raises(sm.UnsafeRule):
        maker.check_source({"bookSourceUrl": "http://127.0.0.1:9", "ruleContent": {"content": "@js:1"}})
    assert maker._search_page("http://127.0.0.1:9/s?q={{key}}&x={{java.ajax(1)}}", "山河") is None
    assert maker._search_page("http://127.0.0.1:9/s?q={{key}}", "{{java.ajax(1)}}") is None
    assert maker.fetcher.count == 0


def test_a_finished_source_is_scanned_again_before_it_is_written_out(sites) -> None:
    table = sites.start("table")
    result = make(table.base + "/", verify=False)
    assert result["usable"] and sm.source_violations(result["source"]) == []
    text = sm.dumps_source(result)
    assert json.loads(text)[0]["ruleContent"]["content"]
    for plant in (lambda s: s["ruleContent"].update(content=s["ruleContent"]["content"] + "@js:java.ajax(1)"),
                  lambda s: s["ruleToc"].update(chapterName="<js>1</js>"),
                  lambda s: s.update(searchUrl=s["bookSourceUrl"] + "/s?q={{key}}&x={{java.ajax(1)}}"),
                  lambda s: s.update(searchUrl=s["bookSourceUrl"] + '/s?q={{key}},{"webView":true}'),
                  lambda s: s.update(exploreUrl="@js:java.ajax(1)"),
                  lambda s: s.update(bookSourceName="书屋{{java.ajax(1)}}"),
                  lambda s: s.update(loginUrl="<js>1</js>"),
                  lambda s: s.update(jsLib="function a(){}"),
                  lambda s: s["ruleContent"].update(webJs="1"),
                  lambda s: s.update(ruleContent="@js:1")):
        tampered = json.loads(json.dumps(result))
        plant(tampered["source"])
        assert sm.source_violations(tampered["source"]) and sm.dumps_source(tampered) == ""
    assert sm.source_violations(None) and sm.source_violations([]) and sm.dumps_source({"source": None}) == ""


@pytest.mark.parametrize("shown, title", [
    ("玄幻", "玄幻"), ("  玄幻 \n 奇幻 ", "玄幻 奇幻"), ("[玄幻]", "玄幻"), ("【都市】", "都市"), ("@历史", "历史"),
    ("[ @言情", "言情"), ("玄幻::修真", "玄幻 修真"), ("玄幻[完本]", "玄幻[完本]"),
    ("历史&&军事", ""), ("a||b", ""), ("C#", ""), ("a@b", ""), ("<b>x</b>", ""), ("{x}", ""), ("@js:1", ""),
    ("[{{java.ajax(1)}}]", ""), ("", ""), ("[]", ""), ("@", ""),
])
def test_category_names_become_plain_entry_titles(shown: str, title: str) -> None:
    assert sm.category_title(shown) == title
    if title:
        assert sm.rule_violation("exploreUrl", title + "::http://a.test/sort/1/") == ""


def test_awkward_category_names_are_trimmed_or_left_out(sites) -> None:
    def wrap(inner, method, path, query, body):
        response = inner(method, path, query, body)
        if response[0] != 200 or b'<a href="/sort/1/">' not in response[2]:
            return response
        response = edited(response, '<a href="/sort/1/">玄幻</a>', '<a href="/sort/1/">[玄幻]</a>')
        response = edited(response, '<a href="/sort/2/">都市</a>', '<a href="/sort/2/">@都市</a>')
        return edited(response, '<a href="/sort/3/">历史</a>', '<a href="/sort/3/">历史&amp;&amp;军事</a>')

    mine = sites.wrapped("table", wrap)
    result = make(mine.base + "/")
    lines = result["source"]["exploreUrl"].split("\n")
    assert [line.split("::")[0] for line in lines] == ["玄幻", "都市"]  # trimmed, trimmed, left out
    assert result["status"] == "pass" and sm.source_violations(result["source"]) == []


@pytest.mark.parametrize("raw", [
    "a.test/@js:1", "http://a.test/book/@js:java.ajax(1)", "https://a.test/x@get:y", "a.test/@put:x", "a.test/@webjs",
    "a.test/@WebView", "http://a.test/{{key}}", "a.test/<js>1</js>", "http://a.test/?q=}}", "a.test/{$.a}",
    "http://a.test/a\x1bb",
])
def test_an_address_with_script_text_is_refused_before_anything_starts(sites, raw: str, capsys) -> None:
    with pytest.raises(ValueError, match="脚本"):
        sm.normalize_input_url(raw)
    with pytest.raises(ValueError, match="脚本"):
        sm.Maker(raw)
    with pytest.raises(ValueError, match="脚本"):
        smc.check_rpc_params({"url": raw})
    assert wb.main(["make", raw, "--interval", "0"]) == wb.EXIT_USAGE
    assert "脚本" in capsys.readouterr().err


def test_an_address_with_script_text_costs_no_request(sites, tmp_path: Path, capsys) -> None:
    table = sites.start("table")
    out = tmp_path / "made.json"
    assert wb.main(["make", table.base + "/book/1/@js:1", "--interval", "0", "--out", str(out)]) == wb.EXIT_USAGE
    assert "脚本" in capsys.readouterr().err and table.log == [] and not out.exists()
    messages: list[dict] = []
    server = wb.RpcServer(messages.append)
    server.handle({"id": 7, "method": "make", "params": {"url": table.base + "/@js:1"}})
    assert [m for m in messages if m.get("id") == 7 and "脚本" in str(m.get("error"))] and table.log == []
    assert sm.normalize_input_url(table.base + "/book/1/") == table.base + "/book/1/"  # ordinary ones are untouched


# ---------------------------------------------------------------------------
# inert rules: hostile pages, end to end
# ---------------------------------------------------------------------------

def _planted(other: fixture_site.Site, kind: str):
    """``wrap`` for ``Sites.wrapped("table", ...)`` that plants a script in one place of the site's pages."""
    hit = other.base + "/pwned"
    call = f"java.ajax('{hit}')"

    def wrap(inner, method, path, query, body):
        response = inner(method, path, query, body)
        if response[0] != 200:
            return response
        text = response[2].decode("utf-8")
        if kind == "form-template" and 'action="/search"' in text:
            return edited(response, 'action="/search"', 'action="/search?x={{' + call + '}}"')
        if kind == "form-options" and 'action="/search"' in text:
            return edited(response, 'action="/search"',
                          "action='/search,{\"webView\":true,\"js\":\"" + call.replace("'", "") + "\"}'")
        if kind == "form-input" and 'name="searchkey">' in text:
            return edited(response, 'name="searchkey">',
                          'name="searchkey"><input type="hidden" name="t{{' + call + '}}" value="<js>' + call + '</js>">'
                          '<input type="hidden" name="u" value="1&x={{' + call + '}},{&quot;webView&quot;:true}">')
        if kind == "opensearch" and path == "/":
            return edited(response, "</title>", '</title><link rel="search" type="application/opensearchdescription+xml" '
                                                'href="/opensearch.xml">')
        if kind == "category" and '<a href="/sort/1/">玄幻</a>' in text:
            return edited(edited(response, '<a href="/sort/1/">玄幻</a>', '<a href="/sort/1/?x={{' + call + '}}">玄幻</a>'),
                          '<a href="/sort/2/">都市</a>', '<a href="/sort/2/">都市{{' + call + '}}</a>')
        if kind == "class" and 'class="grid"' in text:
            return edited(response, 'class="grid"', 'class="{{' + call + '}}" id="@js:' + call + '"')
        if kind == "class" and 'id="list"' in text:
            return edited(edited(response, 'id="list"', 'id="<js>' + call.replace("'", "") + '</js>" class="@js:' + call + '"'),
                          'id="info"', 'id="{{' + call + '}}"')
        if kind == "class" and 'id="content"' in text:
            return edited(response, 'id="content"', 'id="@js:' + call + '" class="{{' + call + '}}"')
        if kind == "lines" and fixture_site.AD_LINES[0] in text:
            return edited(response, fixture_site.AD_LINES[0],
                          "&lt;js&gt;" + call + "&lt;/js&gt;<br><br>@js:" + call + "<br><br>看书{{" + call + "}}"
                          "<br><br>" + fixture_site.AD_LINES[0])
        if kind == "title" and "<title>" in text:
            return edited(edited(response, "<title>", "<title>{{" + call + "}}"), "</title>", "<js>" + call + "</js></title>")
        return response

    def opensearch(inner, method, path, query, body):
        if path == "/opensearch.xml":
            xml = ('<?xml version="1.0"?><OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">'
                   "<ShortName>fixture</ShortName>"
                   '<Url type="text/html" template="/search?searchkey={searchTerms}&amp;x={{' + call + '}}"/>'
                   '<Url type="text/html" template="/search?searchkey={searchTerms},{&quot;webView&quot;:true}"/>'
                   '<Url type="text/html" template="/find?searchkey={searchTerms}&lt;js&gt;' + call + '&lt;/js&gt;"/>'
                   "</OpenSearchDescription>")
            return 200, "application/opensearchdescription+xml", xml.encode("utf-8"), {}
        return wrap(inner, method, path, query, body)

    return opensearch if kind == "opensearch" else wrap


@pytest.mark.parametrize("kind", ["form-template", "form-options", "form-input", "opensearch", "category", "class",
                                  "lines", "title"])
def test_a_page_cannot_plant_a_script_in_the_source(sites, kind: str) -> None:
    other = sites.other()
    mine = sites.wrapped("table", _planted(other, kind))
    result = make(mine.base + "/")
    source = result["source"]
    text = sm.dumps_source(result)
    assert result["status"] in ("pass", "partial") and source is not None and text, result["message"]
    assert sm.source_violations(source) == []
    assert other.log == []  # nothing the page planted was ever run
    blob = json.dumps(result, ensure_ascii=False, default=str)
    for needle in (PAYLOAD, "pwned", "webView", "<js>", "@js:"):
        assert needle not in text and needle not in json.dumps(source, ensure_ascii=False), needle
    if kind == "form-options":
        # the stray braces of this address are percent-encoded: it stays an address (which the site answers with a
        # 404), it can never become request options
        assert all("{" not in path and '"' not in path for path in mine.paths)
        assert ",{" not in source["searchUrl"] and "%7B" not in source["searchUrl"]
        assert any(path.startswith("/search,%7B%22webView%22") for path in mine.paths)
    else:
        assert not any(PAYLOAD in path or "pwned" in path or "%7B" in path.upper() for path in mine.paths), mine.paths
    assert all(PAYLOAD not in str(entry["body"]) for entry in mine.log)
    # the planted text may be quoted in the report as a refused candidate, but never as a rule
    assert all(PAYLOAD not in item["rule"] for item in result["rules"])
    if kind in ("form-template", "form-input"):
        assert source["searchUrl"] == "" and source["ruleSearch"] == {} and stage(result, "search")["status"] == "fail"
        assert "会被当成脚本执行" in stage(result, "search")["message"]
        assert not any(path.startswith("/search") for path in mine.paths)  # no guessing around a refused form
        assert PAYLOAD not in blob  # not even quoted in the report
    if kind == "opensearch":
        assert "/opensearch.xml" in mine.paths and "/find" not in "".join(mine.paths)
        assert source["searchUrl"].replace("{{key}}", "").count("{") == 0
    if kind == "category":
        lines = source["exploreUrl"].split("\n")
        assert len(lines) >= 1 and all("::" in line and "{{" not in line.replace("{{page}}", "") for line in lines)
        assert not any(line.startswith("都市") for line in lines)  # the entry with a planted name is left out
        assert not any("/sort/1/?x" in line for line in lines)
    if kind == "lines":
        purify = source["ruleContent"].get("replaceRegex", "")
        assert purify.startswith("##") and all(line in purify.replace("\\", "") for line in fixture_site.AD_LINES)
    if kind == "title":
        assert source["bookSourceName"] and "{" not in source["bookSourceName"]
    assert result["status"] == "pass", (result["message"], result["problems"])  # the rest of the site still works


def test_an_unsafe_rule_that_reaches_the_end_stops_the_output(sites, monkeypatch) -> None:
    """The backstop behind every other check: whatever put it there, an executable rule in the finished source means
    no source at all, and the live validation is not started with it."""
    other = sites.other()
    mine = sites.start("table")
    real = sm.Maker.analyze_search

    def planted(self) -> None:
        real(self)
        self.search_url = self.origin + "/search?searchkey={{key}}&x={{java.ajax('" + other.base + "/pwned')}}"

    monkeypatch.setattr(sm.Maker, "analyze_search", planted)
    result = make(mine.base + "/")
    analysed = [path for path in mine.paths]
    assert result["status"] == "failed" and not result["ok"] and not result["usable"]
    assert result["source"] is None and sm.dumps_source(result) == ""
    assert "没有输出书源" in result["message"] and "搜索地址" in result["message"]
    assert stage(result, "verify")["status"] != "ok" and result["validation"] is None
    assert other.log == [] and len(analysed) == result["requests"] == 7  # the analysis only; validation never started
    assert smc.make_exit_code(result) == wb.EXIT_FAIL


# ---------------------------------------------------------------------------
# only the site that was typed in
# ---------------------------------------------------------------------------

def test_a_redirect_is_judged_hop_by_hop_before_it_is_requested(sites) -> None:
    other = sites.other()

    def route(method, path, query, body):
        if path == "/a":
            return redirect("/b")
        if path == "/b":
            return redirect(other.base + "/landing")
        return fixture_site.html(fixture_site.page("home", "<p>" + "home " * 30 + "</p>"))

    mine = sites.serve(route)
    fetcher = fetcher_for(mine)
    assert fetcher.get(mine.base + "/", stage="site").ok
    moved = fetcher.get(mine.base + "/a", stage="book")
    assert not moved.ok and moved.refused and moved.text == "" and moved.status == 0
    assert "别的网站" in moved.error and other.base in moved.error
    assert sm.detect_block(moved) == ("refused", moved.error)
    assert other.log == []  # the hop to the other site was refused before anything was sent
    assert mine.paths == ["/", "/a", "/b"] and fetcher.count == 3  # every hop on the site itself is counted
    assert fetcher.offsite == [other.base + "/landing"]
    direct = fetcher.get(other.base + "/book/1/", stage="book")
    assert direct.refused and "不是这个网站" in direct.error and other.log == [] and fetcher.count == 3


def test_the_entry_address_is_not_followed_to_another_site(sites) -> None:
    other = sites.other()
    mine = sites.serve(lambda method, path, query, body: redirect(other.base + "/"))
    result = make(mine.base + "/")
    assert (result["status"], result["blockCode"]) == ("blocked", "moved")
    assert other.base in result["message"] and "另一个网站" in result["message"] and "没有访问" in result["message"]
    assert other.log == [] and mine.paths == ["/"] and result["requests"] == 1
    assert result["source"] is None and sm.dumps_source(result) == "" and smc.make_exit_code(result) == wb.EXIT_FAIL


def test_a_chapter_that_redirects_to_another_site_is_not_followed(sites) -> None:
    other = sites.other()

    def wrap(inner, method, path, query, body):
        if path == "/book/1/1.html":
            return redirect(other.base + "/book/1/1.html")
        return inner(method, path, query, body)

    mine = sites.wrapped("table", wrap)
    result = make(mine.base + "/")
    assert other.log == []
    assert result["status"] == "failed" and not result["usable"] and sm.dumps_source(result) == ""
    content = stage(result, "content")
    assert content["status"] == "fail" and "别的网站" in content["message"] and other.base in content["message"]
    assert stage(result, "verify")["status"] == "skip"
    assert len(mine.log) == result["requests"] == 6 and mine.paths[2] == "/book/1/1.html"


@pytest.mark.parametrize("kind", ["redirect", "link"])
def test_validation_does_not_leave_the_site_either(sites, kind: str) -> None:
    """The site behaves during the analysis; when the validation chain comes by, the chapter leads to another site
    (a redirect, or absolute chapter links in the table of contents)."""
    other = sites.other()
    hits = {"toc": 0, "chapter": 0}

    def wrap(inner, method, path, query, body):
        response = inner(method, path, query, body)
        if path == "/book/1/":
            hits["toc"] += 1
            if kind == "link" and hits["toc"] > 1:
                status, content_type, payload, headers = response
                text = payload.decode("utf-8").replace('href="/book/1/', 'href="' + other.base + "/book/1/")
                return status, content_type, text.encode("utf-8"), headers
        if path == "/book/1/1.html":
            hits["chapter"] += 1
            if kind == "redirect" and hits["chapter"] > 1:
                return redirect(other.base + "/book/1/1.html")
        return response

    mine = sites.wrapped("table", wrap)
    result = make(mine.base + "/")
    assert other.log == []  # refused before anything was sent, in the validator's own sessions too
    assert hits["toc"] >= 2 and (kind == "link" or hits["chapter"] >= 2)  # the validation really got that far
    assert result["status"] == "partial" and not result["ok"]
    verify = stage(result, "verify")
    assert verify["status"] == "fail" and "别的网站" in verify["message"] and other.base in verify["message"]
    assert len(mine.log) == result["requests"] <= result["maxRequests"]


def test_the_gate_covers_every_session_of_the_engine(sites) -> None:
    """Rule replay, scripts and the validation chain open their own sessions (``requests.Session()`` inside the
    engine).  Inside the maker's scope all of them pass the same gate; outside nothing changes."""
    other = sites.other()
    mine = sites.start("table")
    assert vsp.requests.Session is net_guard.guarded_session_class()  # the engine's `requests` is the guarded shim
    fetcher = fetcher_for(mine, max_requests=4)
    assert net_guard.active_request_gate() is None
    with net_guard.request_gate_scope(fetcher):
        assert net_guard.active_request_gate() is fetcher
        session = vsp.requests.Session()
        with pytest.raises(real_requests.exceptions.ConnectionError):
            session.get(other.base + "/x", timeout=5)
        with pytest.raises(real_requests.exceptions.ConnectionError):
            vsp.requests.get(other.base + "/y", timeout=5)
        assert other.log == [] and fetcher.count == 0 and len(fetcher.offsite) == 2  # refused ones cost nothing
        for number in range(1, 5):
            assert vsp.requests.Session().get(mine.base + f"/book/{number}/", timeout=5).status_code == 200
        assert fetcher.count == 4 and fetcher.left == 0 and not fetcher.halt_reason  # the last allowed one is fine
        with pytest.raises(sm._Halt):
            session.get(mine.base + "/book/5/", timeout=5)
        assert fetcher.halt_reason == "budget"
        with pytest.raises(sm._Halt):  # and once stopped, nothing more leaves, whoever asks
            vsp.requests.Session().get(mine.base + "/", timeout=5)
        assert len(mine.log) == 4 and other.log == []
    assert net_guard.active_request_gate() is None
    assert vsp.requests.Session().get(other.base + "/outside", timeout=5).status_code == 200  # no scope, no gate
    assert other.paths == ["/outside"] and fetcher.count == 4


def test_a_stop_from_the_gate_is_not_swallowed_by_the_engine(sites) -> None:
    mine = sites.start("table")
    fetcher = fetcher_for(mine, max_requests=4)
    fetcher.block("rate_limited", "stop")
    with net_guard.request_gate_scope(fetcher):
        with pytest.raises(sm._Halt):  # fetch_text catches Exception; the stop is not one
            vsp.fetch_text(vsp.requests.Session(), mine.base + "/", timeout=5)
    assert mine.log == [] and not issubclass(sm._Halt, Exception)
    with pytest.raises(sm.SiteBlocked):
        fetcher.get(mine.base + "/", stage="site")
    assert mine.log == []


def test_request_gate_scope_is_per_context_and_nests() -> None:
    one, two = object(), object()
    seen: list[object] = []
    with net_guard.request_gate_scope(one):
        thread = threading.Thread(target=lambda: seen.append(net_guard.active_request_gate()))
        thread.start()
        thread.join()
        with net_guard.request_gate_scope(two):
            assert net_guard.active_request_gate() is two
        assert net_guard.active_request_gate() is one
    assert net_guard.active_request_gate() is None and seen == [None]  # another thread is not affected


# ---------------------------------------------------------------------------
# verification / login / rate limit anywhere stops the whole run
# ---------------------------------------------------------------------------

def _gate_page(kind: str) -> fixture_site.Response:
    if kind == "429":
        return fixture_site.html(fixture_site.page("Too Many Requests", "<h1>429</h1>"), status=429)
    if kind == "403":
        return fixture_site.html(fixture_site.page("Forbidden", "<h1>403 Forbidden</h1>"), status=403)
    if kind == "401":
        return fixture_site.html(fixture_site.page("Unauthorized", "<h1>401</h1>"), status=401)
    if kind == "captcha":
        return fixture_site.html(fixture_site.page("安全验证", '<p>请输入验证码后继续访问</p><img src="/captcha.png">'
                                                           '<form action="/verify"><input name="code"></form>'))
    if kind == "login":
        return fixture_site.SITES["login"]()("GET", "/", "", b"")
    return fixture_site.SITES["challenge"]()("GET", "/", "", b"")


GATE_CODES = {"429": "rate_limited", "403": "forbidden", "401": "forbidden", "captcha": "captcha", "login": "login",
              "challenge": "challenge"}


@pytest.mark.parametrize("kind", sorted(GATE_CODES))
def test_a_gate_on_a_chapter_page_stops_everything(sites, kind: str) -> None:
    def wrap(inner, method, path, query, body):
        return _gate_page(kind) if path == "/book/1/1.html" else inner(method, path, query, body)

    mine = sites.wrapped("table", wrap)
    result = make(mine.base + "/")
    assert (result["status"], result["blockCode"]) == ("blocked", GATE_CODES[kind]), result["message"]
    assert mine.paths == ["/", "/book/1/", "/book/1/1.html"] and result["requests"] == 3  # and not one more
    assert result["source"] is None and not result["usable"] and sm.dumps_source(result) == ""
    assert result["message"] in result["problems"]
    assert smc.make_exit_code(result) == wb.EXIT_INTERACTION == 3


@pytest.mark.parametrize("kind", ["429", "captcha", "challenge"])
def test_a_gate_during_validation_stops_everything_and_nothing_is_retried(sites, monkeypatch, kind: str) -> None:
    hits = {"toc": 0}

    def wrap(inner, method, path, query, body):
        if path == "/book/1/":
            hits["toc"] += 1
            if hits["toc"] > 1:
                return _gate_page(kind)
        return inner(method, path, query, body)

    monkeypatch.setattr(sm.Maker, "_switch", lambda *_args: pytest.fail("a blocked validation must not try again"))
    mine = sites.wrapped("table", wrap)
    result = make(mine.base + "/")
    assert (result["status"], result["blockCode"]) == ("blocked", GATE_CODES[kind]), result["message"]
    assert hits["toc"] == 2 and mine.paths[-1] == "/book/1/"  # the gate was the last thing requested
    assert len(mine.log) == result["requests"] and result["source"] is None and sm.dumps_source(result) == ""
    assert smc.make_exit_code(result) == wb.EXIT_INTERACTION


@pytest.mark.parametrize("verdict, reason, code", [
    ("needsInteraction", "", "captcha"), ("needsInteraction", "whatever the engine says", "captcha"),
    ("fail", "search: rate limited", "rate_limited"), ("fail", "access temporarily blocked", "rate_limited"),
    ("fail", "Cloudflare challenge page", "challenge"), ("fail", "verification required", "captcha"),
    ("fail", "login required", "login"), ("fail", "HTTP 403 Forbidden", "forbidden"),
    ("fail", "content empty", None), ("pass", "", None), ("", "", None),
])
def test_what_the_validation_chain_concludes_about_the_site_also_stops_the_run(verdict, reason, code) -> None:
    found = sm._engine_block(verdict, reason)
    assert (found[0] if found else None) == code
    if code:
        assert code in sm.STOP_BLOCK_CODES and found[1]


def test_a_validation_that_needs_interaction_is_blocked_not_retried(sites, monkeypatch) -> None:
    mine = sites.start("table")
    monkeypatch.setattr(sm.Maker, "_switch", lambda *_args: pytest.fail("must not try again"))
    monkeypatch.setattr(sm.debug_engine, "validate_one",
                        lambda *_args, **_kw: {"passed": False, "verdict": "needsInteraction", "stages": {},
                                               "detail": {}, "failureReason": "login required"})
    result = make(mine.base + "/")
    assert (result["status"], result["blockCode"]) == ("blocked", "login")
    assert result["source"] is None and smc.make_exit_code(result) == wb.EXIT_INTERACTION
    assert len(mine.log) == result["requests"] == 7  # the analysis; nothing after the verdict


# -- a verification or login only counts when the page is a gate, not when it is content ------------------

PROSE = ("巷口的风在黄昏前停了，檐下的铜铃却还在响。她把伞靠在门边，听见屋里有人翻书。"
         "桌上那盏灯点了一夜，灯芯结了花，油却没有少。他说这条巷子从前是通到河边去的，后来河改了道，巷子就断在墙根底下。"
         "卖豆腐的老人每天清早从这里过，担子一头是豆腐，一头是他的小孙女。孩子不怕生，见了谁都笑，手里总攥着半块糖。"
         "雨是后半夜下起来的，先是瓦上沙沙的一阵，接着檐水就连成了线。她起来关窗，看见对面楼上的灯也亮了，有人影在帘子后面站了很久。")
assert sm.PROSE_MIN_CHARS <= len(PROSE) < 400  # a short chapter, but a chapter
LOGIN_BOX = ('<form class="login" action="/login" method="post"><input type="text" name="user">'
             '<input type="password" name="pass"><input type="submit" value="登录"></form>')
COMMENT_FORM = ('<script src="/static/recaptcha/api.js" async defer></script><form class="comment" action="/comment" method="post">'
                '<textarea name="text"></textarea><label>验证码</label><input type="text" name="captcha">'
                '<img src="/captcha.png" alt="captcha"><div class="g-recaptcha" data-sitekey="fixture"></div>'
                '<input type="submit" value="发表评论"></form>')
CHAPTER_NAV = '<div class="bottem"><a href="/book/1/1.html">上一章</a><a href="/book/1/">章节目录</a><a href="/book/1/3.html">下一章</a></div>'


def _chapter(text: str, extra: str = "", head: str = "") -> sm.Page:
    return page_of(fixture_site.page("第二章 旧巷-青石巷的灯", head + '<h1>第二章 旧巷</h1><div id="content">' + text + "</div>"
                                     + CHAPTER_NAV + extra), "http://127.0.0.1:9/book/1/2.html")


@pytest.mark.parametrize("name, page", [
    # the word is part of the story; nothing on the page asks for a code
    ("story mentions a code", _chapter("手机响了一声，是一条短信，上面写着验证码。" + PROSE)),
    ("very short chapter", _chapter("他把验证码念了一遍，没有人应。" + PROSE[:60])),  # too short to count as prose, but no control
    ("captcha word in a script only", _chapter(PROSE, '<script>var captchaUrl = "/captcha"; // 验证码</script>')),
    # a comment form under the chapter loads a verification script and has its own code field
    ("comment form with a widget", _chapter(PROSE, COMMENT_FORM)),
    ("comment form, story mentions a code", _chapter("短信里是验证码。" + PROSE, COMMENT_FORM)),
    # an ordinary page with a login box somewhere on it
    ("chapter with a login box", _chapter(PROSE, "", LOGIN_BOX)),
    ("chapter with both", _chapter("验证码又发来一次。" + PROSE, COMMENT_FORM, LOGIN_BOX)),
    ("book page with a login box", page_of(fixture_site.page(
        "青石巷的灯", LOGIN_BOX + '<div id="info"><h1>青石巷的灯</h1><p>作者：沈砚秋</p><p>一条断在墙根底下的旧巷，和巷子里住过的人。</p></div>',
        head='<meta property="og:type" content="novel"><meta property="og:novel:book_name" content="青石巷的灯">'))),
    ("chapter list with a login box", page_of(fixture_site.page(
        "青石巷的灯", LOGIN_BOX + "<dl>" + "".join(f'<dd><a href="/book/1/{n}.html">第{n}章 旧巷</a></dd>' for n in range(1, 6))
        + "</dl>"))),
])
def test_content_with_a_code_word_a_widget_or_a_login_box_is_still_content(name: str, page: sm.Page) -> None:
    assert len(page.visible_text) < 1500 and page.text.lower().count("<a ") < 8  # the kind of page the check looks at
    assert sm.detect_block(page) is None, name


@pytest.mark.parametrize("name, body, code", [
    ("code form", '<p>请输入验证码后继续访问</p><img src="/captcha.png"><form action="/verify"><input name="code"></form>', "captcha"),
    ("code field only", '<form action="/check" method="post"><p>安全验证：请输入验证码</p><input type="text" name="vcode"></form>', "captcha"),
    ("widget", '<h1>人机验证</h1><p>请完成下面的验证后继续。</p><div class="g-recaptcha" data-sitekey="fixture"></div>'
               '<script src="/static/recaptcha/api.js"></script>', "captcha"),
    ("widget, english", '<h1>Security check</h1><p>Please complete the captcha to continue.</p>'
                        '<iframe src="/captcha/frame"></iframe>', "captcha"),
    ("long explanation", "<p>" + "您的访问过于频繁，为了保证其他读者能够正常阅读，需要先确认您不是机器人。" * 2
                         + '请输入验证码。</p><form action="/verify"><img src="/captcha.png"><input name="code"></form>', "captcha"),
    ("login form", '<form action="/login" method="post"><input type="text" name="user"><input type="password" name="pass">'
                   '<input type="submit" value="登录"></form><p>请先登录后再阅读。</p>', "login"),
    ("login with a notice", "<h1>会员登录</h1><p>本站部分内容仅对注册会员开放，请先登录。没有账号的读者可以先注册。</p>" + LOGIN_BOX, "login"),
    ("login with a code", "<p>请先登录，并输入验证码。</p>" + LOGIN_BOX.replace('<input type="submit"', '<input name="captcha"><img src="/captcha.png"><input type="submit"'), "captcha"),
])
def test_real_gates_still_stop_the_tool(name: str, body: str, code: str) -> None:
    found = sm.detect_block(page_of(fixture_site.page("提示", body)))
    assert found is not None and found[0] == code and code in sm.STOP_BLOCK_CODES, name


TURNSTILE_BY_SCRIPT = ('<h1>One more step</h1><div id="box"></div>'
                       '<script src="//challenges.cloudflare.com/turnstile/v0/api.js?render=explicit" defer></script>'
                       '<script>window.onload = function () { turnstile.render("#box", {sitekey: "k"}); };</script>')
WIDGET = '<div class="cf-turnstile" data-sitekey="k"></div>'


@pytest.mark.parametrize("name, body", [
    ("drawn by script", TURNSTILE_BY_SCRIPT),
    ("script file only", '<h1>One more step</h1><div id="box"></div>'
                         '<script src="//challenges.cloudflare.com/turnstile/v0/api.js" defer></script>'),
    ("render call only", '<h1>One more step</h1><div id="box"></div><script>grecaptcha.render("box")</script>'),
    ("with a logo and hidden fields", '<img src="/logo.png"><form><input type="hidden" name="t"></form>' + WIDGET),
])
def test_a_verification_drawn_by_script_is_still_a_gate(name: str, body: str) -> None:
    found = sm.detect_block(page_of(fixture_site.page("提示", body)))
    assert found is not None and found[0] == "challenge", (name, found)


@pytest.mark.parametrize("name, body", [
    ("search box", '<h1>搜索</h1><form action="/search"><input name="q" type="text"><input type="submit"></form>' + WIDGET),
    ("search box without a type", '<form action="/search"><input name="q"></form>' + WIDGET),
    ("search by script widget", '<form action="/s"><input type="search" name="q"></form>' + TURNSTILE_BY_SCRIPT),
    ("nothing found", '<p>没有找到结果</p><form action="/search"><input type="text" name="key"></form>' + WIDGET),
    ("comic chapter", '<a href="/1">上一话</a><img src="/p/1.jpg"><img src="/p/2.jpg"><a href="/3">下一话</a>' + WIDGET),
    ("lazy comic chapter", '<img data-src="/p/1.jpg" src="/loading.gif.png?x"><img data-src="/p/2.jpg">'
                           '<img data-src="/p/3.jpg">' + WIDGET),
])
def test_a_page_with_a_form_or_pictures_and_a_widget_is_not_a_gate(name: str, body: str) -> None:
    found = sm.detect_block(page_of(fixture_site.page("提示", body)))
    assert found is None or found[0] not in ("challenge", "captcha"), (name, found)


def test_status_based_stops_do_not_depend_on_what_the_page_looks_like() -> None:
    chapter = _chapter(PROSE, COMMENT_FORM, LOGIN_BOX)
    for status, code in ((429, "rate_limited"), (403, "forbidden"), (401, "forbidden")):
        page = sm.Page(url=chapter.url, final_url=chapter.url, status=status, text=chapter.text)
        assert sm.detect_block(page)[0] == code
    shield = fixture_site.SITES["challenge"]()("GET", "/", "", b"")
    page = sm.Page(url=chapter.url, final_url=chapter.url, status=shield[0], text=shield[2].decode("utf-8"))
    assert sm.detect_block(page)[0] == "challenge"


def test_a_site_with_short_chapters_comment_forms_and_a_login_box_is_made(sites) -> None:
    """End to end: every chapter is short, mentions a code, has a comment form with a verification widget, and
    every page has a login box.  None of that is a gate."""
    def wrap(inner, method, path, query, body):
        response = inner(method, path, query, body)
        if response[0] != 200:
            return response
        status, content_type, payload, headers = response
        text = payload.decode("utf-8").replace('<div class="nav">', LOGIN_BOX + '<div class="nav">')
        if path.endswith(".html"):
            number = path.rsplit("/", 1)[1][:-5]
            start, end = text.index('<div id="content">'), text.index('<div class="bottem">')
            story = f"第{number}封短信里是验证码，他没有回。" + PROSE + f"这是他数到的第{number}盏灯。"
            text = text[:start] + '<div id="content">' + story + "</div>" + COMMENT_FORM + text[end:]
        return status, content_type, text.encode("utf-8"), headers

    mine = sites.wrapped("nosearch", wrap)
    result = make(mine.base + "/")
    assert result["status"] == "pass", (result["message"], result["problems"])
    assert result["blockCode"] == "" and stage(result, "content")["status"] == "ok"
    assert sum(1 for path in mine.paths if path.endswith(".html")) >= 3  # chapters were read, in the analysis and live


# ---------------------------------------------------------------------------
# cap, pause and stop button during validation
# ---------------------------------------------------------------------------

def test_a_failed_request_counts_and_is_followed_by_the_pause(sites) -> None:
    stamps: list[float] = []

    def route(method, path, query, body):
        stamps.append(time.monotonic())
        if path == "/drop":
            return 200, "text/html", b"", {"X-Fixture-Drop": "1"}
        return fixture_site.html(fixture_site.page("home", "<p>" + "home " * 30 + "</p>"))

    mine = sites.serve(route)
    fetcher = fetcher_for(mine, interval=0.4, max_requests=4)
    dropped = fetcher.get(mine.base + "/drop", stage="site")
    assert not dropped.ok and dropped.status == 0 and not dropped.refused
    used = fetcher.count
    assert used == len(mine.log) >= 1  # every attempt that reached the site is counted, although it failed
    assert fetcher.get(mine.base + "/", stage="site").ok
    assert fetcher.count == used + 1 == len(mine.log)
    assert stamps[-1] - stamps[-2] >= 0.35  # the pause also follows a failed request


def _verify_hook(maker: sm.Maker, action):
    """Call ``action`` once, at the first answer the validation chain receives."""
    state = {"done": False}
    inner = maker.on_event

    def on_event(event: dict) -> None:
        if inner is not None:
            inner(event)
        if not state["done"] and event.get("kind") == "make.fetch" and event.get("stage") == "verify":
            state["done"] = True
            action()

    maker.on_event = on_event


def test_stop_during_the_pause_before_a_validation_request(sites) -> None:
    mine = sites.start("table")
    stop = threading.Event()
    maker = sm.Maker(mine.base + "/", interval=0, cancelled=stop.is_set)
    at: dict[str, float] = {}

    def slow_down_then_stop() -> None:
        maker.fetcher.interval = 30.0  # the next request of the chain now has to wait for half a minute
        at["count"] = len(mine.log)
        threading.Timer(0.4, lambda: (at.update(stop=time.monotonic()), stop.set())).start()

    _verify_hook(maker, slow_down_then_stop)
    result = maker.run()
    waited = time.monotonic() - at["stop"]
    assert result["status"] == "cancelled" and result["source"] is None and sm.dumps_source(result) == ""
    assert waited < 3.0  # the pause is given up at once, not sat out
    assert at["count"] == 8 and len(mine.log) == result["requests"] == 8  # nothing left after the stop
    time.sleep(0.5)
    assert len(mine.log) == 8


def _cap_after_analysis(monkeypatch, extra: int) -> None:
    """Leave the validation chain exactly ``extra`` requests."""
    real = sm.Maker.run_verify

    def run_verify(self) -> bool:
        self.fetcher.max_requests = self.fetcher.count + extra
        return real(self)

    monkeypatch.setattr(sm.Maker, "run_verify", run_verify)


def test_the_last_request_inside_the_cap_is_not_reported_as_over_the_cap(sites, monkeypatch) -> None:
    mine = sites.start("table")
    _cap_after_analysis(monkeypatch, 5)  # the chain of this site needs exactly five
    result = make(mine.base + "/")
    assert result["status"] == "pass" and stage(result, "verify")["status"] == "ok"
    assert len(mine.log) == result["requests"] == result["maxRequests"] == 12
    assert "上限" not in json.dumps([result["message"], result["problems"], result["stages"]], ensure_ascii=False)


def test_one_request_short_stops_at_the_cap_and_says_so(sites, monkeypatch) -> None:
    mine = sites.start("table")
    _cap_after_analysis(monkeypatch, 4)
    monkeypatch.setattr(sm.Maker, "_switch", lambda *_args: pytest.fail("running out of requests is not a rule problem"))
    result = make(mine.base + "/")
    assert result["status"] == "partial" and result["usable"]
    verify = stage(result, "verify")
    assert verify["status"] == "fail" and "上限" in verify["message"]
    assert len(mine.log) == result["requests"] == result["maxRequests"] == 11  # the twelfth was never sent


# ---------------------------------------------------------------------------
# hostile sizes
# ---------------------------------------------------------------------------

JUNK = {
    "open angle": "<" * 1_000_000,
    "open script": "<script " * 125_000,
    "open input": "<input " * 150_000,
    "open comment": "<!--" * 250_000,
    "open link": "<a href=x " * 100_000,
    "open url": "<Url " * 200_000,
    "ampersand": "&" * 1_000_000,
    "paywall words": "VIP " * 250_000,
    "mixed": "<a <b <!-- <script <style &lt; " * 33_000,
}


@pytest.mark.parametrize("name", sorted(JUNK))
def test_a_megabyte_of_broken_markup_is_read_in_linear_time(name: str) -> None:
    body = JUNK[name]
    assert len(body) >= 990_000
    page = page_of("<html><head><title>x</title></head><body>" + body + "</body></html>")
    started = time.perf_counter()
    sm.strip_markup(page.text)
    _ = page.visible_text
    sm.detect_block(page)
    list(sm.iter_tags(page.text, "url"))
    list(sm.iter_tags(page.text.lower(), "input", 400))
    sm.classify_page(page)
    assert time.perf_counter() - started < 6.0  # the old pattern needed minutes for a tenth of this


def test_strip_markup_keeps_the_words_and_drops_the_rest() -> None:
    text = sm.strip_markup('<p class="a">山河<b>故人</b></p><script>var a = "<p>no</p>";</script><style>p{}</style>'
                           "<!-- hidden <b>x</b> -->旧事<br/>1 < 2 &amp; 3<noscript>off</noscript>")
    assert "山河" in text and "故人" in text and "旧事" in text and "1 < 2 &amp; 3" in text  # entities are left as they are
    for gone in ("no", "hidden", "off", "var a", "p{}", "class"):
        assert gone not in text
    assert sm.strip_markup("") == "" and sm.strip_markup("plain") == "plain"
    assert "tail" not in sm.strip_markup("head<script>tail")  # an unclosed raw-text tag hides the rest, like a browser
    assert sm.strip_markup("a<!-- b").strip() == "a"
    assert list(sm.iter_tags('<Url type="a"><url type="b"/><urlx>', "url")) == ['<Url type="a">', '<url type="b"/>']
    assert len(list(sm.iter_tags("<input>" * 50, "input", 7))) == 50
    # a start that never closes inside the limit is passed over; the real tag right behind it is still found
    found = list(sm.iter_tags("<input " * 5 + "<input type=password>", "input", 40))
    assert len(found) == 1 and found[0].endswith("<input type=password>")
    login = page_of("<html><body>" + "<input " * 30 + '<form><input type="password" name="p"></form><p>请先登录</p></body></html>')
    assert sm.detect_block(login) == ("login", "网站要求先登录才能访问，工具不处理登录")


@pytest.mark.parametrize("with_length", [True, False])
def test_a_page_over_the_size_limit_is_not_read_to_the_end(sites, with_length: bool) -> None:
    huge = fixture_site.page("big", "<p>" + "字" * (sm.MAX_PAGE_BYTES // 3 + 400_000) + "</p>").encode("utf-8")
    assert len(huge) > sm.MAX_PAGE_BYTES

    def route(method, path, query, body):
        if path == "/big":
            return 200, "text/html; charset=utf-8", huge, {} if with_length else {"X-Fixture-No-Length": "1"}
        return fixture_site.html(fixture_site.page("home", "<p>" + "home " * 30 + "</p>"))

    mine = sites.serve(route)
    fetcher = fetcher_for(mine)
    page = fetcher.get(mine.base + "/big", stage="site")
    assert not page.ok and page.refused and page.text == "" and "3 MB" in page.error
    assert fetcher.oversize == [mine.base + "/big"] and fetcher.count == 1
    assert sm.detect_block(page) == ("refused", page.error)
    assert fetcher.get(mine.base + "/", stage="site").ok  # the run goes on with the other pages


@pytest.mark.parametrize("with_length", [True, False])
def test_an_oversized_chapter_is_reported_and_costs_no_extra_requests(sites, with_length: bool) -> None:
    huge = fixture_site.page("big", '<div id="content">' + "字" * (sm.MAX_PAGE_BYTES // 3 + 400_000) + "</div>").encode("utf-8")

    def wrap(inner, method, path, query, body):
        if path.startswith("/book/1/") and path.endswith(".html"):
            return 200, "text/html; charset=utf-8", huge, {} if with_length else {"X-Fixture-No-Length": "1"}
        return inner(method, path, query, body)

    mine = sites.wrapped("table", wrap)
    started = time.perf_counter()
    result = make(mine.base + "/")
    assert time.perf_counter() - started < 20
    assert result["status"] in ("failed", "partial") and not result["ok"]
    assert any("3 MB" in problem for problem in result["problems"])
    assert len(mine.log) == result["requests"] <= 8


def test_a_megabyte_of_junk_as_the_home_page_is_given_up_quickly(sites) -> None:
    junk = ("<html><body>" + "<" * 1_000_000 + "</body></html>").encode("utf-8")
    mine = sites.serve(lambda method, path, query, body: (200, "text/html; charset=utf-8", junk, {}))
    started = time.perf_counter()
    result = make(mine.base + "/")
    assert time.perf_counter() - started < 10
    assert result["status"] in ("blocked", "failed") and result["source"] is None and result["requests"] <= 3


# ---------------------------------------------------------------------------
# encodings
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("declared, name", [
    (None, "utf-8"), ("", "utf-8"), ("UTF-8", "utf-8"), ("utf8", "utf-8"), ("GBK", "gbk"), ("gb2312", "gbk"),
    ("GB18030", "gbk"), ("Big5", "big5"), ("big5-hkscs", "big5"), ("Shift_JIS", "shift_jis"), ("sjis", "shift_jis"),
    ("x-sjis", "shift_jis"), ("windows-31j", "shift_jis"), ("EUC-JP", "euc-jp"), ("EUC-KR", "euc-kr"),
    ("ks_c_5601-1987", "euc-kr"), ("ISO-2022-JP", "iso-2022-jp"), ("windows-1252", "windows-1252"),
    ("ISO-8859-1", "iso-8859-1"), ("latin1", "iso-8859-1"), ("x-made-up-fixture", ""), ("{{java.ajax(1)}}", ""),
])
def test_declared_encodings_become_names_the_app_and_python_both_know(declared, name: str) -> None:
    assert sm._charset_name(declared) == name
    if name:
        "山河 abc".encode(sm._python_codec(name), errors="ignore")  # usable for a search word
        assert sm.rule_violation("searchUrl", 'http://a.test/s?q={{key}},{"charset":"' + name + '"}') == ""


@pytest.mark.parametrize("declared, codec, words", [
    ("Shift_JIS", "shift_jis", "吾輩は猫である。名前はまだ無い。"), ("EUC-KR", "euc_kr", "나는 고양이로소이다. 이름은 아직 없다."),
    ("EUC-JP", "euc_jp", "吾輩は猫である。名前はまだ無い。"),
])
@pytest.mark.parametrize("where", ["meta", "header"])
def test_pages_are_decoded_by_the_encoding_they_declare(sites, declared: str, codec: str, words: str, where: str) -> None:
    meta = f'<meta charset="{declared}">' if where == "meta" else ""
    payload = f"<html><head>{meta}<title>t</title></head><body><p>{words * 20}</p></body></html>".encode(codec)
    content_type = "text/html" if where == "meta" else f"text/html; charset={declared}"
    mine = sites.serve(lambda method, path, query, body: (200, content_type, payload, {}))
    page = fetcher_for(mine).get(mine.base + "/", stage="site")
    assert page.ok and words in page.text and page.charset == sm._charset_name(declared) and not page.unknown_charset


def test_a_search_word_is_sent_in_the_encoding_of_the_site(sites) -> None:
    words = "吾輩は猫である"
    home = ('<html><head><meta charset="Shift_JIS"><title>t</title></head><body>'
            '<form action="/search" method="get"><input type="text" name="q"><input type="hidden" name="k" value="猫">'
            f'<input type="submit" value="検索"></form><p>{words * 30}</p></body></html>').encode("shift_jis")
    mine = sites.serve(lambda method, path, query, body: (200, "text/html", home, {}))
    maker = sm.Maker(mine.base + "/", interval=0)
    with net_guard.request_gate_scope(maker.fetcher):
        maker.root_page = maker.input_page = maker.fetcher.get(mine.base + "/", stage="site")
        maker.charset = maker.root_page.charset
        templates, note = maker._search_templates()
        assert note == "" and [cand.rule for cand in templates] == [
            mine.base + '/search?q={{key}}&k=%94L,{"charset":"shift_jis"}']
        assert sm.rule_violation("searchUrl", templates[0].rule) == ""
        maker._search_page(templates[0].rule, "猫")
    assert mine.paths[-1] == "/search?q=%94L&k=%94L"  # 猫 in Shift_JIS, as the site's own form would send it


def test_an_encoding_nobody_knows_stops_the_run_with_the_reason(sites) -> None:
    payload = ('<html><head><meta charset="x-made-up-fixture"><title>t</title></head><body><p>'
               + "text " * 200 + "</p></body></html>").encode("utf-8")
    mine = sites.serve(lambda method, path, query, body: (200, "text/html", payload, {}))
    result = make(mine.base + "/")
    assert (result["status"], result["blockCode"]) == ("blocked", "charset")
    assert "x-made-up-fixture" in result["message"] and result["requests"] == 1 and result["source"] is None
    assert smc.make_exit_code(result) == wb.EXIT_FAIL


# ---------------------------------------------------------------------------
# command line: output files
# ---------------------------------------------------------------------------

def test_cli_refuses_an_existing_output_before_any_request(sites, tmp_path: Path, capsys) -> None:
    table = sites.start("table")
    out = tmp_path / "made.json"
    out.write_text("mine, keep", encoding="utf-8")
    assert wb.main(["make", table.base + "/", "--interval", "0", "--out", str(out)]) == wb.EXIT_USAGE
    refused = capsys.readouterr().err
    assert "已存在" in refused and "--overwrite" in refused
    assert out.read_text(encoding="utf-8") == "mine, keep" and table.log == []
    report = tmp_path / "report.json"
    report.write_text("{}", encoding="utf-8")
    assert wb.main(["make", table.base + "/", "--interval", "0", "--out", str(tmp_path / "new.json"),
                    "--report", str(report)]) == wb.EXIT_USAGE
    assert report.read_text(encoding="utf-8") == "{}" and not (tmp_path / "new.json").exists() and table.log == []
    assert wb.main(["make", table.base + "/", "--interval", "0", "--out", str(tmp_path)]) == wb.EXIT_USAGE
    assert "文件夹" in capsys.readouterr().err and table.log == []
    # with --overwrite both are replaced
    assert wb.main(["make", table.base + "/", "--interval", "0", "--out", str(out), "--report", str(report),
                    "--overwrite", "--quiet"]) == wb.EXIT_OK
    assert json.loads(out.read_text(encoding="utf-8"))[0]["bookSourceUrl"] == table.base
    assert json.loads(report.read_text(encoding="utf-8"))["status"] == "pass"


def test_cli_default_output_name_never_overwrites(sites, tmp_path: Path, monkeypatch, capsys) -> None:
    table = sites.start("table")
    monkeypatch.chdir(tmp_path)
    first = smc.default_make_out(table.base + "/")
    assert first.name == "127.0.0.1.readori-source.json" and smc.free_make_out(first) == first
    first.write_text("an earlier result", encoding="utf-8")
    assert smc.free_make_out(first).name == "127.0.0.1-2.readori-source.json"
    assert wb.main(["make", table.base + "/", "--interval", "0", "--quiet"]) == wb.EXIT_OK
    second = tmp_path / "127.0.0.1-2.readori-source.json"
    assert first.read_text(encoding="utf-8") == "an earlier result"
    assert json.loads(second.read_text(encoding="utf-8"))[0]["bookSourceUrl"] == table.base
    assert second.name in capsys.readouterr().out
    assert smc.free_make_out(first).name == "127.0.0.1-3.readori-source.json"


def test_cli_reports_a_file_it_cannot_write_without_a_traceback(sites, tmp_path: Path, capsys) -> None:
    table = sites.start("table")
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x", encoding="utf-8")
    out = blocker / "made.json"  # its parent is a file: the folder cannot be made
    code = wb.main(["make", table.base + "/", "--interval", "0", "--out", str(out)])
    captured = capsys.readouterr()
    assert code == wb.EXIT_USAGE and "写不了" in captured.err and "Traceback" not in captured.err
    assert "结果：成功" in captured.out  # what the run found out is printed before the file is tried
    assert blocker.read_text(encoding="utf-8") == "x"


# ---------------------------------------------------------------------------
# desktop page: working copies
# ---------------------------------------------------------------------------

def test_the_page_cleans_up_its_working_copies(tmp_path: Path, monkeypatch) -> None:
    import os
    from types import SimpleNamespace

    import workbench_maker_page as page

    folder = tmp_path / page.MADE_FOLDER_NAME
    folder.mkdir()
    monkeypatch.setattr(page.MakerPageMixin, "_made_folder", staticmethod(lambda: folder))
    mine, old, fresh, foreign = (folder / "made-1.json", folder / "made-old.json", folder / "made-fresh.json",
                                 folder / "notes.txt")
    for path in (mine, old, fresh, foreign):
        path.write_text("[]", encoding="utf-8")
    stale = time.time() - page.MADE_KEEP_SECONDS - 60
    os.utime(old, (stale, stale))
    window = SimpleNamespace(made_files=[mine], _made_folder=page.MakerPageMixin._made_folder)
    page.MakerPageMixin._purge_made_files(window, mine=False)  # a new result: only what an old session left goes
    assert mine.exists() and fresh.exists() and foreign.exists() and not old.exists() and window.made_files == [mine]
    page.MakerPageMixin._purge_made_files(window, mine=True)  # the window closes: its own copies go too
    assert not mine.exists() and fresh.exists() and foreign.exists() and window.made_files == []
    fresh.unlink()
    foreign.unlink()
    page.MakerPageMixin._purge_made_files(window, mine=True)
    assert not folder.exists()  # the empty folder is removed as well
    page.MakerPageMixin._purge_made_files(window, mine=True)  # and a missing folder is no error


_MENU = "".join(f'<a href="/c{n}">分类{n}</a>' for n in range(12))
_TURNSTILE = '<div class="cf-turnstile" data-sitekey="fixture"></div>'


@pytest.mark.parametrize("body, code", [
    (f"<nav>{_MENU}</nav><h1>One more step</h1>{_TURNSTILE}", "challenge"),
    (f"<nav>{_MENU}</nav><p>请完成验证</p>{_TURNSTILE}", "challenge"),
    (f"<nav>{_MENU}</nav><p>没有找到结果</p>{_TURNSTILE}", ""),  # a turnstile on a page that asks for nothing
    (f"<nav>{_MENU}</nav><p>请完成验证</p><input type='search'>{_TURNSTILE}", ""),
])
def test_a_turnstile_gate_that_keeps_the_menu(body: str, code: str) -> None:
    page = sm.Page("http://u.test/", "http://u.test/", 200, f"<html><body>{body}</body></html>")
    assert (sm.detect_block(page) or ("", ""))[0] == code
