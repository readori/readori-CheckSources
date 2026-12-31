"""Static checks of the web front end in ui/: security rules, optional maker files, field drift and contrast."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"
INDEX = (UI / "index.html").read_text(encoding="utf-8")
SCRIPTS = {p.relative_to(UI).as_posix(): p.read_text(encoding="utf-8") for p in UI.rglob("*.js")}
STYLES = {p.name: p.read_text(encoding="utf-8") for p in UI.glob("*.css")}
RELEASE = {name: text for name, text in SCRIPTS.items() if not name.startswith("dev/")}


def test_content_security_policy_is_strict() -> None:
    match = re.search(r'http-equiv="Content-Security-Policy"\s+content="([^"]+)"', INDEX)
    assert match, "index.html has no CSP"
    directives = dict(part.strip().split(" ", 1) for part in match.group(1).split(";") if part.strip())
    assert directives == {
        "default-src": "'none'",
        "script-src": "'self'",
        "style-src": "'self'",
        "img-src": "'self' data:",
        "font-src": "'none'",
        "connect-src": "'none'",
        "base-uri": "'none'",
        "form-action": "'none'",
    }


def test_no_inline_script_or_style_in_the_page() -> None:
    assert not re.search(r"<style|\sstyle=|\son[a-z]+=", INDEX)
    assert not re.search(r"<script(?![^>]*\ssrc=)", INDEX)


@pytest.mark.parametrize("name", sorted({"index.html": INDEX, **SCRIPTS, **STYLES}))
def test_no_remote_resources(name: str) -> None:
    text = {"index.html": INDEX, **SCRIPTS, **STYLES}[name]
    for url in re.findall(r"""(?:https?|wss?|ftp):/{2}[^\s"'`<>)]*""", text):
        host = url.split("//", 1)[1].split("/", 1)[0]
        allowed = url == "http://www.w3.org/2000/svg" or re.match(r"([\w.-]*\.)?example\.(test|com)\b", host)
        # "https://" + something built at run time (mock data) has no host here.
        built = "${" in host and all(".example.test" in line for line in text.splitlines() if url in line)
        assert allowed or built or not re.match(r"[A-Za-z0-9]", host), url
    assert not re.search(r"""(?:src|href)\s*=\s*["']//|url\(\s*["']?//|@import|@font-face""", text)


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_outside_text_is_never_parsed_as_markup(name: str) -> None:
    banned = r"\b(innerHTML|outerHTML|insertAdjacentHTML|document\.write|DOMParser|createContextualFragment|srcdoc)\b"
    assert not re.search(banned, SCRIPTS[name])
    assert not re.search(r"\beval\s*\(|new Function\s*\(|set(Timeout|Interval)\s*\(\s*[\"'`]", SCRIPTS[name])


def test_no_browser_network_or_storage_apis() -> None:
    for name, text in RELEASE.items():
        assert not re.search(r"\b(fetch\s*\(|XMLHttpRequest|WebSocket|sendBeacon|window\.open|localStorage)", text), name


def test_every_referenced_file_exists() -> None:
    for ref in re.findall(r'(?:src|href)="([^"]+)"', INDEX):
        assert (UI / ref).is_file(), ref
    assert (UI / "../assets/readori-icon.png").is_file()
    assert "../assets/readori-icon.png" in SCRIPTS["app.js"]


def test_maker_files_are_optional() -> None:
    """A build without the maker drops maker.js, maker-edit.js and maker.css; nothing else may depend on them."""
    for name, text in RELEASE.items():
        if name in ("maker.js", "maker-edit.js"):
            continue
        for line in text.splitlines():
            assert "RV.makerEditor" not in line and "RV.pasteForm" not in line, name
            if "RV.maker." in line:
                assert "RV.maker &&" in line, f"{name}: {line.strip()}"
    assert INDEX.index("maker.js") > INDEX.index("app.js")


def test_mock_is_only_loaded_on_request() -> None:
    assert "mock" not in INDEX
    loaders = [name for name, text in RELEASE.items() if "dev/mock.js" in text]
    assert loaders == ["bridge.js"]
    bridge = SCRIPTS["bridge.js"]
    assert re.search(r'has\("mock"\)\)\s*\{[^}]*?script\.src = "dev/mock\.js"', bridge, re.S)
    for name, text in RELEASE.items():
        if name not in ("bridge.js", "app.js"):
            assert "RVMock" not in text, name


