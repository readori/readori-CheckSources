"""R326 「规则生成」: the ``make`` sub-command and the ``make`` RPC job of the workbench.

This file and ``source_maker.py`` are an optional add-on.  ``workbench_cli`` loads this module when both files are
present and then offers ``make``; without them it works as before (no sub-command, no RPC job).  Everything the
feature adds to the command line lives here, so removing the two files removes the feature.
"""

from __future__ import annotations

import argparse
import base64
import importlib
import json
import queue
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# Package import (CLI / PyInstaller) or top-level import (scripts).  Deliberately not "try the package, fall back to
# top level": a dependency missing inside source_maker would then look like "source_maker is not shipped".
source_maker = importlib.import_module(f"{__package__}.source_maker" if __package__ else "source_maker")
source_maker_paste = importlib.import_module(f"{__package__}.source_maker_paste" if __package__ else "source_maker_paste")
source_maker_edit = importlib.import_module(f"{__package__}.source_maker_edit" if __package__ else "source_maker_edit")

SUBCOMMAND = "make"
RPC_METHOD = "make"
# R344: rules from pasted pages; one stage read again; the edited source validated.  ``make``, ``make_try`` and
# ``make_verify`` are the ones that go to the site.
JOB_METHODS = (RPC_METHOD, "make_paste", "make_try", "make_verify")
THREAD_METHODS = ("make_preview", "make_candidates", "make_text")  # offline
# the window's answers while a ``make`` job waits for them (R330); only a job started with ``browser`` listens
CONTINUE_METHOD = "make_continue"
FETCHED_METHOD = "make_fetched"
FETCH_GRACE = 15  # seconds on top of the request timeout before an unanswered browser read is given up


def _wb() -> Any:
    """The workbench CLI module (imported late: it imports this module while it is being loaded itself)."""
    return importlib.import_module(f"{__package__}.workbench_cli" if __package__ else "workbench_cli")


def make_exit_code(result: dict[str, Any]) -> int:
    """0 made and verified; 130 stopped; 3 the site asked for verification / login or limited the visitor
    (``source_maker.STOP_BLOCK_CODES``); 1 everything else."""
    wb = _wb()
    status = result.get("status")
    if status == "pass":
        return wb.EXIT_OK
    if status == "cancelled":
        return wb.EXIT_INTERRUPTED
    if status == "blocked" and result.get("blockCode") in source_maker.STOP_BLOCK_CODES:
        return wb.EXIT_INTERACTION
    return wb.EXIT_FAIL


def default_make_out(url: str) -> Path:
    """``<host>.readori-source.json`` in the current directory."""
    host = (urlsplit(url).hostname or "site").replace(":", "_")
    safe = "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in host).strip("._") or "site"
    return Path(f"{safe}.readori-source.json")


def free_make_out(path: Path) -> Path:
    """``path`` when nothing is there yet, else the first free ``<name>-2`` / ``-3`` ... next to it."""
    if not path.exists():
        return path
    suffix = ".readori-source.json"
    stem = path.name[: -len(suffix)] if path.name.endswith(suffix) else path.stem
    tail = suffix if path.name.endswith(suffix) else path.suffix
    for number in range(2, 1000):
        candidate = path.with_name(f"{stem}-{number}{tail}")
        if not candidate.exists():
            return candidate
    raise _wb().CliError(f"输出文件已存在，而且编号用完了：{path}。请用 --out 指定一个新文件名")


def _check_target(option: str, value: str | None, overwrite: bool) -> None:
    """Refuse an output path that cannot be written as asked, before a single request is made."""
    if not value:
        return
    path = Path(value)
    if path.is_dir():
        raise _wb().CliError(f"{option} 指向的是一个文件夹，请给出文件名：{path}")
    if path.exists() and not overwrite:
        raise _wb().CliError(f"{option} 指定的文件已存在：{path}。换一个文件名，或加 --overwrite 覆盖它")


