"""R344: rules from page code the user pasted.  Part of the optional add-on (see ``source_maker_cli.py``).

``PasteMaker`` is the same maker with another page source: ``PastedPages`` instead of ``Fetcher``.  Every rule comes from the
same ``analyze_*`` steps and is replayed the same way; nothing is requested, and nothing here is written to disk or logged.
A page may have been copied while signed in: addresses with personal parameters never go into a rule.
"""

from __future__ import annotations

import importlib
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, quote, unquote_to_bytes, urlsplit

import requests

_prefix = f"{__package__}." if __package__ else ""
sm = importlib.import_module(f"{_prefix}source_maker")
vsp, net_guard = sm.vsp, sm.net_guard

KINDS = {"search": "搜索结果", "explore": "分类 / 书籍列表", "info": "详情", "toc": "目录", "content": "正文"}
MAX_PAGES = 12
SHELL_NOTE = ("内容要靠脚本加载，粘来的是空白壳页。请在浏览器里按 F12，在「元素」里右键最上面的 <html>，选「复制」里的「复制元素」再粘贴；"
              "「查看源代码」里没有这些内容")
WALL_NOTE = "这是要求验证或登录的页面，不是内容。请先在浏览器里看到正常内容，再复制"
SEARCH_NOTE = "推不出搜索地址。请在「搜索网址」里填一条搜索后的网址（里面要有你搜的词），再提取一次"

_SEARCH_URL_RE = re.compile(r"search|query|sousuo|/so(?:$|[/.?])", re.I)
_GROUP_NAME_RE = re.compile(r"type|class|cat|sort|tag|id$", re.I)  # ``typename=`` names a category, ``keyid=`` a number
_TOC_URL_RE = re.compile(r"chapters|catalog|mulu|/toc|/list|/dir", re.I)
_CHAPTER_KEYS = ("name", "title", "chaptername", "chaptertitle")
_CHAPTER_URL_KEYS = ("url", "link", "href", "chapterurl", "readurl", "contenturl")
_CHAPTER_ID_KEYS = ("id", "chapterid", "cid")


@dataclass
class Pasted:
    """One pasted page.  ``stage``: what it is taken for, ``""`` lets the tool decide."""
    page: Any
    stage: str = ""
    note: str = ""

    @classmethod
    def of(cls, url: str, text: str, stage: str = "") -> "Pasted":
        """``ValueError`` (Chinese) when the address or the text cannot be used."""
        if not (url or "").strip():
            raise ValueError("要填这一页的网址")
        address = sm.normalize_input_url(url)
        host = urlsplit(address).hostname or ""
        if host != "localhost" and "." not in host and ":" not in host:
            raise ValueError("网址格式不对，请从浏览器地址栏复制")
        if not (text or "").strip():
            raise ValueError("还没有粘贴这一页的代码")
        if len(text.encode("utf-8", errors="replace")) > sm.MAX_PAGE_BYTES:
            raise ValueError(f"这一页超过 {sm.MAX_PAGE_BYTES // (1024 * 1024)} MB，太大了")
        charset = sm._charset_name(vsp._charset_from_html_meta(text[:3000])) or "utf-8"
        return cls(sm.Page(url=address, final_url=address, status=200, text=text, charset=charset), stage if stage in KINDS else "")


class PastedPages:
    """Stands in for ``Fetcher``: a page that was not pasted is not there.  It is the request gate of the run as well and
    lets nothing through."""
    left = sm.HARD_MAX_REQUESTS

    def __init__(self, pages: list[Pasted]) -> None:
        self.pages = pages

    def find(self, url: str) -> Any:
        return next((entry.page for entry in self.pages if sm._same_url(entry.page.url, url)), None)

    def get(self, url: str, **_options: Any) -> Any:
        return self.find(url) or sm.Page(url=url, final_url=url, status=0, text="", error="没有粘贴这一页", refused=True)

    def before_hop(self, request: Any) -> None:
        raise requests.exceptions.ConnectionError(sm._Refused("pasted pages only, nothing is requested"), request=request)


