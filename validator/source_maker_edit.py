"""R344: editing what 「规则生成」 made.  Part of the optional add-on (see ``source_maker_cli.py``).

The front end holds the source being edited.  This side keeps what was already read: the page of every stage and the rules
the maker compared.  ``preview`` and ``candidates`` run rules on those pages with the real engine and the network blocked;
``paste`` adds pages the user copied; only ``try_stage`` and ``verify`` go to the site, through the request gate of the run
(same site only, counted against the same cap, paced, stoppable).  Pages live in memory until the next run.

Texts of a page are data: a rule built from one is dropped when it carries anything the engine would run.
"""

from __future__ import annotations

import copy
import importlib
import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from bs4 import BeautifulSoup
from bs4.element import Tag

_prefix = f"{__package__}." if __package__ else ""
sm = importlib.import_module(f"{_prefix}source_maker")
paste = importlib.import_module(f"{_prefix}source_maker_paste")
rule_assist = importlib.import_module(f"{_prefix}rule_assist")
app_profiles, debug_engine, debug_trace, net_guard = sm.app_profiles, sm.debug_engine, sm.debug_trace, sm.net_guard
rule_tester, vsp = sm.rule_tester, sm.vsp

STAGES = ("search", "explore", "info", "toc", "content")
GROUPS = {"search": "ruleSearch", "explore": "ruleExplore", "info": "ruleBookInfo", "toc": "ruleToc", "content": "ruleContent"}
SHOWN_ITEMS = 3  # items / values shown for one field
SHOWN_CHARS = 160
MAX_CANDIDATES = 8
NEED_TRY = "需要重新试一次"
_RANK = {sm.CONF_HIGH: 0, sm.CONF_MID: 1, sm.CONF_LOW: 2}
_FIRST = ("init", "bookList", "chapterList")  # the other fields of the group run these again
_NO_CANDIDATES = ("init", "webJs", "replaceRegex", "isVolume", "isVip", "isPay")
# what a field is usually called in class names / JSON keys, and the words on its links
_HINTS = {
    "name": r"name|title|book", "author": r"author|writer|zuozhe", "kind": r"kind|categor|sort|genre|tag|type", "wordCount": r"word|size|zishu",
    "lastChapter": r"last|latest|new|update|chapter", "intro": r"intro|desc|summary|synopsis|jianjie", "updateTime": r"time|date|update",
    "chapterName": r"name|title|chapter", "title": r"title|name|chapter", "coverUrl": r"cover|img|pic|thumb",
    "bookUrl": r"url|link|href|book", "chapterUrl": r"url|link|href|chapter", "tocUrl": r"toc|list|catalog|chapter|mulu",
    "content": r"content|text|body|article", "nextTocUrl": r"next", "nextContentUrl": r"next"}
_LINK_WORDS = {"tocUrl": r"目录|章节|目錄|章節|全部|chapters?|contents", "nextTocUrl": r"下一?[页頁]|next", "nextContentUrl": r"下一?[页頁]|next"}


@dataclass
class Kept:
    """The page of one stage."""
    text: str
    url: str  # after redirects
    asked: str  # the address that was requested
    soup: Any = None


def _short(value: Any) -> str:
    return sm._short(value, SHOWN_CHARS)


def _shown(kind: str, value: str) -> str:
    """One value for the preview line: blocks and chapter text without their markup."""
    if kind in ("list", "content", "replace") and value.lstrip()[:1] not in ("{", "["):
        return _short(sm._strip_tags(value))
    return _short(value)


def draft_of(maker: Any, result: dict[str, Any]) -> dict[str, Any] | None:
    """The source to start editing from, ``None`` when nothing of this run may be used.  A run the site stopped keeps the
    rules it had; what is missing can be written by hand or taken from a pasted page."""
    if maker.tainted or result.get("status") == "cancelled" or result.get("blockCode") == "moved":
        return None
    if isinstance(result.get("source"), dict):
        return copy.deepcopy(result["source"])
    source = {
        "bookSourceUrl": maker.origin, "bookSourceName": sm.page_text(maker.site_name) or sm.urlsplit(maker.origin).hostname or maker.origin,
        "bookSourceGroup": "规则生成", "bookSourceType": maker.source_type, "enabled": True, "enabledExplore": True, "enabledCookieJar": True,
        "header": maker.fetcher.header, "searchUrl": maker.search_url, "exploreUrl": maker.explore_url,
        "ruleSearch": dict(maker.rule_search), "ruleExplore": dict(maker.rule_explore), "ruleBookInfo": dict(maker.rule_info),
        "ruleToc": dict(maker.rule_toc), "ruleContent": dict(maker.rule_content), "customOrder": 0, "weight": 0}
    return None if sm.source_violations(source) else source


