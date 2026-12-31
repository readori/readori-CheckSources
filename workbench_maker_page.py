"""R326 「规则生成」: the page of the book-source workbench that turns one address into a book source.

An optional add-on of ``workbench_gui.py``.  The window mixes ``MakerPageMixin`` in when this file is present and
``available()`` says the engine is shipped too (``validator/source_maker.py`` + ``validator/source_maker_cli.py``);
without them the workbench has no such page and no button for it.  Like the rest of the window, the page never imports
the validator: it sends the ``make`` RPC job to the child process and renders the ``make.*`` events.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from tk_hint import HintButton

MAKER_TAB = "规则生成"
MADE_FOLDER_NAME = "readori-source-maker"  # working copies of made sources, under the system temp folder
MADE_KEEP_SECONDS = 24 * 3600  # copies an earlier session left behind are removed after a day
MAKER_INTRO = ("把小说网站的网址贴进来（首页、分类页、某本书的页面、某一章的页面都可以），点「开始生成」。"
               "工具会像读者一样翻几页，认出搜索、分类、书籍信息、目录和正文，做成书源，再到真实网站上从头到尾验证一遍。")
MAKER_LIMITS = ("说明：不会绕过验证码、登录、付费章节和防爬验证，遇到就停下并告诉你原因；只访问你输入的这个网站，"
                "请求次数有上限、每次之间有间隔，随时可以停止。")
MAKER_SITES = "做好后会放进左侧列表，可直接改规则。目前支持文字站和图片（漫画）站，音频 / 视频站做不了。"
# (stage id, label) in the order the page shows them; ids are the ``stage`` of the ``make.*`` events
MAKER_STAGES = (("site", "打开网站"), ("book", "找一本书"), ("info", "详情"), ("toc", "目录"), ("content", "正文"),
                ("explore", "发现"), ("search", "搜索"), ("verify", "全链路验证"))
MAKER_STATUS_TEXT = {"running": "进行中…", "ok": "✓ 成功", "warn": "△ 部分", "fail": "✗ 没做成", "skip": "– 未做",
                     "": "等待"}

MAKER_BUTTON_TEXT = "＋ 规则生成"


def available() -> bool:
    """Whether the engine behind the page is shipped.  A frozen build bundles the page only together with it."""
    if getattr(sys, "frozen", False):
        return True
    package = Path(__file__).resolve().parent / "validator"
    return (package / "source_maker.py").is_file() and (package / "source_maker_cli.py").is_file()


def self_test_problems(window: Any) -> list[str]:
    """Used by ``workbench_gui.self_test``: the page exists and lists every stage."""
    window.show_maker()
    return [] if len(window.make_tree.get_children()) == len(MAKER_STAGES) else ["maker stages"]


class MakerPageMixin:
    """Everything of the 「规则生成」 page; mixed into ``WorkbenchWindow`` (uses its widgets and RPC client)."""

    def _init_maker_state(self) -> None:
        self.make_url_var = tk.StringVar()
        self.make_max_var = tk.IntVar(value=40)
        self.make_interval_var = tk.StringVar(value="0.8")
        self.make_summary_var = tk.StringVar(value="")
        self.made_text = ""
        self.made_name = ""
        self.made_draft: dict[str, Any] | None = None
        self.made_files: list[Path] = []

    def _add_maker_button(self, parent: Any) -> None:
        ttk.Button(parent, text=MAKER_BUTTON_TEXT, command=self.show_maker).pack(fill="x", pady=(4, 0))

    def _maker_job_buttons(self, running: bool) -> None:
        self.make_button.configure(state="disabled" if running else "normal")
        making = running and self.job is not None and self.job.get("kind") == "make"
        self.make_stop_button.configure(state="normal" if making else "disabled")

    def _maker_job_finished(self) -> None:
        if self.make_summary_var.get() == "正在生成…":
            self.make_summary_var.set("已停止")
        for stage, _label in MAKER_STAGES:  # nothing is "in progress" once the job is over
            if self.make_state.get(stage, "") == "running":
                self._make_set_stage(stage, "skip", "没有做完")

    def _build_maker_tab(self) -> None:
        page = ttk.Frame(self.result_tabs, padding=6)
        self.maker_page = page
        self.result_tabs.add(page, text="规则生成")
        page.columnconfigure(0, weight=1)
        row = ttk.Frame(page)
        row.grid(row=1, column=0, sticky="ew", pady=(6, 2))
        ttk.Label(row, text="网址").pack(side="left")
        HintButton(row, MAKER_INTRO + MAKER_SITES, area=page, wraplength=430,
                   grid={"row": 0, "column": 0, "sticky": "ew"}).pack(side="left")
        self.make_entry = ttk.Entry(row, textvariable=self.make_url_var)
        self.make_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.make_entry.bind("<Return>", lambda _e: self._make_start())
        row = ttk.Frame(page)
        row.grid(row=2, column=0, sticky="ew", pady=(2, 4))
        self.make_button = ttk.Button(row, text="▶ 开始生成", command=self._make_start)
        self.make_button.pack(side="left")
        self.make_stop_button = ttk.Button(row, text="■ 停止生成", command=self._stop, state="disabled")
        self.make_stop_button.pack(side="left", padx=4)
        ttk.Label(row, text="秒").pack(side="right")
        ttk.Combobox(row, textvariable=self.make_interval_var, values=["0.5", "0.8", "1.5", "3"], width=4,
                     state="readonly").pack(side="right", padx=2)
        ttk.Label(row, text="次，间隔").pack(side="right")
        ttk.Spinbox(row, from_=10, to=80, increment=5, textvariable=self.make_max_var, width=4).pack(side="right", padx=2)
        ttk.Label(row, text="最多请求").pack(side="right")
        self.make_tree = ttk.Treeview(page, columns=("stage", "state", "note"), show="headings", height=len(MAKER_STAGES),
                                      selectmode="browse")
        for name, title, width in (("stage", "步骤", 84), ("state", "结果", 72), ("note", "说明", 250)):
            self.make_tree.heading(name, text=title)
            self.make_tree.column(name, width=width, anchor="w", stretch=name == "note")
        self.make_tree.grid(row=3, column=0, sticky="ew")
        self.make_tree.bind("<<TreeviewSelect>>", self._on_select_make_stage)
        self.make_samples: dict[str, list[str]] = {}
        self._make_reset_stages()
        ttk.Label(page, textvariable=self.make_summary_var, wraplength=430, justify="left").grid(row=4, column=0, sticky="ew",
                                                                                                 pady=(4, 2))
        holder = ttk.Frame(page)
        holder.grid(row=5, column=0, sticky="nsew")
        page.rowconfigure(5, weight=1)
        self.make_text = self._text_with_scroll(holder, wrap="word", state="disabled", height=10, width=40,
                                                font=("Consolas", 10))
        for tag, color in (("err", "#c62828"), ("ok", "#2e7d32"), ("warn", "#b26a00"), ("dim", "#6b7780")):
            self.make_text.tag_configure(tag, foreground=color)
        buttons = ttk.Frame(page)
        buttons.grid(row=6, column=0, sticky="ew", pady=(4, 0))
        self.make_copy_button = ttk.Button(buttons, text="复制书源 JSON", command=self._make_copy, state="disabled")
        self.make_copy_button.pack(side="left")
        self.make_save_button = ttk.Button(buttons, text="导出 JSON…", command=self._make_save, state="disabled")
        self.make_save_button.pack(side="left", padx=4)
        # a run that got only part of the rules: the rest is written by hand in the workbench
        self.make_edit_button = ttk.Button(buttons, text="打开工作台编辑", command=self._make_open, state="disabled")
        self.make_edit_button.pack(side="left")
        ttk.Label(page, text=MAKER_LIMITS, wraplength=430, justify="left", foreground="#6b7780").grid(
            row=7, column=0, sticky="ew", pady=(6, 0))

    # -- make a source from a URL -----------------------------------------------------------
    def show_maker(self) -> None:
        """Bring the 「规则生成」 page to the front (also called by the batch window's button)."""
        self.result_tabs.select(self.maker_page)
        self.make_entry.focus_set()

    def _make_reset_stages(self) -> None:
        self.make_tree.delete(*self.make_tree.get_children())
        self.make_samples = {}
        self.make_state: dict[str, str] = {}
        for stage, label in MAKER_STAGES:
            self.make_tree.insert("", "end", iid=stage, values=(label, MAKER_STATUS_TEXT[""], ""))

    def _make_set_stage(self, stage: str, status: str, note: str, samples: list[str] | None = None) -> None:
        if not self.make_tree.exists(stage):
            return
        label = dict(MAKER_STAGES)[stage]
        self.make_state[stage] = status
        self.make_tree.item(stage, values=(label, MAKER_STATUS_TEXT.get(status, status), note))
        if samples is not None:
            self.make_samples[stage] = [str(sample) for sample in samples]

    def _make_line(self, text: str, tag: str = "") -> None:
        self.make_text.configure(state="normal")
        self.make_text.insert("end", text + "\n", tag or ())
        self.make_text.see("end")
        self.make_text.configure(state="disabled")

    def _make_start(self) -> None:
        url = self.make_url_var.get().strip()
        if not url:
            self.status_var.set("先输入网址")
            self.make_entry.focus_set()
            return
        if self.job is not None:
            self.status_var.set("已有任务在运行")
            return
        if not self._ensure_rpc():
            return
        try:
            max_requests = int(self.make_max_var.get())
        except (tk.TclError, ValueError):
            max_requests = 40
        try:
            interval = float(self.make_interval_var.get())
        except ValueError:
            interval = 0.8
        self.job = {"kind": "make", "id": None}
        self._set_job_buttons(True)
        self._make_reset_stages()
        self._set_text(self.make_text, "")
        self.make_summary_var.set("正在生成…")
        self.made_text, self.made_name = "", ""
        self.make_copy_button.configure(state="disabled")
        self.make_save_button.configure(state="disabled")
        self.made_draft = None
        self.make_edit_button.configure(state="disabled")
        self.progress.start(12)
        self.status_var.set("正在生成书源…")
        request_id = self.client.send("make", {"url": url, "maxRequests": max_requests, "interval": interval},
                                      on_reply=self._on_make_reply, on_event=self._on_make_event,
                                      on_done=self._on_make_done)
        self.job["id"] = request_id

    def _on_make_reply(self, message: dict[str, Any]) -> None:
        if "error" in message:
            self.status_var.set(f"无法开始：{message['error']}")
            self.make_summary_var.set(f"无法开始：{message['error']}")
            self._finish_job()

    def _on_make_event(self, event: dict[str, Any]) -> None:
        kind = event.get("kind")
        text = str(event.get("text") or "")
        status = str(event.get("status") or "")
        if kind == "make.stage":
            self._make_set_stage(str(event.get("stage") or ""), status, str(event.get("message") or ""),
                                 event.get("samples") if status != "running" else None)
            if status == "running":
                self.status_var.set(f"正在生成书源：{event.get('label') or ''}")
        if text:
            tag = {"ok": "ok", "fail": "err", "warn": "warn"}.get(status, "")
            self._make_line(text, tag or ("dim" if kind == "make.fetch" else ""))

    def _on_make_done(self, done: dict[str, Any]) -> None:
        self._finish_job()
        status = done.get("status")
        if status == "error":
            message = str(done.get("message") or "出错了")
            self.status_var.set(message)
            self.make_summary_var.set(message)
            self._make_line(message, "err")
            return
        for stage in done.get("stages") or []:
            self._make_set_stage(str(stage.get("stage") or ""), str(stage.get("status") or ""),
                                 str(stage.get("message") or ""), stage.get("samples") or [])
        for stage, _label in MAKER_STAGES:
            if not self.make_state.get(stage):
                self._make_set_stage(stage, "skip", "没有做到这一步")
        headline = str(done.get("message") or ("已停止" if status == "cancelled" else "完成"))
        self.make_summary_var.set(("✓ " if done.get("ok") else "") + headline)
        self.status_var.set(headline)
        report = str(done.get("report") or "")
        if report:
            self._set_text(self.make_text, report)
        self.made_text = str(done.get("sourceText") or "")
        self.made_name = str((done.get("site") or {}).get("name") or "")
        if not self.made_text:
            self.made_draft = done.get("draft") if isinstance(done.get("draft"), dict) else None
            if self.made_draft is not None:
                self.make_edit_button.configure(state="normal")
                self.status_var.set(headline + "。已经认出来的规则可以打开工作台补齐。")
            return
        self.make_copy_button.configure(state="normal")
        self.make_save_button.configure(state="normal")
        self._made_into_list(self.made_text, headline)

    def _make_open(self) -> None:
        if self.made_draft is None or self.job is not None:
            return
        self.make_edit_button.configure(state="disabled")  # it is in the list from here on
        self._made_into_list(json.dumps([self.made_draft], ensure_ascii=False, indent=2), "规则还不完整")

    def _made_into_list(self, text: str, headline: str) -> None:
        try:
            folder = self._made_folder()
            folder.mkdir(parents=True, exist_ok=True)
            self._purge_made_files(mine=False)
            path = folder / f"made-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.json"
            path.write_text(text + "\n", encoding="utf-8", newline="\n")
            self.made_files.append(path)
        except OSError as exc:
            self.status_var.set(f"{headline}（没能放进左侧列表：{exc}）")
            return

        def select_new(result: dict[str, Any]) -> None:
            sources = result.get("sources") or []
            if sources and self.job is None:
                key = sources[-1]["sourceKey"]
                if self.source_tree.exists(key):
                    self.source_tree.selection_set(key)
                    self.source_tree.see(key)
            self.status_var.set(headline + "。书源已放进左侧列表，中间可以直接改规则，改完点「校验此源」。")

        self._load_path(str(path), append=bool(self.rows), on_loaded=select_new)

    def _on_select_make_stage(self, _event: Any = None) -> None:
        selection = self.make_tree.selection()
        if not selection or self.job is not None:
            return
        samples = self.make_samples.get(selection[0]) or []
        label = dict(MAKER_STAGES).get(selection[0], "")
        note = self.make_tree.item(selection[0], "values")[2] if self.make_tree.exists(selection[0]) else ""
        self.make_summary_var.set(f"{label}：{note}" + ("\n" + "\n".join(samples[:6]) if samples else ""))

    def _make_copy(self) -> None:
        if self.made_text:
            self.clipboard_clear()
            self.clipboard_append(self.made_text)
            self.status_var.set("书源 JSON 已复制，可以在 Readori 里用「从剪贴板导入」")

    def _make_save(self) -> None:
        if not self.made_text:
            return
        safe = re.sub(r'[\\/:*?"<>|\s]+', "_", self.made_name).strip("_") or "source"
        path = filedialog.asksaveasfilename(parent=self, title="导出书源 JSON", defaultextension=".json",
                                            initialfile=f"{safe}.json", filetypes=[("书源 JSON", "*.json")])
        if path:
            try:
                Path(path).write_text(self.made_text + "\n", encoding="utf-8", newline="\n")
            except OSError as exc:
                messagebox.showerror("导出失败", str(exc), parent=self)
                return
            self.status_var.set(f"已导出：{path}")

    @staticmethod
    def _made_folder() -> Path:
        return Path(tempfile.gettempdir()) / MADE_FOLDER_NAME

    def _purge_made_files(self, *, mine: bool) -> None:
        """Remove the working copies of made sources: this window's own (``mine``, on close) and any older than a
        day that an earlier session left behind.  The user's real copy is whatever they saved with 「另存为」."""
        doomed = list(self.made_files) if mine else []
        if mine:
            self.made_files = []
        folder = self._made_folder()
        try:
            for path in folder.glob("made-*.json"):
                if path not in doomed and time.time() - path.stat().st_mtime > MADE_KEEP_SECONDS:
                    doomed.append(path)
        except OSError:
            pass
        for path in doomed:
            try:
                path.unlink()
            except OSError:
                pass
        try:
            folder.rmdir()  # only succeeds when nothing is left in it
        except OSError:
            pass