def search_template(url: str, charset: str = "utf-8", keyword: str = "") -> tuple[str, str]:
    """``(template with {{key}}, the word that was searched)`` from the address of a search result; ``("", "")`` when the
    word cannot be found in it.  Parameters that look personal are left out."""
    parts = urlsplit(url)
    codecs = ["utf-8"] + ([charset] if charset != "utf-8" else ["gbk"])

    def plain(raw: str) -> tuple[str, str]:
        """The text of one value and its encoding; the one that reads as Chinese when both are possible."""
        data = unquote_to_bytes(raw.replace("+", " "))
        read = []
        for name in codecs:
            try:
                read.append((data.decode(sm._python_codec(name)).strip(), name))
            except UnicodeDecodeError:
                continue
        return next((pair for pair in read if re.search(r"[\u3400-\u9fff]", pair[0])), read[0] if read else ("", ""))

    pairs = [piece.partition("=")[::2] for piece in parts.query.split("&") if piece]
    ranked = sorted((pair for pair in pairs if pair[1]), key=lambda pair: (
        not (keyword and plain(pair[1])[0] == keyword), not sm.SEARCH_INPUT_NAME_RE.search(pair[0]), plain(pair[1])[0].isascii()))
    base = f"{parts.scheme}://{parts.netloc}"
    options = ""
    if ranked and (sm.SEARCH_INPUT_NAME_RE.search(ranked[0][0]) or not plain(ranked[0][1])[0].isascii() or plain(ranked[0][1])[0] == keyword):
        chosen = ranked[0]
        word, codec = plain(chosen[1])
        kept = []
        for pair in pairs:
            if pair is chosen:
                kept.append(f"{pair[0]}={{{{key}}}}")
            elif re.fullmatch(r"p|pn|page|pageno|pageindex", pair[0], re.I) and pair[1] == "1":
                kept.append(f"{pair[0]}={{{{page}}}}")
            elif not sm._personal_query("=".join(pair)):
                kept.append("=".join(pair))
        template = base + sm.page_url(parts.path or "/") + "?" + "&".join(kept)
    else:
        segments = parts.path.split("/")
        at = next((i for i, piece in reversed(list(enumerate(segments))) if plain(piece)[0] and (
            plain(piece)[0] == keyword or not plain(piece)[0].isascii() or (i and _SEARCH_URL_RE.search(segments[i - 1])))), -1)
        if at < 0 or "." in plain(segments[at])[0] and plain(segments[at])[0].isascii():
            return "", ""
        stem, dot, tail = segments[at].partition(".")
        word, codec = plain(stem)
        segments[at] = "{{key}}" + dot + tail
        template = base + "/".join(piece if "{{key}}" in piece else sm.page_url(piece) for piece in segments)
    if codec and codec != "utf-8" and not word.isascii():
        options = ',{"charset":"' + codec + '"}'
    return (template + options, word) if word and not sm.rule_violation("searchUrl", template + options) else ("", "")


