"""Rules the App changed in its round R341: volume rows without a page of their own, and colons inside a `[...]` selector."""
from __future__ import annotations

import json
from typing import Any

import pytest
import requests

from validator import validate_source_packages as vsp

SITE = "https://lighthouse.example.test"
TOC_RULE = {"chapterList": "$.list[*]", "chapterName": "$.name", "chapterUrl": "$.url", "isVolume": "$.vol"}
NO_PAGE = ["#", " #vol-1", "javascript:void(0)", "JavaScript:;", "mailto:a@example.test"]


def _row(name: str, url: str, volume: bool = False) -> dict[str, Any]:
    return {"name": name, "url": url, "vol": volume}


def _toc(monkeypatch, rows: list[dict[str, Any]], *, window: bool = True) -> tuple[vsp.RuleRuntime, tuple]:
    src = {"bookSourceName": "x", "bookSourceUrl": SITE, "ruleToc": TOC_RULE}
    monkeypatch.setattr(vsp, "fetch_text", lambda _session, url, **_options: (json.dumps({"list": rows}), url, 200))
    runtime = vsp.make_runtime(src)
    return runtime, vsp.resolve_toc_source(requests.Session(), src, runtime, f"{SITE}/book", f"{SITE}/toc", first_page_only=window)


@pytest.mark.parametrize("window", [True, False])
@pytest.mark.parametrize("link", NO_PAGE)
def test_the_sample_is_the_first_real_chapter_after_the_volume_row(monkeypatch, link: str, window: bool) -> None:
    rows = [_row("卷一", link, True), _row("第一章", "/c/1"), _row("第二章", "/c/2")]
    runtime, out = _toc(monkeypatch, rows, window=window)
    assert out[0] is True and out[2:4] == (f"{SITE}/c/1", "第一章")
    assert out[6] == 2 and runtime.next_chapter_url == f"{SITE}/c/2" and not runtime.chapter_is_volume


def test_a_toc_of_such_volume_rows_only_has_no_sample(monkeypatch) -> None:
    assert _toc(monkeypatch, [_row("卷一", "#", True), _row("卷二", "javascript:;", True)])[1][0] is False


def test_an_ordinary_chapter_with_such_a_link_is_still_the_toc_page(monkeypatch) -> None:
    assert _toc(monkeypatch, [_row("第一章", "#")])[1][2] == f"{SITE}/toc"


def test_such_volume_rows_after_the_window_do_not_stand_for_the_toc_page(monkeypatch) -> None:
    # the first chapter is the toc page itself; a volume row further down must not count as its repetition
    rows = [_row("第一章", "#")] + [_row(f"第{n}章", f"/c/{n}") for n in range(2, 20)]
    assert _toc(monkeypatch, rows + [_row("卷二", "#", True)])[1][2] == f"{SITE}/toc"
    assert _toc(monkeypatch, rows + [_row("第二十章", "#")])[1][2] == f"{SITE}/c/2"


@pytest.mark.parametrize("volume_link, sample", [
    ('<a href="#">第一卷 潮声</a>', "/c/1.html"),  # no link of its own anywhere: never the sample
    ('<a href="javascript:;" data-url="/v/1.html">第一卷 潮声</a>', "/v/1.html"),  # the real link is in the same row: kept
])
def test_a_guessed_toc_keeps_the_link_it_finds_for_a_volume_row(monkeypatch, volume_link: str, sample: str) -> None:
    rows = [volume_link, '<a href="/c/1.html">第一章 起雾</a>', '<a href="/c/2.html">第二章 靠岸</a>']
    monkeypatch.setattr(vsp, "fallback_chapter_items_from_content", lambda _html, _base: rows)
    monkeypatch.setattr(vsp, "fetch_text", lambda _session, url, **_options: ("<html><body>" + "".join(rows) + "</body></html>", url, 200))
    src = {"bookSourceName": "x", "bookSourceUrl": SITE, "ruleToc": {"chapterName": "a@text", "chapterUrl": "a@href"}}
    out = vsp.resolve_toc_source(requests.Session(), src, vsp.make_runtime(src), f"{SITE}/book", f"{SITE}/toc", first_page_only=True)
    assert out[2] == SITE + sample


@pytest.mark.parametrize("rule, texts", [
    ("li[style~=width:100%;]@text", ["b"]),
    ('[property="og:novel:author"]@content', ["Kay"]),
    ("li[data-at=1:2]@text", ["c"]),
    ("li[0:1]@text", ["a", "b"]), ("li[1:]@text", ["b", "c"]), ("li[!0]@text", ["b", "c"]), ("li[-1, 0]@text", ["c", "a"]),
])
def test_only_whole_numbers_make_a_bracket_a_range(rule: str, texts: list[str]) -> None:
    page = ('<meta property="og:novel:author" content="Kay"><ul><li>a</li><li style="width:100%;">b</li>'
            '<li data-at="1:2">c</li></ul>')
    runtime = vsp.RuleRuntime(source_url=SITE, base_url=SITE, book_source_url=SITE, headers={}, variables={})
    values = vsp.evaluate_rule(rule, page, runtime, "html")
    assert [line for value in values for line in value.split("\n")] == texts
