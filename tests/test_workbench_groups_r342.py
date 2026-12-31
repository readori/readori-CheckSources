"""R342: groups and tags of many sources at once (source_edit label functions and the workbench requests)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from validator import source_edit as se
from validator import workbench_cli as wb

GROUPS = ["玄幻, 精品", "精品；都市", "都市,搜索失效", "", None, "玄幻,玄幻，都市"]


def _server(tmp_path: Path, tags: list[str | None] | None = None) -> tuple[wb.RpcServer, Any]:
    sources = []
    for index, group in enumerate(GROUPS):
        source = {"bookSourceUrl": f"https://s{index}.example.test", "bookSourceName": f"源{index}", "ruleToc": {"chapterList": "li"}}
        if group is not None:
            source["bookSourceGroup"] = group
        if tags and tags[index]:
            source["customTag"] = tags[index]
        sources.append(source)
    path = tmp_path / "in.json"
    path.write_text(json.dumps(sources, ensure_ascii=False), encoding="utf-8")
    frames: list[dict[str, Any]] = []
    server = wb.RpcServer(frames.append)

    def ask(method: str, **params: Any) -> Any:
        frames.clear()
        server.handle({"id": 1, "method": method, "params": params})
        return frames[-1].get("result", frames[-1].get("error"))

    ask("load", path=str(path))
    return server, ask


def _values(server: wb.RpcServer, path: str = "bookSourceGroup") -> list[Any]:
    return [doc.working.get(path) for doc in server.docs.values()]


@pytest.mark.parametrize("raw, edits, text", [
    ("a,b", {"a": "b", "b": "a"}, "b,a"),  # swapped
    ("a,b,c", {"a": "b"}, "b,c"), ("a;b；c", {"b": None}, "a,c"), ("a", {"a": None}, ""),
    ("a; b", {"x": "y"}, None), ("a,a", {}, None), (None, {"a": "b"}, None), (7, {"a": "b"}, None),
    ("a,A", {"a": "x"}, "x,A"),
])
def test_every_name_is_looked_up_once(raw: Any, edits: dict[str, str | None], text: str | None) -> None:
    assert se.relabelled(se.GROUP_PATH, raw, edits) == text


def test_a_tag_is_one_name() -> None:
    assert se.relabelled(se.TAG_PATH, "a,b", {"a": "x"}) is None and se.relabelled(se.TAG_PATH, "a,b", {"a,b": "x"}) == "x"


@pytest.mark.parametrize("old, new", [("a", ""), ("a", "  "), ("a", "b,c"), ("a", "b；c"), ("a", "正文失效"), ("a", "校验超时"),
                                      ("搜索失效", "a"), ("a", 5)])
def test_names_that_cannot_be_used(old: str, new: Any) -> None:
    with pytest.raises(ValueError):
        se.check_label_edits(se.GROUP_PATH, {old: new})


def test_status_names_can_be_taken_off() -> None:
    assert se.check_label_edits(se.GROUP_PATH, {"搜索失效": None, "a": " b ", "c": "c"}) == {"搜索失效": None, "a": "b"}


@pytest.mark.parametrize("name", ["✅ ok", "x ❌", "⚠️ x", "验证通过", "校验超时", "失效", "好网站", "all pass", " "])
def test_tag_names_the_app_would_read_as_a_check_result(name: str) -> None:
    with pytest.raises(ValueError):
        se.check_label_edits(se.TAG_PATH, {"收藏": name})


def test_a_tag_may_have_a_comma_and_an_old_plain_status_can_be_renamed() -> None:
    assert se.check_label_edits(se.TAG_PATH, {"收藏": "a, b", "验证通过": "常看"}) == {"收藏": "a, b", "验证通过": "常看"}
    with pytest.raises(ValueError):
        se.check_label_edits(se.TAG_PATH, {"✅ 验证通过": "常看"})


def test_only_the_exact_tags_of_a_check_are_locked() -> None:
    for name in ("✅ 验证通过", "✅验证通过", "⚠️ 抓取异常", "⚠️ 详情异常", "⚠️ 正文异常", "❌ 无法访问", "⚠️ 需要登录/验证", "⚠️ 可以阅读，发现失效"):
        assert se.is_status_label(se.TAG_PATH, name), name
    for name in ("✅ 精选", "⚠️ 慎用", "❌ 不看", "验证通过"):
        assert not se.is_status_label(se.TAG_PATH, name), name
    assert se.check_label_edits(se.TAG_PATH, {"⚠️ 慎用": "慎用"}) == {"⚠️ 慎用": "慎用"}
    source = {"bookSourceGroup": "校验超时", "customTag": "⚠️ 慎用", "bookSourceComment": "// Error: boom"}
    assert se.label_changes(source, {}, {"⚠️ 慎用": None}) == {"customTag": None}


def test_the_names_of_a_check_come_last(tmp_path: Path) -> None:
    tags = ["✅ 验证通过", "✅ 验证通过", "✅ 验证通过", "收藏", None, None]
    answer = _server(tmp_path, tags)[1]("labels")
    assert [tag["name"] for tag in answer["tags"]] == ["收藏", "✅ 验证通过"] and answer["groups"][-1]["name"] == "搜索失效"


def test_taking_off_a_checks_tag_takes_its_groups_and_error_text_along() -> None:
    source = {"bookSourceGroup": "我的,校验超时", "customTag": "❌ 无法访问", "bookSourceComment": "// Error: boom\n\n备注"}
    assert se.label_changes(source, {"我的": "你的"}, {"❌ 无法访问": None}) == {
        "bookSourceGroup": "你的", "customTag": None, "bookSourceComment": "备注"}
    assert se.label_changes({**source, "bookSourceGroup": "校验超时", "bookSourceComment": "// Error: x"}, {}, {"❌ 无法访问": None}) == {
        "bookSourceGroup": None, "customTag": None, "bookSourceComment": None}
    assert se.label_changes({"customTag": "❌ 无法访问"}, {}, {"❌ 无法访问": None}) == {"customTag": None}
    assert se.label_changes({**source, "customTag": "收藏"}, {}, {"收藏": None}) == {"customTag": None}


def test_the_list_of_groups(tmp_path: Path) -> None:
    answer = _server(tmp_path)[1]("labels")
    assert answer["groups"] == [{"name": "都市", "count": 3, "locked": False}, {"name": "玄幻", "count": 2, "locked": False},
                                {"name": "精品", "count": 2, "locked": False}, {"name": "搜索失效", "count": 1, "locked": True}]
    assert answer["tags"] == [] and "校验超时" in answer["statusNames"]


def test_rename_merge_and_remove_are_one_step_per_source(tmp_path: Path) -> None:
    server, ask = _server(tmp_path)
    answer = ask("relabel", groups={"玄幻": "都市", "都市": "玄幻", "搜索失效": None, "不存在": "x"})
    assert _values(server) == ["都市,精品", "精品,玄幻", "玄幻", "", None, "都市,玄幻"]
    assert list(answer["changed"]) == ["s0", "s1", "s2", "s5"] and answer["changed"]["s2"] == {"bookSourceGroup": "玄幻"}
    state = ask("edit", sourceKey="s2", op="undo")
    assert state["working"]["bookSourceGroup"] == "都市,搜索失效" and not state["changed"]
    ask("relabel", groups={"都市": "精品", "玄幻": "精品"})
    assert _values(server) == ["精品", "精品", "精品,搜索失效", "", None, "精品"]
    ask("relabel", groups={"精品": None})
    assert _values(server) == [None, None, "搜索失效", "", None, None]


def test_a_source_renamed_back_counts_as_unchanged(tmp_path: Path) -> None:
    _server_, ask = _server(tmp_path)
    assert ask("relabel", groups={"都市": "都会"})["same"] == []
    answer = ask("relabel", groups={"都会": "都市"})
    # the others were written with other separators: their text is not what was imported
    assert answer["same"] == ["s2"] and list(answer["changed"]) == ["s1", "s2", "s5"]


def test_a_refused_name_changes_nothing(tmp_path: Path) -> None:
    server, ask = _server(tmp_path)
    assert "逗号" in ask("relabel", groups={"玄幻": "好书", "都市": "a,b"})
    assert not any(doc.changed for doc in server.docs.values())


def test_tags_and_groups_together_and_back_after_a_restart(tmp_path: Path) -> None:
    tags = ["收藏", "✅ 验证通过", None, "收藏", None, None]
    server, ask = _server(tmp_path, tags)
    assert [(tag["name"], tag["count"], tag["locked"]) for tag in ask("labels")["tags"]] == [("收藏", 2, False), ("✅ 验证通过", 1, True)]
    answer = ask("relabel", groups={"精品": "好书"}, tags={"收藏": "常看", "✅ 验证通过": None})
    assert _values(server, "customTag") == ["常看", None, None, "常看", None, None]
    assert answer["changed"]["s0"] == {"bookSourceGroup": "玄幻,好书", "customTag": "常看"}
    assert len(server.docs["s0"]._undo) == 1
    again, ask_again = _server(tmp_path, tags)
    ask_again("relabel", values=answer["changed"])
    assert [doc.working for doc in again.docs.values()] == [doc.working for doc in server.docs.values()]


def test_only_the_changed_sources_are_exported(tmp_path: Path) -> None:
    _server_, ask = _server(tmp_path)
    ask("relabel", groups={"玄幻": "好书"})
    exported = ask("export", onlyChanged=True)["sources"]
    assert [source["bookSourceGroup"] for source in exported] == ["好书,精品", "好书,都市"]
