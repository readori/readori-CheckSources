"use strict";

/* 工作台: one source at a time.  Same behaviour and rpc calls as workbench_gui.py (WorkbenchWindow). */
(function () {
  const RV = window.RV;
  const { h, set, icon, button, iconButton, segmented, toggle, hint, titled, popover, closePopover, toast, confirmBox, formatNumber, formatSize } = RV;

  const STOP_GRACE_MS = 3000;
  const RAW_VIEW_BYTES = 512 * 1024;
  const SOURCE_ROW = 56;
  const STAGE_ZH = { search: "搜索页", explore: "发现页", info: "详情页", toc: "目录页", content: "正文页", "quick-scan": "快速扫描", "full-validation": "完整验证" };
  const RAW_STAGE = { search: "搜索", explore: "发现", info: "详情", detail: "详情", toc: "目录", content: "正文" };

  const W = {
    rows: new Map(), states: new Map(), labels: new Map(), drafts: new Map(), held: [], exported: new Map(), made: new Map(), pending: new Map(), resyncing: null, verdicts: new Map(), loaded: [], current: "", view: {}, job: null,
    lastDebug: {}, suggestions: new Map(), picked: "", raws: [], rawPicked: 0, events: [], pause: null, compare: null,
    keepUrl: false, tab: "基本", result: "log", key: "", filter: "", needsResync: false,
    status: "导入书源后开始调试", statusTone: "", diffMode: "table",
    rule: { field: "", text: "", item: 0, raw: "auto", online: false, outcome: null, busy: false },
  };
  const R = {};

  /* ---- helpers ---------------------------------------------------------------------------------------------- */
  const nested = (obj, path) => path.split(".").reduce((at, part) => (at && typeof at === "object" ? at[part] : undefined), obj);
  function display(value) {
    if (value === undefined || value === null) return "";
    if (typeof value === "string") return value;
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  }
  const short = (value, limit) => {
    const text = display(value).split(/\s+/).join(" ").trim();
    return text.length <= limit ? text : text.slice(0, limit) + "…";
  };
  const allSpecs = () => Object.values(RV.FIELD_SPEC).flat();
  const testable = () => allSpecs().filter((spec) => spec[4]);
  const labelOf = (path) => (allSpecs().find((spec) => spec[0] === path) || [path, path])[1];
  const timeouts = () => {
    const options = RV.state.settings.options || {};
    return { quick: Math.max(1, options.quickTimeout || 8), source: options.sourceTimeout > 0 ? options.sourceTimeout : -1 };
  };

  function status(text, tone) {
    text = RV.zh(text);
    W.status = text;
    W.statusTone = tone || "";
    if (!R.status) return;
    set(R.status, W.job ? h("span.spinner") : icon(tone === "bad" ? "alert" : tone === "ok" ? "checkCircle" : "info"), h("span", text));
    R.status.className = "wb-status" + (W.statusTone ? " tone-" + W.statusTone : "");
  }

  /* ---- loading and selection --------------------------------------------------------------------------------- */
  /* A source is known again, after its file was read again, by the file, its place in it, its address and name.
   * Keys are only positions in the loaded list, so they move when a file cannot be read. */
  const rowAt = (rows, file, at) => Array.from(rows.values()).find((row) => row.file === file && row.at === at);
  const sameSource = (a, b) => !!a && !!b && a.url === b.url && a.name === b.name;

  /* A load answer lists every loaded source; the last `added` of them come from `file`. */
  function addRows(rows, result, file) {
    const first = result.sources.length - result.added;
    result.sources.forEach((row, index) => {
      const known = rows.get(row.sourceKey);
      const origin = index >= first ? { file, at: index - first } : known ? { file: known.file, at: known.at } : {};
      rows.set(row.sourceKey, Object.assign(row, origin));
    });
  }

  /* After the child process died: read the files again, then put the edits back.  Edits of a file that cannot be read
   * are held (W.held) until it is imported again. */
  function ensureSynced() {
    if (W.needsResync && !W.resyncing) W.resyncing = resync().finally(() => (W.resyncing = null));
    return W.resyncing || Promise.resolve(true);
  }

  async function resync() {
    W.needsResync = false;
    const rows = new Map();
    const read = [];
    const failed = [];
    for (const path of W.loaded) {
      try {
        addRows(rows, await RV.rpc.call("load", { path, append: read.length > 0 }), path);
        read.push(path);
      } catch (error) {
        await new Promise((resolve) => setTimeout(resolve, 400));  // let a second crash be reported first
        if (W.needsResync) return false;  // it died again: keep everything and try on the next action
        failed.push(path);
      }
    }
    const old = W.rows;
    const drafts = new Map(W.drafts);
    const verdicts = new Map(W.verdicts);
    let moved = failed.length > 0;
    let current = "";
    for (const [key, row] of old) {
      const state = W.states.get(key);
      const draft = drafts.get(key);
      const now = rowAt(rows, row.file, row.at);
      const found = sameSource(row, now);
      if (!found || now.sourceKey !== key) moved = true;
      if (found && key === W.current) current = now.sourceKey;
      const labels = W.labels.get(key);
      if ((state && state.changed) || draft || labels) W.held.push({ file: row.file, at: row.at, url: row.url, name: row.name, state: state && state.changed ? state : null, draft, labels });
    }
    W.labels.clear(); W.states.clear(); W.drafts.clear(); W.verdicts.clear();
    for (const [key, verdict] of verdicts) {
      const row = old.get(key);
      const now = row && rowAt(rows, row.file, row.at);
      if (sameSource(row, now)) W.verdicts.set(now.sourceKey, verdict);
    }
    W.rows = rows;
    W.loaded = read;
    if (W.current && !current) resetResults();
    W.current = current;
    if (!current) W.view = {};
    await restoreHeld();
    if (W.needsResync) return false;
    if (moved) renderShell();  // the same key may now mean another source: build the controls anew
    else renderSources();
    if (W.current && !W.states.has(W.current)) RV.rpc.send("edit", { sourceKey: W.current, op: "get" }, { reply: onEditReply });
    if (failed.length || W.held.length) reportHeld(failed);
    return true;
  }

  async function restoreHeld() {
    const labels = new Map();
    for (const item of W.held.slice()) {
      const row = rowAt(W.rows, item.file, item.at);
      if (!sameSource(item, row) || ((item.state || item.draft) && (W.states.get(row.sourceKey) || {}).changed)) continue;
      if (item.state) {
        try {
          applyState(await RV.rpc.call("edit", { sourceKey: row.sourceKey, op: "restore", working: item.state.working }));
        } catch (error) {
          if (W.needsResync) return;
          toast("没能恢复「" + item.name + "」的修改：" + error.message, "bad");
          continue;
        }
      }
      if (item.draft) W.drafts.set(row.sourceKey, item.draft);
      if (item.labels) labels.set(row.sourceKey, item);
      W.held.splice(W.held.indexOf(item), 1);
    }
    if (!labels.size) return;
    try {
      adoptLabels(await RV.rpc.call("relabel", { values: Object.fromEntries(Array.from(labels, ([key, item]) => [key, item.labels])) }));
    } catch (error) {
      labels.forEach((item) => W.held.push(Object.assign({}, item, { state: null, draft: null })));
    }
  }

  function reportHeld(failed) {
    const files = Array.from(new Set(failed.concat(W.held.map((item) => item.file)))).join("、");
    const text = W.held.length
      ? `有 ${W.held.length} 条书源的修改还没恢复。请重新导入 ${files}，读回来后会自动恢复`
      : `后台进程重启后没能重新读入 ${files}，请重新导入`;
    status(text, "bad");
    toast(text, "bad");
  }

  async function send(method, params, handlers = {}) {
    if (W.needsResync || W.resyncing) {
      const asked = params && params.sourceKey ? W.rows.get(params.sourceKey) : null;
      const ok = await ensureSynced();
      if (ok && asked) {  // the key was chosen before the files were read again
        const now = rowAt(W.rows, asked.file, asked.at);
        if (!sameSource(asked, now)) {
          if (handlers.reply) handlers.reply({ error: "这条书源需要重新导入" });
          return null;
        }
        params = Object.assign({}, params, { sourceKey: now.sourceKey });
      }
      // loading new files and the maker do not depend on what was open before
      if (!ok && !["load", "cancel"].includes(method) && !method.startsWith("make")) {
        if (handlers.reply) handlers.reply({ error: "书源需要重新读入" });
        return null;
      }
    }
    return RV.rpc.send(method, params, handlers);
  }

  function call(method, params) {
    return new Promise((resolve, reject) => {
      send(method, params, { reply: (message) => ("error" in message ? reject(new Error(message.error)) : resolve(message.result)) });
    });
  }

  /* `made`: the file is a working copy from the rule page, so the source is saved nowhere until it is exported; true when the
   * user changed its rules there. */
  async function loadPath(path, append, made) {
    status("正在读取书源…");
    let result;
    try {
      await ensureSynced();
      if (W.needsResync) throw new Error("后台进程不稳定，请再试一次");
      append = append && W.rows.size > 0;
      result = await call("load", { path, append });
    } catch (error) {
      status("导入失败：" + error.message, "bad");
      toast("导入失败：" + error.message, "bad");
      return false;
    }
    if (!append) {
      W.rows.clear(); W.exported.clear(); W.states.clear(); W.labels.clear(); W.verdicts.clear(); W.drafts.clear(); W.made.clear();
      W.loaded = [];
      W.current = "";
    }
    if (!W.loaded.includes(path)) W.loaded.push(path);
    if (made !== undefined) W.made.set(path, made);
    addRows(W.rows, result, path);
    const waiting = W.held.length;
    await restoreHeld();
    renderShell();
    const restored = waiting - W.held.length;
    status(`已导入 ${formatNumber(result.added)} 条书源（共 ${formatNumber(result.count)} 条）` + (restored ? `，恢复了 ${restored} 条的修改` : ""), "ok");
    if (!W.current && W.rows.size) select(W.rows.keys().next().value);
    return true;
  }

  async function importSources() {
    const input = await RV.bridge.pick_input("file");
    if (!input) return;
    if (input.error) { toast(input.error, "bad"); return; }
    await loadPath(input.path, W.rows.size > 0);
  }

  function select(key) {
    if (!key || key === W.current) return;
    if (W.job) { status("正在运行，先停止或等它结束再换书源。"); return; }
    W.current = key;
    showList(false);
    renderListToggle();
    W.view = {};
    W.lastDebug = {};
    resetResults();
    renderSources();
    send("edit", { sourceKey: key, op: "get" }, { reply: onEditReply });
  }

  function resetResults() {
    W.events = []; W.raws = []; W.rawPicked = 0; W.pause = null; W.compare = null; W.picked = "";
    W.suggestions = new Map();
    W.pending.clear();
    Object.assign(W.rule, { raw: "auto", outcome: null });
    R.rawText = "";
    renderResults();
  }

  /* ---- editing ------------------------------------------------------------------------------------------------ */
  function onEditReply(message) {
    if ("error" in message) {
      status("编辑失败：" + message.error, "bad");
      noteUnsaved();
      renderEditorBody();
      return;
    }
    applyState(message.result);
  }

  function applyState(state) {
    const written = W.labels.has(state.sourceKey) && W.exported.get(state.sourceKey) === editsOf(state.sourceKey);
    W.states.set(state.sourceKey, state);
    if (written) W.exported.set(state.sourceKey, editsOf(state.sourceKey));  // the same edits, now known in full
    W.labels.delete(state.sourceKey);  // part of the state from here on
    const row = W.rows.get(state.sourceKey);
    if (row && state.view) row.group = display(state.view.bookSourceGroup);
    renderSources();
    if (state.sourceKey !== W.current) return;
    W.view = state.view || {};
    renderEditorHead();
    renderEditorBody();
    if (W.result === "diff") renderResultBody();
    renderResultTabs();
    noteUnsaved();
  }

  function edit(params, after) {
    if (!W.current) return;
    send("edit", Object.assign({ sourceKey: W.current }, params), { reply: (message) => { if (after) after(message); onEditReply(message); } });
  }

  /* Groups and tags changed in many sources at once (groups.js).  W.labels remembers what changed in sources whose full
   * state was never asked for, so that it can be put back like any other edit. */
  function adoptLabels(answer) {
    const changed = Object.entries(answer.changed);
    changed.forEach(([key, values]) => {
      const row = W.rows.get(key);
      if (row && "bookSourceGroup" in values) row.group = values.bookSourceGroup || "";
      if (answer.same.includes(key)) W.labels.delete(key);  // back to what was imported
      else W.labels.set(key, Object.assign({}, W.labels.get(key), values));
      if (W.states.has(key) || key === W.current) RV.rpc.send("edit", { sourceKey: key, op: "get" }, { reply: onEditReply });
    });
    renderSources();
    return changed.length;
  }

  const fieldId = (path) => "f-" + path.replace(/\./g, "-");
  const fieldText = (kind, value) => (kind === "bool" ? String(!!value) : display(value).replace(/\r\n?/g, "\n"));
  const controlText = (control) => (control.type === "checkbox" ? String(control.checked) : control.value);

  function commit(spec, control) {
    const [path, label, kind] = spec;
    if (!W.current) return;
    const old = nested(W.view, path);
    const base = control.dataset.base;
    const now = controlText(control);
    if (now === base) return;
    const back = () => { if (kind === "bool") control.checked = base === "true"; else control.value = base; noteUnsaved(); };
    let value = kind === "bool" ? control.checked : control.value;
    if (kind === "int") {
      const text = value.trim();
      if (text === base.trim()) { back(); return; }
      if (!/^-?\d+$/.test(text)) { status(label + " 需要整数", "bad"); back(); return; }
      value = parseInt(text, 10);
    } else if (kind !== "bool" && old && typeof old === "object") {
      try { value = JSON.parse(value); } catch (error) { status(label + " 原来是 JSON 结构，请填写合法的 JSON", "bad"); back(); return; }
    }
    control.dataset.base = now;
    W.pending.set(path, (W.pending.get(path) || 0) + 1);
    edit({ op: "set", path, value, reason: "手动编辑：" + label }, () => W.pending.set(path, Math.max(0, (W.pending.get(path) || 0) - 1)));
  }

  /* The buttons stay the same nodes, so a click that started before an answer arrived is not lost. */
  function renderEditorHead() {
    if (!R.editorHead) return;
    const state = W.states.get(W.current) || {};
    const changes = (state.diff || []).length;
    let nodes = R.editorHead.nodes;
    if (!nodes) {
      nodes = R.editorHead.nodes = [
        iconButton("undo", "撤销", () => edit({ op: "undo" })),
        iconButton("redo", "重做", () => edit({ op: "redo" })),
        iconButton("restore", "还原到导入时", async () => {
          if (await confirmBox({ title: "还原这条书源？", body: "放弃全部修改，回到导入时的样子。", ok: "还原", danger: true })) {
            W.drafts.delete(W.current);
            if (W.tab === "JSON" && R.editorBody) { R.editorBody.dataset.shown = ""; renderEditorBody(); }
            edit({ op: "reset" });
          }
        }),
        h("span.changed"),
      ];
      set(R.editorHead, nodes);
    }
    const [undo, redo, reset, label] = nodes;
    undo.disabled = !state.canUndo;
    redo.disabled = !state.canRedo;
    reset.disabled = !state.changed;
    label.classList.toggle("is-on", !!state.changed);
    label.textContent = state.changed ? `已修改 ${changes} 处` : "未修改";
  }

  function fieldNode(spec, changedPaths) {
    const [path, label, kind, tip, canTest] = spec;
    const value = nested(W.view, path);
    const id = fieldId(path);
    let control;
    if (kind === "bool") {
      control = toggle(label, !!value, null);
      control.input.id = id;
      control.input.dataset.base = fieldText(kind, value);
      control.input.addEventListener("change", () => commit(spec, control.input));
      return h("div.field.field-bool", control, hint(tip, label));
    }
    if (kind === "text" || display(value).includes("\n")) {  // a one-line input would drop the breaks
      const text = display(value);
      control = h("textarea.input.mono", { id, rows: String(Math.min(5, Math.max(text.length > 40 ? 2 : 1, text.split("\n").length))), spellcheck: "false" });
      control.value = text;
    } else control = h("input.input.mono", { id, type: "text", spellcheck: "false", value: display(value) });
    control.dataset.base = control.value;  // as the control holds it (line endings normalised)
    control.addEventListener("input", noteUnsaved);  // it is sent when the field is left; the window may be closed before
    control.addEventListener("change", () => commit(spec, control));
    const changed = changedPaths.has(path);
    const assisted = canTest || ["searchUrl", "exploreUrl", "header", "bookSourceUrl"].includes(path);
    const issues = assisted ? RV.ruleEditor.attach(control, path, (rule) => { control.value = rule; commit(spec, control); issues.check(); }) : null;
    return h("div.field" + (changed ? ".is-changed" : ""),
      h("div.field-head", h("label", { for: id }, label), hint(tip, label), changed ? h("span.field-mark", "已改") : null,
        canTest ? h("button.try", { type: "button", title: "测试这条规则", "aria-label": "测试规则：" + label, onclick: () => testField(path) }, icon("play"), h("span", "试一下")) : null),
      control, issues);
  }

  function renderEditorBody() {
    if (!R.editorBody) return;
    const state = W.states.get(W.current);
    if (!state) {
      R.editorBody.dataset.shown = "";
      set(R.editorBody, h("div.empty", icon("file"), h("p", "在左边选一条书源")));
      return;
    }
    // same source, same tab: update the controls in place so focus, caret and unsent typing survive
    const shown = W.current + "|" + W.tab;
    if (R.editorBody.dataset.shown === shown) { patchEditorBody(state); return; }
    R.editorBody.dataset.shown = shown;
    const top = R.editorBody.scrollTop;
    if (W.tab === "JSON") {
      const key = W.current;
      const area = h("textarea.input.mono.json", { spellcheck: "false", "aria-label": "书源 JSON" });
      const note = h("span.draft-note");
      const discard = button("放弃草稿", { kind: "quiet", small: true, onclick: () => { W.drafts.delete(key); area.value = area.dataset.base; mark(); } });
      const stale = () => W.drafts.has(key) && W.drafts.get(key).base !== area.dataset.base;
      const mark = () => {
        note.hidden = discard.hidden = !W.drafts.has(key);
        note.textContent = stale() ? "书源在草稿之后改过" : "有未应用的修改";
        note.classList.toggle("is-stale", stale());
        noteUnsaved();
      };
      const keep = () => {
        const draft = W.drafts.get(key);
        if (area.value === area.dataset.base) W.drafts.delete(key);
        else W.drafts.set(key, { text: area.value, base: draft ? draft.base : area.dataset.base });
        mark();
      };
      area.dataset.base = JSON.stringify(state.working, null, 2);
      area.value = W.drafts.has(key) ? W.drafts.get(key).text : area.dataset.base;
      area.mark = mark;
      area.addEventListener("input", keep);
      mark();
      const parse = () => {
        try { return JSON.parse(area.value); } catch (error) { toast("JSON 格式错误：" + error.message, "bad"); return undefined; }
      };
      const apply = async () => {
        if (parse() === undefined) return;
        const sent = area.value;
        if (stale() && !(await confirmBox({ title: "书源在草稿之后改过", body: "应用这份草稿会盖掉后来在别处做的改动。", ok: "仍然应用", danger: true }))) return;
        if (W.current !== key) return;
        edit({ op: "replace", json: sent }, (message) => {
          if ("error" in message || (W.drafts.get(key) || {}).text !== sent) return;
          W.drafts.delete(key);
          area.dataset.base = sent;  // the answer that follows replaces the text with the stored form
          mark();
        });
      };
      set(R.editorBody, h("div.json-wrap",
        h("div.json-tools",
          button("应用 JSON", { kind: "soft", small: true, ico: "check", onclick: apply }),
          button("格式化", { kind: "quiet", small: true, onclick: () => { const value = parse(); if (value !== undefined) { area.value = JSON.stringify(value, null, 2); keep(); } } }),
          discard, note),
        area));
    } else {
      const changedPaths = new Set((state.diff || []).map((entry) => entry.path));
      set(R.editorBody, RV.FIELD_SPEC[W.tab].map((spec) => fieldNode(spec, changedPaths)));
    }
    R.editorBody.scrollTop = top;
  }

  function patchEditorBody(state) {
    if (W.tab === "JSON") {
      const area = R.editorBody.querySelector("textarea.json");
      const next = JSON.stringify(state.working, null, 2);
      if (area.value === area.dataset.base) area.value = next;
      area.dataset.base = next;
      area.mark();
      return;
    }
    const changedPaths = new Set((state.diff || []).map((entry) => entry.path));
    RV.FIELD_SPEC[W.tab].forEach((spec) => {
      const [path, , kind] = spec;
      const control = R.editorBody.querySelector("#" + fieldId(path));
      if (!control) return;
      if (kind !== "bool") {
        const field = control.closest(".field");
        const mark = field.querySelector(".field-mark");
        const changed = changedPaths.has(path);
        field.classList.toggle("is-changed", changed);
        if (changed && !mark) {
          const added = h("span.field-mark", "已改");
          const tryButton = field.querySelector(".try");
          if (tryButton) tryButton.before(added);
          else field.querySelector(".field-head").appendChild(added);
        } else if (!changed && mark) mark.remove();
      }
      if (W.pending.get(path)) return;  // its own answer is still on the way
      const next = fieldText(kind, nested(W.view, path));
      const now = controlText(control);
      if (now !== control.dataset.base && now !== next) return;  // typed but not sent yet
      if (control.tagName === "INPUT" && kind !== "bool" && next.includes("\n")) {  // became several lines
        control.closest(".field").replaceWith(fieldNode(spec, changedPaths));
        return;
      }
      if (now !== next) {
        if (kind === "bool") control.checked = next === "true";
        else {
          control.value = next;
          const issues = control.closest(".field").querySelector(".rule-issues");
          if (issues) issues.check();
        }
      }
      control.dataset.base = next;
    });
  }

  /* ---- jobs --------------------------------------------------------------------------------------------------- */
  function renderJobButtons() {
    if (!R.debug) return;
    const running = !!W.job;
    const none = !W.current;
    [R.debug, R.step, R.validate, R.compare].forEach((node) => (node.disabled = running || none));
    R.stop.disabled = !running;
    R.stop.hidden = !running;
    R.step.hidden = running;
    if (RV.maker && RV.maker.jobButtons) RV.maker.jobButtons(running);
  }

  function beginJob(kind, method, params, clearLog) {
    if (!W.current) { status("先在左边选一条书源"); return; }
    if (W.job) { status("已有任务在运行"); return; }
    const job = { kind, id: null };
    W.job = job;
    if (clearLog) {
      W.events = []; W.raws = []; W.rawPicked = 0; R.rawText = "";
      W.rule.raw = "auto";
      W.result = "log";
      renderResults();
    }
    renderJobButtons();
    status("运行中…");
    send(method, Object.assign({ sourceKey: W.current }, params), {
      reply: (message) => { if ("error" in message && W.job === job) { finishJob(); status("无法开始：" + message.error, "bad"); } },
      event: onEvent,
      done: (done) => onDone(kind, done),
    }).then((id) => (job.id = id));
  }

  function finishJob() {
    W.job = null;
    W.pause = null;
    renderJobButtons();
    if (R.pause) R.pause.hidden = true;
  }

  function debug(step) {
    beginJob("debug", "debug", { key: W.key.trim(), step, timeout: Math.max(60, timeouts().source), pickBook: 0, pickChapter: 0 }, true);
  }

  function validate() {
    beginJob("validate", "validate", { quickTimeout: timeouts().quick, sourceTimeout: timeouts().source, rounds: 1, trace: true }, true);
  }

  function compareRuns() {
    beginJob("compare", "compare", { quickTimeout: timeouts().quick, sourceTimeout: timeouts().source, rounds: 1 }, false);
    pushEvent({ kind: "pause", stage: "", state: 1, text: "修复前后对比：先验证原始书源，再验证当前书源…" });
  }

  async function restartRpc(message) {
    await RV.rpc.restart();
    finishJob();
    W.needsResync = W.loaded.length > 0;
    await ensureSynced();
    pushEvent({ kind: "error", stage: "", state: -1, text: message });
    status(message, "bad");
  }

  function stop() {
    const job = W.job;
    if (!job) return;
    send("cancel", {}, {});
    status("正在停止…");
    setTimeout(() => { if (W.job === job) restartRpc("后台没有响应停止请求，已强制结束并重启"); }, STOP_GRACE_MS);
  }

  function setVerdict(key, text, ms, tone) {
    W.verdicts.set(key, { text, ms, tone });
    renderSources();
  }

  const toneOf = (result) => (result.passed || result.verdict === "pass" ? "ok" : ["readable", "needsInteraction", "needsAppCheck"].includes(result.verdict) ? "warn" : "bad");

  function onDone(kind, done) {
    finishJob();
    const state = done.status;
    const message = done.message || "";
    status(message || (state === "cancelled" ? "已停止" : "完成"), done.ok ? "ok" : state === "cancelled" ? "" : state === "readable" ? "warn" : "bad");
    const key = W.current;
    if (kind === "debug") {
      W.lastDebug = done;
      if (done.verdict) setVerdict(key, done.verdict.verdictZh || "", done.verdict.responseTimeMs, toneOf(done.verdict));
      (done.raw || []).forEach(addRaw);
      if (state !== "cancelled" && done.eventCount) suggest();
    } else if (kind === "validate") {
      if (done.result) setVerdict(key, done.result.verdictZh || "", done.result.responseTimeMs, toneOf(done.result));
    } else if (kind === "compare") {
      W.compare = done;
      W.result = "compare";
      const after = done.after || {};
      setVerdict(key, after.verdictZh || "", after.responseTimeMs, toneOf(after));
    }
    renderResults();
  }

  function onEvent(event) {
    pushEvent(event);
    if (event.kind === "fetch" && event.raw_id !== undefined && event.raw_id !== null) {
      addRaw({ raw_id: event.raw_id, stage: event.stage, status: event.status, elapsed_ms: event.elapsed_ms, url: event.url, size: (event.data || {}).size });
    } else if (event.kind === "pause") {
      showPause(event.data || {});
    } else if (event.kind === "begin" && event.stage) {
      status("运行中：" + (STAGE_ZH[event.stage] || event.stage));
    }
  }

  /* ---- timeline ----------------------------------------------------------------------------------------------- */
  function eventNodes(event) {
    if (!event.text) return [];
    const tone = event.state === -1 ? "bad" : (event.data || {}).verdict === "readable" ? "warn" : event.state === 1000 ? "ok" : event.kind === "warn" ? "warn" : event.kind === "pause" ? "info" : event.extra ? "dim" : "";
    const lines = event.text.split("\n").map((line) => {
      const match = /^\[([0-9:.]+)\]\s?(.*)$/.exec(line);
      return match ? { time: match[1], text: match[2] } : { time: "", text: line };
    });
    const mark = tone === "ok" ? "check" : tone === "bad" ? "x" : tone === "warn" ? "alert" : tone === "info" ? "info" : event.kind === "fetch" ? "link" : "dot";
    return h("li.event" + (tone ? ".tone-" + tone : "") + ".kind-" + (event.kind || "log"),
      h("span.event-mark", icon(mark)),
      h("span.event-text", lines.map((line, at) => h("span" + (at ? ".more" : ""), RV.zh(line.text.replace(/^\s*[✓✗⚠ⓘ⏸■︽︾≡⇒┌└]\s?/, ""))))),
      h("time", lines[0].time));
  }

  function appendEvent(list, event) {
    const nodes = eventNodes(event);
    if (nodes.length === 0) return;
    if (event.stage && event.stage !== list.dataset.stage) {
      list.dataset.stage = event.stage;
      list.appendChild(h("li.event-stage", STAGE_ZH[event.stage] || event.stage));
    }
    list.appendChild(nodes);
    while (list.children.length > 1500) list.firstChild.remove();
  }

  function pushEvent(event) {
    W.events.push(event);
    if (W.events.length > 3000) W.events.splice(0, W.events.length - 3000);
    if (W.result === "log" && R.timeline && R.timeline.isConnected) {
      const box = R.resultBody;
      const stick = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
      const emptyState = box.querySelector(".empty");
      if (emptyState) emptyState.remove();
      appendEvent(R.timeline, event);
      if (stick) box.scrollTop = box.scrollHeight;
    }
  }

  function showPause(data) {
    W.pause = data;
    W.result = "log";
    renderResults();
    status(`等待选择${data.what === "book" ? "书籍" : "章节"}…`);
  }

  function pausePanel() {
    if (!W.pause) return null;
    const data = W.pause;
    const choices = data.choices || [];
    const what = data.what === "book" ? "书籍" : "章节";
    let picked = 0;
    const resume = () => {
      const choice = choices[picked] ? Number(choices[picked].index || 0) : 0;
      W.pause = null;
      send("resume", { choice }, {});
      renderResults();
      status("运行中…");
    };
    const options = choices.map((choice, index) => h("button.choice", {
      type: "button", role: "radio", "aria-checked": index === 0 ? "true" : "false",
      onclick: (event) => {
        picked = index;
        event.currentTarget.parentNode.childNodes.forEach((node, at) => node.setAttribute("aria-checked", at === index ? "true" : "false"));
      },
      ondblclick: resume,
    }, h("span.choice-dot"), h("span", h("strong", choice.name || "（无名）"), h("small", choice.url || ""))));
    R.pause = h("div.pause", h("div.pause-head", h("strong", `单步暂停：选一个${what}继续`), h("small", `共 ${data.total || choices.length} 项`)),
      h("div.choices", { role: "radiogroup", "aria-label": "可选项" }, options),
      button("用选中的继续", { kind: "primary", small: true, ico: "play", onclick: resume }));
    return R.pause;
  }

  async function copyText(text, done) {
    await RV.bridge.copy_text(text);
    toast(done || "已复制", "ok");
  }

  function logAsText() {
    return W.events.map((event) => event.text).filter(Boolean).join("\n");
  }

  function logView() {
    R.timeline = h("ol.timeline");
    W.events.forEach((event) => appendEvent(R.timeline, event));
    const tools = W.events.length ? h("div.result-tools",
      button("复制全部", { kind: "quiet", small: true, ico: "copy", onclick: () => copyText(logAsText(), "日志已复制") }),
      button("保存日志", { kind: "quiet", small: true, ico: "download", onclick: async () => { const path = await RV.bridge.save_text("debug-log.txt", logAsText()); if (path && !path.error) toast("日志已保存", "ok"); } }),
      button("清空", { kind: "quiet", small: true, onclick: () => { W.events = []; renderResultBody(); } })) : null;
    return [tools, R.timeline,
      !W.events.length ? h("div.empty", icon("play"), h("p", "点「调试」，每一步做了什么会按顺序显示在这里。调试时会真实访问书源里的网站。")) : null,
      pausePanel()];
  }

  /* ---- raw responses ------------------------------------------------------------------------------------------ */
  function addRaw(entry) {
    if (W.raws.some((item) => item.raw_id === entry.raw_id)) return;
    W.raws.push(entry);
    renderResultTabs();
    if (W.result === "raw") renderResultBody();
  }

  async function selectRaw(id) {
    W.rawPicked = id;
    R.rawText = "读取中…";
    renderResultBody();
    try {
      const entry = await call("raw_get", { sourceKey: W.current, rawId: id, maxBytes: RAW_VIEW_BYTES });
      const lines = [`${entry.method} ${entry.url}`,
        `HTTP ${entry.status} · ${entry.charset || "?"} · ${entry.elapsed_ms} ms · ${formatSize(entry.size)}${entry.truncated ? "（已截断）" : ""}`];
      if (entry.final_url && entry.final_url !== entry.url) lines.push("最终地址：" + entry.final_url);
      (entry.history || []).forEach(([code, url]) => lines.push(`跳转：${code} → ${url}`));
      lines.push("", "—— 请求头 ——");
      Object.entries(entry.request_headers || {}).forEach(([k, v]) => lines.push(`${k}: ${v}`));
      if (entry.request_body) lines.push("", "—— 请求体 ——", String(entry.request_body));
      lines.push("", "—— 响应头 ——");
      Object.entries(entry.response_headers || {}).forEach(([k, v]) => lines.push(`${k}: ${v}`));
      lines.push("", "—— 响应正文 ——", entry.body || "");
      R.rawText = lines.join("\n");
    } catch (error) {
      R.rawText = "读取失败：" + error.message;
    }
    if (W.rawPicked === id && W.result === "raw") renderResultBody();
  }

  function rawView() {
    if (!W.raws.length) return h("div.empty", icon("link"), h("p", "调试时向网站发出的每个请求都会记在这里。"));
    return h("div.split",
      h("div.split-top", W.raws.map((entry) => h("button.rawrow", { type: "button", "aria-pressed": entry.raw_id === W.rawPicked ? "true" : "false", onclick: () => selectRaw(entry.raw_id) },
        h("span.code.tone-" + (entry.status >= 200 && entry.status < 400 ? "ok" : "bad"), String(entry.status || "—")),
        h("span.rawrow-main", h("strong", RAW_STAGE[entry.stage] || entry.stage || "请求"), h("small", entry.url || "")),
        h("span.rawrow-meta", h("span", entry.elapsed_ms ? entry.elapsed_ms + " ms" : ""), h("small", formatSize(entry.size)))))),
      W.rawPicked
        ? h("pre.code-view", { tabindex: "0", "aria-label": "请求与响应内容" }, R.rawText)
        : h("div.empty", h("p", "选一条请求查看内容")));
  }

  /* ---- rule test ---------------------------------------------------------------------------------------------- */
  function ruleLoadCurrent() {
    W.rule.text = display(nested(W.view, W.rule.field));
    W.rule.outcome = null;
  }

  function testField(path) {
    W.rule.field = path;
    W.rule.item = 0;
    ruleLoadCurrent();
    const control = R.editorBody && R.editorBody.querySelector("#" + fieldId(path));
    if (control) W.rule.text = controlText(control);
    W.result = "rule";
    renderResults();
    runRuleTest();
  }

  async function runRuleTest() {
    if (!W.current) { status("先在左边选一条书源"); return; }
    if (!W.rule.field) { status("先选要测试的字段"); return; }
    const params = { sourceKey: W.current, field: W.rule.field, rule: W.rule.text.trim() || null, itemIndex: W.rule.item || 0, online: W.rule.online };
    if (W.rule.raw !== "auto") params.rawId = Number(W.rule.raw);
    W.rule.busy = true;
    W.rule.outcome = null;
    if (W.result === "rule") renderResultBody();
    try {
      W.rule.outcome = await call("test_rule", params);
    } catch (error) {
      W.rule.outcome = { failed: error.message };
    }
    W.rule.busy = false;
    if (W.result === "rule") renderResultBody();
  }

  function ruleView() {
    if (!W.current) return h("div.empty", h("p", "先选一条书源"));
    const fieldSelect = h("select.input", { "aria-label": "字段", onchange: () => { W.rule.field = fieldSelect.value; ruleLoadCurrent(); renderResultBody(); } },
      h("option", { value: "" }, "选择字段…"),
      Object.entries(RV.FIELD_SPEC).map(([tab, specs]) => {
        const list = specs.filter((spec) => spec[4]);
        return list.length ? h("optgroup", { label: tab }, list.map((spec) => h("option", { value: spec[0] }, tab + " · " + spec[1]))) : null;
      }));
    fieldSelect.value = W.rule.field;
    const rule = h("textarea.input.mono", { rows: "3", spellcheck: "false", "aria-label": "规则", oninput: () => (W.rule.text = rule.value) });
    rule.value = W.rule.text;
    const item = h("input.input.num", { type: "number", min: "0", max: "999", value: String(W.rule.item), "aria-label": "第几项", onchange: () => (W.rule.item = Math.max(0, parseInt(item.value, 10) || 0)) });
    const raw = h("select.input", { "aria-label": "用哪条响应", onchange: () => (W.rule.raw = raw.value) },
      h("option", { value: "auto" }, "自动"), W.raws.map((entry) => h("option", { value: String(entry.raw_id) }, `#${entry.raw_id} ${RAW_STAGE[entry.stage] || entry.stage || ""}`)));
    raw.value = W.rule.raw;
    const online = toggle("允许规则里的脚本联网", W.rule.online, (on) => (W.rule.online = on));
    const outcome = W.rule.outcome;
    let resultNode = null;
    if (W.rule.busy) resultNode = h("div.loading", h("span.spinner"), "测试中…");
    else if (outcome && outcome.failed) resultNode = h("p.note.tone-bad", icon("alert"), h("span", outcome.failed));
    else if (outcome) {
      const summary = [outcome.kind, outcome.elapsed_ms + " ms", outcome.items_count !== undefined && outcome.items_count !== null ? "列表 " + outcome.items_count + " 项" : ""].filter(Boolean).join(" · ");
      resultNode = h("div.rule-result",
        h("p.note.tone-" + (outcome.ok ? "ok" : "bad"), icon(outcome.ok ? "checkCircle" : "xCircle"), h("span", (outcome.ok ? "取到结果" : "没取到") + "　" + summary)),
        outcome.error ? h("p.note.tone-bad", String(outcome.error)) : null,
        (outcome.warnings || []).map((warning) => h("p.note.tone-warn", icon("alert"), h("span", String(warning)))),
        (outcome.values || []).length ? h("ol.values", outcome.values.map((value) => h("li", short(value, 400)))) : h("p.note", "（没有结果）"));
    }
    const writable = allSpecs().some((spec) => spec[0] === W.rule.field);
    return h("div.form",
      h("label.stack", h("span", "字段"), fieldSelect),
      h("label.stack", h("span", "规则"), rule),
      h("div.inline", h("label.stack", h("span", "第几项"), item), h("label.stack.grow", h("span", "响应"), raw)),
      online,
      h("div.inline",
        button("测试", { kind: "primary", small: true, ico: "play", onclick: runRuleTest }),
        button("写回书源", { kind: "soft", small: true, disabled: !writable, onclick: () => edit({ op: "set", path: W.rule.field, value: W.rule.text, reason: "规则测试：" + labelOf(W.rule.field) }) })),
      resultNode);
  }

  /* ---- suggestions -------------------------------------------------------------------------------------------- */
  async function suggest() {
    if (!W.current) return;
    try {
      const result = await call("suggest", { sourceKey: W.current, keepSourceUrl: W.keepUrl });
      W.suggestions = new Map((result.suggestions || []).map((item) => [item.id, item]));
      W.picked = W.suggestions.size ? W.suggestions.keys().next().value : "";
      W.suggestNote = W.suggestions.size ? "" : "这次调试没有发现可以自动修复的问题。";
      if (W.suggestions.size) status(W.status + " · 有 " + W.suggestions.size + " 条修复建议", W.statusTone);
    } catch (error) {
      W.suggestions = new Map();
      W.suggestNote = error.message;
    }
    renderResults();
  }

  function previewState(item) {
    if (!item.patch || !item.patch.length || item.preview_kind === "none") return ["仅提示", ""];
    if (!item._preview) return [item.preview_kind === "offline" ? "可离线预览" : "需联网预览", ""];
    return item._preview.ok ? ["预览通过", "ok"] : ["预览没通过", "bad"];
  }

  function storePreview(id, outcome) {
    const item = W.suggestions.get(id);
    if (!item) return;
    item._preview = outcome;
    if (outcome.apply_allowed !== undefined && outcome.apply_allowed !== null) item.apply_allowed = !!outcome.apply_allowed;
    if (W.result === "suggest") renderResultBody();
  }

  async function preview(item, online) {
    const params = { sourceKey: W.current, suggestionId: item.id, online };
    if (!online) {
      try { storePreview(item.id, await call("preview", params)); } catch (error) { status("预览失败：" + error.message, "bad"); }
      return;
    }
    if (W.job) { status("已有任务在运行"); return; }
    const job = { kind: "preview", id: null };
    W.job = job;
    renderJobButtons();
    status("在线预览中（会重新请求网站）…");
    send("preview", params, {
      reply: (message) => { if ("error" in message) { finishJob(); status("无法开始：" + message.error, "bad"); } },
      done: (done) => { finishJob(); if (done.preview) storePreview(item.id, done.preview); status(done.message || "在线预览结束", done.ok ? "ok" : "bad"); },
    }).then((id) => (job.id = id));
  }

  async function applySuggestion(item) {
    try {
      applyState(await call("apply_suggestion", { sourceKey: W.current, suggestionId: item.id }));
      item._applied = true;
      renderResults();
      status(`已应用「${item.title}」，可以撤销。改过之后建议重新调试一次。`, "ok");
    } catch (error) {
      toast("应用失败：" + error.message, "bad");
    }
  }

  function suggestView() {
    const keep = toggle("换域名时保持书源地址不变", W.keepUrl, (on) => (W.keepUrl = on));
    const head = h("div.result-tools", keep, button("重新生成", { kind: "quiet", small: true, ico: "restore", onclick: suggest }));
    if (!W.suggestions.size) return [head, h("div.empty", icon("wand"), h("p", W.suggestNote || "调试之后，这里会给出可以试的修改。"))];
    const cards = Array.from(W.suggestions.values()).map((item) => {
      const open = item.id === W.picked;
      const [stateText, tone] = previewState(item);
      const hasPatch = !!(item.patch && item.patch.length && item.preview_kind !== "none");
      return h("article.sugg" + (open ? ".is-open" : ""),
        h("button.sugg-head", { type: "button", "aria-expanded": open ? "true" : "false", onclick: () => { W.picked = open ? "" : item.id; renderResultBody(); } },
          h("span.sugg-code", item.code),
          h("span.sugg-title", h("strong", item.title), h("small", `把握：${item.confidence || "—"} · ${item._applied ? "已应用" : stateText}`)),
          h("span.sugg-flag" + (tone ? ".tone-" + tone : ""), tone ? icon(tone === "ok" ? "check" : "x") : null),
          icon("chevronDown")),
        open ? h("div.sugg-body",
          h("p", item.reason || ""),
          (item.patch || []).map((op) => h("div.patch", h("code", op.path), h("del", short(op.old, 160) || "（空）"), h("ins", short(op.new, 160) || "（空）"))),
          item._preview ? h("p.note.tone-" + (item._preview.ok ? "ok" : "bad"), "预览：" + (item._preview.summary || "")) : null,
          hasPatch ? h("div.inline",
            item.preview_kind === "offline"
              ? button("离线预览", { kind: "soft", small: true, onclick: () => preview(item, false) })
              : button("在线预览（会请求网站）", { kind: "soft", small: true, disabled: !!W.job, onclick: () => preview(item, true) }),
            button("应用", { kind: "primary", small: true, disabled: !item.apply_allowed || item._applied, onclick: () => applySuggestion(item) })) : null) : null);
    });
    return [head, cards];
  }

  /* ---- diff and compare ----------------------------------------------------------------------------------------- */
  function diffView() {
    const state = W.states.get(W.current) || {};
    const entries = state.diff || [];
    if (!entries.length) return h("div.empty", icon("check"), h("p", "还没有改动。"));
    const mode = segmented([{ value: "table", label: "按字段" }, { value: "unified", label: "逐行" }], W.diffMode, (value) => { W.diffMode = value; renderResultBody(); }, { label: "差异显示方式", cls: "seg-small" });
    const body = W.diffMode === "table"
      ? entries.map((entry) => h("div.patch", h("code", labelOf(entry.path) === entry.path ? entry.path : labelOf(entry.path) + " · " + entry.path),
        "note" in entry ? h("span", entry.note) : [h("del", short(entry.old, 160) || "（空）"), h("ins", short(entry.new, 160) || "（空）")]))
      : h("pre.code-view.unified", { tabindex: "0" }, String(state.unified || "").split("\n").map((line) =>
        h("span" + (line.startsWith("+") && !line.startsWith("+++") ? ".add" : line.startsWith("-") && !line.startsWith("---") ? ".del" : ""), line + "\n")));
    return [h("div.result-tools", mode), body];
  }

  function compareView() {
    const done = W.compare;
    if (!done) {
      return h("div.empty", icon("restore"), h("p", "原始书源和当前书源各完整验证一次，看看修好了没有。"),
        button("开始对比", { kind: "soft", small: true, disabled: !W.current || !!W.job, onclick: compareRuns }));
    }
    const mark = (flag) => h("span.tone-" + (flag ? "ok" : "bad"), icon(flag ? "check" : "x"), h("span.sr-only", flag ? "通过" : "没通过"));
    const times = done.elapsedMs || {};
    return [
      h("p.note.tone-" + (done.ok ? "ok" : "bad"), icon(done.ok ? "checkCircle" : "xCircle"), h("span", RV.zh(done.message || ""))),
      h("table.compare",
        h("thead", h("tr", h("th", "环节"), h("th", "修改前"), h("th", "修改后"), h("th", "变化"))),
        h("tbody", (done.rows || []).map((row) => h("tr", h("th", row.label), h("td", mark(row.before)), h("td", mark(row.after)),
          h("td", row.change === "improved" ? h("span.tag.tone-ok", "修好了") : row.change === "regressed" ? h("span.tag.tone-bad", "变差了") : "—"))))),
      h("p.note", `耗时：${times.before !== undefined ? times.before : "?"} ms → ${times.after !== undefined ? times.after : "?"} ms`),
    ];
  }

  /* ---- panels --------------------------------------------------------------------------------------------------- */
  const RESULT_TABS = [["log", "过程"], ["raw", "响应"], ["rule", "测试"], ["suggest", "建议"], ["diff", "差异"], ["compare", "对比"]];

  function renderResultTabs() {
    if (!R.resultTabs) return;
    const counts = { raw: W.raws.length, suggest: W.suggestions.size, diff: ((W.states.get(W.current) || {}).diff || []).length };
    R.resultTabs.childNodes.forEach((node) => {
      const badge = node.dataset && node.dataset.value ? counts[node.dataset.value] : 0;
      if (!node.dataset || !node.dataset.value) return;
      node.classList.toggle("has-badge", !!badge);
    });
    R.resultTabs.value = W.result === "help" ? "" : W.result;
  }

  function renderResultBody() {
    if (!R.resultBody) return;
    const views = {
      log: logView, raw: rawView, rule: ruleView, suggest: suggestView, diff: diffView, compare: compareView,
      help: () => h("pre.help", RV.HELP_TEXT),
    };
    const same = R.resultBody.dataset.view === W.result;
    const top = R.resultBody.scrollTop;
    R.resultBody.dataset.view = W.result;
    set(R.resultBody, views[W.result]());
    R.resultBody.scrollTop = same ? top : 0;
    if (W.result === "log" && W.job) R.resultBody.scrollTop = R.resultBody.scrollHeight;
  }

  function renderResults() {
    renderResultTabs();
    renderResultBody();
    renderJobButtons();
  }

  /* source list: only the rows on screen exist */
  function filtered() {
    const needle = W.filter.trim().toLowerCase();
    return Array.from(W.rows.values()).filter((row) => !needle || row.name.toLowerCase().includes(needle) || row.url.toLowerCase().includes(needle));
  }

  /* What of a source would be lost with the window; "" when nothing is.  W.exported has what the last export wrote. */
  function editsOf(key) {
    const state = W.states.get(key);
    return state && state.changed ? JSON.stringify(state.working || state.view) : W.labels.has(key) ? JSON.stringify(W.labels.get(key)) : "";
  }

  /* Text in a field that was not sent, or whose answer is still on the way. */
  function typing() {
    if (Array.from(W.pending.values()).some((count) => count > 0)) return true;
    return !!R.editorBody && Array.from(R.editorBody.querySelectorAll(".field [data-base]")).some((control) => controlText(control) !== control.dataset.base);
  }

  function noteUnsaved() {
    const open = (key) => { const edits = editsOf(key); return edits && edits !== W.exported.get(key); };
    const made = () => Array.from(W.rows.values()).some((row) => W.made.get(row.file));
    RV.unsaved("workbench", typing() || made() || W.held.length > 0 || W.drafts.size > 0 || Array.from(W.states.keys()).some(open) || Array.from(W.labels.keys()).some(open));
  }

  function renderSources() {
    noteUnsaved();
    if (!R.sources) return;
    const rows = filtered();
    const box = R.sources.parentNode;
    const first = Math.max(0, Math.floor(box.scrollTop / SOURCE_ROW) - 4);
    const last = Math.min(rows.length, first + Math.ceil((box.clientHeight || 600) / SOURCE_ROW) + 10);
    R.sources.style.height = rows.length * SOURCE_ROW + "px";
    const shownRows = rows.slice(first, last);
    const old = new Map(Array.from(R.sources.children, (node) => [node.dataset.key, node]));
    const wanted = new Set(shownRows.map((row) => row.sourceKey));
    old.forEach((node, key) => { if (!wanted.has(key)) node.remove(); });
    shownRows.forEach((row, offset) => {
      const verdict = W.verdicts.get(row.sourceKey);
      const changed = (W.states.get(row.sourceKey) || {}).changed || W.labels.has(row.sourceKey);
      let node = old.get(row.sourceKey);
      if (!node) {
        node = h("button.source", { type: "button", "data-key": row.sourceKey });
        R.sources.appendChild(node);
      }
      node.title = row.url;
      if (row.sourceKey === W.current) node.setAttribute("aria-current", "true");
      else node.removeAttribute("aria-current");
      node.onclick = () => select(row.sourceKey);
      node.onkeydown = (event) => {
        const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
        if (!step) return;
        event.preventDefault();
        const next = rows[first + offset + step];
        if (!next) return;
        box.scrollTop = Math.max(0, Math.min((first + offset + step) * SOURCE_ROW, Math.max(box.scrollTop, (first + offset + step + 1) * SOURCE_ROW - box.clientHeight)));
        select(next.sourceKey);
        renderSources();
        const target = R.sources.querySelector(`[data-key="${next.sourceKey}"]`);
        if (target) target.focus();
      };
      const signature = JSON.stringify([row.name, row.enabled, row.group, verdict, !!changed]);
      if (node.signature !== signature) {  // only a row that changed gets new contents
        node.signature = signature;
        set(node,
          h("span.source-main", h("strong", row.name || "（无名）"), h("small", verdict
            ? [h("span.tone-" + verdict.tone, verdict.text), verdict.ms ? " · " + verdict.ms + " ms" : ""]
            : row.enabled ? row.group || "未分组" : "已停用")),
          changed ? h("span.source-dot", { title: "有改动", "aria-label": "有改动" }) : null);
      }
      node.style.top = (first + offset) * SOURCE_ROW + "px";
    });
    R.sourceCount.textContent = formatNumber(rows.length) + " 条";
  }

  /* ---- source list in a narrow window ----------------------------------------------------------------------------- */
  function showList(open) {
    if (!R.cols) return;
    R.cols.classList.toggle("show-list", open);
    if (R.listToggle) R.listToggle.setAttribute("aria-expanded", open ? "true" : "false");
    if (!open) return;
    const box = R.sources.parentNode;
    box.scrollTop = Math.max(0, filtered().findIndex((row) => row.sourceKey === W.current) * SOURCE_ROW - SOURCE_ROW);
    renderSources();
  }

  function renderListToggle() {
    if (!R.listToggle) return;
    const row = W.rows.get(W.current);
    set(R.listToggle, icon("sidebar"), h("span", row ? row.name || "（无名）" : "书源列表"), icon("chevronDown"));
    R.listToggle.title = "书源列表";
  }

  /* ---- shell ------------------------------------------------------------------------------------------------------ */
  function chip(label, onclick) {
    return h("button.chip", { type: "button", onclick }, label);
  }

  function setKey(value) {
    W.key = value;
    R.key.value = value;
    R.key.focus();
  }

  function needDebug(value, prefix, what) {
    if (value) setKey(prefix + value);
    else status(`先用关键词调试一次，才能知道${what}地址`);
  }

  function exploreMenu(anchor) {
    const raw = display(nested(W.view, "exploreUrl"));
    const entries = raw.replace(/&&/g, "\n").split("\n").map((line) => line.trim()).filter((line) => line.includes("::")).slice(0, 30);
    popover(anchor, entries.length
      ? h("div.menu", entries.map((entry) => h("button.menu-item", { type: "button", onclick: () => { closePopover(); setKey(entry); } }, short(entry, 60))))
      : h("p", "这个书源没有固定的发现地址。"), "popover-menu");
  }

  async function exportSources() {
    if (!W.rows.size) return;
    if (W.held.length && !(await confirmBox({ title: `还有 ${W.held.length} 条书源的修改没恢复`, body: "现在导出不会包含它们。重新导入原来的文件后会自动恢复。", ok: "仍然导出" }))) return;
    const path = await RV.bridge.pick_save("fixed.json");
    if (!path || path.error) return;
    const reportPath = path.replace(/[^\\/]+$/, "fix-report.json");
    try {
      const edits = new Map([...W.states.keys(), ...W.labels.keys()].map((key) => [key, editsOf(key)]));
      const alsoKeys = Array.from(W.rows.values()).filter((row) => W.made.has(row.file)).map((row) => row.sourceKey);
      const result = await call("export", { onlyChanged: true, alsoKeys, path, reportPath, stamp: true, keepSourceUrl: W.keepUrl });
      if (result.count) { W.exported = edits; W.made.clear(); }
      noteUnsaved();
      await confirmBox(result.count
        ? { title: `已导出 ${result.count} 条书源`, body: `书源：${path}\n修复报告：${reportPath}`, ok: "好", cancel: "" }
        : { title: "没有可导出的书源", body: "还没有改动过任何书源。先编辑规则或应用建议。", ok: "好", cancel: "" });
    } catch (error) {
      toast("导出失败：" + error.message, "bad");
    }
  }

  function renderShell() {
    if (!R.root) return;
    ["timeline", "pause", "sources", "editorHead", "editorBody", "resultBody", "resultTabs", "status", "debug", "key"].forEach((name) => (R[name] = null));
    const importButton = button("导入书源", { kind: "soft", ico: "plus", onclick: importSources });
    const maker = RV.maker && RV.state.info.maker ? button("规则生成", { kind: "quiet", ico: "wand", onclick: () => RV.go("maker") }) : null;
    if (!W.rows.size) {
      set(R.root,
        h("header.page-head", h("div.page-titles", titled("h1", "工作台", "一次修一个书源：看它每一步做了什么，改规则，再验证。"), h("p.sub", "调试时会真实访问书源里的网站"))),
        h("div.stage.stage-drop.stage-empty",
          h("span.drop-icon", icon("wrench")),
          titled("h2", "导入书源开始调试", "也可以在验证结果里点「在工作台打开」。"),
          h("div.stage-actions", button("导入书源", { kind: "solid", ico: "file", onclick: importSources }),
            RV.maker && RV.state.info.maker ? button("规则生成", { kind: "ghost", ico: "wand", onclick: () => RV.go("maker") }) : null)),
        R.status = h("p.wb-status", { role: "status", "aria-live": "polite" }));
      return;
    }

    R.key = h("input.input.keyinput", { type: "text", value: W.key, placeholder: "书名关键词、网址，或留空做完整校验", "aria-label": "调试内容",
      oninput: () => (W.key = R.key.value), onkeydown: (event) => { if (event.key === "Enter") debug(false); } });
    R.debug = button("调试", { kind: "primary", ico: "play", onclick: () => debug(false) });
    R.step = button("单步", { kind: "soft", ico: "step", title: "走到选书、选章节时停下来让你挑", onclick: () => debug(true) });
    R.stop = button("停止", { kind: "danger", ico: "stop", onclick: stop });
    R.validate = button("校验此源", { kind: "soft", ico: "shield", title: RV.state.info.appRules || "按最新版 App 判定", onclick: validate });
    R.compare = button("前后对比", { kind: "soft", ico: "restore", title: "修复前后对比", onclick: compareRuns });
    const filter = h("input.input", { type: "search", placeholder: "搜索书源", "aria-label": "搜索书源", value: W.filter, oninput: () => { W.filter = filter.value; R.sources.parentNode.scrollTop = 0; renderSources(); } });
    R.sources = h("div.source-list");
    R.sourceCount = h("small");
    const sourceScroll = h("div.col-body", { onscroll: renderSources }, R.sources);

    R.editorHead = h("div.col-tools");
    const tabs = segmented([...Object.keys(RV.FIELD_SPEC), "JSON"].map((name) => ({ value: name, label: name })), W.tab, (value) => { W.tab = value; renderEditorBody(); R.editorBody.scrollTop = 0; }, { label: "字段分组", cls: "seg-tabs" });
    R.editorBody = h("div.col-body.fields");

    R.resultTabs = segmented(RESULT_TABS.map(([value, label]) => ({ value, label })), W.result, (value) => { W.result = value; renderResultBody(); }, { label: "结果", cls: "seg-tabs" });
    const help = iconButton("help", "规则写法小抄", () => { W.result = "help"; renderResults(); });
    R.resultBody = h("div.col-body.results", { "aria-live": "off" });
    R.status = h("p.wb-status", { role: "status", "aria-live": "polite" });
    R.listToggle = h("button.btn.btn-soft.list-toggle", { type: "button", "aria-expanded": "false", onclick: () => showList(!R.cols.classList.contains("show-list")) });

    set(R.root,
      h("header.wb-head",
        h("div.head-titles", h("h1", "工作台"), R.listToggle),
        h("div.head-actions", maker, importButton, button("导出改动", { kind: "soft", ico: "download", onclick: exportSources }))),
      h("div.wb-bar",
        h("div.wb-row", h("label.searchbox.grow", icon("send"), R.key), R.debug, R.step, R.stop, h("span.divider"), R.validate, R.compare),
        h("div.wb-row.chips", h("span.chips-label", "快速填入"),
          chip("校验关键字", () => setKey(display(nested(W.view, "ruleSearch.checkKeyWord")) || "我的")),
          chip("完整校验", () => setKey("")),
          chip("详情页", () => needDebug(W.lastDebug.bookUrl, "", "详情页")),
          chip("目录页", () => needDebug(W.lastDebug.tocUrl || W.lastDebug.bookUrl, "++", "目录")),
          chip("正文页", () => needDebug(W.lastDebug.chapterUrl, "--", "正文")),
          h("button.chip", { type: "button", "aria-haspopup": "true", onclick: (event) => exploreMenu(event.currentTarget) }, "发现", icon("chevronDown")))),
      (R.cols = h("div.wb-cols",
        h("section.col.col-sources", { "aria-label": "书源列表" }, h("div.col-head", h("label.searchbox", icon("search"), filter)), sourceScroll, h("div.col-foot", R.sourceCount,
          button("编辑分组", { kind: "quiet", small: true, onclick: () => RV.editGroups({ call, adopt: adoptLabels }) }))),
        h("section.col.col-editor", { "aria-label": "规则编辑" }, h("div.col-head", tabs, R.editorHead), R.editorBody),
        h("section.col.col-results", { "aria-label": "运行结果" }, h("div.col-head.is-inline", R.resultTabs, help), R.resultBody))),
      R.status);

    R.cols.addEventListener("keydown", (event) => { if (event.key === "Escape") showList(false); });
    renderListToggle();
    renderSources();
    renderEditorHead();
    renderEditorBody();
    renderResults();
    status(W.status, W.statusTone);
    requestAnimationFrame(renderSources);
  }

  async function openTarget(target) {
    if (!target) return;
    if (target.path && !W.loaded.includes(target.path)) {
      if (!(await loadPath(target.path, W.rows.size > 0, target.made))) return;
      if (target.opened) target.opened();
    }
    const norm = (url) => String(url || "").replace(/#.*$/, "").replace(/\/+$/, "").toLowerCase();
    const rows = Array.from(W.rows.values());
    const found = (target.url && rows.find((row) => norm(row.url) === norm(target.url))) || (target.name && rows.find((row) => row.name === target.name)) || (target.last && rows[rows.length - 1]);
    if (!found) { status("没有在文件里找到这条书源", "bad"); return; }
    select(found.sourceKey);
    renderSources();
    const box = R.sources.parentNode;
    box.scrollTop = Math.max(0, filtered().findIndex((row) => row.sourceKey === found.sourceKey) * SOURCE_ROW - SOURCE_ROW);
    renderSources();
  }

  RV.rpc.listeners.stderr.push((event) => {
    if (String(event.line || "").trim() && W.job) pushEvent({ kind: "log", stage: "", extra: true, state: 1, text: String(event.line) });
  });
  RV.rpc.listeners.exit.push((event) => {
    if (W.job) finishJob();
    W.needsResync = W.loaded.length > 0;
    status(`后台进程已退出（${event.code}）。下一步操作时会重新启动。`, "bad");
  });

  window.addEventListener("resize", () => { if (RV.state.page && RV.state.page.id === "workbench") renderSources(); });

  RV.workbench = { state: W, debug, select, stop, testField, showResult(name) { W.result = name; renderResults(); }, loadPath, openTarget, send, call };

  RV.registerPage({
    id: "workbench", title: "工作台", icon: "wrench",
    mount(node) { R.root = node; },
    enter(target) {
      renderShell();
      openTarget(target);
    },
    leave: closePopover,
  });
})();
