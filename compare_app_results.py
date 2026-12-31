#!/usr/bin/env python3
"""R334：把 App 的校验结果和电脑端报告逐条对照，列出所有结论不同的书源和可能的原因。只读两个文件，不联网。

用法::

    python compare_app_results.py APP结果 电脑报告 [--csv 分歧.csv] [--only-differences]

APP结果：App 校验后的书源 JSON（结论写在分组和标签里；R339 起「导出 / 分享」会去掉校验结果，要用备份里的书源文件），或带「App 验证」「书源」「地址」列的 CSV。
电脑报告：电脑端输出的 validation_report.json。
输出只有序号、书源名和结论，不含地址。退出码：0 没有分歧，1 有分歧，2 文件读不了。
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from validator.app_profiles import APP_CHECK_RESPONSE_LIMIT, APP_VERSION, DISCOVERY_FAILURE_GROUPS, READABLE_TAG

PASS, READABLE, FAIL, OPEN, UNKNOWN = "pass", "readable", "fail", "open", "unknown"
USABLE = (PASS, READABLE)
PC_PASS_APP_FAIL = "电脑通过、App 失败"
PC_FAIL_APP_PASS = "电脑失败、App 通过"
DISCOVERY_DIFFERS = "都能阅读，发现的结论不同"
AGREE = "一致"
NOT_COMPARABLE = "无法对照"

APP_COLUMNS = ("App 验证", "App验证", "App 结果", "App结果", "校验结果", "appVerdict")
NAME_COLUMNS = ("书源", "书源名", "名称", "bookSourceName", "name")
URL_COLUMNS = ("地址", "书源地址", "bookSourceUrl", "url")


class InputError(ValueError):
    """A file that is not one of the supported formats."""


@dataclass
class Entry:
    name: str
    url: str
    verdict: str  # PASS / READABLE (only the discovery is broken) / FAIL / OPEN (login, or 「需在 App 确认」) / UNKNOWN
    text: str  # what the file says, in the user's words
    detail: dict[str, Any]


@dataclass
class Row:
    number: int
    name: str
    result: str
    app: str
    pc: str
    cause: str


def source_key(url: str) -> str:
    """Same source, whatever the trailing slash or the case of the host; the `#...` part tells copies of a source apart."""
    text = (url or "").strip()
    head, mark, fragment = text.partition("#")
    try:
        parts = urlsplit(head)
    except ValueError:
        return text
    if not parts.netloc:
        return text.rstrip("/")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}?{parts.query}{mark}{fragment.strip()}"


def verdict_of_text(text: str) -> str:
    value = (text or "").strip()
    if not value:
        return UNKNOWN
    if value.lstrip("⚠️ ").startswith("可以阅读") or value == "readable":
        return READABLE
    if re.match(r"(通过|可用|正常|pass\b|✅)", value, re.I):
        return PASS
    if "需要登录" in value or "需登录" in value or "需在 App 确认" in value or value in ("needsInteraction", "needsAppCheck"):
        return OPEN
    if re.match(r"(失败|未通过|不可用|不通过|超时|fail|invalid|timeout)", value, re.I) or "失效" in value or "校验超时" in value:
        return FAIL
    return UNKNOWN


def verdict_of_source(source: dict[str, Any]) -> tuple[str, str]:
    """The App writes its result into `bookSourceGroup` (失效 / 校验超时 = failed, 需要登录/验证) and `customTag`."""
    groups = [part.strip() for part in re.split(r"[,;，；]", str(source.get("bookSourceGroup") or "")) if part.strip()]
    failed = [name for name in groups if "失效" in name or name == "校验超时"]
    if str(source.get("customTag") or "") == READABLE_TAG and all(name in DISCOVERY_FAILURE_GROUPS for name in failed):
        return READABLE, "可以阅读，" + ("；".join(failed) or "发现失效")
    if failed:
        return FAIL, "；".join(failed)
    tag = str(source.get("customTag") or "")
    if any("需要登录" in name for name in (*groups, tag)):
        return OPEN, "需要登录/验证"
    if "验证通过" in tag:
        return PASS, "通过"
    if re.fullmatch(r"⚠️ (?:抓取|详情|正文)异常|❌ ?无法访问", tag):
        return FAIL, tag
    return UNKNOWN, "没有校验结果"


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return path.read_text(encoding="gb18030")


def load_app(path: Path) -> list[Entry]:
    text = read_text(path)
    if path.suffix.lower() == ".csv":
        reader = csv.DictReader(text.splitlines())
        fields = reader.fieldnames or []
        verdict_column = next((name for name in APP_COLUMNS if name in fields), None)
        name_column = next((name for name in NAME_COLUMNS if name in fields), None)
        url_column = next((name for name in URL_COLUMNS if name in fields), None)
        if verdict_column is None or (name_column is None and url_column is None):
            raise InputError("CSV 里要有「App 验证」列，以及「书源」或「地址」列")
        return [
            Entry(str(row.get(name_column or "") or ""), str(row.get(url_column or "") or ""),
                  verdict_of_text(str(row.get(verdict_column) or "")), str(row.get(verdict_column) or "").strip(), {})
            for row in reader
        ]
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise InputError(f"不是有效的 JSON：{exc}") from exc
    if isinstance(data, dict):
        data = data.get("bookSources") or data.get("sources") or [data]
    if not isinstance(data, list) or not all(isinstance(item, dict) and "bookSourceUrl" in item for item in data):
        raise InputError("不是书源 JSON（每一项都要有 bookSourceUrl）")
    entries = []
    for item in data:
        verdict, label = verdict_of_source(item)
        entries.append(Entry(str(item.get("bookSourceName") or ""), str(item.get("bookSourceUrl") or ""), verdict, label, {}))
    return entries


def load_pc(path: Path) -> tuple[list[Entry], str]:
    try:
        data = json.loads(read_text(path))
    except ValueError as exc:
        raise InputError(f"不是有效的 JSON：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise InputError("不是电脑端的 validation_report.json")
    entries = []
    for item in data["results"]:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("appVerdict") or ("pass" if item.get("ok") else "invalid"))
        verdict = {"pass": PASS, "readable": READABLE, "needsInteraction": OPEN, "needsAppCheck": OPEN}.get(raw, FAIL)
        reason = str(item.get("failureGroup") or item.get("failureReason") or raw)
        text = {"pass": "通过", "readable": f"可以阅读，{item.get('failureGroup') or '发现失效'}", "needsInteraction": "需要登录/验证", "needsAppCheck": "需在 App 确认"}.get(raw, f"失败：{reason}")
        entries.append(Entry(str(item.get("bookSourceName") or ""), str(item.get("bookSourceUrl") or ""), verdict, text, item))
    return entries, str((data.get("summary") or {}).get("appVersion") or "")


LARGE_PAGE_CAUSE = "网页超过 2 MB：App 只在校验时有这个限制，正常阅读不受影响，App 误判"


def _over_the_page_limit(app: Entry, pc: Entry) -> bool:
    return int(pc.detail.get("largestResponseBytes") or 0) > APP_CHECK_RESPONSE_LIMIT and "网站失效" in app.text


def _cut_input_cause(pc: Entry) -> str:
    """The App's check looked at less of the page than the PC did."""
    if int(pc.detail.get("largestHtmlInputChars") or 0):
        return "网页超过 512K 字符：App 校验时规则只看前面这一段，正常阅读不受影响"
    if int(pc.detail.get("largestRegexInputChars") or 0):
        return "正则的输入太长：App 校验时只看前 96K 字符，复杂的正则超过 12K 就跳过，正常阅读不受影响"
    return ""


