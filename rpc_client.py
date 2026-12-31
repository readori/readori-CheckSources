"""The child process behind ``<validator CLI> rpc`` (JSON lines, see ``validator/workbench_cli.py``).

Shared by the classic workbench window (``workbench_gui.py``) and the web window's backend (``ui_bridge.py``); it
must not import tkinter or the validator.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable


def application_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def child_flags() -> int:
    """Own process group and no console window for a child on Windows."""
    if os.name != "nt":
        return 0
    return getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)


def child_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONUNBUFFERED"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    return environment


class RpcClient:
    def __init__(self, child_command: Callable[[], list[str]]) -> None:
        self.child_command = child_command
        self.process: subprocess.Popen[str] | None = None
        self.messages: queue.Queue[tuple[int, str, Any]] = queue.Queue()
        self.generation = 0
        self._next_id = 1
        self.handlers: dict[int, dict[str, Callable[..., None] | None]] = {}

    @property
    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def command(self) -> list[str]:
        return [*self.child_command(), "rpc"]

    def start(self) -> None:
        command = self.command()
        self.generation += 1
        self.handlers = {}
        process = subprocess.Popen(
            command,
            cwd=str(application_dir()),
            env=child_environment(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=child_flags(),
        )
        self.process = process
        generation = self.generation
        threading.Thread(target=self._read_stdout, args=(process, generation), daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(process, generation), daemon=True).start()

    def _read_stdout(self, process: subprocess.Popen[str], generation: int) -> None:
        if process.stdout is not None:
            for line in process.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self.messages.put((generation, "msg", json.loads(line)))
                except ValueError:
                    self.messages.put((generation, "stderr", line))
        self.messages.put((generation, "exit", process.wait()))

    def _read_stderr(self, process: subprocess.Popen[str], generation: int) -> None:
        if process.stderr is not None:
            for line in process.stderr:
                self.messages.put((generation, "stderr", line.rstrip("\r\n")))

    def send(self, method: str, params: dict[str, Any] | None = None, *,
             on_reply: Callable[[dict[str, Any]], None] | None = None,
             on_event: Callable[[dict[str, Any]], None] | None = None,
             on_done: Callable[[dict[str, Any]], None] | None = None) -> int:
        request_id = self._next_id
        self._next_id += 1
        self.handlers[request_id] = {"reply": on_reply, "event": on_event, "done": on_done}
        self.write(request_id, method, params)
        return request_id

    def write(self, request_id: int, method: str, params: dict[str, Any] | None = None) -> None:
        """One request line; a dead child is answered with an error frame on ``messages``."""
        line = json.dumps({"id": request_id, "method": method, "params": params or {}}, ensure_ascii=False)
        try:
            if not self.alive or self.process is None or self.process.stdin is None:
                raise OSError("后台进程没有运行")
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as exc:
            self.messages.put((self.generation, "msg", {"id": request_id, "error": f"后台进程不可用：{exc}"}))

    def kill(self) -> None:
        process, self.process = self.process, None
        self.generation += 1  # drop whatever the old process still queued
        self.handlers = {}
        if process is None:
            return
        try:
            process.kill()
        except OSError:
            pass
        for stream in (process.stdin, process.stdout, process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