class Editing:
    """What one finished run left behind.  ``source`` arguments always are the front end's current text."""

    def __init__(self, maker: Any, result: dict[str, Any]) -> None:
        self.maker = maker
        self.draft = draft_of(maker, result)
        self.pages: dict[str, Kept] = {}
        self.asked: dict[str, Any] = {}  # stage -> what its page was requested with
        # what the tool added after its own validation (a site that asked for verification); not part of a new one
        self.added = {key: self.draft[key] for key in ("loginCheckJs", "loginUrl", "header")
                      if self.draft and maker.fetcher.verified and self.draft.get(key)}
        if self.draft is not None:
            self._keep(maker, self.draft)

    def _keep(self, maker: Any, source: dict[str, Any]) -> None:
        for stage, page in maker.stage_pages.items():
            if page is not None and page.ok:
                self.pages[stage] = Kept(page.text, page.final_url, page.url, None if page.is_json else page.soup)
        home = maker.root_page or maker.input_page
        if "explore" not in self.pages and not maker.pasted and home is not None and home.ok:
            self.pages["explore"] = Kept(home.text, home.final_url, home.url, home.soup)
        for stage in maker.stage_pages.keys() | self.pages.keys():
            asked = source
            if stage == "search" and maker.search_tried[0]:
                rules = {**(source.get("ruleSearch") or {}), "checkKeyWord": maker.search_tried[1]}
                asked = {**source, "searchUrl": maker.search_tried[0], "ruleSearch": rules}
            self.asked[stage] = self._request(asked, stage)

    # -- what a stage is read from ------------------------------------------------------------------
    def keyword(self, source: dict[str, Any]) -> str:
        return str(rule_tester.get_path(source, "ruleSearch.checkKeyWord") or "").strip() or self.maker.book_title or vsp.APP_DEFAULT_CHECK_KEYWORD

    def _request(self, source: dict[str, Any], stage: str) -> Any:
        """What the page of ``stage`` depends on, computed without the network."""
        try:
            if stage == "search":
                return self.search_request(source)
            if stage == "explore":
                return self.explore_entries(source)[0][1] if source.get("exploreUrl") else ""
            if stage == "toc":
                return self._value(source, "ruleBookInfo.tocUrl")
        except Exception:  # noqa: BLE001 - a rule that cannot be run asks for nothing
            return None
        return ""

    def search_request(self, source: dict[str, Any]) -> tuple[str, str, str]:
        with debug_trace.tracing(lambda _event: None, offline=True):
            runtime = vsp.make_runtime(source)
            request = vsp.request_search_or_explore(None, source, runtime, self.keyword(source), 1, "search")
        if request is None:
            return "", "", ""
        url, method, options = request
        return str(url), str(method or "GET").upper(), str(options.get("body") or "")

    @staticmethod
    def explore_entries(source: dict[str, Any]) -> list[tuple[str, str]]:
        return vsp.parse_explore_urls(str(source.get("exploreUrl") or ""), str(source.get("bookSourceName") or ""))

    def _page_url(self, stage: str) -> str:
        return self.pages[stage].url if stage in self.pages else ""

    def _replay(self, source: dict[str, Any], path: str, rule: str, item: int = 0) -> Any:
        page = self.pages[rule_tester.stage_of_field(path)]
        return rule_tester.test_rule(source, path, body=page.text, base_url=page.url, rule=rule, item_index=item)

    def _value(self, source: dict[str, Any], path: str) -> str:
        rule = str(rule_tester.get_path(source, path) or "").strip()
        if not rule or rule_tester.stage_of_field(path) not in self.pages:
            return ""
        return sm._norm(self._replay(source, path, rule).value)

    def missing(self, source: dict[str, Any], stage: str) -> str:
        """Why the kept page cannot answer for ``source``; ``""`` when it can."""
        if stage not in self.pages:
            return "还没有这一步的网页，" + NEED_TRY
        if stage in ("search", "explore") and not source.get(f"{stage}Url"):
            return ""  # rules can be written before the address
        if stage in ("search", "explore", "toc") and self._request(source, stage) != self.asked.get(stage):
            return {"search": "搜索地址或搜索词改过了，", "explore": "发现地址改过了，", "toc": "目录链接改过了，"}[stage] + NEED_TRY
        return ""

    def overview(self) -> dict[str, Any]:
        return {"pages": {stage: page.url for stage, page in self.pages.items()}, "requests": self.maker.fetcher.count,
                "maxRequests": self.maker.fetcher.max_requests}

    # -- previews: never a request --------------------------------------------------------------------
    def preview(self, source: dict[str, Any], fields: list[str]) -> dict[str, Any]:
        required = rule_assist.required_fields(source)
        missing = {stage: self.missing(source, stage) for stage in {rule_tester.stage_of_field(path) for path in fields} if stage}
        out: dict[str, Any] = {}
        endless: set[str] = set()  # rules whose script was cut short; every field that runs them again would wait as long
        for path in sorted(fields, key=lambda one: one.rpartition(".")[2] not in _FIRST):
            group = path.rpartition(".")[0]
            first = next((one for one in (f"{group}.init", (rule_tester.FIELD_KIND.get(path) or ("", None))[1]) if one in endless), "")
            if first and first != path:
                out[path] = {**_blank(path, source, path in required), "note": "先改好上面那条算太久的规则"}
                continue
            try:
                out[path] = self.look(source, path, required=path in required, missing=missing.get(rule_tester.stage_of_field(path), ""))
            except Exception as exc:  # noqa: BLE001 - half an address, half a rule: this field only
                vsp.note_debug_error("rule preview", exc)
                out[path] = _blank(path, source, path in required)
                if not out[path]["issues"]:
                    out[path]["issues"].append({"code": "unread", "level": "warn", "text": "现在的写法还算不出来"})
            if any(issue["code"] == "endless" for issue in out[path]["issues"]):
                endless.add(path)
        return {path: out[path] for path in fields}

    def look(self, source: dict[str, Any], path: str, *, required: bool = False, missing: str = "") -> dict[str, Any]:
        """``{values, count, unit, note, issues}`` of one field as ``source`` has it now."""
        rule = rule_tester.get_path(source, path)
        rule = rule if isinstance(rule, str) else ""
        out = _blank(path, source, required)
        kind = rule_assist.field_kind(path)
        if not rule.strip():
            return out
        if kind == "search":
            url, method, body = self.search_request(source)
            out["values"] = [_short(value) for value in (f"{method} {url}" if url else "", body) if value]
        elif kind == "explore":
            entries = self.explore_entries(source)
            out.update(values=[_short(f"{title} {url}") for title, url in entries[:SHOWN_ITEMS]], count=len(entries), unit="个入口")
        elif path in rule_tester.FIELD_KIND and missing:
            out["note"] = missing
        elif path in rule_tester.FIELD_KIND:
            values, count, error, warning = self.read(source, path, rule)
            out.update(values=[_shown(kind, value) for value in values], count=count, note=warning if values else "",
                       unit={"list": "项", "urlList": "个", "content": "字", "replace": "字"}.get(kind, ""))
            if error == rule_tester.UNJUDGED:
                out.update(values=[], count=0, note="")
                out["issues"] = [issue for issue in out["issues"] if issue["code"] != "unjudged"] + [{"code": "unjudged", "level": "warn", "text": error}]
            elif error in (rule_tester.SCRIPT_TOO_LONG, rule_tester.SCRIPT_TOO_BIG):
                out["issues"].append({"code": "endless", "level": "bad", "text": error})
            elif error.startswith("js失效"):
                out["issues"].append({"code": "script", "level": "bad", "text": "脚本出错：" + _short(error[4:].lstrip("：")) })
            elif not values and kind != "list" and ("列表规则没有匹配" in error or "无法先取出列表项" in error):
                out["issues"].append({"code": "empty", "level": "warn", "text": "列表取不到内容，先改列表规则"})
            else:
                out["issues"] += [issue for issue in rule_assist.check_result(path, values)
                                  if issue["code"] not in {known["code"] for known in out["issues"]}]
        return out

    def read(self, source: dict[str, Any], path: str, rule: str) -> tuple[list[str], int, str, str]:
        """``(values, how many, error, remark)``: the first items of a list field, else what the rule gives."""
        first = self._replay(source, path, rule)
        warning = "；".join(first.warnings[:1])
        if rule_tester.FIELD_KIND[path][1] is None:
            values = [value for value in first.values if value.strip()]
            return values[:SHOWN_ITEMS], first.count, first.error, warning
        more = 0 if first.error in (rule_tester.SCRIPT_TOO_LONG, rule_tester.SCRIPT_TOO_BIG) else min(SHOWN_ITEMS, first.items_count or 0)
        if first.error == rule_tester.UNJUDGED:
            more = 0
        results = [first] + [self._replay(source, path, rule, index) for index in range(1, more)]
        values = [result.value for result in results if result.ok and result.value.strip()]
        return values, 0, next((result.error for result in results if result.error), ""), warning

    # -- candidates -----------------------------------------------------------------------------------
    def candidates(self, source: dict[str, Any], path: str) -> dict[str, Any]:
        """Other rules for ``path``, most reliable first, each with what it gives on the kept page."""
        stage, name = rule_tester.stage_of_field(path), path.rpartition(".")[2]
        if name in _NO_CANDIDATES or (path not in rule_tester.FIELD_KIND and path != "searchUrl"):
            return {"candidates": [], "note": "这一项没有候选，要自己写"}
        missing = self.missing(source, stage) if stage else ""
        if missing:
            return {"candidates": [], "note": missing}
        current = str(rule_tester.get_path(source, path) or "").strip()
        found = self._evaluated(source, path, self.maker.considered.get(path, []), current)
        if stage and all(cand["current"] for cand in found):
            found += self._evaluated(source, path, self.guess(source, path), current, {cand["rule"] for cand in found})
        found.sort(key=lambda cand: _RANK.get(cand["confidence"], 3))
        return {"candidates": found[:MAX_CANDIDATES], "note": "" if found else "没有找到别的写法"}

    def _evaluated(self, source: dict[str, Any], path: str, cands: list[Any], current: str, known: set[str] | None = None) -> list[dict[str, Any]]:
        seen, out = set(known or ()), []
        for cand in cands:
            fragment = sm._url_violation(cand.rule) if path == "searchUrl" else sm.exec_fragment(cand.rule, "json")
            if cand.rule in seen or fragment or len(out) >= MAX_CANDIDATES:
                continue
            seen.add(cand.rule)
            shown = self.look(with_rule(source, path, cand.rule), path)
            if shown["values"] and not shown["issues"]:
                out.append({"rule": cand.rule, "confidence": cand.confidence, "basis": cand.basis, "values": shown["values"],
                            "count": shown["count"], "unit": shown["unit"], "current": cand.rule == current})
        return out

    def guess(self, source: dict[str, Any], path: str) -> list[Any]:
        """Rules for ``path`` made from the page alone, for a field the run had nothing for."""
        kind, list_field = rule_tester.FIELD_KIND[path]
        name = path.rpartition(".")[2]
        page = self.pages[rule_tester.stage_of_field(path)]
        text = page.text
        if list_field is not None:
            rule = str(rule_tester.get_path(source, list_field) or "")
            items = vsp_items(source, list_field, rule, page) if rule.strip() else []
            if not items:
                return []
            text = items[0]
        if text.lstrip()[:1] in ("{", "["):
            return _guess_json(text, kind, name)
        try:
            if list_field is None:
                page.soup = page.soup or BeautifulSoup(page.text, "html.parser")
                return _guess_html(page, page.soup, kind, name, whole=True)
            root = BeautifulSoup(text, "html.parser").find(True)
            return _guess_html(page, root, kind, name, whole=False) if isinstance(root, Tag) else []
        except Exception:  # noqa: BLE001 - a page this odd simply has no suggestions
            return []

    # -- handing out -----------------------------------------------------------------------------------
    @staticmethod
    def blockers(source: dict[str, Any]) -> list[dict[str, str]]:
        """What makes the source unusable: these stop an export, everything else is only advice."""
        found = [{"field": path, "text": "必填"} for path in rule_assist.required_fields(source)
                 if not str(rule_tester.get_path(source, path) or "").strip()]
        known = {entry["field"] for entry in found}
        for path in ("bookSourceUrl", "header"):
            if path not in known:
                found += [{"field": path, "text": issue["text"]} for issue in rule_assist.check(path, source.get(path))]
        if not found:
            error = app_profiles.app_decode_view(source)[1]
            if error:
                found.append({"field": "", "text": f"App 导入会拒绝：{error}"})
        return found

    # -- more pages from the user -------------------------------------------------------------------------
    def paste(self, source: dict[str, Any], entries: list[Any], *, auto: dict[str, Any] | None = None, search_url: str = "",
              on_event: Any = None, cancelled: Any = None) -> dict[str, Any]:
        """Rules from more pasted pages, together with the pages already here.  The stages of the new pages are filled in,
        anything else only where it is empty.  ``auto`` is what the tool itself had written: a field that differs from it was
        changed or cleared by the user and stays; its new rule is offered as a candidate.  The answer has the new ``auto``."""
        new = [entry for entry in entries]
        given = {entry.page.url for entry in new}
        old = [paste.Pasted(sm.Page(url=page.asked, final_url=page.url, status=200, text=page.text), stage)
               for stage, page in self.pages.items() if page.url not in given and page.asked not in given]
        maker = paste.PasteMaker(new + old, search_url=search_url, on_event=on_event, cancelled=cancelled)
        result = maker.run_pasted()
        result["pages"] = result["pages"][: len(new)]
        made = result.get("source")
        stages = {entry.stage for entry in new if not entry.note}
        auto = copy.deepcopy(auto if auto is not None else self.draft if self.draft is not None else source)
        if not isinstance(made, dict) or not stages:
            return {**result, "source": source, "auto": auto, "used": False,
                    "message": result["message"] if not isinstance(made, dict) else "新粘贴的页面用不上，规则没有变"}
        merged = copy.deepcopy(source)
        merged.setdefault("bookSourceUrl", made["bookSourceUrl"])
        kept: list[str] = []

        def take(path: str, rule: Any) -> None:
            """``rule`` becomes the generated one; it goes into the source unless the user has a different word on it."""
            before = rule_tester.get_path(source, path) or ""
            generated = rule_tester.get_path(auto, path) or ""
            own = before != generated
            _put(auto, path, rule)
            if not own:
                _put(merged, path, rule)
            elif rule not in (before, generated):
                kept.append(path)
                if not any(cand.rule == rule for cand in maker.considered.get(path, [])):
                    maker.remember(path, [sm.Cand(rule, sm.CONF_MID, "从新粘贴的页面里得出的")])

        for stage, group in GROUPS.items():
            rules = made.get(group) or {}
            for target in (merged, auto):
                if not isinstance(target.get(group), dict):
                    target[group] = {}
            for name, rule in rules.items():
                if rule and (stage in stages or not merged[group].get(name)):
                    take(f"{group}.{name}", rule)
        for stage in ("search", "explore"):
            if made.get(f"{stage}Url") and (stage in stages and (stage == "explore" or search_url) or not merged.get(f"{stage}Url")):
                take(f"{stage}Url", made[f"{stage}Url"])
        if made.get("bookSourceType") and "content" in stages and merged.get("bookSourceType") == auto.get("bookSourceType"):
            merged["bookSourceType"] = auto["bookSourceType"] = made["bookSourceType"]
        # the network side of the first run stays: its counter, its pace, its cookies
        maker.fetcher = self.maker.fetcher
        for path, cands in self.maker.considered.items():
            maker.remember(path, cands)
        maker.book_url = maker.book_url if "info" in stages or not self.maker.book_url else self.maker.book_url
        self.maker = maker
        self._keep(maker, merged)
        missing = self.blockers(merged)
        said = f"；你改过的 {len(kept)} 处没有动，新规则在「候选」里" if kept else ""
        return {**result, "source": merged, "auto": auto, "used": True, "kept": kept,
                "message": "新粘贴的页面已经用上，规则还没有联网验证" + said + ("；还有必填的内容没填好" if missing else "")}

    # -- going to the site ------------------------------------------------------------------------------
    def begin(self, *, on_event: Any, cancelled: Any, verification: Any, max_requests: int, interval: float | None = None) -> None:
        """A new operation the user asked for: same counter and pace, the earlier stop does not carry over."""
        maker, fetcher = self.maker, self.maker.fetcher
        maker.on_event, maker.cancelled, fetcher.cancelled = on_event, cancelled, cancelled
        fetcher.max_requests = min(sm.HARD_MAX_REQUESTS, max(fetcher.max_requests, max_requests))
        fetcher.interval = max(fetcher.interval, interval or 0.0)
        fetcher.halt_reason, fetcher.halt_block = "", None
        # the window of the run before is closed, and the verification went with it
        fetcher.verified, fetcher.verify_prompts = False, 0
        fetcher.verification = None if verification is None else sm._Staged(verification, maker)

    def _stopped(self) -> dict[str, Any] | None:
        fetcher = self.maker.fetcher
        if self.maker.cancelled() or fetcher.halt_reason == "cancel":
            return {"status": "cancelled", "ok": False, "message": "已停止"}
        if fetcher.halt_reason == "blocked" and fetcher.halt_block is not None:
            return {"status": "blocked", "ok": False, "blockCode": fetcher.halt_block[0], "message": fetcher.halt_block[1]}
        if fetcher.halt_reason == "budget":
            return {"status": "fail", "ok": False, "message": self._used_up()}
        return None

    def _used_up(self) -> str:
        limit = self.maker.fetcher.max_requests
        more = "可以把「最多请求」调高后再试" if limit < sm.HARD_MAX_REQUESTS else "这是能设的最大值，过一会儿重新生成"
        return f"请求次数用完了（{limit} 次），{more}"

    def _plain(self, source: dict[str, Any]) -> dict[str, Any]:
        """``source`` without what the tool itself adds for a site that asks for verification."""
        plain = copy.deepcopy(source)
        for key, value in self.added.items():
            if plain.get(key) == value:
                if key == "header":
                    plain[key] = self.maker.fetcher.header
                else:
                    del plain[key]
        return plain

    def _confirmed(self, source: dict[str, Any], plain: dict[str, Any]) -> dict[str, Any]:
        fetcher = self.maker.fetcher
        done = copy.deepcopy(source)
        if fetcher.verified:
            done = copy.deepcopy(plain)
            self.maker._add_verification(done)
            if plain.get("header") != fetcher.header:
                done["header"] = plain.get("header", "")  # the user's own
            self.added = {key: done[key] for key in ("loginCheckJs", "loginUrl", "header") if done.get(key) and done[key] != plain.get(key)}
        lines = str(done.get("bookSourceComment") or "").replace("，未联网验证", "").split("\n")
        done["bookSourceComment"] = "\n".join(dict.fromkeys(lines))
        return done

    def _harvest(self, trace: Any, source: dict[str, Any], stages: tuple[str, ...]) -> list[str]:
        """Keep the first readable answer of every stage for the previews."""
        got = []
        for stage in stages:
            entry = next((one for one in list(trace.raw.entries)
                          if one.stage == stage and 200 <= one.status < 300 and one.body and not one.binary), None)
            if entry is None:
                continue
            url = entry.final_url or entry.url
            if stage == "info":
                self.maker.book_url = url
            self.pages[stage] = Kept(entry.body, url, entry.url)
            got.append(stage)
        for stage in got:
            self.asked[stage] = self._request(source, stage)
        return got

    def debug_key(self, source: dict[str, Any], stage: str, address: str = "") -> str:
        """Where ``stage`` is read from now; ``ValueError`` when an earlier rule has to be put right first."""
        if stage == "search":
            if not source.get("searchUrl"):
                raise ValueError("先填搜索地址")
            return self.keyword(source)
        if stage == "explore":
            entries = self.explore_entries(source)
            if not entries:
                raise ValueError("先填发现地址")
            return f"{entries[0][0].replace('::', ' ') or '发现'}::{entries[0][1]}"
        if address:
            url = app_profiles.join_url(self.maker.origin + "/", address)
        elif stage == "info":
            url = self.maker.book_url or next((value for value in (self._value(source, f"{group}.bookUrl") for group in ("ruleSearch", "ruleExplore")) if value), "")
        elif stage == "toc":
            url = self._value(source, "ruleBookInfo.tocUrl") or self._page_url("info") or self._page_url("toc")
        else:
            url = self._value(source, "ruleToc.chapterUrl") or self._page_url("content")
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError({"info": "还没有可以试的书，请填一本书的地址", "toc": "还没有目录页，请填目录页的地址"}.get(
                stage, "目录还取不到章节链接，先改目录规则，或填一章的地址"))
        if not self.maker.fetcher.allows(url):
            raise ValueError("这个地址不在这个网站上，工具不访问")
        return {"info": "", "toc": "++", "content": "--"}[stage] + url

    def try_stage(self, source: dict[str, Any], stage: str, address: str = "") -> dict[str, Any]:
        """Read the page of one stage again with the current rules."""
        maker, fetcher = self.maker, self.maker.fetcher
        plain = self._plain(source)
        if fetcher.left < 1:
            return {"status": "fail", "ok": False, "message": self._used_up()}
        try:
            key = self.debug_key(plain, stage, address)
        except ValueError as exc:
            return {"status": "fail", "ok": False, "message": str(exc)}
        refused = len(fetcher.offsite)
        maker.stage_now = stage
        trace = maker.watched(stage)
        message = ""
        try:
            with net_guard.request_gate_scope(fetcher):
                message = debug_engine.debug_source(plain, key, None, timeout=max(60, fetcher.timeout * 3) + maker.patience(),
                                                    controller=trace.controller, chain=False, session=trace).message
        except debug_trace.DebugCancelled:
            pass  # why it stopped is in fetcher.halt_reason, looked at just below
        stopped = self._stopped()
        if stopped is not None:
            return stopped
        if self._harvest(trace, plain, (stage,)):
            return {"status": "pass", "ok": True, "message": "已经重新读取，下面是新的结果"}
        if len(fetcher.offsite) > refused:
            message = f"这个地址跳到了别的网站（{sm.origin_of(fetcher.offsite[-1])}），没有访问"
        return {"status": "fail", "ok": False, "message": "没有读到网页：" + (_short(message) or "网站没有返回内容")}

    def verify(self, source: dict[str, Any]) -> dict[str, Any]:
        """The full validation chain on the edited source.  No rule is switched for the user; ``source`` in the answer is
        the validated text plus what the App needs on a site that asked for verification (as after a first run)."""
        maker, fetcher = self.maker, self.maker.fetcher
        blockers = self.blockers(source)
        if blockers:
            return {"status": "fail", "ok": False, "message": "还有必填的内容没填好，没有开始验证", "blockers": blockers}
        if fetcher.left < 4:
            return {"status": "fail", "ok": False, "message": self._used_up()}
        plain = self._plain(source)
        entry = bool(plain.get("searchUrl") or plain.get("exploreUrl"))
        if not entry and not maker.book_url:
            return {"status": "fail", "ok": False, "message": "没有搜索和发现，也没有可以试的书，没法验证"}
        maker.stage_now = "verify"
        try:
            with net_guard.request_gate_scope(fetcher):
                outcome = maker._validate_once(plain, entry)
        except sm.MakerCancelled:
            return {"status": "cancelled", "ok": False, "message": "已停止"}
        except sm.SiteBlocked as exc:
            return {"status": "blocked", "ok": False, "blockCode": exc.code, "message": exc.message}
        self._harvest(maker.trace, plain, STAGES)
        caveats = maker.caveats() if outcome["passed"] else []
        message = outcome["message"] if outcome["reason"] != "request budget" else self._used_up()
        extra = {"source": self._confirmed(source, plain)} if outcome["passed"] else {}
        return {**extra, "status": ("partial" if caveats else "pass") if outcome["passed"] else "fail", "ok": bool(outcome["passed"]),
                "message": message + ("；但" + "；".join(caveats) if caveats else ""), "samples": outcome["samples"], "failedStage": outcome["failedStage"]}


