"""R336: repaired sources go back into the user's own file(s).  Temporary folders only; no network, no windows."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from test_repair import failed, workspace
from validator import debug_engine, repair, repair_writeback
from validator import validate_source_packages as vsp


def source(name: str, url: str = "", **extra) -> dict:
    return {"bookSourceName": name, "bookSourceUrl": url or f"http://{name}.example.test", "bookSourceType": 0,
            "ruleContent": {"content": "div#old@html"}, **extra}


def session_for(tmp_path: Path, records: list[dict], bad: list[dict], text: str | None = None) -> tuple:
    run, path = workspace(tmp_path, records, [failed(record, "content failed") for record in bad], text)
    return repair.Session.create(run, path), path


def item_of(session: repair.Session, name: str) -> dict:
    return next(item for item in session.state["items"] if item["name"] == name)


def mark(session: repair.Session, name: str, status: str = "fixed", content: str = "div#new@html") -> None:
    item = item_of(session, name)
    record = session.record(item)
    if content:
        record["ruleContent"] = {"content": content}
    session.candidates[item["index"]] = record
    item["status"] = status


def backups(folder: Path) -> list[Path]:
    return sorted(folder.glob("*" + vsp.REPAIR_BACKUP_MARK + "*.json"))


def contents(path: Path) -> list[str]:
    return [record["ruleContent"]["content"] for record in json.loads(path.read_text(encoding="utf-8-sig"))]


def text_of(records: list[dict], newline: str, bom: bool) -> str:
    body = ",\n".join("  " + json.dumps(record, ensure_ascii=False) for record in records)
    return ("\ufeff" if bom else "") + f"[\n{body}\n]\n".replace("\n", newline)


@pytest.mark.parametrize("newline, bom", [("\n", False), ("\r\n", True)])
def test_fixed_records_are_written_back_and_nothing_else_moves(tmp_path: Path, newline: str, bom: bool) -> None:
    records = [source("a"), source("b"), source("c")]
    text = text_of(records, newline, bom)
    session, path = session_for(tmp_path, records, records[:2], text)
    before = path.read_bytes()
    mark(session, "b", content="")  # passed a second test unchanged: nothing to write
    session.save()
    assert path.read_bytes() == before and not backups(tmp_path)
    mark(session, "a")
    session.save()
    after = path.read_bytes().decode("utf-8")
    lines = text.split(newline)
    assert after.startswith(lines[0] + newline) and after.endswith(newline.join(lines[2:]))
    assert after.startswith("\ufeff") is bom and ("\r\n" in after) is (newline == "\r\n")
    assert contents(path) == ["div#new@html", "div#old@html", "div#old@html"]
    assert [p.read_bytes() for p in backups(tmp_path)] == [before]
    session.save()
    mark(session, "a", content="div#newer@html")
    session.save()
    assert contents(path)[0] == "div#newer@html" and len(backups(tmp_path)) == 1  # one copy per repair
    written = session.view()["writeback"]
    assert written["files"] == [{"name": path.name, "count": 1, "backup": backups(tmp_path)[0].name}]
    assert written["canRestore"] and not written["canRetry"] and not written["problems"]


def test_what_the_user_changed_or_removed_meanwhile_is_left_alone(tmp_path: Path) -> None:
    records = [source("a"), source("b"), source("c"), source("d")]
    session, path = session_for(tmp_path, records, records[:3])
    mine = source("a", ruleContent={"content": "div#mine@html"})
    path.write_text(json.dumps([source("d"), mine, source("c")], ensure_ascii=False, indent=1), encoding="utf-8")
    for name in "abc":
        mark(session, name)
    session.save()
    assert contents(path) == ["div#old@html", "div#mine@html", "div#new@html"]  # reordered: c is still found
    written = session.view()["writeback"]
    assert sorted(written["edited"]) == ["a", "b"] and written["files"][0]["count"] == 1


def test_of_records_with_one_address_only_the_repaired_one_changes(tmp_path: Path) -> None:
    records = [source("first", "http://same.example.test"), source("last", "http://same.example.test")]
    session, path = session_for(tmp_path, records, records[1:])
    mark(session, "last")
    session.save()
    assert contents(path) == ["div#old@html", "div#new@html"]
    twins = [source("twin"), source("twin")]
    (tmp_path / "two").mkdir()
    session, path = session_for(tmp_path / "two", twins, twins[1:])
    mark(session, "twin")
    session.save()
    session.save()
    assert contents(path) == ["div#old@html", "div#new@html"]
    repair_writeback.apply(session, restore=True)
    assert contents(path) == ["div#old@html", "div#old@html"]


def test_partly_working_ones_follow_the_tick_and_restore_takes_back_only_ours(tmp_path: Path) -> None:
    records = [source("a"), source("b"), source("c")]
    session, path = session_for(tmp_path, records, records[:2], text_of(records, "\r\n", True))
    before = path.read_bytes()
    mark(session, "b", status="partial")
    session.save()
    assert path.read_bytes() == before
    index = item_of(session, "b")["index"]
    session.select([index])
    assert contents(path) == ["div#old@html", "div#new@html", "div#old@html"]
    session.select([])
    assert path.read_bytes() == before and not session.view()["writeback"]["canRestore"]
    mark(session, "a")
    session.select([index])
    repair_writeback.apply(session, restore=True)
    assert path.read_bytes() == before
    written = session.view()["writeback"]
    assert written["restored"] and written["canRetry"] and not written["files"]
    session.save()
    repair.Session(session.dir).sync()
    assert path.read_bytes() == before  # a restored repair writes nothing by itself
    repair_writeback.apply(session, manual=True)
    assert contents(path) == ["div#new@html", "div#new@html", "div#old@html"]
    edited = path.read_bytes().replace(b'"bookSourceName": "a",', b'"bookSourceName": "a", "weight": 9,', 1)
    path.write_bytes(edited)
    repair_writeback.apply(session, restore=True)
    now = json.loads(path.read_text(encoding="utf-8-sig"))
    assert now[0]["weight"] == 9 and contents(path) == ["div#new@html", "div#old@html", "div#old@html"]
    assert session.view()["writeback"]["edited"] == ["a"]


def test_a_folder_changes_only_the_file_the_record_is_in(tmp_path: Path) -> None:
    folder = tmp_path / "books"
    folder.mkdir()
    for name, records in (("one.json", [source("a"), source("b")]), ("two.json", [source("c")]),
                          ("three.json", [source("d")])):
        (folder / name).write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    kept = (folder / "three.json").read_bytes()
    run, _path = workspace(tmp_path, [], [failed(source(n), "content failed") for n in "abc"])
    session = repair.Session.create(run, folder)
    for name in "abc":
        mark(session, name)
    session.save()
    assert contents(folder / "one.json") == ["div#new@html"] * 2 and contents(folder / "two.json") == ["div#new@html"]
    assert (folder / "three.json").read_bytes() == kept
    assert sorted(p.name.partition(vsp.REPAIR_BACKUP_MARK)[0] for p in backups(folder)) == ["one", "two"]
    # the copies are not sources: neither counted nor validated a second time
    assert [p.name for p in vsp.discover_json_files(folder)] == ["one.json", "three.json", "two.json"]
    assert len(vsp.load_sources_from_paths([folder])[0]) == 4
    import ui_bridge

    assert ui_bridge.count_sources(folder) == 4 and ui_bridge.REPAIR_BACKUP_MARK == vsp.REPAIR_BACKUP_MARK


def test_a_file_in_use_keeps_the_result_and_is_written_later(tmp_path: Path, monkeypatch) -> None:
    records = [source("a")]
    session, path = session_for(tmp_path, records, records)
    before, real = path.read_bytes(), os.replace

    def held(src, dst):
        if Path(dst).name == path.name:
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(repair, "REPLACE_TRIES", 2)
    monkeypatch.setattr(repair.os, "replace", held)
    mark(session, "a")
    session.save()
    written = session.view()["writeback"]
    assert path.read_bytes() == before and item_of(session, "a")["status"] == "fixed"
    assert written["problems"][0]["reason"] == repair_writeback.BUSY and written["canRetry"] and not written["files"]
    assert not list(tmp_path.glob("*.tmp")) and b"div#new" in session.output("repaired")
    monkeypatch.setattr(repair.os, "replace", real)
    repair.Session(session.dir).sync()  # opened again
    assert contents(path) == ["div#new@html"] and len(backups(tmp_path)) == 1


@pytest.mark.skipif(os.name != "nt", reason="a read-only file can still be replaced elsewhere")
def test_a_read_only_file_is_not_forced(tmp_path: Path, monkeypatch) -> None:
    records = [source("a")]
    session, path = session_for(tmp_path, records, records)
    monkeypatch.setattr(repair, "REPLACE_TRIES", 2)
    os.chmod(path, 0o444)
    try:
        mark(session, "a")
        session.save()
        assert contents(path) == ["div#old@html"] and session.view()["writeback"]["problems"]
    finally:
        os.chmod(path, 0o666)


def test_without_a_backup_nothing_is_written(tmp_path: Path, monkeypatch) -> None:
    records = [source("a")]
    session, path = session_for(tmp_path, records, records)
    before = path.read_bytes()

    def no_room(file, mode="r", *args, **kwargs):
        if mode == "xb":
            raise OSError("disk full")
        return open(file, mode, *args, **kwargs)

    monkeypatch.setattr(repair_writeback, "open", no_room, raising=False)
    mark(session, "a")
    session.save()
    assert path.read_bytes() == before and not backups(tmp_path)
    assert session.view()["writeback"]["problems"] == [{"name": path.name, "reason": repair_writeback.NO_BACKUP}]


def test_a_stop_still_writes_what_was_fixed(tmp_path: Path, monkeypatch) -> None:
    records = [source("a"), source("b")]
    session, path = session_for(tmp_path, records, records)
    monkeypatch.setattr(repair, "FLUSH_SECONDS", 60)
    session._flushed = time.monotonic() + 3600  # the large files are not due for a long while
    controller = debug_engine.DebugController()
    worker = repair._Worker(session, controller, lambda _event: None, {}, None)
    item = item_of(session, "a")
    worker.succeed(item, {**session.record(item), "ruleContent": {"content": "div#new@html"}}, {"detail": {}})
    assert contents(path) == ["div#old@html"] * 2
    controller.cancel()
    assert session.run(controller, lambda _event: None) == "cancelled"
    assert contents(path) == ["div#new@html", "div#old@html"]


def test_an_older_repair_is_never_written(tmp_path: Path) -> None:
    records = [source("a")]
    session, path = session_for(tmp_path, records, records)
    (session.dir / repair.LOCATION_NAME).write_text(json.dumps({"inputPath": str(path)}), encoding="utf-8")
    before = path.read_bytes()
    mark(session, "a")
    session.save()
    reopened = repair.Session(session.dir)
    reopened.sync()
    shown = reopened.view()["writeback"]
    assert shown["old"] and not shown["canRetry"] and not shown["canRestore"] and not shown["problems"]
    for how in ({"manual": True}, {"restore": True}):
        assert repair_writeback.apply(reopened, **how) == repair_writeback.OLD
    assert path.read_bytes() == before and not backups(tmp_path) and b"div#new" in reopened.output("merged")


def test_a_file_that_is_not_plain_json_is_never_rewritten(tmp_path: Path, monkeypatch) -> None:
    records = [source("a")]
    monkeypatch.setattr(repair, "record_spans", lambda text, real=repair.record_spans: (
        None if text.startswith("//") else real(text)))
    monkeypatch.setattr(vsp, "load_sources_from_paths", lambda _paths: (records, []))
    session, path = session_for(tmp_path, records, records, "// note\n" + json.dumps(records))
    before = path.read_bytes()
    mark(session, "a")
    session.save()
    assert path.read_bytes() == before and not backups(tmp_path)
    assert session.view()["writeback"]["problems"][0]["reason"] == repair_writeback.NOT_PLAIN


def test_the_file_to_write_is_only_the_one_registered(tmp_path: Path) -> None:
    for name in ("..\\x.json", "../x.json", "sub/x.json", ""):
        assert repair_writeback._target({"inputPath": str(tmp_path), "folder": True}, name) is None


def written_once(tmp_path: Path, *extra: str) -> tuple:
    records = [source("a"), *map(source, extra)]
    session, path = session_for(tmp_path, records, records[:1])
    mark(session, "a")
    session.save()
    return session, path


def holding(monkeypatch, path: Path, first=None):
    """``os.replace`` onto ``path`` is refused (once, after ``first``, or always)."""
    real, count = os.replace, []

    def held(src, dst):
        if Path(dst).name == path.name and (first is None or not count):
            count.append(1)
            if first is not None:
                first()
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(repair, "REPLACE_TRIES", 2)
    monkeypatch.setattr(repair.os, "replace", held)


def test_what_the_user_saves_between_two_tries_is_not_lost(tmp_path: Path, monkeypatch) -> None:
    records = [source("a"), source("z")]
    session, path = session_for(tmp_path, records, records[:1])

    def user_saves() -> None:
        path.write_text(json.dumps([*records, source("mine")], ensure_ascii=False, indent=1), encoding="utf-8")

    holding(monkeypatch, path, first=user_saves)
    mark(session, "a")
    session.save()
    assert [r["bookSourceName"] for r in json.loads(path.read_text(encoding="utf-8"))] == ["a", "z", "mine"]
    assert contents(path)[0] == "div#new@html" and not list(tmp_path.glob("*.tmp"))


def test_a_restore_that_did_not_finish_says_so_and_is_tried_again(tmp_path: Path, monkeypatch) -> None:
    session, path = written_once(tmp_path)
    real = os.replace
    holding(monkeypatch, path)
    repair_writeback.apply(session, restore=True)
    shown = session.view()["writeback"]
    assert shown["restoreIncomplete"] and not shown["restored"] and not shown["canRetry"] and shown["canRestore"]
    assert shown["problems"] and shown["files"][0]["count"] == 1 and contents(path) == ["div#new@html"]
    monkeypatch.setattr(repair.os, "replace", real)
    session.save()
    assert contents(path) == ["div#new@html"]  # nothing happens by itself in between
    repair_writeback.apply(session, restore=True)
    shown = session.view()["writeback"]
    assert shown["restored"] and not shown["restoreIncomplete"] and contents(path) == ["div#old@html"]


def test_what_the_user_put_back_is_not_counted_and_not_listed_twice(tmp_path: Path) -> None:
    session, path = written_once(tmp_path)
    path.write_bytes(backups(tmp_path)[0].read_bytes())
    for _again in range(3):
        repair.Session(session.dir).sync()
    shown = repair.Session(session.dir).view()["writeback"]
    assert shown["edited"] == ["a"] and not shown["files"] and not shown["canRestore"] and not shown["canRetry"]
    assert contents(path) == ["div#old@html"]
    repair_writeback.apply(session, restore=True)  # already as it was
    assert session.view()["writeback"]["restored"] and not session.view()["writeback"]["edited"]


@pytest.mark.parametrize("name, reason", [(repair.CANDIDATES_NAME, repair_writeback.RECORDS_UNREADABLE),
                                          (repair_writeback.LEDGER_NAME, repair_writeback.LEDGER_UNREADABLE)])
def test_an_unreadable_record_of_the_repair_changes_nothing(tmp_path: Path, name: str, reason: str) -> None:
    session, path = written_once(tmp_path)
    (session.dir / name).write_text("{", encoding="utf-8")
    before = path.read_bytes()
    later = repair.Session(session.dir)
    later.sync()
    assert repair_writeback.apply(later, restore=True) == reason == repair_writeback.apply(later, manual=True)
    later.finalize()
    shown = later.view()["writeback"]
    assert shown["problems"][0]["reason"] == reason and not shown["canRestore"] and not shown["canRetry"]
    assert path.read_bytes() == before and (session.dir / name).read_text(encoding="utf-8") == "{"


def test_a_backup_cut_short_is_removed(tmp_path: Path, monkeypatch) -> None:
    records = [source("a")]
    session, path = session_for(tmp_path, records, records)
    before = path.read_bytes()
    other = tmp_path / ("in" + vsp.REPAIR_BACKUP_MARK + "19990101_000000.json")
    other.write_text("[]", encoding="utf-8")  # somebody else's: stays

    def full(_fd):
        raise OSError("disk full")

    mark(session, "a")
    monkeypatch.setattr(repair_writeback.os, "fsync", full)
    repair_writeback.apply(session)
    assert backups(tmp_path) == [other] and path.read_bytes() == before and not list(tmp_path.glob("*.tmp"))


def test_no_temporary_file_stays_after_any_failure(tmp_path: Path, monkeypatch) -> None:
    session, path = written_once(tmp_path)
    before = path.read_bytes()

    def broken(_src, dst):
        raise OSError("gone")

    monkeypatch.setattr(repair_writeback.os, "replace", broken)
    repair_writeback.apply(session, restore=True)
    assert path.read_bytes() == before and not list(tmp_path.glob("*.tmp"))


def test_one_repair_writes_a_file_at_a_time(tmp_path: Path) -> None:
    records = [source("a"), source("b")]
    first, path = session_for(tmp_path, records, records[:1])
    run = tmp_path / "output" / "run_20260101_000000"
    (run / repair.RUN_REPORT_NAME).write_text(json.dumps(
        {"summary": {}, "results": [failed(records[1], "content failed")]}), encoding="utf-8")
    second = repair.Session.create(run, path)
    held = repair_writeback.claim(first)  # A is running
    assert held
    mark(second, "b")
    second.save()  # opened as history meanwhile
    assert contents(path) == ["div#old@html"] * 2
    assert repair_writeback.apply(second, manual=True) == repair_writeback.ELSEWHERE
    mark(first, "a")
    first.save()
    assert contents(path) == ["div#new@html", "div#old@html"]
    for token in held:
        repair_writeback.release(token)
    second.sync()
    assert contents(path) == ["div#new@html"] * 2


def test_another_program_holding_the_lock_keeps_the_file_untouched(tmp_path: Path) -> None:
    records = [source("a")]
    session, path = session_for(tmp_path, records, records)
    code = ("import sys; sys.path.insert(0, sys.argv[1])\n"
            "from pathlib import Path\n"
            "from validator import repair_writeback as w\n"
            "assert w.acquire('other', Path(sys.argv[2]))\n"
            "print('held', flush=True); sys.stdin.readline()\n")
    child = subprocess.Popen([sys.executable, "-B", "-c", code, str(Path(repair.__file__).parents[1]),
                              os.path.realpath(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "held"
        mark(session, "a")
        session.save()
        assert contents(path) == ["div#old@html"]
    finally:
        child.communicate("\n", timeout=30)
    session.save()
    assert contents(path) == ["div#new@html"] and not list(tmp_path.glob("*.lock"))


def test_saving_from_two_threads_writes_once(tmp_path: Path) -> None:
    records = [source(str(n)) for n in range(8)]
    session, path = session_for(tmp_path, records, records)
    for record in records:
        mark(session, record["bookSourceName"])
    threads = [threading.Thread(target=session.save) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert contents(path) == ["div#new@html"] * 8 and len(backups(tmp_path)) == 1 and not session.unsaved


@pytest.mark.parametrize("lose", ["location", "file"])
def test_a_restore_that_cannot_find_its_file_is_never_called_done(tmp_path: Path, lose: str) -> None:
    session, path = written_once(tmp_path)
    if lose == "location":
        (session.dir / repair.LOCATION_NAME).unlink()
        reason = repair_writeback.LOST
    else:
        path.unlink()
        reason = repair_writeback.GONE
    repair_writeback.apply(session, restore=True)
    shown = session.view()["writeback"]
    assert shown["restoreIncomplete"] and not shown["restored"] and shown["canGiveUp"] and not shown["canRetry"]
    assert shown["problems"][0]["reason"] == reason
    assert repair_writeback.give_up(session) == ""
    shown = session.view()["writeback"]
    assert shown["dropped"] and not shown["restoreIncomplete"] and not shown["canRestore"] and not shown["canRetry"]
    session.save()
    assert not path.exists() if lose == "file" else contents(path) == ["div#new@html"]


def test_the_locks_are_taken_before_the_ledger_is_read(tmp_path: Path, monkeypatch) -> None:
    session, path = written_once(tmp_path)
    order: list[str] = []
    real_lock, real_read = repair_writeback.acquire, repair_writeback._ledger
    monkeypatch.setattr(repair_writeback, "acquire", lambda o, t: order.append(t.name) or real_lock(o, t))
    monkeypatch.setattr(repair_writeback, "_ledger", lambda s: order.append("read") or real_read(s))
    repair_writeback.apply(session)
    assert order[:3] == [repair_writeback.LEDGER_NAME, path.name, "read"]
    assert not repair_writeback._held


def test_a_held_file_is_said_and_written_once_it_is_free(tmp_path: Path) -> None:
    records = [source("a")]
    session, path = session_for(tmp_path, records, records)
    token = repair_writeback.acquire("another repair", Path(os.path.realpath(path)))
    mark(session, "a")
    session.save()
    assert session.view()["writeback"]["problems"] == [{"name": path.name, "reason": repair_writeback.ELSEWHERE}]
    assert repair_writeback.apply(session, restore=True) == repair_writeback.ELSEWHERE_RESTORE
    assert not session.view()["writeback"]["restored"]  # nothing was written, so nothing is "restored"
    repair_writeback.release(token)
    repair_writeback.apply(session, manual=True)
    assert contents(path) == ["div#new@html"] and not session.view()["writeback"]["problems"]


def test_an_unusable_lock_folder_is_named(tmp_path: Path, monkeypatch) -> None:
    records = [source("a")]
    session, path = session_for(tmp_path, records, records)
    (tmp_path / "temp").mkdir()
    (tmp_path / "temp" / repair_writeback.LOCK_DIR).write_text("in the way", encoding="utf-8")
    monkeypatch.setattr(repair_writeback.tempfile, "tempdir", str(tmp_path / "temp"))
    mark(session, "a")
    session.save()
    assert contents(path) == ["div#old@html"]
    assert session.view()["writeback"]["problems"] == [{"name": path.name, "reason": repair_writeback.LOCK_UNUSABLE}]
    assert repair_writeback.apply(session, manual=True) == repair_writeback.LOCK_UNUSABLE


def test_giving_up_keeps_the_files_that_are_still_there(tmp_path: Path) -> None:
    folder = tmp_path / "books"
    folder.mkdir()
    for name in "ab":
        (folder / f"{name}.json").write_text(json.dumps([source(name)]), encoding="utf-8")
    run, _path = workspace(tmp_path, [], [failed(source(n), "content failed") for n in "ab"])
    session = repair.Session.create(run, folder)
    for name in "ab":
        mark(session, name)
    session.save()
    (folder / "a.json").unlink()
    token = repair_writeback.acquire("another repair", Path(os.path.realpath(folder / "b.json")))
    repair_writeback.apply(session, restore=True)
    assert session.view()["writeback"]["canGiveUp"]
    assert repair_writeback.give_up(session) == ""
    shown = session.view()["writeback"]
    assert shown["dropped"] and shown["restoreIncomplete"] and shown["canRestore"] and not shown["canGiveUp"]
    assert [(f["name"], f["count"], bool(f["backup"])) for f in shown["files"]] == [("b.json", 1, True)]
    assert [p["name"] for p in shown["problems"]] == ["b.json"]
    repair_writeback.release(token)
    repair_writeback.apply(session, restore=True)
    assert contents(folder / "b.json") == ["div#old@html"] and session.view()["writeback"]["restored"]
