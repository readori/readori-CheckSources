"""R336: put the repaired sources back into the file(s) the user chose.

Only records that changed are written: the fixed ones and the partly working ones the user ticked.  A record is
replaced only when the file still holds what this repair knows (the original text, or what it wrote itself); anything
the user changed or removed in the meantime is left alone.  Every other byte of the file stays as it was.  Before the
first write of a file it is copied beside itself (``<name>.修复前备份_<time>.json``); without that copy nothing is
written.  Where to write comes from ``input_location.json`` only.

One repair writes a file at a time (a lock per file, kept in the system temp folder, never beside the user's files),
and the file is read again immediately before every attempt to replace it.

``writeback.json`` in the repair folder remembers what was written (never part of the report: records may carry the
user's own login data).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

try:  # package import (CLI / PyInstaller) or top-level import (scripts / tests)
    from . import validate_source_packages as vsp  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover - exercised only outside the package
    import validate_source_packages as vsp  # type: ignore[no-redef]

LEDGER_NAME = "writeback.json"
NOT_PLAIN = "原文件不是标准 JSON，重新排版才能写入，所以没有自动覆盖。请用「另存为」。"
GONE = "原文件找不到了"
UNREADABLE = "原文件现在读不出来，没有改它"
NO_BACKUP = "备份没有写成，所以没有改原文件"
BUSY = "原文件写不进去（正在被占用、是只读的，或磁盘已满）。处理后点「重试保存」。"
ATTEMPTS = 3  # the file changed while we were preparing the write
ELSEWHERE = "另一个修复正在写这个文件，完成后点「重试保存」"
ELSEWHERE_RESTORE = "另一个修复正在写这个文件，完成后再点「重试恢复」"
LOCK_UNUSABLE = "系统临时目录里的写入锁建不起来（readori-repair-locks 不可用），没有改原文件"
LOST = "找不到要恢复的文件"
OLD = "这是以前的修复记录，可以另存"
LEDGER_UNREADABLE = "写回记录读不出来，没有改原文件"
RECORDS_UNREADABLE = "修复记录里的新书源读不出来，没有改原文件"
LOCK_DIR = "readori-repair-locks"
_held: dict[str, list[Any]] = {}  # file -> [owning repair folder, count, open lock file]
_held_lock = threading.Lock()


# -- one writer per file -----------------------------------------------------------------------------------------------
def _lock_key(target: Path) -> str:
    return hashlib.sha256(os.path.normcase(str(target)).encode("utf-8", "surrogatepass")).hexdigest()[:32]


def _os_lock(handle: Any) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:  # pragma: no cover - the tool ships for Windows
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


class LockUnavailable(OSError):
    pass


def acquire(owner: str, target: Path) -> str | None:
    """A token when ``owner`` (a repair folder) may write ``target`` now; ``None`` while another repair holds it."""
    key = _lock_key(target)
    with _held_lock:
        if key in _held:
            if _held[key][0] != owner:
                return None
            _held[key][1] += 1
            return key
        try:
            folder = Path(tempfile.gettempdir()) / LOCK_DIR
            folder.mkdir(parents=True, exist_ok=True)
            handle = open(folder / f"{key}.lock", "a+b")  # noqa: SIM115 - held until release
        except OSError as exc:
            raise LockUnavailable(str(exc)) from None
        if not _os_lock(handle):
            handle.close()
            return None
        _held[key] = [owner, 1, handle]
        return key


def release(token: str) -> None:
    with _held_lock:
        entry = _held.get(token)
        if entry is None:
            return
        entry[1] -= 1
        if entry[1] <= 0:
            _held.pop(token)
            entry[2].close()  # closing drops the lock


def _names(session: Any, location: dict[str, Any]) -> list[str]:
    """The files this repair's records sit in."""
    origins = _origins(location)
    return sorted({origins[item["index"]] for item in session.state["items"]
                   if item["index"] is not None and item["index"] < len(origins) and origins[item["index"]]})


