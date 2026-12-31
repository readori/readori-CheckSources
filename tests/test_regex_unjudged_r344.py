"""A regex the App can use and this computer cannot run (`icu_regex.NotJudged`): the verdict stays open only where it depends on it, the
repair leaves such a source alone, and a preview says so instead of showing a value the App would not give."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from test_app_parity import base, _check, _source  # noqa: F401 - `base` is the fixture site
from test_repair import failed, workspace
from validator import app_profiles, debug_engine, repair, rule_tester
from validator import source_maker_edit
from validator import workbench_cli as wb

ROOT = Path(__file__).resolve().parents[1]
OPEN = r"##(?w)\b第##"
SEARCH = {"bookList": ".list li", "name": ".n@text", "author": ".a@text", "bookUrl": ".n@href"}
TOC = {"chapterList": "ol li", "chapterName": "a@text", "chapterUrl": "a@href"}
NOTHING = {"ruleContent": {"content": "#nothing-here@text"}}


@pytest.mark.parametrize("changes", [
    {"ruleSearch": {**SEARCH, "author": ".a@text" + OPEN}, **NOTHING},
    {"ruleSearch": {**SEARCH, "kind": ".a@text" + OPEN, "wordCount": ".a@text" + OPEN}, **NOTHING},
    {"ruleToc": {**TOC, "updateTime": "a@text" + OPEN, "isVip": "a@text" + OPEN}, **NOTHING},
    {"ruleToc": {**TOC, "chapterName": "a@text" + OPEN}, "ruleContent": {"content": ""}},
])
def test_a_certain_failure_stays_one(base: str, changes: dict) -> None:  # noqa: F811
    result = _check(_source(base, **changes))
    assert result["verdict"] == "invalid" and not result["detail"].get("appOnlyReasons"), result


@pytest.mark.parametrize("changes", [
    {"ruleToc": {**TOC, "chapterUrl": "a@href" + OPEN}, **NOTHING},  # the page may be another one in the App
    {"ruleSearch": {**SEARCH, "author": ".a@text" + OPEN + "@js:result"}, **NOTHING},  # a script may do anything
    {"ruleSearch": {**SEARCH, "kind": ".a@text" + OPEN}, "ruleContent": {"content": "@js:book.kind=='x'?'y':''"}},  # and may read the value
])
def test_a_failure_that_may_come_from_the_regex_is_open(base: str, changes: dict) -> None:  # noqa: F811
    result = _check(_source(base, **changes))
    assert result["verdict"] == "needsAppCheck" and result["detail"]["appOnlyReasons"] == [app_profiles.APP_ONLY_REGEX_SYNTAX], result


def test_a_side_field_does_not_open_a_pass(base: str) -> None:  # noqa: F811
    assert _check(_source(base, ruleSearch={**SEARCH, "author": ".a@text" + OPEN}))["verdict"] == "pass"


@pytest.mark.parametrize("reason, verdict", [
    ("content failed", "needsAppCheck"), ("toc failed", "needsAppCheck"), ("explore failed", "readable"), ("needs app check", "needsAppCheck"),
])
def test_the_repair_leaves_an_open_source_alone(reason: str, verdict: str) -> None:
    result = {"failureReason": reason, "appVerdict": verdict, "appOnlyReasons": [app_profiles.APP_ONLY_REGEX_SYNTAX]}
    assert repair.classify(result) == "appcheck" and repair._group_info("appcheck")[1] is None
    assert repair.classify({**result, "appOnlyReasons": [app_profiles.APP_ONLY_BLOCKED]}) != "appcheck" or reason == "needs app check"


@pytest.mark.parametrize("verdict", ["needsAppCheck", "readable"])
def test_a_second_test_that_finds_such_a_regex_ends_the_repair(verdict: str, tmp_path: Path, base: str, monkeypatch) -> None:  # noqa: F811
    source = _source(base)
    run, path = workspace(tmp_path, [source], [failed(source, "search timeout", "timeout")])
    session = repair.Session.create(run, path)
    runner = repair._Worker(session, debug_engine.DebugController(), lambda _event: None, {}, None)
    detail = {"failureReason": "explore failed", "appOnlyReasons": [app_profiles.APP_ONLY_REGEX_SYNTAX]}
    monkeypatch.setattr(runner, "watched", lambda *_args: ({"verdict": verdict, "passed": False, "detail": detail}, set()))
    item = session.state["items"][0]
    runner.retest(item)
    assert item["group"] == "appcheck" and item["status"] == "skipped" and not session.candidates


PAGE = "<h1>第一卷 灯塔</h1><ul><li>第一章</li></ul>"
RULES = {"bookSourceUrl": "https://books.example.test", "bookSourceName": "x", "bookSourceType": 0,
         "ruleBookInfo": {"name": "h1@text" + OPEN, "author": "h1@text"},
         "ruleToc": {"chapterList": r":(?w)\b<li>(.*?)</li>", "chapterName": "$1", "chapterUrl": "$1"}}


@pytest.mark.parametrize("field, is_open", [("ruleBookInfo.name", True), ("ruleBookInfo.author", False), ("ruleToc.chapterList", True), ("ruleToc.chapterName", True)])
def test_a_single_rule_is_said_to_be_open(field: str, is_open: bool) -> None:
    result = rule_tester.test_rule(RULES, field, body=PAGE, base_url="https://books.example.test/1")
    assert result.ok is not is_open and ("电脑无法判断" in result.error) is is_open and bool(result.data.get("unjudged")) is is_open


def test_testing_a_rule_leaves_the_mark_of_a_run_in_progress() -> None:
    marks = rule_tester._vsp()._thread_local
    marks.unjudged_regex = 1
    try:
        rule_tester.test_rule(RULES, "ruleBookInfo.author", body=PAGE, base_url="https://books.example.test/1")
        assert marks.unjudged_regex == 1
    finally:
        marks.unjudged_regex = 0


def test_the_preview_shows_no_value_it_cannot_stand_for() -> None:
    owner = source_maker_edit.Editing.__new__(source_maker_edit.Editing)  # only the pages it kept matter here
    page = source_maker_edit.Kept(PAGE, "https://books.example.test/1", "https://books.example.test/1")
    owner.pages = {"info": page, "toc": page}
    for field in ("ruleBookInfo.name", "ruleToc.chapterList", "ruleToc.chapterName"):
        shown = owner.look(RULES, field)
        assert shown["values"] == [] and shown["count"] == 0
        assert [(issue["level"], "电脑无法判断" in issue["text"]) for issue in shown["issues"]] == [("warn", True)]
    assert owner.look(RULES, "ruleBookInfo.author")["values"] == ["第一卷 灯塔"]


def test_a_made_source_is_exported_without_a_change(tmp_path: Path) -> None:
    frames: list[dict] = []
    server = wb.RpcServer(frames.append)
    path = tmp_path / "in.json"
    path.write_text(json.dumps([_source("https://a.example.test"), _source("https://b.example.test")], ensure_ascii=False), encoding="utf-8")
    server.handle({"id": 1, "method": "load", "params": {"path": str(path)}})
    server.handle({"id": 2, "method": "export", "params": {"onlyChanged": True}})
    assert frames[-1]["result"]["count"] == 0
    server.handle({"id": 3, "method": "export", "params": {"onlyChanged": True, "alsoKeys": ["s1"]}})
    (row,) = frames[-1]["result"]["sources"]
    assert row["bookSourceUrl"] == "https://b.example.test" and "Fixed" not in str(row.get("bookSourceComment"))


def test_no_warning_about_a_set_reaches_the_window() -> None:
    code = ("import re, warnings; warnings.simplefilter('default'); from validator import validate_source_packages;"
            "re.compile('[[a]x]'); re.compile('[a-z--b]')")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "FutureWarning" not in done.stderr