class PasteMaker(sm.Maker):
    """``run_pasted`` makes what it can from the given pages; the result has the shape of ``Maker.run``."""

    def __init__(self, pages: list[Pasted], *, search_url: str = "", **options: Any) -> None:
        super().__init__(pages[0].page.url, verify=False, **options)
        self.entries = pages
        self.search_url_given = search_url.strip()
        self.reader = PastedPages(pages)
        self.missing_search = False

    def own_address(self, url: str) -> str:
        parts = urlsplit(url)
        kept = [piece for piece in parts.query.split("&") if piece and not sm._personal_query(piece)]
        return parts._replace(query="&".join(kept)).geturl()

    # -- what a page is ------------------------------------------------------------------------------
    def kind_of(self, page: Any) -> str:
        parts = urlsplit(page.url)
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        words = [name for name, value in pairs if value and not value.isdigit() and sm.SEARCH_INPUT_NAME_RE.search(name) and not _GROUP_NAME_RE.search(name)]
        searching = bool(_SEARCH_URL_RE.search(parts.path + "?" + "&".join(name for name, _v in pairs))
                         or any(not re.search("name|title", name, re.I) for name in words))
        if page.is_json:
            data = _json(page)
            for _path, rows in sorted(sm.json_arrays(data), key=lambda pair: -len(pair[1])):
                key = sm.key_of(rows[0], _CHAPTER_KEYS)
                if key and sum(1 for row in rows if sm.CHAPTER_RE.search(str(row.get(key) or ""))) >= max(1, len(rows) // 2):
                    return "toc"
                if key:
                    return "search" if searching or words else "explore"
            return "content" if _longest_text(data)[1] else "info"
        kind, cluster, block = self.classify(page)
        size = len(cluster.items) if cluster is not None else 0
        if kind == "chapter" or (block is not None and block.text_len >= 300 and size < 5 and len(block.el.find_all("a")) <= 5 + block.text_len / 150
                                 and not self._has_book_metadata(page)):
            return "content"
        if searching:
            return "search"
        if kind == "book":
            title = sm.clean_text(page.soup.title) if page.soup.title else ""
            alone = not self._has_book_metadata(page) and self._toc_link(page) is None
            return "toc" if alone and ("目录" in title or _TOC_URL_RE.search(parts.path)) else "info"
        return "info" if self._looks_like_detail(page) else "search" if words else "explore"  # ``?name=`` can be a book as well

    def _sort_in(self) -> dict[str, list[Any]]:
        by: dict[str, list[Any]] = {stage: [] for stage in KINDS}
        for entry in self.entries:
            page = entry.page
            blocked = None if page.is_json else sm.detect_block(page)
            if blocked is not None and not (blocked[0] == "js_render" and sm.find_image_block(page) is not None):
                entry.note = SHELL_NOTE if blocked[0] in ("js_render", "empty") else WALL_NOTE
                self.problems.append(f"{page.url}：{entry.note}")
                continue
            entry.stage = entry.stage or self.kind_of(page)
            by[entry.stage].append(page)
        self.pasted = [page for pages in by.values() for page in pages]
        return by

    # -- run --------------------------------------------------------------------------------------------
    def run_pasted(self) -> dict[str, Any]:
        status, message = "failed", ""
        try:
            with net_guard.request_gate_scope(self.reader):
                self._analyse()
                self.assemble()
                self.finish("verify", "skip", "这些规则只在粘贴的页面上核对过，没有联网验证")
        except sm.MakerCancelled:
            self.source = None
            return self._told("cancelled", "已停止")
        except sm.UnsafeRule as exc:
            self.tainted, self.source = True, None
            message = f"没有输出书源：页面内容里有会被当成脚本执行的内容（{exc.reason}），请不要使用这个网站的书源"
            self.problems.append(message)
            return self._told("failed", message)
        if self.source is not None:
            status = "unverified"
            missing = [KINDS[stage] for stage in ("toc", "content") if not (self.rule_toc if stage == "toc" else self.rule_content)]
            message = "规则已经从粘贴的页面里提取出来，还没有联网验证" + (f"；还缺{'、'.join(missing)}的规则" if missing else "")
        else:
            message = "没能从粘贴的页面里认出内容：" + ("；".join(self.problems[:2]) or "页面结构没有认出来")
        return self._told(status, message)

    def _told(self, status: str, message: str) -> dict[str, Any]:
        result = self.outcome(status, message)
        result.update(usable=status == "unverified" and bool(self.rule_toc and self.rule_content), pasted=True, needsSearchUrl=self.missing_search,
                      pages=[{"url": entry.page.url, "stage": entry.stage, "label": KINDS.get(entry.stage, ""), "note": entry.note} for entry in self.entries])
        return result

    def _analyse(self) -> None:
        self.begin("site")
        by = self._sort_in()
        pages = self.pasted
        self.finish("site", "ok" if pages else "fail", f"{len(pages)} 张页面可以用" if pages else "粘贴的页面里没有可以用的内容",
                    [f"{KINDS[entry.stage]}：{entry.page.url}" for entry in self.entries if not entry.note])
        if not pages:
            return
        self.input_page = pages[0]
        self.origin = sm.origin_of(pages[0].url)
        self.charset = pages[0].charset
        self.root_page = next((page for page in pages if sm._same_url(page.url, self.origin)), None)
        named = self.root_page or next((page for page in by["explore"] + by["search"] + pages if not page.is_json), None)
        self.site_name = self.name_override or (self._name_of(named) if named is not None else "")
        info = by["info"][0] if by["info"] else None
        toc = by["toc"][0] if by["toc"] else None
        if info is not None:
            self._set_book(info, "")
            self._json_info(info) if info.is_json else self.analyze_info()
        elif toc is not None:
            self._set_book(toc, "")
            self.stage_pages.pop("info", None)
        self._leave_out("info", info is None)
        self._toc(info, toc)
        self.content_urls = [page.url for page in by["content"]]
        if by["content"] and by["content"][0].is_json:
            self._json_content(by["content"][0])
        elif by["content"]:
            self.analyze_content()
            if self.chapter_urls and sm.url_shape(self.content_urls[0]) not in {sm.url_shape(url) for url in self.chapter_urls}:
                self.problems.append("粘贴的正文页不在目录里，两边的规则是各自得出的，请核对「章节链接」")
        self._leave_out("content", not by["content"])
        if by["explore"]:
            self.list_page = by["explore"][0]
            self.stage_pages["explore"] = self.list_page
            if self._shape_for(self.list_page):
                self.analyze_explore()
            else:
                self.finish("explore", "fail", "列表页上没有认出书籍链接")
        self._leave_out("explore", not by["explore"])
        if by["search"]:
            self._search(by["search"][0])
        self._leave_out("search", not by["search"])
        for stage in ("info", "toc", "content", "explore", "search"):
            if self.stages[stage]["status"] == "fail" and "脚本" in self.stages[stage]["message"]:
                self.problems.append(SHELL_NOTE)
                break

    def _leave_out(self, stage: str, absent: bool) -> None:
        if absent and self.stages[stage]["status"] == "skip":
            self.finish(stage, "skip", f"没有粘贴{KINDS[stage]}页")

    def _name_of(self, page: Any) -> str:
        kept, self.root_page = self.root_page, page
        try:
            return self._site_name()
        finally:
            self.root_page = kept

    def _shape_for(self, page: Any, word: str = "") -> bool:
        """Know what a book link looks like on ``page``: like the pasted detail page, else the best looking group, else
        (a search that found one or two books) the link whose text has the ``word`` in it."""
        if page.is_json:
            self.shape = self.shape or sm.BookShape.of(page.url)
            return True
        if self.shape is not None and any(self.shape.matches(url) for _a, url in sm.abs_links(page)):
            return True
        found = self._book_candidates(page)
        if found:
            self.shape = found[0][0]
        elif word:
            url = next((url for a, url in sm.abs_links(page) if word in sm.anchor_title(a) and not sm.in_chrome(a)
                        and not sm._same_url(url, page.url)), "")
            self.shape = sm.BookShape.of(url) if url else self.shape
            return bool(url)
        return bool(found)

    def _toc(self, info: Any, toc: Any) -> None:
        if toc is not None and toc.is_json:
            self._json_toc(toc)
            return
        if info is not None and info.is_json and toc is None:
            return
        link = self._toc_link(info) if info is not None and not info.is_json else None
        if toc is None or (link is not None and self.reader.find(link[1]) is toc):
            if info is not None:
                self.analyze_toc()
            if toc is None or self.toc_page is toc:
                return
        # the two pages do not lead to each other: the table of contents gets its rules by itself
        self.problems = [problem for problem in self.problems if not problem.startswith("目录没做成")]
        book_page, book_url = self.book_page, self.book_url
        self.book_page = toc
        self.analyze_toc()
        self.book_page, self.book_url = book_page, book_url
        if info is None or not self.rule_toc:
            return
        self.stage_pages["info"] = info
        if link is not None and self._toc_url_rule(info, link[0], (link[1],)):
            self.problems.append(f"详情页上的目录链接是 {link[1]}，和粘贴的目录页网址不一样，请核对「目录链接」")
        else:
            self.problems.append("详情页上没有找到通往目录页的链接，请自己填「目录链接」")

    # -- search ----------------------------------------------------------------------------------------------
    def _search(self, page: Any) -> None:
        self.begin("search")
        self.stage_pages["search"] = page
        keyword = sm.page_text(self.keyword_override)
        cands: list[Any] = []
        forms = [] if page.is_json else self._search_templates()[0]
        given = ""
        if self.search_url_given:
            try:
                given = sm.normalize_input_url(self.search_url_given)
            except ValueError:
                given = ""
            if given and not sm.same_site(self.origin, given):
                given = ""
        for address in [given, page.url]:
            template, word = search_template(address, page.charset, keyword) if address else ("", "")
            if template:
                keyword = keyword or sm.page_text(word)
                cands.append(sm.Cand(template, sm.CONF_MID, "从搜索结果的网址里推出来的"))
        path = urlsplit(page.url).path
        same = [cand for cand in forms if urlsplit(cand.rule.partition(",{")[0]).path == path]
        if not keyword:  # a form that was posted keeps the word only on the page
            field = next((el for el in page.soup.find_all("input") if str(el.get("type") or "text").lower() in ("text", "search")
                          and sm.SEARCH_INPUT_NAME_RE.search(str(el.get("name") or "")) and str(el.get("value") or "").strip()), None) if not page.is_json else None
            keyword = sm.page_text(field.get("value")) if field is not None else ""
        if not keyword and self.book_title and sm._norm(self.book_title) in page.visible_text:
            keyword = self._keyword()
        # the form of the site says more than one address (its method, its encoding); an address the user typed comes first
        cands = [cand for cand in cands if given and cand is cands[0]] + same + cands + (forms if not cands else [])
        if not self._shape_for(page, keyword):
            self.finish("search", "fail", "搜索结果页上没有认出书籍链接。可以再粘贴一张详情页，或换一个结果多一些的词")
            return
        kept, rules_before = self.root_page, list(self.rules)
        self.root_page = None  # "the answer is the home page again" is a check for a live search
        outcome = self._judge_search(page, keyword)
        self.root_page = kept
        if isinstance(outcome, str):
            self.rules = rules_before
            self.finish("search", "fail", outcome)
            return
        rules, samples, count, basis = outcome
        if keyword and not sm.rule_violation("ruleSearch.checkKeyWord", keyword):
            rules["checkKeyWord"] = keyword
            self.note("ruleSearch.checkKeyWord", sm.Cand(keyword, sm.CONF_HIGH, "粘贴的页面上搜过的词"), keyword)
        self.rule_search = rules
        self.remember("searchUrl", cands)
        usable = [cand for cand in cands if not self.unsafe("searchUrl", cand.rule)]
        if usable:
            self.search_url = usable[0].rule
            self.search_tried = (self.search_url, keyword)
            self.note("searchUrl", usable[0], "")
            self.finish("search", "ok", f"搜索结果里认出 {count} 本书（{basis}）", samples)
            return
        self.missing_search = True
        self.problems.append(SEARCH_NOTE)
        self.finish("search", "warn", "结果列表认出来了，搜索地址还缺", samples)

    # -- JSON pages --------------------------------------------------------------------------------------------
    def _json_field(self, path: str, rule: str, page: Any, basis: str, **where: Any) -> str:
        value = sm._norm(self.replay(path, rule, page, **where).value)
        if value:
            self.note(path, sm.Cand(rule, sm.CONF_HIGH if rule.startswith("$") else sm.CONF_MID, basis), value)
        return value

    def _json_info(self, page: Any) -> None:
        self.begin("info")
        path, node = _find_node(_json(page), sm.JSON_KEYS["name"])
        for field in ("name", "author", "intro", "coverUrl", "kind", "lastChapter"):
            key = sm.key_of(node, sm.JSON_KEYS[field])
            if key and self._json_field(f"ruleBookInfo.{field}", f"{path}.{key}", page, "接口字段"):
                self.rule_info[field] = f"{path}.{key}"
        if "name" in self.rule_info:
            self.book_title = sm._norm(node[sm.key_of(node, sm.JSON_KEYS["name"])])
            self.finish("info", "ok", "接口里取到了书名", [f"书名：{self.book_title}"])
        else:
            self.finish("info", "fail", "接口里没有认出书名")

    def _json_toc(self, page: Any) -> None:
        self.begin("toc")
        self.stage_pages["toc"] = page
        arrays = [(path, rows, sm.key_of(rows[0], _CHAPTER_KEYS)) for path, rows in sm.json_arrays(_json(page))]
        arrays = [entry for entry in arrays if entry[2]]
        if not arrays:
            self.finish("toc", "fail", "接口里没有认出章节列表")
            return
        path, rows, name_key = max(arrays, key=lambda entry: len(entry[1]))
        self.rule_toc = {"chapterList": path}
        self.note("ruleToc.chapterList", sm.Cand(path, sm.CONF_HIGH, "接口返回的章节数组"), f"{len(rows)} 章")
        self._json_field("ruleToc.chapterName", f"$.{name_key}", page, "接口字段", list_rule=path)
        self.rule_toc["chapterName"] = f"$.{name_key}"
        url_key = sm.key_of(rows[0], _CHAPTER_URL_KEYS)
        rule = f"$.{url_key}" if url_key else self._id_address(rows)
        if rule and self._json_field("ruleToc.chapterUrl", rule, page, "接口字段" if url_key else "按接口里的编号拼出正文地址", list_rule=path):
            self.rule_toc["chapterUrl"] = rule
            self.chapter_urls = [sm._norm(self.replay("ruleToc.chapterUrl", rule, page, list_rule=path, item=i).value) for i in range(min(3, len(rows)))]
        else:
            self.problems.append("接口里没有章节链接。再粘贴一张这本书的正文页，或自己填「章节链接」")
        self.finish("toc", "ok" if "chapterUrl" in self.rule_toc else "warn", f"接口里取到 {len(rows)} 个章节",
                    [f"第 {i + 1} 项：{sm._norm(row.get(name_key))}" for i, row in enumerate(rows[:3])])

    def _id_address(self, rows: list[dict[str, Any]]) -> str:
        """The address of a chapter with its number in it, when a pasted chapter page shows how it is written."""
        key = sm.key_of(rows[0], _CHAPTER_ID_KEYS)
        if not key:
            return ""
        for entry in self.entries:
            if entry.stage != "content":
                continue
            address = self.own_address(entry.page.url)
            for row in rows:
                pattern = re.compile(rf"(?<![0-9A-Za-z]){re.escape(str(row.get(key)))}(?![0-9A-Za-z])")
                if len(pattern.findall(address)) == 1:
                    return pattern.sub("{{$." + key + "}}", sm.page_url(address))
        return ""

    def _json_content(self, page: Any) -> None:
        self.begin("content")
        self.stage_pages["content"] = page
        path, text = _longest_text(_json(page))
        value = self.replay_content(path, page) if text else ""
        if not value.strip():
            self.finish("content", "fail", "接口里没有找到成段的正文")
            return
        self.rule_content["content"] = path
        self.note("ruleContent.content", sm.Cand(path, sm.CONF_HIGH, "接口里最长的一段文字"), sm._strip_tags(value)[:80])
        self.finish("content", "ok", "取到了正文", [f"{len(sm._strip_tags(value))} 字：{sm._short(sm._strip_tags(value), 60)}"])


def _json(page: Any) -> Any:
    try:
        return json.loads(vsp.extract_json(page.text) or page.text)
    except (TypeError, ValueError):
        return None


def _find_node(data: Any, names: tuple[str, ...], path: str = "$", depth: int = 0) -> tuple[str, dict[str, Any]]:
    """The outermost object that has one of ``names``."""
    if isinstance(data, dict) and depth < 6:
        if sm.key_of(data, names):
            return path, data
        for key, value in data.items():
            if isinstance(value, dict) and re.fullmatch(r"[A-Za-z_]\w*", str(key)):
                found = _find_node(value, names, f"{path}.{key}", depth + 1)
                if found[1]:
                    return found
    return path, {}


def _longest_text(data: Any, path: str = "$", depth: int = 0) -> tuple[str, str]:
    """``(rule, text)`` of the longest text of at least 100 characters."""
    best = ("", "")
    if isinstance(data, dict) and depth < 6:
        for key, value in data.items():
            if not re.fullmatch(r"[A-Za-z_]\w*", str(key)):
                continue
            here = f"{path}.{key}"
            found = (here, value) if isinstance(value, str) and len(value) >= 100 else _longest_text(value, here, depth + 1)
            if len(found[1]) > len(best[1]):
                best = found
    return best


def check_pages(raw: Any, site: str = "") -> list[Pasted]:
    """The pages of a request, checked; ``ValueError`` says which one is wrong.  ``site``: they must belong to it."""
    rows = [row for row in raw if isinstance(row, dict)] if isinstance(raw, list) else []
    if not rows:
        raise ValueError("先粘贴至少一页")
    if len(rows) > MAX_PAGES:
        raise ValueError(f"一次最多 {MAX_PAGES} 页")
    pages = []
    for index, row in enumerate(rows, start=1):
        try:
            entry = Pasted.of(str(row.get("url") or ""), str(row.get("text") or ""), str(row.get("stage") or ""))
            home = site or (pages[0].page.url if pages else "")
            if home and not sm.same_site(home, entry.page.url):
                raise ValueError("和其他页面不是同一个网站")
        except ValueError as exc:
            raise ValueError(f"第 {index} 页：{exc}" if len(rows) > 1 else str(exc)) from None
        pages.append(entry)
    return pages