def _write_file(option: str, path: Path, text: str, overwrite: bool) -> None:
    """Write a result file of ``make``; an existing file is replaced only with ``--overwrite``.  A file that cannot
    be written is a ``CliError`` (exit code 2), not a traceback."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _wb().CliError(f"写不了 {option} 的文件 {path}：{exc.strerror or exc}") from None
    try:
        with open(path, "w" if overwrite else "x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except FileExistsError:
        raise _wb().CliError(f"{option} 的文件已存在，没有覆盖：{path}。换一个文件名，或加 --overwrite") from None
    except OSError as exc:
        raise _wb().CliError(f"写不了 {option} 的文件 {path}：{exc.strerror or exc}") from None


def cmd_make(args: argparse.Namespace) -> int:
    wb = _wb()
    printer = wb._Printer(args, enabled=not args.quiet)
    cancelled = threading.Event()
    try:
        url = source_maker.normalize_input_url(args.url)
    except ValueError as exc:
        raise wb.CliError(str(exc))
    if args.max_requests < 4 or args.max_requests > source_maker.HARD_MAX_REQUESTS:
        raise wb.CliError(f"--max-requests 的范围是 4 ~ {source_maker.HARD_MAX_REQUESTS}")
    if args.interval < 0:
        raise wb.CliError("--interval 不能是负数")
    _check_target("--out", args.out, args.overwrite)
    _check_target("--report", args.report, args.overwrite)
    try:
        with wb._network_policy(args):
            result = source_maker.make_source(
                url, on_event=printer.event, cancelled=cancelled.is_set, max_requests=args.max_requests,
                interval=args.interval, timeout=args.timeout, keyword=args.keyword or "", name=args.name or "",
                verify=not args.no_verify,
            )
    except KeyboardInterrupt:
        cancelled.set()
        wb._err("■ 已停止")
        return wb.EXIT_INTERRUPTED
    code = make_exit_code(result)
    if result.get("status") == "blocked" and result.get("blockCode") in source_maker.VERIFY_CODES:
        wb._err("这个网站要求本人验证。命令行没有浏览器窗口，请改用图形界面生成：打开网页完成验证后点「继续生成」。")
    text = source_maker.dumps_source(result)
    report_text = source_maker.render_report(result)
    if not printer.jsonl:
        # the report first: a file that cannot be written must not cost the user what the run found out
        printer.line("")
        printer.line(report_text)
        printer.line("")
    out_path: Path | None = None
    if text:
        if args.out:
            out_path = Path(args.out)
            _write_file("--out", out_path, text + "\n", args.overwrite)
        else:
            # the default name is never written over an earlier result: the next free "-2", "-3" ... is used
            out_path = free_make_out(default_make_out(result.get("site", {}).get("origin") or url))
            _write_file("--out", out_path, text + "\n", False)
    if args.report:
        _write_file("--report", Path(args.report),
                    json.dumps(result, ensure_ascii=False, indent=2, default=wb._json_default) + "\n", args.overwrite)
    if not printer.jsonl:
        if out_path is not None:
            printer.line(f"书源已保存：{out_path}（在 Readori 里用「导入」选择这个文件即可）")
        else:
            printer.line("没有生成书源文件。")
    data = dict(result)
    data.update(exitCode=code, out=str(out_path) if out_path else None)
    printer.summary(args, data)
    return code


def add_parser(sub: Any) -> None:
    """Add the ``make`` sub-command to the workbench's sub-parsers."""
    make = sub.add_parser(SUBCOMMAND, help="输入一个网址，自动生成并验证书源（不绕过验证码 / 登录 / 付费）")
    make.add_argument("url", help="网站首页、分类页、书籍页或章节页的地址")
    make.add_argument("--out", default=None,
                      help="书源输出文件；缺省 <域名>.readori-source.json（已有同名文件时自动改用 -2、-3 …）")
    make.add_argument("--report", default=None, help="把完整结果（各阶段、每条规则的把握、验证结果）写成 JSON 文件")
    make.add_argument("--overwrite", action="store_true", help="允许覆盖 --out / --report 指定的已有文件（默认不覆盖）")
    make.add_argument("--max-requests", type=int, default=source_maker.DEFAULT_MAX_REQUESTS,
                      help=f"整个过程最多向网站发多少次请求（默认 {source_maker.DEFAULT_MAX_REQUESTS}）")
    make.add_argument("--interval", type=float, default=source_maker.DEFAULT_INTERVAL,
                      help=f"两次请求之间至少间隔多少秒（默认 {source_maker.DEFAULT_INTERVAL}）")
    make.add_argument("--timeout", type=int, default=source_maker.DEFAULT_TIMEOUT, help="单次请求的超时秒数")
    make.add_argument("--keyword", default="", help="试搜索用的词；缺省用网站上找到的一本书的书名")
    make.add_argument("--name", default="", help="书源名称；缺省用网站标题")
    make.add_argument("--no-verify", action="store_true", help="只分析页面，不做最后的全链路验证")
    make.add_argument("--quiet", action="store_true", help="不打印过程，只打印最后的结果")
    make.add_argument("--jsonl", action="store_true", help="stdout 每行输出一个 JSON 事件")
    make.add_argument("--json", action="store_true", help="结束时输出完整结果 JSON（单独使用时过程改走 stderr）")
    make.add_argument("--block-private-network", action="store_true", help="拒绝向私网 / 回环地址发请求")


