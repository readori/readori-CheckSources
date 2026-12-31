"""Rules the App changed in its round R337, one by one (whole sources are checked in test_app_parity.py)."""
from __future__ import annotations

import json
from typing import Any

import pytest

from validator import app_profiles as app
from validator import validate_source_packages as vsp

needs_js = pytest.mark.skipif(vsp.quickjs is None and not vsp.node_binary_path(), reason="no JS engine (QuickJS bridge or node)")
SITE = "https://lighthouse.example.test/"


def _runtime(**variables: str) -> vsp.RuleRuntime:
    return vsp.RuleRuntime(source_url=SITE, base_url=SITE, book_source_url=SITE, headers={}, variables=variables)


@pytest.mark.parametrize("kept", [
    '?data=%7B"a":1%7D', '?data={"a":{"b":1}}', '?data=%7B"a":1}', "?data=%7b1%7D", "?x=%7B%7D", "?x={}", "/plain",
])
def test_paired_braces_stay(kept: str) -> None:
    assert app.strip_dangling_brace_suffix(SITE + kept) == SITE + kept


@pytest.mark.parametrize("tail", ["{", ",{", ", {", "%7B", "%7b", "}", "%7D", "%7d", "}}", "%7D}", "{{", ",{}", " , {", "{" * 3000])
def test_stray_braces_go(tail: str) -> None:
    assert app.strip_dangling_brace_suffix(f"{SITE}a?b=1{tail}").rstrip(" ,") == f"{SITE}a?b=1"


def test_which_addresses_a_rule_may_write() -> None:
    fine = [f"{SITE}https://harbour.example.test/1", f"{SITE}go?url=http://harbour.example.test/1", f"{SITE}s?x={{}}", f"{SITE}s?x=%7B%7D",
            f"{SITE}s?q=a%0Ab%0D%0Ac", f"{SITE}a\nb", f"{SITE}a\r\nb", f"{SITE}a\tb"]  # what is left without the line break is requested
    never = ["https://a.example.testhttps://b.example.test/s", f"{SITE}book//1.html", f"{SITE}{{}}/1", "javascript:void(0)", f"{SITE}<html"]
    assert all(vsp.is_plausible_rule_authored_url(url) for url in fine)
    assert not any(vsp.is_plausible_rule_authored_url(url) for url in never)
    # a link that was only guessed from a page is still judged strictly
    assert not any(vsp.is_plausible_source_url(url) or vsp.is_plausible_request_url(url) for url in fine)
    assert vsp.resolve_url_with_options("/https://harbour.example.test/1", SITE + "a/b")[0] == fine[0]


