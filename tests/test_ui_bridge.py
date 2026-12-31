"""Backend of the web window (``ui_bridge.py``): the guard rails with a fake child, then the real validator, rpc
service and maker against the local fixture sites.  No window is opened."""

from __future__ import annotations

import json
import sys
import textwrap
import time
from pathlib import Path
from typing import Any, Callable

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import debug_fixture_site  # noqa: E402
import ui_bridge  # noqa: E402
from ui_bridge import API_METHODS, Bridge, api_functions, count_sources  # noqa: E402

FAKE_CHILD = textwrap.dedent(
    """
    import json, sys, time
    args = sys.argv[1:]
    if args == ["rpc"]:
        print(json.dumps({"ready": True}), flush=True)
        for line in sys.stdin:
            request = json.loads(line)
            method = request["method"]
            if method == "crash":
                sys.exit(7)
            if method == "debug":
                print(json.dumps({"id": request["id"], "result": {"started": True}}), flush=True)
                continue
            print(json.dumps({"id": request["id"], "result": {"method": method, "params": request["params"]}}), flush=True)
    else:
        print("ARGS " + json.dumps(args), flush=True)
        print("Loaded 2 records from 1 file(s), 2 unique source URLs", flush=True)
        if "--limit" in args:
            time.sleep(60)
        report = args[args.index("--report-path") + 1]
        source = args[args.index("--input") + 1]
        with open(report, "w", encoding="utf-8") as handle:
            json.dump({"summary": {"uniqueSourceGroups": 2, "sourceGroupsPassed": 1, "inputFiles": [source]},
                       "results": [{"bookSourceName": "甲", "ok": True, "rules": "SECRET", "error": "x" * 900}],
                       "passedSources": [{"ruleSearch": "SECRET"}]}, handle)
        print("Progress: 2/2, passed=1, stage=quick-scan", flush=True)
    """
)


class Dialogs:
    """Stands in for the native dialogs: answers with whatever the test put there."""

    def __init__(self) -> None:
        self.file: str | None = None
        self.folder: str | None = None
        self.save: str | None = None

    def open_file(self) -> str | None:
        return self.file

    def open_folder(self, title: str = "") -> str | None:
        return self.folder

    def save_file(self, default_name: str) -> str | None:
        return self.save


def make(tmp_path: Path, child: Callable[[], list[str]] | None = None, **options: Any) -> tuple[Bridge, Dialogs, list]:
    if child is None:
        script = tmp_path / "fake_cli.py"
        script.write_text(FAKE_CHILD, encoding="utf-8")
        child = lambda: [sys.executable, "-u", str(script)]  # noqa: E731
    dialogs, opened = Dialogs(), []
    bridge = Bridge(child_command=child, app_dir=tmp_path / "app", settings_path=tmp_path / "settings.json",
                    dialogs=dialogs, opener=opened.append, clipboard=opened.append, **options)
    return bridge, dialogs, opened


def wait_for(bridge: Bridge, found: Callable[[dict], bool], seconds: float = 90) -> tuple[dict, list[dict]]:
    """Poll like the page does until an event matches; returns it and everything seen."""
    seen: list[dict] = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for event in bridge.poll():
            seen.append(event)
            if found(event):
                return event, seen
        time.sleep(0.05)
    raise AssertionError(f"no such event; last ones: {seen[-8:]}")


def batch_exit(event: dict) -> bool:
    return event["ch"] == "batch" and event["type"] == "exit"


def rpc_message(request_id: int, key: str) -> Callable[[dict], bool]:
    return lambda e: e["ch"] == "rpc" and e["type"] == "msg" and e["message"].get("id") == request_id and key in e["message"]


@pytest.fixture
def source_file(tmp_path: Path) -> Path:
    path = tmp_path / "书源.json"
    path.write_text("\ufeff" + json.dumps([{"bookSourceUrl": "a"}, {"bookSourceUrl": "b"}]), encoding="utf-8")
    return path


