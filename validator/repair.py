"""R332 「修复书源」: take the sources that did not pass in a finished validation run and try to bring them back.

Per source, stopping at the first step that works: test again (slower, longer) for timeouts and server errors; name a
phone as the browser when the site cuts every connection of a computer (R340, never past a check of the site); apply
the repair suggestions the debugger is sure about; and, when the optional ``repair_extra`` module is shipped, the
further step it offers.  A source counts as fixed only when the exact JSON that will be saved passes the full chain.

Changed records are then written back into the user's file(s) (``repair_writeback``).  Everything else goes to a new ``repair_<time>`` folder next to the run:
``input_snapshot.json`` (a byte copy of what was read), ``input_location.json`` (where it was), ``original_sources.json`` (the records worked on, written
before anything starts), ``repair_report.json`` (state, rewritten after every source: a stopped or crashed repair is
continued from it), ``candidates.json`` (the new records), ``repaired_sources.json`` and ``merged_sources.json`` (the
input with only the fixed records replaced, every other byte as it was).
"""

from __future__ import annotations

import copy
import importlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

try:  # package import (CLI / PyInstaller) or top-level import (scripts / tests)
    from . import app_profiles, debug_engine, debug_trace, fix_suggester, source_edit  # type: ignore[attr-defined]
    from . import repair_writeback  # type: ignore[attr-defined]
    from . import validate_source_packages as vsp  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover - exercised only outside the package
    import app_profiles  # type: ignore[no-redef]
    import debug_engine  # type: ignore[no-redef]
    import debug_trace  # type: ignore[no-redef]
    import fix_suggester  # type: ignore[no-redef]
    import repair_writeback  # type: ignore[no-redef]
    import source_edit  # type: ignore[no-redef]
    import validate_source_packages as vsp  # type: ignore[no-redef]


def _load_extra() -> Any:
    name = f"{__package__}.repair_extra" if __package__ else "repair_extra"
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if (exc.name or "").rpartition(".")[2] == "repair_extra":
            return None
        raise


extra = _load_extra()

RPC_METHOD = "repair"
REPORT_NAME = "repair_report.json"
SNAPSHOT_NAME = "input_snapshot.json"
ORIGINAL_NAME = "original_sources.json"
CANDIDATES_NAME = "candidates.json"
LOCATION_NAME = "input_location.json"  # where the input was: a path on this computer, kept out of the report
REPAIRED_NAME = "repaired_sources.json"
MERGED_NAME = "merged_sources.json"
RUN_REPORT_NAME = "validation_report.json"
DIR_PREFIX = "repair_"
STATUSES = ("fixed", "partial", "wait", "failed", "skipped", "pending")
MAX_PARALLEL_FIXES = 2  # repairing talks to a site much more than testing does
FLUSH_SECONDS = 2.0  # how often at most the large result files are rewritten while a repair runs
REPLACE_TRIES = 10  # a file someone is reading cannot be replaced for a moment
READABLE_NOTE = "搜索和阅读不受影响，只有发现没修好"
SAVE_FAILED = "有结果没能写进结果文件夹（文件被占用或磁盘已满）。关掉正在打开它的程序后，点「继续」或重新保存。"

#: group -> (label, what is done; ``None``: left alone, the text is then the reason)
_GROUPS: dict[str, tuple[str, str | None, str]] = {
    "retest": ("超时、连接中断或服务器出错", "再测一次（同时测得少一些，时限与 App 单独校验相同）", ""),
    "rules": ("搜索、发现、目录或正文取不到", "按可靠的修复建议调整，再完整检查一遍（规则失效的多数没有现成修复建议）", ""),
    "moved": ("页面地址失效（404 / 405）", "按可靠的修复建议调整，再完整检查一遍", ""),
    "discovery": ("可以阅读，发现失效", "再试一次发现，还不行就只修发现；不改搜索和阅读的规则，没修好也不影响阅读", ""),
    "denied": ("网站拒绝访问或要求验证", None, "网站要求登录或验证，请在工作台里查看"),
    "rate": ("网站限制了访问频率", None, "过一段时间再检测"),
    "appcheck": ("需在 App 确认", None, "电脑端判断不了，请在 App 里校验这个书源"),
    "applimit": ("App 当前版打不开这类地址", None, "书源没有写错，要等 App 更新"),
    "unreachable": ("证书、域名有问题或拒绝连接", None, "网站连不上，改规则解决不了"),
    "rendered": ("付费或需要网页渲染", None, "不处理付费内容和必须网页渲染的书源"),
    "disabled": ("书源已停用", None, "停用的书源没有检查"),
    "files": ("只提供文件下载", None, "不能在线阅读"),
    "local": ("内网地址", None, "没有发出请求"),
    "badurl": ("书源地址无效", None, "地址不是一个有效的网址"),
    "missing": ("在原文件里找不到", None, "原文件可能已经改过"),
}
_ORDER = tuple(_GROUPS)


