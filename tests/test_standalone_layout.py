import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_core_and_entrypoints_are_present() -> None:
    assert (ROOT / "validator" / "validate_source_packages.py").is_file()
    assert (ROOT / "source_validator_cli.py").is_file()
    assert (ROOT / "source_validator_gui.py").is_file()


def test_gui_has_safe_child_process_controls() -> None:
    text = (ROOT / "source_validator_gui.py").read_text(encoding="utf-8")
    assert "subprocess.Popen" in text
    assert "process.terminate" in text
    assert "--source-timeout" in text
    assert "CREATE_NO_WINDOW" in text


def test_validator_reports_external_directory_paths_without_relative_to_crash() -> None:
    text = (ROOT / "validator" / "validate_source_packages.py").read_text(encoding="utf-8")
    assert "def display_path" in text
    assert "loaded_names.append(display_path(path, root))" in text


def test_app_icon_assets_are_present_and_png_is_120_square() -> None:
    png = ROOT / "assets" / "readori-icon.png"
    ico = ROOT / "assets" / "readori-icon.ico"
    favicon = ROOT / "cloudflare" / "public" / "favicon.png"
    assert png.is_file() and ico.is_file() and favicon.is_file()
    data = png.read_bytes()
    assert data[:8] == bytes([0x89]) + b"PNG" + bytes([0x0D, 0x0A, 0x1A, 0x0A])
    assert data[12:16] == b"IHDR"
    assert int.from_bytes(data[16:20], "big") == 120
    assert int.from_bytes(data[20:24], "big") == 120
    assert favicon.read_bytes() == data
    # ICO header: reserved 0, type 1 (icon), then the six requested sizes (16/24/32/48/64/120).
    ico_bytes = ico.read_bytes()
    assert ico_bytes[:4] == bytes([0, 0, 1, 0])
    assert int.from_bytes(ico_bytes[4:6], "little") >= 6


def test_build_script_embeds_icon_for_both_executables() -> None:
    text = (ROOT / "build_windows.ps1").read_text(encoding="utf-8")
    assert "--icon" in text
    assert "readori-icon.ico" in text
    assert "readori-icon.png" in text
    assert '$guiAssets = @("--add-data", "$iconPng;assets", "--add-data", "$iconIco;assets")' in text


def test_build_script_ships_the_page_without_the_development_fake() -> None:
    text = (ROOT / "build_windows.ps1").read_text(encoding="utf-8")
    assert 'Get-ChildItem -LiteralPath (Join-Path $root "ui") -File' in text  # files only, so never ui/dev
    assert "-Recurse" not in text and '"$($_.FullName);ui"' in text
    for module in ("app_window", "ui_bridge", "rpc_client", "tk_hint", "verify_window"):
        assert f'"--hidden-import", "{module}"' in text


def test_build_script_spells_out_what_is_imported_by_name_for_both_executables() -> None:
    lines = (ROOT / "build_windows.ps1").read_text(encoding="utf-8").splitlines()
    build = [line for line in lines if "-m PyInstaller @common" in line]
    assert "@cliHidden" in build[0] and "@makerHidden" in build[1]
    for name in ("repair_extra", "source_maker", "source_maker_cli"):
        for variable in ("$cliHidden +=", "$makerHidden +="):
            assert any(variable in line and f'"validator.{name}"' in line for line in lines), (variable, name)
    assert any('$makerHidden -notcontains "workbench_maker_page"' in line for line in lines)


def test_gui_windows_set_the_readori_icon() -> None:
    gui = (ROOT / "source_validator_gui.py").read_text(encoding="utf-8")
    assert "def apply_window_icon" in gui
    assert "apply_window_icon(self)" in gui
    assert "iconphoto" in gui and "iconbitmap" in gui
    assert "_MEIPASS" in gui
    workbench = (ROOT / "workbench_gui.py").read_text(encoding="utf-8")
    assert workbench.count("apply_window_icon(root)") == 2


def test_console_pages_link_the_favicon() -> None:
    for name in ("index.html", "debug.html"):
        html = (ROOT / "cloudflare" / "public" / name).read_text(encoding="utf-8")
        assert 'rel="icon" type="image/png" href="/favicon.png"' in html


def test_launcher_retries_the_optional_window_after_a_day_or_a_new_list(tmp_path: Path) -> None:
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("no Windows PowerShell")
    script = (ROOT / "run_gui.ps1").read_text(encoding="utf-8")
    assert "-WindowStyle Normal" in script  # the first install is visible although the launcher runs hidden
    functions = script[script.index("function Get-RequirementsStamp"):script.index("# Installs when due")]
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("pywebview==1\n", encoding="utf-8")
    probe = tmp_path / "probe.ps1"
    probe.write_text(functions + f'''
$marker = "{tmp_path / "flag"}"; $list = "{requirements}"; $now = Get-Date
Test-WindowInstallDue $marker $list $now
@($now.ToUniversalTime().ToString("o"), (Get-RequirementsStamp $list)) | Set-Content -LiteralPath $marker
Test-WindowInstallDue $marker $list $now.AddHours(23)
Test-WindowInstallDue $marker $list $now.AddHours(25)
Add-Content -LiteralPath $list -Value "bottle==1"
Test-WindowInstallDue $marker $list $now
Set-Content -LiteralPath $marker -Value ""
Test-WindowInstallDue $marker $list $now
''', encoding="utf-8-sig")
    done = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(probe)],
                          capture_output=True, text=True, timeout=60)
    assert done.stdout.split() == ["True", "False", "True", "True", "True"], done.stdout + done.stderr


def test_launcher_checks_the_window_module_again_after_installing(tmp_path: Path) -> None:
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("no Windows PowerShell")
    script = (ROOT / "run_gui.ps1").read_text(encoding="utf-8")
    pieces = "".join(script[script.index(start):script.index(end)] for start, end in (
        ("function Test-Import", "$depsReady ="),
        ("function Get-RequirementsStamp", "$outputDir = Join-Path")))
    (tmp_path / "requirements.txt").write_text("pywebview==1\n", encoding="utf-8")
    # a stand-in python: always warns on stderr; its exit code is read from a file
    (tmp_path / "python.cmd").write_text(
        f'@echo off\r\necho DeprecationWarning 1>&2\r\nset /p CODE=<"{tmp_path / "code"}"\r\nexit /b %CODE%\r\n',
        encoding="mbcs" if sys.platform == "win32" else "utf-8")
    probe = tmp_path / "probe.ps1"
    probe.write_text(f'''$ErrorActionPreference = "Stop"
$venvPython = "{tmp_path / "python.cmd"}"
$script:installs = 0
function Install-WithProgress($a, $b) {{ $script:installs++; return 0 }}
{pieces}
$marker = "{tmp_path / "out" / "flag"}"; $list = "{tmp_path / "requirements.txt"}"
Set-Content -LiteralPath "{tmp_path / "code"}" -Value "0"
Test-Import "webview"
Install-WindowIfDue $marker $list "log"
"$script:installs $(Test-Path -LiteralPath $marker)"
Set-Content -LiteralPath "{tmp_path / "code"}" -Value "1"
Install-WindowIfDue $marker $list "log"
"$script:installs $(Test-Path -LiteralPath $marker)"
Install-WindowIfDue $marker $list "log"
"$script:installs"
''', encoding="utf-8-sig")
    done = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(probe)],
                          capture_output=True, text=True, timeout=60)
    answers = [word for line in done.stdout.splitlines() if not line.startswith("The new window") for word in line.split()]
    assert answers == ["True", "0", "False", "1", "True", "1"], done.stdout + done.stderr