def test_the_functions_handed_to_the_page_are_the_contract_and_nothing_else(tmp_path: Path) -> None:
    contract = (ROOT / "ui" / "bridge.js").read_text(encoding="utf-8")
    listed = contract.split("const METHODS = [", 1)[1].split("];", 1)[0]
    assert tuple(part.strip().strip('"') for part in listed.split(",") if part.strip()) == API_METHODS
    bridge, _, _ = make(tmp_path)
    assert [f.__name__ for f in api_functions(bridge)] == list(API_METHODS)
    broken = dict(zip(API_METHODS, api_functions(bridge)))["batch_start"]
    assert "error" in broken({"options": 1}, "too", "many")


def test_settings_keep_only_known_keys_and_chosen_places(tmp_path: Path, source_file: Path) -> None:
    bridge, dialogs, _ = make(tmp_path)
    dialogs.file = str(source_file)
    picked = bridge.pick_input("file")
    assert picked["count"] == 2 and picked["kind"] == "file" and picked["name"] == "书源.json"
    bridge.settings_set({"theme": "dark", "navCollapsed": True, "evil": 1, "outputDir": str(tmp_path / "elsewhere"),
                         "recent": [dict(picked, rules="SECRET"), {"path": "C:\\Windows\\win.ini"}],
                         "options": {"workers": 999, "rounds": "x", "appVersion": "9"}})
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert set(saved) == {"theme", "navCollapsed", "recent", "options"}
    assert [entry["path"] for entry in saved["recent"]] == [str(source_file)] and "rules" not in saved["recent"][0]
    assert saved["options"]["workers"] == 64 and saved["options"]["rounds"] == 1
    assert "appVersion" not in saved["options"]
    # a later start still trusts what is in the file
    again, _, _ = make(tmp_path)
    assert again.inspect_input(str(source_file))["count"] == 2
    assert "error" in again.inspect_input(str(tmp_path / "settings.json"))


def test_the_page_cannot_name_files_of_its_own(tmp_path: Path, source_file: Path) -> None:
    bridge, dialogs, opened = make(tmp_path)
    outside = str(tmp_path)
    assert "error" in bridge.open_folder(outside)
    assert "error" in bridge.batch_start({"input": str(source_file), "options": {}})
    assert "error" in bridge.report_load(outside)
    assert "error" in bridge.history_list(outside)
    assert "error" in bridge.rpc_send(1, "load", {"path": str(source_file)})
    assert "error" in bridge.rpc_send(2, "export", {"path": str(tmp_path / "out.json")})
    dialogs.save = str(tmp_path / "out.json")
    bridge.pick_save("fixed.json")
    assert "error" in bridge.rpc_send(3, "export", {"path": dialogs.save, "reportPath": str(tmp_path / "a" / "b.json")})
    assert bridge.rpc_send(4, "export", {"path": dialogs.save, "reportPath": str(tmp_path / "fix-report.json")}) == {}
    bridge.shutdown()
    dialogs.save = None
    assert bridge.save_text("..\\..\\x.txt", "a") is None
    dialogs.save = str(tmp_path / "log.txt")
    assert bridge.save_text("log.txt", "内容") == dialogs.save
    assert (tmp_path / "log.txt").read_text(encoding="utf-8") == "内容"
    assert "error" in bridge.made_store("[]")  # no maker in this build
    bridge.copy_text("abc")
    assert opened == ["abc"]