def test_every_bridge_method_is_documented_and_faked() -> None:
    bridge = SCRIPTS["bridge.js"]
    listed = re.findall(r'"(\w+)"', re.search(r"const METHODS = \[(.*?)\];", bridge, re.S).group(1))
    assert len(listed) == len(set(listed))
    contract = bridge.split("(function ()", 1)[0]
    used = set()
    for text in RELEASE.values():
        used.update(re.findall(r"RV\.bridge\.(\w+)", text))
    assert used <= set(listed), used - set(listed)
    for method in listed:
        assert re.search(rf"\b{method}\(", contract), f"{method} is not documented"
        assert re.search(rf"\b{method}\b", SCRIPTS["dev/mock.js"]), f"{method} is not faked"


def test_editor_fields_follow_the_classic_workbench() -> None:
    tree = ast.parse((ROOT / "workbench_gui.py").read_text(encoding="utf-8"))
    spec = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "FIELD_SPEC"
    )
    text = SCRIPTS["fields.js"]
    start = text.index("{", text.index("RV.FIELD_SPEC"))
    block = text[start : text.index("\n  };", start) + 4].rstrip(";")
    web = json.loads(re.sub(r",(\s*[\]}])", r"\1", block))
    pick = lambda table: {tab: [(r[0], r[1], r[2], r[4]) for r in rows] for tab, rows in table.items()}
    assert pick(web) == pick(spec)


# ---------------------------------------------------------------------------------------------- contrast


def _tokens(block: str) -> dict[str, str]:
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})\b", block))


def _themes() -> dict[str, dict[str, str]]:
    css = STYLES["app.css"]
    light = _tokens(css[css.index(":root {") : css.index("}", css.index(":root {"))])
    start = css.index(':root[data-theme="dark"] {')
    return {"light": light, "dark": {**light, **_tokens(css[start : css.index("}", start)])}}


def _luminance(color: str) -> float:
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _mix(top: str, under: str, alpha: float) -> str:
    return "#" + "".join(
        f"{round(int(top[i : i + 2], 16) * alpha + int(under[i : i + 2], 16) * (1 - alpha)):02x}" for i in (1, 3, 5)
    )


def _ratio(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def contrast_rows() -> list[tuple[str, str, float, float]]:
    """(theme, pair, ratio, required)."""
    rows = []
    for theme, t in _themes().items():
        text_pairs = [("text", bg) for bg in ("canvas", "surface", "surface-2", "surface-3", "code-bg")]
        text_pairs += [("muted", bg) for bg in ("canvas", "surface", "surface-2", "surface-3")]
        text_pairs += [(s, bg) for s in ("ok", "warn", "bad") for bg in ("surface", f"{s}-soft")]
        text_pairs += [("primary", "surface"), ("primary", "primary-soft"), ("accent", "surface"),
                       ("accent", "accent-soft"), ("on-primary", "primary"), ("on-primary", "primary-hover")]
        for fg, bg in text_pairs:
            rows.append((theme, f"{fg} / {bg}", _ratio(t[fg], t[bg]), 4.5))
        for stop in ("stage-a", "stage-b", "stage-c"):
            rows.append((theme, f"white 88% / {stop}", _ratio(_mix("#ffffff", t[stop], 0.88), t[stop]), 4.5))
            rows.append((theme, f"white / ghost on {stop}", _ratio("#ffffff", _mix("#ffffff", t[stop], 0.10)), 4.5))
        rows.append((theme, "stage-a / white button", _ratio("#1e334e", "#ffffff"), 4.5))
        for background in ("surface", "surface-2"):
            rows.append((theme, f"field-line / {background} (input border)", _ratio(t["field-line"], t[background]), 3.0))
        for graphic in ("ok-fill", "warn-fill", "bad-fill", "bar"):
            rows.append((theme, f"{graphic} / surface (graphic)", _ratio(t[graphic], t["surface"]), 3.0))
    return rows


def test_text_and_status_contrast() -> None:
    low = [f"{theme} {pair}: {ratio:.2f} < {need}" for theme, pair, ratio, need in contrast_rows() if ratio < need]
    assert not low, low


if __name__ == "__main__":
    for row in contrast_rows():
        print("{0:5} {1:34} {2:5.2f} (>= {3})".format(*row))