def check_rpc_params(params: dict[str, Any], method: str = RPC_METHOD) -> None:
    """Fail early (``ValueError`` with a Chinese message) for something the job could not use."""
    if method == "make_paste":
        site = params["source"].get("bookSourceUrl") if isinstance(params.get("source"), dict) else ""
        source_maker_paste.check_pages(params.get("pages"), str(site or ""))
        return
    if method != RPC_METHOD:
        _source(params)
        if method == "make_try" and params.get("stage") not in source_maker_edit.STAGES:
            raise ValueError("没有这一步")
        return
    source_maker.normalize_input_url(str(params.get("url") or ""))


def _source(params: dict[str, Any]) -> dict[str, Any]:
    source = params.get("source")
    if not isinstance(source, dict):
        raise ValueError("书源内容不对")
    return source


class RpcVerification:
    """The job's side of the browser window the front end owns.  Events out: ``make.verify`` (the user is needed) and
    ``make.browser_fetch`` (read this through the window); answers in: ``make_continue`` / ``make_fetched``.  Every
    wait ends at once when the job is cancelled.  Cookies stay in the window: none travel in either direction."""

    def __init__(self, emit: Any, cancelled: Any) -> None:
        self._emit = emit
        self._cancelled = cancelled
        self._continue = threading.Event()
        self._answers: queue.Queue[dict[str, Any]] = queue.Queue()
        self._seq = 0
        self.waiting = False

    def wait_for_user(self, *, url: str, method: str, headers: dict[str, str], body: bytes | None, site: str,
                      code: str, message: str, attempt: int, cancelled: Any) -> bool:
        self._continue.clear()
        self.waiting = True
        self._emit({"kind": "make.verify", "url": url, "method": method, "headers": _forwarded(headers),
                    "body": base64.b64encode(body or b"").decode("ascii"), "site": site,
                    "siteSuffix": source_maker.site_suffix(site), "code": code,
                    "message": message, "attempt": attempt,
                    "allowPrivate": source_maker.net_guard.network_allows_private()})
        try:
            while not self._continue.wait(0.1):
                if cancelled():
                    return False
            return True
        finally:
            self.waiting = False

    def fetch(self, *, url: str, method: str, headers: dict[str, str], body: bytes | None, timeout: int,
              max_bytes: int, cancelled: Any) -> dict[str, Any]:
        self._seq += 1
        seq = self._seq
        self._emit({"kind": "make.browser_fetch", "seq": seq, "url": url, "method": method,
                    "headers": _forwarded(headers), "body": base64.b64encode(body or b"").decode("ascii"),
                    "timeout": timeout, "maxBytes": max_bytes})
        end = time.monotonic() + timeout + FETCH_GRACE
        while not cancelled():
            try:
                answer = self._answers.get(timeout=0.1)
            except queue.Empty:
                if time.monotonic() > end:
                    return {"error": "浏览器窗口没有响应"}
                continue
            if answer.get("seq") != seq:
                continue  # an answer to a read that was given up
            try:
                answer["body"] = base64.b64decode(str(answer.get("body") or ""), validate=True)
            except ValueError:
                return {"error": "浏览器窗口返回的内容读不出来"}
            return answer
        return {"error": "已停止"}

    def resume(self) -> bool:
        if not self.waiting:
            return False
        self._continue.set()
        return True

    def deliver(self, answer: dict[str, Any]) -> None:
        self._answers.put(dict(answer))


