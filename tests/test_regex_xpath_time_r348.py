"""R348: a long table of contents and a slow regex end in good time, and a volume that holds nothing but markup counts as empty."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

import test_app_sync_r347 as r347
from validator import app_profiles, debug_engine
from validator import validate_source_packages as vsp

TRUTH = json.loads((Path(__file__).parent / "fixtures" / "icu_regex_truth.json").read_text(encoding="utf-8"))

CHAPTERS = 6000
LONG_TOC = "<html><body><ul>%s</ul></body></html>" % "".join(
    f'<li class="c{number % 3}"><a href="/c/{number}.html">第{number}章</a></li>\n' for number in range(CHAPTERS))


@pytest.fixture(autouse=True)
def _no_deadline():
    yield
    vsp.clear_source_validation_deadline()


# --- XPath --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("xpath, found, first", [
    ("//li[preceding-sibling::li[1]]/a", CHAPTERS - 1, "第1章"), ("//li[following-sibling::li]/a", CHAPTERS - 1, "第0章"),
    ("//a[following::a]", CHAPTERS - 1, "第0章"), ("//li[count(preceding::a)>5]/a", CHAPTERS - 6, "第6章"),
    ("//li[not(following-sibling::li)]/a", 1, f"第{CHAPTERS - 1}章"), ("//li/following-sibling::li", CHAPTERS - 1, "第1章"),
])
def test_a_long_table_of_contents_is_read_in_good_time(xpath: str, found: int, first: str) -> None:
    started = time.perf_counter()
    values = vsp.xpath_extract(LONG_TOC, xpath, "text", "")
    assert (len(values), values[0]) == (found, first)
    assert time.perf_counter() - started < 8  # well under 2 seconds; it was 25 to 60


def test_an_xpath_that_takes_long_stops_with_the_time_of_the_source() -> None:
    vsp.begin_source_validation_deadline(1)
    started = time.perf_counter()
    with pytest.raises(vsp.SourceValidationDeadlineExceeded):
        vsp.xpath_extract(LONG_TOC, "//li[preceding-sibling::li/@class='none']", "text", "")
    assert time.perf_counter() - started < 6


@pytest.mark.parametrize("xpath, values", [
    ("(//a)[2]/text()", ["乙"]), ("(//a)[last()]/text()", ["丁"]), ("//li[2]/a", ["乙", "丁"]), ("//li[1.5]/a", []), ("//li[0]/a", []),
    ("//li[a][2]/a", ["乙", "丁"]), ("//li[@class='k'][2]/a", []), ("//li[position()>1][1]/a", ["乙", "丁"]), ("//li[last()]/preceding-sibling::li[1]/a", ["甲", "丙"]),
    ("//a[text()='丙']/preceding::a[1]", ["乙"]), ("//a[text()='丙']/preceding::a", ["甲", "乙"]), ("//a[count(ancestor::ul/preceding::a)=2]", ["丙", "丁"]),
    ("//li[preceding::h2 and not(following::li)]/a", ["丁"]), ("//ul[2]/li[following::li or @id]/a", ["丙"]), ("//div/ul[li[@class='k']][2]/li[1]/a", ["丙"]),
])
def test_places_and_axes(xpath: str, values: list[str]) -> None:
    page = ('<html><body><div><ul><li class="k"><a>甲</a></li><li><a>乙</a></li></ul><h2>下</h2>'
            '<ul><li class="k"><a>丙</a></li><li><a>丁</a></li></ul></div></body></html>')
    assert vsp.xpath_extract(page, xpath, "text", "") == values


# --- regexes that backtrack without end --------------------------------------------------------------
STUCK = "1" * 40 + "x"


@pytest.mark.parametrize("run", [
    lambda: vsp.regex_sub(vsp.app_regex(r"(\d+|\d+1)+$"), "", STUCK),
    lambda: vsp.regex_extract(r"(\d+|\d+1)+$", 0, STUCK),
    lambda: vsp.regex_find(vsp.app_regex(r"(\d+|\d+1)+$"), STUCK),
    lambda: vsp.regex_fullmatch(vsp.app_regex(r"(\d+|\d+1)+"), STUCK),
    lambda: vsp._legado_all_in_one_values([r"(\d+|\d+1)+$"], STUCK),
], ids=["replace", "extract", "find", "fullmatch", "all-in-one"])
def test_a_short_text_does_not_hang_on_a_regex_that_backtracks(run) -> None:
    pytest.importorskip("regex")
    vsp.begin_source_validation_deadline(1)
    started = time.perf_counter()
    try:
        run()  # the `regex` module may also see at once that there is no match
    except vsp.SourceValidationDeadlineExceeded:
        pass
    assert time.perf_counter() - started < 6


def test_the_way_with_a_timeout_finds_what_the_other_way_finds() -> None:
    """The patterns of the Mac truth that now run with a timeout, and the same ones as the validator translates them."""
    pytest.importorskip("regex")
    seen = 0
    for table in TRUTH["tables"]:
        for pattern, _app in table["cases"]:
            try:
                compiled = vsp.app_regex(pattern)
            except re.error:
                continue
            inner = getattr(compiled, "inner", compiled)
            if not isinstance(inner, re.Pattern) or not app_profiles.is_risky_regex(inner.pattern):
                continue
            seen += 1
            for text in table["texts"]:
                expected = [(m.span(), m.groups()) for m in compiled.finditer(text)]
                assert [(m.span(), m.groups()) for m in vsp.regex_finditer(compiled, text)] == expected, (pattern, text)
    assert seen


@pytest.mark.parametrize("run", [
    lambda text: vsp.regex_extract(r"(a|a)+$", 0, text), lambda text: vsp.regex_sub(vsp.app_regex(r"(a|a)+$"), "", text),
    lambda text: vsp.regex_fullmatch(vsp.app_regex(r"(a|a)+"), text),
], ids=["extract", "replace", "fullmatch"])
def test_a_regex_that_never_ends_is_a_timeout(run) -> None:
    pytest.importorskip("regex")
    vsp.begin_source_validation_deadline(1)
    started = time.perf_counter()
    with pytest.raises(vsp.SourceValidationDeadlineExceeded):
        run("a" * 45 + "!")
    assert time.perf_counter() - started < 6


def test_a_source_with_such_a_replacement_ends_as_a_timeout(monkeypatch) -> None:
    pytest.importorskip("regex")
    body = "<html><body><div id=content>" + "a" * 45 + "!</div></body></html>"
    source = r347._site(monkeypatch, body, volume=False, content="#content@text##(a|a)+$")
    started = time.perf_counter()
    result = debug_engine.validate_one(source, source_timeout=3)
    assert result["verdict"] == "timeout", result
    assert time.perf_counter() - started < 15


def test_attributes_made_on_the_way_are_not_taken_for_each_other() -> None:
    items = "".join(f'<div><p id="p{n}">x</p><b id="b{n}">y</b><a id="a{n}">{n}</a></div>' for n in range(200))
    values = vsp.xpath_extract(f"<html><body>{items}</body></html>", "//div[*/@id/parent::a]/a", "text", "")
    assert values == [str(n) for n in range(200)]


@pytest.mark.parametrize("run", [
    lambda page: vsp.css_extract(page, "div:matches((a|a)+$)", "text", None, ""),
    lambda page: vsp.select_elements_json("div:matches((a|a)+$)", page, ""),
], ids=["css", "script"])
def test_a_selector_that_runs_out_of_time_is_no_empty_result(run) -> None:
    pytest.importorskip("regex")
    vsp.begin_source_validation_deadline(1)
    with pytest.raises(vsp.SourceValidationDeadlineExceeded):
        run("<html><body><div>" + "a" * 45 + "!</div></body></html>")


@pytest.mark.parametrize("pattern, risky", [
    (r"((a+))+$", True), (r"(?:(?:a|b*)c?)*", True), (r"(a+)+", True), (r"(a)(b+)c", False), (r"([*+])+", False), (r"(\+)+", False), (r"<a href=\"([^\"]+)\">", False),
])
def test_a_repeat_deep_inside_a_repeated_group_is_risky(pattern: str, risky: bool) -> None:
    assert vsp._risky_pattern(pattern) is risky