def _group_info(group: str) -> tuple[str, str | None, str]:
    label, action, reason = _GROUPS[group]
    if extra is not None:
        action, reason = extra.describe(group, action, reason)
    return label, action, reason


def classify(result: dict[str, Any]) -> str:
    """The group of one result of a validation report that is not a pass."""
    reason = str(result.get("failureReason") or "").lower()
    # A regex this computer cannot read: whatever else went wrong, a rule changed because of it could break one that works in the App.
    if app_profiles.APP_ONLY_REGEX_SYNTAX in (result.get("appOnlyReasons") or []):
        return "appcheck"
    if result.get("appVerdict") == "readable":  # a discovery only the App can judge has nothing to repair
        return "appcheck" if reason == app_profiles.NEEDS_APP_CHECK_REASON else "discovery"
    if reason == "disabled":
        return "disabled"
    if "download-only" in reason:
        return "files"
    if "paid content" in reason:
        return "rendered"
    if result.get("appVerdict") == "needsAppCheck" and (
            reason == app_profiles.NEEDS_APP_CHECK_REASON or "tlsChain" in (result.get("appOnlyReasons") or [])):
        return "appcheck"
    if result.get("contentRefusal"):  # R347: the page of a volume row is a verification, a login, a limit or an error
        return {"rateLimited": "rate", "notFound": "moved", "serverError": "retest"}.get(result["contentRefusal"], "denied")
    if result.get("searchInterval") and result.get("searchNeedsUser"):  # waiting does not help
        return "denied"
    if result.get("searchInterval"):  # the second test comes after a short interval has passed
        return "retest" if int(result["searchInterval"]) <= app_profiles.LONGEST_SEARCH_WAIT else "rate"
    if reason == vsp.NETWORK_ERROR_REASON_PREFIX + vsp.APP_URL_FILTER_CATEGORY:
        return "applimit"
    if reason.startswith(vsp.NETWORK_ERROR_REASON_PREFIX):
        kind = reason[len(vsp.NETWORK_ERROR_REASON_PREFIX):]
        if "rate limit" in kind:
            return "rate"
        if kind.startswith("http "):
            status = int(kind[5:8]) if kind[5:8].isdigit() else 0
            if status == 429:
                return "rate"
            if status >= 500:
                return "retest"
            if status in (404, 405):
                return "moved"
            return "denied" if status in (401, 403) else "rules"
        if kind in ("dns", "tls", "connection refused"):
            return "unreachable"
        if "non-public" in kind:
            return "local"
        return "rules" if kind == "too many redirects" else "retest"
    if result.get("appVerdict") == "timeout" or "timeout" in reason:
        return "retest"
    if result.get("appVerdict") == "needsInteraction" or "interactive verification" in reason:
        return "denied"
    if "invalid base url" in reason:
        return "badurl"
    if "exception" in reason or "connectivity" in reason:
        return "retest"
    return "rules"


# ---------------------------------------------------------------------------
# reading the input without losing a byte of it
# ---------------------------------------------------------------------------

_SPACE = re.compile(r"[\s,]*")


def _array_spans(text: str, at: int) -> list[tuple[int, int, Any]]:
    """``(start, end, value)`` of every element of the JSON array that opens at ``text[at]``."""
    decoder = json.JSONDecoder()
    spans: list[tuple[int, int, Any]] = []
    position = at + 1
    while True:
        position = _SPACE.match(text, position).end()  # type: ignore[union-attr]
        if text.startswith("]", position):
            return spans
        value, end = decoder.raw_decode(text, position)
        spans.append((position, end, value))
        position = end


def record_spans(text: str) -> list[tuple[int, int, Any]] | None:
    """Where each source sits in ``text``; ``None`` when it is not plain JSON."""
    try:
        start = _SPACE.match(text, 1 if text.startswith("\ufeff") else 0).end()  # type: ignore[union-attr]
        if text.startswith("[", start):
            return _array_spans(text, start)
        value, end = json.JSONDecoder().raw_decode(text, start)
        if text[end:].strip() or not isinstance(value, dict):
            return None
        for name in ("sources", "bookSources", "list", "data"):
            if isinstance(value.get(name), list):
                for found in re.finditer(rf'"{name}"\s*:\s*\[', text):
                    spans = _array_spans(text, found.end() - 1)
                    if [span[2] for span in spans] == value[name]:
                        return spans
                return None
        return [(start, end, value)]
    except (ValueError, RecursionError):
        return None


