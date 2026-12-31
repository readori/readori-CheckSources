"use strict";

/* The finished page of a run (also used by 历史报告).  Reads validation_report.json as the engine writes it:
 * {summary:{uniqueSourceGroups, sourceGroupsPassed, appVerdicts, ...}, results:[detail], passedSources} */
(function () {
  const RV = window.RV;
  const { h, set, clear, icon, button, segmented, formatNumber } = RV;
  const ROW = 56;

  /* needle in failureReason (lower case) -> [group, plain explanation]; order matters, like failure_group_zh. */
  const REASONS = [
    // the first three: reports from before R339, and sources for downloads
    ["explore detail failed", "网站失效", "发现页能列出书，但书籍详情页打不开。"],
    ["explore toc failed", "发现目录失效", "从发现页进去的书，目录取不到章节。"],
    ["explore content failed", "发现正文失效", "从发现页进去的书，正文是空的。"],
    ["no search/explore result", "搜索失效", "搜索和发现都没有找到任何书。"],
    ["explore failed", "发现失效", "发现页没能打开，或没有结果。"],
    ["detail failed", "网站失效", "能搜到书，但书籍详情页打不开或认不出书名。"],
    ["toc failed", "目录失效", "详情页正常，但目录里取不到章节。"],
    ["content failed", "正文失效", "目录正常，但章节正文取不到。"],
    ["content rule empty", "正文失效", "目录正常，但正文规则取出来是空的。"],
    ["js error", "脚本出错", "书源里的脚本运行出错。"],
    ["webview/paid content", "需要登录/验证", "正文要靠网页渲染或付费才能看到。"],
    ["interactive verification required", "需要登录/验证", "网站要求先完成验证，自动检查过不去。"],
    ["app import rejects source", "App 导入拒绝", "Readori 导入时就会拒绝这个书源。"],
    ["missing search/explore rule", "缺少规则", "书源里没有搜索入口，也没有发现入口。"],
    ["connectivity failed", "网站失效", "网站连不上。"],
    ["invalid base url", "书源地址无效", "书源地址不是一个有效的网址。"],
    ["disabled", "书源已停用", "书源本身是停用状态，没有检查。"],
    ["download-only source", "文件类书源", "只提供文件下载，不能在线阅读。"],
    ["exception", "校验异常", "检查这个书源时程序出错了。"],
  ];

  const LARGE_PAGE = "网页超过 2 MB，App 校验会报网站失效，阅读不受影响";

  const DISCOVERY = {
    "发现失效": "发现页打不开、没有结果，或从发现页进去的书打不开详情页。",
    "发现目录失效": "从发现页进去的书，目录取不到章节。",
    "发现正文失效": "从发现页进去的书，正文取不到。",
  };

  function readable(item) {
    const failure = item.discoveryFailure || {};
    const group = failure.group || item.failureGroup || "发现失效";
    const keys = item.appOnlyReasons || [];
    if (failure.appOnly) {
      return { verdict: "readable", group, note: "可以正常阅读，发现以 App 为准", text: "搜索、详情、目录、正文都正常，可以搜索和阅读。发现以 App 为准："
        + (keys.includes("largePage") ? LARGE_PAGE : "电脑端判断不了 App 里能不能用") + "。" };
    }
    return { verdict: "readable", group, note: "可以正常阅读，只有发现出错", text: ["搜索、详情、目录、正文都正常，可以搜索和阅读；只有发现出错。",
      failure.unfinished ? "发现没检查完时间就到了，可能只是网站慢。" : DISCOVERY[group] || "",
      failure.login ? "可能需要登录（搜索时请求过登录或验证窗口）。" : "",
      keys.length ? "发现这部分电脑端判断不了，以 App 为准。" : ""].join("") };
  }

  /* what does not change the verdict but is worth knowing: another search word found the book, the table of contents looks incomplete */
  function classify(item) {
    const result = judge(item);
    const notes = [item.searchNote, item.tocNote, item.contentNote].filter(Boolean).map((note) => note + "。").join("");
    return notes ? { ...result, text: result.text + notes, note: result.note || (result.verdict === "pass" ? item.tocNote || item.contentNote || "" : "") } : result;
  }

  function judge(item) {
    const verdict = item.appVerdict || (item.ok ? "pass" : "invalid");
    if (verdict === "readable") return readable(item);
    const raw = String(item.failureReason || "");
    const low = raw.toLowerCase();
    if (verdict === "pass") return { verdict, group: "", text: "搜索、详情、目录、正文都能用。" };
    if (verdict === "timeout" || low.includes("timeout")) {
      return { verdict: "timeout", group: "校验超时", text: "超过 App 的时间上限还没测完，App 里多半也会超时。" + (item.hint ? item.hint + "。" : "网站偶尔变慢时，可以再验证一次。") };
    }
    let found = low.startsWith("network error") ? ["", "网站失效", "网站连不上，或返回了错误。"] : REASONS.find((entry) => low.includes(entry[0]));
    if (item.failureGroup) found = ["", String(item.failureGroup), found ? found[2] : "没有通过检查。"];
    if (verdict === "needsAppCheck") {
      const why = { webView: "规则要用网页渲染，电脑端拿不到渲染后的页面。", tlsChain: "网站的证书链不完整，iPhone 会自动补全，电脑端不会。", blankRule: "没有写书籍列表规则，App 会自己去猜，电脑端不猜。", blocked: "网站拒绝了电脑端的访问或要求验证，手机上的结果可能不同。", largePage: LARGE_PAGE + "。", longHtml: "网页超过 512K 字符，App 校验时规则只看前面这一段，结果可能不同，阅读不受影响。", longRegex: "正则要处理的内容太长，App 校验时只看前面一段，结果可能不同，阅读不受影响。", regexSyntax: "规则里有一条正则用了电脑端没有的写法，电脑无法判断。", lateRecheck: "第一次检查超时，复查才通过。一批里超时的太多时，App 只复查前 60 个、共 180 秒，可能仍显示超时；在 App 里单独校验它可以通过。", noEntry: "没有搜索和发现入口：App 不会报错，但也搜不到、逛不了书。" };
      const keys = item.appOnlyReasons || [];
      const next = keys.length && keys.every((key) => ["largePage", "noEntry", "lateRecheck"].includes(key)) ? "" : "请在 App 里校验这个书源。";
      return { verdict, group: "需在 App 确认", note: keys.includes("largePage") ? LARGE_PAGE : "", text: keys.map((key) => why[key] || "").join("") + next };
    }
    if (verdict === "needsInteraction") return { verdict, group: "需要登录/验证", text: found ? found[2] : "网站要求登录或完成验证，自动检查过不去。" };
    return { verdict, group: found ? found[1] : "其他原因", text: (found ? found[2] : "没有通过检查" + (raw ? "（" + raw + "）" : "") + "。") + (item.hint ? item.hint + "。" : "") };
  }

  const VERDICT = {
    pass: { label: "通过", icon: "checkCircle", tone: "ok", bucket: "pass" },
    readable: { label: "可以阅读，发现失效", icon: "book", tone: "warn", bucket: "read" },
    invalid: { label: "未通过", icon: "xCircle", tone: "bad", bucket: "fail" },
    timeout: { label: "超时", icon: "clock", tone: "bad", bucket: "fail" },
    needsInteraction: { label: "需登录或验证", icon: "lock", tone: "warn", bucket: "need" },
    needsAppCheck: { label: "需在 App 确认", icon: "info", tone: "warn", bucket: "need" },
  };
  RV.VERDICT = VERDICT;

  const STAGES = [["search", "搜索"], ["detail", "详情"], ["toc", "目录"], ["content", "正文"]];

  function stageRow(item, verdict) {
    let broken = false;
    return h("ol.stages4" + (verdict === "readable" ? ".has-discovery" : ""), STAGES.map(([key, label]) => {
      const ok = !!(item.stages && item.stages[key]);
      let tone = "ok";
      let state = "通过";
      let ico = "check";
      if (!ok) {
        if (broken) { tone = "skip"; state = "未检查"; ico = "dot"; }
        else {
          const open = verdict === "needsInteraction" || verdict === "needsAppCheck";
          tone = open ? "warn" : "bad";
          state = verdict === "timeout" ? "超时" : verdict === "needsInteraction" ? "被拦下" : open ? "待确认" : "没通过";
          ico = verdict === "needsInteraction" ? "lock" : open ? "info" : verdict === "timeout" ? "clock" : "x";
          broken = true;
        }
      }
      return h("li.stage4.tone-" + tone, h("span.stage4-mark", icon(ico)), h("span", h("strong", label), h("small", state)));
    }), verdict === "readable" ? h("li.stage4.tone-warn", h("span.stage4-mark", icon("alert")), h("span", h("strong", "发现"), h("small", (item.discoveryFailure || {}).appOnly ? "以 App 为准" : "没通过"))) : null);
  }

  function facts(item) {
    const list = [];
    if (item.detailBookName) list.push(["样本书", item.detailBookName + (item.detailBookAuthor ? " · " + item.detailBookAuthor : "")]);
    if (item.tocUniqueChapterCount) list.push(["章节", formatNumber(item.tocUniqueChapterCount) + " 章"]);
    if (item.firstChapterTitle) list.push(["首章", item.firstChapterTitle]);
    if (item.contentPreviewChars) list.push(["正文字数", formatNumber(item.contentPreviewChars)]);
    if (item.stabilityPassCount > 1) list.push(["连续通过", item.stabilityPassCount + " 轮"]);
    if (!list.length && item.error) list.push(["详细信息", RV.zh(item.error).slice(0, 180)]);
    return h("dl.facts", list.slice(0, 4).map(([k, v]) => h("div", h("dt", k), h("dd", v))));
  }

  /* options: {report, runDir, inputPath, pickInput, state, title, meta, leading, actions} -> {node, destroy}
   * state: an object the caller keeps; filter, search, open row and scroll position come back from it. */
  RV.reportView = function reportView(options) {
    const report = options.report || {};
    const summary = report.summary || {};
    const results = (report.results || []).map((item) => ({ item, info: classify(item) }));
    const counts = { pass: 0, read: 0, fail: 0, need: 0, app: 0 };
    const groups = new Map();
    results.forEach(({ info }) => {
      const bucket = (VERDICT[info.verdict] || VERDICT.invalid).bucket;
      counts[bucket] += 1;
      if (info.verdict === "needsAppCheck") counts.app += 1;
      if (bucket === "fail") groups.set(info.group, (groups.get(info.group) || 0) + 1);
    });
    const total = results.length;
    const kept = options.state || {};
    let filter = kept.filter || "all";
    let group = kept.group || "";
    let needle = kept.needle || "";
    let shown = results;
    let expanded = -1;
    let restored = false;
    let extra = 0;
    const nodes = new Map();

    const big = (label, value, tone, ico, key, foot) => h("button.bignum.tone-" + tone, { type: "button", onclick: () => { group = ""; pick(filter === key ? "all" : key); } },
      h("span.bignum-head", icon(ico), h("span", label)), h("span.bignum-value", formatNumber(value)),
      h("span.bignum-foot", foot || (total ? Math.round((value / total) * 100) + "%" : "0%")));

    const meter = h("div.meter", { role: "img", "aria-label": `通过 ${counts.pass}，可以阅读但发现失效 ${counts.read}，需登录或在 App 确认 ${counts.need}，未通过 ${counts.fail}` },
      [["ok", counts.pass], ["read", counts.read], ["bad", counts.fail], ["warn", counts.need]].map(([tone, value]) => {
        const part = h("span.tone-" + tone);
        part.style.flexGrow = String(value);
        part.style.display = value ? "" : "none";
        return part;
      }));

    const top = Array.from(groups.entries()).sort((a, b) => b[1] - a[1]).slice(0, 5);
    const most = top.length ? top[0][1] : 1;
    const bars = h("div.reasons", top.map(([name, value]) => {
      const fill = h("span.reason-fill");
      fill.style.transform = `scaleX(${value / most})`;
      return h("button.reason", { type: "button", "data-group": name, "aria-pressed": "false", onclick: () => { group = group === name ? "" : name; pick(group ? "fail" : "all"); if (group) RV.main().scrollTop = listPanel.offsetTop - 8; render(); } },
        h("span.reason-name", name), h("span.reason-track", fill), h("span.reason-count", formatNumber(value)));
    }));

    const search = h("input.input", { type: "search", placeholder: "搜名称或网址", "aria-label": "搜索书源", value: needle, oninput: (event) => { needle = event.target.value.trim().toLowerCase(); apply(); } });
    const seg = segmented([
      { value: "all", label: "全部" }, { value: "pass", label: "通过" }, { value: "read", label: "发现失效" }, { value: "fail", label: "未通过" }, { value: "need", label: "需确认" },
    ], filter, (value) => { group = ""; pick(value); }, { label: "按结果筛选" });
    const countLabel = h("span.list-count", { role: "status", "aria-live": "polite" });
    const groupChip = h("button.chip.chip-clear", { type: "button", onclick: () => { group = ""; pick("all"); } });
    const list = h("div.vlist", { role: "list" });
    const empty = h("div.empty", icon("search"), h("p", "没有符合条件的书源"));
    empty.hidden = true;

    function pick(value) {
      filter = value;
      seg.value = value;
      apply();
      const main = RV.main();
      const top = listPanel.offsetTop - 8;
      if (main.scrollTop > top) main.scrollTop = top;
    }

    function apply() {
      shown = results.filter(({ item, info }) => {
        if (filter !== "all" && (VERDICT[info.verdict] || VERDICT.invalid).bucket !== filter) return false;
        if (group && info.group !== group) return false;
        if (needle && !(String(item.bookSourceName).toLowerCase().includes(needle) || String(item.bookSourceUrl).toLowerCase().includes(needle))) return false;
        return true;
      });
      expanded = -1;
      extra = 0;
      Object.assign(kept, { filter, group, needle, expanded });
      nodes.forEach((node) => node.remove());
      nodes.clear();
      countLabel.textContent = formatNumber(shown.length) + " 个";
      groupChip.hidden = !group;
      set(groupChip, h("span", group), icon("x"));
      bars.querySelectorAll(".reason").forEach((node) => node.setAttribute("aria-pressed", node.dataset.group === group ? "true" : "false"));
      empty.hidden = shown.length > 0;
      render();
    }

    function row(index) {
      const { item, info } = shown[index];
      const meta = VERDICT[info.verdict] || VERDICT.invalid;
      const open = index === expanded;
      const head = h("button.row-head", {
        type: "button", "aria-expanded": open ? "true" : "false",
        onclick: () => toggleRow(index),
        onkeydown: (event) => {
          const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
          if (!step) return;
          event.preventDefault();
          focusRow(index + step);
        },
      },
        h("span.row-icon.tone-" + meta.tone, icon(meta.icon)),
        h("span.row-name", h("strong", item.bookSourceName || "（无名）"), h("small", [info.note, item.bookSourceUrl].filter(Boolean).join(" · "))),
        h("span.row-verdict.tone-" + meta.tone, info.group && (meta.bucket === "fail" || meta.bucket === "read") ? info.group : meta.label),
        h("span.row-time", item.responseTimeMs ? (item.responseTimeMs / 1000).toFixed(1) + " 秒" : "—"),
        icon("chevronRight", "row-caret"));
      const node = h("div.row" + (open ? ".is-open" : ""), { role: "listitem" }, head);
      if (open) {
        node.appendChild(h("div.row-body",
          h("p.row-why", info.text),
          stageRow(item, info.verdict),
          h("div.row-foot", facts(item), meta.bucket !== "pass" && options.runDir ? button("修复这一个", {
            ico: "restore", small: true, onclick: () => RV.repair.ask(options, item.bookSourceUrl),
          }) : null, button("在工作台打开", {
            ico: "wrench", small: true,
            onclick: async () => {
              const path = options.inputPath || (options.pickInput ? ((await options.pickInput()) || {}).path : "");
              if (path) RV.go("workbench", { path, url: item.bookSourceUrl, name: item.bookSourceName });
            },
          }))));
      }
      return node;
    }

    function toggleRow(index) {
      const previous = expanded;
      expanded = expanded === index ? -1 : index;
      kept.expanded = expanded;
      extra = 0;
      [previous, index].forEach((at) => {
        if (nodes.has(at)) { nodes.get(at).remove(); nodes.delete(at); }
      });
      render();
      const node = nodes.get(index);
      if (node) node.firstChild.focus({ preventScroll: true });
    }

    function focusRow(index) {
      if (index < 0 || index >= shown.length) return;
      const main = RV.main();
      const at = listOffset() + index * ROW + (expanded >= 0 && index > expanded ? extra : 0);
      if (at < main.scrollTop + 64) main.scrollTop = at - 64;
      if (at + ROW > main.scrollTop + main.clientHeight) main.scrollTop = at + ROW - main.clientHeight + 8;
      render();
      if (nodes.has(index)) nodes.get(index).firstChild.focus({ preventScroll: true });
    }

    function listOffset() {
      const main = RV.main();
      return list.getBoundingClientRect().top - main.getBoundingClientRect().top + main.scrollTop;
    }

    function place(node, index) {
      node.style.top = index * ROW + (expanded >= 0 && index > expanded ? extra : 0) + "px";
    }

    function render() {
      const main = RV.main();
      if (!main || !list.isConnected) return;
      const from = main.scrollTop - listOffset();
      let first = Math.max(0, Math.floor((from - (expanded >= 0 ? extra : 0)) / ROW) - 6);
      const last = Math.min(shown.length - 1, Math.ceil((from + main.clientHeight) / ROW) + 6);
      first = Math.min(first, Math.max(0, last));
      nodes.forEach((node, index) => {
        if ((index < first || index > last) && !node.contains(document.activeElement)) { node.remove(); nodes.delete(index); }
      });
      for (let index = first; index <= last && index < shown.length; index += 1) {
        if (!nodes.has(index)) {
          const node = row(index);
          nodes.set(index, node);
          list.appendChild(node);
        }
      }
      if (expanded >= 0 && nodes.has(expanded)) extra = nodes.get(expanded).offsetHeight - ROW;
      nodes.forEach(place);
      list.style.height = shown.length * ROW + extra + "px";
    }

    const listPanel = h("section.panel.list-panel", { "aria-label": "书源结果" },
      h("div.list-tools", h("label.searchbox", icon("search"), search), seg, groupChip, countLabel),
      list, empty);

    const node = h("div.report",
      h("header.page-head", options.leading || null, h("div.page-titles", h("h1", options.title), h("p.sub", options.meta)),
        h("div.head-actions", counts.read + counts.fail + counts.need && options.runDir
          ? button(`修复书源（${formatNumber(counts.read + counts.fail + counts.need)}）`, { kind: "primary", ico: "restore", onclick: () => RV.repair.ask(options) })
          : null, options.actions)),
      h("section.panel.overview", { "aria-label": "总体结果" },
        h("div.bignums",
          big("通过", counts.pass, "ok", "checkCircle", "pass"),
          big("可以阅读，发现失效", counts.read, "warn", "book", "read"),
          big("未通过", counts.fail, "bad", "xCircle", "fail"),
          big("需登录或在 App 确认", counts.need, "warn", "lock", "need",
            counts.need ? `App 确认 ${formatNumber(counts.app)} · 登录或验证 ${formatNumber(counts.need - counts.app)}` : "")),
        meter),
      top.length ? h("section.panel.reasons-panel", h("h2", "没通过的原因"), bars) : null,
      listPanel);

    const main = RV.main();
    let pending = false;
    const saved = { expanded: kept.expanded, scroll: kept.scroll };
    /* Put the page back the way it was left, once the list is on screen. */
    function restore() {
      if (restored || !list.isConnected) return;
      if (saved.expanded >= 0 && saved.expanded < shown.length) { expanded = saved.expanded; kept.expanded = expanded; }
      nodes.forEach((node) => node.remove());
      nodes.clear();
      render();
      if (saved.scroll) main.scrollTop = saved.scroll;
      restored = true;
      render();
    }
    const onScroll = () => {
      if (restored && list.isConnected) kept.scroll = main.scrollTop;
      if (pending) return;
      pending = true;
      requestAnimationFrame(() => { pending = false; render(); });
    };
    main.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", onScroll);
    apply();
    requestAnimationFrame(() => { restore(); render(); });
    setTimeout(() => { restore(); render(); }, 60);

    return {
      node,
      render,
      expand(index) { toggleRow(index); },
      total,
      destroy() {
        if (restored && list.isConnected) kept.scroll = main.scrollTop;
        main.removeEventListener("scroll", onScroll);
        window.removeEventListener("resize", onScroll);
      },
    };
  };

  RV.clearNode = clear;
})();
