"""R326: 「规则生成」 is an optional add-on.

The feature is ``validator/source_maker*.py``, ``workbench_maker_page.py``, ``ui/maker*`` (``ADDON_FILES`` below
and their tests / fixture).  A copy of the tool without them (the public mirror) must work exactly as before: no
``make`` sub-command, no ``make`` RPC job, no page in the workbench and no button in the batch window.  The check is
"is the module there", so the copy needs no edits.  Each case runs in a child process on a copy of the tool.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ADDON_FILES = ("validator/source_maker.py", "validator/source_maker_cli.py", "workbench_maker_page.py",
               "validator/repair_extra.py", "validator/source_maker_edit.py", "validator/source_maker_paste.py")
ADDON_TESTS = ("tests/maker_fixture_site.py", "tests/test_source_maker.py", "tests/test_source_maker_guard.py",
               "tests/test_source_maker_optional.py", "tests/test_repair_extra.py",
               "tests/test_repair_extra_bridge.py", "tests/test_source_maker_edit.py")


def _copy(tmp_path: Path, *, without: tuple[str, ...]) -> Path:
    """The tool's own code (entry scripts + the ``validator`` package) in ``tmp_path``, minus ``without``."""
    target = tmp_path / "tool"
    shutil.copytree(ROOT / "validator", target / "validator", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("source_validator_cli.py", "source_validator_gui.py", "workbench_gui.py", "workbench_maker_page.py",
                 "rpc_client.py", "tk_hint.py"):
        shutil.copy2(ROOT / name, target / name)
    for name in without:
        (target / name).unlink()
    return target


def _run(tool: Path, code: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    command = [sys.executable, "-c", code, *args] if code else [sys.executable, *args]
    return subprocess.run(command, cwd=tool, env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)


PROBE = r"""
import io, json, sys, contextlib
import source_validator_cli as cli
from validator import workbench_cli as wb

out = {"subcommands": list(wb.SUBCOMMANDS), "cli": list(cli.WORKBENCH_COMMANDS), "commands": sorted(wb._COMMANDS),
       "jobs": list(wb.RpcServer.JOB_METHODS), "m_make": hasattr(wb.RpcServer, "m_make"),
       "maker_cli": wb.maker_cli is not None}
parser = wb.build_parser()
out["help"] = "make" in parser.format_help()
messages = []
server = wb.RpcServer(messages.append)
server.handle({"id": 1, "method": "make", "params": {"url": "not a url"}})
server.handle({"id": 2, "method": "ping", "params": {}})
out["rpc_make"] = [m.get("error") for m in messages if m.get("id") == 1]
out["rpc_ping"] = [("error" in m) for m in messages if m.get("id") == 2]
err = io.StringIO()
with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
    try:
        out["make_exit"] = wb.main(["make", "http://127.0.0.1:9/", "--no-verify", "--max-requests", "4000"])
    except SystemExit as exc:
        out["make_exit"] = "SystemExit %s" % exc.code
out["make_err"] = err.getvalue()[-300:]
import source_validator_gui as gui
import workbench_gui
out["button"] = gui.maker_available()
out["page"] = bool(workbench_gui.HAS_MAKER)
out["window_has_page"] = hasattr(workbench_gui.WorkbenchWindow, "show_maker")
out["dispatch_debug"] = "debug" in cli.WORKBENCH_COMMANDS and "rpc" in cli.WORKBENCH_COMMANDS
print("PROBE " + json.dumps(out, ensure_ascii=False))
"""


def _probe(tool: Path) -> dict:
    import json

    done = _run(tool, PROBE)
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(line for line in done.stdout.splitlines() if line.startswith("PROBE "))
    return json.loads(line[6:])


def test_with_the_add_on_everything_is_offered(tmp_path: Path) -> None:
    found = _probe(_copy(tmp_path, without=()))
    assert found["maker_cli"] and found["subcommands"][-1] == "make" and found["cli"][-1] == "make"
    assert "make" in found["commands"] and "make" in found["jobs"] and found["m_make"] and found["help"]
    assert found["rpc_make"] and "未知方法" not in str(found["rpc_make"][0])  # a bad address, not an unknown method
    assert found["make_exit"] == 2 and "max-requests" in found["make_err"]
    assert found["button"] and found["page"] and found["window_has_page"]


@pytest.mark.parametrize("without", [
    ADDON_FILES,
    ("validator/source_maker.py",),
    ("validator/source_maker_cli.py",),
    ("validator/source_maker.py", "validator/source_maker_cli.py"),
], ids=["all", "engine", "cli part", "engine and cli part"])
def test_without_the_add_on_the_tool_works_as_before(tmp_path: Path, without: tuple[str, ...]) -> None:
    found = _probe(_copy(tmp_path, without=without))
    base = ["debug", "test-rule", "fix", "validate-one", "export", "rpc"]
    assert not found["maker_cli"] and found["subcommands"] == base and found["cli"] == base
    assert found["commands"] == ["debug", "export", "fix", "test-rule", "validate-one"]
    assert found["jobs"] == ["debug", "validate", "compare", "repair"] and not found["m_make"] and not found["help"]
    assert found["rpc_make"] == ["未知方法：make"] and found["rpc_ping"] == [False]
    assert str(found["make_exit"]).startswith("SystemExit") or found["make_exit"] == 2  # argparse: no such command
    assert "make" in found["make_err"]
    assert not found["button"] and not found["page"] and not found["window_has_page"] and found["dispatch_debug"]


def test_without_the_page_file_the_command_line_part_still_works(tmp_path: Path) -> None:
    found = _probe(_copy(tmp_path, without=("workbench_maker_page.py",)))
    assert found["maker_cli"] and found["subcommands"][-1] == "make" and "make" in found["jobs"]
    assert not found["button"] and not found["page"] and not found["window_has_page"]


def test_without_the_add_on_the_entry_scripts_run(tmp_path: Path) -> None:
    tool = _copy(tmp_path, without=ADDON_FILES)
    helped = _run(tool, "", "source_validator_cli.py", "debug", "--help")
    assert helped.returncode == 0 and "debug" in helped.stdout
    # "make" is not a sub-command any more: the batch validator takes the arguments and rejects them
    refused = _run(tool, "", "source_validator_cli.py", "make", "http://127.0.0.1:9/")
    assert refused.returncode == 2 and "Traceback" not in refused.stderr
    checked = _run(tool, "", "-m", "py_compile", "source_validator_gui.py", "workbench_gui.py",
                   "validator/workbench_cli.py")
    assert checked.returncode == 0, checked.stderr


def test_a_broken_add_on_is_an_error_not_a_silently_missing_feature(tmp_path: Path) -> None:
    """Only "the file is not there" means "not shipped".  An add-on that is there but cannot be imported (a missing
    dependency, a syntax error) must fail loudly instead of quietly dropping the feature."""
    tool = _copy(tmp_path, without=())
    engine = tool / "validator" / "source_maker.py"
    text = engine.read_text(encoding="utf-8")
    assert text.count("\nimport codecs\n") == 1
    engine.write_text(text.replace("\nimport codecs\n", "\nimport codecs\nimport a_dependency_that_is_not_installed_fixture\n"),
                      encoding="utf-8")
    done = _run(tool, "from validator import workbench_cli")
    assert done.returncode != 0 and "a_dependency_that_is_not_installed_fixture" in done.stderr


def test_the_window_files_only_hook_the_add_on_in() -> None:
    """The places the add-on touches outside its own files, kept small on purpose (see the README of the tool)."""
    cli = (ROOT / "validator" / "workbench_cli.py").read_text(encoding="utf-8")
    assert cli.count("maker_cli") <= 24 and "import source_maker" not in cli and "make_source" not in cli
    assert "def cmd_make" not in cli and "--max-requests" not in cli
    assert 'SUBCOMMANDS = ("debug", "test-rule", "fix", "validate-one", "export", "rpc")' in cli
    top = (ROOT / "source_validator_cli.py").read_text(encoding="utf-8")
    assert 'WORKBENCH_COMMANDS = ("debug", "test-rule", "fix", "validate-one", "export", "rpc")' in top
    window = (ROOT / "workbench_gui.py").read_text(encoding="utf-8")
    assert window.count("HAS_MAKER") <= 12 and "make_" not in window.replace("maker_page", "")
    batch = (ROOT / "source_validator_gui.py").read_text(encoding="utf-8")
    assert batch.count("maker") <= 16
    for name in ADDON_FILES + ADDON_TESTS:
        assert (ROOT / name).is_file(), name
    # nothing else of the tool imports the add-on
    for path in sorted((ROOT / "validator").glob("*.py")) + sorted(ROOT.glob("*.py")) + sorted((ROOT / "server").rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        if relative in ADDON_FILES or relative in ("validator/workbench_cli.py", "source_validator_cli.py",
                                                   "workbench_gui.py", "source_validator_gui.py"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        assert "source_maker" not in text and "workbench_maker_page" not in text, relative