def with_rule(source: dict[str, Any], path: str, rule: str) -> dict[str, Any]:
    group, _, name = path.rpartition(".")
    if not group:
        return {**source, name: rule}
    return {**source, group: {**(source.get(group) if isinstance(source.get(group), dict) else {}), name: rule}}


def vsp_items(source: dict[str, Any], path: str, rule: str, page: Kept) -> list[str]:
    """The items of a list rule, uncut (``rule_tester`` shortens long values for display)."""
    with debug_trace.tracing(lambda _event: None, offline=True):
        base = vsp.make_runtime(source)
        runtime = vsp.RuleRuntime(**{**base.__dict__, "source_url": page.url, "base_url": page.url, "variables": {}, "script_error_sink": []})
        return [str(item) for item in vsp.evaluate_book_list(rule, page.text, runtime)[:1]]


def _guess_html(page: Kept, root: Any, kind: str, name: str, *, whole: bool) -> list[Any]:
    hint, words = re.compile(_HINTS.get(name, r"(?!)"), re.I), re.compile(_LINK_WORDS.get(name, r"(?!)"), re.I)
    out: list[Any] = []

    def add(el: Tag, attr: str, basis: str) -> None:
        if whole:
            found = sm.unique_selector(root, el)
            forms = [(f"@css:{found[0]}", found[1])] if found is not None else []
        else:
            forms = sm.relative_forms(root, el)[:2]
        for form, quality in forms:
            out.append(sm.Cand(sm.with_attr(form, attr), sm.quality_confidence(quality), basis))

    def named(el: Tag) -> bool:
        return bool(hint.search(" ".join(sm._tokens(el))))

    if kind == "list":
        view = sm.Page(url=page.asked, final_url=page.url, status=200, text=page.text, _soup=root)
        if name == "chapterList":
            cluster = sm.find_chapter_cluster(view)
            groups = [cluster.items] if cluster is not None else []
        else:
            parents: dict[int, list[Tag]] = {}
            for el in root.find_all(["li", "tr", "dl", "dd", "article", "div"]):
                if isinstance(el.parent, Tag) and el.find("a", href=True) is not None and not sm.in_chrome(el):
                    parents.setdefault(id(el.parent), []).append(el)
            groups = sorted((els for els in parents.values() if len(els) >= 3), key=len, reverse=True)[:3] \
                or [els for els in parents.values() if els[0].name != "div"][:3]  # a search that found one book
        for items in groups:
            for selector, quality in sm.list_selectors(root, items, lambda el: el.name == "a" or el.find("a") is not None)[:4]:
                out.append(sm.Cand(f"@css:{selector}", sm.quality_confidence(quality), "页面上重复出现的区块"))
        return out
    if kind == "content":
        block = sm.find_content_block(sm.Page(url=page.asked, final_url=page.url, status=200, text=page.text, _soup=root))
        if block is not None:
            add(block.el, "html", "文字最集中的区块")
        for el in [el for el in root.find_all(["div", "article", "section"]) if named(el)][:3]:
            add(el, "html", "页面上名字对应的区块")
        return out
    if name == "coverUrl":
        for img in root.find_all("img")[:12]:
            if not whole or named(img) or (isinstance(img.parent, Tag) and named(img.parent)):
                add(img, sm.image_attr(img), "图片")
        return out
    if kind in rule_assist.LINK_KINDS:
        for a in root.find_all("a", href=True):
            if words.search(sm.clean_text(a)) or (not whole and name in ("bookUrl", "chapterUrl")):
                add(a, "href", "链接")
            if len(out) >= MAX_CANDIDATES * 2:
                break
        return out
    if whole:
        for meta in root.find_all("meta", attrs={"property": True}):
            prop = str(meta.get("property"))
            if hint.search(prop.rpartition(":")[2]) and re.fullmatch(r"[\w:.-]+", prop):
                out.append(sm.Cand(f'@css:meta[property="{prop}"]@content', sm.CONF_HIGH, "网页自带的书籍信息（元数据）"))
    near, others = [], []
    for el in root.find_all(True):
        if el.name in ("script", "style", "head", "title", "option", "html", "body") or (whole and sm.in_chrome(el)):
            continue
        text = sm.clean_text(el)
        if text and len(text) <= (3000 if name == "intro" else 80):
            (near if named(el) or (name in ("name", "title") and re.fullmatch(r"h[1-4]", el.name)) else others).append(el)
    for el in near[:6]:
        add(el, "text", "页面上名字对应的区块")
    for el in [] if whole else others[:6]:
        add(el, "text", "区块里的文字")
    return out