def read_input(path: str | Path, origins: list[str | None] | None = None) -> tuple[bytes, bool]:
    """The snapshot of a file or folder input: ``(bytes, rewritten)``.  One plain JSON file is copied as it is;
    a folder becomes one array of the untouched record texts.  ``rewritten``: some file had to be re-serialised.
    ``origins`` receives, per record, the name of the file it sits in (``None``: not plain JSON, not writable)."""
    origins = [] if origins is None else origins
    target = Path(path).expanduser()
    if target.is_file():
        data = target.read_bytes()
        try:
            found = record_spans(data.decode("utf-8"))
            if found is not None:
                origins += [target.name] * len(found)
                return data, False
        except UnicodeDecodeError:
            pass
        sources, _names = vsp.load_sources_from_paths([target])
        origins += [None] * len(sources)
        return (json.dumps(sources, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), True
    parts: list[str] = []
    rewritten = False
    for file in vsp.discover_json_files(target):
        try:
            text = file.read_bytes().decode("utf-8")
            spans = record_spans(text)
        except (OSError, UnicodeDecodeError):
            spans = None
        if spans is not None:
            kept = [text[start:end] for start, end, value in spans if isinstance(value, dict)]
            parts += kept
            origins += [file.name] * len(kept)
        else:
            loaded = vsp.load_json_file(file)
            rewritten = rewritten or bool(loaded)
            parts += [json.dumps(item, ensure_ascii=False, indent=2) for item in loaded]
            origins += [None] * len(loaded)
    return ("[\n" + ",\n".join(parts) + "\n]\n").encode("utf-8"), rewritten


def _parse_snapshot(data: bytes) -> tuple[str, list[tuple[int, int, Any]]]:
    text = data.decode("utf-8")
    spans = record_spans(text)
    if spans is None:
        raise ValueError("读不出原来的书源文件")
    return text, spans


def splice(text: str, spans: list[tuple[int, int, Any]], replaced: dict[int, dict[str, Any]]) -> str:
    """``text`` with the records at ``replaced`` swapped; everything else stays byte for byte."""
    out: list[str] = []
    done = 0
    newline = "\r\n" if "\r\n" in text else "\n"
    for index in sorted(replaced):
        start, end, _value = spans[index]
        out += [text[done:start], json.dumps(replaced[index], ensure_ascii=False, indent=2).replace("\n", newline)]
        done = end
    out.append(text[done:])
    return "".join(out)


_DISCOVERY_FIELDS = ("exploreUrl", "exploreScreen", "ruleExplore")


def changes_only_discovery(original: dict[str, Any], repaired: dict[str, Any]) -> bool:
    """R339 (SourceRepairPlanner.changesOnlyDiscovery): nothing but the discovery differs. A source that can be read gets no other repair."""
    return all(original.get(key) == repaired.get(key)
               for key in {*original, *repaired} - set(_DISCOVERY_FIELDS))


def _works(result: dict[str, Any]) -> bool:
    return bool(result.get("passed")) or result.get("verdict") == "readable"


def _url_key(value: Any) -> str:
    return vsp.normalize_book_source_url(str(value or ""))


def _failed(report: dict[str, Any], spans: list[tuple[int, int, Any]],
            only: str | None = None) -> list[dict[str, Any]]:
    """One entry per result that is not a pass, tied to its record in the input (the last one of that address and name:
    the one an import keeps)."""
    by_url: dict[str, list[int]] = {}
    for index, (_start, _end, value) in enumerate(spans):
        if isinstance(value, dict):
            by_url.setdefault(_url_key(value.get("bookSourceUrl")), []).append(index)
    out = []
    for result in report.get("results") or []:
        if not isinstance(result, dict) or result.get("appVerdict", "pass" if result.get("ok") else "invalid") == "pass":
            continue
        url = _url_key(result.get("bookSourceUrl"))
        if only is not None and url != _url_key(only):
            continue
        found = by_url.get(url, [])
        named = [i for i in found if str(spans[i][2].get("bookSourceName") or "") == str(result.get("bookSourceName") or "")]
        index = (named or found or [None])[-1]
        entry = {}
        if result.get("searchKeyword"):  # R340: the word that found the book; every check of the repair goes on with it
            entry["keyword"] = str(result["searchKeyword"])
        if result.get("emptyAnswer") or (result.get("networkError") or {}).get("category") == "connection reset":
            entry["dropped"] = True
        if result.get("searchInterval"):
            entry["refused"] = True  # the site said why it did not answer: `identity` is out of the question
            if int(result["searchInterval"]) <= app_profiles.LONGEST_SEARCH_WAIT and not result.get("searchNeedsUser"):
                entry["interval"] = int(result["searchInterval"])
        out.append({**entry, "index": index, "name": str(result.get("bookSourceName") or "（无名）"), "url": safe_url(url),
                    "group": classify(result) if index is not None else "missing", "others": max(0, len(found) - 1)})
    return out


def safe_url(url: str) -> str:
    """An address fit for the report: no user name, no query, no fragment."""
    try:
        parts = urlsplit(url)
        if not parts.netloc:
            return url.partition("?")[0].partition("#")[0][:200]
        return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}"
    except ValueError:
        return ""


