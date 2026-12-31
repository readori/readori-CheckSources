"""R339: a source that can be read while only its discovery is broken is neither a pass nor a failure, on the PC as in the App.

Made-up site on 127.0.0.1 (the one of test_app_parity); the App side is BookSourceValidator.applyReadableDiscoveryFailure / mergingDiscoveryRetry.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

import compare_app_results
from server import source_validator_server
from test_app_parity import _check, _Site, _source, base, needs_js  # noqa: F401 - `base` is a fixture
from ui_bridge import RESULT_KEYS, SUMMARY_KEYS
from validator import app_profiles, debug_engine, fix_suggester, repair, source_edit
from validator import validate_source_packages as vsp

EMPTY_TOC = "热门::/search/empty"  # lists a book without chapters
SLOW = "热门::/slow/search"  # answers after 1.6 s
LOGIN = "java.startBrowserAwait('https://login.example.test/', 'login');"


@pytest.fixture(autouse=True)
def _local(monkeypatch) -> None:
    monkeypatch.setenv("READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK", "1")
    _Site.log.clear()


def _paths() -> list[str]:
    return [path for path, _headers in _Site.log]


def _batch(sources: list[dict[str, Any]], full: int = 20, workers: int = 2) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    groups = vsp.group_sources(sources)
    return vsp.run_staged_pipeline(list(groups), groups, workers, workers, 8, full, 1, 1, 30)


# ------------------------------------------------------------------------------------------------ the verdict


def test_the_discovery_comes_after_the_last_chapter_and_its_label_says_where_it_stopped(base: str) -> None:
    result = _check(_source(base, exploreUrl=EMPTY_TOC))
    assert (result["verdict"], result["failureGroupZh"], result["passed"]) == ("readable", "发现目录失效", False)
    assert result["detail"]["stages"] == dict.fromkeys(("search", "detail", "toc", "content"), True)
    paths = _paths()
    assert paths.index("/read/1") < paths.index("/search/empty")
    assert "hint" not in result["detail"] and result["detail"]["discoveryFailure"]["login"] is False


def test_a_discovery_that_does_not_exist_is_readable(base: str) -> None:
    assert _check(_source(base, exploreUrl="热门::/gone"))["failureGroupZh"] == "发现失效"


@pytest.mark.parametrize("explore, group", [("[]", ""), ("热门::/top/all/", "")])
def test_an_empty_or_working_discovery_is_a_pass(base: str, explore: str, group: str) -> None:
    result = _check(_source(base, exploreUrl=explore))
    assert (result["verdict"], result["failureGroupZh"]) == ("pass", group) and "discoveryFailure" not in result["detail"]


@pytest.mark.parametrize("changes", [
    {"search": "/search/empty?q={{key}}"}, {"ruleContent": {"content": "#other@text"}},
])
def test_a_failing_search_stays_a_failure_and_the_discovery_is_not_asked(base: str, changes: dict[str, Any]) -> None:
    result = _check(_source(base, exploreUrl="热门::/top/all/", **changes))
    assert result["verdict"] == "invalid" and "discoveryFailure" not in result["detail"] and "/top/all/" not in _paths()


def test_a_search_that_finds_nothing_is_not_saved_by_the_discovery(base: str) -> None:
    result = _check(_source(base, "/search/none?q={{key}}", exploreUrl="热门::/top/all/"))
    assert (result["verdict"], result["failureGroupZh"]) == ("invalid", "搜索失效")


def test_without_a_search_address_the_discovery_decides(base: str) -> None:
    result = _check(_source(base, "", exploreUrl=EMPTY_TOC))
    assert result["verdict"] == "invalid" and "discoveryFailure" not in result["detail"]


@pytest.mark.parametrize("explore, reason", [
    ('热门::/top/all/,{"webView": true}', app_profiles.APP_ONLY_WEBVIEW), ("热门::/search/huge", app_profiles.APP_ONLY_LARGE_PAGE),
])
def test_a_discovery_only_the_app_can_judge_leaves_the_source_readable(base: str, explore: str, reason: str) -> None:
    source = _source(base, exploreUrl=explore)
    detail = _check(source)["detail"]
    assert app_profiles.app_verdict(detail, True) == "readable" and detail["discoveryFailure"]["appOnly"]
    assert detail["appOnlyReasons"] == [reason] and detail["error"].startswith("发现以 App 为准：")
    report, _passed = _batch([source])
    assert report["results"][0]["appVerdict"] == "readable" and report["readableSources"][0]["customTag"] == app_profiles.READABLE_TAG
    assert report["results"][0]["appOnlyReasons"] == [reason] and report["summary"]["needsAppCheck"] == 0
    assert repair.classify(report["results"][0]) == "appcheck"


@pytest.mark.parametrize("search", ['/search?q={{key}},{"webView": true}', "/search/huge?q={{key}}"])
def test_a_search_only_the_app_can_judge_still_needs_the_app(base: str, search: str) -> None:
    assert _check(_source(base, search, exploreUrl="热门::/top/all/"))["verdict"] == "needsAppCheck"


def test_the_time_is_up_during_the_discovery(base: str) -> None:
    result = _check(_source(base, exploreUrl=SLOW), full=1)
    failure = result["detail"]["discoveryFailure"]
    assert result["verdict"] == "readable" and failure["unfinished"] and failure["group"] == "发现失效" and failure["cause"] == "校验超时"
    assert "hint" not in result["detail"]  # no advice to check the whole source again


@pytest.mark.parametrize("stages, group", [
    ({}, "发现失效"), ({"detail": True}, "发现目录失效"), ({"detail": True, "toc": True}, "发现正文失效"),
])
def test_the_stage_it_was_in_names_the_group(base: str, monkeypatch, stages: dict[str, bool], group: str) -> None:
    def cut_off(_session, _src, _runtime, _candidate, detail) -> bool:
        detail["exploreCandidate"] = {"stages": stages}
        raise vsp.SourceValidationDeadlineExceeded("late")

    monkeypatch.setattr(vsp, "_run_explore_candidate_chain", cut_off)
    assert _check(_source(base, exploreUrl="热门::/top/all/"))["failureGroupZh"] == group


def test_a_search_that_runs_out_of_time_fails_with_the_hint(base: str) -> None:
    result = _check(_source(base, "/slow/search?q={{key}}", exploreUrl="热门::/top/all/"), quick=1, full=1)
    assert result["verdict"] == "timeout" and result["detail"]["hint"] == app_profiles.SLOW_SITE_HINT


@needs_js
def test_a_login_the_discovery_asks_for_is_a_login(base: str) -> None:
    result = _check(_source(base, exploreUrl=f"@js:{LOGIN} '热门::/gone'"))
    assert result["verdict"] == "needsInteraction" and "discoveryFailure" not in result["detail"]


@needs_js
def test_a_login_the_search_asked_for_is_only_a_note(base: str) -> None:
    result = _check(_source(base, "@js:try{" + LOGIN + "}catch(e){} '/search?q=' + key", exploreUrl="热门::/gone"))
    assert result["verdict"] == "readable" and result["detail"]["discoveryFailure"]["login"] is True


# ------------------------------------------------------------------------------------------------ batch, second try, files


def test_a_batch_counts_it_apart_and_gives_it_no_penalty(base: str) -> None:
    report, passed = _batch([_source(base, exploreUrl=EMPTY_TOC), _source(base.replace("127.0.0.1", "localhost"), "/search/none?q={{key}}")])
    summary = report["summary"]
    assert (summary["sourceGroupsPassed"], summary["readable"], summary["failed"], summary["failedForSure"]) == (0, 1, 1, 1)
    assert summary["appVerdicts"]["readable"] == 1 and passed == []
    record = report["readableSources"][0]
    assert record["customTag"] == app_profiles.READABLE_TAG and "失效" not in record["bookSourceGroup"]
    assert "__readoriValidation" not in record


def test_the_second_try_asks_only_for_the_discovery(base: str, monkeypatch) -> None:
    monkeypatch.setattr(app_profiles, "APP_RECHECK_TIMEOUT_SECONDS", 20)
    report, passed = _batch([_source(base, exploreUrl=SLOW), _source(base + "/other")], full=1)
    assert len(passed) == 2 and report["summary"]["readable"] == 0 and report["summary"]["sourceGroupsPassed"] == 2
    paths = _paths()
    assert len([path for path in paths if path.startswith("/search?")]) == 2 and paths.count("/slow/search") == 2  # one search each


def test_one_source_alone_gets_no_second_try(base: str) -> None:
    report, passed = _batch([_source(base, exploreUrl=SLOW)], full=1)
    assert passed == [] and report["summary"]["readable"] == 1


@pytest.mark.parametrize("explore", ["热门::/gone", "[]", EMPTY_TOC])
def test_a_second_try_that_finds_nothing_changes_nothing(base: str, explore: str) -> None:
    detail = _check(_source(base, exploreUrl="热门::/gone"))["detail"]
    assert vsp.recheck_discovery(_source(base, exploreUrl=explore), detail) is None
    better = vsp.recheck_discovery(_source(base, exploreUrl="热门::/top/all/"), detail)
    assert better["ok"] and not better["failureReason"] and "discoveryFailure" not in better and "failureGroup" not in better


@pytest.mark.parametrize("option, names", [([], ["能读"]), (["--exclude-readable"], [])])
def test_the_file_of_usable_sources_has_it_unless_told_otherwise(base: str, tmp_path: Path, option: list[str], names: list[str]) -> None:
    path, out = tmp_path / "in" / "in.json", tmp_path / "out"
    path.parent.mkdir()
    out.mkdir()
    source = _source(base, exploreUrl=EMPTY_TOC, bookSourceName="能读", bookSourceGroup="小说,发现失效")
    path.write_text(json.dumps([source], ensure_ascii=False), encoding="utf-8")
    vsp.main(["--input", str(path), "--report-path", str(out / "report.json"), "--validated-output", str(out / "ok.json"),
              "--validated-output-full", str(out / "full.json"), "--workers", "1", "--no-mirror", *option])
    for name in ("ok.json", "full.json"):
        records = json.loads((out / name).read_text(encoding="utf-8"))
        assert [item["bookSourceName"] for item in records] == names
        assert all("失效" not in item["bookSourceGroup"] for item in records)


def test_marks_of_an_earlier_check_are_taken_out_and_nothing_else() -> None:
    marked = {"bookSourceGroup": "小说,发现目录失效;校验超时，❌ 无法访问", "bookSourceComment": "// Error: 网站失效\n第二行\n\n我的备注"}
    assert app_profiles.without_validation_marks(marked) == {"bookSourceGroup": "小说", "bookSourceComment": "我的备注"}
    clean = {"bookSourceGroup": "小说; 常用", "bookSourceComment": "我的备注\n\n第二段"}
    assert app_profiles.without_validation_marks(clean) is clean


def test_the_export_of_the_workbench(base: str) -> None:
    working = _source(base, bookSourceGroup="小说,发现失效")
    entry = {"original": _source(base), "working": working, "after": {"passed": False, "verdict": "readable"}}
    assert [item["bookSourceGroup"] for item in source_edit.export_sources([entry], only_passed=True)] == ["小说"]
    assert source_edit.export_sources([entry], only_passed=True, include_readable=False) == []
    assert working["bookSourceGroup"] == "小说,发现失效"


def test_the_server_counts_it_as_usable_and_leaves_it_out_only_when_asked(base: str, tmp_path: Path) -> None:
    service = source_validator_server.ValidationService(source_validator_server.ServerSettings(
        db_path=tmp_path / "jobs.sqlite3", max_workers=1, max_jobs=1, allow_private_network=True))
    try:
        groups = source_validator_server.prepare_source_groups([_source(base, exploreUrl=EMPTY_TOC)])
        service.store.create_job("job", groups, {"rounds": 1, "min_pass_rounds": 1}, "in.json")
        assert service.submit("job")
        end = time.monotonic() + 40
        while time.monotonic() < end and service.store.job("job")["status"] not in {"completed", "failed", "cancelled"}:
            time.sleep(0.02)
        assert service.store.job("job")["passed_count"] == 1
        assert [item["customTag"] for item in service.result("job")] == [app_profiles.READABLE_TAG]
        assert service.result("job", include_readable=False) == []
        stored = json.loads(service.store.all_sources("job")[0]["quick_json"])
        assert stored["appVerdict"] == "readable" and stored["discoveryFailure"]["group"] == "发现目录失效"
    finally:
        service.close()


# ------------------------------------------------------------------------------------------------ repair


def _session(tmp_path: Path, source: dict[str, Any], verdict: str = "readable", reason: str = "explore failed") -> repair.Session:
    run = tmp_path / "output" / "run_20260101_000000"
    run.mkdir(parents=True)
    path = tmp_path / "in.json"
    path.write_text(json.dumps([source], ensure_ascii=False), encoding="utf-8")
    result = {"bookSourceName": source["bookSourceName"], "bookSourceUrl": source["bookSourceUrl"], "ok": False,
              "appVerdict": verdict, "failureReason": reason}
    (run / repair.RUN_REPORT_NAME).write_text(json.dumps({"summary": {}, "results": [result]}, ensure_ascii=False), encoding="utf-8")
    return repair.Session.create(run, path)


def _repair(session: repair.Session) -> dict[str, Any]:
    session.run(debug_engine.DebugController(), lambda _event: None, options={"workers": 1, "sourceTimeout": 20})
    return session.view()["items"][0]


def _suggest(monkeypatch, *patches: tuple[str, Any]) -> None:
    monkeypatch.setattr(repair, "extra", None)
    monkeypatch.setattr(fix_suggester, "suggest", lambda *_a, **_k: [fix_suggester.Suggestion(
        id=path, code="F4", title="换一条规则", reason="", stage="explore", confidence="high",
        patch=[{"op": "set", "path": path, "new": new}], preview_kind="offline", apply_allowed=True) for path, new in patches])


def test_repair_changes_only_the_discovery(base: str, tmp_path: Path, monkeypatch) -> None:
    _suggest(monkeypatch, ("searchUrl", "/elsewhere?q={{key}}"), ("exploreUrl", "热门::/top/all/"))
    session = _session(tmp_path, _source(base, exploreUrl="热门::/gone"))
    item = _repair(session)
    assert (item["status"], item["group"], item["changes"]) == ("fixed", "discovery", ["exploreUrl"])


def test_a_discovery_that_cannot_be_repaired_changes_nothing(base: str, tmp_path: Path, monkeypatch) -> None:
    _suggest(monkeypatch, ("exploreUrl", "热门::/also-gone"))
    session = _session(tmp_path, _source(base, exploreUrl="热门::/gone"))
    before = (tmp_path / "in.json").read_bytes()
    item = _repair(session)
    assert (item["status"], item["reason"]) == ("failed", repair.READABLE_NOTE)
    assert (tmp_path / "in.json").read_bytes() == before


def test_a_discovery_that_works_again_needs_no_change(base: str, tmp_path: Path, monkeypatch) -> None:
    _suggest(monkeypatch)
    item = _repair(_session(tmp_path, _source(base, exploreUrl="热门::/top/all/")))
    assert (item["status"], item["changes"]) == ("fixed", []) and not [path for path in _paths() if path.startswith("/search?")]


def test_a_failure_that_turns_out_readable_counts_as_brought_back(base: str, tmp_path: Path, monkeypatch) -> None:
    _suggest(monkeypatch)
    item = _repair(_session(tmp_path, _source(base, exploreUrl="热门::/gone"), "timeout", "search timeout"))
    assert item["status"] == "fixed" and item["changes"] == [] and "规则没有改动" in item["reason"]


# ------------------------------------------------------------------------------------------------ what reads the result


def test_the_window_gets_what_it_shows() -> None:
    assert {"discoveryFailure", "hint"} <= set(RESULT_KEYS) and "readable" in SUMMARY_KEYS


def test_the_debug_log_says_that_it_can_be_read(base: str) -> None:
    events: list[dict[str, Any]] = []
    debug_engine.validate_one(_source(base, exploreUrl="热门::/gone"), trace=debug_engine.DebugSession(on_event=events.append))
    text = "\n".join(debug_engine.render_event(event) for event in events)
    assert "可以阅读，发现失效" in text and "整个书源失效" not in text


def test_the_comparison_knows_the_verdict(tmp_path: Path, capsys) -> None:
    def app(name: str, group: str, tag: str) -> dict[str, Any]:
        return {"bookSourceName": name, "bookSourceUrl": f"https://{name}.example.test", "bookSourceGroup": group, "customTag": tag}

    def pc(name: str, verdict: str, **more: Any) -> dict[str, Any]:
        return {"bookSourceName": name, "bookSourceUrl": f"https://{name}.example.test", "ok": verdict == "pass", "appVerdict": verdict, **more}

    tag = app_profiles.READABLE_TAG
    assert compare_app_results.verdict_of_source(app("a", "小说,发现失效", tag))[0] == compare_app_results.READABLE
    assert compare_app_results.verdict_of_source(app("a", "发现失效", ""))[0] == compare_app_results.FAIL  # an older App
    assert compare_app_results.verdict_of_source(app("a", "发现失效,网站失效", tag))[0] == compare_app_results.FAIL
    left, right = tmp_path / "app.json", tmp_path / "report.json"
    left.write_text(json.dumps([app("same", "发现失效", tag), app("differs", "发现失效", tag), app("unsure", "", app_profiles.VALIDATED_PASS_TAG),
                                app("fails", "发现正文失效", tag)], ensure_ascii=False), encoding="utf-8")
    right.write_text(json.dumps({"summary": {"appVersion": app_profiles.APP_VERSION}, "results": [
        pc("same", "readable", failureGroup="发现失效"), pc("differs", "pass"), pc("unsure", "readable", appOnlyReasons=["blocked"]),
        pc("fails", "invalid", failureReason="content failed")]}, ensure_ascii=False), encoding="utf-8")
    assert compare_app_results.main([str(left), str(right)]) == 1
    out = capsys.readouterr().out
    assert "能对照 3 个，一致 1 个" in out and "电脑失败、App 通过：1 个；都能阅读，发现的结论不同：1 个；无法对照：1 个" in out