def _guess_json(text: str, kind: str, name: str) -> list[Any]:
    try:
        data = json.loads(vsp.extract_json(text) or text)
    except (TypeError, ValueError):
        return []
    if kind == "list":
        return [sm.Cand(path, sm.CONF_MID, "接口里的数组") for path, _rows in sm.json_arrays(data)]
    hint = re.compile(_HINTS.get(name, r"(?!)"), re.I)
    out: list[Any] = []

    def walk(node: Any, path: str, depth: int) -> None:
        for key, value in list(node.items())[:60]:
            here = f"{path}.{key}"
            if not re.fullmatch(r"[A-Za-z_]\w*", str(key)):
                continue
            if isinstance(value, dict) and depth < 5:
                walk(value, here, depth + 1)
            elif isinstance(value, (str, int, float)) and value not in ("", None) and hint.search(str(key)):
                out.append(sm.Cand(here, sm.CONF_MID, "接口字段"))

    if isinstance(data, dict):
        walk(data, "$", 0)
    return out


def start_over(url: str, on_event: Any = None, *, used: int = 0) -> Editing:
    """The process that made the source is gone, the source in the window is not: the same site again, without any page yet.
    ``used``: the requests this site already had, they still count."""
    maker = sm.Maker(url, on_event=on_event, max_requests=4)  # ``begin`` raises it to what the user set
    maker.fetcher.count = min(sm.HARD_MAX_REQUESTS, max(0, used))
    return Editing(maker, {"status": "failed"})


def without_pages(source: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    """``Editing.preview`` when there is neither a page nor a usable site address: only the wording is checked."""
    required = rule_assist.required_fields(source)
    return {path: {**_blank(path, source, path in required), "note": "还没有网页可以预览，先把「书源网址」填对"} for path in fields}


def _blank(path: str, source: dict[str, Any], required: bool) -> dict[str, Any]:
    rule = rule_tester.get_path(source, path)
    return {"values": [], "count": 0, "unit": "", "note": "",
            "issues": rule_assist.check(path, rule if isinstance(rule, str) else "", required=required)}


def _put(source: dict[str, Any], path: str, value: Any) -> None:
    group, _, name = path.rpartition(".")
    if group and not isinstance(source.get(group), dict):
        source[group] = {}
    (source[group] if group else source)[name] = value
