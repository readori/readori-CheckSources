"""R334: compare_app_results.py - made-up sources only, no network."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

import compare_app_results as tool
from validator.app_profiles import VALIDATED_PASS_TAG as PASS_TAG


def _app(name: str, group: str = "", tag: str = "", url: str = "") -> dict[str, Any]:
    return {"bookSourceName": name, "bookSourceUrl": url or f"https://{name}.example", "bookSourceGroup": group, "customTag": tag}


def _pc(name: str, verdict: str, url: str = "", **detail: Any) -> dict[str, Any]:
    return {"bookSourceName": name, "bookSourceUrl": url or f"https://{name}.example", "ok": verdict == "pass", "appVerdict": verdict, **detail}


def _files(tmp_path: Path, app: Any, results: list[dict[str, Any]], version: str = tool.APP_VERSION) -> tuple[Path, Path]:
    app_path, pc_path = tmp_path / "app.json", tmp_path / "validation_report.json"
    app_path.write_text(json.dumps(app, ensure_ascii=False), encoding="utf-8")
    pc_path.write_text(json.dumps({"summary": {"appVersion": version}, "results": results}, ensure_ascii=False), encoding="utf-8")
    return app_path, pc_path


def test_every_difference_is_listed_with_a_cause(tmp_path, capsys) -> None:
    app = [
        _app("same-pass", tag=PASS_TAG), _app("same-fail", "小说,搜索失效"),
        _app("pc-only-pass", "网站失效"), _app("pc-slow", tag=PASS_TAG),
        _app("login", "需要登录/验证"), _app("unchecked", "小说"), _app("missing", tag=PASS_TAG),
    ]
    results = [
        _pc("same-pass", "pass"), _pc("same-fail", "invalid", failureReason="no search/explore result"), _pc("pc-only-pass", "pass"),
        _pc("pc-slow", "timeout", failureReason="full-validation timeout"), _pc("login", "pass"), _pc("unchecked", "pass"),
    ]
    app_path, pc_path = _files(tmp_path, app, results)
    assert tool.main([str(app_path), str(pc_path), "--csv", str(tmp_path / "out.csv")]) == 1
    out = capsys.readouterr().out
    assert "共 7 个，能对照 4 个，一致 2 个（50.0%）" in out
    assert "电脑通过、App 失败：1 个；电脑失败、App 通过：1 个；都能阅读，发现的结论不同：0 个；无法对照：3 个" in out
    assert "电脑端超时" in out and "App 的请求没成功" in out
    assert "https://" not in out  # no addresses in what people paste around
    rows = list(csv.reader((tmp_path / "out.csv").open(encoding="utf-8-sig")))
    assert len(rows) == 8 and "https://" not in str(rows)


def test_no_difference_exits_0(tmp_path, capsys) -> None:
    paths = _files(tmp_path, [_app("a", tag=PASS_TAG)], [_pc("a", "pass")])
    assert tool.main([str(paths[0]), str(paths[1])]) == 0
    assert "一致 1 个（100.0%）" in capsys.readouterr().out


def test_an_old_failed_group_beats_the_pass_tag_and_info_labels_are_not_failures() -> None:
    assert tool.verdict_of_source(_app("a", "搜索失效", PASS_TAG))[0] == tool.FAIL
    assert tool.verdict_of_source(_app("a", "校验超时"))[0] == tool.FAIL
    assert tool.verdict_of_source(_app("a", "发现规则为空", PASS_TAG))[0] == tool.PASS


def test_needs_app_check_is_never_counted_as_an_agreement(tmp_path) -> None:
    app_path, pc_path = _files(tmp_path, [_app("a", tag=PASS_TAG)], [_pc("a", "needsAppCheck")])
    rows = tool.compare(tool.load_app(app_path), tool.load_pc(pc_path)[0], tool.APP_VERSION)
    assert [row.result for row in rows] == [tool.NOT_COMPARABLE]


def test_csv_with_verdicts_in_words_matches_by_name(tmp_path) -> None:
    path = tmp_path / "app.csv"
    path.write_text("\ufeff序号,书源,App 验证\n1,甲,通过\n2,乙,失败：目录为空\n3,丙,原有，未重跑\n4,重名,通过\n", encoding="utf-8")
    pc = [tool.Entry(name, f"https://{index}.example", tool.PASS, "通过", {}) for index, name in enumerate("甲 乙 丙 重名 重名".split())]
    assert [row.result for row in tool.compare(tool.load_app(path), pc, tool.APP_VERSION)] == [
        tool.AGREE, tool.PC_PASS_APP_FAIL, tool.NOT_COMPARABLE, tool.NOT_COMPARABLE]


def test_sources_match_by_address_and_copies_stay_apart() -> None:
    assert tool.source_key("HTTPS://Books.Example/") == tool.source_key("https://books.example")
    assert tool.source_key("https://books.example#one") != tool.source_key("https://books.example#two")


def test_a_report_written_by_an_older_tool_says_so() -> None:
    app = tool.Entry("a", "", tool.FAIL, "网站失效", {})
    assert "1.1.1" in tool.likely_cause(app, tool.Entry("a", "", tool.PASS, "通过", {}), "1.1.1")


def test_pages_longer_than_the_check_reads_are_named_as_the_cause() -> None:
    app = tool.Entry("a", "", tool.FAIL, "正文失效", {})
    for field, words in (("largestHtmlInputChars", "512K"), ("largestRegexInputChars", "96K")):
        assert words in tool.likely_cause(app, tool.Entry("a", "", tool.PASS, "通过", {field: 3_000_000}), tool.APP_VERSION)


def test_a_source_the_pc_left_open_names_what_the_app_did_not_see(tmp_path) -> None:
    app = [_app("a", "正文失效")]
    results = [_pc("a", "needsAppCheck", largestHtmlInputChars=600_000)]
    app_path, pc_path = _files(tmp_path, app, results)
    rows = tool.compare(tool.load_app(app_path), *tool.load_pc(pc_path))
    assert rows[0].result == tool.NOT_COMPARABLE and "512K" in rows[0].cause


def test_formula_like_names_are_neutralised_in_the_csv(tmp_path) -> None:
    paths = _files(tmp_path, [_app("=1+1", tag=PASS_TAG, url="https://x.example")], [_pc("=1+1", "pass", url="https://x.example")])
    tool.main([str(paths[0]), str(paths[1]), "--csv", str(tmp_path / "o.csv")])
    assert list(csv.reader((tmp_path / "o.csv").open(encoding="utf-8-sig")))[1][1] == "'=1+1"


@pytest.mark.parametrize("content", ["not json", "[1]", '{"results": 1}'])
def test_wrong_files_exit_2(tmp_path, content: str, capsys) -> None:
    bad = tmp_path / "x.json"
    bad.write_text(content, encoding="utf-8")
    assert tool.main([str(bad), str(bad)]) == 2
    assert "读不了" in capsys.readouterr().err