def test_batch_report_history_and_folder(tmp_path: Path, source_file: Path) -> None:
    bridge, dialogs, opened = make(tmp_path)
    dialogs.file = str(source_file)
    bridge.pick_input("file")
    started = bridge.batch_start({"input": str(source_file), "options": {"workers": 3, "rounds": 2, "limit": 0}})
    run_dir = Path(started["runDir"])
    assert run_dir.parent == tmp_path / "app" / "output" and run_dir.name.startswith("run_")
    done, seen = wait_for(bridge, batch_exit)
    assert done["code"] == 0
    lines = [e["line"] for e in seen if e.get("type") == "line"]
    args = json.loads(lines[0][5:])
    assert args[args.index("--workers") + 1] == "3" and args[args.index("--rounds") + 1] == "2"
    assert "--no-mirror" in args and "--limit" not in args
    loaded = bridge.report_load(str(run_dir))
    assert "SECRET" not in json.dumps(loaded, ensure_ascii=False)
    assert len(loaded["report"]["results"][0]["error"]) == 180
    runs = bridge.history_list(str(run_dir.parent))
    assert runs[0]["complete"] and runs[0]["total"] == 2 and runs[0]["passed"] == 1
    assert runs[0]["inputName"] == "书源.json" and runs[0]["startedAt"][:2] == "20"
    assert bridge.open_folder(str(run_dir)) == {} and opened == [str(run_dir)]


def test_closing_asks_while_rule_changes_are_not_saved(tmp_path: Path, source_file: Path) -> None:
    bridge, dialogs, _ = make(tmp_path)
    dialogs.file = str(source_file)
    bridge.pick_input("file")
    assert bridge.mark_unsaved("maker", True) == {} and bridge.mark_unsaved("workbench", True) == {}
    assert "没有保存" in bridge.busy()
    bridge.mark_unsaved("maker", False)
    assert "没有保存" in bridge.busy()
    assert "runDir" in bridge.batch_start({"input": str(source_file), "options": {"limit": 1}})
    assert "验证仍在进行" in bridge.busy() and "没保存" in bridge.busy()
    bridge.batch_stop()
    wait_for(bridge, batch_exit, 30)
    bridge.mark_unsaved("workbench", False)
    assert not bridge.busy()
    bridge.mark_unsaved("maker", True)
    bridge.info()  # the page was loaded again: its changes are gone already
    assert not bridge.busy()
    bridge.shutdown()


def test_stopping_and_closing_end_the_children(tmp_path: Path, source_file: Path) -> None:
    bridge, dialogs, _ = make(tmp_path)
    dialogs.file = str(source_file)
    bridge.pick_input("file")
    assert not bridge.busy()
    request = {"input": str(source_file), "options": {"limit": 1}}
    assert "runDir" in bridge.batch_start(request)
    assert "验证仍在进行" in bridge.busy()
    assert "error" in bridge.batch_start(request)
    bridge.batch_stop()
    done, _ = wait_for(bridge, batch_exit, 30)
    assert done["code"] != 0 and not bridge.busy()
    bridge.batch_start(request)
    assert bridge.rpc_send(1, "debug", {}) == {}
    wait_for(bridge, rpc_message(1, "result"))
    child, batch = bridge._rpc.process, bridge._batch
    bridge.shutdown()
    bridge.shutdown()
    child.wait(timeout=20)
    batch.wait(timeout=20)
    assert not bridge.busy()


def test_a_dead_rpc_child_is_reported_then_the_next_request_works(tmp_path: Path) -> None:
    bridge, _, _ = make(tmp_path)
    assert bridge.rpc_send(1, "crash", {}) == {}
    bridge._rpc.process.wait(timeout=30)
    assert "error" in bridge.rpc_send(2, "ping", {})  # the page has not heard of the exit yet
    _, seen = wait_for(bridge, lambda e: e["ch"] == "rpc" and e["type"] == "exit")
    assert [e["code"] for e in seen if e.get("type") == "exit"] == [7]
    assert bridge._rpc.process is None
    assert bridge.rpc_send(3, "ping", {}) == {}  # the first request after the exit starts a new child
    wait_for(bridge, rpc_message(3, "result"))
    assert not any(e.get("type") == "exit" for e in bridge.poll())
    old = bridge._rpc.process
    assert bridge.rpc_restart() == {} and bridge._rpc.process is not old
    old.wait(timeout=20)
    bridge.shutdown()


