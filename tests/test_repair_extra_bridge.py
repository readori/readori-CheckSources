"""R332, the whole way through the bridge with the optional step there.  Local fixture sites only; the
verification window is played by ``FakeWindow``."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from maker_fixture_site import Guard
from test_repair import failed, workspace
from test_repair_extra import broken, good_source, quick_maker  # noqa: F401
from test_source_maker_verify import BridgeWindow, _allow_loopback, bridge_for, poll_until, sites  # noqa: F401
from test_ui_bridge import Dialogs
from validator import repair, repair_extra


def done_event(event) -> bool:
    return event.get("ch") == "repair" and event.get("type") in ("done", "exit")


def bridged(tmp_path, sites, bridge_for, records_for, window):
    bridge = bridge_for(window)
    bridge.dialogs = Dialogs()
    records, results = records_for()
    run, path = workspace(tmp_path, records, results)
    bridge._run_dirs.add(__import__("ui_bridge")._key(run))
    bridge._allow_input(path)
    bridge._output_dirs.add(__import__("ui_bridge")._key(run.parent))
    return bridge, run, path


def test_bridge_repairs_saves_and_lists_it_in_history(tmp_path, sites, bridge_for) -> None:
    site = sites.start("table")

    def records():
        old = broken(good_source(site))
        return [old], [failed(old, "content failed")]

    bridge, run, path = bridged(tmp_path, sites, bridge_for, records, BridgeWindow(Guard("table")))
    before = path.read_bytes()
    assert bridge.repair_plan(str(run), str(path))["total"] == 1
    assert bridge.repair_plan(str(tmp_path), str(path))["error"] and bridge.repair_plan(str(run), "x")["error"]
    assert bridge.rpc_send(1, "repair", {"dir": str(run)})["error"]  # not a request the page may make
    started = bridge.repair_start(str(run), str(path), ["rules"])
    events: list = []
    done = poll_until(bridge, events, done_event)
    assert done["status"] == "done", done
    view = bridge.repair_view(started["dir"])
    assert view["counts"]["fixed"] == 1 and not view["running"]
    bridge.dialogs.save = str(path)
    assert bridge.repair_save(started["dir"], "merged")["error"]  # never over the input
    bridge.dialogs.save = str(tmp_path / "saved.json")
    assert bridge.repair_save(started["dir"], "merged") == str(tmp_path / "saved.json")
    assert path.read_bytes() == Path(view["merged"]).read_bytes() != before  # written back by itself (R336)
    assert view["writeback"]["files"][0]["count"] == 1 and view["writeback"]["files"][0]["backup"]
    restored = bridge.repair_restore(started["dir"])
    assert path.read_bytes() == before and restored["writeback"]["restored"] and restored["writeback"]["canRetry"]
    assert bridge.repair_view(started["dir"])["writeback"]["restored"] and path.read_bytes() == before
    assert bridge.repair_write(started["dir"])["writeback"]["canRestore"] and path.read_bytes() != before
    assert bridge.repair_restore(str(tmp_path))["error"] and bridge.repair_write(str(tmp_path))["error"]
    history = bridge.history_list(str(run.parent))
    assert [(e.get("kind"), e["passed"], e["total"], e["pending"]) for e in history if e.get("kind")] == [
        ("repair", 1, 1, 0)]
    assert bridge.repair_view(str(tmp_path))["error"]


@pytest.mark.parametrize("how", ["crash", "stop", "shutdown"])
def test_a_repair_cut_short_is_continued(tmp_path, sites, bridge_for, how: str) -> None:
    def slow(inner, method, path, query, body):
        time.sleep(0.05)
        return inner(method, path, query, body)

    site, slow_site = sites.start("table"), sites.wrapped("table", slow)

    def records():
        old = broken(good_source(site))
        other = {**old, "bookSourceName": "慢的", "bookSourceUrl": slow_site.base + "/"}
        return [old, other], [failed(old, "content failed"), failed(other, "content failed")]

    bridge, run, path = bridged(tmp_path, sites, bridge_for, records, BridgeWindow(Guard("table")))
    started = bridge.repair_start(str(run), str(path), None)
    events: list = []
    poll_until(bridge, events, lambda e: e.get("event", {}).get("item", {}).get("status") == "fixed")
    assert "修复" in bridge.busy()
    if how == "crash":
        bridge._repair.process.kill()
        poll_until(bridge, events, done_event)
    elif how == "stop":
        bridge.repair_stop()
        assert poll_until(bridge, events, done_event)["status"] == "cancelled"
    else:
        bridge.shutdown()
    view = repair.Session(started["dir"]).view()
    assert view["counts"]["fixed"] >= 1 and view["counts"]["fixed"] + view["counts"]["pending"] == 2, view["counts"]
    if how != "shutdown" and view["counts"]["pending"]:
        assert bridge.repair_resume(started["dir"]) == {"dir": started["dir"]}
        events.clear()
        poll_until(bridge, events, done_event)
        assert bridge.repair_view(started["dir"])["counts"]["pending"] == 0


def test_bridge_verification_of_a_waiting_source(tmp_path, sites, bridge_for) -> None:
    guard = Guard("table")
    walled = sites.serve(guard)
    window = BridgeWindow(guard)

    def records():
        old = {"bookSourceName": "要验证的", "bookSourceUrl": walled.base + "/", "searchUrl": "", "bookSourceType": 0}
        return [old], [failed(old, "network error: http 403", "invalid")]

    bridge, run, path = bridged(tmp_path, sites, bridge_for, records, window)
    started = bridge.repair_start(str(run), str(path), None)
    events: list = []
    poll_until(bridge, events, done_event)
    item = bridge.repair_view(started["dir"])["items"][0]
    assert item["status"] == "wait" and not window.calls and guard.verified == 0
    assert bridge.repair_verify(started["dir"], 99)["error"]
    events.clear()
    assert bridge.repair_verify(started["dir"], item["index"]) == {"dir": started["dir"]}
    poll_until(bridge, events, lambda e: e.get("event", {}).get("kind") == "make.verify")
    assert not window.calls  # still nothing on screen until the user asks
    assert bridge.verify_continue()["error"]
    assert bridge.verify_open() == {}
    window.verify()  # the user passes it in the window
    assert bridge.verify_continue() == {}
    done = poll_until(bridge, events, done_event)
    assert done["status"] == "done" and window.calls[:2] == ["show", "hide"] and not window.is_open, window.calls
    assert bridge.repair_view(started["dir"])["items"][0]["status"] == "partial"
    assert not any(secret in json.dumps(events, ensure_ascii=False) for secret in guard.secrets)


def test_two_starts_at_once_make_one_folder(tmp_path, sites, bridge_for, monkeypatch) -> None:
    def records():
        old = broken(good_source(sites.start("table")))
        return [old], [failed(old, "content failed")]

    bridge, run, path = bridged(tmp_path, sites, bridge_for, records, BridgeWindow(Guard("table")))
    real = repair.Session.create
    entered, release = threading.Event(), threading.Event()

    def slow(*args, **kwargs):
        entered.set()
        release.wait(20)
        return real(*args, **kwargs)

    monkeypatch.setattr(repair.Session, "create", slow)
    answers: list = []
    first = threading.Thread(target=lambda: answers.append(bridge.repair_start(str(run), str(path), None)))
    first.start()
    assert entered.wait(20)
    assert bridge.repair_start(str(run), str(path), None)["error"]
    release.set()
    first.join(20)
    assert answers[0]["dir"] and len(list(run.parent.glob("repair_*"))) == 1
    poll_until(bridge, [], done_event)


def test_saving_never_overwrites_anything_in_an_input_folder(tmp_path, sites, bridge_for) -> None:
    def records():
        old = broken(good_source(sites.start("table")))
        return [old], [failed(old, "content failed")]

    bridge, run, _file = bridged(tmp_path, sites, bridge_for, records, BridgeWindow(Guard("table")))
    folder = tmp_path / "books"
    (folder / "sub").mkdir(parents=True)
    (folder / "sub" / "one.json").write_bytes(_file.read_bytes())
    bridge._allow_input(folder)
    started = bridge.repair_start(str(run), str(folder), None)
    poll_until(bridge, [], done_event)
    bridge.dialogs.save = str(folder / "sub" / "one.json")
    assert bridge.repair_save(started["dir"], "merged")["error"]
    bridge._inputs.clear()  # a later session: the repair itself still knows where it came from
    assert bridge.repair_save(started["dir"], "merged")["error"]
    assert (folder / "sub" / "one.json").read_bytes() == _file.read_bytes()
    bridge.dialogs.save = str(folder / "new.json")  # a new file there harms nothing
    assert bridge.repair_save(started["dir"], "merged") == str(folder / "new.json")


def test_a_result_file_in_use_is_never_saved_old(tmp_path, bridge_for, monkeypatch) -> None:
    old = {"bookSourceName": "甲", "bookSourceUrl": "http://a.example.test", "bookSourceType": 0}
    bridge, run, path = bridged(tmp_path, None, bridge_for, lambda: ([old], [failed(old, "content failed")]),
                                BridgeWindow(Guard("table")))
    session = repair.Session.create(run, path)
    bridge._run_dirs.add(__import__("ui_bridge")._key(session.dir))
    assert "inputPath" not in (session.dir / repair.REPORT_NAME).read_text(encoding="utf-8")
    assert session.input_path() == str(path)
    item = session.state["items"][0]
    session.candidates[item["index"]] = {**old, "weight": 7}
    item["status"] = "fixed"
    real = repair.os.replace

    def held(source, target):
        if Path(target).name == repair.MERGED_NAME:
            raise PermissionError("in use")
        real(source, target)

    monkeypatch.setattr(repair, "REPLACE_TRIES", 2)
    monkeypatch.setattr(repair.os, "replace", held)
    session.finalize()
    assert session.unsaved and "weight" not in (session.dir / repair.MERGED_NAME).read_text(encoding="utf-8")
    later = (session.dir / repair.REPORT_NAME).stat().st_mtime_ns + 10 ** 9
    os.utime(session.dir / repair.MERGED_NAME, ns=(later, later))  # file times say nothing about which is newer
    view = bridge.repair_view(str(session.dir))
    assert view["outputError"] and view["merged"] == "" and view["counts"]["fixed"] == 1
    for which in ("merged", "repaired"):
        bridge.dialogs.save = str(tmp_path / (which + "-saved.json"))
        assert bridge.repair_save(str(session.dir), which) == bridge.dialogs.save
        assert json.loads(Path(bridge.dialogs.save).read_text(encoding="utf-8"))[0]["weight"] == 7
    monkeypatch.setattr(repair.os, "replace", real)
    view = bridge.repair_view(str(session.dir))
    assert "outputError" not in view and "weight" in Path(view["merged"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("kind, same", [("0", True), (None, True), (0, True), ("2", False)])
def test_the_type_is_compared_as_a_number(kind, same: bool) -> None:
    losses = repair_extra.losses({"bookSourceType": kind}, {"bookSourceType": 0})
    assert ("书源类型和原来不同" not in losses) is same
