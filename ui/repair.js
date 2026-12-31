"use strict";

/* 修复书源: the confirm card, and the page that shows a repair while it runs and afterwards.  What can be done
 * to a source, and the wording of any further step, comes from the Python side. */
(function () {
  const RV = window.RV;
  const { h, set, icon, button, toast, formatNumber } = RV;

  const SECTIONS = [
    ["fixed", "已修好", "checkCircle", "ok"],
    ["partial", "部分可用", "alert", "warn"],
    ["wait", "等你验证", "lock", "warn"],
    ["failed", "没修好", "xCircle", "bad"],
    ["skipped", "不处理", "dot", "skip"],
    ["pending", "还没处理", "clock", "skip"],
  ];
  const AREAS = {
    searchUrl: "搜索地址", exploreUrl: "发现地址", ruleSearch: "搜索规则", ruleExplore: "发现规则",
    ruleBookInfo: "详情规则", ruleToc: "目录规则", ruleContent: "正文规则", header: "请求头", loginCheckJs: "验证处理",
    loginUrl: "登录地址", bookSourceUrl: "书源地址", bookSourceComment: "备注",
  };

  let root = null;
  let back = "verify";
  const S = { dir: "", view: null, current: "", step: "", verify: null, askedOpen: false, open: new Set() };

  const keyed = (key, node) => { node.dataset.key = key; return node; };
  const changed = (paths) => Array.from(new Set((paths || []).map((path) => AREAS[String(path).split(".")[0]] || "其他设置")));

  /* ---- the confirm card ------------------------------------------------------------------------------------ */
  async function ask(options, only) {
    const input = options.inputPath || (options.pickInput ? ((await options.pickInput()) || {}).path : "");
    if (!input) return;
    const plan = await RV.bridge.repair_plan(options.runDir, input, only || "");
    if (plan.error) { toast(plan.error, "bad"); return; }
    const chosen = new Set(plan.groups.map((group) => group.id));
    const previous = document.activeElement;
    const close = () => { layer.remove(); if (previous && previous.focus) previous.focus(); };
    const start = button("开始修复", {
      kind: "primary", ico: "restore",
      onclick: async () => {
        start.disabled = true;
        const answer = await RV.bridge.repair_start(options.runDir, input, Array.from(chosen), only || "");
        close();
        if (answer.error) { toast(answer.error, "bad"); return; }
        open(answer.dir);
      },
    });
    start.disabled = !chosen.size;
    const rows = plan.groups.map((group) => h("label.plan-row",
      h("input", {
        type: "checkbox", checked: true,
        onchange: (event) => {
          if (event.target.checked) chosen.add(group.id); else chosen.delete(group.id);
          start.disabled = !chosen.size;
        },
      }),
      h("span", h("strong", `${group.label}（${formatNumber(group.count)}）`), h("small", group.action))));
    const skipped = plan.skipped.map((group) => h("li", h("strong", `${group.label}（${formatNumber(group.count)}）`), " " + group.reason));
    const dialog = h("div.dialog.dialog-wide", { role: "dialog", "aria-modal": "true", "aria-label": "修复书源" },
      h("h2", `修复书源（${formatNumber(plan.total)}）`),
      h("div.plan-body",
        rows.length ? rows : h("p", "这些书源都没法自动处理。"),
        skipped.length ? [h("h3", "不处理"), h("ul.plan-skipped", skipped)] : null,
        h("p.muted", "开始后会访问这些书源的网站，随时可以停止。修好的会自动保存到原文件，并先备份；部分可用的要你勾选才写，格式不标准的文件不自动写。")),
      h("div.dialog-actions", button("取消", { kind: "soft", onclick: close }), start));
    const layer = h("div.overlay", { onkeydown: (event) => { if (event.key === "Escape") close(); } }, dialog);
    document.body.appendChild(layer);
    (dialog.querySelector("input") || start).focus();
  }

  /* ---- the page --------------------------------------------------------------------------------------------- */
  async function openInWorkbench() {
    const fresh = await act(RV.bridge.repair_view(S.dir)); // the file as it is now, or a plain word why not
    if (fresh.error) return;
    if (fresh.outputError) { toast(fresh.outputError, "bad"); return; }
    RV.go("workbench", { path: fresh.merged, name: fresh.inputName });
  }

  async function load() {
    const view = await RV.bridge.repair_view(S.dir);
    if (view.error) { toast(view.error, "bad"); return; }
    S.view = view;
    render();
  }

  function open(dir) {
    if (RV.state.page && RV.state.page.id !== "repair") back = RV.state.page.id;
    if (dir !== S.dir) Object.assign(S, { dir, view: null, current: "", step: "", verify: null, askedOpen: false, open: new Set() });
    RV.go("repair");
  }

  async function act(promise) {
    const answer = await promise;
    if (answer && answer.error) toast(answer.error, "bad");
    return answer;
  }

  function verifyCard() {
    const labels = S.view.labels;
    const card = S.verify;
    const openPage = () => act(RV.bridge.verify_open()).then((answer) => {
      if (!answer.error) { card.opened = true; render(); }
    });
    return h("section.panel.repair-verify", { role: "alert" },
      h("div.result-head", h("span.result-icon.tone-warn", icon("lock")), h("div", h("h2", labels.wait || "需要你处理"),
        h("p.muted", card.message))),
      h("p.muted.path", card.url),
      h("div.head-actions",
        card.opened
          ? [keyed("v-continue", button(labels.continue, { kind: "primary", onclick: () => act(RV.bridge.verify_continue()).then((answer) => {
              if (!answer.error) { S.verify = null; render(); }
            }) })), button("重新打开网页", { kind: "soft", onclick: openPage })]
          : button(labels.open, { kind: "primary", onclick: openPage }),
        button("停止", { kind: "quiet", onclick: stop })));
  }

  async function stop() {
    S.verify = null;
    await RV.bridge.repair_stop();
  }

  function row(item, running) {
    const view = S.view;
    const extra = [];
    if (item.checks.book) extra.push(["样书", item.checks.book]);
    if (item.checks.chapters) extra.push(["目录", formatNumber(item.checks.chapters) + " 章"]);
    if (item.checks.chars) extra.push(["正文字数", formatNumber(item.checks.chars)]);
    if (item.changes.length) extra.push(["改动", changed(item.changes).join("、")]);
    if (item.steps.length) extra.push(["做过", item.steps.join(" → ")]);
    const key = String(item.index);
    const details = h("details.repair-item", { open: S.open.has(key) },
      h("summary", { "data-key": "s" + key },
        h("strong", item.name), h("small", item.reason || item.label)),
      h("div.repair-more",
        h("p.muted.path", item.url),
        item.notes.length ? h("ul", item.notes.map((note) => h("li", note))) : null,
        extra.length ? h("dl.facts", extra.map(([k, v]) => h("div", h("dt", k), h("dd", v)))) : null));
    details.addEventListener("toggle", () => { if (details.open) S.open.add(key); else S.open.delete(key); });
    let control = null;
    if (item.status === "partial") {
      const box = h("input", {
        type: "checkbox", checked: item.selected, disabled: running, "data-key": "c" + key,
        onchange: async () => {
          const wanted = view.items.filter((other) => other.status === "partial" && (other.index === item.index ? box.checked : other.selected));
          const answer = await act(RV.bridge.repair_select(S.dir, wanted.map((other) => other.index)));
          if (!answer.error) S.view = answer;
          render();
        },
      });
      control = h("label.repair-pick", box, h("span", "替换原来的"));
    } else if (item.status === "wait" && view.labels.open) {
      control = keyed("w" + key, button(view.labels.open, {
        kind: "soft", small: true, disabled: running,
        title: running ? "其他书源处理完后可以开始" : "",
        onclick: async () => {
          S.askedOpen = true;
          const answer = await act(RV.bridge.repair_verify(S.dir, item.index));
          if (answer.error) S.askedOpen = false;
          else { S.view.running = true; S.current = item.name; render(); }
        },
      }));
    }
    return h("li.repair-row", details, control);
  }

  function writebackCard(view, running) {
    const state = view.writeback;
    if (!state) return null;
    const lines = [];
    if (state.old) lines.push(h("p.muted", "这是以前的修复记录，可以另存。"));
    state.files.forEach((file) => {
      lines.push(h("p", icon("checkCircle"), h("span", `已自动保存到 ${file.name}：${formatNumber(file.count)} 个`)));
      if (file.backup) lines.push(h("p.muted.path", `备份：${file.backup}`));
    });
    state.problems.forEach((problem) => lines.push(h("p.tone-warn", icon("alert"), h("span", `${problem.name}：${problem.reason}`))));
    if (state.edited.length) lines.push(h("p.tone-warn", icon("alert"),
      h("span", `这些书源你改过或删掉了，没有${state.restored || state.restoreIncomplete ? "还原" : "覆盖"}：${state.edited.join("、")}`)));
    if (state.restoreIncomplete) lines.push(h("p.tone-warn", icon("alert"),
      h("span", "恢复没有完成，原文件里可能还有本次写入的内容。处理后点「重试恢复」。")));
    else if (state.restored) lines.push(h("p", "本次写入的内容已恢复到修复前。要重新写入，点「重试保存」。"));
    if (state.dropped) lines.push(h("p.muted", "以后不再自动写回，需要时用另存为。"));
    const run = async (call) => {
      const answer = await act(call(S.dir));
      if (answer.error) await load(); // part of it may have been done: show what is true now
      else { S.view = answer; render(); }
    };
    const actions = running ? [] : [
      state.canRetry ? keyed("write", button("重试保存", { kind: "soft", onclick: () => run(RV.bridge.repair_write) })) : null,
      state.canRestore || state.restoreIncomplete ? keyed("restore", button(state.restoreIncomplete ? "重试恢复" : "恢复修复前的文件",
        { kind: "soft", onclick: () => run(RV.bridge.repair_restore) })) : null,
      state.canGiveUp ? keyed("forget", button("不再恢复", { kind: "quiet", onclick: () => run(RV.bridge.repair_forget) })) : null,
    ].filter(Boolean);
    if (!lines.length && !actions.length) return null;
    return h("section.panel.repair-written", { "aria-label": "保存到原文件", role: "status" },
      lines, actions.length ? h("div.head-actions", actions) : null);
  }

  function render() {
    if (!root) return;
    const view = S.view;
    const focused = document.activeElement && root.contains(document.activeElement) ? document.activeElement.dataset.key : "";
    if (!view) { set(root, h("div.loading", "正在读取…")); return; }
    const running = view.running;
    const counts = view.counts;
    const done = view.total - counts.pending;
    const pending = counts.pending;
    set(root, h("div.repair",
      h("header.page-head",
        h("button.back", { type: "button", onclick: () => RV.go(back) }, icon("chevronLeft"), h("span", "返回")),
        h("div.page-titles", h("h1", "修复书源"), h("p.sub", `${view.inputName} · 共 ${formatNumber(view.total)} 个`)),
        h("div.head-actions",
          running ? keyed("stop", button("停止", { kind: "soft", ico: "stop", onclick: stop }))
            : pending ? button(`继续修复（还剩 ${formatNumber(pending)}）`, {
              kind: "primary", ico: "restore",
              onclick: async () => { const answer = await act(RV.bridge.repair_resume(S.dir)); if (!answer.error) { S.view.running = true; render(); } },
            }) : null)),
      h("section.panel", { "aria-label": "进度" },
        h("p.repair-progress", { role: "status", "aria-live": "polite" },
          running ? h("span.spinner") : null,
          h("span", running ? `已处理 ${done} / ${view.total} · ${S.current}${S.step ? "：" + S.step : ""}` : `已处理 ${done} / ${view.total}`)),
        h("ul.repair-counts", SECTIONS.map(([status, label, ico, tone]) => h("li.tone-" + tone, icon(ico), h("span", label), h("strong", formatNumber(counts[status]))))),
        view.notes.map((note) => h("p.muted", note))),
      writebackCard(view, running),
      S.verify ? verifyCard() : null,
      SECTIONS.map(([status, label, ico, tone]) => {
        const items = view.items.filter((item) => item.status === status);
        return items.length ? h("section.panel.repair-section", { "aria-label": label },
          h("h2", h("span.tone-" + tone, icon(ico)), h("span", `${label}（${formatNumber(items.length)}）`)),
          status === "partial" ? h("p.muted", "默认不替换原来的书源。确认可以接受缺少的部分后再勾选。") : null,
          h("ul.repair-list", items.map((item) => row(item, running)))) : null;
      }),
      h("div.repair-foot",
        button("另存为修好的书源", { kind: "soft", onclick: () => save("repaired") }),
        button("另存为合并后的全部书源", { kind: "soft", onclick: () => save("merged") }),
        button("在工作台打开", { kind: "soft", ico: "wrench", onclick: openInWorkbench }),
        button("打开文件夹", { kind: "soft", ico: "folder", onclick: () => act(RV.bridge.open_folder(view.dir)) }))));
    if (focused) { const node = root.querySelector(`[data-key="${focused}"]`); if (node) node.focus({ preventScroll: true }); }
  }

  async function save(which) {
    const answer = await RV.bridge.repair_save(S.dir, which);
    if (answer && answer.error) toast(answer.error, "bad");
    else if (answer) toast("已保存", "ok");
  }

  function onEvent(event) {
    if (event.dir && S.dir && event.dir !== S.dir) return;
    if (!S.view) return;
    if (event.type === "event") {
      const data = event.event;
      if (data.kind === "make.verify") {
        S.verify = { message: data.message, url: data.url, opened: false };
        render();
        // the user asked for the window by picking this source; a later wall waits for another click
        if (S.askedOpen) {
          S.askedOpen = false;
          act(RV.bridge.verify_open()).then((answer) => { if (!answer.error && S.verify) { S.verify.opened = true; render(); } });
        }
        return;
      }
      if (data.kind !== "repair.update") return;
      S.current = data.current;
      S.step = data.step;
      S.view.running = true;
      S.view.counts = data.counts;
      S.view.writeback = data.writeback;
      S.view.items = S.view.items.map((item) => (item.index === data.item.index && item.name === data.item.name ? data.item : item));
      render();
      return;
    }
    S.view.running = false;
    S.verify = null;
    S.askedOpen = false;
    if (event.type === "exit") toast("后台进程意外退出，已完成的部分保留着，可以继续", "bad");
    else if (event.status === "error") toast(event.message || "修复出错了，已完成的部分保留着", "bad");
    load();
  }

  RV.repair = { ask, open, onEvent, state: S };

  RV.registerPage({
    id: "repair", title: "修复书源", icon: "restore", hidden: true, navId: "verify",
    mount(node) { root = node; },
    enter() { render(); load(); },
  });
})();
