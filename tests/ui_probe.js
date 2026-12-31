"use strict";

/* Scenarios for tests/test_ui_behaviour.py: run in a headless browser on top of ui/dev/mock.js.  The test copies the
 * page, adds this script, and reads the answer from <html data-result>. */
(function () {
  const RV = window.RV;
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const $ = (selector) => document.querySelector(selector);
  const until = async (test) => { for (let i = 0; i < 300 && !test(); i += 1) await sleep(20); return !!test(); };
  const tab = (value) => $(`.col-editor .seg-item[data-value="${value}"]`).click();
  const W = () => RV.workbench.state;
  const type = (node, value) => { node.value = value; node.dispatchEvent(new Event("input", { bubbles: true })); };

  async function bench(paths) {
    RV.go("workbench");
    for (const [index, path] of paths.entries()) await RV.workbench.loadPath(path, index > 0);
    await until(() => W().states.has(W().current));
    tab("目录");
    await sleep(100);
  }

  const cases = {
    async hints(out) {
      const frame = () => new Promise((resolve) => setTimeout(resolve, 50));
      const pop = () => $(".popover");
      const problems = (out.problems = []);
      const texts = (out.texts = {});
      /* Every ⓘ on the screen: closed at first, opens on a click, closes on the second one. */
      const tryAll = async (name) => {
        await frame();
        texts[name] = [];
        for (const node of document.querySelectorAll(".hint")) {
          if (!node.offsetParent) continue;
          const about = node.getAttribute("aria-label");
          const say = (what) => problems.push(`${name} ${about}: ${what}`);
          if (node.tagName !== "BUTTON" || node.tabIndex !== 0 || !about.startsWith("说明：")) say("not a named button");
          if (node.getAttribute("aria-expanded") !== "false" || pop()) say("open at first");
          node.scrollIntoView({ block: "nearest" });
          const before = $("#app").innerText;
          node.click();
          if (node.getAttribute("aria-expanded") !== "true" || !pop()) { say("does not open"); continue; }
          const text = pop().innerText.trim();
          if (before.includes(text.split("\n")[0])) say("already on the page");
          const box = pop().getBoundingClientRect();
          if (box.left < 0 || box.right > innerWidth || box.top < 0 || box.bottom > innerHeight) say("popover off screen");
          texts[name].push(text);
          node.click();
          if (node.getAttribute("aria-expanded") !== "false" || pop()) say("does not close");
        }
        if (document.documentElement.scrollWidth > innerWidth) problems.push(name + ": wider than the window");
      };
      RV.go("verify");
      await until(() => $(".stage-drop"));
      await tryAll("verify");
      $(".stage-drop .hint").click();
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
      out.escape = !pop();
      $(".options .hint").click();
      $(".advanced .disclosure").click();
      RV.verify.choose(await RV.bridge.pick_input("file"));  // the page is drawn anew
      await frame();
      out.goneWithItsButton = !pop();
      await tryAll("advanced");
      const number = $("#param-quickTimeout");
      out.standard = $(".option-note").textContent;
      number.value = "11";
      number.dispatchEvent(new Event("change", { bubbles: true }));
      out.custom = $(".option-note").textContent;
      RV.go("workbench");
      await tryAll("workbench");
      out.workbenchPage = $(".page-workbench .page-head").innerText;
      const about = $(".page-workbench .page-head .hint");
      about.focus();
      about.click();
      const opened = !!pop();
      $(".page-workbench button:not(.hint)").focus();
      out.closesWhenFocusLeaves = opened && !pop();
      await bench(["D:\\a.json"]);
      out.debugPage = $(".page-workbench").innerText;
      await RV.workbench.call("edit", { sourceKey: W().current, op: "set", path: "exploreUrl", value: "分类::/list/1" }).then((state) => (W().view = state.view));
      const menu = $(".page-workbench [aria-haspopup]");
      menu.focus();
      menu.click();
      const insideMenu = !!pop() && pop().contains(document.activeElement);
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
      out.menuKeys = insideMenu && !pop() && document.activeElement === menu;
      RV.go("maker");
      await tryAll("maker");
      out.limits = $(".limits").innerText;
      type($(".url-input"), "https://slow.example.test/");
      await RV.maker.start();
      await sleep(400);
      await tryAll("making");
      out.limitsWhileMaking = $(".limits").innerText;
      out.counted = $(".make-side .muted").innerText;
      $(".make-line .hint").click();
      window.RVMock.push({ ch: "rpc", type: "msg", message: { id: RV.maker.state.job.id, event: { kind: "make.fetch", text: "again" } } });
      await sleep(300);
      out.staysWhileMaking = !!pop() && RV.maker.state.lines.some((line) => line.text === "again");
      $(".app").style.height = "2000px";
      $(".app").style.marginTop = "-90px";  // its button moved away
      document.dispatchEvent(new Event("scroll"));
      out.closesOnScroll = !pop();
      $(".app").removeAttribute("style");
      await bench(["D:\\a.json"]);
      await tryAll("editor");
    },

    async readable(out) {
      RV.go("verify");
      RV.verify.choose(await RV.bridge.pick_input("file"));
      const box = Array.from(document.querySelectorAll(".param-check input"))[0];
      out.onByDefault = box.checked;
      $(".stage-file .btn-start").click();
      await until(() => RV.verify.state.phase === "done");
      await sleep(200);
      const card = Array.from(document.querySelectorAll(".bignum")).find((n) => n.textContent.includes("可以阅读"));
      out.count = Number(card.querySelector(".bignum-value").textContent.replace(/\D/g, ""));
      card.click();
      await sleep(200);
      const rows = Array.from(document.querySelectorAll(".row-verdict"));
      out.rows = rows.length > 0 && rows.every((n) => n.textContent.startsWith("发现") && n.closest(".row").textContent.includes("可以正常阅读"));
      out.icons = rows.length > 0 && rows.every((n) => n.closest(".row").querySelector(".row-icon svg"));
      out.overflow = document.documentElement.scrollWidth > window.innerWidth;
    },

    async focus(out) {
      await bench(["D:\\a.json"]);
      const first = $("#f-ruleToc-chapterList");
      const second = $("#f-ruleToc-chapterName");
      const row = $('.source[data-key="s1"]');
      const tryButton = second.closest(".field").querySelector(".try");
      const undo = $(".col-tools button");
      first.focus();
      type(first, "class.new@tag.li");
      first.dispatchEvent(new Event("change", { bubbles: true }));  // what Tab does
      second.focus();
      type(second, "typed@text");
      second.setSelectionRange(3, 3);
      await sleep(600);  // the answer arrives
      out.sameNode = second.isConnected && document.activeElement === second;
      out.typed = $("#f-ruleToc-chapterName").value;
      out.caret = document.activeElement && document.activeElement.selectionStart;
      out.first = $("#f-ruleToc-chapterList").value;
      out.marked = $("#f-ruleToc-chapterList").closest(".field").classList.contains("is-changed");
      out.buttonsKept = tryButton.isConnected && row.isConnected && undo.isConnected;
      type(second, "final@text");
      second.dispatchEvent(new Event("change", { bubbles: true }));
      second.closest(".field").querySelector(".try").click();  // at once, before the answer
      out.tested = W().rule.text;
    },

    async resync(out) {
      await bench(["D:\\a.json", "D:\\made-b.json"]);
      const first = $("#f-ruleToc-chapterList");
      type(first, "edited@tag.li");
      first.dispatchEvent(new Event("change", { bubbles: true }));
      await until(() => W().states.get("s0").changed);
      window.RVMock.crash();
      await sleep(400);
      await RV.workbench.call("edit", { sourceKey: "s1", op: "get" });
      out.rows = W().rows.size;
      out.docs = window.RVMock.docs.length;
      out.first = window.RVMock.docs[0].working.ruleToc.chapterList;
    },

    async resyncPartial(out) {
      await bench(["D:\\a.json", "D:\\made-b.json"]);
      const edit = async (key, value) => {
await RV.workbench.call("edit", { sourceKey: key, op: "set", path: "bookSourceComment", value });
        const state = await RV.workbench.call("edit", { sourceKey: key, op: "get" });
        W().states.set(key, state);
      };
      await edit("s0", "edit of A");
      await edit("s1000", "edit of B");
      const comments = () => window.RVMock.docs.map((doc) => doc.working.bookSourceComment || "");
      const touched = () => comments().map((text, index) => (text.startsWith("edit of") ? `s${index}=${text}` : "")).filter(Boolean);
      let broken = true;
      const real = RV.bridge.rpc_send;
      RV.bridge.rpc_send = (id, method, params) => {
        if (broken && method === "load" && params.path.includes("a.json")) { window.RVMock.push({ ch: "rpc", type: "msg", message: { id, error: "找不到输入" } }); return Promise.resolve({}); }
        return real(id, method, params);
      };
      window.RVMock.crash();
      await sleep(400);
      // asked with the key source B had before: it must reach B under its new key
      const asked = await RV.workbench.call("edit", { sourceKey: "s1000", op: "get" });
      await sleep(300);
      out.partial = [W().rows.size, W().loaded.length, asked.sourceKey, touched(), W().held.map((item) => item.state.working.bookSourceComment)];
      out.told = document.body.textContent.includes("还没恢复");
      broken = false;
      window.RVMock.renamed = true;  // the file now holds other sources: nothing may go onto them
      await RV.workbench.loadPath("D:\\a.json", true);
      out.other = [touched(), W().held.length];
      window.RVMock.renamed = false;
      window.RVMock.crash();
      await sleep(400);
      await RV.workbench.call("edit", { sourceKey: "s0", op: "get" });
      await sleep(400);
      out.back = [touched(), W().held.length];
    },

    async groups(out) {
      await bench(["D:\\a.json"]);
      const dialog = () => $(".dialog-labels");
      const open = async () => { $(".col-foot button").click(); await until(dialog); };
      const press = (label) => Array.from(dialog().querySelectorAll("button")).find((b) => b.textContent.trim() === label);
      const row = (name) => Array.from(dialog().querySelectorAll(".label-row")).find((n) => n.querySelector("strong").textContent === name);
      const note = (name) => row(name).querySelector(".label-note").textContent;
      const field = (label) => Array.from(dialog().querySelectorAll(".input")).find((n) => n.getAttribute("aria-label") === label);
      const group = (index) => window.RVMock.docs[index].working.bookSourceGroup;
      const relabels = [];
      const real = RV.bridge.rpc_send;
      RV.bridge.rpc_send = (id, method, params) => { if (method === "relabel") relabels.push(params); return real(id, method, params); };
      out.before = [group(0), group(1), group(3)];
      await open();
      out.closed = press("保存").disabled && !$(".dialog-labels").innerText.includes("移除只是");
      out.sections = Array.from(dialog().querySelectorAll("h3")).map((n) => n.textContent);
      type(row("小说").querySelector(".input"), "a,b");
      out.refused = [note("小说"), press("保存").disabled];
      type(row("小说").querySelector(".input"), "校验超时");
      out.status = [note("小说"), press("保存").disabled];
      type(row("小说").querySelector(".input"), "常用");
      out.merged = [note("小说"), note("常用"), press("保存").disabled];
      type(row("常用").querySelector(".input"), "小说");  // swapped: no merge any more
      out.swapped = [note("小说"), note("常用"), $(".labels-summary").textContent];
      out.untouched = relabels.length === 0 && group(0) === out.before[0];
      const wide = dialog().getBoundingClientRect();
      out.fits = wide.left >= 0 && wide.right <= innerWidth && wide.top >= 0 && wide.bottom <= innerHeight
        && Array.from(dialog().querySelectorAll(".label-row, .labels-tools")).every((n) => n.scrollWidth <= n.clientWidth + 1);
      dialog().dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
      await until(() => document.body.textContent.includes("放弃未保存的改动"));
      Array.from(document.querySelectorAll("button")).find((b) => b.textContent.trim() === "继续编辑").click();
      await sleep(50);
      out.kept = note("小说");
      press("保存").click();
      await until(() => !dialog());
      await sleep(300);
      out.saved = [relabels.length, group(0), group(1), group(3)];
      out.shown = $(".source small").textContent;
      out.marked = document.querySelectorAll(".source .source-dot").length > 5;
      window.RVMock.crash();
      await sleep(400);
      await RV.workbench.call("edit", { sourceKey: "s1", op: "get" });
      await sleep(300);
      out.afterCrash = [group(0), group(1), group(3), W().held.length];
      // find and replace, take off, and undo of one row
      await open();
      type(field("分组：查找"), "小");
      type(field("分组：替换为（留空即删掉）"), "大");
      press("全部替换").click();
      row("常用").querySelector("input[type=checkbox]").click();
      press("移除已选").click();
      out.draft = [note("小说"), note("常用"), $(".labels-summary").textContent];
      row("常用").querySelector(".iconbtn").click();
      out.reverted = note("常用");
      press("保存").click();
      await until(() => !dialog());
      await sleep(200);
      out.replaced = [group(0), group(1), group(3)];
      await open();
      press("取消").click();
      out.cancelled = await until(() => !dialog()) && relabels.filter((p) => !p.values).length === 2;
    },

    async groupsBack(out) {
      await bench(["D:\\a.json"]);
      const marks = () => document.querySelectorAll(".source .source-dot").length;
      const rename = async (one, two) => {
        $(".col-foot button").click();
        const row = () => Array.from(document.querySelectorAll(".label-row")).find((n) => n.querySelector("strong").textContent === one);
        await until(row);
        type(row().querySelector(".input"), two);
        Array.from($(".dialog-labels").querySelectorAll("button")).find((b) => b.textContent.trim() === "保存").click();
        await until(() => !$(".dialog-labels"));
        await sleep(200);
      };
      out.marks = [marks()];
      await rename("小说", "临时");
      out.marks.push(marks() > 2);
      await rename("临时", "小说");
      out.marks.push(marks());
      out.kept = W().labels.size;
    },

    async json(out) {
      await bench(["D:\\a.json"]);
      const reset = () => $('.col-tools button[aria-label="还原到导入时"]') || $(".col-tools").querySelectorAll("button")[2];
      const confirmOk = async (text) => {
        await until(() => Array.from(document.querySelectorAll("button")).some((b) => b.textContent.trim() === text));
        Array.from(document.querySelectorAll("button")).find((b) => b.textContent.trim() === text).click();
      };
      const press = (text) => Array.from($(".col-editor").querySelectorAll("button")).find((b) => b.textContent.trim() === text).click();
      const comment = () => window.RVMock.docs[0].working.bookSourceComment || "";
      const change = async (value) => { await RV.workbench.call("edit", { sourceKey: "s0", op: "set", path: "bookSourceComment", value }); W().states.set("s0", await RV.workbench.call("edit", { sourceKey: "s0", op: "get" })); };
      const open = async () => { tab("基本"); await sleep(50); tab("JSON"); await sleep(50); };
      const draft = () => type($("textarea.json"), JSON.stringify(Object.assign(JSON.parse($("textarea.json").value), { bookSourceComment: "from draft" }), null, 2));

      // restore to the imported state while a draft is on screen
      const first = $("#f-ruleToc-chapterList");
      type(first, "changed@tag.li");
      first.dispatchEvent(new Event("change", { bubbles: true }));
      await sleep(300);
      tab("JSON");
      await sleep(50);
      draft();
      reset().click();
      await confirmOk("还原");
      await sleep(400);
      out.reset = [$("textarea.json").value.includes("from draft"), $("textarea.json").value.includes("changed@tag.li"), $(".draft-note").hidden];

      // the source changes after the draft was written
      draft();
      out.fresh = $(".draft-note").textContent;
      await change("changed elsewhere");
      await open();
      out.stale = $(".draft-note").textContent;
      press("应用 JSON");
      await confirmOk("取消");
      await sleep(300);
      out.cancelled = comment();
      press("应用 JSON");
      await confirmOk("仍然应用");
      await sleep(400);
      out.applied = [comment(), $(".draft-note").hidden];
    },

    async lines(out) {
      await bench(["D:\\a.json"]);
      const sent = [];
      const real = RV.bridge.rpc_send;
      RV.bridge.rpc_send = (id, method, params) => { if (params.op === "set") sent.push(params.value); return real(id, method, params); };
      const name = () => $("#f-bookSourceName");
      const refresh = async () => {
        const state = await RV.workbench.call("edit", { sourceKey: "s0", op: "get" });
        W().states.set("s0", state);
        W().view = state.view;
      };
      tab("基本");
      await sleep(50);
      out.before = name().tagName;
      window.RVMock.docs[0].working.bookSourceName = "第一行\r\n第二行";
      await refresh();
      tab("搜索");
      tab("基本");
      await sleep(100);
      out.after = [name().tagName, name().value, name().value === name().dataset.base];
      name().dispatchEvent(new Event("change", { bubbles: true }));
      await sleep(100);
      out.sent = sent.length;
    },

    async logChoice(out) {
      RV.go("verify");
      RV.verify.choose(await RV.bridge.pick_input("file"));
      RV.bridge.batch_start = async () => ({ runDir: "D:\\run" });
      $(".stage-file .btn-start").click();
      await sleep(300);
      out.closed = $("pre.log").hidden;
      $(".logbox .disclosure").click();
      out.saved = (await RV.bridge.settings_get()).logOpen;
      $(".logbox .disclosure").click();
      window.RVMock.push({ ch: "batch", type: "line", line: "Traceback: boom" });
      window.RVMock.push({ ch: "batch", type: "exit", code: 3 });
      await sleep(500);
      out.failed = [RV.verify.state.phase, $("pre.log:not(.log-tail)").hidden];
      Array.from(document.querySelectorAll("button")).find((b) => b.textContent.trim() === "查看详细日志").click();
      await sleep(100);
      out.opened = [$("pre.log:not(.log-tail)").hidden, $("pre.log:not(.log-tail)").textContent.includes("boom")];
    },

    async maker(out) {
      RV.go("maker");
      await sleep(100);
      type($(".url-input"), "https://slow.example.test/");
      await RV.maker.start();
      await sleep(400);
      out.before = !!RV.maker.state.job;
      window.RVMock.crash();
      await sleep(500);
      out.after = !!RV.maker.state.job;
      out.status = RV.maker.state.done && RV.maker.state.done.status;
      out.told = document.body.textContent.includes("意外退出");
    },

    /* 改错书名规则 → 取不到并给候选 → 选候选恢复 → 重新验证 → 导出的就是界面上的 */
    async makerEdit(out) {
      const M = RV.maker;
      const E = () => M.editor.state();
      const name = () => $("#m-ruleBookInfo-name");
      const field = (path) => $(`[data-path="${path}"]`);
      const press = (scope, label) => Array.from(scope.querySelectorAll("button")).find((b) => b.textContent.trim() === label);
      const key = (node, k, more) => node.dispatchEvent(new KeyboardEvent("keydown", Object.assign({ key: k, bubbles: true, cancelable: true }, more)));
      const options = () => Array.from(document.querySelectorAll(".assist-item code"), (node) => node.textContent);
      RV.go("maker");
      await sleep(100);
      type($(".url-input"), "https://books.example.test/");
      await M.start();
      await until(() => $(".rule-edit") && $(".rule-values li"));
      out.title = $(".result-card h2").textContent;
      out.first = Array.from(document.querySelectorAll(".rule-field"), (node) => node.dataset.path);
      out.wide = document.documentElement.scrollWidth > innerWidth;
      $('.rule-edit .seg-item[data-value="详情"]').click();
      await until(() => field("ruleBookInfo.name") && field("ruleBookInfo.name").querySelector(".rule-values li"));
      out.value = field("ruleBookInfo.name").querySelector(".rule-values").textContent;
      type(name(), "class.missing@text");
      await until(() => field("ruleBookInfo.name").querySelector(".rule-issue"));
      out.broken = field("ruleBookInfo.name").querySelector(".rule-issue").textContent;
      out.dirty = [$(".result-card h2").textContent, $(".rule-title .tag").textContent, !field("ruleBookInfo.name").querySelector(".field-mark").hidden];
      press(field("ruleBookInfo.name"), "候选").click();
      await until(() => $(".cand"));
      out.candidates = document.querySelectorAll(".cand").length;
      out.focusInside = $(".cand-pop").contains(document.activeElement);
      $(".cand").click();
      await until(() => field("ruleBookInfo.name").querySelector(".rule-values li"));
      out.taken = [name().value, !!field("ruleBookInfo.name").querySelector(".rule-issue"), document.activeElement === name()];
      // a correction, undo and redo
      type(name(), "tag.h1@txt");
      await until(() => field("ruleBookInfo.name").querySelector(".linklike"));
      field("ruleBookInfo.name").querySelector(".linklike").click();
      out.fixed = name().value;
      $('.rule-edit [aria-label="撤销"]').click();
      out.undone = name().value;
      $('.rule-edit [aria-label="重做"]').click();
      out.redone = name().value;
      field("ruleBookInfo.name").querySelector(".field-back").click();
      out.restored = [name().value, field("ruleBookInfo.name").classList.contains("is-changed")];
      // suggestions: by place and by kind of field, keyboard only
      name().focus();
      type(name(), "");
      key(name(), "ArrowDown");
      await until(() => $(".assist"));
      out.asked = options();
      key(name(), "Escape");
      out.closed = !$(".assist");
      name().value = "class.name@h";
      name().setSelectionRange(12, 12);
      name().dispatchEvent(new CompositionEvent("compositionstart"));
      name().dispatchEvent(new InputEvent("input", { bubbles: true, isComposing: true }));
      out.composing = !!$(".assist");
      name().dispatchEvent(new CompositionEvent("compositionend"));
      name().dispatchEvent(new InputEvent("input", { bubbles: true }));
      out.after = options();
      out.active = name().getAttribute("aria-activedescendant");
      key(name(), "Enter");
      out.inserted = name().value;
      out.gone = !$(".assist");
      type(name(), "class.name");
      name().setSelectionRange(10, 10);
      name().dispatchEvent(new InputEvent("input", { bubbles: true }));
      key(name(), " ", { ctrlKey: true, code: "Space" });
      await until(() => $(".assist"));
      out.behind = options();
      key(name(), "ArrowDown");
      out.moved = $('.assist-item[aria-selected="true"]').id;
      const box = $(".assist").getBoundingClientRect();
      out.onScreen = box.left >= 0 && box.right <= innerWidth && box.top >= 0 && box.bottom <= innerHeight;
      key(name(), "Escape");
      type(name(), "class.name@text");
      out.sameAgain = $(".rule-title .tag").textContent;  // word for word what was validated
      type(name(), "tag.h1@text");
      await sleep(400);
      // nothing went to the site so far; then the user asks for it
      out.before = window.RVMock.calls.length;
      press($(".result-card"), "重新验证").click();
      await until(() => !M.state.job && $(".result-card h2").textContent === "验证通过");
      out.verified = [$(".result-card h2").textContent, $(".rule-title .tag").textContent, window.RVMock.calls.length];
      let copied = "";
      RV.bridge.copy_text = async (value) => { copied = value; return {}; };
      press($(".result-card"), "复制书源").click();
      await until(() => copied);
      out.exported = JSON.stringify(JSON.parse(copied)[0]) === JSON.stringify(E().source);
      // a missing required rule keeps it from being handed out
      $('.rule-edit .seg-item[data-value="正文"]').click();
      type($("#m-ruleContent-content"), "");
      $('.rule-edit .seg-item[data-value="搜索"]').click();
      copied = "";
      press($(".result-card"), "复制书源").click();
      await until(() => field("ruleContent.content") && field("ruleContent.content").querySelector(".rule-issue"));
      out.blocked = [copied, E().tab, field("ruleContent.content").querySelector(".rule-issue").textContent, document.activeElement.id];
      // a changed search word: its page has to be read again, by the user
      $('.rule-edit .seg-item[data-value="搜索"]').click();
      type($("#m-ruleSearch-checkKeyWord"), "渡口");
      await until(() => field("ruleSearch.name").textContent.includes("需要重新试一次"));
      out.stale = window.RVMock.calls.length;
      press($(".rule-page"), "重新试一次").click();
      await until(() => window.RVMock.calls.length > out.stale && !M.state.job);
      out.tried = window.RVMock.calls.slice(-1)[0].method + ":" + window.RVMock.calls.slice(-1)[0].params.stage;
      // starting over asks before the edits are lost
      M.start();
      await until(() => $(".overlay"));
      out.asks = $(".overlay h2").textContent;
      press($(".overlay"), "取消").click();
      await sleep(50);
      out.kept = !!E();
    },

    async makerPaste(out) {
      const M = RV.maker;
      const press = (scope, label) => Array.from(scope.querySelectorAll("button")).find((b) => b.textContent.trim() === label);
      const pages = () => document.querySelectorAll(".paste-page");
      RV.go("maker");
      await sleep(50);
      $('.seg-way .seg-item[data-value="paste"]').click();
      press($(".paste"), "提取规则").click();
      out.empty = $(".paste .rule-issue").textContent;
      const url = () => pages()[0].querySelector('[aria-label="页面网址"]');
      const text = () => pages()[0].querySelector("textarea");
      type(text(), '<html><body><div id="app"></div></body></html>');
      press($(".paste"), "提取规则").click();
      out.noUrl = [$(".paste .rule-issue").textContent, document.activeElement === url()];
      type(url(), "https://books.example.test/c/1");
      press($(".paste"), "提取规则").click();
      await until(() => M.state.done && !M.state.job && $(".paste-said"));
      out.shell = [$(".paste-said").textContent, !!M.editor.state(), $(".result-card h2").textContent];
      // a dropped file, read with the encoding it names
      const bytes = [...new TextEncoder().encode('<html><head><meta charset="gbk"></head><body>'), 0xc9, 0xbd, ...new TextEncoder().encode("</body></html>")];
      const event = new Event("drop", { bubbles: true, cancelable: true });
      event.dataTransfer = { files: [new File([new Uint8Array(bytes)], "chapter.html")] };
      pages()[0].dispatchEvent(event);
      await until(() => text().value.includes("山"));
      out.file = [text().value.includes("山"), $(".paste-said").textContent];
      window.RVMock.push({ ch: "app", type: "drop", input: { path: "D:\\chapter.txt", kind: "file", name: "chapter.txt", count: 0, size: 9 } });
      await sleep(300);
      out.stays = RV.state.page.id;
      press($(".paste"), "再加一页").click();
      out.two = pages().length;
      pages()[1].querySelector(".iconbtn").click();
      out.wide = document.documentElement.scrollWidth > innerWidth;
      press($(".paste"), "提取规则").click();
      await until(() => M.editor.state() && !M.state.job);
      out.made = [$(".result-card h2").textContent, $(".rule-title .tag").textContent, !!press($(".result-card"), "联网验证"), M.editor.passed()];
      const sent = window.RVMock.calls.slice(-1)[0].params;
      out.sent = [Object.keys(sent.pages[0]).sort().join(), "source" in sent];
      out.methods = window.RVMock.calls.map((call) => call.method).join();
    },

    async makerContinue(out) {
      const M = RV.maker;
      const press = (scope, label) => Array.from(scope.querySelectorAll("button")).find((b) => b.textContent.trim() === label);
      RV.go("maker");
      await sleep(50);
      type($(".url-input"), "https://locked.example.test/");
      await M.start();
      await until(() => M.state.done);
      out.title = $(".result-card h2").textContent;
      out.kept = M.editor.state().source.ruleBookInfo.name;
      $('.rule-edit .seg-item[data-value="详情"]').click();
      type($("#m-ruleBookInfo-name"), "tag.h2@text");
      press($(".result-card"), "粘贴这一页的代码继续");
      M.editor.state().tab = "正文";
      M.editor.render();
      press($(".rule-page"), "粘贴这一页的代码").click();
      out.stage = $(".paste-page select").value;
      type($('.paste-page [aria-label="页面网址"]'), "https://books.example.test/c/1");
      type($(".paste-page textarea"), "<html><body><div id=content>山</div></body></html>");
      press($(".paste"), "提取规则").click();
      await until(() => !M.state.job && M.editor.state().source.ruleContent.content);
      const source = M.editor.state().source;
      out.merged = [source.ruleBookInfo.name, source.ruleContent.content, !!$(".paste")];
      out.sent = window.RVMock.calls.slice(-1)[0].params.source.ruleBookInfo.name;
      M.editor.state().undo.length && $('.rule-edit [aria-label="撤销"]').click();
      out.undone = M.editor.state().source.ruleContent.content || "";
      window.RVMock.crash();  // the pages were in that process, the rules are here
      await until(() => $(".rule-page").textContent.includes("还没有这一步的网页"));
      out.crashed = [M.editor.state().source.ruleBookInfo.name, $(".rule-page").textContent.includes("还没有这一步的网页")];
    },

    async makerGuard(out) {
      const M = RV.maker;
      const marks = window.RVMock.marks;
      const press = (scope, label) => Array.from(scope.querySelectorAll("button")).find((b) => b.textContent.trim() === label);
      const seg = (name) => $(`.rule-edit .seg-item[data-value="${name}"]`);
      const name = () => $("#m-ruleBookInfo-name");
      RV.go("maker");
      await sleep(50);
      type($(".url-input"), "https://books.example.test/");
      await M.start();
      await until(() => $(".rule-edit") && $(".rule-values li"));
      out.clean = marks.join();
      // the keyboard stays where it was when the fields are drawn anew
      seg("详情").focus();
      seg("详情").click();
      out.tab = [document.activeElement === seg("详情"), document.activeElement.getAttribute("aria-checked")];
      $(".rule-edit .disclosure").focus();
      $(".rule-edit .disclosure").click();
      out.more = [document.activeElement === $(".rule-edit .disclosure"), document.activeElement.getAttribute("aria-expanded")];
      // unsaved: after a change, not after copying it, again after the next one
      type(name(), "tag.h1@txt");
      out.changed = marks.join();
      await until(() => $('[data-path="ruleBookInfo.name"] .rule-issue'));
      out.badge = [seg("详情").classList.contains("has-badge"), seg("搜索").classList.contains("has-badge")];
      type(name(), "tag.h1@text");
      await until(() => !$('[data-path="ruleBookInfo.name"] .rule-issue'));
      out.badgeGone = !seg("详情").classList.contains("has-badge");
      RV.bridge.copy_text = async () => ({});
      press($(".result-card"), "复制书源").click();
      await until(() => marks.length === 2);
      out.copied = marks.join();
      type(name(), "tag.h2@text");
      out.again = marks.join();
      // a page that is of no use
      press($(".rule-page"), "粘贴这一页的代码").click();
      type($('.paste-page [aria-label="页面网址"]'), "https://books.example.test/b/1");
      type($(".paste-page textarea"), '<html><body><div id="app"></div></body></html>');
      M.state.requests = 12;
      press($(".paste"), "提取规则").click();
      await until(() => !M.state.job && $(".paste .rule-issue") && !$(".paste .rule-issue").hidden);
      out.unusable = [$(".paste .rule-issue").textContent, document.body.textContent.includes("已经用上"), name() ? name().value : M.editor.state().source.ruleBookInfo.name];
      const sent = window.RVMock.calls.slice(-1)[0].params;
      out.sent = [sent.usedRequests, sent.auto.ruleBookInfo.name, sent.source.ruleBookInfo.name];
      // a rule without an end while the workbench is at work: the process they share is left alone
      let restarts = 0;
      RV.bridge.rpc_restart = async () => { restarts += 1; return {}; };
      const call = RV.rpc.call;
      RV.rpc.call = (method, params) => (method === "make_preview" ? new Promise(() => {}) : call(method, params));
      W().job = { kind: "debug", id: 1 };
      name().focus();
      type(name(), "class.slow@text");
      await sleep(20600);
      const said = () => Array.from(document.querySelectorAll(".rule-edit > .rule-issue"), (node) => (node.hidden ? "" : node.textContent)).join("");
      out.waits = [restarts, said().includes("等它结束")];
      W().job = null;
      await sleep(1200);
      out.cut = [restarts, said().includes("已经中断"), document.activeElement === name()];
    },

    async benchUnsaved(out) {
      const marks = window.RVMock.marks;
      const set = async (value) => {
        const first = $("#f-ruleToc-chapterList");
        type(first, value);
        first.dispatchEvent(new Event("change", { bubbles: true }));
        await until(() => JSON.stringify(W().states.get("s0").view).includes(value));
      };
      await bench(["D:\\a.json"]);
      out.clean = marks.join();
      await set("edited@tag.li");
      out.changed = marks.join();
      Array.from(document.querySelectorAll("button")).find((node) => node.textContent.trim() === "导出改动").click();
      await until(() => $(".overlay"));
      out.exported = marks.join();
      await set("other@tag.li");
      out.again = marks.join();
    },

    /* Text in a field that is not left yet counts too: the window can be closed with the caret in it. */
    async benchTyping(out) {
      const marks = window.RVMock.marks;
      const first = () => $("#f-ruleToc-chapterList");
      const leave = (node) => node.dispatchEvent(new Event("change", { bubbles: true }));
      await bench(["D:\\a.json"]);
      const was = first().value;
      type(first(), was + "x");
      out.typed = marks.join();
      type(first(), was);
      out.back = marks.join();
      type(first(), "edited@tag.li");
      leave(first());
      out.left = marks.join();
      await until(() => JSON.stringify(W().states.get("s0").view).includes("edited@tag.li"));
      await sleep(50);
      out.answered = marks.join();
      Array.from(document.querySelectorAll("button")).find((node) => node.textContent.trim() === "导出改动").click();
      await until(() => $(".overlay"));
      marks.length = 0;
      // a number field that gets no number takes its value back
      tab("基本");
      const order = $("#f-customOrder");
      type(order, "abc");
      leave(order);
      out.number = [marks.join(), order.value];
    },

    /* A source of the rule page that was opened in the workbench: only the workbench still asks. */
    async makerToBench(out) {
      const M = RV.maker;
      const marks = window.RVMock.marks;
      const press = (label) => Array.from(document.querySelectorAll("button")).find((b) => b.offsetParent && b.textContent.trim() === label).click();
      RV.go("maker");
      await sleep(50);
      type($(".url-input"), "https://books.example.test/");
      await M.start();
      await until(() => $(".rule-edit") && $(".rule-values li"));
      press("在工作台打开");  // nothing was changed: it can be made again
      await until(() => W().current);
      out.untouched = marks.join();
      RV.go("maker");
      type($("#m-ruleBookInfo-name") || ($('.rule-edit .seg-item[data-value="详情"]').click(), $("#m-ruleBookInfo-name")), "tag.h2@text");
      out.changed = marks.join();
      RV.bridge.made_store = async () => "C:\\demo\\made-2.json";
      press("在工作台打开");
      await until(() => marks.length > 1 && marks[marks.length - 1] === "maker:false");
      out.opened = marks.join();
      const send = RV.rpc.send;
      out.also = [];
      RV.rpc.send = (method, params, handlers) => { if (method === "export") out.also.push(params.alsoKeys); return send(method, params, handlers); };
      press("导出改动");
      await until(() => $(".overlay"));
      out.exported = marks.join();
      // a number that is none (yet) is only in its box
      $(".overlay").remove();
      marks.length = 0;
      RV.go("maker");
      $('.rule-edit .seg-item[data-value="基本"]').click();
      const kind = $("#m-bookSourceType");
      const was = kind.value;
      type(kind, "x");
      out.rough = marks.join();
      type(kind, was);
      out.whole = marks.join();
      // not opened: the rule page keeps asking
      type(kind, "2");
      marks.length = 0;
      RV.bridge.made_store = async () => "C:\\demo\\made-3.json";
      RV.rpc.send = (method, params, handlers) => (method === "load" ? handlers.reply({ error: "读不到" }) : send(method, params, handlers));
      press("在工作台打开");
      await until(() => document.body.textContent.includes("导入失败"));
      out.failed = marks.join();
    },

    async assist(out) {
      await bench(["D:\\a.json"]);
      const control = $("#f-ruleToc-chapterName");
      const key = (k) => control.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true }));
      control.focus();
      control.value = "tag.a@te";
      control.setSelectionRange(8, 8);
      control.dispatchEvent(new InputEvent("input", { bubbles: true }));
      await until(() => $(".assist"));
      out.options = Array.from(document.querySelectorAll(".assist-item code"), (node) => node.textContent);
      key("ArrowDown");
      key("Tab");
      out.value = control.value;
      type(control, "tag.a@txt");
      await until(() => control.closest(".field").querySelector(".linklike"));
      const field = control.closest(".field");
      out.issue = field.querySelector(".rule-issue span").textContent;
      field.querySelector(".linklike").click();
      await until(() => (W().states.get(W().current).diff || []).length);
      out.fixed = [control.value, W().states.get(W().current).working.ruleToc.chapterName, !!field.querySelector(".rule-issue")];
      RV.ruleEditor.close();
    },

    async verify(out) {
      const card = () => document.querySelector(".verify-card");
      const labels = () => Array.from(card().querySelectorAll("button")).map((b) => b.textContent.trim());
      const press = (label) => Array.from(card().querySelectorAll("button")).find((b) => b.textContent.trim() === label).click();
      RV.go("maker");
      await sleep(100);
      type($(".url-input"), "https://guard.example.test/");
      await RV.maker.start();
      await until(() => card());
      out.title = card().querySelector("h2").textContent;
      out.asked = labels();
      out.noGiveUp = !document.querySelector(".make-grid").textContent.includes("做不了");
      out.waiting = $(".make-steps").textContent.includes("等你验证");
      await sleep(600);
      out.stillWaiting = !!card() && !!RV.maker.state.job;
      press("打开网页完成验证");
      await until(() => card().textContent.includes("继续生成"));
      out.opened = labels();
      press("继续生成");
      await until(() => RV.maker.state.done);
      out.status = RV.maker.state.done.status;
      out.cardGone = !card();
    },

    async repair(out) {
      const press = (root, label) => Array.from(root.querySelectorAll("button")).find((b) => b.textContent.trim().startsWith(label)).click();
      const calls = [];
      ["repair_start", "repair_select", "repair_verify", "repair_restore", "repair_write", "repair_forget", "verify_open", "verify_continue"].forEach((method) => {
        const real = RV.bridge[method];
        RV.bridge[method] = (...args) => { calls.push([method, ...args]); return method.startsWith("verify") ? Promise.resolve({}) : real(...args); };
      });
      RV.go("verify");
      RV.verify.choose(await RV.bridge.pick_input("file"));
      $(".stage-file .btn-start").click();
      await until(() => RV.verify.state.phase === "done");
      await sleep(200);
      out.button = Array.from(document.querySelectorAll(".head-actions button")).map((b) => b.textContent.trim())[0];
      press($(".head-actions"), "修复书源");
      await until(() => $(".dialog-wide"));
      out.card = $(".dialog-wide").textContent.includes("不处理") && $(".dialog-wide").textContent.includes("自动保存到原文件，并先备份");
      out.asked = calls.length;
      $(".dialog-wide input").click();
      out.nothingChosen = $(".dialog-actions .btn-primary").disabled;
      $(".dialog-wide input").click();
      $(".dialog-actions .btn-primary").click();
      await until(() => $(".repair-section") && !RV.repair.state.view.running);
      await sleep(100);
      out.sections = Array.from(document.querySelectorAll(".repair-section h2")).map((n) => n.textContent.trim());
      out.fields = !document.querySelector(".repair").textContent.includes("ruleToc");
      const written = () => $(".repair-written").textContent;
      out.written = written().includes("已自动保存到 我的书源合集.json：2 个") && written().includes("备份：");
      press($(".repair-written"), "恢复修复前的文件");
      await until(() => written().includes("已恢复到修复前"));
      press($(".repair-written"), "重试保存");
      await sleep(100);
      out.restored = calls.filter((c) => c[0] === "repair_restore" || c[0] === "repair_write").map((c) => c[0]);
      // another repair holds the file: the restore is refused, and the card shows what is true now
      const real = { view: RV.bridge.repair_view, restore: RV.bridge.repair_restore, forget: RV.bridge.repair_forget };
      const busy = "另一个修复正在写这个文件，完成后再点「重试恢复」";
      let patch = {};
      RV.bridge.repair_view = async (dir) => {
        const view = await real.view(dir);
        return Object.assign(view, { writeback: Object.assign({}, view.writeback, patch) });
      };
      const state = async (changes) => Object.assign(patch, changes);
      RV.bridge.repair_restore = async () => {
        await state({ restoreIncomplete: true, canRestore: true, canRetry: false, canGiveUp: true,
          problems: [{ name: "我的书源合集.json", reason: busy }] });
        return { error: busy };
      };
      press($(".repair-written"), "恢复修复前的文件");
      await until(() => written().includes("重试恢复"));
      out.refused = written().includes(busy) && written().includes("恢复没有完成") && !written().includes("已恢复到修复前")
        && document.body.textContent.split(busy).length > 2; // the card and the toast
      RV.bridge.repair_restore = async () => {
        calls.push(["retry_restore"]);
        await state({ restoreIncomplete: false, restored: true, canRestore: false, canGiveUp: true, problems: [] });
        return RV.bridge.repair_view(RV.repair.state.dir);
      };
      press($(".repair-written"), "重试恢复");
      await until(() => written().includes("已恢复到修复前"));
      out.retried = calls.filter((c) => c[0] === "retry_restore").length;
      RV.bridge.repair_forget = async (dir) => {
        calls.push(["forget"]);
        await state({ restored: false, dropped: true, canGiveUp: false });
        return RV.bridge.repair_view(dir);
      };
      press($(".repair-written"), "不再恢复");
      out.forgot = await until(() => written().includes("以后不再自动写回"));
      Object.assign(RV.bridge, { repair_view: real.view, repair_restore: real.restore, repair_forget: real.forget });
      const box = $(".repair-pick input");
      out.unchecked = !box.checked;
      box.focus();
      box.click();
      await sleep(100);
      out.picked = calls.find((c) => c[0] === "repair_select")[2];
      out.focusKept = document.activeElement.dataset.key === "c2";
      press($(".repair-section[aria-label='等你验证']"), "打开网页完成验证");
      await until(() => calls.some((c) => c[0] === "verify_open"));
      await until(() => $(".repair-verify") && $(".repair-verify").textContent.includes("继续"));
      out.opened = calls.filter((c) => c[0] === "verify_open").length;
      // a later wall of the same source waits for another click
      window.RVMock.push({ ch: "repair", type: "event", dir: RV.repair.state.dir, event: { kind: "make.verify", url: "https://a.example.test/", message: "又要验证", attempt: 2 } });
      await sleep(300);
      out.notByItself = calls.filter((c) => c[0] === "verify_open").length === 1 && !$(".repair-verify").textContent.includes("继续");
      press($(".repair-verify"), "打开网页完成验证");
      await sleep(100);
      press($(".repair-verify"), "继续");
      await sleep(100);
      out.cardGone = !$(".repair-verify") && calls.filter((c) => c[0] === "verify_continue").length === 1;
    },

    async pages(out) {
      RV.go("verify");
      RV.verify.choose(await RV.bridge.pick_input("file"));
      $(".stage-file .btn-start").click();
      await until(() => RV.verify.state.phase === "done");
      await sleep(200);
      $('.list-tools .seg-item[data-value="fail"]').click();
      type($(".list-tools input"), "书");
      await sleep(100);
      RV.verify.expand(3);
      await sleep(100);
      RV.main().scrollTop = 700;
      await sleep(200);
      const before = [RV.main().scrollTop, $(".list-count").textContent, ($(".row.is-open strong") || {}).textContent];
      await bench(["D:\\a.json"]);
      tab("JSON");
      await sleep(100);
      type($("textarea.json"), "{ draft");
      RV.go("history");
      await sleep(200);
      RV.go("verify");
      await sleep(400);
      out.before = before;
      out.after = [RV.main().scrollTop, $(".list-count").textContent, ($(".row.is-open strong") || {}).textContent];
      out.search = $(".list-tools input").value;
      out.filter = $('.list-tools .seg-item[aria-checked="true"]').dataset.value;
      RV.go("workbench");
      await sleep(300);
      out.draft = ($("textarea.json") || {}).value;
    },

    async log(out) {
      // a headless dump draws no further frames of its own
      window.requestAnimationFrame = (fn) => setTimeout(fn, 16);
      RV.go("verify");
      RV.verify.choose(await RV.bridge.pick_input("file"));
      RV.bridge.batch_start = async () => ({ runDir: "D:\\run" });
      $(".stage-file .btn-start").click();
      await sleep(300);
      $(".logbox .disclosure").click();
      const pre = () => $("pre.log");
      const lines = (from, count) => { for (let i = from; i < from + count; i += 1) window.RVMock.push({ ch: "batch", type: "line", line: "line " + i }); };
      lines(0, 2500);
      await sleep(400);
      const shown = () => pre().textContent.split("\n").filter(Boolean);
      out.kept = shown().length >= 2000 && shown().length < 2050;
      out.atBottom = pre().scrollHeight - pre().scrollTop - pre().clientHeight < 2;
      pre().scrollTop = 0;
      lines(2500, 10);
      await sleep(400);
      out.stayed = pre().scrollTop < 400;
      out.last = shown().pop();
    },
  };

  (async () => {
    await until(() => RV.ready);
    const out = {};
    try {
      await cases[new URLSearchParams(location.search).get("case")](out);
    } catch (error) {
      out.error = String(error && error.stack ? error.stack : error);
    }
    document.documentElement.dataset.result = JSON.stringify(out);
  })();
})();
