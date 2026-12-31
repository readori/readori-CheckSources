"use strict";

/* 验证: ready -> running -> done / stopped / failed, all on one page. */
(function () {
  const RV = window.RV;
  const { h, set, icon, button, segmented, hint, titled, toast, confirmBox, rolling, formatNumber, formatSize, formatDuration } = RV;

  const PROGRESS_RE = /Progress:\s*(\d+)\/(\d+),\s*passed=(\d+)/;
  const LOADED_RE = /Loaded\s+(\d+)\s+records.*?(\d+)\s+unique source URLs/;
  const STAGE_RE = /stage=([\w-]+)/;
  const SETTLED_RE = /Pipeline quick-scan: (\d+) settled/;
  const PIPE_RE = /Pipeline (quick-scan|full-validation): (\d+)\/(\d+) passed/;
  const STABILITY_RE = /=== stability re-test (\d+)\/(\d+): (\d+) sources/;
  /* [key, label, min, max, explanation] - the seven parameters of the classic window, same ranges. */
  const PARAMS = [
    ["workers", "并发数", 1, 64, "同时检查多少个书源。越大越快，但对网络和网站的压力也越大。"],
    ["rounds", "稳定复测轮次", 1, 5, "通过的书源总共要测几轮，用来排除时好时坏的网站。"],
    ["minPass", "最低通过轮次", 1, 5, "至少连续通过前几轮，才算可用。"],
    ["quickTimeout", "快速扫描超时（秒）", 0, 60, "先快速看一遍搜索。没来得及看完的，后面会再完整检查。0 表示不限时。"],
    ["sourceTimeout", "完整验证超时（秒）", -1, 600, "-1 表示和 App 一样：每个书源 20 秒，100 个以上时 15 秒，超时的再按 45 秒查一次。填别的数字，结论可能和 App 不同；0 表示不限时。"],
    ["idleTimeout", "无进度超时（秒）", 0, 3600, "整批这么久没有任何进展，剩下的按超时处理。"],
    ["limit", "仅验证前 N 个", 0, 1000000, "只想先试一小批时填。0 表示全部。"],
  ];

  const S = {
    phase: "ready",
    input: null,
    preset: "standard",
    options: null,
    outputDir: "",
    advancedOpen: false,
    logOpen: false,
    log: [],
    run: null,
    view: null,
    reportState: {},
  };

  let root = null;
  let live = null;
  let refs = {};

  function presets() {
    const workers = RV.state.info.defaultWorkers || 8;
    return {
      fast: { workers, rounds: 1, minPass: 1, quickTimeout: 5, sourceTimeout: -1, idleTimeout: 180, limit: 0 },
      standard: { workers, rounds: 1, minPass: 1, quickTimeout: 8, sourceTimeout: -1, idleTimeout: 180, limit: 0 },
      careful: { workers, rounds: 3, minPass: 3, quickTimeout: 10, sourceTimeout: -1, idleTimeout: 300, limit: 0 },
    };
  }

  const PRESET_TEXT = [
    "快速：快速扫描更短，结论标准不变。",
    "标准：推荐。每个书源测一轮。",
    "仔细：通过的再复测 2 轮，时间长得多。",
    "在高级设置里改过参数后，三项都不选中，按改过的参数验证。",
  ];
  const customText = () => (S.preset === "custom" ? "已改用高级设置里的参数" : "");  // a state, so it stays in view

  function load() {
    const saved = RV.state.settings;
    S.preset = saved.preset || "standard";
    S.options = Object.assign({}, presets()[S.preset] || presets().standard, S.preset === "custom" ? saved.options : null);
    S.options.includeReadable = saved.options && saved.options.includeReadable === 0 ? 0 : 1;
    S.logOpen = saved.logOpen === true;
    S.outputDir = saved.outputDir || RV.state.info.outputDir;
  }

  function save() {
    RV.saveSettings({ preset: S.preset, options: Object.assign({}, S.options), outputDir: S.outputDir });
  }

  /* ---- ready ---------------------------------------------------------------------------------------------- */
  function inputMeta(input) {
    const parts = [];
    if (input.count !== undefined && input.count !== null) parts.push(formatNumber(input.count) + " 个书源");
    if (input.size) parts.push(formatSize(input.size));
    if (input.kind === "folder") parts.push("文件夹");
    return parts.join(" · ");
  }

  async function pickInput(kind) {
    const input = await RV.bridge.pick_input(kind);
    if (input && input.error) toast(input.error, "bad");
    else if (input) choose(input);
  }

  function choose(input) {
    if (S.phase === "running") {
      toast("正在验证中，停止后才能换文件。");
      return;
    }
    S.input = input;
    S.phase = "ready";
    render();
  }

  function dropStage() {
    if (S.input) {
      return h("div.stage.stage-file",
        h("span.file-badge", icon(S.input.kind === "folder" ? "folder" : "file")),
        h("div.file-text", h("small", "准备验证"), h("h2", { title: S.input.path }, S.input.name), h("p", inputMeta(S.input)),
          h("div.file-swap",
            h("button.textlink", { type: "button", onclick: () => pickInput("file") }, "换一个文件"),
            h("button.textlink", { type: "button", onclick: () => pickInput("folder") }, "换成文件夹"))),
        startButton("solid"));
    }
    const zone = h("div.stage.stage-drop",
      h("span.drop-icon", icon("upload")),
      titled("h2", "把书源文件拖到这里", "支持 JSON 和 JSON5，也可以选一个装着多份书源的文件夹。"),
      h("div.stage-actions",
        button("选择文件", { kind: "solid", ico: "file", onclick: () => pickInput("file") }),
        button("选择文件夹", { kind: "ghost", ico: "folder", onclick: () => pickInput("folder") })));
    zone.addEventListener("dragenter", () => zone.classList.add("is-over"));
    zone.addEventListener("dragleave", (event) => { if (!zone.contains(event.relatedTarget)) zone.classList.remove("is-over"); });
    zone.addEventListener("drop", () => zone.classList.remove("is-over"));
    return zone;
  }

  function startButton(kind) {
    const node = button("开始验证", { kind, ico: "play", disabled: !S.input, onclick: startRun });
    node.classList.add("btn-xl", "btn-start");
    return node;
  }

  function recentRow() {
    const recent = (RV.state.settings.recent || []).slice(0, 3);
    if (!recent.length) return null;
    return h("div.recent", h("h3", "最近用过"), h("div.recent-list", recent.map((entry) => h("button.recent-item", {
      type: "button", title: entry.path,
      "aria-pressed": S.input && S.input.path === entry.path ? "true" : "false",
      onclick: async () => {
        const input = await RV.bridge.inspect_input(entry.path);
        if (input && input.error) toast(input.error, "bad");
        else if (input) choose(input);
      },
    }, icon(entry.kind === "folder" ? "folder" : "file"), h("span", h("strong", entry.name), h("small", inputMeta(entry)))))));
  }

  function advanced() {
    const fields = PARAMS.map(([key, label, min, max, text]) => {
      const id = "param-" + key;
      const input = h("input.input.num", {
        id, type: "number", min, max, value: String(S.options[key]),
        onchange: () => {
          let value = parseInt(input.value, 10);
          if (Number.isNaN(value)) value = S.options[key];
          value = Math.min(max, Math.max(min, value));
          input.value = String(value);
          S.options[key] = value;
          const match = Object.entries(presets()).find(([, options]) => Object.keys(options).every((k) => options[k] === S.options[k]));
          S.preset = match ? match[0] : "custom";
          refs.preset.value = S.preset;
          refs.presetText.textContent = customText();
          save();
        },
      });
      return h("div.param", h("span.param-label", h("label", { for: id }, label), hint(text, label)), input);
    });
    const keep = h("input", {
      type: "checkbox", checked: S.options.includeReadable !== 0,
      onchange: () => { S.options.includeReadable = keep.checked ? 1 : 0; save(); },
    });
    const keepRow = h("label.param-check", keep, h("span", "通过书源文件里包含「可以阅读，发现失效」的书源"));
    const panel = h("div.advanced-body", { id: "advanced-body" }, fields, keepRow);
    panel.hidden = !S.advancedOpen;
    const head = h("button.disclosure", {
      type: "button", "aria-expanded": S.advancedOpen ? "true" : "false", "aria-controls": "advanced-body",
      onclick: () => {
        S.advancedOpen = !S.advancedOpen;
        panel.hidden = !S.advancedOpen;
        head.setAttribute("aria-expanded", S.advancedOpen ? "true" : "false");
        if (S.advancedOpen) panel.scrollIntoView({ block: "nearest" });
      },
    }, icon("chevronRight"), h("span", "高级设置"));
    return h("div.advanced", head, panel);
  }

  function renderReady() {
    refs.presetText = h("p.option-note", { role: "status" }, customText());
    refs.preset = segmented([
      { value: "fast", label: "快速" }, { value: "standard", label: "标准" }, { value: "careful", label: "仔细" },
    ], S.preset, (value) => {
      S.preset = value;
      Object.assign(S.options, presets()[value]);
      save();
      render();
    }, { label: "速度" });
    const outputPath = h("span.path", { title: S.outputDir }, S.outputDir);
    return h("div.verify-ready",
      h("header.page-head", h("div.page-titles", titled("h1", "看看哪些书源还能用", ["每个书源都实测一遍：搜索、详情、目录、正文，最后看发现。",
        (RV.state.info.appRules || "按最新版 App 判定") + "。标准和 App 里「校验书源」相同；电脑判断不了的，结果会标「需在 App 确认」。"]))),
      dropStage(),
      recentRow(),
      h("section.panel.options", { "aria-label": "验证设置" },
        h("div.option", titled("h3", "速度", PRESET_TEXT), refs.preset, refs.presetText),
        advanced()),
      h("div.action-bar" + (S.input ? ".is-quiet" : ""),
        h("div.output", icon("folder"), h("span.output-text", h("small", "结果保存到"), outputPath),
          button("更改", {
            kind: "quiet", small: true,
            onclick: async () => {
              const folder = await RV.bridge.pick_output();
              if (folder && !folder.error) { S.outputDir = folder; save(); outputPath.textContent = folder; outputPath.title = folder; }
            },
          })),
        S.input ? null : h("div.action-go", h("span.action-tip", "先选一个书源文件"), startButton("primary"))));
  }

  /* ---- running -------------------------------------------------------------------------------------------- */
  function freshRun() {
    return {
      runDir: "", input: S.input, started: Date.now(), stageStarted: Date.now(), ended: 0,
      stage: "dedupe", round: 1, rounds: S.options.rounds, records: 0, total: 0,
      done: 0, stageTotal: 0, passed: 0, earlierFailed: 0, percent: 0, stopping: false, code: null,
    };
  }

  async function startRun() {
    if (!S.input) return;
    S.log = [];
    S.reportState = {};
    S.run = freshRun();
    S.phase = "running";
    render();
    const answer = await RV.bridge.batch_start({
      input: S.input.path, outputDir: S.outputDir,
      options: Object.assign({}, S.options),
    });
    if (answer.error) {
      S.phase = "failed";
      S.run.message = answer.error;
      render();
      return;
    }
    S.run.runDir = answer.runDir;
    const recent = [Object.assign({ at: new Date().toISOString() }, S.input)].concat((RV.state.settings.recent || []).filter((entry) => entry.path !== S.input.path)).slice(0, 6);
    RV.saveSettings({ recent });
    announce("开始验证");
  }

  const STEPS = [["dedupe", "去重"], ["quick", "快速扫描"], ["full", "完整验证"], ["stability", "稳定复测"]];

  function enterStage(run, stage) {
    if (run.stage === stage) return;
    run.stage = stage;
    run.stageStarted = Date.now();
    announce("进入阶段：" + STEPS.find((step) => step[0] === stage)[1]);
  }

  function computePercent(run) {
    const share = run.stageTotal ? run.done / run.stageTotal : 0;
    const retest = run.rounds > 1;
    let value = 0.01;
    if (run.stage === "quick") value = 0.02 + share * (retest ? 0.33 : 0.43);
    else if (run.stage === "full") value = (retest ? 0.35 : 0.45) + share * (retest ? 0.35 : 0.52);
    else if (run.stage === "stability") value = 0.7 + ((run.round - 2 + share) / Math.max(1, run.rounds - 1)) * 0.28;
    run.percent = Math.max(run.percent, Math.min(99, Math.floor(value * 100)));
  }

  function parseLine(line) {
    const run = S.run;
    let match = LOADED_RE.exec(line);
    if (match) { run.records = Number(match[1]); run.total = Number(match[2]); run.stageTotal = run.total; }
    if (line.startsWith("Pipeline dedupe")) { enterStage(run, "quick"); run.done = 0; run.passed = 0; }
    match = PROGRESS_RE.exec(line);
    if (match) {
      const stage = (STAGE_RE.exec(line) || [])[1] || "";
      if (stage === "timeout-recheck") return; // counted by the "Pipeline full-validation" line that follows
      if (stage === "quick-scan") enterStage(run, "quick");
      else if (stage === "full-validation") enterStage(run, "full");
      else if (stage.startsWith("stability-")) { enterStage(run, "stability"); run.round = Number(stage.split("-")[1]); }
      run.done = Number(match[1]);
      run.stageTotal = Number(match[2]);
      run.passed = Number(match[3]);
    }
    match = PIPE_RE.exec(line);
    if (match) {
      const passed = Number(match[2]);
      const goesOn = match[1] === "quick-scan"; // all but the settled ones get the full check
      if (!goesOn) run.earlierFailed += Number(match[3]) - passed;
      enterStage(run, match[1] === "quick-scan" ? "full" : run.rounds > 1 ? "stability" : "full");
      run.done = 0;
      run.stageTotal = goesOn ? Number(match[3]) : passed;
      run.passed = match[1] === "quick-scan" ? 0 : passed;
    }
    match = SETTLED_RE.exec(line);
    if (match) { run.earlierFailed += Number(match[1]); run.stageTotal -= Number(match[1]); }
    match = STABILITY_RE.exec(line);
    if (match) {
      enterStage(run, "stability");
      run.round = Number(match[1]);
      run.rounds = Number(match[2]);
      run.stageTotal = Number(match[3]);
      run.done = 0;
      run.passed = 0;
    }
    computePercent(run);
  }

  function announce(text) {
    if (live) live.textContent = text;
  }

  const LOG_LINES = 2000;
  const fresh = [];  // lines that arrived since the last repaint
  let frame = 0;
  /* The log is drawn in blocks of CHUNK lines: a new line only lays out its own block, and old lines leave a block
   * at a time (so between LOG_LINES and LOG_LINES + CHUNK - 1 are on screen). */
  const CHUNK = 50;
  function addLines(pre, lines) {
    let block = pre.lastElementChild;
    for (let at = 0; at < lines.length;) {
      if (!block || block.childNodes.length >= CHUNK) block = pre.appendChild(h("div"));
      const room = CHUNK - block.childNodes.length;
      lines.slice(at, at + room).forEach((line) => block.appendChild(document.createTextNode(line + "\n")));
      at += room;
    }
    let count = 0;
    Array.from(pre.children).forEach((node) => (count += node.childNodes.length));
    while (pre.firstElementChild && count - pre.firstElementChild.childNodes.length >= LOG_LINES) {
      count -= pre.firstElementChild.childNodes.length;
      pre.firstElementChild.remove();
    }
  }

  function flushRunning() {
    frame = 0;
    if (S.phase !== "running" || !refs.steps) { fresh.length = 0; return; }
    updateRunning();
    const pre = refs.log;
    if (!pre || !S.logOpen || !fresh.length) return;
    const stick = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 24;  // only follow when already at the bottom
    if (pre.dataset.empty) { pre.textContent = ""; delete pre.dataset.empty; }
    addLines(pre, fresh.splice(0));
    if (stick) pre.scrollTop = pre.scrollHeight;
  }

  function logPanel() {
    fresh.length = 0;
    const pre = h("pre.log", { tabindex: "0", "aria-label": "详细日志" }, S.log.length ? null : "还没有日志。");
    if (S.log.length) addLines(pre, S.log);
    else pre.dataset.empty = "1";
    pre.hidden = !S.logOpen;
    refs.log = pre;
    const head = h("button.disclosure", {
      type: "button", "aria-expanded": S.logOpen ? "true" : "false",
      onclick: () => {
        S.logOpen = !S.logOpen;
        RV.saveSettings({ logOpen: S.logOpen });
        pre.hidden = !S.logOpen;
        head.setAttribute("aria-expanded", S.logOpen ? "true" : "false");
        if (S.logOpen) {  // lines were not drawn while it was closed
          fresh.length = 0;
          if (S.log.length) { delete pre.dataset.empty; set(pre); addLines(pre, S.log); }
        }
        pre.scrollTop = pre.scrollHeight;
      },
    }, icon("chevronRight"), h("span", "详细日志"));
    return h("div.logbox", head, pre);
  }

  function renderRunning() {
    const run = S.run;
    refs.percent = rolling(run.percent, "percent");
    refs.bar = h("span.progress-fill");
    refs.progress = h("div.progress", { role: "progressbar", "aria-label": "总进度", "aria-valuemin": "0", "aria-valuemax": "100" }, refs.bar);
    const stat = (label) => {
      const value = rolling("0", "stat-value");
      const caption = h("small", label);
      return { node: h("div.stat", caption, value), value, caption };
    };
    refs.done = stat("本步已检查");
    refs.pass = stat("本步通过");
    refs.fail = stat("累计淘汰");
    refs.eta = h("strong.stat-text", "估算中");
    refs.where = h("p.stage-where");
    refs.steps = h("ol.steps");
    refs.stop = button("停止", { kind: "soft", ico: "stop", onclick: stopRun });
    const log = logPanel();
    log.classList.add("log-compact");
    requestAnimationFrame(() => (refs.log.scrollTop = refs.log.scrollHeight));
    const node = h("div.verify-running",
      h("header.page-head", h("div.page-titles", h("h1", "正在验证"), h("p.sub", run.input.name + (run.total ? " · " + formatNumber(run.total) + " 个书源" : ""))), h("div.head-actions", refs.stop)),
      h("div.stage.stage-progress",
        h("div.progress-top", h("div.percent-wrap", refs.percent, h("span.percent-sign", "%")), refs.where),
        refs.progress,
        h("div.stats", refs.done.node, refs.pass.node, refs.fail.node, h("div.stat", h("small", "本步预计还要"), refs.eta))),
      h("section.panel", refs.steps),
      log);
    updateRunning();
    return node;
  }

  function updateRunning() {
    const run = S.run;
    if (!refs.steps || S.phase !== "running") return;
    refs.percent.update(run.percent);
    refs.bar.style.transform = `scaleX(${run.percent / 100})`;
    refs.progress.setAttribute("aria-valuenow", String(run.percent));
    refs.done.value.update(formatNumber(run.done) + "/" + formatNumber(run.stageTotal));
    refs.pass.value.update(formatNumber(run.passed));
    refs.fail.value.update(formatNumber(run.earlierFailed + (run.stage === "stability" ? 0 : Math.max(0, run.done - run.passed))));
    const elapsed = (Date.now() - run.stageStarted) / 1000;
    refs.eta.textContent = run.done > 0 && run.stageTotal > run.done && elapsed > 3 ? "约 " + formatDuration((elapsed / run.done) * (run.stageTotal - run.done)) : "估算中";
    const label = STEPS.find((step) => step[0] === run.stage)[1];
    refs.where.textContent = label + (run.stage === "stability" ? ` · 第 ${run.round}/${run.rounds} 轮` : "");
    const at = STEPS.findIndex((step) => step[0] === run.stage);
    const list = STEPS.filter((step) => step[0] !== "stability" || run.rounds > 1);
    set(refs.steps, list.map((step, index) => {
      const state = index < at ? "done" : index === at ? "now" : "next";
      return h("li.step." + state, { "aria-current": state === "now" ? "step" : null },
        h("span.step-dot", state === "done" ? icon("check") : String(index + 1)), h("span", step[1]));
    }));
  }

  async function stopRun() {
    const yes = await confirmBox({ title: "停止这次验证？", body: "已经检查过的部分不会生成结果报告，下次要从头开始。", ok: "停止验证", cancel: "继续验证", danger: true });
    if (!yes || S.phase !== "running") return;
    S.run.stopping = true;
    refs.stop.disabled = true;
    refs.where.textContent = "正在停止…";
    await RV.bridge.batch_stop();
  }

  async function onExit(code) {
    const run = S.run;
    if (!run || S.phase !== "running") return;
    run.code = code;
    run.ended = Date.now();
    if (!run.stopping && code === 0) {
      const answer = await RV.bridge.report_load(run.runDir);
      if (answer.error) {
        run.message = answer.error;
        S.phase = "failed";
      } else {
        run.report = answer.report;
        S.phase = "done";
      }
    } else S.phase = run.stopping ? "stopped" : "failed";
    announce({ done: "验证完成", stopped: "已停止", failed: "验证没能完成" }[S.phase]);
    if (RV.state.page && RV.state.page.id === "verify") render();
    else toast({ done: "验证完成，回到「验证」查看结果", stopped: "验证已停止", failed: "验证没能完成" }[S.phase], S.phase === "done" ? "ok" : "bad");
  }

  /* ---- finished ------------------------------------------------------------------------------------------- */
  async function openFolder(path) {
    const answer = await RV.bridge.open_folder(path);
    if (answer && answer.error) toast(answer.error, "bad");
  }
  RV.openFolder = openFolder;

  function renderDone() {
    const run = S.run;
    const summary = run.report.summary || {};
    const records = summary.totalRecordsLoaded;
    const unique = summary.uniqueSourceGroups;
    S.view = RV.reportView({
      report: run.report,
      runDir: run.runDir,
      inputPath: run.input.path,
      state: S.reportState,
      title: "验证完成",
      meta: [run.input.name, "用时 " + formatDuration((run.ended - run.started) / 1000), records > unique ? `读取 ${formatNumber(records)} 条，去重后 ${formatNumber(unique)} 个` : `共 ${formatNumber(unique)} 个`].join(" · "),
      actions: [
        button("换个文件", { kind: "quiet", onclick: () => { S.phase = "ready"; S.input = null; render(); } }),
        button("打开文件夹", { kind: "soft", ico: "folder", onclick: () => openFolder(run.runDir) }),
        button("再验证一次", { kind: "primary", ico: "restore", onclick: startRun }),
      ],
    });
    return S.view.node;
  }

  function openLog() {
    const head = root.querySelector(".logbox .disclosure");
    if (!S.logOpen) head.click();
    head.scrollIntoView({ block: "start" });
  }

  function renderEnded() {
    const run = S.run;
    const stopped = S.phase === "stopped";
    const tail = S.log.slice(-4).join("\n");
    return h("div.verify-ended",
      h("header.page-head", h("div.page-titles", h("h1", stopped ? "已停止" : "验证没能完成"), h("p.sub", run.input.name))),
      h("section.panel.ended",
        h("span.ended-icon.tone-" + (stopped ? "warn" : "bad"), icon(stopped ? "stop" : "alert")),
        h("h2", stopped ? "按你的要求停下了" : "检查过程中断了"),
        h("p", stopped
          ? `停下时本步检查了 ${formatNumber(run.done)} / ${formatNumber(run.stageTotal)} 个，这一步通过 ${formatNumber(run.passed)} 个。中途停止不会生成结果报告。`
          : run.message || `后台程序意外结束（代码 ${run.code}）。下面是最后几行日志。`),
        h("p.ended-next", stopped
          ? "想快点看到结果，可以在高级设置里用「仅验证前 N 个」先试一小批。"
          : "下一步：确认网络正常、文件能正常打开，然后再试一次。仍然失败时，打开详细日志把内容复制出来。"),
        !stopped && tail ? h("pre.log.log-tail", tail) : null,
        h("div.ended-actions",
          stopped ? null : button("查看详细日志", { kind: "quiet", ico: "file", onclick: openLog }),
          button("换个文件或设置", { kind: "soft", onclick: () => { S.phase = "ready"; render(); } }),
          run.runDir ? button("打开文件夹", { kind: "soft", ico: "folder", onclick: () => openFolder(run.runDir) }) : null,
          button("再验证一次", { kind: "primary", ico: "restore", onclick: startRun }))),
      logPanel());
  }

  function render() {
    if (!root) return;
    if (S.view) { S.view.destroy(); S.view = null; }
    refs = {};
    const node = S.phase === "running" ? renderRunning() : S.phase === "done" ? renderDone() : S.phase === "ready" ? renderReady() : renderEnded();
    const changed = root.dataset.phase !== S.phase;
    root.dataset.phase = S.phase;
    if (changed) node.classList.add("enter");
    set(root, node, live);
    if (changed) RV.main().scrollTop = 0;
  }

  RV.onBatch((event) => {
    if (event.type === "line") {
      const line = event.line.replace(/\s+$/, "");
      S.log.push(line);
      if (S.log.length > LOG_LINES) S.log.splice(0, S.log.length - LOG_LINES);
      if (S.run) parseLine(event.line);
      if (S.phase === "running" && refs.steps) {
        if (S.logOpen) fresh.push(line);
        if (fresh.length > LOG_LINES) fresh.splice(0, fresh.length - LOG_LINES);
        if (!frame) frame = requestAnimationFrame(flushRunning);
      }
    } else if (event.type === "exit") onExit(event.code);
  });

  RV.verify = { state: S, choose, expand: (index) => S.view && S.view.expand(index) };

  RV.registerPage({
    id: "verify", title: "验证", icon: "shield",
    mount(node) {
      root = node;
      live = h("div.sr-only", { role: "status", "aria-live": "polite" });
      load();
    },
    enter() { render(); },
    leave() { if (S.view) { S.view.destroy(); S.view = null; } },
  });
})();