def _forwarded(headers: dict[str, str]) -> dict[str, str]:
    """The request headers the window may copy.  Identity and session stay the browser's own."""
    keep = ("accept", "accept-language", "content-type", "referer", "origin", "x-requested-with")
    return {key: str(value) for key, value in headers.items() if key.lower() in keep}


def rpc_continue(server: Any, params: dict[str, Any]) -> dict[str, Any]:
    link = getattr(server.job, "verification", None)
    return {"resumed": bool(link is not None and link.resume())}


def rpc_fetched(server: Any, params: dict[str, Any]) -> dict[str, Any]:
    link = getattr(server.job, "verification", None)
    if link is not None:
        link.deliver(params)
    return {}


def register(server_class: Any) -> None:
    """Hang the add-on's job and its two replies on the workbench's ``RpcServer``."""
    server_class.making = None  # the last run, kept for editing (``source_maker_edit.Editing``)
    for method, handler in ((RPC_METHOD, rpc_make), ("make_paste", rpc_paste), ("make_try", rpc_try), ("make_verify", rpc_verify)):
        setattr(server_class, f"m_{method}", lambda self, job, params, handler=handler: handler(self, job, params))
    for method, handler in (("make_preview", rpc_preview), ("make_candidates", rpc_candidates), ("make_text", rpc_text)):
        setattr(server_class, f"m_{method}", lambda self, params, handler=handler: handler(self, params))
    setattr(server_class, f"m_{CONTINUE_METHOD}", lambda self, params: rpc_continue(self, params))
    setattr(server_class, f"m_{FETCHED_METHOD}", lambda self, params: rpc_fetched(self, params))


def rpc_make(server: Any, job: Any, params: dict[str, Any]) -> dict[str, Any]:
    """The ``make`` job: params ``{"url", "maxRequests"?, "interval"?, "timeout"?, "keyword"?, "name"?, "verify"?}``;
    events are ``make.*`` (see ``source_maker``); the terminal payload is the whole result plus ``sourceText`` (an
    importable JSON array, empty when nothing usable was made), ``report`` (plain text) and ``draft`` (the source to edit,
    also after a run that got only part of it; ``null`` when nothing of the run may be used)."""
    server.making = None
    maker = source_maker.Maker(
        str(params.get("url") or ""), verification=_window(server, job, params), **_hooks(server, job),
        max_requests=_max_requests(params), interval=_number(params, "interval", source_maker.DEFAULT_INTERVAL, 0.0, 30.0),
        timeout=int(_number(params, "timeout", source_maker.DEFAULT_TIMEOUT, 3, 120)),
        keyword=str(params.get("keyword") or ""), name=str(params.get("name") or ""),
        verify=params.get("verify", True) is not False,
    )
    result = maker.run()
    editing = source_maker_edit.Editing(maker, result)
    server.making = editing if editing.draft is not None else None
    return _made(result, editing, source_maker.dumps_source(result))


def _number(params: dict[str, Any], key: str, default: float, low: float, high: float) -> float:
    try:
        value = float(params.get(key) if params.get(key) is not None else default)
    except (TypeError, ValueError):
        value = default
    return min(high, max(low, value))


def _max_requests(params: dict[str, Any]) -> int:
    return int(_number(params, "maxRequests", source_maker.DEFAULT_MAX_REQUESTS, 4, source_maker.HARD_MAX_REQUESTS))


def _hooks(server: Any, job: Any) -> dict[str, Any]:
    return {"on_event": lambda event: server.emit({"id": job.id, "event": event}), "cancelled": lambda: job.controller.cancelled}


