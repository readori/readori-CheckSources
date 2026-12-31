"use strict";

/* DOM helpers and small components.  Text from sources, sites and reports only ever goes through text nodes. */
(function () {
  const RV = (window.RV = window.RV || {});
  const SVG = "http://www.w3.org/2000/svg";

  /* The engine's failure reasons are English keywords (failureReason); the page says them in plain Chinese.
   * Longer phrases first. */
  const PHRASES = [
    ["explore detail failed", "发现页的书打不开详情"],
    ["explore toc failed", "发现页的书取不到目录"],
    ["explore content failed", "发现页的书取不到正文"],
    ["no search/explore result", "搜索和发现都没有结果"],
    ["missing search/explore rule", "缺少搜索和发现规则"],
    ["explore failed", "发现页打不开或没有结果"],
    ["detail failed", "详情页打不开或认不出书名"],
    ["toc failed", "目录里取不到章节"],
    ["content rule empty", "正文规则取出来是空的"],
    ["content failed", "章节正文取不到"],
    ["js error", "书源脚本出错"],
    ["webview/paid content", "要靠网页渲染或付费才能看到"],
    ["interactive verification required", "网站要求先完成验证"],
    ["app import rejects source", "App 导入时会拒绝这个书源"],
    ["connectivity failed", "网站连不上"],
    ["invalid base url", "书源地址不是有效网址"],
    ["download-only source", "只提供文件下载"],
    ["validation idle timeout", "长时间没有进展，已超时"],
    ["source validation timeout", "超过单个书源的时间上限"],
    ["quick-scan timeout", "快速扫描超时"],
    ["full-validation timeout", "完整验证超时"],
    ["worker exception", "检查时程序出错"],
    ["network error: rate limited", "网站限制了访问频率"],
    ["network error:", "网络错误："],
    ["blocked: non-public address", "不允许访问本机或内网地址"],
    ["read timed out", "读取超时"],
    ["connect timeout", "连接超时"],
  ].map(([from, to]) => [new RegExp(from.replace(/[.*+?^${}()|[\]\\\/]/g, "\\$&"), "gi"), to]);

  RV.zh = (text) => PHRASES.reduce((out, [pattern, to]) => out.replace(pattern, to), String(text === undefined || text === null ? "" : text));

  function append(node, children) {
    children.forEach((child) => {
      if (child === null || child === undefined || child === false) return;
      if (Array.isArray(child)) append(node, child);
      else node.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
    });
    return node;
  }

  /* h("div.card", {onclick}, child, ...) */
  function h(spec, props, ...children) {
    const [tag, ...classes] = spec.split(".");
    const node = document.createElement(tag || "div");
    if (classes.length) node.className = classes.join(" ");
    if (props && (props instanceof Node || typeof props !== "object" || Array.isArray(props))) {
      children.unshift(props);
      props = null;
    }
    Object.entries(props || {}).forEach(([key, value]) => {
      if (value === undefined || value === null || value === false) return;
      if (key === "class") node.className = (node.className ? node.className + " " : "") + value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (key === "value") node.value = value;
      else if (key === "checked") node.checked = !!value;
      else if (key === "disabled") node.disabled = !!value;
      else if (key === "data") Object.entries(value).forEach(([k, v]) => (node.dataset[k] = v));
      else node.setAttribute(key, value === true ? "" : String(value));
    });
    return append(node, children);
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
    return node;
  }

  function set(node, ...children) {
    return append(clear(node), children);
  }

  /* One icon set: 24px grid, 1.75 stroke. */
  const ICONS = {
    book: "M4 5.5A2.5 2.5 0 0 1 6.5 3H19v15H6.5A2.5 2.5 0 0 0 4 20.5zM4 20.5A2.5 2.5 0 0 1 6.5 18M9 7.5h6M9 11h4",
    shield: "M12 3l7.5 3v5.5c0 4.6-3.1 7.9-7.5 9.5-4.4-1.6-7.5-4.9-7.5-9.5V6zM8.7 12l2.3 2.3 4.4-4.6",
    wrench: "M14.6 6.2a4.2 4.2 0 0 0-5.4 5.3L3.8 17a1.9 1.9 0 0 0 2.7 2.7l5.5-5.4a4.2 4.2 0 0 0 5.3-5.4l-2.6 2.6-2.6-.6-.6-2.6z",
    wand: "M4 20L15 9M14 4v2M19 9h2M17.5 5.5l1.5-1.5M19 13l1 1M9 4l1 1.5",
    clock: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7.5V12l3 2",
    sun: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 2.5v2M12 19.5v2M4.6 4.6L6 6M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4L6 18M18 6l1.4-1.4",
    moon: "M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z",
    monitor: "M4 5h16v11H4zM9 20h6M12 16v4",
    sidebar: "M4 4.5h16v15H4zM9.5 4.5v15",
    upload: "M12 15.5V4.5M7.5 8.5L12 4l4.5 4.5M4.5 15v3a1.5 1.5 0 0 0 1.5 1.5h12a1.5 1.5 0 0 0 1.5-1.5v-3",
    file: "M13.5 3H6.5A1.5 1.5 0 0 0 5 4.5v15A1.5 1.5 0 0 0 6.5 21h11a1.5 1.5 0 0 0 1.5-1.5V8.5zM13.5 3v5.5H19",
    folder: "M3.5 6.5A1.5 1.5 0 0 1 5 5h4.2l2 2.3H19a1.5 1.5 0 0 1 1.5 1.5v8.7A1.5 1.5 0 0 1 19 19H5a1.5 1.5 0 0 1-1.5-1.5z",
    check: "M5 12.5l4.5 4.5L19 7.5",
    checkCircle: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM8 12.3l2.8 2.8L16.2 9.6",
    x: "M6.5 6.5l11 11M17.5 6.5l-11 11",
    xCircle: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM9 9l6 6M15 9l-6 6",
    lock: "M6 11h12v9H6zM8.5 11V7.8a3.5 3.5 0 0 1 7 0V11M12 14.5v2",
    alert: "M12 4L2.8 19.5h18.4zM12 10v4.2M12 17.2v.3",
    info: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 11v5M12 7.8v.3",
    dot: "M12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z",
    chevronDown: "M6.5 9.5l5.5 5.5 5.5-5.5",
    chevronRight: "M9.5 6.5l5.5 5.5-5.5 5.5",
    chevronLeft: "M14.5 6.5L9 12l5.5 5.5",
    search: "M11 4.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM16 16l4 4",
    play: "M8 5.5v13l11-6.5z",
    step: "M6 5.5v13l9-6.5zM18 5.5v13",
    stop: "M7 7h10v10H7z",
    undo: "M8 5L4 9l4 4M4 9h10a6 6 0 0 1 0 12h-3",
    redo: "M16 5l4 4-4 4M20 9H10a6 6 0 0 0 0 12h3",
    restore: "M4.5 12a7.5 7.5 0 1 0 2.4-5.5M4.5 4.5v4h4",
    copy: "M9 9h11v11H9zM5 15H4V4h11v1",
    download: "M12 4v11M7.5 11L12 15.5 16.5 11M5 19.5h14",
    plus: "M12 5v14M5 12h14",
    help: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM9.6 9.5a2.5 2.5 0 1 1 3.4 2.3c-.7.3-1 .8-1 1.5v.4M12 16.8v.3",
    link: "M10 14a4 4 0 0 0 6 .4l2.5-2.5a4 4 0 0 0-5.7-5.7L11.5 7.5M14 10a4 4 0 0 0-6-.4L5.5 12a4 4 0 0 0 5.7 5.7l1.3-1.3",
    send: "M5 12h13M12.5 6l6 6-6 6",
  };

  function icon(name, cls) {
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", "icon" + (cls ? " " + cls : ""));
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", ICONS[name] || ICONS.dot);
    svg.appendChild(path);
    return svg;
  }

  function button(label, options = {}) {
    const { kind = "soft", ico, onclick, title, disabled, small, type = "button" } = options;
    return h("button.btn.btn-" + kind + (small ? ".btn-sm" : ""), { type, onclick, disabled, title, "aria-label": title && !label ? title : null },
      ico ? icon(ico) : null, label ? h("span", label) : null);
  }

  function iconButton(name, title, onclick, extra = {}) {
    return h("button.iconbtn" + (extra.cls ? "." + extra.cls : ""), { type: "button", title, "aria-label": title, onclick, disabled: extra.disabled }, icon(name));
  }

  /* Capsule segmented control. items: [{value, label, ico, title}] */
  function segmented(items, value, onChange, options = {}) {
    const thumb = h("span.seg-thumb", { "aria-hidden": "true" });
    const root = h("div.seg" + (options.cls ? "." + options.cls : ""), { role: "radiogroup", "aria-label": options.label || "" }, thumb);
    let current = value;
    const buttons = items.map((item) => {
      const node = h("button.seg-item", {
        type: "button", role: "radio", title: item.title || null, "aria-label": item.label ? null : item.title,
        "data-value": item.value,
        onclick: () => { api.value = item.value; if (onChange) onChange(item.value); },
        onkeydown: (event) => {
          const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
          if (!step) return;
          event.preventDefault();
          const next = buttons[(buttons.indexOf(node) + step + buttons.length) % buttons.length];
          next.focus();
          next.click();
        },
      }, item.ico ? icon(item.ico) : null, item.label ? h("span", item.label) : null);
      root.appendChild(node);
      return node;
    });
    function place() {
      let active = null;
      buttons.forEach((node) => {
        const on = node.dataset.value === String(current);
        node.setAttribute("aria-checked", on ? "true" : "false");
        node.tabIndex = on ? 0 : -1;
        if (on) active = node;
      });
      if (!active) buttons[0].tabIndex = 0;
      thumb.style.opacity = active ? "1" : "0";
      if (active && active.offsetWidth) {
        thumb.style.width = active.offsetWidth + "px";
        thumb.style.height = active.offsetHeight + "px";
        thumb.style.transform = `translate(${active.offsetLeft}px, ${active.offsetTop}px)`;
      }
    }
    const api = root;
    Object.defineProperty(api, "value", { get: () => current, set: (next) => { current = next; place(); } });
    api.place = place;
    new ResizeObserver(place).observe(root);
    requestAnimationFrame(place);
    place();
    return api;
  }

  function toggle(label, checked, onChange) {
    const input = h("input", { type: "checkbox", checked, onchange: () => onChange && onChange(input.checked) });
    const node = h("label.switch", input, h("span.track", h("span.knob")), h("span.switch-label", label));
    node.input = input;
    return node;
  }

  /* ⓘ: the explanation only appears when asked for (click, Enter or Space; again or Esc puts it away).
   * text: one string, or a list with one line each.  about: what it explains, for screen readers. */
  function hint(text, about) {
    const lines = (Array.isArray(text) ? text : [text]).filter(Boolean);
    if (!lines.length) return null;
    return h("button.hint", {
      type: "button", "aria-label": about ? "说明：" + about : "说明", title: "说明", "aria-expanded": "false",
      onclick: (event) => { event.preventDefault(); event.stopPropagation(); popover(event.currentTarget, lines.map((line) => h("p", line))); },
    }, icon("info"));
  }

  /* A heading or label with its explanation behind ⓘ. */
  function titled(spec, title, text) {
    return h("div.with-hint", h(spec, title), hint(text, title));
  }

  let openPop = null;
  function closePopover() {
    if (!openPop) return;
    const inside = openPop.node.contains(document.activeElement);
    openPop.node.remove();
    if (inside && openPop.anchor.isConnected) openPop.anchor.focus({ preventScroll: true });
    openPop.watch.disconnect();
    openPop.anchor.setAttribute("aria-expanded", "false");
    openPop.anchor.removeAttribute("aria-describedby");
    openPop = null;
  }

  function popover(anchor, content, cls) {
    const same = openPop && openPop.anchor === anchor;
    closePopover();
    if (same) return;
    const opener = document.activeElement;
    const node = h("div.popover" + (cls ? "." + cls : ""), { id: "popover", role: "status" }, content);
    document.body.appendChild(node);
    const box = anchor.getBoundingClientRect();
    const size = node.getBoundingClientRect();
    const left = Math.max(12, Math.min(box.left - 12, window.innerWidth - size.width - 12));
    const below = box.bottom + 8 + size.height < window.innerHeight;
    node.style.left = left + "px";
    node.style.top = Math.max(12, below ? box.bottom + 8 : box.top - size.height - 8) + "px";
    anchor.setAttribute("aria-expanded", "true");
    anchor.setAttribute("aria-describedby", "popover");
    const watch = new MutationObserver(() => { if (!anchor.isConnected) closePopover(); });  // its button was drawn anew
    watch.observe(document.body, { childList: true, subtree: true });
    openPop = { node, anchor, watch, top: box.top };
    const first = node.querySelector("button:not(:disabled)");  // a menu: the keyboard goes on inside it, and back when it closes
    if (first && opener === anchor) first.focus({ preventScroll: true });
  }

  for (const type of ["pointerdown", "focusin"]) {  // a click elsewhere, or the keyboard moved on
    document.addEventListener(type, (event) => {
      if (openPop && !openPop.node.contains(event.target) && !openPop.anchor.contains(event.target)) closePopover();
    }, true);
  }
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") closePopover(); });
  window.addEventListener("resize", closePopover);
  document.addEventListener("scroll", () => {  // it does not move along with its button
    if (openPop && Math.abs(openPop.anchor.getBoundingClientRect().top - openPop.top) > 4) closePopover();
  }, true);

  let toastBox = null;
  function toast(text, tone = "info") {
    if (!toastBox) {
      toastBox = h("div.toasts", { role: "status", "aria-live": "polite" });
      document.body.appendChild(toastBox);
    }
    const ico = tone === "ok" ? "checkCircle" : tone === "bad" ? "alert" : "info";
    const node = h("div.toast.tone-" + tone, icon(ico), h("span", RV.zh(text)));
    toastBox.appendChild(node);
    while (toastBox.children.length > 3) toastBox.firstChild.remove();
    setTimeout(() => node.remove(), tone === "bad" ? 7000 : 3800);
  }

  /* In-page confirm dialog; resolves true / false. */
  function confirmBox({ title, body, ok = "确定", cancel = "取消", danger = false }) {
    return new Promise((resolve) => {
      const previous = document.activeElement;
      const done = (value) => { layer.remove(); if (previous && previous.focus) previous.focus(); resolve(value); };
      const cancelButton = cancel ? button(cancel, { kind: "soft", onclick: () => done(false) }) : null;
      const okButton = button(ok, { kind: danger ? "danger" : "primary", onclick: () => done(true) });
      const dialog = h("div.dialog", { role: "alertdialog", "aria-modal": "true", "aria-label": title },
        h("h2", title), h("p", body), h("div.dialog-actions", cancelButton, okButton));
      const layer = h("div.overlay", {
        onkeydown: (event) => {
          if (event.key === "Escape") done(false);
          if (event.key === "Tab") {
            const list = [cancelButton, okButton].filter(Boolean);
            const at = list.indexOf(document.activeElement);
            event.preventDefault();
            list[(at + (event.shiftKey ? -1 : 1) + list.length) % list.length].focus();
          }
        },
      }, dialog);
      document.body.appendChild(layer);
      (cancelButton || okButton).focus();
    });
  }

  /* A button that shows "waiting" then "done" around an async action. */
  async function busy(node, action, doneText) {
    const label = node.querySelector("span");
    const original = label ? label.textContent : "";
    node.classList.add("is-busy");
    node.disabled = true;
    let result;
    try {
      result = await action();
    } finally {
      node.classList.remove("is-busy");
      node.disabled = false;
    }
    if (result !== false && doneText && label) {
      label.textContent = doneText;
      node.classList.add("is-done");
      setTimeout(() => { label.textContent = original; node.classList.remove("is-done"); }, 1600);
    }
    return result;
  }

  /* Big number whose digits roll to the new value. */
  function rolling(initial, cls) {
    const node = h("span.roll" + (cls ? "." + cls : ""), { role: "img" });
    let shape = "";
    let columns = [];
    node.update = (value) => {
      const text = String(value);
      node.setAttribute("aria-label", text);
      const nextShape = text.replace(/\d/g, "0");
      if (nextShape !== shape) {
        shape = nextShape;
        columns = [];
        clear(node);
        Array.from(text).forEach((char) => {
          if (/\d/.test(char)) {
            const strip = h("span.roll-strip", Array.from({ length: 10 }, (_, digit) => h("span", String(digit))));
            columns.push(strip);
            node.appendChild(h("span.roll-col", { "aria-hidden": "true" }, strip));
          } else node.appendChild(h("span.roll-char", { "aria-hidden": "true" }, char));
        });
      }
      let at = 0;
      Array.from(text).forEach((char) => {
        if (/\d/.test(char)) columns[at++].style.transform = `translateY(${-10 * Number(char)}%)`;
      });
    };
    node.update(initial);
    return node;
  }

  function formatSize(bytes) {
    if (bytes === null || bytes === undefined) return "";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1048576) return (bytes / 1024).toFixed(bytes < 10240 ? 1 : 0) + " KB";
    return (bytes / 1048576).toFixed(1) + " MB";
  }

  function formatNumber(value) {
    return Number(value || 0).toLocaleString("en-US");
  }

  function formatDuration(seconds) {
    const value = Math.max(0, Math.round(seconds));
    if (value < 60) return value + " 秒";
    if (value < 3600) return Math.floor(value / 60) + " 分 " + (value % 60 ? (value % 60) + " 秒" : "");
    return Math.floor(value / 3600) + " 小时 " + Math.round((value % 3600) / 60) + " 分";
  }

  Object.assign(RV, { h, clear, set, icon, button, iconButton, segmented, toggle, hint, titled, popover, closePopover, toast, confirmBox, busy, rolling, formatSize, formatNumber, formatDuration });
})();