def likely_cause(app: Entry, pc: Entry, version: str) -> str:
    """The first thing worth checking, from what both sides recorded. A guess, never a verdict."""
    detail = pc.detail
    reason = str(detail.get("failureReason") or "").lower()
    network = detail.get("networkError") if isinstance(detail.get("networkError"), dict) else {}
    category = str(network.get("category") or "")
    old = "" if version in ("", APP_VERSION) else f"电脑端报告是按 {version} 判定的旧报告；先用现在的工具重跑"
    if pc.verdict == FAIL:
        if "quick-scan timeout" in reason or (detail.get("pipelineStage") == "quick-scan" and old):
            return "电脑端在快速扫描就判了失效，没有做完整检查" + (f"；{old}" if old else "")
        if "timeout" in reason:
            return "电脑端超时：网站慢或当时网络忙，单独重跑一次"
        if old:
            return old
        if category == "app url filter":
            return "电脑端模拟的 App 地址过滤与这版 App 不同，更新电脑端规则"
        if category.startswith("http 5") or category in ("dns", "timed out", "connection reset", "connection refused", "connection failed"):
            return "网站时好时坏或两边网络不同，隔一段时间各重跑一次"
        if category.startswith("http 4"):
            return "样本书的链接已失效，或网站对电脑和手机的答复不同"
        return "规则在电脑端取不到内容：两边引擎可能有差异，用工作台看是哪一步"
    if old:
        return old
    if _over_the_page_limit(app, pc):
        return LARGE_PAGE_CAUSE
    cut = _cut_input_cause(pc)
    if cut:
        return cut
    if "超时" in app.text:
        return "App 端超时：网站慢或当时网络忙，在 App 里单独校验一次"
    if "网站失效" in app.text:
        return "App 的请求没成功：网站时好时坏、两边网络不同，或 App 改写了地址；看 App 诊断日志里的错误"
    if "目录" in app.text or "正文" in app.text or "搜索失效" in app.text or "发现失效" in app.text:
        return "App 打开了网页但没取到内容：两边拿到的网页不同，或引擎有差异；需要 App 诊断日志"
    if "js失效" in app.text:
        return "脚本在 App 里出错：两边脚本环境有差异"
    return "需要 App 诊断日志才能判断"


