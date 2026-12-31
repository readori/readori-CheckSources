param(
    [string] $Python = "",
    [string] $OutputDir = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Python) {
    $commands = @(
        (Get-Command py -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1),
        (Get-Command python -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1)
    )
    $Python = $commands | Where-Object { $_ } | Select-Object -First 1
}
if (-not $Python) {
    throw "Python 3.12+ was not found. Install it or pass -Python path."
}

$venv = Join-Path $root ".venv"
if (-not (Test-Path -LiteralPath (Join-Path $venv "Scripts\python.exe"))) {
    & $Python -m venv $venv
}
$venvPython = Join-Path $venv "Scripts\python.exe"
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install -r (Join-Path $root "requirements.txt") pyinstaller
if ($LASTEXITCODE -ne 0) { throw "build dependencies could not be installed" }

if (-not $OutputDir) {
    $OutputDir = Join-Path $root "dist"
}
$OutputDir = [System.IO.Path]::GetFullPath($OutputDir)
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$buildRoot = Join-Path $root "build"
New-Item -ItemType Directory -Force -Path $buildRoot | Out-Null

$iconIco = Join-Path $root "assets\readori-icon.ico"
$iconPng = Join-Path $root "assets\readori-icon.png"
$common = @(
    "--clean", "--noconfirm", "--onefile",
    "--distpath", $OutputDir,
    "--workpath", (Join-Path $buildRoot "pyinstaller-work"),
    "--specpath", (Join-Path $buildRoot "spec"),
    "--icon", $iconIco
)
# The workbench sub-commands are imported lazily by source_validator_cli.py; list them so PyInstaller never misses them.
$cliHidden = @(
    "--hidden-import", "validator.workbench_cli",
    "--hidden-import", "validator.debug_engine",
    "--hidden-import", "validator.debug_trace",
    "--hidden-import", "validator.rule_tester",
    "--hidden-import", "validator.fix_suggester",
    "--hidden-import", "validator.source_edit",
    "--hidden-import", "validator.rule_assist",
    "--hidden-import", "validator.repair",
    "--hidden-import", "validator.repair_writeback"
)
# Optional add-on (规则生成): bundled only when its files are present, so the build works without them.
$makerHidden = @()
if ((Test-Path (Join-Path $root "validator\source_maker.py")) -and (Test-Path (Join-Path $root "validator\source_maker_cli.py"))) {
    $cliHidden += @("--hidden-import", "validator.source_maker", "--hidden-import", "validator.source_maker_cli", "--hidden-import", "validator.source_maker_edit", "--hidden-import", "validator.source_maker_paste")
    if (Test-Path (Join-Path $root "validator\repair_extra.py")) { $cliHidden += @("--hidden-import", "validator.repair_extra") }
    # repair.py and the bridge import these by name at run time, so the window EXE needs them spelled out too
    $makerHidden += @("--hidden-import", "validator.source_maker", "--hidden-import", "validator.source_maker_cli", "--hidden-import", "validator.source_maker_edit", "--hidden-import", "validator.source_maker_paste")
    if (Test-Path (Join-Path $root "validator\repair_extra.py")) { $makerHidden += @("--hidden-import", "validator.repair_extra") }
    if (Test-Path (Join-Path $root "workbench_maker_page.py")) { $makerHidden += @("--hidden-import", "workbench_maker_page") }
}
& $venvPython -m PyInstaller @common @cliHidden "--name" "ReadoriSourceValidatorCLI" "--console" (Join-Path $root "source_validator_cli.py")
# The GUI also loads the icon at run time (window / taskbar), so bundle it under assets/ inside the one-file archive.
$guiAssets = @("--add-data", "$iconPng;assets", "--add-data", "$iconIco;assets")
# The web window: the page files (never ui\dev, the fake backend for development) and its Python side.
$pageFiles = Get-ChildItem -LiteralPath (Join-Path $root "ui") -File
if ($makerHidden -notcontains "workbench_maker_page") { $pageFiles = $pageFiles | Where-Object { $_.Name -notin @("maker.js", "maker-edit.js", "maker.css") } }
$pageData = @($pageFiles | ForEach-Object { "--add-data"; "$($_.FullName);ui" })
$windowHidden = @(
    "--hidden-import", "source_validator_gui",
    "--hidden-import", "app_window",
    "--hidden-import", "ui_bridge",
    "--hidden-import", "rpc_client",
    "--hidden-import", "tk_hint",
    "--hidden-import", "verify_window"
)
& $venvPython -m PyInstaller @common @guiAssets @pageData @windowHidden "--hidden-import" "workbench_gui" @makerHidden "--name" "ReadoriSourceValidator" "--windowed" (Join-Path $root "source_validator_gui.py")

$readmeSource = [System.IO.Path]::GetFullPath((Join-Path $root "README.md"))
$readmeDestination = [System.IO.Path]::GetFullPath((Join-Path $OutputDir "README.md"))
if (-not [System.String]::Equals($readmeSource, $readmeDestination, [System.StringComparison]::OrdinalIgnoreCase)) {
    Copy-Item $readmeSource $readmeDestination -Force
    Copy-Item (Join-Path $root "LICENSE") $OutputDir -Force
}
Write-Host "Build completed:"
Write-Host (Join-Path $OutputDir "ReadoriSourceValidator.exe")
Write-Host (Join-Path $OutputDir "ReadoriSourceValidatorCLI.exe")
