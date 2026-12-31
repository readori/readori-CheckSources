"use strict";

/* Shell: navigation, theme, settings, the event loop and the two child-process clients. */
(function () {
  const RV = window.RV;
  const { h, set, icon, segmented, toast, closePopover } = RV;

  const pages = [];
  RV.registerPage = (page) => pages.push(page);

  const state = {
    info: { maker: false, outputDir: "", defaultWorkers: 8, version: "" },
    settings: {},
    page: null,
  };
  RV.state = state;

  RV.saveSettings = (patch) => {
    Object.assign(state.settings, patch);
    return RV.bridge.settings_set(patch);
  };

  /* ---- rpc client (same bookkeeping as the classic window's RpcClient) ------------------------------------ */
  const rpc = {
    nextId: 1,
    handlers: new Map(),
    listeners: { stderr: [], exit: [], restart: [] },
    queue: Promise.resolve(),
    async send(method, params, handlers = {}) {
      const id = rpc.nextId++;
      rpc.handlers.set(id, handlers);
      let answer;
      try {
        const sent = rpc.queue.then(() => RV.bridge.rpc_send(id, method, params || {}));
        rpc.queue = sent.catch(() => {});
        answer = await sent;
      } catch (error) {
        answer = { error: String(error && error.message ? error.message : error) };
      }
      if (answer && answer.error) rpc.dispatch({ id, error: "后台进程不可用：" + answer.error });
      return id;
    },
    /* Promise form for quick methods: resolves with the result, rejects with the error text. */
    call(method, params) {
      return new Promise((resolve, reject) => {
        rpc.send(method, params, { reply: (message) => ("error" in message ? reject(new Error(message.error)) : resolve(message.result)) });
      });
    },
    dispatch(message) {
      if (!message || typeof message !== "object") return;
      const handler = rpc.handlers.get(message.id);
      if ("event" in message) {
        if (handler && handler.event) handler.event(message.event);
      } else if ("done" in message) {
        rpc.handlers.delete(message.id);
        if (handler && handler.done) handler.done(message.done);
      } else if ("result" in message || "error" in message) {
        if (handler && (!(handler.done || handler.event) || "error" in message)) rpc.handlers.delete(message.id);
        if (handler && handler.reply) handler.reply(message);
      }
    },
    /* The child is gone: every request still waiting gets an error, so nothing hangs on it. */
    failAll(reason) {
      const waiting = Array.from(rpc.handlers);
      rpc.handlers.clear();
      waiting.forEach(([id, handler]) => { if (handler.reply) handler.reply({ id, error: reason }); });
    },
    async restart() {
      rpc.failAll("后台进程已重新启动");
      rpc.listeners.restart.forEach((fn) => fn());
      await RV.bridge.rpc_restart();
    },
  };
  RV.rpc = rpc;

  /* Closing the window asks first while a page has rule changes that exist nowhere else. */
  const unsaved = {};
  RV.unsaved = (place, on) => {
    if (!!unsaved[place] === !!on) return;
    unsaved[place] = !!on;
    RV.bridge.mark_unsaved(place, !!on);
  };

  const batchListeners = [];
  RV.onBatch = (fn) => batchListeners.push(fn);

  let polling = false;
  async function poll() {
    if (polling) return;
    polling = true;
    try {
      const events = await RV.bridge.poll();
      (events || []).forEach((event) => {
        if (event.ch === "batch") batchListeners.forEach((fn) => fn(event));
        else if (event.ch === "repair") { if (RV.repair) RV.repair.onEvent(event); }
        else if (event.ch === "rpc") {
          if (event.type === "msg") rpc.dispatch(event.message);
          else {
            (rpc.listeners[event.type] || []).forEach((fn) => fn(event));
            if (event.type === "exit") rpc.failAll("后台进程已经退出");
          }
        } else if (event.ch === "app" && event.type === "drop" && event.input) {
          if (state.page && state.page.takesDrop && state.page.takesDrop()) return;  // the page read the file itself
          RV.go("verify");
          RV.verify.choose(event.input);
        } else if (event.ch === "app") {
          (rpc.listeners[event.type] || []).forEach((fn) => fn(event));
        }
      });
    } finally {
      polling = false;
    }
  }

  /* ---- theme ------------------------------------------------------------------------------------------------ */
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  function applyTheme() {
    const wanted = state.settings.theme || "system";
    document.documentElement.dataset.theme = wanted === "system" ? (dark.matches ? "dark" : "light") : wanted;
  }
  dark.addEventListener("change", applyTheme);

  /* ---- shell -------------------------------------------------------------------------------------------------- */
  let main = null;
  let nav = null;
  const navButtons = new Map();

  function buildShell() {
    const list = h("ul.nav-list");
    pages.filter((page) => !page.hidden && (!page.available || page.available())).forEach((page) => {
      const node = h("button.nav-item", { type: "button", title: page.title, onclick: () => RV.go(page.id) }, icon(page.icon), h("span.nav-text", page.title));
      navButtons.set(page.id, node);
      list.appendChild(h("li", node));
    });
    const theme = segmented([
      { value: "light", ico: "sun", title: "浅色" },
      { value: "dark", ico: "moon", title: "深色" },
      { value: "system", ico: "monitor", title: "跟随系统" },
    ], state.settings.theme || "system", (value) => { RV.saveSettings({ theme: value }); applyTheme(); }, { label: "外观", cls: "seg-theme" });
    const collapse = h("button.nav-item.nav-collapse", {
      type: "button", title: "收起或展开侧栏",
      onclick: () => { const next = !state.settings.navCollapsed; RV.saveSettings({ navCollapsed: next }); layout(); },
    }, icon("sidebar"), h("span.nav-text", "收起侧栏"));
    nav = h("nav.nav", { "aria-label": "主导航" },
      h("div.brand", h("img.brand-mark", { src: "../assets/readori-icon.png", alt: "" }), h("span.nav-text.brand-text", h("strong", "书源验证"), h("small", "Readori"))),
      list, h("div.nav-foot", theme, collapse));
    main = h("main.main", { id: "main", tabindex: "-1" });
    set(document.getElementById("app"), nav, main);
    layout();
  }

  function layout() {
    const narrow = window.innerWidth < 1060;
    document.documentElement.classList.toggle("nav-collapsed", narrow || !!state.settings.navCollapsed);
    document.documentElement.classList.toggle("nav-forced", narrow);
  }
  window.addEventListener("resize", layout);

  RV.go = (id, argument) => {
    const page = pages.find((item) => item.id === id);
    if (!page) return;
    closePopover();
    if (state.page !== page) {
      if (state.page && state.page.leave) state.page.leave();
      state.page = page;
      if (!page.root) {
        page.root = h("section.page.page-" + page.id, { "aria-label": page.title });
        page.mount(page.root);
      }
      set(main, page.root);
      main.scrollTop = 0;
    }
    navButtons.forEach((node, key) => {
      if (key === (page.navId || page.id)) node.setAttribute("aria-current", "page");
      else node.removeAttribute("aria-current");
    });
    if (page.enter) page.enter(argument);
  };
  RV.main = () => main;

  async function start() {
    try {
      await RV.connect();
      state.info = Object.assign(state.info, await RV.bridge.info());
      state.settings = (await RV.bridge.settings_get()) || {};
    } catch (error) {
      set(document.getElementById("app"), h("div.fatal", h("h1", "打不开"), h("p", String(error.message || error))));
      return;
    }
    applyTheme();
    buildShell();
    RV.go("verify");
    setInterval(poll, 120);
    window.addEventListener("dragover", (event) => event.preventDefault());
    window.addEventListener("drop", (event) => event.preventDefault());
    RV.ready = true;
    if (window.RVMock && window.RVMock.run) window.RVMock.run();
  }

  RV.toast = toast;
  document.addEventListener("DOMContentLoaded", start);
})();
