"""R332 「修复书源」: the parts every copy of the tool has.  Local fixture site only; no windows."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import debug_fixture_site
from validator import debug_engine, fix_suggester, repair

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def local_network(monkeypatch):
    monkeypatch.setenv("READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK", "1")


@pytest.fixture()
def plain(monkeypatch):
    """A copy without the optional step."""
    monkeypatch.setattr(repair, "extra", None)


@pytest.fixture(scope="module")
def site():
    base, _alt, stop = debug_fixture_site.start()
    yield base
    stop()


def failed(source: dict, reason: str, verdict: str = "invalid") -> dict:
    return {"bookSourceName": source["bookSourceName"], "bookSourceUrl": source["bookSourceUrl"], "ok": False,
            "appVerdict": verdict, "failureReason": reason}


def workspace(tmp_path: Path, records: list[dict], results: list[dict], text: str | None = None) -> tuple[Path, Path]:
    run = tmp_path / "output" / "run_20260101_000000"
    run.mkdir(parents=True)
    source = tmp_path / "in.json"
    source.write_bytes((text if text is not None else json.dumps(records, ensure_ascii=False, indent=1)).encode("utf-8"))
    (run / repair.RUN_REPORT_NAME).write_text(json.dumps({"summary": {}, "results": results}, ensure_ascii=False),
                                              encoding="utf-8")
    return run, source


def work(session: repair.Session, controller=None, events=None, **options) -> str:
    return session.run(controller or debug_engine.DebugController(), (events if events is not None else []).append,
                       options={"workers": 4, "sourceTimeout": 20, **options})


@pytest.mark.parametrize("reason, verdict, group", [
    ("search timeout", "invalid", "retest"), ("validation idle timeout", "timeout", "retest"),
    ("network error: timed out", "invalid", "retest"), ("network error: connection reset", "invalid", "retest"),
    ("network error: http 502", "invalid", "retest"), ("network error: http 404", "invalid", "moved"),
    ("network error: http 405", "invalid", "moved"), ("network error: http 403", "invalid", "denied"),
    ("network error: http 401", "invalid", "denied"), ("network error: http 429", "invalid", "rate"),
    ("network error: rate limited", "invalid", "rate"), ("network error: tls", "invalid", "unreachable"),
    ("network error: dns", "invalid", "unreachable"), ("network error: connection refused", "invalid", "unreachable"),
    ("network error: blocked: non-public address", "invalid", "local"),
    ("network error: too many redirects", "invalid", "rules"), ("interactive verification required", "needsInteraction", "denied"),
    ("webView/paid content", "needsInteraction", "rendered"), ("no search/explore result", "invalid", "rules"),
    ("explore toc failed", "invalid", "rules"), ("detail failed", "invalid", "rules"), ("content failed", "invalid", "rules"),
    ("js error", "invalid", "rules"), ("disabled", "invalid", "disabled"), ("download-only source", "invalid", "files"),
    ("invalid base url", "invalid", "badurl"), ("exception", "invalid", "retest"),
])
def test_each_reason_has_its_group(reason: str, verdict: str, group: str) -> None:
    assert repair.classify({"failureReason": reason, "appVerdict": verdict}) == group


@pytest.mark.parametrize("text", [
    '[\r\n  {"a":1},\r\n\t{"a": 2 , "b":"]"} ,\r\n  {"a":3}\r\n]\r\n',
    '\ufeff [{"a":1},{"a":2},{"a":3}]',
    '{"name": "x", "sources": [ {"a":1}, {"a":2}, {"a":3} ], "tail": [1]}',
])
def test_replacing_one_record_leaves_every_other_byte(text: str) -> None:
    spans = repair.record_spans(text)
    assert [span[2]["a"] for span in spans] == [1, 2, 3]
    out = repair.splice(text, spans, {1: {"a": "new"}})
    start, end, _value = spans[1]
    assert out.startswith(text[:start]) and out.endswith(text[end:]) and '"new"' in out
    assert repair.splice(text, spans, {}) == text


def test_a_folder_input_keeps_each_record_as_written(tmp_path: Path) -> None:
    folder = tmp_path / "in"
    folder.mkdir()
    first, second = '{"bookSourceUrl":"http://a.test",   "bookSourceName":"甲"}', '{ "bookSourceUrl" : "http://b.test" }'
    (folder / "1.json").write_text(f"[{first}]", encoding="utf-8")
    (folder / "2.json").write_text(second, encoding="utf-8")
    data, rewritten = repair.read_input(folder)
    assert not rewritten and data.decode("utf-8") == f"[\n{first},\n{second}\n]\n"


def suggestion(path: str, new: str, *, confidence: str = "high", sure: bool = True):
    return fix_suggester.Suggestion(
        id=path, code="F4", title="换一条规则", reason="", stage="toc", confidence=confidence,
        patch=[{"op": "set", "path": path, "new": new}], preview_kind="offline", apply_allowed=sure)


def test_retest_passes_suggestions_fix_and_the_rest_is_left_alone(tmp_path: Path, site: str, plain, monkeypatch) -> None:
    every = debug_fixture_site.sources(site)
    slow = {**every["good"], "bookSourceName": "慢的"}
    broken = {**every["toc_broken"], "bookSourceName": "目录坏了", "bookSourceUrl": site + "/#2",
              "bookSourceGroup": "我的分组", "customOrder": 7}
    hopeless = {**every["good"], "bookSourceName": "没救", "bookSourceUrl": site + "/#3",
                "ruleContent": {"content": "div#nothing-here@html"}, "header": '{"Cookie": "sid=VERYSECRET"}',
                "loginUrl": site + "/login?token=VERYSECRET"}
    off = {**every["good"], "bookSourceName": "停用", "bookSourceUrl": site + "/#4", "enabled": False}
    fine = {**every["good"], "bookSourceName": "本来就好", "bookSourceUrl": site + "/#5"}
    records = [slow, broken, hopeless, off, fine]
    results = [failed(slow, "search timeout", "timeout"), failed(broken, "toc failed"),
               failed(hopeless, "content failed"), failed(off, "disabled"),
               {**failed(fine, ""), "appVerdict": "pass", "ok": True}]
    run, source = workspace(tmp_path, records, results)
    before = source.read_bytes()

    def suggest(src: dict, _session, **_options) -> list:
        if src["bookSourceName"] == "目录坏了":
            return [suggestion("ruleToc.chapterList", every["good"]["ruleToc"]["chapterList"])]
        # not sure enough: must not be applied
        return [suggestion("ruleContent.content", every["good"]["ruleContent"]["content"], confidence="medium",
                           sure=False)]

    monkeypatch.setattr(fix_suggester, "suggest", suggest)

    planned = repair.plan(run, source)
    assert planned["total"] == 4 and [g["id"] for g in planned["groups"]] == ["retest", "rules"]
    assert [g["id"] for g in planned["skipped"]] == ["disabled"]
    assert "\u5236\u4f5c" not in json.dumps(planned, ensure_ascii=False)

    session = repair.Session.create(run, source)
    assert json.loads((session.dir / repair.ORIGINAL_NAME).read_text(encoding="utf-8")) == records[:4]
    assert session.dir.parent == run.parent
    events: list = []
    assert work(session, events=events) == "done"
    items = {item["name"]: item for item in session.view()["items"]}
    assert items["慢的"]["status"] == "fixed" and items["慢的"]["steps"] == ["重新测试"] and not items["慢的"]["changes"]
    assert items["目录坏了"]["status"] == "fixed", items["目录坏了"]
    assert items["目录坏了"]["steps"] == ["查找修复建议", "检查修改后的书源"]
    assert "ruleToc.chapterList" in items["目录坏了"]["changes"] and items["目录坏了"]["checks"]["chars"] > 0
    assert items["没救"]["status"] == "failed" and items["停用"]["status"] == "skipped"

    assert source.read_bytes() == (session.dir / repair.MERGED_NAME).read_bytes() != before  # written back (R336)
    assert [p.read_bytes() for p in source.parent.glob("*" + repair.vsp.REPAIR_BACKUP_MARK + "*.json")] == [before]
    repaired = json.loads((session.dir / repair.REPAIRED_NAME).read_text(encoding="utf-8"))
    assert [r["bookSourceName"] for r in repaired] == ["慢的", "目录坏了"]
    fixed = repaired[1]
    assert (fixed["bookSourceUrl"], fixed["bookSourceGroup"], fixed["customOrder"]) == (site + "/#2", "我的分组", 7)
    assert debug_engine.validate_one(fixed, source_timeout=20)["passed"]  # what was saved is what passes
    merged = (session.dir / repair.MERGED_NAME).read_text(encoding="utf-8")
    spans, old = repair.record_spans(merged), repair.record_spans(before.decode("utf-8"))
    assert [s[2]["bookSourceName"] for s in spans] == [r["bookSourceName"] for r in records]
    for index in (0, 2, 3, 4):
        assert merged[spans[index][0]:spans[index][1]] == before.decode("utf-8")[old[index][0]:old[index][1]]
    report = (session.dir / repair.REPORT_NAME).read_text(encoding="utf-8")
    assert "VERYSECRET" not in report and "VERYSECRET" not in json.dumps(events, ensure_ascii=False)


@pytest.mark.parametrize("after, status, group", [
    ({"verdict": "timeout", "detail": {"failureReason": "search timeout"}}, "failed", "retest"),
    ({"verdict": "invalid", "detail": {"failureReason": "network error: tls"}}, "skipped", "unreachable"),
    ({"verdict": "invalid", "detail": {"failureReason": "content failed"}}, "failed", "rules"),
])
def test_what_the_second_test_finds_decides_the_rest(tmp_path: Path, site: str, plain, monkeypatch, after: dict,
                                                     status: str, group: str) -> None:
    source = debug_fixture_site.sources(site)["good"]
    run, path = workspace(tmp_path, [source], [failed(source, "network error: timed out")])
    limits: list = []

    def validate(record, **options):
        limits.append((options["quick_timeout"], options["source_timeout"]))
        return {**after, "passed": False}

    monkeypatch.setattr(debug_engine, "validate_one", validate)
    session = repair.Session.create(run, path)
    monkeypatch.setattr(repair._Worker, "suggestions", lambda self, item: False)
    work(session)
    item = session.view()["items"][0]
    assert (item["status"], item["group"]) == (status, group)
    assert limits == [(16, 45)]  # the App's patient second test


def test_a_stopped_repair_goes_on_where_it_was(tmp_path: Path, site: str, plain) -> None:
    good = debug_fixture_site.sources(site)["good"]
    records = [{**good, "bookSourceName": name, "bookSourceUrl": f"{site}/#{name}"} for name in ("甲", "乙", "丙")]
    run, path = workspace(tmp_path, records, [failed(r, "search timeout") for r in records])
    session = repair.Session.create(run, path)
    controller = debug_engine.DebugController()

    def emit(event: dict) -> None:
        if event["item"]["status"] == "fixed":
            controller.cancel()

    assert session.run(controller, emit, options={"workers": 2, "sourceTimeout": 20}) == "cancelled"
    again = repair.Session(session.dir)  # as after closing the window or a crash
    counts = again.view()["counts"]
    assert counts["fixed"] >= 1 and counts["pending"] >= 1 and counts["fixed"] + counts["pending"] == 3
    assert len(json.loads((session.dir / repair.REPAIRED_NAME).read_text(encoding="utf-8"))) == counts["fixed"]
    assert work(again) == "done" and repair.Session(session.dir).view()["counts"]["fixed"] == 3
    assert not list(session.dir.glob("*.tmp"))


def test_one_source_and_a_chosen_group_only(tmp_path: Path, site: str, plain) -> None:
    good = debug_fixture_site.sources(site)["good"]
    records = [{**good, "bookSourceName": name, "bookSourceUrl": f"{site}/#{name}"} for name in ("甲", "乙")]
    run, path = workspace(tmp_path, records, [failed(records[0], "search timeout"), failed(records[1], "toc failed")])
    assert repair.plan(run, path, records[1]["bookSourceUrl"])["total"] == 1
    session = repair.Session.create(run, path, groups=["retest"])
    assert [item["name"] for item in session.view()["items"]] == ["甲"]
    with pytest.raises(ValueError):
        repair.Session.create(run, path, groups=[])
    with pytest.raises(ValueError):
        repair.Session(tmp_path / "nowhere")


def test_the_public_files_do_not_name_the_optional_step() -> None:
    """These files go to the public copy; the optional step and what it makes are not mentioned in them."""
    for name in ("validator/repair.py", "ui/repair.js", "tests/test_repair.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert ("source_" + "maker") not in text, name
        if not name.startswith("tests/"):
            assert "\u5236\u4f5c" not in text, name


def _one_failed(tmp_path: Path) -> repair.Session:
    old = {"bookSourceName": "甲", "bookSourceUrl": "http://a.example.test", "bookSourceType": 0}
    run, path = workspace(tmp_path, [old], [failed(old, "content failed")])
    return repair.Session.create(run, path)


def test_a_file_held_for_a_moment_is_tried_again(tmp_path: Path, monkeypatch) -> None:
    real, refused = os.replace, []

    def busy(source, target):
        if len(refused) < 3:
            refused.append(target)
            raise PermissionError("in use")
        real(source, target)

    monkeypatch.setattr(repair.os, "replace", busy)
    repair._write(tmp_path / "a.json", "[]")
    assert len(refused) == 3 and (tmp_path / "a.json").read_text(encoding="utf-8") == "[]"


def test_a_save_that_fails_does_not_change_what_was_found(tmp_path: Path, monkeypatch) -> None:
    session = _one_failed(tmp_path)
    worker = repair._Worker(session, debug_engine.DebugController(), lambda _event: None, {}, None)
    item = session.state["items"][0]
    real = os.replace

    def locked(_source, _target):
        raise PermissionError("in use")

    monkeypatch.setattr(repair, "REPLACE_TRIES", 2)
    monkeypatch.setattr(repair.os, "replace", locked)
    worker.guard(item, lambda found: worker.succeed(found, {**session.record(found), "weight": 1}, {"detail": {}}))
    session.finalize()
    assert item["status"] == "fixed" and session.unsaved and not list(session.dir.glob("*.tmp"))
    monkeypatch.setattr(repair.os, "replace", real)
    session.finalize()
    assert not session.unsaved and repair.Session(session.dir).view()["counts"]["fixed"] == 1


def test_large_files_are_written_together_and_brought_up_to_date(tmp_path: Path, monkeypatch) -> None:
    session = _one_failed(tmp_path)
    item = session.state["items"][0]
    merged = session.dir / repair.MERGED_NAME
    before = merged.read_bytes()
    monkeypatch.setattr(repair, "FLUSH_SECONDS", 60)
    session.candidates[item["index"]] = {**session.record(item), "weight": 1}
    item["status"] = "fixed"
    session.checkpoint()
    assert merged.read_bytes() == before and session._timer is not None  # the report is ahead, the big file waits
    assert repair.Session(session.dir).view()["counts"]["fixed"] == 1
    session._timer.cancel()  # killed here
    os.utime(merged, ns=(1, 1))
    later = repair.Session(session.dir)
    later.sync()
    assert json.loads(merged.read_text(encoding="utf-8"))[0]["weight"] == 1
