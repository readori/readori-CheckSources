"use strict";

/*
 * DEVELOPMENT ONLY - a fake backend for the page, never part of a release build.
 *   index.html?mock=1                      click through with made-up data
 *   index.html?mock=1&scene=done&theme=dark   jump straight to a state (used for screenshots)
 * Every name and address is invented (example.test).
 */
(function () {
  const RV = window.RV;
  const query = new URLSearchParams(location.search);
  const scene = query.get("scene") || "";
  const queue = [];
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const push = (event) => queue.push(event);

  const FIRST = ["青松", "云栖", "墨池", "远山", "松风", "竹间", "半亩", "南窗", "长亭", "孤灯", "晴川", "星野", "停云", "拾页", "望舒", "听雨", "归棹", "鹿鸣", "白鹭", "寒潭"];
  const LAST = ["书屋", "文库", "阁", "小说网", "书社", "读书台", "藏书楼", "书舍"];
  const BOOKS = ["山海旧事", "灯下长夜", "雾岛来信", "九月的渡口", "纸上江湖", "春山外"];
  const name = (index) => FIRST[index % FIRST.length] + LAST[(index * 7 + Math.floor(index / 20)) % LAST.length] + (index >= 160 ? " " + (Math.floor(index / 160) + 1) : "");
  const url = (index) => `https://s${String(index + 1).padStart(4, "0")}.example.test`;

  const FAILS = [
    ["no search/explore result", "invalid", 0], ["detail failed", "invalid", 1], ["toc failed", "invalid", 2],
    ["content failed", "invalid", 3], ["full-validation timeout", "timeout", 1], ["network error: connect", "invalid", 0],
    ["no search/explore result", "invalid", 0], ["js error", "invalid", 0], ["toc failed", "invalid", 2],
  ];

  function detail(index) {
    const roll = (index * 37 + 11) % 100;
    let verdict = "pass";
    let reason = "";
    let passed = 4;
    if (roll >= 50 && roll < 58) { verdict = "readable"; reason = "explore failed"; }
    else if (roll >= 58 && roll < 66) { verdict = "needsInteraction"; reason = "interactive verification required"; passed = 0; }
    else if (roll >= 66) { const fail = FAILS[(index * 13 + roll) % FAILS.length]; reason = fail[0]; verdict = fail[1]; passed = fail[2]; }
    const keys = ["search", "detail", "toc", "content"];
    const book = BOOKS[index % BOOKS.length];
    return {
      bookSourceName: name(index), bookSourceUrl: url(index), ok: verdict === "pass", appVerdict: verdict, failureReason: reason,
      stages: Object.fromEntries(keys.map((key, at) => [key, at < passed])),
      detailBookName: passed > 1 ? book : "", detailBookAuthor: passed > 1 ? "林间客" : "",
      tocUniqueChapterCount: passed > 2 ? 120 + (index % 900) : 0, firstChapterTitle: passed > 2 ? "第一章 起风了" : "",
      contentPreviewChars: passed > 3 ? 2100 + (index % 1500) : 0, stabilityPassCount: verdict === "pass" ? 1 : 0,
      responseTimeMs: verdict === "timeout" ? 30000 : 600 + ((index * 271) % 7000), pipelineStage: "full-validation",
      error: reason ? "made-up detail for the demo" : "",
      discoveryFailure: verdict === "readable" ? { group: "发现失效", cause: "发现失效", reason, unfinished: false, login: false } : undefined,
    };
  }

  function report(count) {
    const results = Array.from({ length: count }, (_, index) => detail(index));
    const verdicts = { pass: 0, readable: 0, invalid: 0, needsInteraction: 0, timeout: 0 };
    results.forEach((item) => (verdicts[item.appVerdict] += 1));
    return {
      summary: {
        uniqueSourceGroups: count, sourceGroupsPassed: verdicts.pass, passed: verdicts.pass, readable: verdicts.readable, failed: count - verdicts.pass - verdicts.readable,
        totalRecordsLoaded: count + 38, appVerdicts: verdicts,
        inputFiles: ["C:\\demo\\我的书源合集.json"],
      },
      results, passedSources: [],
    };
  }

  const INPUT = { path: "C:\\demo\\我的书源合集.json", kind: "file", name: "我的书源合集.json", count: 1038, size: 2516582 };
  const INPUT2 = { path: "C:\\demo\\备份书源", kind: "folder", name: "备份书源", count: 214, size: 486400 };
  const INPUT3 = { path: "C:\\demo\\试验.json", kind: "file", name: "试验.json", count: 12, size: 18200 };

  let settings = {
    theme: query.get("theme") || "system", recent: [INPUT, INPUT2, INPUT3], preset: "standard",
    outputDir: "D:\\书源验证\\output",
  };

  /* ---- batch ---------------------------------------------------------------------------------------------- */
  let batchTimer = null;
  const line = (text) => push({ ch: "batch", type: "line", line: text + "\n" });
  async function batch(mode) {
    line("Loaded 1038 records from 1 file(s), 1000 unique source URLs (962 canonical sites; deduped by site + rule fingerprint).");
    line("按最新版 App 判定");
    line("Pipeline dedupe: 1000 unique source groups (canonical site + rule fingerprint).");
    if (mode === "quick") return;
    if (mode === "fail") {
      line("Progress: 120/1000, passed=84, stage=quick-scan");
      line("Traceback (most recent call last):");
      line('  File "validate_source_packages.py", in run_parallel_stage');
      line("OSError: [Errno 28] No space left on device");
      await sleep(200);
      push({ ch: "batch", type: "exit", code: 1 });
      return;
    }
    line("Progress: 1000/1000, passed=742, stage=quick-scan");
    line("Pipeline quick-scan: 742/1000 passed; timeout=8s, timedOut=21.");
    line("Progress: 430/742, passed=351, stage=full-validation");
    if (mode === "finish") {
      line("Progress: 742/742, passed=600, stage=full-validation");
      line("Pipeline full-validation: 600/742 passed; timeout=30s, timedOut=9.");
      line("Wrote validation report (1000 entries) to D:\\书源验证\\output\\validation_report.json");
      await sleep(300);
      push({ ch: "batch", type: "exit", code: 0 });
    }
  }

  /* ---- rpc ------------------------------------------------------------------------------------------------ */
  const sources = [];
  const docs = [];
  function makeSource(index) {
    return {
      bookSourceName: name(index), bookSourceUrl: url(index), bookSourceType: 0, bookSourceGroup: index % 3 ? "小说" : index % 2 ? "常用,小说" : "常用", customTag: query.has("tags") && index % 2 ? (index % 5 ? "收藏" : "✅ 验证通过") : undefined, enabled: index % 17 !== 5,
      searchUrl: "/search?q={{key}}&page={{page}}",
      ruleSearch: { checkKeyWord: "山海", bookList: "class.result-list@tag.li", name: "tag.h3@text", author: "class.author@text", bookUrl: "tag.a.0@href", coverUrl: "tag.img@src", intro: "class.desc@text" },
      ruleBookInfo: { name: "tag.h1@text", author: "id.info@tag.p.0@text", tocUrl: "text.查看目录@href" },
      ruleToc: { chapterList: "id.chapter-list@tag.a", chapterName: "text", chapterUrl: "href" },
      ruleContent: { content: "id.content@textNodes", replaceRegex: "##本章未完.*" },
    };
  }
  const get = (obj, path) => path.split(".").reduce((at, part) => (at ? at[part] : undefined), obj);
  function put(obj, path, value) {
    const parts = path.split(".");
    let at = obj;
    parts.slice(0, -1).forEach((part) => (at = at[part] = at[part] || {}));
    at[parts[parts.length - 1]] = value;
  }
  const clone = (value) => JSON.parse(JSON.stringify(value));

  function docState(key) {
    const doc = docs[Number(key.slice(1))];
    const diff = doc.changes.map((change) => ({ path: change.path, old: change.old, new: get(doc.working, change.path) }));
    return {
      sourceKey: key, working: clone(doc.working), view: clone(doc.working), changed: JSON.stringify(doc.working) !== JSON.stringify(doc.original), canUndo: diff.length > 0, canRedo: false, diff, changes: [],
      unified: diff.length ? "--- 导入时\n+++ 现在\n" + diff.map((d) => `-  "${d.path}": "${d.old}"\n+  "${d.path}": "${d.new}"`).join("\n") : "",
    };
  }

  function change(key, path, value) {
    const doc = docs[Number(key.slice(1))];
    if (!doc.changes.some((c) => c.path === path)) doc.changes.push({ path, old: get(doc.original, path) });
    put(doc.working, path, value);
  }

  let seq = 0;
  function ev(t, stage, kind, text, extra = {}) {
    const stamp = `[00:${String(Math.floor(t)).padStart(2, "0")}.${String(Math.round((t % 1) * 1000)).padStart(3, "0")}]`;
    return Object.assign({ seq: ++seq, t, stage, kind, state: 1, extra: false, raw_id: null, data: {}, text: text ? `${stamp} ${text}` : "" }, extra);
  }

  function debugEvents() {
    const base = url(0);
    return [
      ev(0.002, "", "info", "⇒开始搜索关键字:山海"),
      ev(0.01, "search", "begin", "︾开始解析搜索页"),
      ev(0.42, "search", "fetch", `≡获取成功:${base}/search?q=%E5%B1%B1%E6%B5%B7&page=1`, { raw_id: 1, status: 200, elapsed_ms: 408, url: base + "/search?q=%E5%B1%B1%E6%B5%B7&page=1", data: { size: 18342 } }),
      ev(0.45, "search", "list", "└列表大小:12"),
      ev(0.46, "search", "field", "┌获取书名\n└山海旧事"),
      ev(0.47, "search", "field", "┌获取作者\n└林间客"),
      ev(0.48, "search", "field", "┌获取详情页链接\n└" + base + "/book/1024"),
      ev(0.5, "search", "end", "︽搜索页解析完成", { state: 1000 }),
      ev(0.52, "info", "begin", "︾开始解析详情页"),
      ev(0.81, "info", "fetch", `≡获取成功:${base}/book/1024`, { raw_id: 2, status: 200, elapsed_ms: 282, url: base + "/book/1024", data: { size: 9210 } }),
      ev(0.83, "info", "field", "┌获取书名\n└山海旧事"),
      ev(0.84, "info", "warn", "⚠ 简介规则为空，已跳过", { kind: "warn" }),
      ev(0.86, "info", "end", "︽详情页解析完成", { state: 1000 }),
      ev(0.88, "toc", "begin", "︾开始解析目录页"),
      ev(1.2, "toc", "fetch", `≡获取成功:${base}/book/1024/chapters`, { raw_id: 3, status: 200, elapsed_ms: 305, url: base + "/book/1024/chapters", data: { size: 40210 } }),
      ev(1.23, "toc", "error", "└列表大小:0 —— 目录列表规则没有匹配到任何节点", { state: -1 }),
      ev(1.25, "", "verdict", "✗ 目录失效：toc failed", { state: -1 }),
    ];
  }

  const SUGGESTIONS = [
    { id: "g1", code: "F5", title: "目录列表改用新的容器", confidence: "高", preview_kind: "offline", apply_allowed: true,
      reason: "页面里章节链接现在放在 class 为 catalog 的列表里，原规则找的 id 已经不存在。",
      patch: [{ op: "set", path: "ruleToc.chapterList", old: "id.chapter-list@tag.a", new: "class.catalog@tag.a" }],
      _preview: null },
    { id: "g2", code: "F8", title: "搜索地址补上页码参数", confidence: "中", preview_kind: "online", apply_allowed: false,
      reason: "翻页时网站多要一个参数，需要联网确认。", patch: [{ op: "set", path: "searchUrl", old: "/search?q={{key}}", new: "/search?q={{key}}&page={{page}}" }] },
    { id: "g3", code: "F12", title: "网站可能换了域名", confidence: "低", preview_kind: "none", apply_allowed: false, reason: "只是提示，请自己确认。", patch: [] },
  ];

  const bodies = {
    1: "<!doctype html>\n<ul class=\"result-list\">\n  <li><h3>山海旧事</h3><span class=\"author\">林间客</span></li>\n</ul>",
    2: "<h1>山海旧事</h1>\n<div id=\"info\"><p>林间客</p></div>",
    3: "<ol class=\"catalog\">\n  <li><a href=\"/c/1\">第一章 起风了</a></li>\n  <li><a href=\"/c/2\">第二章 渡口</a></li>\n</ol>",
  };

  let running = null;

  function rpc(id, method, params) {
    const result = (value) => push({ ch: "rpc", type: "msg", message: { id, result: value } });
    const event = (value) => push({ ch: "rpc", type: "msg", message: { id, event: value } });
    const done = (value) => { running = null; push({ ch: "rpc", type: "msg", message: { id, done: value } }); };
    if (method === "load") {
      if (!params.append) { sources.length = 0; docs.length = 0; }
      const made = String(params.path).includes("made");
      const added = made ? 1 : 1000;
      for (let i = 0; i < added; i += 1) {
        const source = makeSource(i);  // what a file holds does not depend on what was loaded before it
        if (made) Object.assign(source, { bookSourceName: "示例小站", bookSourceUrl: "https://books.example.test" });
        if (window.RVMock.renamed) source.bookSourceName += "（改过）";
        sources.push(source);
        docs.push({ original: clone(source), working: clone(source), changes: [] });
      }
      const rows = sources.map((s, i) => ({ sourceKey: "s" + i, index: i, name: s.bookSourceName, url: s.bookSourceUrl, group: s.bookSourceGroup, enabled: s.enabled }));
      result({ sources: rows, count: rows.length, added });
    } else if (method === "edit") {
      const doc = docs[Number(params.sourceKey.slice(1))];
      if (params.op === "set") change(params.sourceKey, params.path, params.value);
      else if (params.op === "undo") { const last = doc.changes.pop(); if (last) put(doc.working, last.path, last.old); }
      else if (params.op === "restore" || params.op === "replace") {
        const before = doc.working;
        doc.working = params.op === "replace" ? JSON.parse(params.json) : clone(params.working);
        doc.changes.push({ path: "bookSourceComment", old: before.bookSourceComment, new: doc.working.bookSourceComment });
      }
      else if (params.op === "reset") { doc.working = clone(doc.original); doc.changes = []; }
      result(docState(params.sourceKey));
    } else if (method === "labels") {
      const count = (path) => {
        const names = new Map();
        docs.forEach((doc) => String(doc.working[path] || "").split(",").filter(Boolean).forEach((name) => names.set(name, (names.get(name) || 0) + 1)));
        return Array.from(names, ([name, many]) => ({ name, count: many, locked: name.includes("失效") || name === "✅ 验证通过" })).sort((a, b) => a.locked - b.locked);
      };
      result({ groups: count("bookSourceGroup"), tags: count("customTag"), statusNames: ["校验超时"], tagStatusWords: ["✅", "❌", "⚠", "超时"] });
    } else if (method === "relabel") {
      const changed = {};
      docs.forEach((doc, index) => {
        const key = "s" + index;
        [["bookSourceGroup", params.groups], ["customTag", params.tags]].forEach(([path, edits]) => {
          const now = String(doc.working[path] || "");
          const next = params.values ? ((params.values[key] || {})[path] === undefined ? now : params.values[key][path] || "")
            : Array.from(new Set(now.split(",").map((name) => (edits && name in edits ? edits[name] : name)).filter(Boolean))).join(",");
          if (next === now) return;
          change(key, path, next || undefined);
          (changed[key] = changed[key] || {})[path] = next || null;
        });
      });
      result({ changed, same: Object.keys(changed).filter((key) => !docState(key).changed) });
    } else if (method === "debug") {
      running = id;
      result({ started: true, kind: "debug" });
      const events = debugEvents();
      if (params.step) {
        events.slice(0, 8).forEach(event);
        event(ev(0.55, "search", "pause", "⏸ 请选择要继续调试的书籍（共 12 项）", { data: { what: "book", total: 12, choices: BOOKS.slice(0, 5).map((book, index) => ({ index, name: book, url: url(0) + "/book/" + (1024 + index) })) } }));
        return;
      }
      events.forEach(event);
      done({ status: "fail", ok: false, message: "目录失效：目录列表规则没有匹配到任何节点", eventCount: events.length, bookUrl: url(0) + "/book/1024", tocUrl: url(0) + "/book/1024/chapters",
        verdict: { verdict: "invalid", verdictZh: "失效", passed: false, responseTimeMs: 1250 }, raw: [] });
    } else if (method === "validate") {
      result({ started: true, kind: "validate" });
      debugEvents().forEach(event);
      done({ status: "fail", ok: false, message: "失效：toc failed（目录失效）", result: { verdict: "invalid", verdictZh: "失效", passed: false, responseTimeMs: 1630 } });
    } else if (method === "compare") {
      result({ started: true, kind: "compare" });
      done({ status: "pass", ok: true, message: "修复前：目录失效 → 修复后：可用", elapsedMs: { before: 1630, after: 2140 }, after: { passed: true, verdict: "pass", verdictZh: "可用", responseTimeMs: 2140 },
        rows: [["quick-scan", "快速扫描", true, true], ["search", "搜索", true, true], ["detail", "详情", true, true], ["toc", "目录", false, true], ["content", "正文", false, true], ["verdict", "结论", false, true]]
          .map(([stage, label, before, after]) => ({ stage, label, before, after, change: !before && after ? "improved" : "" })) });
    } else if (method === "suggest") result({ suggestions: clone(SUGGESTIONS) });
    else if (method === "preview") result({ ok: true, summary: "在保存的目录页上匹配到 248 章，第一章「第一章 起风了」。", apply_allowed: true });
    else if (method === "apply_suggestion") {
      const item = SUGGESTIONS.find((s) => s.id === params.suggestionId);
      item.patch.forEach((op) => change(params.sourceKey, op.path, op.new));
      result(docState(params.sourceKey));
    } else if (method === "raw_get") {
      const entry = debugEvents().find((e) => e.raw_id === params.rawId) || {};
      result({ method: "GET", url: entry.url || url(0), final_url: entry.url, status: 200, charset: "utf-8", elapsed_ms: entry.elapsed_ms || 300, size: (entry.data || {}).size || 100,
        request_headers: { "User-Agent": "demo", Accept: "text/html" }, response_headers: { "Content-Type": "text/html; charset=utf-8" }, history: [], body: bodies[params.rawId] || "" });
    } else if (method === "test_rule") {
      result({ ok: true, field: params.field, kind: "JSoup 默认语法", elapsed_ms: 6, items_count: 3, values: ["第一章 起风了", "第二章 渡口", "第三章 雾岛"], warnings: ["只显示前 3 项"] });
    } else if (method === "export") result({ count: 1, written: {} });
    else if (method === "cancel") {
      result({ cancelled: !!running });
      if (running) push({ ch: "rpc", type: "msg", message: { id: running, done: { status: "cancelled", ok: false, message: "■ 已停止" } } });
      running = null;
    } else if (method === "resume") result({ resumed: true });
    else if (method === "make") make(id, params);
    else if (method === "rule_syntax") result(RULES);
    else if (method === "rule_check") result({ issues: check(params.rule) });
    else if (method === "make_preview") result({ fields: Object.fromEntries(params.fields.map((path) => [path, look(params.source, path)])) });
    else if (method === "make_candidates") result({ note: "", candidates: [["class.name@text", "高", "页面上名字对应的区块"], ["tag.h1@text", "中", "标题"], ["@css:.info h1@text", "低", "按位置"]].map(([rule, confidence, basis]) => ({ rule, confidence, basis, values: ["山海旧事"], count: 0, unit: "", current: rule === nested(params.source, params.field) })) });
    else if (method === "make_text") {
      const blockers = ["ruleToc.chapterList", "ruleContent.content"].filter((path) => !nested(params.source, path)).map((field) => ({ field, text: "必填" }));
      result({ blockers, text: blockers.length ? "" : JSON.stringify([params.source], null, 2) });
    } else if (method === "make_try" || method === "make_verify" || method === "make_paste") {
      calls.push({ method, params });
      result({ started: true, kind: method });
      if (method === "make_try") done({ status: "pass", ok: true, message: "已经重新读取，下面是新的结果", pages: PAGES, requests: 24, maxRequests: 40 });
      else if (method === "make_verify") {
        const bad = String(params.source.ruleBookInfo.name).includes("missing");
        done({ status: bad ? "fail" : "pass", ok: !bad, message: bad ? "详情失效：没有取到书名" : "书源已生成，全链路验证通过", samples: ["山海旧事"], pages: PAGES, requests: 31, maxRequests: 40 });
      } else {
        const shell = params.pages.every((page) => page.text.includes("<div id=\"app\"></div>"));
        const draft = shell ? null : Object.assign(clone(MADE), { ruleContent: { content: "id.content@html" } }, params.source ? { ruleBookInfo: params.source.ruleBookInfo } : null);
        if (shell && params.source) {
          done({ status: "failed", ok: false, used: false, draft: params.source, auto: params.auto, message: "新粘贴的页面用不上，规则没有变", problems: [], stages: [], pages: PAGES, requests: params.usedRequests,
            pasted: params.pages.map(() => ({ stage: "", label: "", note: "这是要求验证或登录的页面，不是内容" })) });
          return;
        }
        done({ status: shell ? "failed" : "unverified", ok: false, message: shell ? "没能从粘贴的页面里认出内容：内容要靠脚本加载，粘来的是空白壳页" : "规则已经从粘贴的页面里提取出来，还没有联网验证", draft, sourceText: "", rules: [], problems: [],
          pasted: params.pages.map((page) => (shell ? { stage: "", label: "", note: "内容要靠脚本加载，粘来的是空白壳页。请在浏览器里按 F12，在「元素」里复制整页再粘贴" } : { stage: page.stage || "content", label: "正文", note: "" })),
          site: { name: "示例小站", type: "文字" }, pages: PAGES, requests: 0, maxRequests: 40, report: "结果：未联网验证",
          stages: shell ? [] : [{ stage: "content", status: "ok", message: "正文 2,816 字", samples: ["风从渡口吹过来的时候……"] }, { stage: "toc", status: "ok", message: "共 248 章", samples: [] }, { stage: "info", status: "ok", message: "认出书名", samples: [] }, { stage: "verify", status: "skip", message: "没有联网验证", samples: [] }] });
      }
    } else result({});
  }

  /* ---- maker ---------------------------------------------------------------------------------------------- */
  const MADE_STAGES = [
    ["site", "打开网站", "ok", "首页打开正常，编码 UTF-8", ["示例小站"]],
    ["book", "找一本书", "ok", "从首页认出一本书", ["山海旧事"]],
    ["info", "详情", "ok", "认出书名、作者、简介和封面", ["书名：山海旧事", "作者：林间客"]],
    ["toc", "目录", "ok", "共 248 章，分 3 页", ["第一章 起风了", "第二章 渡口"]],
    ["content", "正文", "ok", "正文 2,816 字，已去掉页尾提示", ["风从渡口吹过来的时候……"]],
    ["explore", "发现", "warn", "只认出 2 个分类", ["玄幻", "都市"]],
    ["search", "搜索", "ok", "搜索「山海」找到 12 本", ["山海旧事"]],
    ["verify", "全链路验证", "ok", "搜索 → 详情 → 目录 → 正文 在真实网站上全部跑通", []],
  ];

  let waitingMake = null;

  /* a small part of validator/rule_assist.py, enough to see the box at work */
  const ALL = ["list", "string", "url", "urlList", "content"];
  const RULES = {
    entries: [
      ["class", "start", ALL, "class.", "class.名字", "按 class 找", "class.author@text"], ["id", "start", ALL, "id.", "id.名字", "按 id 找", "id.title@text"],
      ["tag", "start", ALL, "tag.", "tag.标签", "按标签找", "tag.h1@text"], ["css", "start", ALL, "@css:", "@css:选择器", "标准 CSS 选择器，取值写在最后一个 @ 后面", "@css:.info > p b@text"],
      ["json", "start", ALL, "$.", "$.字段", "接口返回 JSON 时用", "$.data.list[1].name"], ["js", "start", ALL, "@js:", "@js:脚本", "用脚本处理，result 是上一步的结果", "tag.h1@text\n@js:result"],
      ["href", "end", ["url", "urlList"], "@href", "@href", "链接地址", "class.next@href"], ["src", "end", ["url"], "@src", "@src", "图片地址", "class.cover@src"],
      ["text", "end", ["string", "content"], "@text", "@text", "全部文字，包括里面的标签", "class.author@text"], ["textNodes", "end", ["string", "content"], "@textNodes", "@textNodes", "自己的文字，一段一行", "id.content@textNodes"],
      ["html", "end", ["string", "content"], "@html", "@html", "保留段落和图片，去掉脚本；正文一般用它", "id.content@html"], ["first", "index", ALL, ".0", ".0", "第 1 个，从 0 数起", "tag.li.0@tag.a@text"],
      ["or", "op", ALL, "||", "规则 || 规则", "前面取不到才用后面的", "class.missing@text||tag.h1@text"], ["replace", "op", ALL.slice(1), "##", "##正则##换成", "替换；不写「换成」就是删掉", "class.author@text##作者："],
      ["key", "any", ["search"], "{{key}}", "{{key}}", "用户搜索的词", "/s?q={{key}}"], ["tpl", "any", ALL.slice(1), "{{}}", "{{规则或脚本}}", "把取到的内容拼进文字里", "/book/{{$.id}}/"],
    ].map(([id, where, kinds, insert, label, text, example]) => ({ id, where, kinds, insert, label, text, example, back: id === "tpl" ? 2 : 0, gives: "" })),
    kinds: { "ruleSearch.bookList": "list", "ruleToc.chapterList": "list", "ruleContent.content": "content", searchUrl: "search", exploreUrl: "explore",
      "ruleSearch.name": "string", "ruleSearch.author": "string", "ruleSearch.bookUrl": "url", "ruleBookInfo.name": "string", "ruleBookInfo.author": "string", "ruleBookInfo.coverUrl": "url", "ruleBookInfo.tocUrl": "url",
      "ruleToc.chapterName": "string", "ruleToc.chapterUrl": "url", "ruleToc.nextTocUrl": "urlList" },
    required: ["bookSourceUrl", "bookSourceName", "ruleToc.chapterList", "ruleToc.chapterName", "ruleContent.content"],
  };
  const nested = (obj, path) => path.split(".").reduce((at, part) => (at && typeof at === "object" ? at[part] : undefined), obj);
  const check = (rule) => (/@txt$/.test(String(rule)) ? [{ code: "value", level: "bad", text: "没有 @txt 这种取值", fix: { label: "改成 @text", rule: String(rule).replace(/@txt$/, "@text") } }] : []);
  const look = (source, path) => {
    const rule = String(nested(source, path) || "");
    const issues = check(rule);
    if (!rule) return { values: [], count: 0, unit: "", note: "", issues };
    if (path === "ruleSearch.name" && nested(source, "ruleSearch.checkKeyWord") !== MADE.ruleSearch.checkKeyWord) return { values: [], count: 0, unit: "", note: "搜索地址或搜索词改过了，需要重新试一次", issues };
    if (rule.includes("missing")) return { values: [], count: 0, unit: "", note: "", issues: [{ code: "empty", level: "warn", text: "取不到内容" }] };
    const list = path.endsWith("List");
    return { values: issues.length ? [] : list ? ["第一章 起风了", "第二章 渡口", "第三章 雾岛"] : path === "ruleBookInfo.name" ? ["山海旧事"] : path.endsWith("Url") ? ["https://books.example.test/c/1"] : ["第一章 起风了", "第二章 渡口"], count: list ? 248 : 0, unit: list ? "项" : "", note: "", issues };
  };
  const MADE = {
    bookSourceName: "示例小站", bookSourceUrl: "https://books.example.test", bookSourceGroup: "规则生成", bookSourceType: 0, header: "{\"User-Agent\":\"demo\"}",
    searchUrl: "/search?q={{key}}", exploreUrl: "玄幻::/sort/1/\n都市::/sort/2/",
    ruleSearch: { checkKeyWord: "山海", bookList: "class.result@tag.li", name: "tag.h3@text", author: "class.author@text", bookUrl: "tag.a.0@href" },
    ruleExplore: {}, ruleBookInfo: { name: "class.name@text", author: "class.author@text", coverUrl: "class.cover@src" },
    ruleToc: { chapterList: "class.catalog@tag.a", chapterName: "text", chapterUrl: "href" }, ruleContent: { content: "id.content@html" },
  };
  const PAGES = { search: "https://books.example.test/search?q=山海", info: "https://books.example.test/book/1024", toc: "https://books.example.test/book/1024", content: "https://books.example.test/c/1" };
  const calls = [];
  const marks = [];  // what mark_unsaved was told

  function make(id, params) {
    const send = (message) => push({ ch: "rpc", type: "msg", message: Object.assign({ id }, message) });
    send({ result: { started: true, kind: "make" } });
    if (String(params.url).includes("guard") && !params.verified) {
      // waits for the user: verify_open, then verify_continue
      waitingMake = { id, params };
      send({ event: { kind: "make.stage", stage: "site", status: "wait", message: "等你验证", samples: [], text: "‖ 打开网站：等你验证" } });
      send({ event: { kind: "make.verify", url: params.url, code: "challenge", message: "网站开启了人机验证（Cloudflare 一类的防护），工具不会绕过它", attempt: 1 } });
      return;
    }
    const blocked = String(params.url).includes("locked");
    const partial = scene === "maker-running" || String(params.url).includes("slow");
    const count = blocked ? 1 : partial ? 5 : MADE_STAGES.length;
    MADE_STAGES.slice(0, count).forEach(([stage, label, status, message, samples], index) => {
      const now = partial && index === count - 1 ? "running" : blocked ? "fail" : status;
      const text = blocked ? "网站开启了人机验证，工具不会绕过它" : now === "running" ? "正在看正文页…" : message;
      send({ event: { kind: "make.fetch", text: `请求 ${index + 1}：${params.url.replace(/\/$/, "")}/page/${index + 1}` } });
      send({ event: { kind: "make.stage", stage, label, status: now, message: text, samples, text: `${now === "running" ? "…" : now === "fail" ? "✗" : "✓"} ${label}：${text}` } });
    });
    if (partial) { running = id; return; }
    if (blocked) {
      send({ done: { status: "blocked", ok: false, message: "网站开启了人机验证，工具不会绕过它", stages: [], rules: [], problems: ["网站开启了人机验证，工具不会绕过它"], sourceText: "", draft: Object.assign(clone(MADE), { ruleContent: {} }), pages: { info: PAGES.info, toc: PAGES.toc }, report: "结果：无法生成", site: { name: "" } } });
      return;
    }
    send({ done: {
      status: "pass", ok: true, message: "书源已生成，全链路验证通过；发现没做成",
      site: { name: "示例小站", type: "文字" }, stages: [], rules: [{ confidence: "高" }, { confidence: "中" }],
      problems: ["分类只认出 2 个，发现页可能不全", "正文容器按 class 认出，网站改版后可能要重做"],
      sourceText: JSON.stringify([MADE], null, 2), draft: clone(MADE), pages: PAGES, requests: 23, maxRequests: 40,
      report: "结果：成功 —— 书源已生成，全链路验证通过\n网站：示例小站  https://books.example.test\n用了 23 / 40 次请求，31.4 秒",
    } });
  }

  const RUNS = [
    ["run_20261229_101500", "2026-12-29T10:15:00", "我的书源合集.json", 1000, 0, true],
    ["run_20261227_213000", "2026-12-27T21:30:00", "备份书源", 214, 171, true],
    ["run_20261226_090200", "2026-12-26T09:02:00", "试验.json", 12, 0, false],
    ["run_20261220_184500", "2026-12-20T18:45:00", "试验.json", 12, 9, true],
  ];

  /* ---- repairing failed sources --------------------------------------------------------------------------- */
  const item = (index, label, status, reason, more) => Object.assign({ index, name: name(index), url: url(index), group: "rules",
    label, status, reason, steps: [], notes: [], changes: [], checks: {}, selected: false }, more);
  const REPAIR = {
    dir: "D:\\书源验证\\output\\repair_20261229_103000", inputName: "我的书源合集.json", running: true, notes: [],
    writeback: { restored: false, edited: [], problems: [], canRestore: true, canRetry: false,
      files: [{ name: "我的书源合集.json", count: 2, backup: "我的书源合集.修复前备份_20261229_103000.json" }] },
    labels: { open: "打开网页完成验证", "continue": "继续", wait: "等你验证" },
    merged: "D:\\书源验证\\output\\repair_20261229_103000\\merged_sources.json",
    repaired: "D:\\书源验证\\output\\repair_20261229_103000\\repaired_sources.json",
    items: [],
  };
  const tally = () => {
    REPAIR.counts = { fixed: 0, partial: 0, wait: 0, failed: 0, skipped: 0, pending: 0 };
    REPAIR.items.forEach((entry) => (REPAIR.counts[entry.status] += 1));
    REPAIR.total = REPAIR.items.length;
    return clone(REPAIR);
  };
  function repairRun() {
    REPAIR.running = true;
    REPAIR.items = [1, 2, 3, 4, 5].map((index) => item(index, "搜索、发现、目录或正文取不到", "pending", ""));
    const after = [
      item(1, "超时", "fixed", "", { steps: ["重新测试"], checks: { book: BOOKS[0], chapters: 248, chars: 2816 }, changes: ["ruleToc.chapterList"] }),
      item(2, "正文取不到", "partial", "原书源的登录 / 特殊功能不会保留", { steps: ["查找修复建议"] }),
      item(3, "网站拒绝访问", "wait", "网站开启了人机验证"),
      item(4, "正文取不到", "failed", "没有可靠的修复建议"),
      item(5, "证书、域名有问题或拒绝连接", "skipped", "网站连不上，改规则解决不了"),
    ];
    setTimeout(() => {
      after.forEach((done, at) => {
        REPAIR.items[at] = done;
        push({ ch: "repair", type: "event", dir: REPAIR.dir, event: { kind: "repair.update", current: done.name, step: "", counts: tally().counts, item: done } });
      });
      REPAIR.running = false;
      push({ ch: "repair", type: "done", dir: REPAIR.dir, status: "done", message: "" });
    }, 200);
  }

  const api = {
    async repair_plan() {
      return { total: 5, groups: [{ id: "rules", label: "搜索、发现、目录或正文取不到", action: "按可靠的修复建议调整，再完整检查一遍", count: 4, names: [] }],
        skipped: [{ id: "unreachable", label: "证书、域名有问题或拒绝连接", reason: "网站连不上，改规则解决不了", count: 1, names: [] }] };
    },
    async repair_start() { repairRun(); return { dir: REPAIR.dir }; },
    async repair_view() { if (!REPAIR.items.length) repairRun(); return tally(); },
    async repair_resume() { return { dir: REPAIR.dir }; },
    async repair_stop() { REPAIR.running = false; push({ ch: "repair", type: "done", dir: REPAIR.dir, status: "cancelled", message: "" }); return {}; },
    async repair_select(dir, indexes) { REPAIR.items.forEach((entry) => (entry.selected = indexes.includes(entry.index))); return tally(); },
    async repair_write() { Object.assign(REPAIR.writeback, { restored: false, canRetry: false, canRestore: true,
      files: [{ name: "我的书源合集.json", count: 2, backup: "我的书源合集.修复前备份_20261229_103000.json" }] }); return tally(); },
    async repair_restore() { Object.assign(REPAIR.writeback, { restored: true, files: [], canRestore: false, canRetry: true }); return tally(); },
    async repair_forget() { Object.assign(REPAIR.writeback, { restoreIncomplete: false, canGiveUp: false, problems: [], dropped: true }); return tally(); },
    async repair_save(dir, which) { return "D:\\书源验证\\" + which + ".json"; },
    async repair_verify(dir, index) {
      REPAIR.running = true;
      window.RVMock.verifying = index;
      setTimeout(() => push({ ch: "repair", type: "event", dir: REPAIR.dir, event: { kind: "make.verify", url: url(index), code: "challenge", message: "网站开启了人机验证", attempt: 1 } }), 100);
      return { dir: REPAIR.dir };
    },
    async info() { return { version: "dev", appRules: "按最新版 App 判定", maker: query.get("maker") !== "0", outputDir: "D:\\书源验证\\output", defaultWorkers: 16 }; },
    async settings_get() { return clone(settings); },
    async settings_set(patch) { Object.assign(settings, patch); return {}; },
    async pick_input(kind) { return clone(kind === "folder" ? INPUT2 : INPUT); },
    async inspect_input(path) { return clone([INPUT, INPUT2, INPUT3].find((input) => input.path === path) || INPUT); },
    async pick_output() { return "D:\\书源验证\\output"; },
    async pick_save(defaultName) { return "D:\\书源验证\\" + defaultName; },
    async save_text(defaultName) { return "D:\\书源验证\\" + defaultName; },
    async copy_text() { return {}; },
    async open_folder() { return {}; },
    async batch_start() {
      const mode = { running: "run", "running-dark": "run", stopped: "run", confirm: "run", failed: "fail" }[scene] || "finish";
      batchTimer = setTimeout(() => batch(mode), 50);
      return { runDir: "D:\\书源验证\\output\\run_20261229_101500" };
    },
    async batch_stop() { clearTimeout(batchTimer); push({ ch: "batch", type: "exit", code: 1 }); return {}; },
    async report_load(runDir) { return { runDir, report: report(runDir.includes("1227") ? 214 : runDir.includes("1220") ? 12 : 1000) }; },
    async history_list() {
      if (scene === "history-empty") return [];
      return RUNS.map(([dir, startedAt, inputName, total, passed, complete]) => ({
        runDir: "D:\\书源验证\\output\\" + dir, name: dir, startedAt, inputName, total, complete,
        passed: total === 1000 ? report(1000).summary.sourceGroupsPassed : passed,
      }));
    },
    async rpc_send(id, method, params) { setTimeout(() => rpc(id, method, clone(params)), 10); return {}; },
    async rpc_restart() { running = null; return {}; },
    async mark_unsaved(place, on) { marks.push(place + ":" + on); return {}; },
    async made_store() { return "C:\\demo\\made-demo.json"; },
    async verify_open() { return {}; },
    async verify_continue() {
      const waiting = waitingMake;
      waitingMake = null;
      if (waiting) setTimeout(() => make(waiting.id, Object.assign({ verified: true }, waiting.params)), 30);
      return {};
    },
    async poll() { return queue.splice(0, queue.length); },
  };

  /* ---- scenes ----------------------------------------------------------------------------------------------- */
  const $ = (selector) => document.querySelector(selector);
  function click(text, root) {
    const node = Array.from((root || document).querySelectorAll("button")).find((b) => b.textContent.trim() === text);
    if (node) node.click();
    return node;
  }

  async function startVerify() {
    RV.verify.choose(clone(INPUT));
    await sleep(50);
    click("开始验证");
    await sleep(700);
  }

  async function openBench() {
    RV.go("workbench");
    await sleep(100);
    click("导入书源");
    await sleep(600);
  }

  async function debugRun(step) {
    await openBench();
    RV.workbench.state.key = "山海";
    $(".keyinput").value = "山海";
    RV.workbench.state.tab = "目录";
    click("目录", $(".col-editor"));
    RV.workbench.debug(!!step);
    await sleep(800);
  }

  async function run() {
    if (!scene) return;
    await sleep(80);
    if (scene === "selected") RV.verify.choose(clone(INPUT));
    else if (scene === "advanced") { RV.verify.choose(clone(INPUT)); click("高级设置"); await sleep(50); RV.main().scrollTop = 9999; }
    else if (scene === "running" || scene === "running-dark") await startVerify();
    else if (scene === "confirm") { await startVerify(); click("停止"); }
    else if (scene === "stopped") { await startVerify(); click("停止"); await sleep(50); click("停止验证"); }
    else if (scene === "failed") await startVerify();
    else if (scene.startsWith("done")) {
      await startVerify();
      await sleep(900);
      if (scene === "done-list") {
        RV.main().scrollTop = 380;
        await sleep(100);
        RV.verify.expand(2);
        await sleep(100);
      }
      if (scene === "done-bottom") { RV.main().scrollTop = 30000; }
      if (scene === "done-filter") { $(".reason").click(); await sleep(100); RV.main().scrollTop = 250; }
    } else if (scene === "history" || scene === "history-empty") RV.go("history");
    else if (scene === "history-open") { RV.go("history"); await sleep(200); await RV.history.openFirst(); }
    else if (scene === "wb-empty") RV.go("workbench");
    else if (scene === "wb") await debugRun(false);
    else if (scene === "wb-step") await debugRun(true);
    else if (scene === "wb-basic") { await openBench(); click("基本", $(".col-editor")); }
    else if (scene === "wb-raw") { await debugRun(false); RV.workbench.showResult("raw"); await sleep(50); $$(".rawrow")[2].click(); await sleep(300); }
    else if (scene === "wb-rule") { await debugRun(false); RV.workbench.testField("ruleToc.chapterName"); await sleep(400); }
    else if (scene === "wb-suggest") { await debugRun(false); RV.workbench.showResult("suggest"); await sleep(100); }
    else if (scene === "wb-diff" || scene === "wb-unified") {
      await debugRun(false);
      RV.workbench.showResult("suggest");
      await sleep(100);
      click("应用");
      await sleep(400);
      RV.workbench.showResult("diff");
      if (scene === "wb-unified") click("逐行");
    } else if (scene === "wb-compare") { await debugRun(false); click("前后对比"); await sleep(500); }
    else if (scene === "wb-json") { await openBench(); click("JSON"); }
    else if (scene === "wb-list") { await debugRun(false); $(".list-toggle").click(); }
    else if (scene === "wb-help") { await openBench(); $('[aria-label="规则写法小抄"]').click(); }
    else if (scene === "maker") RV.go("maker");
    else if (scene.startsWith("maker-")) {
      RV.go("maker");
      await sleep(60);
      RV.maker.state.url = scene === "maker-blocked" ? "https://locked.example.test/" : "https://books.example.test/";
      $(".url-input").value = RV.maker.state.url;
      await RV.maker.start();
      await sleep(600);
    }
    document.documentElement.dataset.scene = scene;
  }
  const $$ = (selector) => document.querySelectorAll(selector);

  /* The child process dies: a new one knows none of the loaded files. */
  function crash() {
    sources.length = 0;
    docs.length = 0;
    running = null;
    push({ ch: "rpc", type: "exit", code: 7 });
  }

  window.RVMock = { api, run, crash, push, docs, calls, marks };
})();
