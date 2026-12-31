"use strict";

/* 「规则生成」, second half (optional like maker.js): the made rules as editable fields, and the form for pasted pages.
 * Previews and candidates are computed by Python on the pages already read; only the jobs the host starts go to the site. */
(function () {
  const RV = window.RV;
  if (!RV || !RV.ruleEditor) return;
  const { h, set, icon, button, iconButton, segmented, toggle, hint, titled, toast, popover, closePopover } = RV;

  const TABS = [["搜索", "search"], ["发现", "explore"], ["详情", "info"], ["目录", "toc"], ["正文", "content"], ["基本", ""]];
  const STAGE_NAMES = { search: "搜索结果", explore: "分类 / 书籍列表", info: "详情", toc: "目录", content: "正文" };
  const BASIC = ["bookSourceUrl", "bookSourceName", "bookSourceGroup", "bookSourceType", "header", "loginUrl", "loginCheckJs"];
  const ANSWER_LIMIT = 20000;  // a rule that takes longer than this is stuck (a regular expression that never ends)

  const nested = (obj, path) => path.split(".").reduce((at, part) => (at && typeof at === "object" ? at[part] : undefined), obj);
  const clone = (value) => JSON.parse(JSON.stringify(value));
  const show = (value) => (value === undefined || value === null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value));
  const tabOf = (path) => (TABS.find(([name]) => RV.FIELD_SPEC[name].some((spec) => spec[0] === path)) || ["基本"])[0];
  const labelOf = (path) => (Object.values(RV.FIELD_SPEC).flat().find((spec) => spec[0] === path) || [path, path])[1];

  function put(source, path, value) {
    const parts = path.split(".");
    const last = parts.pop();
    const at = parts.reduce((node, part) => (node[part] && typeof node[part] === "object" ? node[part] : (node[part] = {})), source);
    if (value === "" && !(last in at)) return;
    at[last] = value;
  }

  /* ---- editor --------------------------------------------------------------------------------------------------- */
  /* host: {run(method, params, title) -> Promise<done | null>, busy() -> bool, refresh(), paste(stage), requests() -> number} */
  RV.makerEditor = function makerEditor(host) {
    const node = h("section.panel.rule-edit", { "aria-label": "修改规则" });
    const R = {};
    let E = null;
    let timer = 0;

    const text = () => JSON.stringify(E.source);

    function open(done) {
      clearTimeout(timer);
      E = !done || !done.draft ? null : {
        source: clone(done.draft), auto: clone(done.draft), undo: [], redo: [], last: null, looks: {}, pages: done.pages || {}, tab: "搜索",
        more: new Set(), touched: false, checked: null, asking: null, again: false, blockers: [],
      };
      if (E && ["pass", "partial"].includes(done.status)) E.checked = { text: text(), status: done.status, message: done.message };
      if (E) E.tab = (TABS.find(([, stage]) => stage && E.pages[stage]) || TABS[0])[0];
      if (E) E.saved = text();
      noteUnsaved();
      render();
    }

    /* A generated source can be made again, changes to it cannot. */
    const unsaved = () => !!E && (text() !== E.saved || typing());
    const noteUnsaved = () => RV.unsaved("maker", unsaved());

    /* Text in a number field that is no number (yet), so the source does not have it. */
    const typing = () => !!R.fields && Array.from(R.fields.querySelectorAll(".rule-field input.input")).some((control) => control.value.trim() !== show(nested(E.source, control.closest(".rule-field").dataset.path)));

    /* The text ``finished()`` handed out went into the clipboard or a file. */
    function saved() {
      if (E) E.saved = E.out;
      noteUnsaved();
    }

    /* ---- changes ---- */
    function change(path, value, together) {
      const now = Date.now();
      if (!(together && E.last && E.last.path === path && now - E.last.at < 1500)) {
        E.undo.push(clone(E.source));
        if (E.undo.length > 200) E.undo.shift();
      }
      E.last = together ? { path, at: now } : null;
      E.redo = [];
      put(E.source, path, value);
      changed();
    }

    function step(from, to) {
      if (!from.length) return;
      to.push(clone(E.source));
      E.source = from.pop();
      E.last = null;
      changed();
      fill();
    }

    function changed() {
      E.touched = true;
      E.blockers = [];
      noteUnsaved();
      head();
      marks();
      host.refresh();
      clearTimeout(timer);
      timer = setTimeout(preview, 250);
    }

    /* A new value that did not come from typing: a candidate, a correction, the original. */
    function replace(path, value) {
      change(path, value, false);
      fill();
    }

    /* ---- previews ---- */
    async function preview() {
      if (!E || !node.isConnected) return;
      if (E.asking || host.busy()) { E.again = true; return; }
      const mine = E;
      const known = await RV.ruleEditor.load();
      if (E !== mine || E.asking || host.busy()) return;
      const fields = shownPaths().filter((path) => known && known.kinds[path]);
      if (!fields.length) return;
      const asked = (E.asking = { text: text() });
      const tooLong = async () => {
        if (!E || E.asking !== asked) return;
        if (RV.workbench.state.job || host.busy()) {  // the same process does that work: it is not killed for a preview
          E.stuck = "wait";
          head();
          stuck = setTimeout(tooLong, 1000);
          return;
        }
        E.asking = null;
        E.stuck = "cut";
        RV.workbench.state.needsResync = RV.workbench.state.loaded.length > 0;
        await RV.rpc.restart();  // tells every page, this one included: the pages read so far are gone
        preview();
      };
      let stuck = setTimeout(tooLong, ANSWER_LIMIT);
      const answer = await RV.rpc.call("make_preview", { source: E.source, fields, usedRequests: host.requests() }).catch((error) => ({ error: error.message }));
      clearTimeout(stuck);
      if (E !== mine || E.asking !== asked) return;
      E.asking = null;
      if (answer.fields && asked.text === text()) {
        E.stuck = false;
        Object.assign(E.looks, answer.fields);
        looks();
      } else if (!answer.fields) RV.toast("预览没有算出来：" + answer.error, "bad");
      if (E.again || asked.text !== text()) { E.again = false; preview(); }
    }

    const issuesAt = (path) => {
      const blocker = E.blockers.find((entry) => entry.field === path);
      const issues = ((E.looks[path] || {}).issues || []).slice();
      return blocker && !issues.some((issue) => issue.level === "bad") ? issues.concat({ level: "bad", text: blocker.text }) : issues;
    };

    function looks() {
      if (!R.fields) return;
      R.fields.querySelectorAll(".rule-field").forEach((field) => {
        const path = field.dataset.path;
        const look = E.looks[path];
        const box = field.querySelector(".rule-values");
        const values = (look && look.values) || [];
        if (box) {
          set(box, values.map((value) => h("li", value)),
            look && look.count > values.length ? h("li.muted", `共 ${RV.formatNumber(look.count)} ${look.unit}`) : null,
            look && look.note ? h("li.muted", look.note) : null);
          box.hidden = !box.childNodes.length;
        }
        RV.ruleEditor.issues(field.querySelector(".rule-issues"), issuesAt(path), (rule) => replace(path, rule));
      });
      head();  // the marks on the tabs say what the looks say
    }

    /* ---- candidates ---- */
    async function candidates(path, anchor) {
      const mine = E;
      const answer = await RV.busy(anchor, () => RV.rpc.call("make_candidates", { source: E.source, field: path, usedRequests: host.requests() }).catch((error) => ({ candidates: [], note: "没能列出来：" + error.message })));
      if (E !== mine || !anchor.isConnected) return;
      const list = answer.candidates || [];
      anchor.focus({ preventScroll: true });  // the keyboard goes on inside the list
      popover(anchor, h("div.menu", { "aria-label": labelOf(path) + "的其它写法" },
        answer.note ? h("p.cand-note", answer.note) : null,
        list.map((one) => h("button.menu-item.cand", { type: "button", disabled: one.current, onclick: () => { closePopover(); replace(path, one.rule); focus(path); } },
          h("span.cand-head", h("code", one.rule), h("span.tag" + (one.confidence === "高" ? ".tone-ok" : ""), one.current ? "正在用" : "把握" + one.confidence)),
          h("small", one.basis),
          h("span.cand-values", one.values.join(" / ") + (one.count > one.values.length ? `（共 ${one.count} ${one.unit}）` : ""))))), "popover-menu.cand-pop");
    }

    /* ---- fields ---- */
    const specs = () => RV.FIELD_SPEC[E.tab].filter((spec) => E.tab !== "基本" || BASIC.includes(spec[0]));
    const required = (path) => RV.ruleEditor.required().includes(path) || (path === "searchUrl" && !E.source.exploreUrl);
    const shownFirst = (path) => !!show(nested(E.source, path)) || !!show(nested(E.auto, path)) || required(path);
    const shownPaths = () => (R.fields ? Array.from(R.fields.querySelectorAll(".rule-field"), (field) => field.dataset.path) : []);
    const idOf = (path) => "m-" + path.replace(/\./g, "-");

    function field(spec) {
      const [path, label, kind, tip, canTest] = spec;
      const value = nested(E.source, path);
      if (kind === "bool") {
        const control = toggle(label, !!value, (on) => change(path, on));
        return h("div.field.field-bool", control, hint(tip, label));
      }
      const content = show(value);
      const id = idOf(path);
      const control = kind === "int" ? h("input.input.mono", { id, type: "text", inputmode: "numeric", value: content })
        : h("textarea.input.mono", { id, spellcheck: "false", rows: String(Math.min(6, Math.max(1, content.split("\n").length, Math.ceil(content.length / 90)))) });
      control.value = content;
      control.setAttribute("aria-describedby", id + "-issues");
      if (kind !== "int") RV.ruleEditor.assist(control, path);
      control.addEventListener("input", () => {
        if (kind === "int") { if (/^\d+$/.test(control.value.trim())) change(path, parseInt(control.value, 10), true); else noteUnsaved(); return; }
        change(path, control.value, true);
      });
      return h("div.field.rule-field", { "data-path": path },
        h("div.field-head", h("label", { for: id }, label), required(path) ? h("span.field-need", "必填") : null, hint(tip, label), h("span.field-mark", "已改"),
          h("span.field-tools",
            canTest || path === "searchUrl" ? h("button.try", { type: "button", "aria-label": label + "：其它写法", onclick: (event) => candidates(path, event.currentTarget) }, icon("wand"), h("span", "候选")) : null,
            iconButton("restore", label + "：恢复自动生成的规则", () => { replace(path, nested(E.auto, path) === undefined ? "" : nested(E.auto, path)); focus(path); }, { cls: "field-back" }))),
        control,
        h("ul.rule-values", { "aria-label": label + "现在取到的内容", hidden: true }),
        h("div.rule-issues", { id: id + "-issues", role: "status" }));
    }

    function marks() {
      if (!R.fields) return;
      R.fields.querySelectorAll(".rule-field").forEach((item) => {
        const same = show(nested(E.source, item.dataset.path)) === show(nested(E.auto, item.dataset.path));
        item.classList.toggle("is-changed", !same);
        item.querySelector(".field-mark").hidden = same;
        item.querySelector(".field-back").hidden = same;
      });
    }

    /* The controls take the values of the source again (undo, candidate, …) without being drawn anew. */
    function fill() {
      if (!R.fields) return;
      R.fields.querySelectorAll(".rule-field").forEach((item) => {
        const control = item.querySelector(".input");
        const value = show(nested(E.source, item.dataset.path));
        if (control.value !== value) control.value = value;
      });
      noteUnsaved();
    }

    function focus(path) {
      if (!E) return;
      if (tabOf(path) !== E.tab) { E.tab = tabOf(path); render(); }
      if (!R.fields.querySelector(`[data-path="${path}"]`)) { E.more.add(E.tab); render(); }
      const control = document.getElementById(idOf(path));
      if (control) { control.focus(); control.scrollIntoView({ block: "center" }); }
    }

    /* ---- going to the site ---- */
    async function tryStage(stage, address) {
      const done = await host.run("make_try", { source: clone(E.source), stage, address }, `正在重新读取${STAGE_NAMES[stage]}页…`);
      if (!done || !E) return;
      if (done.pages) E.pages = done.pages;
      toast(done.message, done.ok ? "ok" : "bad");
      E.trouble = done.ok ? null : { stage, message: done.message, blocked: done.status === "blocked" };
      render();
    }

    async function verify() {
      const sent = clone(E.source);
      const done = await host.run("make_verify", { source: sent }, "正在重新验证…");
      if (!done || !E) return;
      if (done.pages) E.pages = done.pages;
      E.touched = true;
      if (done.blockers) { E.blockers = done.blockers; toast(done.message, "bad"); render(); focus(done.blockers[0].field || "bookSourceUrl"); return; }
      if (done.source) {  // what a site with a verification needs in the App was added
        [...BASIC, "loginCheckJs", "bookSourceComment"].forEach((path) => { if (show(done.source[path]) !== show(sent[path])) put(E.auto, path, done.source[path]); });
        if (JSON.stringify(sent) !== JSON.stringify(done.source)) { E.undo.push(clone(E.source)); E.redo = []; E.last = null; }
        E.source = clone(done.source);
        noteUnsaved();
      }
      if (done.status !== "cancelled") E.checked = { text: JSON.stringify(done.source || sent), status: done.status, message: done.message };
      toast(done.ok ? "验证通过" : done.message, done.ok ? "ok" : "bad");
      render();
      host.refresh();
    }

    /* The source as text for copying, saving or the workbench; null (and the field in view) while something is missing. */
    async function finished() {
      E.out = text();
      const answer = await RV.rpc.call("make_text", { source: E.source }).catch((error) => ({ error: error.message }));
      if (answer.error) { toast("没能写出书源：" + answer.error, "bad"); return null; }
      if (!answer.blockers.length) return answer.text;
      E.blockers = answer.blockers;
      const first = answer.blockers[0];
      toast((first.field ? labelOf(first.field) + "：" : "") + first.text + (answer.blockers.length > 1 ? `（共 ${answer.blockers.length} 处）` : ""), "bad");
      if (first.field) focus(first.field);
      looks();
      return null;
    }

    /* Rules that came from pages pasted into this run.  What the user changed or cleared stayed; ``auto`` is what the tool
     * would write now, so "恢复自动生成的规则" and 「候选」 know the new rules too. */
    function adopt(done) {
      const before = E.source;
      E.undo.push(clone(before));
      E.redo = [];
      E.source = clone(done.draft);
      E.auto = clone(done.auto || E.auto);
      E.pages = done.pages || E.pages;
      E.touched = true;
      E.trouble = null;
      noteUnsaved();
      const added = (done.pasted || []).find((page) => page.stage);
      if (added) E.tab = TABS.find(([, stage]) => stage === added.stage)[0];
      render();
    }

    function verdict() {
      if (!E || !E.touched) return null;
      if (!E.checked) return { tone: "warn", title: "规则还没有联网验证", message: "改好后点「联网验证」，会在网站上从头到尾走一遍。" };
      if (E.checked.text !== text()) return { tone: "warn", title: "规则已改，尚未重新验证", message: "点「重新验证」，会在网站上从头到尾再走一遍。" };
      return { pass: { tone: "ok", title: "验证通过", message: E.checked.message }, partial: { tone: "warn", title: "验证通过，但有要注意的地方", message: E.checked.message } }[E.checked.status]
        || { tone: "bad", title: "验证没有通过", message: E.checked.message };
    }

    const passed = () => !!E && !!E.checked && E.checked.text === text() && ["pass", "partial"].includes(E.checked.status);

    /* ---- drawing ---- */
    function head() {
      if (!R.head) return;
      R.undo.disabled = !E.undo.length;
      R.redo.disabled = !E.redo.length;
      R.stuck.hidden = !E.stuck;
      R.stuck.lastChild.textContent = E.stuck === "wait" ? "有一条规则一直算不完。同一个后台里还有任务在运行，等它结束或停止它，这条规则才会中断。"
        : "有一条规则一直算不完，已经中断，多半是替换里的正则太复杂。改掉它之后，点「重新试一次」读回网页。";
      const state = passed() ? ["已验证", "ok"] : E.checked ? [E.checked.text === text() ? "没有通过" : "已改，未验证", E.checked.text === text() ? "bad" : "warn"] : ["未联网验证", "warn"];
      R.state.textContent = state[0];
      R.state.className = "tag tone-" + state[1];
      R.verify.hidden = passed();
      R.verify.querySelector("span").textContent = E.checked ? "重新验证" : "联网验证";
      R.verify.disabled = host.busy();
      Array.from(R.tabs.querySelectorAll(".seg-item")).forEach((item) => {
        const wrong = RV.FIELD_SPEC[item.dataset.value].some(([path]) => E.blockers.some((entry) => entry.field === path) || ((E.looks[path] || {}).issues || []).some((issue) => issue.level === "bad"));
        item.classList.toggle("has-badge", wrong);
        item.title = wrong ? "有要改的地方" : "";
      });
    }

    function pageBar(stage) {
      const url = E.pages[stage];
      const address = ["info", "toc", "content"].includes(stage) ? h("input.input.mono", { type: "url", placeholder: "换一页试，可不填", "aria-label": `${STAGE_NAMES[stage]}页的地址（可不填）` }) : null;
      const again = button(url ? "重新试一次" : "读取这一页", { kind: "soft", small: true, ico: "restore", disabled: host.busy(), onclick: () => tryStage(stage, address ? address.value.trim() : "") });
      if (address) address.addEventListener("keydown", (event) => { if (event.key === "Enter" && !again.disabled) again.click(); });
      return h("div.rule-page",
        h("p" + (url ? ".muted" : ""), url ? h("span", "预览用的网页：", h("span.rule-url", url)) : "还没有这一步的网页，规则可以先写，预览要等读到网页。"),
        h("div.rule-page-tools", address, again,
          button("粘贴这一页的代码", { kind: "soft", small: true, ico: "copy", disabled: host.busy(), onclick: () => host.paste(stage) }),
          hint(["改规则时只用已经读到的网页来算，不会访问网站。", "「重新试一次」会按现在的规则去网站读一页，计入请求次数。"], "预览")),
        E.trouble && E.trouble.stage === stage ? h("p.rule-issue.tone-bad", icon("alert"), h("span", E.trouble.message)) : null);
    }

    /* Drawing anew replaces the control the keyboard is on: the one in its place takes over. */
    function holder() {
      const at = node.contains(document.activeElement) ? document.activeElement : null;
      if (!at) return "";
      return at.id ? "#" + at.id : at.classList.contains("seg-item") ? '.seg-item[aria-checked="true"]' : at.classList.contains("disclosure") ? ".disclosure" : "";
    }

    function render() {
      const held = holder();
      const caret = held[0] === "#" && typeof document.activeElement.selectionStart === "number" ? [document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;
      R.head = R.fields = null;
      node.hidden = !E;
      if (!E) { set(node); return; }
      const stage = TABS.find(([name]) => name === E.tab)[1];
      R.undo = iconButton("undo", "撤销", () => step(E.undo, E.redo));
      R.redo = iconButton("redo", "重做", () => step(E.redo, E.undo));
      R.state = h("span.tag");
      R.verify = button("重新验证", { kind: "primary", small: true, ico: "check", onclick: verify });
      R.tabs = segmented(TABS.map(([name]) => ({ value: name, label: name })), E.tab, (value) => { E.tab = value; render(); }, { label: "规则分类", cls: "seg-small" });
      R.stuck = h("p.rule-issue.tone-bad", { role: "alert" }, icon("alert"), h("span"));
      const all = specs();
      const first = all.filter((spec) => shownFirst(spec[0]) || spec[2] === "bool");
      const rest = all.filter((spec) => !first.includes(spec));
      const more = E.more.has(E.tab);
      R.fields = h("div.rule-fields", (more ? all : first).map(field));
      R.head = h("div.rule-head",
        h("div.rule-title", titled("h2", "修改规则", ["改动会马上用已经读到的网页算一遍，下面显示取到的内容。", "输入时会提示写法：上下键选，回车或 Tab 填入，Esc 关掉；没有内容时按向下键也能打开。", "点「候选」可以换成其它写法。"]), R.state,
          h("span.rule-tools", R.undo, R.redo, R.verify)),
        R.tabs);
      set(node, R.head, R.stuck, stage ? pageBar(stage) : null, R.fields,
        rest.length ? h("button.disclosure", { type: "button", "aria-expanded": more ? "true" : "false", onclick: () => { if (more) E.more.delete(E.tab); else E.more.add(E.tab); render(); } },
          icon("chevronRight"), h("span", more ? "收起没用到的字段" : `更多字段（${rest.length}）`)) : null);
      marks();
      noteUnsaved();
      looks();
      const to = held && node.querySelector(held);
      if (to) {
        to.focus({ preventScroll: true });
        if (caret) to.setSelectionRange(caret[0], caret[1]);
      }
      preview();
    }

    /* The process that held the pages is gone; the rules are still here. */
    function lost() {
      if (!E) return;
      E.asking = null;
      E.pages = {};
      E.looks = {};
      if (node.isConnected) render();
    }

    return { node, open, render, adopt, lost, verify, finished, saved, verdict, passed, preview, focus, unsaved, state: () => E };
  };

  /* ---- pasted pages ----------------------------------------------------------------------------------------------- */
  /* The text of a file with the encoding the page itself names. */
  async function readPage(file) {
    const bytes = await file.arrayBuffer();
    const start = new TextDecoder("latin1").decode(bytes.slice(0, 3000));
    const named = (start.match(/charset\s*=\s*["']?\s*([\w-]+)/i) || [])[1] || "utf-8";
    try { return new TextDecoder(named).decode(bytes); } catch (error) { return new TextDecoder("utf-8").decode(bytes); }
  }

  /* onSubmit({pages, searchUrl}).  The typed text stays in the form until it is used. */
  RV.pasteForm = function pasteForm({ onSubmit, busy, onClose }) {
    const list = h("div.paste-list");
    const search = h("input.input", { type: "url", placeholder: "https://…（里面要有你搜的词）", "aria-label": "搜索网址" });
    const searchRow = h("div.field.paste-search", h("div.field-head", h("label", "搜索网址"), hint("在网站上搜一个词，把结果页的网址贴进来，工具会把词换成 {{key}}。搜索结果页自己的网址里有这个词，或页面上有搜索框时可以不填。", "搜索网址")), search);
    const note = h("p.rule-issue.tone-bad", { role: "alert", hidden: true });
    const go = button("提取规则", { kind: "primary", ico: "wand", onclick: submit });
    const node = h("section.panel.paste", { "aria-label": "粘贴页面代码" },
      titled("h2", "粘贴页面代码", ["在浏览器里打开网页，按 F12，在「元素」里右键最上面的 <html>，选「复制」里的「复制元素」，贴到下面。内容不靠脚本加载的网页，用「查看源代码」全选复制也可以。",
        "搜索结果、分类、详情、目录、正文，有几张贴几张；同一种放两张可以帮忙认出下一页。", "只在本机处理，不访问网站，不保存粘贴的内容。"]),
      list, searchRow, note,
      h("div.result-actions", go, button("再加一页", { kind: "soft", ico: "plus", onclick: () => add().url.focus() }), onClose ? button("取消", { kind: "quiet", onclick: onClose }) : null));

    function add(stage = "", url = "") {
      const entry = {
        url: h("input.input", { type: "url", value: url, placeholder: "https://…", "aria-label": "页面网址" }),
        stage: h("select.input", { "aria-label": "这是哪种页面" }, [["", "自动判断"], ...Object.entries(STAGE_NAMES)].map(([value, name]) => h("option", { value }, name))),
        text: h("textarea.input.mono", { rows: "5", spellcheck: "false", placeholder: "把这一页的代码粘贴到这里，或拖入 .html / .txt 文件", "aria-label": "页面代码" }),
        said: h("p.muted.paste-said", { role: "status" }),
      };
      entry.stage.value = stage;
      const pick = h("input", { type: "file", accept: ".html,.htm,.txt,.json", hidden: true, onchange: () => { if (pick.files[0]) take(pick.files[0]); pick.value = ""; } });
      const take = async (file) => {
        entry.text.value = await readPage(file);
        entry.said.textContent = "已读入 " + file.name;
      };
      entry.node = h("div.paste-page",
        h("div.paste-head", entry.url, entry.stage, button("选文件", { kind: "soft", small: true, ico: "file", onclick: () => pick.click() }), pick,
          iconButton("x", "去掉这一页", () => { entry.node.remove(); entries.splice(entries.indexOf(entry), 1); if (!entries.length) add(); })),
        entry.text, entry.said);
      entry.node.addEventListener("dragover", (event) => { event.preventDefault(); entry.node.classList.add("is-over"); });
      entry.node.addEventListener("dragleave", () => entry.node.classList.remove("is-over"));
      entry.node.addEventListener("drop", (event) => {
        entry.node.classList.remove("is-over");
        const file = event.dataTransfer && event.dataTransfer.files[0];
        if (file) { event.preventDefault(); take(file); }
      });
      entries.push(entry);
      list.appendChild(entry.node);
      return entry;
    }

    function fail(message) {
      note.hidden = !message;
      set(note, icon("alert"), h("span", message || ""));
    }

    function submit() {
      if (busy()) return;
      const used = entries.filter((entry) => entry.text.value.trim() || entry.url.value.trim());
      if (!used.length) { fail("先粘贴至少一页"); entries[0].url.focus(); return; }
      const lacking = used.find((entry) => !entry.url.value.trim() || !entry.text.value.trim());
      if (lacking) {
        const noUrl = !lacking.url.value.trim();
        fail(noUrl ? "要填这一页的网址：相对链接和书源域名都靠它" : "还没有粘贴这一页的代码");
        (noUrl ? lacking.url : lacking.text).focus();
        return;
      }
      fail("");
      onSubmit({ pages: used.map((entry) => ({ url: entry.url.value.trim(), stage: entry.stage.value, text: entry.text.value })), searchUrl: search.value.trim() });
    }

    const entries = [];
    /* What the answer took each page for. */
    node.told = (pages) => entries.filter((entry) => entry.text.value.trim() || entry.url.value.trim()).forEach((entry, index) => {
      const page = (pages || [])[index];
      if (!page) return;
      if (page.stage && !page.note) entry.stage.value = page.stage;
      entry.said.textContent = page.note || (page.label ? "当作" + page.label + "页；不对就改一下再提取" : "");
      entry.said.classList.toggle("tone-bad", !!page.note);
    });
    node.fail = fail;
    node.add = add;
    node.entries = entries;
    node.ask = () => search.focus();
    return node;
  };
})();
