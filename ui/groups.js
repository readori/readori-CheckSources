"use strict";

/* 「编辑分组」 of the workbench: rename, merge, replace in or take off the groups (and the App's tags) of all loaded
 * sources.  Everything is a draft until 「保存」, which is one request.  Same rules as the App (GroupEditDraft.swift);
 * validator/source_edit.py checks the names again. */
(function () {
  const RV = window.RV;
  const { h, button, iconButton, titled, toast, confirmBox, formatNumber } = RV;

  const GROUP_HELP = [
    "直接改名字，或勾选后合并、移除；点「保存」才会改到书源上。改成同一个名字就是合并，两个名字也可以互换。",
    "移除只是从书源上摘掉分组，不删除书源。校验写入的状态分组只能移除，不能改名。",
    "保存后和其他修改一样：可以在每条书源上撤销，用「导出改动」写成文件，原来的文件不动。",
  ];
  const TAG_HELP = ["App 导出的书源里带的标签，每条书源最多一个，改法和分组相同。", "校验写入的标签只能移除，不能改名；移除时会同时清掉校验分组和错误备注，和 App 一样。"];

  /* One list of names with its tools.  `isReserved(name)`: the App would read it as a check result. */
  function part(title, help, items, isReserved, onChange) {
    const what = title === "分组" ? "分组名" : title;
    const rows = items.map((item) => ({ original: item.name, count: item.count, locked: item.locked, name: item.name, removed: false, picked: false }));
    const target = (row) => row.name.trim();
    const isChanged = (row) => row.removed || target(row) !== row.original;
    const picked = () => rows.filter((row) => row.picked);

    function issue(row) {
      if (row.removed || !isChanged(row)) return "";
      const name = target(row);
      if (!name) return what + "不能为空";
      if (title === "分组" && /[,;，；]/.test(name)) return "分组名不能含逗号或分号";
      return isReserved(name) ? "这个名字是校验结果用的，请换一个" : "";
    }

    function note(row, counts) {
      if (row.removed) return `将移除「${row.original}」`;
      const wrong = issue(row);
      if (wrong) return wrong;
      const merged = counts.get(target(row)) > 1;
      if (isChanged(row)) return `${row.original} → ${target(row)}` + (merged ? "，将合并" : "");
      return merged ? "其他名字将合并到这里" : row.locked ? "校验写入的，只能移除，不能改名" : "";
    }

    function refresh() {
      const counts = new Map();
      rows.forEach((row) => { if (!row.removed) counts.set(target(row), (counts.get(target(row)) || 0) + 1); });
      rows.forEach((row) => {
        const { box, input, text, revert } = row.nodes;
        box.checked = row.picked;
        if (input.value !== row.name) input.value = row.name;
        input.disabled = row.locked || row.removed;
        input.setAttribute("aria-invalid", issue(row) ? "true" : "false");
        text.textContent = note(row, counts);
        text.className = "label-note" + (issue(row) ? " tone-bad" : "");
        revert.disabled = !isChanged(row);
      });
      const chosen = picked();
      all.checked = chosen.length === rows.length;
      all.indeterminate = chosen.length > 0 && chosen.length < rows.length;
      allText.textContent = chosen.length ? `已选 ${chosen.length} 个` : "全选";
      swap.querySelector("span").textContent = chosen.length ? "替换已选" : "全部替换";
      swap.disabled = !find.value;
      merge.disabled = chosen.filter((row) => !row.locked).length < 2 || !into.value.trim();
      remove.disabled = !chosen.length;
      onChange();
    }

    const field = (label) => h("input.input", { type: "text", placeholder: label, "aria-label": `${title}：${label}`, spellcheck: "false", oninput: refresh });
    const find = field("查找");
    const replacement = field("替换为（留空即删掉）");
    const into = field("合并为");
    const swap = button("全部替换", { kind: "soft", small: true, onclick: () => {
      const chosen = picked();
      const hits = (chosen.length ? chosen : rows).filter((row) => !row.locked && !row.removed && row.name.includes(find.value));
      hits.forEach((row) => (row.name = row.name.split(find.value).join(replacement.value)));
      if (!hits.length) toast(`没有${what}含「${find.value}」`);
      refresh();
    } });
    const merge = button("合并已选", { kind: "soft", small: true, onclick: () => {
      picked().filter((row) => !row.locked).forEach((row) => Object.assign(row, { name: into.value.trim(), removed: false }));
      refresh();
    } });
    const remove = button("移除已选", { kind: "soft", small: true, onclick: () => {
      picked().forEach((row) => Object.assign(row, { name: row.original, removed: true }));
      refresh();
    } });
    const all = h("input", { type: "checkbox", onchange: () => { rows.forEach((row) => (row.picked = all.checked)); refresh(); } });
    const allText = h("span");

    const list = rows.map((row) => {
      const nodes = row.nodes = {
        box: h("input", { type: "checkbox", "aria-label": `选择 ${row.original}`, onchange: () => {
          row.picked = nodes.box.checked;
          if (row.picked && !row.locked && !into.value) into.value = target(row);
          refresh();
        } }),
        input: h("input.input", { type: "text", "aria-label": `${row.original} 的新名字`, spellcheck: "false", oninput: () => { row.name = nodes.input.value; refresh(); } }),
        text: h("p.label-note", { role: "status" }),
        revert: iconButton("undo", `撤销对 ${row.original} 的改动`, () => { Object.assign(row, { name: row.original, removed: false }); refresh(); nodes.box.focus(); }),
      };
      return h("div.label-row", nodes.box, h("span.source-main", h("strong", { title: row.original }, row.original), h("small", `${formatNumber(row.count)} 条书源`)),
        nodes.input, nodes.revert, nodes.text);
    });

    return {
      node: h("section.labels-part", { "aria-label": title },
        titled("h3", title, help),
        rows.length ? [
          h("div.labels-tools", find, replacement, swap),
          h("div.labels-tools", h("label.labels-all", all, allText), into, merge, remove),
          h("div.label-list", list),
        ] : h("p", "这些书源都没有分组。")),
      refresh: () => rows.length && refresh(),
      changed: () => rows.filter(isChanged),
      wrong: () => rows.some((row) => issue(row)),
      edits: () => Object.fromEntries(rows.filter(isChanged).map((row) => [row.original, row.removed ? null : target(row)])),
    };
  }

  /* call(method, params): an rpc request of the workbench.  adopt(answer): shows the new groups, returns how many sources changed. */
  RV.editGroups = async function editGroups({ call, adopt }) {
    let now;
    try {
      now = await call("labels", {});
    } catch (error) {
      toast(error.message, "bad");
      return;
    }
    const parts = [part("分组", GROUP_HELP, now.groups, (name) => name.includes("失效") || now.statusNames.includes(name), () => update())];
    if (now.tags.length) parts.push(part("标签", TAG_HELP, now.tags, (name) => now.tagStatusWords.some((word) => name.includes(word)), () => update()));

    const title = parts[1] ? "编辑分组与标签" : "编辑分组";
    const summary = h("span.labels-summary", { role: "status" });
    const changed = () => parts.flatMap((item) => item.changed());
    function update() {
      const rows = changed();
      const removed = rows.filter((row) => row.removed).length;
      summary.textContent = rows.length ? [rows.length - removed ? `改名 ${rows.length - removed} 个` : "", removed ? `移除 ${removed} 个` : ""].filter(Boolean).join("，") : "没有改动";
      save.disabled = !rows.length || parts.some((item) => item.wrong());
    }

    const previous = document.activeElement;
    const close = () => { RV.closePopover(); layer.remove(); if (previous && previous.focus) previous.focus(); };
    const cancel = async () => {
      if (!changed().length || (await confirmBox({ title: "放弃未保存的改动？", body: "刚才改的名字都不会保留。", ok: "放弃改动", cancel: "继续编辑", danger: true }))) close();
    };
    const save = button("保存", { kind: "primary", onclick: async () => {
      save.disabled = true;
      try {
        const count = adopt(await call("relabel", { groups: parts[0].edits(), tags: parts[1] ? parts[1].edits() : {} }));
        close();
        toast(`已改 ${formatNumber(count)} 条书源，用「导出改动」写成文件`, "ok");
      } catch (error) {
        toast("没有保存：" + error.message, "bad");
        update();
      }
    } });
    const dialog = h("div.dialog.dialog-labels", { role: "dialog", "aria-modal": "true", "aria-label": title },
      h("h2", title),
      h("div.labels-body", parts.map((item) => item.node)),
      h("div.dialog-actions", summary, button("取消", { kind: "soft", onclick: cancel }), save));
    const layer = h("div.overlay", { onkeydown: (event) => {
      if (event.key === "Escape" && !document.querySelector(".popover")) cancel();  // the first Esc only closes an open explanation
      if (event.key !== "Tab") return;
      const stops = Array.from(dialog.querySelectorAll("button, input")).filter((node) => !node.disabled);
      const edge = event.shiftKey ? stops[0] : stops[stops.length - 1];
      if (document.activeElement !== edge) return;
      event.preventDefault();
      stops[event.shiftKey ? stops.length - 1 : 0].focus();
    } }, dialog);
    document.body.appendChild(layer);
    update();
    parts.forEach((item) => item.refresh());
    (dialog.querySelector(".label-row input.input:not(:disabled)") || dialog.querySelector(".dialog-actions button")).focus();
  };
})();
