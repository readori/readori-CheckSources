"use strict";

/* 「规则生成」: optional add-on of the desktop window.  Delete this file (with maker-edit.js and maker.css) and the page is gone.
 * Same rpc job, events and texts as workbench_maker_page.py. */
(function () {
  const RV = window.RV;
  if (!RV || !RV.registerPage || !RV.makerEditor) return;
  const { h, set, icon, button, hint, titled, toast, formatNumber } = RV;

  const STAGES = [["site", "打开网站"], ["book", "找一本书"], ["info", "详情"], ["toc", "目录"], ["content", "正文"], ["explore", "发现"], ["search", "搜索"], ["verify", "全链路验证"]];
  const STATUS = {
    running: ["进行中", "info", ""], ok: ["成功", "ok", "check"], warn: ["部分", "warn", "alert"],
    fail: ["没做成", "bad", "x"], skip: ["未做", "skip", "dot"], "": ["等待", "wait", ""],
    wait: ["等你验证", "warn", "lock"],
  };
  const INTRO = "首页、分类页、某本书或某一章的页面都可以。工具会像读者一样翻几页，认出各项内容，再到网站上从头到尾验证一遍。";
  /* What it will and will not do stays in view; which kinds of sites it supports is behind ⓘ. */
  const LIMITS = "遇到人机验证或登录时会暂停，由你本人在打开的网页里完成，工具不代做、不绕过；付费章节不处理。只访问你输入的这个网站，请求次数有上限、每次之间有间隔，随时可以停止。";
  const SITES = "目前支持文字站和图片（漫画）站，暂不支持音频和视频站。";

  const M = {
    url: "", maxRequests: 40, interval: "0.8", phase: "idle", stages: {}, lines: [], picked: "", done: null,
    job: null, headline: "", optionsOpen: false, requests: 0, verify: null, way: "url", pasting: false, blockedUrl: "",
  };
  const R = {};
  let root = null;
  const editor = RV.makerEditor({ run, busy: () => !!M.job, refresh: () => { if (M.done && R.side && !M.job) set(R.side, resultCard()); }, paste: openPaste, requests: () => M.requests });
  let form = null;

  function reset() {
    M.stages = {};
    STAGES.forEach(([id]) => (M.stages[id] = { status: "", note: "", samples: [] }));
    M.lines = [];
    M.picked = "";
    M.done = null;
    M.requests = 0;
    M.verify = null;
    M.pasting = false;
    M.blockedUrl = "";
    editor.open(null);
  }
  reset();

  function setStage(id, status, note, samples) {
    const stage = M.stages[id];
    if (!stage) return;
    stage.status = status;
    stage.note = note;
    if (samples) stage.samples = samples.map(String);
  }

  function finish() {
    M.job = null;
    M.verify = null;
    STAGES.forEach(([id]) => { if (["running", "wait"].includes(M.stages[id].status)) setStage(id, "skip", "没有做完"); });
  }

  /* Edited rules are only in this page: starting over asks first. */
  async function mayStartOver() {
    return !editor.verdict() || RV.confirmBox({ title: "重新开始？", body: "你改过的规则会丢掉。需要的话，先复制或保存。", ok: "重新开始", danger: true });
  }

  async function switchWay(way) {
    if (M.phase !== "idle") {
      if (!(await mayStartOver())) { render(); return; }
      reset();
      M.phase = "idle";
    }
    M.way = way;
    render();
    const to = root && root.querySelector('.seg-way [aria-checked="true"]');
    if (to) to.focus({ preventScroll: true });
  }

  async function start() {
    const url = M.url.trim();
    if (!url) { toast("先输入网址"); R.url.focus(); return; }
    if (M.job || RV.workbench.state.job) { toast("已有任务在运行"); return; }
    if (!(await mayStartOver())) return;
    reset();
    M.phase = "running";
    M.headline = "正在生成…";
    const job = { id: null };
    M.job = job;
    render();
    job.id = await RV.workbench.send("make", Object.assign({ url }, limitsNow()), {
      reply: (message) => {
        if (!("error" in message) || M.job !== job) return;
        finish();
        M.phase = "done";
        M.done = { status: "error", message: "无法开始：" + message.error };
        render();
      },
      event: onEvent,
      done: onDone,
    });
  }

  const limitsNow = () => ({ maxRequests: Math.min(80, Math.max(10, parseInt(M.maxRequests, 10) || 40)), interval: parseFloat(M.interval) || 0.8 });

  /* One more job on the source being edited (read a page again, validate, use pasted pages); resolves with its answer. */
  function run(method, params, headline) {
    if (M.job || RV.workbench.state.job) { toast("已有任务在运行"); return Promise.resolve(null); }
    return new Promise((resolve) => {
      const job = { id: null };
      job.end = (done) => {
        if (M.job !== job) return;
        M.job = null;
        M.verify = null;
        if (typeof done.requests === "number") M.requests = done.requests;
        if (method === "make_verify" && done.status !== "error") {
          setStage("verify", { pass: "ok", partial: "warn", cancelled: "skip" }[done.status] || "fail", String(done.message || ""), done.samples || []);
        }
        resolve(done);
        render();
      };
      M.job = job;
      M.headline = headline;
      M.lines.push({ text: headline, tone: "" });
      render();
      RV.workbench.send(method, Object.assign(params, limitsNow(), { usedRequests: M.requests }), {
        reply: (message) => { if ("error" in message) job.end({ status: "error", ok: false, message: message.error }); },
        event: onEvent,
        done: job.end,
      }).then((id) => (job.id = id));
    });
  }

  /* ---- pasted pages ---- */
  function newForm(onSubmit, onClose) {
    return RV.pasteForm({ onSubmit, onClose, busy: () => !!M.job });
  }

  function openPaste(stage) {
    form = newForm(continueWithPages, () => { M.pasting = false; render(); });
    form.add(stage || firstMissing(), M.blockedUrl);
    M.pasting = true;
    render();
    form.scrollIntoView({ block: "center" });
    const entry = form.entries[0];
    (entry.url.value ? entry.text : entry.url).focus();
  }

  const firstMissing = () => ["info", "toc", "content", "search", "explore"].find((id) => ["fail", "skip", ""].includes(M.stages[id].status)) || "";

  async function continueWithPages({ pages, searchUrl }) {
    const state = editor.state();
    const done = await run("make_paste", state ? { source: state.source, auto: state.auto, pages, searchUrl } : { pages, searchUrl }, "正在从粘贴的页面提取规则…");
    if (!done) return;
    form.told(done.pasted);
    if (done.status === "error" || !done.draft || done.used === false || (done.pasted || []).every((page) => page.note)) { form.fail(done.message); return; }
    (done.stages || []).filter((stage) => stage.status !== "skip").forEach((stage) => setStage(String(stage.stage), String(stage.status), String(stage.message || ""), stage.samples || []));
    if (state) editor.adopt(done);
    else { M.done = done; editor.open(done); }
    M.pasting = !!done.needsSearchUrl;
    if (done.needsSearchUrl) form.fail(done.problems.find((problem) => problem.includes("搜索网址")) || done.message);
    toast(done.message, "ok");
    render();
  }

  async function startWithPages({ pages, searchUrl }) {
    reset();
    M.phase = "running";
    const done = await run("make_paste", { pages, searchUrl }, "正在从粘贴的页面提取规则…");
    if (!done) { M.phase = "idle"; render(); return; }
    form.told(done.pasted);
    onDone(done);
    if (done.needsSearchUrl) { M.pasting = true; form.fail(done.problems.find((problem) => problem.includes("搜索网址")) || ""); render(); form.ask(); }
  }

  function onEvent(event) {
    const status = String(event.status || "");
    if (event.kind === "make.stage") {
      setStage(String(event.stage || ""), status, String(event.message || ""), status !== "running" ? event.samples : null);
    }
    if (event.kind === "make.fetch") { M.requests += 1; M.blockedUrl = String(event.url || M.blockedUrl); }
    if (event.kind === "make.verify") {
      M.verify = { message: String(event.message || ""), url: String(event.url || ""), attempt: Number(event.attempt) || 1, opened: false };
      M.headline = "等你验证";
      if (RV.state.page && RV.state.page.id !== "maker") toast("网站需要你本人验证，请回到「规则生成」完成", "info");
    } else if (event.kind === "make.stage" && status === "running") {
      M.verify = null;
      M.headline = M.done ? M.headline : "正在生成…";
    }
    if (event.text) M.lines.push({ text: String(event.text), tone: event.kind === "make.fetch" ? "dim" : { ok: "ok", fail: "bad", warn: "warn" }[status] || "" });
    update();
  }

  function onDone(done) {
    finish();
    M.phase = "done";
    (done.stages || []).forEach((stage) => setStage(String(stage.stage), String(stage.status), String(stage.message || ""), stage.samples || []));
    if (done.status !== "error") STAGES.forEach(([id]) => { if (!M.stages[id].status) setStage(id, "skip", ""); });
    if (done.status !== "blocked" && !(done.stages || []).some((stage) => stage.status === "fail")) M.blockedUrl = "";
    M.done = done;
    editor.open(done);
    render();
    if (RV.state.page && RV.state.page.id !== "maker") toast("规则生成结束：" + (done.message || ""), done.ok ? "ok" : "info");
  }

  async function openVerify() {
    const waiting = M.verify;
    if (!waiting) return;
    const answer = await RV.bridge.verify_open();
    if (answer && answer.error) { toast(answer.error, "bad"); return; }
    if (M.verify !== waiting) return;
    waiting.opened = true;
    update();
  }

  async function continueVerify() {
    const waiting = M.verify;
    if (!waiting) return;
    const answer = await RV.bridge.verify_continue();
    if (answer && answer.error) { toast(answer.error, "bad"); return; }
    if (M.verify !== waiting) return;
    M.verify = null;
    M.headline = M.done ? "正在继续…" : "正在生成…";
    update();
  }

  function verifyCard() {
    const waiting = M.verify;
    return h("section.panel.make-side.verify-card",
      h("div.result-head", h("span.result-icon.tone-warn", icon("lock")),
        h("div", h("h2", "等你验证"), h("p.muted", waiting.url))),
      h("p", waiting.message.split("，工具")[0]),
      waiting.attempt > 1 ? h("p.muted", `上一次验证之后网站仍然拦下了（第 ${waiting.attempt} 次，最多 3 次）。`) : null,
      h("p.muted", waiting.opened
        ? "在打开的网页里完成验证（或登录），看到正常内容后回到这里点「继续生成」。关掉那个窗口等于停止。"
        : "这一步需要你本人完成。打开网页后像平时一样操作，工具不会替你点击或填写。验证信息只留在那个窗口里，任务结束就清掉。"),
      h("div.result-actions",
        waiting.opened ? button("继续生成", { kind: "primary", ico: "check", onclick: continueVerify }) : null,
        button(waiting.opened ? "重新打开网页" : "打开网页完成验证", { kind: waiting.opened ? "soft" : "primary", ico: "link", onclick: openVerify }),
        button("停止", { kind: "soft", ico: "stop", onclick: stop })));
  }

  async function stop() {
    const job = M.job;
    if (!job) return;
    M.headline = "正在停止…";
    update();
    await RV.workbench.send("cancel", {}, {});
    setTimeout(async () => {
      if (M.job !== job) return;
      await RV.rpc.restart();
      RV.workbench.state.needsResync = RV.workbench.state.loaded.length > 0;
      (job.end || onDone)({ status: "cancelled", ok: false, message: "后台没有响应停止请求，已强制结束" });
    }, 3000);
  }

  function confidence(rules) {
    const list = (rules || []).map((rule) => rule.confidence);
    if (!list.length) return "";
    return list.includes("低") ? "低" : list.includes("中") ? "中" : "高";
  }

  const sourceText = () => (editor.state() ? editor.finished() : Promise.resolve(M.done.sourceText));

  async function openInWorkbench() {
    const text = await sourceText();
    if (!text) return;
    const path = await RV.bridge.made_store(text);
    if (!path || path.error) { toast((path && path.error) || "没能放进工作台", "bad"); return; }
    // from here on the workbench has it, and asks before the window closes
    RV.go("workbench", { path, last: true, made: editor.unsaved(), opened: editor.saved });
  }

  function timeline() {
    return h("ol.make-steps", STAGES.map(([id, label], index) => {
      const stage = M.stages[id];
      const [text, tone, ico] = STATUS[stage.status] || STATUS[""];
      const node = h("button.make-step", {
        type: "button", "aria-expanded": M.picked === id ? "true" : "false", disabled: !stage.note,
        onclick: () => { M.picked = M.picked === id ? "" : id; update(); },
      },
        h("span.make-dot", stage.status === "running" ? h("span.spinner") : ico ? icon(ico) : String(index + 1)),
        h("span.make-text", h("strong", label), stage.note ? h("small", stage.note) : null),
        h("span.make-state", text));
      return h("li.tone-" + tone, node, M.picked === id && stage.samples.length ? h("ul.make-samples", stage.samples.slice(0, 6).map((sample) => h("li", sample))) : null);
    }));
  }

  function logPanel(open) {
    const pre = h("pre.log", { tabindex: "0", "aria-label": "生成过程" }, M.lines.map((line) => h("span" + (line.tone ? ".tone-" + line.tone : ""), line.text + "\n")));
    pre.hidden = !open;
    const head = h("button.disclosure", { type: "button", "aria-expanded": open ? "true" : "false", onclick: () => {
      pre.hidden = !pre.hidden;
      head.setAttribute("aria-expanded", pre.hidden ? "false" : "true");
    } }, icon("chevronRight"), h("span", "详细过程"));
    R.log = pre;
    return h("div.logbox", head, pre);
  }

  function resultCard() {
    const done = M.done;
    if (M.verify) return verifyCard();
    if (!done || M.job) {
      return h("section.panel.make-side", h("h2", done || M.way === "paste" ? M.headline : "正在看这个网站"),
        h("p.muted", `已经请求 ${formatNumber(M.requests)} 次（上限 ${M.maxRequests} 次）。`),
        h("pre.log.log-live", M.lines.slice(-8).map((line) => h("span" + (line.tone ? ".tone-" + line.tone : ""), line.text + "\n"))));
    }
    const own = editor.verdict();  // what became of the rules after the run
    const made = !!done.sourceText || !!editor.state();
    const good = own ? editor.passed() : ["pass", "partial"].includes(done.status);
    const canPaste = !good && ["blocked", "failed", "unverified"].includes(done.status) && done.blockCode !== "moved" && !M.pasting;
    const level = confidence(done.rules);
    const tone = own ? own.tone : done.status === "pass" ? "ok" : ["partial", "cancelled", "unverified"].includes(done.status) ? "warn" : "bad";
    const title = own ? own.title : { unverified: "规则提取出来了，还没有联网验证", pass: "做好了", partial: "做出来了，但还有问题", cancelled: "已停止", blocked: "网站拦下了访问", failed: "没做成", error: "出错了" }[done.status] || "完成";
    const problems = (done.problems || []).filter((problem) => problem !== done.message);
    const site = done.site || {};
    return h("section.panel.make-side.result-card",
      h("div.result-head", h("span.result-icon.tone-" + tone, icon(tone === "ok" ? "checkCircle" : own ? "alert" : done.status === "blocked" ? "lock" : done.status === "cancelled" ? "stop" : "alert")),
        h("div", h("h2", title), site.name ? h("p.muted", site.name + " · " + (site.type || "文字") + "站") : null)),
      h("p", (own ? own.message : done.message) || ""),
      made && level && !own ? h("div.confidence", h("span", "把握"), ["低", "中", "高"].map((name) => h("span.level" + (name === level ? ".is-on.level-" + { 低: "low", 中: "mid", 高: "high" }[name] : ""), name)),
        h("span.sr-only", "当前为" + level)) : null,
      problems.length && !(own && good) ? h("div.attention", h("h3", "需要注意"), h("ul", problems.map((problem) => h("li", problem)))) : null,
      !own && !good && done.status !== "unverified" && editor.state() ? h("p.muted", "已经认出来的规则都在下面，可以自己补齐，或粘贴缺的那一页继续。") : null,
      !made ? h("p.muted", done.status === "cancelled" ? "停下的任务不会输出书源。需要的话重新开始即可。" : done.status === "blocked" ? (done.blockCode === "rate_limited" ? "请过一段时间再试。" : "可以过一会儿再试，或换这个网站里别的页面。") : "可以换这个网站里某本书的页面再试一次。") : null,
      made || canPaste ? h("div.result-actions",
        editor.state() && !good ? button(editor.state().checked ? "重新验证" : "联网验证", { kind: "primary", ico: "check", onclick: () => editor.verify() }) : null,
        canPaste ? button(done.pasted ? "再粘贴一页" : "粘贴这一页的代码继续", { kind: "soft", ico: "copy", onclick: () => openPaste("") }) : null,
        made ? button("在工作台打开", { kind: good ? "primary" : "soft", ico: "wrench", onclick: openInWorkbench }) : null,
        made ? button("复制书源", { kind: "soft", ico: "copy", onclick: async (event) => {
          const node = event.currentTarget;
          const text = await sourceText();
          if (!text) return;
          const sent = await RV.busy(node, () => RV.bridge.copy_text(text), "已复制");
          if (sent && sent.error) { toast(sent.error, "bad"); return; }
          editor.saved();
          toast("书源已复制，可以在 Readori 里用「从剪贴板导入」", "ok");
        } }) : null,
        made ? button("保存到文件", { kind: "soft", ico: "download", onclick: async () => {
          const safe = String(site.name || "").replace(/[\\/:*?"<>|\s]+/g, "_").replace(/^_+|_+$/g, "") || "source";
          const text = await sourceText();
          if (!text) return;
          const path = await RV.bridge.save_text(safe + ".json", text + "\n");
          if (path && path.error) toast("导出失败：" + path.error, "bad");
          else if (path) { editor.saved(); toast("已保存", "ok"); }
        } }) : null) : null,
      done.report ? (() => {
        const pre = h("pre.log", { tabindex: "0" }, done.report);
        pre.hidden = true;
        const head = h("button.disclosure", { type: "button", "aria-expanded": "false", onclick: () => { pre.hidden = !pre.hidden; head.setAttribute("aria-expanded", pre.hidden ? "false" : "true"); } }, icon("chevronRight"), h("span", "完整报告"));
        return h("div.logbox", head, pre);
      })() : null);
  }

  function update() {
    if (!R.body || M.phase === "idle" || !R.body.isConnected) return;
    const logOpen = R.log ? !R.log.hidden : false;
    set(R.timelineBox, timeline());
    if (!M.done || M.job) {
      set(R.side, resultCard(), logPanel(logOpen));
      const live = R.side.querySelector(".log-live");
      if (live) live.scrollTop = live.scrollHeight;
    }
    if (R.headline) R.headline.textContent = M.headline;
  }

  function limits() {
    return h("div.limits", icon("shield"), h("p", LIMITS), hint(SITES, "支持的网站"));
  }

  function render() {
    if (!root) return;
    const running = !!M.job;
    R.log = null;
    R.url = h("input.url-input", { type: "url", value: M.url, placeholder: "把网站地址贴进来", "aria-label": "网站地址", disabled: running,
      oninput: () => (M.url = R.url.value), onkeydown: (event) => { if (event.key === "Enter") start(); } });
    const go = running ? button("停止生成", { kind: "ghost", ico: "stop", onclick: stop }) : button(M.phase === "done" ? "再做一次" : "开始生成", { kind: "solid", ico: "wand", onclick: start });
    const interval = h("select.input", { "aria-label": "两次请求的间隔（秒）", onchange: () => (M.interval = interval.value) }, ["0.5", "0.8", "1.5", "3"].map((value) => h("option", { value }, value + " 秒")));
    interval.value = M.interval;
    const max = h("input.input.num", { type: "number", min: "10", max: "80", step: "5", value: String(M.maxRequests), "aria-label": "最多请求次数", onchange: () => (M.maxRequests = max.value) });
    const options = h("div.hero-options", h("label", h("span", "最多请求"), max), h("label", h("span", "间隔"), interval));
    options.hidden = !M.optionsOpen;
    const more = h("button.hero-more", { type: "button", "aria-expanded": M.optionsOpen ? "true" : "false", onclick: () => {
      M.optionsOpen = !M.optionsOpen;
      options.hidden = !M.optionsOpen;
      more.setAttribute("aria-expanded", M.optionsOpen ? "true" : "false");
    } }, icon("chevronRight"), h("span", "请求次数和间隔"));
    R.headline = running ? h("p.hero-status", { role: "status", "aria-live": "polite" }, M.headline) : null;

    const hero = h("div.stage.stage-url" + (M.phase === "idle" ? "" : ".is-compact"),
      M.phase === "idle" ? M.way === "url" ? titled("h2", "贴一个网址，做出一个书源", INTRO) : h("h2", "贴上网页代码，做出一个书源") : null,
      running ? null : RV.segmented([{ value: "url", label: "输入网址" }, { value: "paste", label: "粘贴页面代码" }], M.way, switchWay, { label: "从哪里开始", cls: "seg-way" }),
      M.way === "url" ? h("div.url-bar", icon("link"), R.url, go) : running ? button("停止", { kind: "ghost", ico: "stop", onclick: stop }) : null,
      M.way === "url" || running ? h("div.hero-foot", M.way === "url" ? more : null, M.way === "url" ? options : null, R.headline) : null);

    let body;
    if (M.way === "paste" && M.phase === "idle" && !(form && form.first)) {
      form = newForm(startWithPages, null);
      form.first = true;
      form.add();
    }
    if (M.phase === "idle" && M.way === "paste") {
      body = h("div.make-idle", form, h("div.limits", icon("shield"), h("p", "只在本机处理，不访问网站。已登录的网页里可能有账号信息，工具不会把它写进规则；付费章节不处理。")));
    } else if (M.phase === "idle") {
      body = h("div.make-idle",
        h("ol.make-preview", STAGES.map(([, label], index) => h("li", h("span", String(index + 1)), label))),
        limits());
    } else {
      R.timelineBox = h("div", timeline());
      R.side = h("div.make-right", resultCard(), M.done ? null : logPanel(false));
      body = h("div.make-grid",
        h("section.panel.make-line", { "aria-label": "生成步骤" },
          titled("h2", "生成步骤", "每一步做完会亮起来，点一下可以看取到的样例。"), R.timelineBox), R.side,
        M.pasting ? form : null, M.done && !M.job ? editor.node : null,
        M.way === "paste" && !M.pasting && M.done && !M.job && !editor.state() ? form : null);
    }
    R.body = body;
    if (M.done && !M.job) setTimeout(() => editor.preview(), 0);  // it is in the page now
    set(root, h("header.page-head", h("div.page-titles", titled("h1", "规则生成", "做好的书源可以复制、保存，或放进工作台继续改。"))), hero, body,
      M.phase === "idle" ? null : limits());
  }

  RV.rpc.listeners.restart.push(() => editor.lost());
  RV.rpc.listeners.exit.push((event) => {
    editor.lost();
    if (!M.job) return;
    (M.job.end || onDone)({ status: "error", ok: false, message: `后台进程意外退出（${event.code}），生成已停止。请再做一次。` });
    if (RV.state.page && RV.state.page.id === "maker") toast("后台进程意外退出，生成已停止", "bad");  // elsewhere onDone says it
  });

  (RV.rpc.listeners.verify_closed || (RV.rpc.listeners.verify_closed = [])).push((event) => {
    if (!M.job) return;
    M.verify = null;
    M.headline = event && event.failure ? event.failure : "验证窗口已关闭，正在停止…";
    update();
  });

  RV.maker = { state: M, start, editor, form: () => form };

  RV.registerPage({
    id: "maker", title: "规则生成", icon: "wand",
    available: () => !!RV.state.info.maker,
    mount(node) { root = node; },
    enter() { render(); },
    takesDrop: () => !!form && form.isConnected,
  });
})();