def test_an_exit_the_page_already_polled_needs_no_retry(tmp_path: Path) -> None:
    bridge, _, _ = make(tmp_path)
    bridge.rpc_send(1, "crash", {})
    wait_for(bridge, lambda e: e["ch"] == "rpc" and e["type"] == "exit")
    assert bridge.rpc_send(2, "ping", {}) == {}
    wait_for(bridge, rpc_message(2, "result"))
    bridge.shutdown()


def test_settings_of_the_wrong_type_fall_back_to_defaults(tmp_path: Path) -> None:
    for text in ('{"recent": 5, "options": [1], "theme": 3, "outputDir": 7, "navCollapsed": "yes", "preset": {}}',
                 '{"recent": "abc"}', '{"recent": [1, null, {"path": 2}, {"path": "x"}]}',
                 '{"options": {"workers": "many", "limit": null}}', "[]", "not json"):
        (tmp_path / "settings.json").write_text(text, encoding="utf-8")
        bridge, _, _ = make(tmp_path)
        settings = bridge.settings_get()
        assert settings.get("recent", []) == [] and "theme" not in settings and "outputDir" not in settings, text
        assert settings.get("options", {}).get("workers", 8) == 8
        assert bridge.settings_set({"theme": "dark", "logOpen": True}) == {}
        assert make(tmp_path)[0].settings_get()["logOpen"] is True


def finished_run(bridge: Bridge, request: dict) -> Path:
    run_dir = Path(bridge.batch_start(request)["runDir"])
    done, _ = wait_for(bridge, batch_exit)
    assert done["code"] == 0
    return run_dir


def rewrite_inputs(run_dir: Path, files: list[Path]) -> None:
    report = json.loads((run_dir / "validation_report.json").read_text(encoding="utf-8"))
    report["summary"]["inputFiles"] = [str(f) for f in files]
    (run_dir / "validation_report.json").write_text(json.dumps(report), encoding="utf-8")


def test_history_remembers_the_folder_that_was_picked(tmp_path: Path) -> None:
    folder = tmp_path / "我的书源"
    (folder / "sub").mkdir(parents=True)
    files = [folder / "a.json", folder / "sub" / "b.json"]
    for path in files:
        path.write_text('[{"bookSourceUrl": "x"}]', encoding="utf-8")
    bridge, dialogs, _ = make(tmp_path)
    dialogs.folder = str(folder)
    bridge.pick_input("folder")
    run_dir = finished_run(bridge, {"input": str(folder), "options": {}})
    assert json.loads((run_dir / "input.json").read_text(encoding="utf-8")) == {"input": str(folder)}
    rewrite_inputs(run_dir, files)

    later, _, _ = make(tmp_path)  # another start: nothing chosen yet, only what is on disk
    assert later.history_list(str(run_dir.parent))[0]["inputName"] == "我的书源"
    assert later.report_load(str(run_dir))["input"] == str(folder)
    assert later.inspect_input(str(folder))["count"] == 1  # as the engine reads a folder: its *.json
    # an older run without input.json: the folder that holds the files
    (run_dir / "input.json").unlink()
    assert later.report_load(str(run_dir))["input"] == str(folder)

    # input.json is only a note: it cannot reach anything the run or the user did not
    secret = tmp_path / "secret"
    secret.mkdir()
    for named in (secret, tmp_path, Path(tmp_path.anchor)):
        (run_dir / "input.json").write_text(json.dumps({"input": str(named)}), encoding="utf-8")
        fresh, _, _ = make(tmp_path)
        fresh.history_list(str(run_dir.parent))
        assert fresh.report_load(str(run_dir))["input"] == str(folder)
        assert "error" in fresh.inspect_input(str(named))
    (run_dir / "input.json").write_text("[1", encoding="utf-8")
    assert later.report_load(str(run_dir))["input"] == str(folder)
    # nothing left to point at: the user is asked again
    rewrite_inputs(run_dir, [tmp_path / "gone" / "a.json"])
    assert later.report_load(str(run_dir))["input"] == ""


