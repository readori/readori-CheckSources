"""R332, step C: make a source again from the site itself (``source_maker``).

Optional, like the maker: a copy of the tool without this file and ``source_maker*.py`` repairs with the first two
steps only and says nothing about this one.

A new source keeps the identity of the old one (address, name, group, order, switches) so that an import replaces it,
and none of its login, decryption, script or cookie settings.  The record with that identity is what gets validated
and saved.
"""

from __future__ import annotations

import importlib
import json
import re
from typing import Any
from urllib.parse import urlsplit

try:
    source_maker = importlib.import_module(f"{__package__}.source_maker" if __package__ else "source_maker")
    source_maker_cli = importlib.import_module(f"{__package__}.source_maker_cli" if __package__ else "source_maker_cli")
except ModuleNotFoundError as exc:
    if (exc.name or "").rpartition(".")[2] not in ("source_maker", "source_maker_cli"):
        raise
    raise ModuleNotFoundError("repair_extra needs the maker", name="repair_extra") from None  # as if not shipped

LABELS = {"open": "打开网页完成验证", "continue": "继续生成", "wait": "等你验证"}
_IDENTITY = ("bookSourceName", "bookSourceGroup", "customOrder", "weight", "enabled")
_SPECIAL_KEYS = ("loginUrl", "loginUi", "loginCheckJs", "jsLib", "coverDecodeJs")
_SPECIAL_RE = re.compile(r"@js:|<js>|\bjava\.|\"(?:webJs|imageDecode|sourceRegex|payAction)\"\s*:\s*\"[^\"]|"
                         r"\b(?:cookie|authorization)\b", re.I)
LOGIN_LOST = "原书源的登录 / 特殊功能不会保留"
VERIFIED_NOTE = "首次使用要在 App 里完成验证，这里没法自动复查"
MOVED_NOTE = "网站换了地址，导入后是新的一条"
DISCOVERY_BROKEN = "搜索和阅读正常，只有发现用不了"
INVALID = "重新生成的书源没有通过完整检查"


def describe(group: str, action: str | None, reason: str) -> tuple[str | None, str]:
    """This step's part of what a group of failures gets."""
    if group in ("rules", "moved"):
        return f"{action}；没有建议的会重新生成", reason
    if group == "denied":
        return "从网站首页重新生成；需要你验证的先放一边，等你处理", reason
    return action, reason


def verification(emit: Any, cancelled: Any) -> Any:
    return source_maker_cli.RpcVerification(emit, cancelled)


def has_special_features(record: dict[str, Any]) -> bool:
    if any(record.get(key) for key in _SPECIAL_KEYS):
        return True
    rest = {key: value for key, value in record.items() if key not in ("bookSourceComment", "enabledCookieJar")}
    return bool(_SPECIAL_RE.search(json.dumps(rest, ensure_ascii=False)))


def _works(checked: dict[str, Any]) -> bool:
    return bool(checked.get("passed")) or checked.get("verdict") == "readable"


def _site(url: Any) -> str:
    host = urlsplit(str(url or "").partition("#")[0]).netloc.rpartition("@")[2].lower()
    return host[4:] if host.startswith("www.") else host