def claim(session: Any) -> list[str]:
    """For a whole run: its own record of what was written, and the files it may come to write (those not held by
    somebody else).  What cannot be locked here is said by ``apply``."""
    location = _location(session)
    targets = [session.dir / LEDGER_NAME] + [_target(location, name) for name in _names(session, location)]
    tokens = []
    for target in targets:
        try:
            token = acquire(str(session.dir), target) if target is not None else None
        except OSError:
            token = None
        if token:
            tokens.append(token)
    return tokens


def _repair() -> Any:
    try:
        from . import repair  # type: ignore[attr-defined]
    except ImportError:  # pragma: no cover
        import repair  # type: ignore[no-redef]
    return repair


def _plain(text: str) -> str:
    return text.replace("\r\n", "\n")


def _read_json(path: Path) -> Any:
    """The content, ``None`` when there is no such file; ``ValueError`` when it is there and cannot be read."""
    for attempt in range(5):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (ValueError, RecursionError):
            raise ValueError(path.name) from None
        except OSError:
            if attempt == 4:
                raise ValueError(path.name) from None
            time.sleep(0.05)  # being replaced at this very moment
    return None  # pragma: no cover


def _location(session: Any) -> dict[str, Any]:
    try:
        data = _read_json(session.dir / _repair().LOCATION_NAME)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _origins(location: dict[str, Any]) -> list[str | None]:
    """Which file each record sits in.  Empty for a repair from before this was recorded: it is never written."""
    found = location.get("origins")
    return found if isinstance(found, list) else []


def _writes(location: dict[str, Any]) -> bool:
    return bool(location.get("autoSave") and _origins(location))


def _original(session: Any, index: int) -> str:
    start, end, _value = session.spans[index]
    return _plain(session.text[start:end])


def _formatted(record: dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, indent=2)


def _ledger(session: Any) -> dict[str, Any] | None:
    """``None``: there is a ledger and it cannot be read, so nothing may be assumed."""
    try:
        data = _read_json(session.dir / LEDGER_NAME)
    except ValueError:
        return None
    if data is None:
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("records", {}), dict):
        return None
    # records: index -> {"file": name, "texts": [what the file may hold], "now": what it was last seen to hold,
    # ``None`` once the user changed it}; restore: "" | "done" | "incomplete" | "dropped"
    for key, empty in (("records", {}), ("backups", {}), ("problems", {}), ("edited", []), ("restore", "")):
        data.setdefault(key, empty)
    return data


def _store(session: Any, ledger: dict[str, Any]) -> None:
    repair = _repair()
    repair._write(session.dir / LEDGER_NAME, repair._dump(ledger))


def _target(location: dict[str, Any], name: str) -> Path | None:
    """The file ``name`` of the registered input; ``None`` for anything that is not plainly that."""
    base = str(location.get("inputPath") or "")
    if not base or not name or os.path.basename(name) != name:
        return None
    path = Path(base)
    if location.get("folder"):
        path = path / name
    return Path(os.path.realpath(path))


def _wanted(session: Any, location: dict[str, Any], ledger: dict[str, Any],
            restore: bool) -> dict[str, dict[int, dict[str, Any] | None]]:
    """``file -> {record index: the new record, or ``None`` for the original}``; file ``""``: not known."""
    origins = _origins(location)
    changed = {} if restore else {
        k: v for k, v in session.replaced().items() if v != session.spans[k][2]}
    out: dict[str, dict[int, dict[str, Any] | None]] = {}
    for index in sorted(set(changed) | {int(k) for k in ledger["records"]}):
        name = origins[index] if 0 <= index < len(origins) else None
        name = name or ledger["records"].get(str(index), {}).get("file")
        out.setdefault(name or "", {})[index] = changed.get(index)
    return out