def test_what_a_script_may_ask_for(monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(vsp, "fetch_text", lambda _session, url, **_options: (sent.append(url) or "ok", url, 200))
    for url in (f"{SITE}https://harbour.example.test/1", f"{SITE}?url=http://harbour.example.test/1", f"{SITE}s?x={{}}", f"{SITE}s?q=a%0Ab"):
        assert vsp.fetch_script_text(None, url)[2] == 200
    for url in ("https://a.example.testhttps://b.example.test/s", "https://https://b.example.test/s", "javascript:1"):
        assert vsp.fetch_script_text(None, url) == ("", url, 0)
    assert len(sent) == 4
    assert vsp.fetch_script_text(None, f"{SITE}a\r\nb\tc")[1] == sent[-1] == f"{SITE}abc"


@pytest.mark.parametrize("base, link, address", [
    ("https://proxy.example.test/https://harbour.example.test/b/1.html", "2.html", "https://proxy.example.test/https://harbour.example.test/b/2.html"),
    ("https://proxy.example.test/https://harbour.example.test/b/1.html", "../b/2.html",
     "https://proxy.example.test/https://harbour.example.test/b/2.html"),
    (f"{SITE}x//b/1.html", "2.html", f"{SITE}x//b/2.html"), (f"{SITE}x//b/1.html", "../2.html", f"{SITE}x//2.html"),
    ("https://proxy.example.test/https://harbour.example.test/b/1.html", "/b/2.html", "https://proxy.example.test/b/2.html"),
    (f"{SITE}x//b/1.html", "?p=2", f"{SITE}x//b/1.html?p=2"), (f"{SITE}x//b/1.html", "", f"{SITE}x//b/1.html"),
    (f"{SITE}x//b/1.html", "./", f"{SITE}x//b/"), (f"{SITE}x//b/1.html", "..", f"{SITE}x//"), (f"{SITE}a//b", "../../../../c", f"{SITE}c"),
    (f"{SITE}x//b/1.html", "//harbour.example.test/2", "https://harbour.example.test/2"), (f"{SITE}a/b", "c?u=http://d//e", f"{SITE}a/c?u=http://d//e"),
    (f"{SITE}a/b", "/c//d?x=1#y", f"{SITE}c//d?x=1#y"), ("", "a//b", "a//b"), (f"{SITE}a//b", "data:text/plain,a//b", "data:text/plain,a//b"),
])
def test_a_relative_address_keeps_empty_segments(base: str, link: str, address: str) -> None:
    """The first five were tried in the App (Foundation, `URL(string:relativeTo:)`)."""
    assert app.join_url(base, link) == address


HOSTILE = [
    "');alert(1);//", '");alert(1);//', "`+alert(1)+`", "${alert(1)}", "\\", "\\'", "a\nb", "\u2028alert(1)", "</script>", "*/alert(1)/*", "alert(1)",
    "{{@h1@text}}", "@get:{x}", "a##b##c", "$1", "😀", "007", "-3", "NaN", "Infinity", "[1", '{"__proto__": 1}', "undefined", "this", "",
]


@needs_js
@pytest.mark.parametrize("value", HOSTILE)
def test_no_value_becomes_code(value: str) -> None:
    """Whatever the site sends, a script gets it as data: in a string, in a template literal and in the code itself."""
    content = json.dumps({"v": value})
    for rule in ("@js:'={{@json:$.v}}='", '@js:"={{@json:$.v}}="', "@js:`={{@json:$.v}}=`", "@js:`${'='}{{@json:$.v}}=`", "@js:'=@get:{v}='"):
        assert vsp.evaluate_get_string(rule, content, _runtime(v=value), "json") == f"={value}=", rule
    typed = vsp.evaluate_get_string("@js:var x = {{@json:$.v}}; '=' + (typeof x == 'object' ? JSON.stringify(x) : x) + '='", content, _runtime(), "json")
    assert typed in (f"={value}=", f"={value.replace(': ', ':')}=")


@needs_js
def test_placeholders_in_scripts() -> None:
    page = '<div id="b" data-id="42"><h1>Title</h1><a class="toc" href="/toc/42">x</a><i>true</i></div>'

    def run(rule: str, **variables: str) -> str:
        return vsp.evaluate_get_string(rule, page, _runtime(**variables))

    assert run("@js:var id={{@@#b@data-id}}; id + 1") == "43"
    assert run("@js:typeof {{//i/text()}}") == "boolean"
    assert run("<js>'{{//a/@href}}'</js>") == "/toc/42"
    assert run("class.toc@href@js:result + '?id={{@@#b@data-id}}'") == "/toc/42?id=42"  # of the page, not of the segment before
    assert run("h1@text@put:{k:#b@data-id}@js:'@get:{k}'") == "42"  # stored before the script runs
    assert run("@js:'a@GET:{k}b'", k="1") == "a1b" and run("@js:'a@get:{none}b'") == "ab"
    assert run("@js:'{{//h1/text()}}##'##T##t") == "title##"
    # left alone: comments, regex literals, js expressions, objects
    assert run("@js:// {{@h1@text}}\n/* @get:{k} */ 'x'", k="\n1") == "x"
    assert run("@js:/@get:{k}/.source", k="1") == "@get:{k}"
    assert run("@js:'{{key}}' + `{{1 + 1}}`") == "{{key}}{{1 + 1}}"
    assert run("@js:var o = {a:{b:{c:1}}}; o.a.b.c") == "1"


@needs_js
def test_list_rules_do_not_expand_placeholders() -> None:
    assert vsp.evaluate_book_list("@js:['{{@h1@text}}@get:{k}']", "<h1>Title</h1>", _runtime(k="1")) == ["{{@h1@text}}@get:{k}"]


def test_put_stores_what_get_string_gives() -> None:
    runtime = _runtime()
    page = "<b>A</b><b>B &amp;amp; C</b>"
    vsp.evaluate_rule("b@text@put:{n:b@text}", page, runtime)
    assert runtime.variables["n"] == "A\nB & C"
    vsp.evaluate_rule('b@text@put:{"n":"b@text##^A##Z","m":"i@text"}', page, runtime)
    assert (runtime.variables["n"], runtime.variables["m"]) == ("Z\nB & C", "")


def test_a_detail_page_keeps_only_so_much(monkeypatch) -> None:
    def stored(before: dict[str, str], *puts: tuple[str, str]) -> dict[str, Any]:
        def detail(_session: Any, _src: Any, runtime: vsp.RuleRuntime, _url: str) -> tuple[bool, str, str, str]:
            for name, value in puts:
                vsp.store_put_variable(runtime, name, value)
                assert runtime.variables[name] == value  # the rest of the detail page sees it
            return True, "n", "", ""

        monkeypatch.setattr(vsp, "_fetch_book_info", detail)
        runtime = _runtime(**before)
        vsp.fetch_book_info(None, {}, runtime, SITE)
        return runtime.variables

    assert list(stored({}, ("a", "x" * 9_999))) == ["a"]
    assert not stored({"a": "old"}, ("a", "x" * 10_000))  # the old value is out of date
    assert not stored({}, ("a", "😀" * 5_000))
    assert list(stored({}, ("a", "x" * 10_000), ("a", "y"))) == ["a"]
    many = [(f"k{number}", "x" * 9_000) for number in range(8)]
    assert list(stored({}, *many)) == [f"k{number}" for number in range(7)]


@needs_js
@pytest.mark.parametrize("size, field, kept", [
    (9_999, "author", True), (10_000, "author", False), (10_000, "kind", False), (10_000, "name", True),
])
def test_a_found_book_keeps_only_so_much(size: int, field: str, kept: bool) -> None:
    """`java.put` of a book that has its name; before that, and with `@put`, there is no limit."""
    def variables(rule: dict[str, str], **before: str) -> dict[str, str]:
        rule = {"name": "$.n", "bookUrl": "$.u", **rule}
        urls, found, _author = vsp.collect_app_book_candidates({"bookSourceUrl": SITE}, rule, ['{"n": "Alpha", "u": "/b/1"}'], _runtime(**before))
        assert urls == [SITE + "b/1"]
        return {name: value for name, value in (found or {}).items() if not name.startswith("__")}

    script = "@js:java.put('k', new Array(%d).join('x'));'Alpha'" % (size + 1)
    assert ("k" in variables({field: script})) is kept
    assert variables({field: script}, k="old")["k"] == ("x" * size if kept else "old")
    # the address rule still sees it
    assert vsp.collect_app_book_candidates({"bookSourceUrl": SITE}, {"name": "$.n", "author": script, "bookUrl": "@js:'/b/'+java.get('k').length"},
                                           ['{"n": "Alpha"}'], _runtime())[0] == [f"{SITE}b/{size}"]
    long = json.dumps({"n": "Alpha", "u": "/b/1", "v": "x" * 20_000})
    found = vsp.collect_app_book_candidates({"bookSourceUrl": SITE}, {"name": "$.n", "author": "$.n@put:{k:$.v}", "bookUrl": "$.u"}, [long], _runtime())[1]
    assert found["k"] == "x" * 20_000


@pytest.mark.parametrize("pattern, risky", [
    (r"(a+)+", True), (r"(a|b)*", True), (r"(a)\1", True), (r"a.*b.*c", True), (r'<a href="(.*?)">(.*?)</a>', True), (r"(a|b){2}", True),
    (r"(ab)+", False), (r"a.*b", False), (r"[(.*)+(.*)]+", False), (r"\(a+\)+", False), (r'<a href="([^"]+)">([^<]+)</a>', False), ("", False),
])
def test_which_regex_the_check_only_runs_on_short_texts(pattern: str, risky: bool) -> None:
    assert app.is_risky_regex(pattern) is risky


def test_what_is_too_long_for_a_regex() -> None:
    def marked(text: str, pattern: str, extracts: bool) -> int:
        vsp.begin_app_limit_marks()
        vsp.note_regex_input(text, pattern, extracts)
        return vsp._thread_local.largest_regex_input

    risky, plain = "a.*b.*c", "a.*b"
    assert marked("x" * 12_288, risky, True) == 0 and marked("x" * 12_289, risky, True) == 12_289
    assert marked("x" * 98_304, risky, False) == 0 and marked("x" * 98_304, plain, True) == 0  # a replacement runs all the same
    assert marked("x" * 98_305, risky, False) == marked("x" * 98_305, plain, True) == 98_305
    assert marked("x", "a" * 4_096, True) == 0 and marked("x", "a" * 4_097, True) == marked("x", "a" * 4_097, False) == 1
    vsp.begin_app_limit_marks()


def test_only_a_leading_script_gets_the_callback() -> None:
    body = 'show({"list": [1]})'
    for rule in ("@js:result", " <JS>x</JS>$.a", "-@js:x", "+ <js>x</js>"):
        assert vsp.without_jsonp(body, rule) == body
    for rule in ("$.list", "$.list@js:result", "", None):
        assert vsp.without_jsonp(body, rule) == '{"list": [1]}'
    assert vsp.without_jsonp("<p>a({})</p>") == "<p>a({})</p>"


@needs_js
def test_an_object_goes_to_the_next_segment_as_json(monkeypatch) -> None:
    """Script engines: QuickJS here, and node, which takes over when QuickJS is missing."""
    engines = [True, False] if vsp.quickjs is not None and vsp.node_binary_path() else [True]
    for as_it_is in engines:
        if not as_it_is:
            monkeypatch.setattr(vsp, "make_quickjs_context", lambda: None)
        make = "var o={'turl':'/toc/'+result,'list':[{'n':1},{'n':2}]};o"

        def text(rule: str) -> str:
            return vsp.evaluate_get_string(rule, "7", _runtime())

        assert text(f"<js>{make}</js>$.turl") == "/toc/7" and vsp.evaluate_rule(f"<js>{make}</js>$.list[*].n", "7", _runtime()) == ["1", "2"]
        assert text(f"<js>{make}</js>@js:JSON.parse(result).turl") == "/toc/7"
        assert len(vsp.evaluate_book_list(f"<js>{make}</js>$.list[*]", "<p>x</p>", _runtime())) == 2
        assert vsp.evaluate_book_list("<js>var a={};a.self=a;a</js>$.list[*]", "<p>x</p>", _runtime()) == []
        # the last segment: what JavaScript prints for an object; text that looks like one stays
        assert text(f"<js>{make}</js>") == text(f"@js:{make}") == "[object Object]"
        assert vsp.evaluate_book_list(f"@js:{make}", "<p>x</p>", _runtime()) == ["[object Object]"]
        assert text("@js:JSON.stringify({a:1})") == '{"a":1}'
        assert len(vsp.evaluate_book_list("@js:[{n:1},{n:2}]", "<p>x</p>", _runtime())) == 2


@needs_js
def test_a_list_after_a_leading_script_is_still_json() -> None:
    body = 'show({"list": [{"n": "a"}, {"n": "b"}]})'
    rule = "<js>var show=function(o){return o.list};JSON.stringify(eval(result))</js>$[*]"
    assert [json.loads(item)["n"] for item in vsp.evaluate_book_list(rule, body, _runtime())] == ["a", "b"]


@pytest.mark.parametrize("status, body, gone", [
    (404, "", True), (410, "x", True), (500, "已下架", False), (200, "<p>这本书已下架</p>", True), (200, "<script>alert('小说不存在')</script>", True),
    (200, "<h1>出错了</h1>页面不存在", True), (200, "<p>页面不存在</p>", False), (200, "<p>已下架</p>" + "灯塔" * 100, False),
    (200, "<p>请先登录，本书已下架</p>", False), (200, "<p>captcha 已下架</p>", False), (200, "<p>访问过于频繁，此书不存在</p>", False),
    (200, "<!-- 已下架 --><p>目录</p>", False), (200, "<script>var a='已下架'", False), (200, "", False),
])
def test_when_a_book_is_gone(status: int, body: str, gone: bool) -> None:
    assert app.is_removed_book_page(status, body) is gone


@pytest.mark.parametrize("text, notice", [
    ("当前版本过低，已停止使用，请升级到新版", True), ("您的 APP 版本太低，请更新后阅读", True), ("版本已停用，请升級", True),
    ("版本过低，请升级", False), ("他把版本升级了，App 也更新了", False), ("灯塔" * 20 + "版本过低，已停用，请升级", False),
    ("版本过低，已停用，请升级" + "灯" * 300, False), ("", False),
])
def test_when_a_text_is_an_upgrade_notice(text: str, notice: bool) -> None:
    assert app.is_retired_client_notice(text) is notice