def keep_identity(original: dict[str, Any], made: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """``made`` wearing the old record's identity; the second value is ``True`` when the site has moved, so the old
    address cannot be kept."""
    record = dict(made)
    for key in _IDENTITY:
        if key in original:
            record[key] = original[key]
    if original.get("enabledExplore") is False:
        record["enabledExplore"] = False
    moved = _site(original.get("bookSourceUrl")) != _site(made.get("bookSourceUrl"))
    if not moved:
        record["bookSourceUrl"] = original["bookSourceUrl"]
    return record, moved


def _kind(record: dict[str, Any]) -> int:
    """``bookSourceType``; ``"0"`` in an old file is the same as ``0``."""
    try:
        return int(str(record.get("bookSourceType") or 0).strip())
    except ValueError:
        return -1


def _origin(url: Any) -> tuple[str, str]:
    parts = urlsplit(str(url or "").partition("#")[0])
    return parts.scheme.lower(), parts.netloc.lower()


def losses(original: dict[str, Any], record: dict[str, Any]) -> list[str]:
    """Why a validated new source is still not a full replacement."""
    out = []
    if original.get("searchUrl") and not record.get("searchUrl"):
        out.append("新书源没有搜索")
    if original.get("exploreUrl") and original.get("enabledExplore") is not False and not record.get("exploreUrl"):
        out.append("新书源没有发现")
    if _kind(original) != _kind(record):
        out.append("书源类型和原来不同")
    if has_special_features(original):
        out.append(LOGIN_LOST)
    return out


def run(worker: Any, item: dict[str, Any]) -> None:
    """Step C for one source.  A site that wants the user is left as ``wait``; nothing opens by itself."""
    session, original = worker.session, worker.session.record(item)
    if _kind(original) not in (0, 2):
        worker.finish(item, "failed", "只有文字和图片类型能重新生成")
        return
    was = item["status"]
    worker.step(item, "从网站重新生成")
    try:
        start = source_maker.normalize_input_url(source_maker.origin_of(
            source_maker.vsp.effective_base_url(str(original.get("bookSourceUrl") or ""))))
    except ValueError:
        worker.finish(item, "failed", "书源地址不是一个有效的网址")
        return
    result = source_maker.make_source(
        start, name=str(original.get("bookSourceName") or ""), verification=worker.verification,
        cancelled=lambda: worker.controller.cancelled,
        on_event=lambda event: event.get("kind") in ("make.verify", "make.browser_fetch") and worker.emit(event),
        interval=worker.number("interval", source_maker.DEFAULT_INTERVAL))
    status, made = result.get("status"), result.get("source")
    if status == "cancelled":
        return  # stays pending, or waiting when the user closed the window
    if status == "blocked":
        if result.get("blockCode") in source_maker.VERIFY_CODES and (worker.verification is None or was == "wait"):
            worker.finish(item, "wait", str(result.get("message") or "网站要求本人验证"))
        else:
            worker.finish(item, "failed", str(result.get("message") or "网站拦住了访问"))
        return
    caveats = list(result.get("caveats") or [])  # it passed, but the App may not get past the site's wall
    if not made or not result.get("usable") or (status != "pass" and not caveats):
        worker.finish(item, "failed", INVALID if made else "没能从这个网站做出书源")
        return
    record, moved = keep_identity(original, made)
    notes = [MOVED_NOTE] if moved else []
    partial = losses(original, record) + caveats
    checked: dict[str, Any] = {"detail": result.get("validation") or {}}
    if made.get("loginCheckJs") or made.get("loginUrl"):
        if made.get("loginCheckJs"):
            partial.append(VERIFIED_NOTE)  # a check without the user's window would only meet the wall
        if not moved and _origin(record["bookSourceUrl"]) != _origin(made["bookSourceUrl"]):
            record["bookSourceUrl"] = made["bookSourceUrl"]  # nothing can show the old address works
            notes.append("原地址没法复查，保留新地址，导入后是新的一条")
    else:
        worker.step(item, "检查要保存的书源")
        checked = worker.validate(record, item=item)
        if not _works(checked) and not moved and record["bookSourceUrl"] != made["bookSourceUrl"]:
            record["bookSourceUrl"] = made["bookSourceUrl"]  # the old address cannot be used as it is
            checked = worker.validate(record, item=item)
            notes.append("原地址写法用不了，导入后是新的一条")
        if not _works(checked):
            worker.finish(item, "failed", INVALID)
            return
        if not checked.get("passed"):
            partial.append(DISCOVERY_BROKEN)
    with session.lock:
        item["notes"] += notes
    worker.succeed(item, record, checked, partial)