def apply(session: Any, *, manual: bool = False, restore: bool = False) -> str:
    """Bring the input file(s) in line with the state.  Never raises for a file that cannot be written: what happened
    is kept in the ledger.  ``manual``: the user asked, so a restored one is written again.
    Returns why something could not be done at all (another repair, no lock, an old record), or ``""``."""
    with session.lock:
        location = _location(session)
        held: list[str] = []
        blocked: dict[str, str] = {}  # file -> why it may not be written now
        busy = ELSEWHERE_RESTORE if restore else ELSEWHERE

        def lock(target: Path) -> str:
            try:
                token = acquire(str(session.dir), target)
            except LockUnavailable:
                return LOCK_UNUSABLE
            if token is None:
                return busy
            held.append(token)
            return ""

        try:
            # locks first, then the ledger: what it says must not be changed by somebody else while we act on it
            own = lock(session.dir / LEDGER_NAME)
            if own == busy:
                return busy
            for name in _names(session, location):
                target = _target(location, name)
                reason = own or (lock(target) if target is not None else "")
                if reason:
                    blocked[name] = reason
            return _apply(session, location, blocked, lock, manual=manual, restore=restore)
        finally:
            for token in held:
                release(token)


def _apply(session: Any, location: dict[str, Any], blocked: dict[str, str], lock: Any, *, manual: bool,
           restore: bool) -> str:
    ledger = _ledger(session)
    if ledger is None:
        return LEDGER_UNREADABLE
    if session.broken:
        return RECORDS_UNREADABLE
    if not _writes(location) and not ledger["records"] and not ledger["restore"]:
        return OLD if manual or restore else ""
    if restore and not ledger["records"]:
        return next(iter(blocked.values()), "")  # nothing was written, so there is nothing to take back
    if not (manual or restore) and (ledger["restore"] or not _writes(location)):
        return ""
    before = json.dumps(ledger, sort_keys=True, ensure_ascii=False)
    ledger["problems"], edited, refused = {}, [], ""
    for name, records in _wanted(session, location, ledger, restore).items():
        target = _target(location, name)
        if target is None:  # which file: not known
            if restore or any(str(index) in ledger["records"] for index in records):
                ledger["problems"][name or str(location.get("inputName") or "")] = LOST
            else:
                ledger["problems"][str(location.get("inputName") or "")] = NOT_PLAIN
            continue
        try:
            if not target.is_file():
                problem = GONE
            else:
                problem = blocked.get(name) or lock(target) or _apply_file(
                    session, ledger, name, target, records, edited)
        except OSError:
            problem = BUSY
        if problem:
            ledger["problems"][name] = problem
            if problem in (ELSEWHERE, ELSEWHERE_RESTORE, LOCK_UNUSABLE):
                refused = problem
    ledger["edited"] = sorted(set(edited))
    if manual and not refused:
        ledger["restore"] = ""
        ledger.pop("forgot", None)
    if restore:
        ledger["restore"] = "incomplete" if ledger["problems"] else "done"
    if manual or restore or json.dumps(ledger, sort_keys=True, ensure_ascii=False) != before:
        try:
            _store(session, ledger)
        except OSError:
            session.unsaved = True
    return refused


def give_up(session: Any) -> str:
    """「不再恢复」: give up on the files that are gone.  A file that is still there (in use, say) keeps what was
    written into it on record and can still be restored; nothing is written by itself any more."""
    with session.lock:
        try:
            token = acquire(str(session.dir), session.dir / LEDGER_NAME)
        except LockUnavailable:
            token = ""
        if token is None:
            return ELSEWHERE
        try:
            ledger = _ledger(session)
            if ledger is None:
                return LEDGER_UNREADABLE
            if ledger["restore"] != "incomplete":
                return "现在没有需要放弃的恢复"
            location = _location(session)
            kept = {}
            for key, entry in ledger["records"].items():
                target = _target(location, entry.get("file") or "")
                if target is not None and target.is_file():
                    kept[key] = entry
            ledger.update(records=kept, forgot=True, restore="incomplete" if kept else "dropped",
                          problems={n: r for n, r in ledger["problems"].items() if r not in (GONE, LOST)})
            if not kept:
                ledger.update(problems={}, edited=[])
            _store(session, ledger)
            return ""
        finally:
            if token:
                release(token)


