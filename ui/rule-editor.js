"use strict";

/* What a rule box offers while typing, and the remarks under it.  Shared by 工作台 and 「规则生成」.
 * The forms and the checks come from Python (validator/rule_assist.py); this file only decides which fit at the caret. */
(function () {
  const RV = window.RV;
  const { h, set, icon } = RV;
  const SHOWN = 8;
  let table = null;  // {entries, kinds, required}
  let asking = null;

  function load() {
    if (table) return Promise.resolve(table);
    asking = asking || RV.rpc.call("rule_syntax", {}).then((value) => (table = value && value.entries ? value : null), () => null).finally(() => (asking = null));
    return asking;
  }

  const INDEXED = /(?:^|@|\|\||&&|%%|\n|-)(?:class|tag|id)\.[^@.!\[\]\s]+$/;
  const SCRIPT = /@js:|<js>(?![\s\S]*<\/js>)/i;

  /* Entries that fit in front of the caret, each with how many typed characters it replaces.  `asked`: the user wants
   * the list although nothing was typed. */
  function matches(before, kind, asked) {
    if (!table || !kind || SCRIPT.test(before)) return [];
    const part = before.split(/\|\||&&|%%|\n/).pop();
    const fits = (entry, head) => {
      if (entry.where === "any") return true;
      if (entry.where === "start") return !head.trim();
      if (entry.where === "index") return INDEXED.test(head);
      return !!head.trim() && !/[@|&%#.]$/.test(head);
    };
    const found = [];
    table.entries.forEach((entry) => {
      if (!entry.kinds.includes(kind)) return;
      let best = asked && fits(entry, part) && !/[@|&%#.{<]$/.test(before) ? 0 : -1;
      [entry.insert, entry.insert.replace(/^[^\w\u4e00-\u9fff]+/, "")].forEach((form) => {
        for (let size = Math.min(form.length, part.length); size > Math.max(best, 0); size -= 1) {
          if (part.slice(-size).toLowerCase() !== form.slice(0, size).toLowerCase()) continue;
          if (size === entry.insert.length) return;  // already there
          if (fits(entry, part.slice(0, part.length - size))) { best = size; return; }
        }
      });
      if (best >= 0) found.push({ entry, typed: best });
    });
    const longest = Math.max(0, ...found.map((one) => one.typed));  // "@h" means @href, not every form that starts with h
    return found.filter((one) => one.typed === longest).slice(0, 20);
  }

  let open = null;  // {control, box, items, at}

  function close() {
    if (!open) return;
    open.box.remove();
    open.control.removeAttribute("aria-activedescendant");
    open.control.removeAttribute("aria-controls");
    open = null;
  }

  function mark(at) {
    open.at = (at + open.items.length) % open.items.length;
    Array.from(open.box.querySelectorAll(".assist-item")).forEach((node, index) => {
      node.setAttribute("aria-selected", index === open.at ? "true" : "false");
      if (index === open.at) node.scrollIntoView({ block: "nearest" });
    });
    open.control.setAttribute("aria-activedescendant", "assist-" + open.at);
    const { entry } = open.items[open.at];
    set(open.box.querySelector(".assist-more"), h("p", entry.text), h("p", "例：", h("code", entry.example.replace(/\n/g, " ↵ "))));
  }

  function take(at) {
    const { control, items } = open;
    const { entry, typed } = items[at];
    const caret = control.selectionStart;
    close();
    control.focus();
    control.setSelectionRange(caret - typed, caret);
    // keeps the control's own undo (Ctrl+Z) working; it also sends the input event
    if (!document.execCommand("insertText", false, entry.insert)) {
      control.setRangeText(entry.insert, caret - typed, caret, "end");
      control.dispatchEvent(new Event("input", { bubbles: true }));
    }
    close();
    const end = caret - typed + entry.insert.length - (entry.back || 0);
    control.setSelectionRange(end, end);
  }

  function show(control, kind, asked) {
    const caret = control.selectionStart;
    const items = caret === control.selectionEnd ? matches(control.value.slice(0, caret), kind, asked) : [];
    close();
    if (!items.length || document.activeElement !== control) return;
    const list = h("div.assist-list", { id: "assist-list", role: "listbox", "aria-label": "可以这样写" }, items.map(({ entry }, index) =>
      h("div.assist-item", { id: "assist-" + index, role: "option", onpointermove: () => { if (open && open.at !== index) mark(index); } }, h("code", entry.label), h("span", entry.text))));
    const box = h("div.assist", { onpointerdown: (event) => {
      event.preventDefault();  // the caret stays where it is
      const node = event.target.closest(".assist-item");
      if (node) take(Number(node.id.slice(7)));
    } }, list, h("div.assist-more", { "aria-live": "polite" }));
    document.body.appendChild(box);
    const at = control.getBoundingClientRect();
    box.style.width = Math.min(Math.max(at.width, 320), window.innerWidth - 24) + "px";
    list.style.maxHeight = SHOWN * 30 + "px";
    open = { control, box, items, at: 0, top: at.top };
    mark(0);
    const size = box.getBoundingClientRect();
    box.style.left = Math.max(12, Math.min(at.left, window.innerWidth - size.width - 12)) + "px";
    box.style.top = Math.max(8, at.bottom + 4 + size.height < window.innerHeight ? at.bottom + 4 : at.top - size.height - 4) + "px";
    control.setAttribute("aria-controls", "assist-list");
  }

  document.addEventListener("pointerdown", (event) => { if (open && !open.box.contains(event.target) && event.target !== open.control) close(); }, true);
  document.addEventListener("scroll", (event) => {
    if (open && !open.box.contains(event.target) && Math.abs(open.control.getBoundingClientRect().top - open.top) > 4) close();
  }, true);
  window.addEventListener("resize", close);

  /* Suggestions for one text control.  It stays an ordinary control: its own events are what the page listens to. */
  function assist(control, path) {
    control.setAttribute("aria-autocomplete", "list");
    const kind = () => (table && table.kinds[path]) || "";
    let composing = false;
    load();
    control.addEventListener("compositionstart", () => { composing = true; close(); });
    control.addEventListener("compositionend", () => { composing = false; });
    control.addEventListener("input", (event) => {
      if (composing || event.isComposing) return;
      if (/^delete/.test(event.inputType || "")) close();
      else if (!table) load().then(() => { if (document.activeElement === control) show(control, kind(), false); });
      else show(control, kind(), false);
    });
    control.addEventListener("blur", () => { if (open && open.control === control) close(); });
    control.addEventListener("click", () => { if (open && open.control === control) close(); });
    control.addEventListener("keydown", (event) => {
      if (composing || event.isComposing || event.keyCode === 229) return;
      const mine = open && open.control === control;
      const ask = (event.ctrlKey && event.code === "Space") || (event.key === "ArrowDown" && (event.altKey || !control.value));
      if (!mine) {
        if (!ask) return;
        event.preventDefault();
        load().then(() => show(control, kind(), true));
        return;
      }
      if (event.key === "ArrowDown") mark(open.at + 1);
      else if (event.key === "ArrowUp") mark(open.at - 1);
      else if ((event.key === "Enter" && !event.shiftKey) || (event.key === "Tab" && !event.shiftKey)) take(open.at);
      else if (event.key === "Escape") { event.stopPropagation(); close(); }
      else { if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) close(); return; }
      event.preventDefault();
    });
    return control;
  }

  /* The remarks of rule_assist.check / check_result.  `apply(rule)` takes over a suggested correction. */
  function issues(box, list, apply) {
    const text = JSON.stringify(list || []);
    if (box.dataset.shown === text) return box;
    box.dataset.shown = text;
    return set(box, (list || []).map((issue) => h("p.rule-issue.tone-" + (issue.level === "bad" ? "bad" : "warn"), icon("alert"),
      h("span", issue.text),
      issue.fix && apply ? h("button.linklike", { type: "button", title: issue.fix.rule, onclick: () => apply(issue.fix.rule) }, issue.fix.label || "改过来") : null)));
  }

  /* A rule box with both, checked while typing without a page.  Returns the element for the remarks. */
  function attach(control, path, apply) {
    const box = h("div.rule-issues", { id: control.id + "-issues", role: "status" });
    let timer = 0;
    let asked = 0;
    const check = () => {
      const mine = (asked += 1);
      const rule = control.value;
      if (!rule.trim()) { issues(box, [], apply); return; }
      RV.rpc.send("rule_check", { field: path, rule }, { reply: (message) => {
        if (mine === asked && message.result) issues(box, message.result.issues, apply);
      } });
    };
    assist(control, path);
    control.setAttribute("aria-describedby", box.id);
    control.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(check, 300); });
    box.check = check;
    if (control.value.trim()) load().then((known) => { if (known && known.kinds[path]) check(); });
    return box;
  }

  RV.ruleEditor = { load, assist, issues, attach, close, matches, kind: (path) => (table && table.kinds[path]) || "", required: () => (table && table.required) || [] };
})();