def compare(app_entries: list[Entry], pc_entries: list[Entry], version: str = "") -> list[Row]:
    by_url: dict[str, Entry] = {}
    by_name: dict[str, list[Entry]] = {}
    for entry in pc_entries:
        by_url.setdefault(source_key(entry.url), entry)
        by_name.setdefault(entry.name.strip(), []).append(entry)
    rows = []
    for number, app in enumerate(app_entries, start=1):
        pc = by_url.get(source_key(app.url)) if app.url else None
        if pc is None:
            same_name = by_name.get(app.name.strip(), [])
            pc = same_name[0] if len(same_name) == 1 and app.name.strip() else None
        if pc is None:
            rows.append(Row(number, app.name, NOT_COMPARABLE, app.text, "", "电脑报告里没有这个书源（或有重名、去重合并）"))
        elif app.verdict == UNKNOWN:
            rows.append(Row(number, app.name, NOT_COMPARABLE, app.text or "空", pc.text, "App 没有这个书源的校验结果"))
        elif OPEN in (app.verdict, pc.verdict):
            result = AGREE if app.verdict == pc.verdict else NOT_COMPARABLE
            cause = (LARGE_PAGE_CAUSE if _over_the_page_limit(app, pc) else _cut_input_cause(pc)) or "一方没有下结论，以 App 实际使用为准"
            rows.append(Row(number, app.name, result, app.text, pc.text, "" if result == AGREE else cause))
        elif app.verdict == pc.verdict:
            rows.append(Row(number, app.name, AGREE, app.text, pc.text, ""))
        elif app.verdict in USABLE and pc.verdict in USABLE:
            unsure = bool(pc.detail.get("appOnlyReasons"))
            rows.append(Row(number, app.name, NOT_COMPARABLE if unsure else DISCOVERY_DIFFERS, app.text, pc.text,
                            "阅读两边一致；发现电脑端下不了结论，以 App 为准" if unsure else "阅读两边一致；发现页时好时坏，或两边拿到的网页不同，单独各跑一次"))
        else:
            result = PC_PASS_APP_FAIL if pc.verdict in USABLE else PC_FAIL_APP_PASS
            rows.append(Row(number, app.name, result, app.text, pc.text, likely_cause(app, pc, version)))
    return rows


def summary_lines(rows: list[Row]) -> list[str]:
    counts = Counter(row.result for row in rows)
    compared = len(rows) - counts[NOT_COMPARABLE]
    rate = f"{counts[AGREE] / compared * 100:.1f}%" if compared else "—"
    return [
        f"共 {len(rows)} 个，能对照 {compared} 个，一致 {counts[AGREE]} 个（{rate}）",
        f"{PC_PASS_APP_FAIL}：{counts[PC_PASS_APP_FAIL]} 个；{PC_FAIL_APP_PASS}：{counts[PC_FAIL_APP_PASS]} 个；"
        f"{DISCOVERY_DIFFERS}：{counts[DISCOVERY_DIFFERS]} 个；{NOT_COMPARABLE}：{counts[NOT_COMPARABLE]} 个",
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="对照 App 与电脑端的书源校验结果，列出全部分歧和可能原因")
    parser.add_argument("app_result", type=Path, help="App 导出的书源 JSON，或带「App 验证」列的 CSV")
    parser.add_argument("pc_report", type=Path, help="电脑端的 validation_report.json")
    parser.add_argument("--csv", type=Path, default=None, help="把明细另存为 CSV")
    parser.add_argument("--only-differences", action="store_true", help="不列出无法对照的书源")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        app_entries = load_app(args.app_result)
        pc_entries, version = load_pc(args.pc_report)
    except (OSError, InputError) as exc:
        print(f"读不了：{exc}", file=sys.stderr)
        return 2
    rows = compare(app_entries, pc_entries, version)
    differences = [row for row in rows if row.result in (PC_PASS_APP_FAIL, PC_FAIL_APP_PASS, DISCOVERY_DIFFERS)]
    listed = differences if args.only_differences else [row for row in rows if row.result != AGREE]
    for line in summary_lines(rows):
        print(line)
    for row in listed:
        print(f"\n{row.number}. {row.name}｜{row.result}\n   App：{row.app or '—'}\n   电脑：{row.pc or '—'}\n   可能原因：{row.cause}")
    if args.csv:
        with args.csv.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["序号", "书源", "对照", "App", "电脑", "可能原因"])
            # a leading = + - @ would run as a formula in Excel; the names come from book source files
            writer.writerows([[row.number, *(("'" + cell) if cell[:1] in ("=", "+", "-", "@") else cell
                                             for cell in (row.name, row.result, row.app, row.pc, row.cause))] for row in rows])
        print(f"\n明细已保存：{args.csv}")
    return 1 if differences else 0


if __name__ == "__main__":
    raise SystemExit(main())