def _window(server: Any, job: Any, params: dict[str, Any]) -> Any:
    if params.get("browser") is not True:  # the front end has no window the user can verify in
        return None
    job.verification = RpcVerification(**{"emit" if key == "on_event" else key: value for key, value in _hooks(server, job).items()})
    return job.verification


def _made(result: dict[str, Any], editing: Any, text: str) -> dict[str, Any]:
    return {**result, "sourceText": text, "report": source_maker.render_report(result), "draft": editing.draft, **editing.overview()}


def rpc_paste(server: Any, job: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Rules from pasted pages, no request: ``{"pages": [{"url", "text", "stage"?}], "searchUrl"?}``.  With ``source`` the
    pages continue the current run: it comes back as ``draft`` with what they gave filled in.  ``auto`` (the rules as the tool
    wrote them) tells the user's own changes apart; the new state of it comes back as ``auto``."""
    current = params.get("source") if isinstance(params.get("source"), dict) else None
    entries = source_maker_paste.check_pages(params.get("pages"), str((current or {}).get("bookSourceUrl") or ""))
    search_url = str(params.get("searchUrl") or "")
    if current is not None:
        editing = _editing(server, current, params)
        auto = params.get("auto") if isinstance(params.get("auto"), dict) else None
        result = editing.paste(current, entries, auto=auto, search_url=search_url, **_hooks(server, job))
        editing.draft = result["auto"]
    else:
        maker = source_maker_paste.PasteMaker(entries, search_url=search_url, **_hooks(server, job))
        result = maker.run_pasted()
        editing = source_maker_edit.Editing(maker, result)
        server.making = editing if editing.draft is not None else None
    made = {**_made(result, editing, ""), "pasted": result["pages"]}
    return made if current is None else {**made, "draft": result["source"]}


def _editing(server: Any, source: dict[str, Any], params: dict[str, Any]) -> Any:
    """The last run; after a lost process a new one for the same site.  ``usedRequests``: what the front end counted so far."""
    if server.making is None:
        server.making = source_maker_edit.start_over(str(source.get("bookSourceUrl") or ""),
                                                     used=int(_number(params, "usedRequests", 0, 0, source_maker.HARD_MAX_REQUESTS)))
    return server.making


def _on_site(server: Any, job: Any, params: dict[str, Any], action: Any) -> dict[str, Any]:
    editing = _editing(server, _source(params), params)
    editing.begin(**_hooks(server, job), verification=_window(server, job, params), max_requests=_max_requests(params),
                  interval=_number(params, "interval", 0.0, 0.0, 30.0))
    return {**action(editing), **editing.overview()}


def rpc_try(server: Any, job: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Read the page of one ``stage`` again (from ``address`` when the user gave one)."""
    return _on_site(server, job, params, lambda editing: editing.try_stage(_source(params), str(params["stage"]), str(params.get("address") or "").strip()))


def rpc_verify(server: Any, job: Any, params: dict[str, Any]) -> dict[str, Any]:
    """The full validation of the edited ``source``."""
    return _on_site(server, job, params, lambda editing: editing.verify(_source(params)))


def rpc_preview(server: Any, params: dict[str, Any]) -> dict[str, Any]:
    """What ``fields`` give on the pages already read.  No request."""
    source = _source(params)
    fields = [str(path) for path in params.get("fields") or []]
    try:
        editing = _editing(server, source, params)
    except ValueError:  # no run and half an address: nothing to compute on, the other fields are still checked
        return {"fields": source_maker_edit.without_pages(source, fields)}
    return {"fields": editing.preview(source, fields)}


def rpc_candidates(server: Any, params: dict[str, Any]) -> dict[str, Any]:
    source = _source(params)
    return _editing(server, source, params).candidates(source, str(params.get("field") or ""))


def rpc_text(server: Any, params: dict[str, Any]) -> dict[str, Any]:
    """The source as an importable JSON array, or what still keeps it from being one."""
    source = _source(params)
    blockers = source_maker_edit.Editing.blockers(source)
    return {"blockers": blockers, "text": "" if blockers else source_maker.source_edit.dumps_sources([source])}