def _replace(target: Path, content: bytes, expected: bytes) -> bool:
    """Put ``content`` in place of ``target`` if that still holds ``expected``; ``False`` when it changed meanwhile.
    ``PermissionError`` after the last try; no temporary file is left behind."""
    if not os.access(target, os.W_OK):
        raise PermissionError("read only")
    handle, name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        _keep_attributes(target, temporary)
        tries = _repair().REPLACE_TRIES
        for attempt in range(1, tries + 1):
            if target.read_bytes() != expected:  # nothing between this look and the swap
                return False
            try:
                os.replace(temporary, target)
                return True
            except PermissionError:
                if attempt == tries:
                    raise
                time.sleep(0.1)
        return False  # pragma: no cover
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def _keep_attributes(source: Path, copy: Path) -> None:
    """Permissions, and on Windows the hidden / system / not-indexed marks, as far as they can be carried over."""
    try:
        shutil.copymode(source, copy)
        if os.name == "nt":
            import ctypes

            found = ctypes.windll.kernel32.GetFileAttributesW(str(source))
            if found != -1 and found != 0xFFFFFFFF:
                ctypes.windll.kernel32.SetFileAttributesW(str(copy), found & (0x2 | 0x4 | 0x20 | 0x2000) or 0x80)
    except OSError:
        pass


def _apply_file(session: Any, ledger: dict[str, Any], name: str, target: Path,
                records: dict[int, dict[str, Any] | None], edited: list[int]) -> str:
    repair = _repair()
    for _attempt in range(ATTEMPTS):
        data = target.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return UNREADABLE
        spans = repair.record_spans(text)
        if spans is None:
            return UNREADABLE
        newline = "\r\n" if "\r\n" in text else "\n"
        current = [_plain(text[start:end]) for start, end, _value in spans]
        snapshot = [_plain(session.text[start:end]) for start, end, _value in session.spans]
        claimed: set[int] = set()
        swaps: dict[int, str] = {}
        entries: dict[str, Any] = {}
        done: list[str] = []
        unchanged_by_user: list[int] = []
        gone: list[str] = []  # changed or removed by the user: no longer counted as written
        for index, record in records.items():
            start, end, _value = session.spans[index]
            original = session.text[start:end]
            desired = original if record is None else json.dumps(record, ensure_ascii=False, indent=2)
            desired = _plain(desired)
            key = str(index)
            known = ledger["records"].get(key, {}).get("texts") or [_plain(original)]

            def find(candidates: list[str]) -> int | None:
                for position in range(len(current) - 1, -1, -1):  # the record an import keeps is the last one
                    if position not in claimed and current[position] in candidates:
                        return position
                return None

            position = None
            if current.count(desired) > snapshot.count(desired):  # written already (we may have been cut off)
                position = find([desired])
            if position is None:
                position = find(known)
            if position is None and record is None and current.count(desired) >= snapshot.count(desired):
                done.append(key)  # already back as it was
                continue
            if position is None:
                unchanged_by_user.append(index)
                if key in ledger["records"]:
                    gone.append(key)
                continue
            claimed.add(position)
            if current[position] != desired:
                swaps[position] = desired.replace("\n", newline)
                entries[key] = {"file": name, "texts": [current[position], desired], "now": current[position]}
            else:
                entries[key] = {"file": name, "texts": [desired], "now": desired}
            if record is None:
                done.append(key)
        for key in gone:
            ledger["records"][key]["now"] = None
        if swaps:
            if not _back_up(session, ledger, name, target, data):
                return NO_BACKUP
            ledger["records"].update(entries)
            _store(session, ledger)  # before the file: a cut in between is then recognised
            out, at = [], 0
            for position in sorted(swaps):
                start, end, _value = spans[position]
                out += [text[at:start], swaps[position]]
                at = end
            out.append(text[at:])
            if not _replace(target, "".join(out).encode("utf-8"), data):
                continue
        for key, entry in entries.items():
            ledger["records"][key] = {"file": name, "texts": entry["texts"][-1:], "now": entry["texts"][-1]}
        for key in done:
            ledger["records"].pop(key, None)
        edited.extend(unchanged_by_user)
        return ""
    return BUSY