def read_run_report(run_dir: str | Path) -> dict[str, Any]:
    try:
        data = json.loads((Path(run_dir) / RUN_REPORT_NAME).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        raise ValueError("没有读到这次验证的结果报告") from None
    if not isinstance(data, dict):
        raise ValueError("结果报告的格式不对")
    return data


def plan(run_dir: str | Path, input_path: str | Path, only: str | None = None) -> dict[str, Any]:
    """What a repair of this run would do, without a single request."""
    data, _rewritten = read_input(input_path)
    entries = _failed(read_run_report(run_dir), _parse_snapshot(data)[1], only)
    groups, skipped = [], []
    for group in _ORDER:
        mine = [entry for entry in entries if entry["group"] == group]
        if not mine:
            continue
        label, action, reason = _group_info(group)
        item = {"id": group, "label": label, "count": len(mine), "names": [entry["name"] for entry in mine[:5]]}
        if action is None:
            skipped.append({**item, "reason": reason})
        else:
            groups.append({**item, "action": action})
    return {"total": len(entries), "groups": groups, "skipped": skipped}


def _write(path: Path, data: bytes | str) -> None:
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    for attempt in range(1, REPLACE_TRIES + 1):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES:
                temporary.unlink(missing_ok=True)
                raise
            time.sleep(0.1)


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _new_dir(parent: Path) -> Path:
    name = DIR_PREFIX + datetime.now().strftime("%Y%m%d_%H%M%S")
    parent.mkdir(parents=True, exist_ok=True)
    for suffix in ["", *(f"_{n}" for n in range(2, 100))]:
        try:
            (parent / (name + suffix)).mkdir()
            return parent / (name + suffix)
        except FileExistsError:
            continue
    raise OSError("结果文件夹创建失败")


class Session:
    """One ``repair_<time>`` folder."""

    def __init__(self, directory: str | Path) -> None:
        self.dir = Path(directory)
        self.lock = threading.RLock()
        self.unsaved = False
        self._flushed = 0.0
        self._timer: threading.Timer | None = None
        try:
            self.state = json.loads((self.dir / REPORT_NAME).read_text(encoding="utf-8"))
            self.text, self.spans = _parse_snapshot((self.dir / SNAPSHOT_NAME).read_bytes())
        except (OSError, ValueError, RecursionError):
            raise ValueError("这个修复结果读不出来") from None
        # new records that are there but cannot be read are not "none": acting on that would put old ones back
        self.broken = False
        self.candidates: dict[int, dict[str, Any]] = {}
        try:
            stored = repair_writeback._read_json(self.dir / CANDIDATES_NAME)
            self.candidates = {int(k): dict(v) for k, v in (stored or {}).items()}
            self.broken = stored is None and any(
                item["status"] in ("fixed", "partial") for item in self.state["items"])
        except (ValueError, TypeError, AttributeError):
            self.broken = True

    @classmethod
    def create(cls, run_dir: str | Path, input_path: str | Path, groups: list[str] | None = None,
               only: str | None = None) -> "Session":
        report = read_run_report(run_dir)
        origins: list[str | None] = []
        data, rewritten = read_input(input_path, origins)
        text, spans = _parse_snapshot(data)
        items = []
        for entry in _failed(report, spans, only):
            label, action, reason = _group_info(entry["group"])
            if action is not None and groups is not None and entry["group"] not in groups:
                continue
            others = entry.pop("others")
            item = {**entry, "label": label, "status": "pending" if action is not None else "skipped",
                    "steps": [], "reason": "" if action is not None else reason, "notes": [], "changes": [],
                    "checks": {}, "selected": False}
            if others and entry["index"] is not None:
                item["notes"].append(f"文件里还有 {others} 条同网址的记录没有改")
            items.append(item)
        if not items:
            raise ValueError("没有要处理的书源")
        directory = _new_dir(Path(run_dir).parent)
        state = {"version": 1, "createdAt": datetime.now().isoformat(timespec="seconds"),
                 "inputName": Path(input_path).name, "items": items,
                 "notes": ["原文件不是标准 JSON，合并文件重新排版过"] if rewritten else []}
        # the originals are safe on disk before anything else happens
        _write(directory / SNAPSHOT_NAME, data)
        _write(directory / LOCATION_NAME, _dump({
            "inputPath": os.path.abspath(str(input_path)), "inputName": Path(input_path).name,
            "folder": Path(input_path).expanduser().is_dir(), "origins": origins,
            "autoSave": True}))  # the user was told on the card that started this repair
        _write(directory / ORIGINAL_NAME, "[\n" + ",\n".join(
            text[spans[item["index"]][0]:spans[item["index"]][1]]
            for item in items if item["index"] is not None) + "\n]\n")
        _write(directory / REPORT_NAME, _dump(state))
        session = cls(directory)
        session.save()
        return session

    # -- state ----------------------------------------------------------------------------------------------------
    def record(self, item: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(self.spans[item["index"]][2])

    def replaced(self) -> dict[int, dict[str, Any]]:
        return {item["index"]: self.candidates[item["index"]] for item in self.state["items"]
                if item["index"] in self.candidates
                and (item["status"] == "fixed" or (item["status"] == "partial" and item["selected"]))}

    def save(self) -> None:
        """Everything, now."""
        with self.lock:
            self._save_state()
            self._save_outputs()

    def _save_state(self) -> None:
        # the new records before the report that calls them fixed
        if self.broken:
            return  # what is on disk is never written over with less
        _write(self.dir / CANDIDATES_NAME, _dump({str(k): v for k, v in self.candidates.items()}))
        _write(self.dir / REPORT_NAME, _dump(self.state))

    def _save_outputs(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self.broken:
            return
        self._flushed = time.monotonic()
        repair_writeback.apply(self)  # the user's file first: it does not depend on the copies below
        _write(self.dir / REPAIRED_NAME, self.output("repaired"))
        _write(self.dir / MERGED_NAME, self.output("merged"))

    def output(self, which: str) -> bytes:
        """The content of ``merged`` or ``repaired`` as the state says now, whether or not the file could be written."""
        with self.lock:
            if self.broken:
                raise ValueError(repair_writeback.RECORDS_UNREADABLE)
            replaced = self.replaced()
            if which != "merged":
                return _dump([app_profiles.without_validation_marks(replaced[k]) for k in sorted(replaced)]).encode("utf-8")
            changed = {k: v for k, v in replaced.items() if v != self.spans[k][2]}  # a source that only needed
            return splice(self.text, self.spans, changed).encode("utf-8")  # a second test stays as it was

    def input_path(self) -> str:
        try:
            return str(json.loads((self.dir / LOCATION_NAME).read_text(encoding="utf-8")).get("inputPath") or "")
        except (OSError, ValueError, AttributeError):
            return ""

    def checkpoint(self) -> None:
        """While a repair runs: the state at once, the large files at most every ``FLUSH_SECONDS``.  A file that
        cannot be written is remembered, and changes nothing about what was found."""
        with self.lock:
            try:
                self._save_state()
                wait = self._flushed + FLUSH_SECONDS - time.monotonic()
                if wait <= 0:
                    self._save_outputs()
                elif self._timer is None:
                    self._timer = threading.Timer(wait, self._flush_later)
                    self._timer.daemon = True
                    self._timer.start()
            except OSError:
                self.unsaved = True

    def _flush_later(self) -> None:
        with self.lock:
            if self._timer is None:  # written in the meantime
                return
            self._timer = None
            try:
                self._save_outputs()
            except OSError:
                self.unsaved = True

    def finalize(self) -> None:
        """At the end and on a stop: write everything; says so in ``unsaved`` when that is not possible."""
        try:
            self.save()
            self.unsaved = False
        except OSError:
            self.unsaved = True

    def sync(self) -> None:
        """After a repair that was killed: bring the large files up to the report."""
        with self.lock:
            if self.broken:
                return
            # by content: file times are too coarse to order writes made moments apart
            stale = any(not (self.dir / name).is_file() or (self.dir / name).read_bytes() != self.output(which)
                        for name, which in ((REPAIRED_NAME, "repaired"), (MERGED_NAME, "merged")))
            if stale:
                self._save_outputs()
            else:
                repair_writeback.apply(self)  # a write that was refused earlier

    def select(self, indexes: list[int]) -> None:
        """Which of the partly working results the user wants in the saved files."""
        with self.lock:
            for item in self.state["items"]:
                item["selected"] = item["status"] == "partial" and item["index"] in indexes
            self.save()

    def view(self) -> dict[str, Any]:
        with self.lock:
            items = copy.deepcopy(self.state["items"])
            counts = {status: sum(1 for item in items if item["status"] == status) for status in STATUSES}
            return {"dir": str(self.dir), "createdAt": self.state["createdAt"], "inputName": self.state["inputName"],
                    "items": items, "counts": counts, "total": len(items), "notes": list(self.state["notes"]),
                    "repaired": str(self.dir / REPAIRED_NAME), "merged": str(self.dir / MERGED_NAME),
                    "labels": dict(extra.LABELS) if extra is not None else {},
                    "writeback": repair_writeback.summary(self)}

    # -- the work -------------------------------------------------------------------------------------------------
    def run(self, controller: Any, emit: Callable[[dict[str, Any]], None], *, options: dict[str, Any] | None = None,
            verify_index: int | None = None, verification: Any = None) -> str:
        """Work through what is pending (or the one source the user is now verifying).  ``done`` or ``cancelled``."""
        if self.broken:
            raise ValueError(repair_writeback.RECORDS_UNREADABLE)
        held = repair_writeback.claim(self)  # nobody else writes these files while this repair runs
        try:
            return self._run(controller, emit, options, verify_index, verification)
        finally:
            for token in held:
                repair_writeback.release(token)

    def _run(self, controller: Any, emit: Callable[[dict[str, Any]], None], options: dict[str, Any] | None,
             verify_index: int | None, verification: Any) -> str:
        worker = _Worker(self, controller, emit, options or {}, verification)
        if verify_index is not None:
            for item in self.state["items"]:
                if item["index"] == verify_index and item["status"] == "wait" and extra is not None:
                    worker.guard(item, worker.further)
        else:
            retests = [item for item in self.state["items"] if item["status"] == "pending" and item["group"] == "retest"]
            workers = max(1, int(worker.number("workers", 8)) // 2)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(lambda item: worker.guard(item, worker.retest), retests))
            rest = [item for item in self.state["items"] if item["status"] == "pending" and item["group"] != "retest"]
            with ThreadPoolExecutor(max_workers=MAX_PARALLEL_FIXES) as pool:
                list(pool.map(lambda item: worker.guard(item, worker.repair), rest))
        self.finalize()
        return "cancelled" if controller.cancelled else "done"


def _debug_key(source: dict[str, Any], discovery: bool = False) -> str:
    """What the workbench would be given to try this source out: a search word, else its first discovery page."""
    if source.get("searchUrl") and not discovery:
        rules = source.get("ruleSearch") if isinstance(source.get("ruleSearch"), dict) else {}
        return vsp.candidate_validation_keywords(str(rules.get("checkKeyWord") or ""))[0]
    for line in str(source.get("exploreUrl") or "").splitlines():
        title, separator, url = line.partition("::")
        if separator and url.strip() and not title.lstrip().startswith(("[", "@", "<")):
            return line.strip()
    return ""


def _check_keyword(record: dict[str, Any]) -> str:
    rules = record.get("ruleSearch")
    return str((rules if isinstance(rules, dict) else {}).get("checkKeyWord") or "")


def _wait(seconds: float, controller: Any) -> None:
    ends = time.monotonic() + seconds
    while (left := ends - time.monotonic()) > 0:
        if controller.cancelled:
            raise debug_trace.DebugCancelled()
        time.sleep(min(left, 0.5))


class _Worker:
    def __init__(self, session: Session, controller: Any, emit: Callable[[dict[str, Any]], None],
                 options: dict[str, Any], verification: Any) -> None:
        self.session, self.controller, self.emit = session, controller, emit
        self.options, self.verification = options, verification
        self.sites: dict[str, threading.Lock] = {}

    def number(self, key: str, default: float) -> float:
        value = self.options.get(key)
        return float(value) if isinstance(value, (int, float)) and value >= 0 else default

    def publish(self, item: dict[str, Any], step: str = "") -> None:
        view = self.session.view()
        self.emit({"kind": "repair.update", "current": item["name"], "step": step, "counts": view["counts"],
                   "total": view["total"], "item": copy.deepcopy(item), "writeback": view["writeback"]})

    def step(self, item: dict[str, Any], text: str) -> None:
        if self.controller.cancelled:
            raise debug_trace.DebugCancelled()
        with self.session.lock:
            item["steps"].append(text)
        self.publish(item, text)

    def finish(self, item: dict[str, Any], status: str, reason: str = "") -> None:
        with self.session.lock:
            item["status"], item["reason"] = status, reason
            self.session.checkpoint()
        self.publish(item)

    def guard(self, item: dict[str, Any], work: Callable[[dict[str, Any]], None]) -> None:
        """One source.  A stop leaves it as it was; an error of ours is said without the details of the source."""
        if self.controller.cancelled:
            return
        host = urlsplit(str(self.session.spans[item["index"]][2].get("bookSourceUrl") or "")).hostname or ""
        with self.session.lock:
            lock = self.sites.setdefault(host, threading.Lock())
        try:
            with lock:  # one source of a site at a time
                work(item)
        except debug_trace.DebugCancelled:
            pass
        except Exception:  # noqa: BLE001 - one broken source must not end the repair
            self.finish(item, "failed", "处理时程序出错了")

    def pause(self, item: dict[str, Any]) -> None:
        """R340: the site named the seconds between two searches: every search of this source waits them out first."""
        seconds = int(item.get("interval") or 0)
        if seconds:
            self.publish(item, f"等 {seconds + 1} 秒（网站限制搜索间隔）")
            _wait(seconds + 1, self.controller)

    def validate(self, record: dict[str, Any], factor: int = 1, item: dict[str, Any] | None = None) -> dict[str, Any]:
        """`item`: the source this record belongs to; its check goes on with the word and the pause that are known (`watched`)."""
        return self._check(record, factor, None) if item is None else self.watched(item, record, factor)[0]

    def _check(self, record: dict[str, Any], factor: int, item: dict[str, Any] | None) -> dict[str, Any]:
        # R334: the limits of the App's own repair: a patient second test, and one check of the changed rules
        keyword = str((item or {}).get("keyword") or "")
        if keyword and _check_keyword(record) != _check_keyword(self.session.record(item)):
            keyword = ""
        with vsp.checking_a_repair(keyword):
            return debug_engine.validate_one(
                copy.deepcopy(record), controller=self.controller,
                quick_timeout=int(self.number("quickTimeout", 8) * factor),
                source_timeout=app_profiles.APP_RECHECK_TIMEOUT_SECONDS if factor > 1 else app_profiles.APP_REPAIR_CHECK_TIMEOUT_SECONDS)

    def watched(self, item: dict[str, Any], record: dict[str, Any], factor: int = 1) -> tuple[dict[str, Any], set[str]]:
        """A check, and what the site did to its requests (`vsp.watching_access`). When the site names an interval of at most 30 seconds,
        longer than what was waited for already, it waits and checks once more; that check is the result then."""
        self.pause(item)
        result, signals = self._look(item, record, factor)
        seconds = int((result.get("detail") or {}).get("searchInterval") or 0)
        needs_user = (result.get("detail") or {}).get("searchNeedsUser")
        if not needs_user and int(item.get("interval") or 0) < seconds <= app_profiles.LONGEST_SEARCH_WAIT:
            with self.session.lock:
                item["interval"] = seconds
            self.pause(item)
            refusals = signals - {vsp.DROPPED, "interval"}  # these stay, whatever the second check meets
            result, signals = self._look(item, record, factor)
            signals |= refusals
        return result, signals

    def _look(self, item: dict[str, Any], record: dict[str, Any], factor: int) -> tuple[dict[str, Any], set[str]]:
        with vsp.watching_access() as signals:
            result = self._check(record, factor, item)
        detail = result.get("detail") or {}
        if result.get("verdict") == "needsInteraction" or detail.get("suppressedInteractions") \
                or "paid content" in str(detail.get("failureReason") or ""):
            signals.add("login")
        return result, signals

    def identity(self, item: dict[str, Any], signals: set[str] | None = None) -> bool:
        """R340 (SourceRepairMobileIdentity): the site cuts the connection, or answers nothing, when the browser is that of a computer. Only
        then the source is checked once as a phone, and only a full pass is kept. A verification, a login, a limit, a paid page or a 403
        anywhere, the discovery included, is the site's own decision and ends this before a phone is named once (`app_profiles.page_signal`).
        `signals`: from a check that was just made. ``True``: the source is done."""
        original = self.session.record(item)
        changed = None if item.get("refused") else app_profiles.with_phone_identity(original)
        if changed is None:
            return False
        looked_at_discovery = False
        if signals is None:
            self.step(item, "重新测试")
            result, signals = self.watched(item, original)
            if result.get("passed"):
                self.succeed(item, original, result)
                return True
            looked_at_discovery = result.get("verdict") == "readable"
        if signals == {vsp.DROPPED} and not looked_at_discovery and str(original.get("exploreUrl") or "").strip():
            with vsp.watching_access() as signals:  # a check that fails on the way to a chapter leaves the discovery out
                debug_engine.retry_discovery(original, {"stages": {}}, controller=self.controller,
                                             source_timeout=app_profiles.APP_REPAIR_CHECK_TIMEOUT_SECONDS)
            signals.add(vsp.DROPPED)
        if signals != {vsp.DROPPED}:
            return False
        self.step(item, "改用手机版标识")
        result, met = self.watched(item, changed)
        if not result.get("passed") or met - {vsp.DROPPED, "status", "moved"}:
            return False
        self.step(item, "用原来的标识再核对一次")
        again, met = self.watched(item, original)
        if again.get("passed"):  # the site is back: nothing to change
            self.succeed(item, original, again, reason="重测恢复，规则没有改动")
            return True
        if met != {vsp.DROPPED}:
            return False
        self.succeed(item, changed, result, reason="网站会断开电脑版浏览器的连接，已改用手机版标识")
        return True

    def succeed(self, item: dict[str, Any], record: dict[str, Any], result: dict[str, Any],
                partial: list[str] | None = None, reason: str = "") -> None:
        original = self.session.record(item)
        detail = result.get("detail") or {}
        with self.session.lock:
            item["checks"] = {key: detail[name] for key, name in (
                ("book", "detailBookName"), ("chapters", "tocUniqueChapterCount"), ("chars", "contentPreviewChars"))
                if detail.get(name)}
            item["changes"] = [change["path"] for change in source_edit.diff_values(original, record)]
            self.session.candidates[item["index"]] = record
        self.finish(item, "partial" if partial else "fixed", "；".join(partial or []) or reason)

    def retest(self, item: dict[str, Any]) -> None:
        self.step(item, "重新测试")
        record = self.session.record(item)
        result, signals = self.watched(item, record, 2)
        if result.get("passed"):
            self.succeed(item, record, result)
            return
        with self.session.lock:
            item["dropped"] = vsp.DROPPED in signals
            if item.get("interval"):  # seen in a check of the source as it is: the site refuses, whatever came after
                item["refused"] = True
        detail = result.get("detail") or {}
        if result.get("verdict") == "readable" and app_profiles.APP_ONLY_REGEX_SYNTAX not in (detail.get("appOnlyReasons") or []):  # R339: it can be read after all; what is left is its discovery
            with self.session.lock:
                item["group"], item["label"], item["readable"] = "discovery", _group_info("discovery")[0], True
            self.publish(item)
            return
        group = classify({"failureReason": detail.get("failureReason") or result.get("failureReason"),
                          "appVerdict": result.get("verdict"), "appOnlyReasons": detail.get("appOnlyReasons"),
                          "contentRefusal": detail.get("contentRefusal"),
                          "searchInterval": detail.get("searchInterval"), "searchNeedsUser": detail.get("searchNeedsUser")})
        if group == "retest":
            if not self.identity(item, signals):
                self.finish(item, "failed", str(detail["error"]) if detail.get("searchInterval") else "重测还是超时或连接不上")
            return
        label, action, reason = _group_info(group)
        with self.session.lock:
            item["group"], item["label"] = group, label
        if action is None:
            self.finish(item, "skipped", reason)
        else:
            self.publish(item)  # stays pending: the next round takes it up

    def discovery(self, item: dict[str, Any]) -> None:
        """R339: the source can be read. Only its discovery is tried again and repaired; when that does not help, the verdict stays."""
        record, detail = self.session.record(item), {"stages": dict.fromkeys(("search", "detail", "toc", "content"), True)}
        if not item.get("readable"):  # the second test just looked at it
            self.step(item, "再试一次发现")
            better = debug_engine.retry_discovery(record, detail, controller=self.controller,
                                                  source_timeout=app_profiles.APP_RECHECK_TIMEOUT_SECONDS)
            if better is not None:
                self.succeed(item, record, {"detail": better})
                return
        if item.get("dropped") and self.identity(item):
            return
        if self.suggestions(item):
            return
        if item.get("readable"):
            self.succeed(item, record, {"detail": {}}, reason=f"重新验证后可以正常阅读，规则没有改动；{READABLE_NOTE}")
        else:
            self.finish(item, "failed", READABLE_NOTE)

    def repair(self, item: dict[str, Any]) -> None:
        if item["group"] == "discovery":
            self.discovery(item)
            return
        if item["group"] != "denied" and ((item.get("dropped") and self.identity(item)) or self.suggestions(item)):
            return
        if extra is None:
            self.finish(item, "failed", "没有可靠的修复建议" if item["group"] != "denied" else _group_info("denied")[2])
        else:
            self.further(item)

    def suggestions(self, item: dict[str, Any]) -> bool:
        """Apply what the debugger is sure about; ``True`` when that made the source pass."""
        self.step(item, "查找修复建议")
        self.pause(item)
        source = self.session.record(item)
        readable = item["group"] == "discovery"
        found = debug_engine.debug_source(
            copy.deepcopy(source), (not readable and item.get("keyword")) or _debug_key(source, readable), lambda _event: None,
            timeout=max(30, int(self.number("sourceTimeout", 30))), controller=self.controller)
        if self.controller.cancelled:
            raise debug_trace.DebugCancelled()
        document = source_edit.SourceDocument(source)
        for suggestion in fix_suggester.suggest(source, found.session):
            if not suggestion.patch or (readable and any(
                    str(op.get("path") or "").partition(".")[0] not in _DISCOVERY_FIELDS for op in suggestion.patch)):
                continue
            sure = fix_suggester.is_safe(suggestion)
            if not sure and suggestion.confidence == "high" and suggestion.preview_kind == "online":
                outcome = fix_suggester.preview(source, suggestion, found.session, online=True)
                sure = bool(outcome.get("apply_allowed"))
            if not sure:
                continue
            try:
                fix_suggester.apply_suggestion(document, suggestion)
            except (source_edit.PatchConflict, ValueError, TypeError, KeyError):
                continue
        if not document.changed or (readable and not changes_only_discovery(source, document.working)):
            return False
        self.step(item, "检查修改后的书源")
        record = copy.deepcopy(document.working)
        result = self.validate(record, item=item)
        if not result.get("passed") and (readable or not _works(result)):
            return False
        if _url_key(record.get("bookSourceUrl")) != _url_key(source.get("bookSourceUrl")):
            with self.session.lock:
                item["notes"].append("网站换了地址，导入后是新的一条")
        self.succeed(item, record, result, None if result.get("passed") else [READABLE_NOTE])
        return True

    def further(self, item: dict[str, Any]) -> None:
        extra.run(self, item)


# ---------------------------------------------------------------------------
# the job of the background process
# ---------------------------------------------------------------------------

def rpc_repair(server: Any, job: Any, params: dict[str, Any]) -> dict[str, Any]:
    """``{"dir", "options"?, "verifyIndex"?, "browser"?}``; events are ``repair.update`` (and those of the extra
    step); the terminal payload is ``{"status", "view"}``."""
    def emit(event: dict[str, Any]) -> None:
        server.emit({"id": job.id, "event": event})

    session = Session(str(params.get("dir") or ""))
    index = params.get("verifyIndex") if isinstance(params.get("verifyIndex"), int) else None
    verification = None
    if extra is not None and index is not None and params.get("browser") is True:
        verification = job.verification = extra.verification(emit, lambda: job.controller.cancelled)
    status = session.run(job.controller, emit, options=params.get("options"), verify_index=index,
                         verification=verification)
    payload = {"status": status, "ok": status == "done", "view": session.view()}
    if session.unsaved:
        payload.update(status="error", ok=False, message=SAVE_FAILED)
    return payload


def register(server_class: Any) -> None:
    setattr(server_class, f"m_{RPC_METHOD}", lambda self, job, params: rpc_repair(self, job, params))
