"""R332, the optional step (make the source again) and what it may replace.  Local fixture sites only;
the verification window is played by ``FakeWindow``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from maker_fixture_site import Guard
from test_repair import failed, work, workspace
from test_source_maker_verify import FakeWindow, _allow_loopback, sites  # noqa: F401
from validator import debug_engine, repair, repair_extra
from validator import source_maker as sm


@pytest.fixture(autouse=True)
def quick_maker(monkeypatch):
    monkeypatch.setattr(sm, "DEFAULT_INTERVAL", 0.0)


def good_source(site) -> dict:
    result = sm.make_source(site.base + "/", interval=0)
    assert result["status"] == "pass", result["problems"]
    return result["source"]


def broken(source: dict, **extra) -> dict:
    """An old record whose content rule no longer matches, with the identity an import keys on."""
    return {**source, "bookSourceName": "旧名字", "bookSourceGroup": "我的分组", "customOrder": 5, "weight": 3,
            "bookSourceUrl": source["bookSourceUrl"] + "/", "ruleContent": {"content": "div#gone@html"}, **extra}


def one(tmp_path: Path, record: dict, **options):
    run, path = workspace(tmp_path, [record], [failed(record, "content failed")])
    session = repair.Session.create(run, path)
    events: list = []
    work(session, events=events, interval=0, **options)
    return session, session.view()["items"][0], events


def test_made_again_keeps_the_identity_and_is_checked_as_saved(tmp_path, sites) -> None:
    old = broken(good_source(sites.start("table")))
    session, item, _events = one(tmp_path, old)
    assert item["status"] == "fixed", item
    assert item["steps"] == ["查找修复建议", "从网站重新生成", "检查要保存的书源"] and item["checks"]["chapters"] > 0
    saved = json.loads((session.dir / repair.REPAIRED_NAME).read_text(encoding="utf-8"))[0]
    for key in ("bookSourceUrl", "bookSourceName", "bookSourceGroup", "customOrder", "weight"):
        assert saved[key] == old[key], key
    assert debug_engine.validate_one(saved, source_timeout=20)["passed"]
    assert json.loads((session.dir / repair.MERGED_NAME).read_text(encoding="utf-8")) == [saved]


def test_a_source_that_signed_in_is_not_replaced_until_chosen(tmp_path, sites) -> None:
    old = broken(good_source(sites.start("table")), loginUrl="http://127.0.0.1:9/login",
                 header='{"Cookie": "sid=VERYSECRET"}', jsLib="function VERYSECRET(){}")
    session, item, events = one(tmp_path, old)
    assert item["status"] == "partial" and repair_extra.LOGIN_LOST in item["reason"], item
    read = lambda name: json.loads((session.dir / name).read_text(encoding="utf-8"))  # noqa: E731
    assert read(repair.REPAIRED_NAME) == [] and read(repair.MERGED_NAME) == [old]
    text = (session.dir / repair.REPORT_NAME).read_text(encoding="utf-8") + json.dumps(events, ensure_ascii=False)
    assert "VERYSECRET" not in text
    session.select([item["index"]])
    saved = read(repair.REPAIRED_NAME)[0]
    assert not any(key in saved for key in ("loginUrl", "jsLib")) and "VERYSECRET" not in json.dumps(saved)
    assert read(repair.MERGED_NAME) == [saved]
    session.select([])
    assert read(repair.MERGED_NAME) == [old]


@pytest.mark.parametrize("drop, note", [("searchUrl", "新书源没有搜索"), ("exploreUrl", "新书源没有发现")])
def test_a_new_source_that_lost_search_or_discovery_is_only_part(tmp_path, sites, monkeypatch, drop, note) -> None:
    good = good_source(sites.start("table"))
    assert good["searchUrl"] and good["exploreUrl"]
    real = sm.make_source

    def lesser(*args, **kwargs):
        result = real(*args, **kwargs)
        result["source"] = {**result["source"], drop: ""}
        return result

    monkeypatch.setattr(sm, "make_source", lesser)
    session, item, _events = one(tmp_path, broken(good))
    assert item["status"] == "partial" and note in item["reason"], item
    assert json.loads((session.dir / repair.REPAIRED_NAME).read_text(encoding="utf-8")) == []


def test_what_passes_only_under_the_new_address_is_saved_under_it(tmp_path, sites, monkeypatch) -> None:
    good = good_source(sites.start("table"))
    real = debug_engine.validate_one
    old = broken(good)

    def refuses_the_old_address(record, **options):
        result = real(record, **options)
        if record["bookSourceUrl"] == old["bookSourceUrl"]:
            result = {**result, "passed": False}
        return result

    monkeypatch.setattr(debug_engine, "validate_one", refuses_the_old_address)
    session, item, _events = one(tmp_path, old)
    saved = json.loads((session.dir / repair.REPAIRED_NAME).read_text(encoding="utf-8"))[0]
    assert item["status"] == "fixed" and saved["bookSourceUrl"] == good["bookSourceUrl"]
    assert any("新的一条" in text for text in item["notes"])


def test_a_site_that_moved_is_a_new_entry() -> None:
    old = {"bookSourceUrl": "http://old.example.test", "bookSourceName": "甲", "enabled": False, "enabledExplore": False}
    made = {"bookSourceUrl": "https://new.example.test", "bookSourceName": "x", "enabled": True, "enabledExplore": True}
    record, moved = repair_extra.keep_identity(old, made)
    assert moved and record["bookSourceUrl"] == made["bookSourceUrl"] and record["bookSourceName"] == "甲"
    assert record["enabled"] is False and record["enabledExplore"] is False
    same, moved = repair_extra.keep_identity(old, {**made, "bookSourceUrl": "https://www.old.example.test"})
    assert not moved and same["bookSourceUrl"] == old["bookSourceUrl"]


def test_other_kinds_of_source_are_not_made_again(tmp_path, sites) -> None:
    old = broken(good_source(sites.start("table")), bookSourceType=1)
    _session, item, _events = one(tmp_path, old)
    assert item["status"] == "failed" and "从网站重新生成" not in item["steps"]


def test_a_site_that_wants_the_user_waits_and_holds_nothing_up(tmp_path, sites) -> None:
    open_site, guard = sites.start("table"), Guard("table")
    walled = sites.serve(guard)
    easy = broken(good_source(open_site))
    hard = {**easy, "bookSourceName": "要验证的", "bookSourceUrl": walled.base + "/"}
    run, path = workspace(tmp_path, [hard, easy], [failed(hard, "network error: http 403"),
                                                   failed(easy, "content failed")])
    assert [g["id"] for g in repair.plan(run, path)["groups"]] == ["rules", "denied"]
    session = repair.Session.create(run, path)
    events: list = []
    work(session, events=events, interval=0)
    items = {item["name"]: item for item in session.view()["items"]}
    assert items["要验证的"]["status"] == "wait" and items["旧名字"]["status"] == "fixed", items
    assert guard.verified == 0 and not any(e["kind"].startswith("make.") for e in events)  # nothing popped up

    window = FakeWindow(guard)
    session.run(debug_engine.DebugController(), events.append, options={"interval": 0, "sourceTimeout": 20},
                verify_index=items["要验证的"]["index"], verification=window)
    item = {i["name"]: i for i in session.view()["items"]}["要验证的"]
    assert window.prompts and item["status"] == "partial", item
    assert repair_extra.VERIFIED_NOTE in item["reason"]  # the app will have to verify: not replaced by itself
    text = (session.dir / repair.REPORT_NAME).read_text(encoding="utf-8")
    assert not any(secret in text for secret in guard.secrets)

    again = repair.Session.create(run, path)
    work(again, interval=0)
    index = next(i["index"] for i in again.view()["items"] if i["status"] == "wait")
    again.run(debug_engine.DebugController(), events.append, options={"interval": 0},
              verify_index=index, verification=FakeWindow(guard, give_up=True))
    assert {i["index"]: i["status"] for i in again.view()["items"]}[index] == "wait"  # closed: still waiting


def test_a_new_source_of_another_kind_is_only_part(tmp_path, sites, monkeypatch) -> None:
    good = good_source(sites.start("table"))
    real = sm.make_source

    def other_kind(*args, **kwargs):
        result = real(*args, **kwargs)
        result["source"] = {**result["source"], "bookSourceType": 2}
        return result

    monkeypatch.setattr(sm, "make_source", other_kind)
    monkeypatch.setattr(debug_engine, "validate_one", lambda record, **_options: {"passed": True, "detail": {}})
    session, item, _events = one(tmp_path, broken(good, searchUrl="", exploreUrl=""))
    assert item["status"] == "partial" and "书源类型和原来不同" in item["reason"], item
    assert json.loads((session.dir / repair.REPAIRED_NAME).read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("old_address, kept", [
    ("http://a.example.test/x", True),
    ("https://a.example.test", False),  # another protocol
    ("http://www.a.example.test", False),  # another host name
])
def test_without_a_second_check_the_old_address_needs_the_same_protocol_and_host(
        tmp_path, monkeypatch, old_address: str, kept: bool) -> None:
    made = {"bookSourceUrl": "http://a.example.test", "bookSourceName": "新", "bookSourceType": 0,
            "loginUrl": "http://a.example.test/login"}
    monkeypatch.setattr(sm, "make_source", lambda *_a, **_k: {"status": "pass", "usable": True, "source": dict(made)})
    old = {"bookSourceUrl": old_address, "bookSourceName": "旧", "bookSourceType": 0}
    run, path = workspace(tmp_path, [old], [failed(old, "network error: http 403")])
    session = repair.Session.create(run, path)
    work(session, interval=0)
    item = session.view()["items"][0]
    saved = session.candidates[item["index"]]
    assert saved["bookSourceUrl"] == (old_address if kept else made["bookSourceUrl"]), item
    assert any("新的一条" in note for note in item["notes"]) is (not kept)