def _back_up(session: Any, ledger: dict[str, Any], name: str, target: Path, data: bytes) -> bool:
    """One copy per file and repair, checked before anything else is written."""
    kept = ledger["backups"].get(name)
    if kept and os.path.basename(kept) == kept and (target.parent / kept).is_file():
        return True
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for suffix in ["", *(f"_{n}" for n in range(2, 100))]:
        backup = target.with_name(f"{target.stem}{vsp.REPAIR_BACKUP_MARK}{stamp}{suffix}.json")
        if not backup.exists():
            break
    else:
        return False
    created = good = False
    try:
        with open(backup, "xb") as handle:
            created = True
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        good = backup.read_bytes() == data
    except OSError:
        pass
    finally:
        if created and not good:  # only the one just made here
            try:
                backup.unlink()
            except OSError:
                pass
    if not good:
        return False
    ledger["backups"][name] = backup.name
    _store(session, ledger)
    return True


def summary(session: Any) -> dict[str, Any]:
    """What the page shows: what the ledger last saw in the file."""
    location, ledger = _location(session), _ledger(session)
    shown = {"old": False, "restored": False, "restoreIncomplete": False, "dropped": False, "files": [],
             "edited": [], "problems": [], "canRestore": False, "canRetry": False, "canGiveUp": False}
    if ledger is None or session.broken:
        reason = LEDGER_UNREADABLE if ledger is None else RECORDS_UNREADABLE
        shown["problems"] = [{"name": str(location.get("inputName") or ""), "reason": reason}]
        return shown
    if not _writes(location) and not ledger["records"] and not ledger["restore"]:
        shown["old"] = True
        return shown
    origins = _origins(location)
    counts: dict[str, int] = {}
    for key, entry in ledger["records"].items():
        if entry.get("now") not in (None, _original(session, int(key))):
            counts[entry["file"]] = counts.get(entry["file"], 0) + 1
    names = {item["index"]: item["name"] for item in session.state["items"]}
    changed = {k: v for k, v in session.replaced().items() if v != session.spans[k][2]}
    writable = [k for k in changed if k < len(origins) and origins[k]]
    pending = any(ledger["records"].get(str(k), {}).get("now") != _formatted(changed[k])
                  and k not in ledger["edited"] for k in writable)
    incomplete = ledger["restore"] == "incomplete"
    shown.update(
        restored=ledger["restore"] == "done",
        restoreIncomplete=incomplete,
        dropped=ledger["restore"] == "dropped" or bool(ledger.get("forgot")),
        files=[{"name": name, "count": count, "backup": ledger["backups"].get(name, "")}
               for name, count in sorted(counts.items())],
        edited=[names.get(index, "") for index in ledger["edited"]],
        problems=[{"name": name, "reason": reason} for name, reason in sorted(ledger["problems"].items())],
        canRestore=bool(counts),
        # something is waiting to go in: a failed write, or a restore to take back
        canRetry=ledger["restore"] in ("", "done") and (ELSEWHERE in ledger["problems"].values() or bool(writable) and (
            bool(ledger["problems"]) or ledger["restore"] == "done" or pending)),
        canGiveUp=incomplete and any(reason in (GONE, LOST) for reason in ledger["problems"].values()))
    return shown
