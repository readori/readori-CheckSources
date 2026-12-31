"use strict";

/* 历史报告: the run_* folders under the output folder.  Read only. */
(function () {
  const RV = window.RV;
  const { h, set, icon, button, toast, formatNumber } = RV;

  let root = null;
  let view = null;
  let opened = null;  // the report being read, so that coming back shows it again
  const states = new Map();

  function outputDir() {
    return RV.state.settings.outputDir || RV.state.info.outputDir;
  }

  function dispose() {
    if (view) { view.destroy(); view = null; }
  }

  function when(entry) {
    const match = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(entry.startedAt || "");
    if (!match) return { day: entry.name, time: "", full: "" };
    const day = `${Number(match[2])} 月 ${Number(match[3])} 日`;
    const clock = `${match[4]}:${match[5]}`;
    return { day, time: `${match[1]} 年 · ${clock}`, full: `${match[1]} 年 ${day} ${clock}` };
  }

  async function list() {
    dispose();
    opened = null;
    set(root, h("div.history",
      h("header.page-head", h("div.page-titles", h("h1", "历史报告"), h("p.sub.path", { title: outputDir() }, outputDir())),
        h("div.head-actions", button("刷新", { kind: "soft", ico: "restore", onclick: list }))),
      h("div.loading", "正在读取…")));
    const runs = await RV.bridge.history_list(outputDir());
    const box = root.querySelector(".loading");
    if (!box) return;
    if (runs.error || !runs.length) {
      box.className = "empty empty-big";
      set(box, icon("clock"), h("h2", runs.error ? "读不到历史记录" : "还没有历史报告"), h("p", runs.error || "验证过一次之后，结果会出现在这里。"),
        button("去验证", { kind: "primary", onclick: () => RV.go("verify") }));
      return;
    }
    box.className = "runs";
    set(box, runs.map((entry, index) => {
      const stamp = when(entry);
      const fill = h("span.run-fill");
      fill.style.transform = `scaleX(${entry.total ? entry.passed / entry.total : 0})`;
      const node = h("button.run", { type: "button", disabled: !entry.complete, onclick: () => open(entry) },
        h("span.run-when", h("strong", stamp.day), h("small", stamp.time)),
        h("span.run-name", h("strong", entry.inputName || entry.name), h("small", entry.kind === "repair"
          ? (entry.pending ? `修复记录 · 还剩 ${formatNumber(entry.pending)} 个` : "修复记录")
          : entry.complete ? "已完成" : "没有完成，没有结果报告")),
        entry.complete ? h("span.run-score", h("span", h("strong", formatNumber(entry.passed)), " / " + formatNumber(entry.total) + (entry.kind === "repair" ? " 修好" : " 通过") + (entry.readable ? `，另有 ${formatNumber(entry.readable)} 个可以阅读` : "")), h("span.run-track", fill)) : h("span.run-score"),
        entry.complete ? icon("chevronRight") : h("span.icon-space"));
      node.style.setProperty("--i", Math.min(index, 8));
      return node;
    }));
  }

  async function open(entry) {
    if (entry.kind === "repair") { RV.repair.open(entry.runDir); return; }
    const answer = await RV.bridge.report_load(entry.runDir);
    if (RV.state.page && RV.state.page.id !== "history") return;  // the user went elsewhere while it was read
    if (answer.error) { toast(answer.error, "bad"); if (opened) list(); return; }
    const summary = answer.report.summary || {};
    const input = answer.input || "";  // the file or folder the run was started with
    const many = (summary.inputFiles || []).length > 1;
    const pickAgain = async () => {
      toast("原来选的书源位置找不到了，请重新选一次" + (many ? "文件夹" : "文件"));
      const found = await RV.bridge.pick_input(many ? "folder" : "file");
      if (found && found.error) { toast(found.error, "bad"); return null; }
      return found;
    };
    if (!states.has(entry.runDir)) states.set(entry.runDir, {});
    opened = entry;
    const stamp = when(entry);
    dispose();
    view = RV.reportView({
      report: answer.report,
      runDir: entry.runDir,
      inputPath: input,
      pickInput: pickAgain,
      state: states.get(entry.runDir),
      title: entry.inputName || entry.name,
      meta: [stamp.full, `共 ${formatNumber(summary.uniqueSourceGroups)} 个`].filter(Boolean).join(" · "),
      leading: h("button.back", { type: "button", onclick: list }, icon("chevronLeft"), h("span", "历史报告")),
      actions: [
        button("打开文件夹", { kind: "soft", ico: "folder", onclick: () => RV.openFolder(entry.runDir) }),
        button("再验证一次", {
          kind: "primary", ico: "restore",
          onclick: async () => {
            let found = input ? await RV.bridge.inspect_input(input) : null;
            if (!found || found.error) found = await pickAgain();
            if (!found) return;
            RV.go("verify");
            RV.verify.choose(found);
          },
        }),
      ],
    });
    set(root, view.node);
    RV.main().scrollTop = 0;
    view.render();
  }

  RV.registerPage({
    id: "history", title: "历史报告", icon: "clock",
    mount(node) { root = node; },
    enter() { if (opened) open(opened); else list(); },
    leave: dispose,
  });
  RV.history = { openFirst: async () => { const runs = await RV.bridge.history_list(outputDir()); if (runs[0]) await open(runs[0]); } };
})();
