"""Backend of the web window: every method of the contract in ``ui/bridge.js``, without any window code.

The window (``app_window.py``) passes in the native dialogs; tests pass fakes.  The page is not trusted with the
file system: it can only read inputs, open folders and write files that the user chose in a dialog (or dropped on
the window), or that this backend produced itself.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from rpc_client import RpcClient, application_dir, child_environment, child_flags
from validator.app_profiles import APP_RULES_TEXT

API_METHODS = (
    "info", "settings_get", "settings_set", "pick_input", "inspect_input", "pick_output", "pick_save", "save_text",
    "copy_text", "open_folder", "batch_start", "batch_stop", "report_load", "history_list", "rpc_send",
    "rpc_restart", "made_store", "verify_open", "verify_continue", "poll", "repair_plan", "repair_start",
    "repair_view", "repair_resume", "repair_verify", "repair_stop", "repair_select", "repair_save",
    "repair_write", "repair_restore", "repair_forget", "mark_unsaved",
)

REPAIR_BACKUP_MARK = ".修复前备份_"  # the engine's constant; importing the engine here would slow the window down
MADE_FOLDER_NAME = "readori-source-maker"  # working copies of made sources, under the system temp folder
MADE_KEEP_SECONDS = 24 * 3600
COUNT_LIMIT_BYTES = 64 * 1024 * 1024
RECENT_LIMIT = 6
POLL_LIMIT = 600
INPUT_NAME = "input.json"
REPORT_NAME = "validation_report.json"
RUN_NAME_RE = re.compile(r"^(?:run|repair)_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?:_\d+)?$")

#: Result fields the page shows; the rest of the report (rules, records, passed sources) stays on disk.
RESULT_KEYS = (
    "bookSourceName", "bookSourceUrl", "ok", "appVerdict", "failureReason", "failureGroup", "stages",
    "detailBookName", "detailBookAuthor", "tocUniqueChapterCount", "firstChapterTitle", "contentPreviewChars",
    "stabilityPassCount", "responseTimeMs", "appOnlyReasons", "discoveryFailure", "hint",
    "searchNote", "tocNote", "contentNote",
)
SUMMARY_KEYS = (
    "uniqueSourceGroups", "sourceGroupsPassed", "passed", "readable", "failed", "totalRecordsLoaded",
    "appVerdicts", "inputFiles",
)

#: option -> (minimum, maximum, default), the ranges of the classic window.
OPTION_RANGES = {
    "workers": (1, 64, 8), "rounds": (1, 5, 1), "minPass": (1, 5, 1), "quickTimeout": (0, 60, 8),
    "sourceTimeout": (-1, 600, -1), "idleTimeout": (0, 3600, 180), "limit": (0, 1_000_000, 0),
    "includeReadable": (0, 1, 1),  # R339: the file of usable sources also gets those whose discovery alone is broken
}


def default_settings_path() -> Path:
    base = os.environ.get("APPDATA") if os.name == "nt" else None
    return (Path(base) if base else Path.home() / ".config") / "ReadoriSourceValidator" / "settings.json"


def default_workers() -> int:
    return min(20, max(8, (os.cpu_count() or 4) * 2))


def _key(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(os.path.expanduser(str(path))))


def kill_tree(process: subprocess.Popen) -> None:
    """End a child of ours together with its own children (script runners, the one-file EXE's inner process)."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        process.kill()
    except OSError:
        pass


def count_sources(path: Path) -> int | None:
    """Sources in one file or folder, read the way the engine reads them; ``None`` when that cannot be told."""
    if path.is_dir():
        files = [p for p in sorted(path.glob("*.json"))
                 if not p.name.lower().startswith(("validation_report_", "bookinfo_validated"))
                 and REPAIR_BACKUP_MARK not in p.name]
        counts = [count_sources(p) for p in files[:2000]]
        return sum(c for c in counts if c) if any(counts) else None
    try:
        if path.stat().st_size > COUNT_LIMIT_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None
    if isinstance(data, dict):
        for name in ("sources", "bookSources", "list", "data"):
            if isinstance(data.get(name), list):
                data = data[name]
                break
        else:
            return 1 if data.get("bookSourceUrl") or data.get("bookSourceName") else None
    if not isinstance(data, list):
        return None
    return sum(1 for item in data if isinstance(item, dict)) or None


def describe_input(path: str | Path) -> dict[str, Any]:
    target = Path(path).expanduser()
    try:
        if target.is_dir():
            kind = "folder"
            size = sum(p.stat().st_size for p in list(target.glob("*.json"))[:2000]
                       if p.is_file() and REPAIR_BACKUP_MARK not in p.name)
        elif target.is_file():
            kind = "file"
            size = target.stat().st_size
        else:
            return {"error": "找不到这个文件或文件夹，它可能已经被移走了。"}
    except OSError as exc:
        return {"error": f"读不到这个文件：{exc.strerror or exc}"}
    return {"path": str(target), "kind": kind, "name": target.name or str(target), "count": count_sources(target),
            "size": size}


def _open_in_explorer(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - a folder this program created or listed itself
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


def _clipboard(text: str) -> None:
    command = ["clip"] if os.name == "nt" else ["pbcopy"]
    subprocess.run(command, input=text.encode("utf-16" if os.name == "nt" else "utf-8"), check=True, timeout=15,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class NoDialogs:
    """Stands in until the window exists: every dialog counts as closed."""

    def open_file(self) -> str | None:
        return None

    def open_folder(self, title: str = "") -> str | None:
        return None

    def save_file(self, default_name: str) -> str | None:
        return None


class Bridge:
    def __init__(self, *, child_command: Callable[[], list[str]], app_dir: Path | None = None,
                 settings_path: Path | None = None, maker_available: Callable[[], bool] = lambda: False,
                 dialogs: Any = None, opener: Callable[[str], None] = _open_in_explorer,
                 clipboard: Callable[[str], None] = _clipboard) -> None:
        self._child_command = child_command
        self._app_dir = Path(app_dir or application_dir())
        self._settings_path = Path(settings_path or default_settings_path())
        self._maker_available = maker_available
        self.dialogs = dialogs or NoDialogs()
        self._opener = opener
        self._clipboard_write = clipboard
        self._lock = threading.RLock()
        self._events: list[dict[str, Any]] = []
        self._batch: subprocess.Popen[str] | None = None
        self._rpc = RpcClient(child_command)
        self._jobs: set[int] = set()
        # R330: the browser window for verification by hand (``verify_window.VerifyWindow``; ``None``: not offered)
        self.browser: Any = None
        self._make_job: int | None = None
        self._verify: dict[str, Any] | None = None  # the request that waits for the user
        self._window_client = self._rpc  # the child whose job the window belongs to
        # R332: repairing failed sources runs in a child of its own, so the workbench stays usable
        self._repair = RpcClient(child_command)
        self._repair_job: str | None = None  # "repair-N" while a repair runs
        self._repair_dir = ""
        self._repair_count = 0
        self._repair_starting = False
        self._internal_id = 0  # requests of our own to the child count down from -1
        self._made: list[Path] = []
        self._unsaved: set[str] = set()  # pages with rule changes that are nowhere but in the window
        self._report_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self.page_ready = threading.Event()

        self._settings = self._read_settings()
        # What the user (or this program) has put within reach of the page.
        self._output_dirs = {_key(self._default_output())}
        if "outputDir" in self._settings:
            self._output_dirs.add(_key(self._settings["outputDir"]))
        self._inputs = {_key(entry["path"]) for entry in self._settings.get("recent", [])}
        self._run_dirs: set[str] = set()
        self._save_paths: set[str] = set()

    # -- settings ------------------------------------------------------------------------------------------------
    def _default_output(self) -> str:
        return str(self._app_dir / "output")

    def _read_settings(self) -> dict[str, Any]:
        try:
            data = json.loads(self._settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return self._valid_settings(data)

    def _valid_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        """Keys of the wrong type (a hand-edited or damaged file) are dropped, so the defaults apply."""
        valid: dict[str, Any] = {}
        if data.get("theme") in ("system", "light", "dark"):
            valid["theme"] = data["theme"]
        for flag in ("navCollapsed", "logOpen"):
            if isinstance(data.get(flag), bool):
                valid[flag] = data[flag]
        if isinstance(data.get("outputDir"), str) and data["outputDir"]:
            valid["outputDir"] = data["outputDir"]
        if data.get("preset") in ("fast", "standard", "careful", "custom"):
            valid["preset"] = data["preset"]
        if isinstance(data.get("options"), dict):
            valid["options"] = self._options(data["options"])
        if isinstance(data.get("recent"), list):
            valid["recent"] = [entry for entry in data["recent"][:RECENT_LIMIT]
                               if isinstance(entry, dict) and isinstance(entry.get("path"), str)
                               and isinstance(entry.get("name"), str)]
        if isinstance(data.get("classicNotice"), str):
            valid["classicNotice"] = data["classicNotice"]
        return valid

    def _write_settings(self) -> None:
        try:
            self._settings_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._settings_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self._settings, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temporary, self._settings_path)
        except OSError:
            pass  # settings are a convenience; a read-only profile must not stop the tool

    def note(self, name: str, value: Any = None) -> Any:
        """Small flags of the program itself (not reachable from the page)."""
        with self._lock:
            if value is not None:
                self._settings[name] = value
                self._write_settings()
            return self._settings.get(name)

    def info(self) -> dict[str, Any]:
        self.page_ready.set()
        with self._lock:
            self._unsaved.clear()  # a page that starts has no changes yet
        return {"version": "", "appRules": APP_RULES_TEXT, "maker": bool(self._maker_available()), "outputDir": self._default_output(),
                "defaultWorkers": default_workers()}

    def settings_get(self) -> dict[str, Any]:
        with self._lock:
            keys = ("theme", "navCollapsed", "logOpen", "outputDir", "recent", "preset", "options")
            return {key: self._settings[key] for key in keys if key in self._settings}

    def settings_set(self, patch: Any) -> dict[str, Any]:
        if not isinstance(patch, dict):
            return {"error": "设置内容不对。"}
        with self._lock:
            if patch.get("theme") in ("system", "light", "dark"):
                self._settings["theme"] = patch["theme"]
            for flag in ("navCollapsed", "logOpen"):
                if isinstance(patch.get(flag), bool):
                    self._settings[flag] = patch[flag]
            if isinstance(patch.get("outputDir"), str) and _key(patch["outputDir"]) in self._output_dirs:
                self._settings["outputDir"] = patch["outputDir"]
            if patch.get("preset") in ("fast", "standard", "careful", "custom"):
                self._settings["preset"] = patch["preset"]
            if isinstance(patch.get("options"), dict):
                self._settings["options"] = self._options(patch["options"])
            if isinstance(patch.get("recent"), list):
                # names and places only, never anything out of a source file
                self._settings["recent"] = [
                    {k: entry[k] for k in ("path", "kind", "name", "count", "size", "at") if k in entry}
                    for entry in patch["recent"][:RECENT_LIMIT]
                    if isinstance(entry, dict) and isinstance(entry.get("path"), str)
                    and _key(entry["path"]) in self._inputs
                ]
            self._write_settings()
        return {}

    @staticmethod
    def _options(raw: dict[str, Any]) -> dict[str, Any]:
        options: dict[str, Any] = {}
        if "appVersion" in raw:  # saved by an older window, whose presets had limits of their own
            raw = {**raw, "sourceTimeout": -1}
        for name, (low, high, default) in OPTION_RANGES.items():
            try:
                value = int(raw.get(name, default))
            except (TypeError, ValueError, OverflowError):
                value = default
            options[name] = min(high, max(low, value))
        return options

    # -- files ---------------------------------------------------------------------------------------------------
    def _allow_input(self, path: str | Path) -> None:
        self._inputs.add(_key(path))

    def pick_input(self, kind: str = "file") -> dict[str, Any] | None:
        path = self.dialogs.open_folder("选择书源文件夹") if kind == "folder" else self.dialogs.open_file()
        if not path:
            return None
        self._allow_input(path)
        return describe_input(path)

    def inspect_input(self, path: str) -> dict[str, Any]:
        if not isinstance(path, str) or _key(path) not in self._inputs:
            return {"error": "请用「选择文件」重新选一次。"}
        return describe_input(path)

    def dropped(self, paths: list[str]) -> None:
        """Files dropped on the window (the page never sees the paths before this)."""
        for path in paths[:1]:
            self._allow_input(path)
            found = describe_input(path)
            if "error" not in found:
                self._push({"ch": "app", "type": "drop", "input": found})

    def pick_output(self) -> str | None:
        path = self.dialogs.open_folder("选择结果保存位置")
        if not path:
            return None
        self._output_dirs.add(_key(path))
        return path

    def pick_save(self, default_name: str = "") -> str | None:
        path = self.dialogs.save_file(os.path.basename(str(default_name)) or "output.json")
        if path:
            self._save_paths.add(_key(path))
        return path

    def save_text(self, default_name: str, text: str) -> str | dict[str, str] | None:
        path = self.dialogs.save_file(os.path.basename(str(default_name)) or "output.txt")
        if not path:
            return None
        try:
            Path(path).write_text(str(text), encoding="utf-8", newline="\n")
        except OSError as exc:
            return {"error": f"保存失败：{exc.strerror or exc}"}
        return path

    def copy_text(self, text: str) -> dict[str, Any]:
        try:
            self._clipboard_write(str(text))
        except (OSError, subprocess.SubprocessError):
            return {"error": "复制失败，请改用保存到文件。"}
        return {}

    def open_folder(self, path: str) -> dict[str, Any]:
        key = _key(path) if isinstance(path, str) and path else ""
        if key not in self._run_dirs and key not in self._output_dirs:
            return {"error": "只能打开本次结果或历史报告里的文件夹。"}
        if not os.path.isdir(key):
            return {"error": "这个文件夹已经不在了。"}
        try:
            self._opener(str(Path(path)))
        except OSError as exc:
            return {"error": f"打不开文件夹：{exc.strerror or exc}"}
        return {}

    # -- batch ---------------------------------------------------------------------------------------------------
    def batch_start(self, request: Any) -> dict[str, Any]:
        request = request if isinstance(request, dict) else {}
        source = str(request.get("input") or "")
        output = str(request.get("outputDir") or self._default_output())
        if not source or _key(source) not in self._inputs or not os.path.exists(os.path.expanduser(source)):
            return {"error": "请选择存在的 JSON 文件或文件夹。"}
        if _key(output) not in self._output_dirs:
            return {"error": "请用「更改」重新选一次保存位置。"}
        options = self._options(request.get("options") if isinstance(request.get("options"), dict) else {})
        with self._lock:
            if self._batch is not None and self._batch.poll() is None:
                return {"error": "已经有一批在验证了。"}
            try:
                run_dir = self._new_run_dir(Path(output).expanduser())
                command = self._child_command() + [
                    "--input", str(Path(source).expanduser()),
                    "--report-path", str(run_dir / REPORT_NAME),
                    "--validated-output", str(run_dir / "validated_sources.json"),
                    "--validated-output-full", str(run_dir / "validated_sources_full.json"),
                    "--workers", str(options["workers"]),
                    "--rounds", str(options["rounds"]),
                    "--min-pass-rounds", str(options["minPass"]),
                    "--idle-timeout", str(options["idleTimeout"]),
                    "--quick-timeout", str(options["quickTimeout"]),
                    "--source-timeout", str(options["sourceTimeout"]),
                    "--no-mirror",
                ]
                if options["limit"] > 0:
                    command.extend(["--limit", str(options["limit"])])
                if not options["includeReadable"]:
                    command.append("--exclude-readable")
                process = subprocess.Popen(
                    command, cwd=str(application_dir()), env=child_environment(), stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1,
                    creationflags=child_flags())
            except OSError as exc:
                return {"error": f"启动失败：{exc}"}
            self._batch = process
            self._run_dirs.add(_key(run_dir))
        try:
            # what was picked (the report only lists the files read from it)
            (run_dir / INPUT_NAME).write_text(json.dumps({"input": str(Path(source).expanduser())}, ensure_ascii=False),
                                              encoding="utf-8")
        except OSError:
            pass
        threading.Thread(target=self._read_batch, args=(process,), daemon=True).start()
        return {"runDir": str(run_dir)}

    @staticmethod
    def _new_run_dir(output: Path) -> Path:
        name = "run_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        output.mkdir(parents=True, exist_ok=True)
        for suffix in ["", *(f"_{n}" for n in range(2, 100))]:
            try:
                (output / (name + suffix)).mkdir()
                return output / (name + suffix)
            except FileExistsError:
                continue
        raise OSError("结果文件夹创建失败")

    def _read_batch(self, process: subprocess.Popen[str]) -> None:
        if process.stdout is not None:
            for line in process.stdout:
                self._push({"ch": "batch", "type": "line", "line": line})
        self._push({"ch": "batch", "type": "exit", "code": process.wait()})

    def batch_stop(self) -> dict[str, Any]:
        with self._lock:
            process = self._batch
        if process is not None:
            kill_tree(process)
        return {}

    # -- reports -------------------------------------------------------------------------------------------------
    def report_load(self, run_dir: str) -> dict[str, Any]:
        if not isinstance(run_dir, str) or _key(run_dir) not in self._run_dirs:
            return {"error": "只能打开本次结果或历史里的报告。"}
        report = self._read_report(Path(run_dir) / REPORT_NAME)
        if report is None:
            return {"error": "没有读到结果报告，这次验证可能没有做完。"}
        raw_summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
        summary = {key: raw_summary[key] for key in SUMMARY_KEYS if key in raw_summary}
        inputs = []
        for name in summary.get("inputFiles") or []:
            path = Path(str(name))
            if not path.is_absolute():
                path = self._app_dir / path  # the engine shortens paths below the tool's own folder
            inputs.append(str(path))
        summary["inputFiles"] = inputs
        picked = self._picked_input(Path(run_dir), inputs)  # before the report's files widen the list
        for name in inputs:
            self._allow_input(name)
        if picked:
            self._allow_input(picked)
        results = []
        for item in report.get("results") or []:
            if not isinstance(item, dict):
                continue
            slim = {key: item[key] for key in RESULT_KEYS if key in item}
            if item.get("error"):
                slim["error"] = str(item["error"])[:180]
            results.append(slim)
        return {"runDir": run_dir, "input": picked, "report": {"summary": summary, "results": results}}

    @staticmethod
    def _recorded_input(run_dir: Path) -> str:
        try:
            data = json.loads((run_dir / INPUT_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return ""
        value = data.get("input") if isinstance(data, dict) else None
        return value if isinstance(value, str) else ""

    def _picked_input(self, run_dir: Path, inputs: list[str]) -> str:
        """The file or folder a run was started with; ``""`` when the user has to pick it again.

        ``input.json`` is a file anybody can edit, so what it names is only used when the user chose it before or it
        is one of the report's files (or the folder holding them).  Older runs have no ``input.json``: one file, or
        the folder that holds all of them (never a drive root or the home folder)."""
        def shared(paths: list[str]) -> str:
            try:
                return os.path.commonpath(paths) if paths else ""
            except ValueError:  # different drives
                return ""

        common = shared(inputs)
        parents = shared([os.path.dirname(path) for path in inputs])
        recorded = self._recorded_input(run_dir)
        if recorded and os.path.exists(recorded):
            if _key(recorded) in self._inputs or _key(recorded) in {_key(p) for p in [*inputs, common, parents] if p}:
                return recorded
        if len(inputs) == 1:
            return inputs[0] if os.path.exists(inputs[0]) else ""
        if common and os.path.isdir(common) and os.path.dirname(common) != common \
                and _key(common) != _key(os.path.expanduser("~")):
            return common
        return ""

    @staticmethod
    def _read_report(path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            return None
        return data if isinstance(data, dict) else None

    def history_list(self, output_dir: str) -> list[dict[str, Any]] | dict[str, str]:
        if not isinstance(output_dir, str) or _key(output_dir) not in self._output_dirs:
            return {"error": "请用「更改」重新选一次保存位置。"}
        root = Path(output_dir).expanduser()
        if not root.is_dir():
            return []
        try:
            folders = [p for p in root.iterdir() if p.is_dir() and RUN_NAME_RE.match(p.name)]
        except OSError as exc:
            return {"error": f"读不到结果文件夹：{exc.strerror or exc}"}
        runs = []
        for folder in sorted(folders, key=lambda p: p.name, reverse=True)[:200]:
            self._run_dirs.add(_key(folder))
            y, mo, d, hh, mm, _ss = RUN_NAME_RE.match(folder.name).groups()  # type: ignore[union-attr]
            entry = {"runDir": str(folder), "name": folder.name, "startedAt": f"{y}-{mo}-{d}T{hh}:{mm}",
                     "inputName": "", "total": 0, "passed": 0, "complete": False}
            if folder.name.startswith("repair_"):
                entry.update(self._repair_summary(folder / "repair_report.json"))
            else:
                entry.update(self._run_summary(folder / REPORT_NAME))
            runs.append(entry)
        return runs

    def _run_summary(self, path: Path) -> dict[str, Any]:
        try:
            stamp = path.stat().st_mtime
        except OSError:
            return {}
        cached = self._report_cache.get(str(path))
        if cached and cached[0] == stamp:
            return cached[1]
        report = self._read_report(path)
        summary = report.get("summary") if report else None
        if not isinstance(summary, dict):
            return {}
        inputs = summary.get("inputFiles") or []
        picked = self._recorded_input(path.parent)  # only its name is shown; reading goes through report_load
        found = {"inputName": Path(picked or str(inputs[0])).name if inputs else "",
                 "total": summary.get("uniqueSourceGroups") or 0,
                 "passed": summary.get("sourceGroupsPassed") or 0, "readable": summary.get("readable") or 0, "complete": True}
        self._report_cache[str(path)] = (stamp, found)
        return found

    @staticmethod
    def _repair_summary(path: Path) -> dict[str, Any]:
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            items = state["items"]
            return {"kind": "repair", "inputName": str(state.get("inputName") or ""), "total": len(items),
                    "passed": sum(1 for item in items if item.get("status") == "fixed"),
                    "pending": sum(1 for item in items if item.get("status") == "pending"), "complete": True}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {"kind": "repair"}

    # -- rpc -----------------------------------------------------------------------------------------------------
    def rpc_send(self, request_id: int, method: str, params: Any = None) -> dict[str, Any]:
        params = params if isinstance(params, dict) else {}
        refused = self._refuse(method, params)
        if refused:
            return {"error": refused}
        with self._lock:
            self._collect_rpc()
            process = self._rpc.process
            if process is not None and process.poll() is not None:  # dead, its exit frame not read yet
                self._rpc_exited(process.poll())
            if any(event["ch"] == "rpc" and event.get("type") == "exit" for event in self._events):
                # The page must learn of the exit (and reload its files) before anything reaches a new child.
                return {"error": "后台进程刚刚退出，请再试一次。"}
            if not self._rpc.alive:
                try:
                    self._rpc.start()
                except OSError as exc:
                    return {"error": str(exc)}
            on_site = method in ("make", "make_try", "make_verify")  # these may meet a page the user has to verify in
            if on_site or method in ("debug", "validate", "compare", "make_paste") or (method == "preview" and params.get("online")):
                self._jobs.add(request_id)
            if on_site:
                # whether there is a window is ours to say, not the page's (and a repair may be holding it)
                params = {**params, "browser": self.browser is not None and bool(self.browser.available())
                          and not isinstance(self._make_job, str)}
            self._rpc.write(request_id, str(method), params)
            if on_site and params["browser"]:
                self._make_job, self._window_client = request_id, self._rpc
                threading.Thread(target=self._pump, args=(request_id,), daemon=True).start()
        return {}

    def _pump(self, job: int) -> None:
        """While a source is being made, page reads for the window do not wait for the page to poll."""
        while True:
            with self._lock:
                if self._make_job != job:
                    return
                self._collect_rpc()
            time.sleep(0.05)

    def _refuse(self, method: str, params: dict[str, Any]) -> str:
        """The requests the page may not make, and those that touch files it names."""
        if method == "repair":
            return "这个操作不能从页面直接发起。"
        if method in ("make_continue", "make_fetched"):
            return "这个操作不能从页面直接发起。"
        if method == "load":
            path = params.get("path")
            if not isinstance(path, str) or _key(path) not in self._inputs:
                return "请用「导入书源」重新选一次文件。"
        if method == "export":
            path = params.get("path")
            if not isinstance(path, str) or _key(path) not in self._save_paths:
                return "请在保存对话框里选导出位置。"
            report = params.get("reportPath")
            if report and _key(report) != _key(Path(path).parent / "fix-report.json"):
                return "修复报告只能和导出的书源放在一起。"
        return ""

    # -- verification by hand (R330) -----------------------------------------------------------------------------
    def verify_open(self) -> dict[str, Any]:
        """The user asked for the window: show it on the request that is waiting."""
        with self._lock:
            pending = self._verify
            if pending is None or self.browser is None:
                return {"error": "现在没有需要验证的步骤。"}
            pending["opened"] = True
            job = pending["job"]
        self.browser.show(pending, lambda: self._verify_window_closed(job))
        return {}

    def verify_continue(self) -> dict[str, Any]:
        with self._lock:
            pending = self._verify
            if pending is None:
                return {"error": "现在没有需要验证的步骤。"}
            if not pending.get("opened") or not self.browser.is_open:
                return {"error": "请先点「打开网页完成验证」。"}
            self._verify = None
        self.browser.hide()
        with self._lock:
            self._write_own("make_continue", {})
        return {}

    def _verify_window_closed(self, job: int) -> None:
        """The window is gone (closed by the user, or broken): that ends the run."""
        with self._lock:
            if self._make_job != job:
                return
            self._verify = None
            self._events.append({"ch": "app", "type": "verify_closed",
                                 "failure": str(getattr(self.browser, "failure", "") or "")})
            self._write_own("cancel", {})

    def _write_own(self, method: str, params: dict[str, Any], client: RpcClient | None = None) -> None:
        client = client or self._window_client
        if client.alive:
            self._internal_id -= 1
            client.write(self._internal_id, method, params)

    def _browser_read(self, event: dict[str, Any]) -> None:
        client = self._window_client
        seq, generation = event.get("seq"), client.generation

        def done(answer: dict[str, Any]) -> None:
            def reply() -> None:
                with self._lock:
                    if client.generation == generation:
                        self._write_own("make_fetched", {**answer, "seq": seq}, client)

            # never on the window's thread: writing to a busy child must not freeze the window
            threading.Thread(target=reply, daemon=True).start()

        self.browser.fetch(event, done)

    def _end_verification(self) -> None:
        """The making run is over: the window and everything it holds go."""
        self._make_job, self._verify = None, None
        if self.browser is not None:
            self.browser.close()

    def rpc_restart(self) -> dict[str, Any]:
        with self._lock:
            self._end_rpc()
            try:
                self._rpc.start()
            except OSError as exc:
                return {"error": str(exc)}
        return {}

    def _end_rpc(self) -> None:
        if self._rpc.process is not None:
            kill_tree(self._rpc.process)
        self._rpc.kill()
        self._jobs.clear()
        if self._window_client is self._rpc:
            self._end_verification()

    def _collect_rpc(self) -> None:
        self._collect_repair()
        while True:
            try:
                generation, kind, payload = self._rpc.messages.get_nowait()
            except Exception:  # queue.Empty
                return
            if generation != self._rpc.generation:
                continue
            if kind == "msg":
                if isinstance(payload, dict) and isinstance(payload.get("id"), int) and payload["id"] < 0:
                    continue  # an answer to a request of our own
                if isinstance(payload, dict) and isinstance(self._make_job, int) and payload.get("id") == self._make_job:
                    event = payload.get("event")
                    what = event.get("kind") if isinstance(event, dict) else ""
                    if what == "make.browser_fetch":
                        self._browser_read(event)
                        continue
                    if what == "make.verify":
                        self._verify = {**event, "job": self._make_job}
                        # the page needs the reason, not the request
                        payload = {"id": payload["id"], "event": {key: event.get(key) for key in (
                            "kind", "url", "code", "message", "attempt")}}
                    failure = str(getattr(self.browser, "failure", "") or "")
                    if "done" in payload and failure:
                        # the window broke, the user did not stop anything
                        payload = {**payload, "done": {**payload["done"], "status": "error", "ok": False,
                                                       "usable": False, "message": failure, "sourceText": ""}}
                    if "done" in payload or "error" in payload:
                        self._end_verification()
                if isinstance(payload, dict) and ("done" in payload or "error" in payload):
                    self._jobs.discard(payload.get("id"))
                self._events.append({"ch": "rpc", "type": "msg", "message": payload})
            elif kind == "stderr":
                self._events.append({"ch": "rpc", "type": "stderr", "line": payload})
            else:
                self._rpc_exited(payload)

    def _rpc_exited(self, code: Any) -> None:
        self._jobs.clear()
        if self._window_client is self._rpc:
            self._end_verification()
        self._rpc.process = None
        self._rpc.generation += 1  # whatever the old process still queued is dropped
        self._events.append({"ch": "rpc", "type": "exit", "code": code})

    # -- repairing failed sources (R332) -------------------------------------------------------------------------
    def _repair_request(self, run_dir: Any, input_path: Any) -> str:
        if not isinstance(run_dir, str) or _key(run_dir) not in self._run_dirs:
            return "只能修复本次结果或历史报告里的书源。"
        if not isinstance(input_path, str) or _key(input_path) not in self._inputs or not os.path.exists(input_path):
            return "原来选的书源位置找不到了，请重新选一次。"
        return ""

    def repair_plan(self, run_dir: str, input_path: str, only: str = "") -> dict[str, Any]:
        from validator import repair

        refused = self._repair_request(run_dir, input_path)
        if refused:
            return {"error": refused}
        try:
            return repair.plan(run_dir, input_path, only or None)
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}

    def repair_start(self, run_dir: str, input_path: str, groups: Any = None, only: str = "") -> dict[str, Any]:
        from validator import repair

        refused = self._repair_request(run_dir, input_path)
        if refused:
            return {"error": refused}
        with self._lock:
            if self._repair_job is not None or self._repair_starting:
                return {"error": "已经有一批在修复了。"}
            self._repair_starting = True  # before the folder is made: two quick clicks must not leave an empty one
        try:
            try:
                session = repair.Session.create(
                    run_dir, input_path, [str(g) for g in groups] if isinstance(groups, list) else None, only or None)
            except (ValueError, OSError) as exc:
                return {"error": str(exc)}
            self._run_dirs.add(_key(session.dir))
            return self._run_repair(str(session.dir), None)
        finally:
            self._repair_starting = False

    def _session(self, directory: Any) -> Any:
        from validator import repair

        if not isinstance(directory, str) or _key(directory) not in self._run_dirs:
            raise ValueError("只能打开本次结果或历史里的修复记录。")
        return repair.Session(directory)

    def _repair_view(self, session: Any) -> dict[str, Any]:
        view = session.view()
        view["running"] = self._repair_job is not None and _key(self._repair_dir) == _key(view["dir"])
        if not view["running"]:
            try:
                session.sync()  # a repair that was killed may have left the large files behind
            except OSError:
                view.update(repaired="", merged="", outputError="结果文件被占用，还不是最新的内容。关掉正在打开它的程序后再试。")
        for name in (view["repaired"], view["merged"]):
            if name:
                self._allow_input(name)  # "open in the workbench"
        return view

    def repair_view(self, directory: str) -> dict[str, Any]:
        try:
            with self._lock:
                self._collect_rpc()
                return self._repair_view(self._session(directory))
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}

    def repair_resume(self, directory: str) -> dict[str, Any]:
        try:
            self._session(directory)
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}
        return self._run_repair(directory, None)

    def repair_verify(self, directory: str, index: int) -> dict[str, Any]:
        """The user picked one source that waits for them: make it again, with the window at hand."""
        if not self._maker_available() or self.browser is None or not self.browser.available():
            return {"error": "这个版本打不开验证窗口。"}
        try:
            session = self._session(directory)
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}
        if not any(item["index"] == index and item["status"] == "wait" for item in session.view()["items"]):
            return {"error": "这个书源现在不需要验证。"}
        with self._lock:
            if self._make_job is not None:
                return {"error": "验证窗口正在用于另一个任务。"}
        return self._run_repair(directory, index)

    def _run_repair(self, directory: str, index: int | None) -> dict[str, Any]:
        chosen = self._settings.get("options") if isinstance(self._settings.get("options"), dict) else {}
        options = self._options(chosen)
        with self._lock:
            self._collect_rpc()
            if self._repair_job is not None:
                return {"error": "已经有一批在修复了。"}
            try:
                if not self._repair.alive:
                    self._repair.start()
                params: dict[str, Any] = {"dir": directory, "options": {
                    key: options[key] for key in ("workers", "sourceTimeout", "quickTimeout") if options.get(key, 0) > 0}}
                if index is not None:
                    params.update(verifyIndex=index, browser=True)
                self._repair_count += 1
                self._repair_job, self._repair_dir = f"repair-{self._repair_count}", directory
                if index is not None:
                    self._make_job, self._window_client = self._repair_job, self._repair
                self._repair.write(self._repair_count, "repair", params)
            except OSError as exc:
                self._repair_job = None
                return {"error": f"启动失败：{exc}"}
            threading.Thread(target=self._pump_repair, args=(self._repair_job,), daemon=True).start()
        return {"dir": directory}

    def _pump_repair(self, job: str) -> None:
        while True:
            with self._lock:
                if self._repair_job != job:
                    return
                self._collect_rpc()
            time.sleep(0.05)

    def _collect_repair(self) -> None:
        while True:
            try:
                generation, kind, payload = self._repair.messages.get_nowait()
            except Exception:  # queue.Empty
                return
            if generation != self._repair.generation or self._repair_job is None:
                continue
            if kind == "exit":
                self._repair_over({"ch": "repair", "type": "exit", "code": payload})
                self._repair.process = None
                return
            if kind != "msg" or not isinstance(payload, dict) or payload.get("id") != self._repair_count:
                continue
            event = payload.get("event")
            if isinstance(event, dict):
                if event.get("kind") == "make.browser_fetch":
                    self._browser_read(event)
                    continue
                if event.get("kind") == "make.verify":
                    self._verify = {**event, "job": self._repair_job}
                    event = {key: event.get(key) for key in ("kind", "url", "code", "message", "attempt")}
                self._events.append({"ch": "repair", "type": "event", "event": event})
            elif "done" in payload or "error" in payload:
                done = payload.get("done") if "done" in payload else {"status": "error", "message": payload["error"]}
                failure = str(getattr(self.browser, "failure", "") or "") if self._make_job == self._repair_job else ""
                if failure:
                    done = {**done, "status": "error", "message": failure}
                self._repair_over({"ch": "repair", "type": "done", "status": done.get("status"),
                                   "message": str(done.get("message") or "")})

    def _repair_over(self, event: dict[str, Any]) -> None:
        owns_window = self._make_job == self._repair_job
        self._repair_job = None
        if owns_window:
            self._end_verification()
        self._events.append({**event, "dir": self._repair_dir})

    def repair_stop(self) -> dict[str, Any]:
        with self._lock:
            job = self._repair_job
            if job is None:
                return {}
            self._write_own("cancel", {}, self._repair)

        def force() -> None:
            with self._lock:
                if self._repair_job == job:
                    self._end_repair()
                    self._repair_over({"ch": "repair", "type": "done", "status": "cancelled", "message": "已强制停止"})

        timer = threading.Timer(15, force)
        timer.daemon = True
        timer.start()
        return {}

    def _end_repair(self) -> None:
        if self._repair.process is not None:
            kill_tree(self._repair.process)
        self._repair.kill()

    def repair_select(self, directory: str, indexes: Any) -> dict[str, Any]:
        with self._lock:
            if self._repair_job is not None and _key(self._repair_dir) == _key(str(directory)):
                return {"error": "修复还在进行，结束后再勾选。"}
            try:
                session = self._session(directory)
                session.select([i for i in indexes if isinstance(i, int)] if isinstance(indexes, list) else [])
                return self._repair_view(session)
            except (ValueError, OSError) as exc:
                return {"error": str(exc)}

    def repair_write(self, directory: str) -> dict[str, Any]:
        """「重试保存」: the user asks for the changed records to go into their file."""
        return self._write_back(directory, restore=False)

    def repair_restore(self, directory: str) -> dict[str, Any]:
        """「恢复修复前的文件」: put back what this repair wrote, and only that."""
        return self._write_back(directory, restore=True)

    def repair_forget(self, directory: str) -> dict[str, Any]:
        """「不再恢复」: the file to restore no longer exists."""
        from validator import repair_writeback

        with self._lock:
            if self._repair_job is not None:
                return {"error": "修复还在进行，结束后再试。"}
            try:
                session = self._session(directory)
                refused = repair_writeback.give_up(session)
                return {"error": refused} if refused else self._repair_view(session)
            except (ValueError, OSError) as exc:
                return {"error": str(exc)}

    def _write_back(self, directory: str, *, restore: bool) -> dict[str, Any]:
        from validator import repair_writeback

        with self._lock:
            if self._repair_job is not None:
                return {"error": "修复还在进行，结束后再试。"}
            try:
                session = self._session(directory)  # the file to write comes from the repair folder, never the page
                refused = repair_writeback.apply(session, manual=not restore, restore=restore)
                if refused:
                    return {"error": refused}
                return self._repair_view(session)
            except (ValueError, OSError) as exc:
                return {"error": str(exc)}

    def repair_save(self, directory: str, which: str) -> str | dict[str, str] | None:
        from validator import repair

        try:
            with self._lock:
                self._session(directory)
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}
        kind = "merged" if which == "merged" else "repaired"
        target = self.dialogs.save_file(repair.MERGED_NAME if kind == "merged" else repair.REPAIRED_NAME)
        if not target:
            return None
        try:
            with self._lock:  # the state as it is now; the writing happens outside
                session = self._session(directory)
                inputs = set(self._inputs)
            content = session.output(kind)  # from the state: a result file that could not be written is not copied
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}
        chosen = _key(target)
        original = session.input_path()
        if original:
            inputs.add(_key(original))
        inputs -= {_key(session.dir / name) for name in (repair.MERGED_NAME, repair.REPAIRED_NAME)}
        if os.path.exists(chosen) and any(
                os.path.isdir(folder) and chosen.startswith(os.path.join(folder, "")) for folder in inputs):
            return {"error": "请存到别的位置，或换一个新文件名。"}
        if chosen in inputs:
            return {"error": "不能盖掉原来的书源文件，请换一个文件名。"}
        try:
            Path(target).write_bytes(content)
        except OSError as exc:
            return {"error": f"保存失败：{exc.strerror or exc}"}
        return str(target)

    # -- made sources --------------------------------------------------------------------------------------------
    def made_store(self, text: str) -> str | dict[str, str]:
        if not self._maker_available():
            return {"error": "这个版本不带规则生成功能。"}
        folder = Path(tempfile.gettempdir()) / MADE_FOLDER_NAME
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self._purge_made(mine=False)
            path = folder / f"made-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{len(self._made)}.json"
            path.write_text(str(text) + "\n", encoding="utf-8", newline="\n")
        except OSError as exc:
            return {"error": f"没能写入临时文件：{exc.strerror or exc}"}
        self._made.append(path)
        self._allow_input(path)
        return str(path)

    def _purge_made(self, *, mine: bool) -> None:
        """This window's working copies (``mine``) and any an earlier session left behind more than a day ago."""
        doomed = list(self._made) if mine else []
        if mine:
            self._made = []
        folder = Path(tempfile.gettempdir()) / MADE_FOLDER_NAME
        try:
            for path in folder.glob("made-*.json"):
                if path not in self._made and time.time() - path.stat().st_mtime > MADE_KEEP_SECONDS:
                    doomed.append(path)
        except OSError:
            pass
        for path in doomed:
            try:
                path.unlink()
            except OSError:
                pass

    # -- events and shutdown -------------------------------------------------------------------------------------
    def _push(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._events.append(event)

    def poll(self) -> list[dict[str, Any]]:
        with self._lock:
            self._collect_rpc()
            events, self._events = self._events[:POLL_LIMIT], self._events[POLL_LIMIT:]
        return events

    def mark_unsaved(self, place: str, on: bool) -> dict[str, Any]:
        """The page says that ``place`` has (or no longer has) rule changes the user has not saved or copied."""
        with self._lock:
            (self._unsaved.add if on is True else self._unsaved.discard)(str(place)[:40])
        return {}

    def busy(self) -> str:
        """Why closing needs a confirmation; empty when nothing is running and nothing would be lost."""
        with self._lock:
            lost = "没保存的规则改动也会丢失。" if self._unsaved else ""
            if self._batch is not None and self._batch.poll() is None:
                return "验证仍在进行，确定停止并退出吗？" + lost
            if self._repair_job is not None:
                return "修复还在进行，确定停止并退出吗？已经处理完的会保留。" + lost
            if self._jobs and self._rpc.alive:
                return "工作台里还有任务在运行，确定停止并退出吗？" + lost
            if lost:
                return "规则改动还没有保存，退出后会丢失，确定退出吗？"
        return ""

    def shutdown(self) -> None:
        """Stop our own children and remove our temporary files.  Safe to call twice."""
        self.batch_stop()
        with self._lock:
            if self._repair_job is not None:
                self._repair_over({"ch": "repair", "type": "done", "status": "cancelled", "message": "已停止"})
            self._end_repair()
            self._end_rpc()
        self._purge_made(mine=True)


def api_functions(bridge: Bridge) -> list[Callable[..., Any]]:
    """One plain function per contract method.

    These are registered with ``window.expose`` instead of handing pywebview the object, so the page can reach
    exactly these names and nothing else of the backend.
    """

    def wrap(name: str) -> Callable[..., Any]:
        method = getattr(bridge, name)

        def call(*args: Any) -> Any:
            try:
                return method(*args)
            except Exception as exc:  # noqa: BLE001 - the page shows the sentence; no traceback crosses over
                return {"error": f"操作没有成功（{type(exc).__name__}）。"}

        call.__name__ = call.__qualname__ = name
        return call

    return [wrap(name) for name in API_METHODS]