def test_dropped_files_become_inputs(tmp_path: Path, source_file: Path) -> None:
    bridge, _, _ = make(tmp_path)
    bridge.dropped([str(source_file)])
    event = bridge.poll()[0]
    assert event["ch"] == "app" and event["input"]["count"] == 2
    assert bridge.inspect_input(str(source_file))["count"] == 2


def test_counting_sources_like_the_engine(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text('{"bookSources": [{}, {}, 3]}', encoding="utf-8")
    (tmp_path / "b.json").write_text('{"bookSourceUrl": "x"}', encoding="utf-8")
    (tmp_path / "c.json").write_text("not json", encoding="utf-8")
    (tmp_path / "validation_report_1.json").write_text("[{}]", encoding="utf-8")
    assert count_sources(tmp_path) == 3 and count_sources(tmp_path / "c.json") is None


# ---------------------------------------------------------------------------------------- the real engine, offline


def real_cli() -> list[str]:
    return [sys.executable, "-u", str(ROOT / "source_validator_cli.py")]


@pytest.fixture
def local_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("READORI_VALIDATOR_ALLOW_PRIVATE_NETWORK", "1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")


def test_real_validator_report_workbench_debug_and_export(tmp_path: Path, local_network: None) -> None:
    base, _alt, stop = debug_fixture_site.start()
    bridge, dialogs, _ = make(tmp_path, real_cli)
    try:
        catalogue = debug_fixture_site.sources(base)
        path = tmp_path / "sources.json"
        broken = dict(catalogue["toc_broken"], bookSourceUrl=base + "#2")
        path.write_text(json.dumps([catalogue["good"], broken], ensure_ascii=False), encoding="utf-8")
        dialogs.file = str(path)
        assert bridge.pick_input("file")["count"] == 2
        started = bridge.batch_start({"input": str(path), "options": {"workers": 2, "quickTimeout": 15}})
        done, seen = wait_for(bridge, batch_exit, 150)
        assert done["code"] == 0, [e.get("line") for e in seen][-15:]
        text = "".join(e.get("line", "") for e in seen)
        assert "Loaded 2 records" in text and "Progress: " in text  # the lines the page's progress is read from
        loaded = bridge.report_load(started["runDir"])["report"]
        assert loaded["summary"]["uniqueSourceGroups"] == 2 and loaded["summary"]["sourceGroupsPassed"] == 1
        verdicts = {item["bookSourceName"]: item for item in loaded["results"]}
        assert verdicts["夹具站"]["ok"] and verdicts["夹具站"]["stages"]["content"]
        assert "toc failed" in verdicts["夹具站·toc_broken"]["failureReason"]
        assert loaded["summary"]["inputFiles"] == [str(path)]

        assert bridge.rpc_send(1, "load", {"path": str(path), "append": False}) == {}
        answer, _ = wait_for(bridge, rpc_message(1, "result"))
        rows = answer["message"]["result"]["sources"]
        key = next(row["sourceKey"] for row in rows if row["name"].endswith("toc_broken"))
        bridge.rpc_send(2, "debug", {"sourceKey": key, "key": "", "step": False, "timeout": 30,
                                     "pickBook": 0, "pickChapter": 0})
        finished, seen = wait_for(bridge, rpc_message(2, "done"), 120)
        assert not finished["message"]["done"]["ok"] and not bridge.busy()
        assert any("event" in e.get("message", {}) for e in seen)
        bridge.rpc_send(3, "edit", {"sourceKey": key, "op": "set", "path": "ruleToc.chapterList", "value": "id.list@tag.li"})
        wait_for(bridge, rpc_message(3, "result"))
        dialogs.save = str(tmp_path / "fixed.json")
        target = bridge.pick_save("fixed.json")
        report_path = str(tmp_path / "fix-report.json")
        bridge.rpc_send(4, "export", {"onlyChanged": True, "path": target, "reportPath": report_path, "stamp": True,
                                      "keepSourceUrl": False})
        exported, _ = wait_for(bridge, rpc_message(4, "result"))
        assert exported["message"]["result"]["count"] == 1
        written = json.loads(Path(target).read_text(encoding="utf-8"))
        assert written[0]["ruleToc"]["chapterList"] == "id.list@tag.li" and Path(report_path).is_file()
    finally:
        bridge.shutdown()
        stop()


def test_real_child_edits_go_back_to_their_own_source_after_a_crash(tmp_path: Path) -> None:
    bridge, dialogs, _ = make(tmp_path, real_cli)
    paths = []
    for name, url in (("a", "http://a.example.test"), ("b", "http://b.example.test")):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps([{"bookSourceUrl": url, "bookSourceName": name.upper() + "1", "searchUrl": "/s",
                                     "bookSourceComment": "original " + name}]), encoding="utf-8")
        dialogs.file = str(path)
        bridge.pick_input("file")
        paths.append(str(path))
    ids = iter(range(1, 100))

    def call(method: str, params: dict) -> dict:
        request = next(ids)
        assert bridge.rpc_send(request, method, params) == {}
        answer, _ = wait_for(bridge, rpc_message(request, "result"))
        return answer["message"]["result"]

    def load() -> list[dict]:
        rows = []
        for index, path in enumerate(paths):
            rows += call("load", {"path": path, "append": index > 0})["sources"]
        return rows

    try:
        before = {row["sourceKey"]: (row["name"], row["url"]) for row in load()}
        first = next(key for key, (name, _) in before.items() if name == "A1")
        other = next(key for key, (name, _) in before.items() if name == "B1")
        edited = call("edit", {"sourceKey": first, "op": "set", "path": "bookSourceComment", "value": "edited a"})
        bridge._rpc.process.kill()
        bridge._rpc.process.wait(timeout=20)
        wait_for(bridge, lambda e: e["ch"] == "rpc" and e["type"] == "exit")
        assert {row["sourceKey"]: (row["name"], row["url"]) for row in load()} == before
        call("edit", {"sourceKey": first, "op": "restore", "working": edited["working"]})
        a, b = (call("edit", {"sourceKey": key, "op": "get"})["working"] for key in (first, other))
        assert (a["bookSourceName"], a["bookSourceComment"]) == ("A1", "edited a")
        assert (b["bookSourceName"], b["bookSourceComment"]) == ("B1", "original b")
    finally:
        bridge.shutdown()


def test_real_maker_on_a_local_site(tmp_path: Path, local_network: None, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("validator.source_maker", reason="this copy ships without the maker")
    import maker_fixture_site

    monkeypatch.setattr(ui_bridge.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    base, stop, _log = maker_fixture_site.start(next(iter(maker_fixture_site.SITES)))
    bridge, _, _ = make(tmp_path, real_cli, maker_available=lambda: True)
    try:
        assert bridge.rpc_send(1, "make", {"url": base, "maxRequests": 60, "interval": 0}) == {}
        finished, seen = wait_for(bridge, rpc_message(1, "done"), 150)
        done = finished["message"]["done"]
        assert done["ok"], done.get("message")
        assert any(e.get("message", {}).get("event", {}).get("kind") == "make.stage" for e in seen)
        path = bridge.made_store(done["sourceText"])
        bridge.rpc_send(2, "load", {"path": path, "append": False})
        answer, _ = wait_for(bridge, rpc_message(2, "result"))
        assert answer["message"]["result"]["added"] == 1
    finally:
        bridge.shutdown()
        stop()
    assert not Path(path).exists()
