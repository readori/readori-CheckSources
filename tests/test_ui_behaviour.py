"""Behaviour of the web page, in a headless Edge (no window) on top of ui/dev/mock.js; scenarios in ui_probe.js."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _browser() -> str | None:
    for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES")):
        path = Path(base or "") / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if base and path.is_file():
            return str(path)
    return shutil.which("msedge") or shutil.which("chromium") or shutil.which("google-chrome")


@pytest.fixture(scope="module")
def page(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("page")
    shutil.copytree(ROOT / "ui", base / "ui")
    shutil.copytree(ROOT / "assets", base / "assets")
    shutil.copy(ROOT / "tests" / "ui_probe.js", base / "ui" / "ui_probe.js")
    index = base / "ui" / "index.html"
    index.write_text(index.read_text(encoding="utf-8").replace("</body>", '<script src="ui_probe.js"></script>\n</body>'),
                     encoding="utf-8")
    return index


def run(page: Path, tmp_path: Path, case: str, size: str = "1180,780", more: str = "") -> dict:
    browser = _browser()
    if not browser:
        pytest.skip("no Chromium-based browser")
    done = subprocess.run(
        [browser, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={tmp_path / 'profile'}",
         f"--window-size={size}", "--virtual-time-budget=30000", "--dump-dom", f"{page.as_uri()}?mock=1&case={case}{more}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    found = re.search(r'data-result="([^"]*)"', done.stdout)
    assert found, done.stdout[:2000] + done.stderr[-2000:]
    result = json.loads(html.unescape(found.group(1)))
    assert "error" not in result, result["error"]
    return result


@pytest.mark.parametrize("size", ["1180,780", "900,620"])
def test_explanations_wait_behind_their_button(page: Path, tmp_path: Path, size: str) -> None:
    out = run(page, tmp_path, "hints", size)
    assert out["problems"] == []
    texts = {name: "\n".join(lines) for name, lines in out["texts"].items()}
    for name, words in {"verify": ("每个书源都实测一遍", "支持 JSON 和 JSON5", "标准：推荐。", "校验书源"),
                        "advanced": ("同时检查多少个书源",), "workbench": ("一次修一个书源", "在工作台打开"),
                        "maker": ("首页、分类页", "复制、保存", "暂不支持音频"), "making": ("每一步做完",),
                        "editor": ("目录列表章节节点",)}.items():
        assert all(word in texts[name] for word in words), (name, texts[name])
    assert out["escape"] and out["goneWithItsButton"] and out["staysWhileMaking"] and out["closesOnScroll"]
    assert out["closesWhenFocusLeaves"] and out["menuKeys"]
    # states, limits and what the tool will not do are never hidden
    assert out["standard"] == "" and "高级设置" in out["custom"]
    assert "会真实访问" in out["workbenchPage"] and "会真实访问" in out["debugPage"]
    assert "不代做、不绕过" in out["limits"] and "不代做、不绕过" in out["limitsWhileMaking"] and "已经请求" in out["counted"]


CONSOLE_PROBE = """<script>
(() => {
  const problems = [], texts = [];
  for (const node of document.querySelectorAll("section[hidden], .panel[hidden], details")) { node.hidden = false; if ("open" in node) node.open = true; }
  if (typeof renderEditor === "function") { renderEditor(); for (const node of document.querySelectorAll(".panel")) node.hidden = false; }
  for (const node of document.querySelectorAll("button.info")) {
    const about = node.getAttribute("aria-label"), text = document.getElementById(node.getAttribute("aria-controls"));
    const state = () => [node.getAttribute("aria-expanded"), text.checkVisibility()].join();
    if (!about.startsWith("说明：") || node.tabIndex !== 0) problems.push(about + ": not a named button");
    if (state() !== "false,false") problems.push(about + ": open at first");
    node.firstElementChild.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    if (state() !== "true,true") problems.push(about + ": does not open");
    texts.push(text.textContent);
    if (document.documentElement.scrollWidth > innerWidth) problems.push(about + ": wider than the window");
    node.click();
    if (state() !== "false,false") problems.push(about + ": does not close");
  }
  document.documentElement.dataset.result = JSON.stringify({ problems, texts, visible: document.body.innerText });
})();
</script></body>"""


@pytest.mark.parametrize("name, words, kept", [
    ("index.html", ("Cloudflare 提供", "逐步调试", "同样的标准"), ("尚未填写访问令牌", "会发到服务器验证，书源和结果会保存")),
    ("debug.html", ("在浏览器里编辑书源", "256 KB", "不需要先调试", "留空 = 完整校验", "不新增一条书源", "fix-report.json", "懒加载图", "@CSS:ul>li",
      "有多条时选择一条", "测字段时"),
     ("会发到服务器执行，只暂存在内存里", "刷新页面后需要重新载入", "尚未填写")),
])
def test_explanations_of_the_console_pages_wait_behind_their_button(tmp_path: Path, name: str, words: tuple[str, ...],
                                                                    kept: tuple[str, ...]) -> None:
    text = (ROOT / "cloudflare" / "public" / name).read_text(encoding="utf-8")
    page = tmp_path / name
    page.write_text(text.replace("</body>", CONSOLE_PROBE), encoding="utf-8")
    out = run(page, tmp_path, "", "560,800")
    assert out["problems"] == [] and all(any(word in line for line in out["texts"]) for word in words)
    assert all(word in out["visible"] for word in kept)


def test_an_answer_does_not_take_focus_typing_or_clicks(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "focus")
    assert out["sameNode"] and out["typed"] == "typed@text" and out["caret"] == 3
    assert out["first"] == "class.new@tag.li" and out["marked"] and out["buttonsKept"]
    assert out["tested"] == "final@text"


def test_edits_go_back_after_a_crash(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "resync")
    assert out == {"rows": 1001, "docs": 1001, "first": "edited@tag.li"}


def test_edits_of_a_file_that_cannot_be_read_wait_for_it(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "resyncPartial")
    # A cannot be read: B moves to s0 and keeps its own edit; A's edit is held
    assert out["partial"] == [1, 1, "s0", ["s0=edit of B"], ["edit of A"]] and out["told"]
    assert out["other"] == [["s0=edit of B"], 1]  # other sources in that file: nothing goes onto them
    assert out["back"] == [["s0=edit of B", "s1=edit of A"], 0]


@pytest.mark.parametrize("size, more, sections", [("1180,780", "", ["分组"]), ("900,620", "&tags=1", ["分组", "标签"])])
def test_groups_of_many_sources_are_edited_as_one_draft(page: Path, tmp_path: Path, size: str, more: str, sections: list[str]) -> None:
    out = run(page, tmp_path, "groups", size, more)
    assert out["before"] == ["常用", "小说", "常用,小说"] and out["closed"] and out["sections"] == sections
    assert "逗号" in out["refused"][0] and out["refused"][1] and "校验结果用的" in out["status"][0] and out["status"][1]
    assert out["merged"] == ["小说 → 常用，将合并", "其他名字将合并到这里", False]
    assert out["swapped"] == ["小说 → 常用", "常用 → 小说", "改名 2 个"] and out["untouched"] and out["fits"]
    assert out["kept"] == "小说 → 常用"
    assert out["saved"] == [1, "小说", "常用", "小说,常用"] and out["shown"] == "小说" and out["marked"]
    assert out["afterCrash"] == ["小说", "常用", "小说,常用", 0]
    assert out["draft"] == ["小说 → 大说", "将移除「常用」", "改名 1 个，移除 1 个"] and out["reverted"] == ""
    assert out["replaced"] == ["大说", "常用", "大说,常用"] and out["cancelled"]


def test_sources_renamed_back_lose_their_mark(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "groupsBack")
    assert out["marks"] == [0, True, 0] and out["kept"] == 0


def test_json_drafts_and_later_changes(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "json")
    assert out["reset"] == [False, False, True]
    assert out["fresh"] == "有未应用的修改" and out["stale"] == "书源在草稿之后改过"
    assert out["cancelled"] == "changed elsewhere" and out["applied"] == ["from draft", True]


def test_values_with_line_breaks_are_kept_and_not_seen_as_typing(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "lines")
    assert out == {"before": "INPUT", "after": ["TEXTAREA", "第一行\n第二行", True], "sent": 0}


def test_the_log_is_closed_until_asked_for(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "logChoice")
    assert out == {"closed": True, "saved": True, "failed": ["failed", True], "opened": [False, True]}


def test_the_maker_stops_when_the_child_dies(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "maker")
    assert out == {"before": True, "after": False, "status": "error", "told": True}


@pytest.mark.parametrize("size", ["1180,780", "900,620"])
def test_made_rules_are_edited_in_place(page: Path, tmp_path: Path, size: str) -> None:
    out = run(page, tmp_path, "makerEdit", size)
    assert out["title"] == "做好了" and "searchUrl" in out["first"] and "ruleSearch.kind" not in out["first"] and not out["wide"]
    assert out["value"] == "山海旧事" and out["broken"] == "取不到内容"
    assert out["dirty"] == ["规则已改，尚未重新验证", "已改，未验证", True]
    assert out["candidates"] == 3 and out["focusInside"] and out["taken"] == ["class.name@text", False, True]
    assert (out["fixed"], out["undone"], out["redone"]) == ("tag.h1@text", "tag.h1@txt", "tag.h1@text")
    assert out["restored"] == ["class.name@text", False]
    assert "class.名字" in out["asked"] and "@href" not in out["asked"] and out["closed"]
    assert not out["composing"] and out["after"] == ["@html"] and out["active"] == "assist-0"
    assert out["inserted"] == "class.name@html" and out["gone"]
    assert "@text" in out["behind"] and ".0" in out["behind"] and "||" not in "".join(out["asked"]) and "@href" not in out["behind"]
    assert out["moved"] == "assist-1" and out["onScreen"]
    assert out["sameAgain"] == "已验证" and out["before"] == 0 and out["verified"] == ["验证通过", "已验证", 1] and out["exported"]
    assert out["blocked"] == ["", "正文", "必填", "m-ruleContent-content"]
    assert out["stale"] == 1 and out["tried"] == "make_try:search"
    assert out["asks"] == "重新开始？" and out["kept"]


def test_page_code_can_be_pasted(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "makerPaste", "900,620")
    assert out["empty"] == "先粘贴至少一页" and "网址" in out["noUrl"][0] and out["noUrl"][1]
    assert "元素" in out["shell"][0] and out["shell"][1:] == [False, "没做成"]
    assert out["file"] == [True, "已读入 chapter.html"] and out["stays"] == "maker" and out["two"] == 2 and not out["wide"]
    assert out["made"] == ["规则提取出来了，还没有联网验证", "未联网验证", True, False]
    assert out["sent"] == ["stage,text,url", False] and out["methods"] == "make_paste,make_paste"


def test_a_blocked_run_goes_on_with_a_pasted_page(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "makerContinue")
    assert out["title"] == "网站拦下了访问" and out["kept"] == "class.name@text" and out["stage"] == "content"
    assert out["merged"] == ["tag.h2@text", "id.content@html", False] and out["sent"] == "tag.h2@text" and out["undone"] == ""
    assert out["crashed"] == ["tag.h2@text", True]


def test_made_rules_guard_the_keyboard_the_edits_and_the_shared_process(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "makerGuard")
    assert out["tab"] == [True, "true"] and out["more"] == [True, "true"]
    assert out["badge"] == [True, False] and out["badgeGone"]
    assert out["clean"] == "" and out["changed"] == "maker:true"
    assert out["copied"] == "maker:true,maker:false" and out["again"] == "maker:true,maker:false,maker:true"
    assert "用不上" in out["unusable"][0] and out["unusable"][1:] == [False, "tag.h2@text"]
    assert out["sent"] == [12, "class.name@text", "tag.h2@text"]
    assert out["waits"] == [0, True] and out["cut"] == [1, True, True]


def test_edits_in_the_workbench_are_unsaved_until_exported(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "benchUnsaved")
    assert out["clean"] == "" and out["changed"] == "workbench:true"
    assert out["exported"] == "workbench:true,workbench:false" and out["again"] == "workbench:true,workbench:false,workbench:true"


def test_text_still_being_typed_is_unsaved(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "benchTyping")
    assert out["typed"] == "workbench:true" and out["back"] == "workbench:true,workbench:false"
    assert out["left"] == out["answered"] == "workbench:true,workbench:false,workbench:true"
    assert out["number"][0] == "workbench:true,workbench:false" and out["number"][1] != "abc"


def test_a_source_opened_in_the_workbench_is_unsaved_there_only(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "makerToBench")
    assert out["untouched"] == "" and out["changed"] == "maker:true"
    assert out["opened"] == "maker:true,workbench:true,maker:false"
    assert out["exported"] == "maker:true,workbench:true,maker:false,workbench:false"
    assert [len(keys) for keys in out["also"]] == [2]  # both made sources go into the file, changed since or not
    assert out["rough"] == "maker:true" and out["whole"] == "maker:true,maker:false"
    assert out["failed"] == ""


def test_the_workbench_boxes_suggest_and_check(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "assist")
    assert out["options"] == ["@text", "@textNodes"] and out["value"] == "tag.a@textNodes"
    assert out["issue"] == "没有 @txt 这种取值" and out["fixed"] == ["tag.a@text", "tag.a@text", False]


def test_the_maker_waits_for_the_user_to_verify(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "verify")
    assert out["title"] == "等你验证" and out["asked"] == ["打开网页完成验证", "停止"] and out["noGiveUp"]
    assert out["waiting"] and out["stillWaiting"]
    assert out["opened"] == ["继续生成", "重新打开网页", "停止"]
    assert out["status"] == "pass" and out["cardGone"]


def test_sources_that_can_be_read_have_a_count_and_a_filter_of_their_own(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "readable")
    assert out["onByDefault"] and out["count"] > 0 and out["rows"] and out["icons"] and not out["overflow"]


def test_repairing_failed_sources(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "repair")
    assert out["button"].startswith("修复书源（") and out["card"] and out["asked"] == 0 and out["nothingChosen"]
    assert [title.split("（")[0] for title in out["sections"]] == ["已修好", "部分可用", "等你验证", "没修好", "不处理"]
    assert out["written"] and out["restored"] == ["repair_restore", "repair_write"]
    assert out["refused"] and out["retried"] == 1 and out["forgot"]
    assert out["fields"] and out["unchecked"] and out["picked"] == [2] and out["focusKept"]
    assert out["opened"] == 1 and out["notByItself"] and out["cardGone"]


def test_leaving_a_page_keeps_its_state(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "pages")
    assert out["after"] == out["before"] and out["before"][0] > 0 and out["before"][2]
    assert out["search"] == "书" and out["filter"] == "fail" and out["draft"] == "{ draft"


def test_the_log_appends_and_only_follows_at_the_bottom(page: Path, tmp_path: Path) -> None:
    out = run(page, tmp_path, "log")
    assert out == {"kept": True, "atBottom": True, "stayed": True, "last": "line 2509"}
