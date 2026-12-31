param([string] $Python = "")

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Python) {
    $Python = (Get-Command py -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1)
    if (-not $Python) { $Python = (Get-Command python -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1) }
}
if (-not $Python) { throw "Python 3.12+ was not found. Pass -Python path." }

& $Python -m py_compile `
    (Join-Path $root "source_validator_gui.py") `
    (Join-Path $root "source_validator_cli.py") `
    (Join-Path $root "workbench_gui.py") `
    (Join-Path $root "rpc_client.py") `
    (Join-Path $root "tk_hint.py") `
    (Join-Path $root "ui_bridge.py") `
    (Join-Path $root "app_window.py") `
    (Join-Path $root "verify_window.py") `
    (Join-Path $root "compare_app_results.py") `
    (Join-Path $root "validator\workbench_cli.py") `
    (Join-Path $root "validator\validate_source_packages.py") `
    (Join-Path $root "validator\app_profiles.py") `
    (Join-Path $root "validator\net_guard.py") `
    (Join-Path $root "validator\icu_regex.py") `
    (Join-Path $root "validator\app_xpath.py") `
    (Join-Path $root "validator\debug_trace.py") `
    (Join-Path $root "validator\debug_engine.py") `
    (Join-Path $root "validator\rule_tester.py") `
    (Join-Path $root "validator\fix_suggester.py") `
    (Join-Path $root "validator\source_edit.py") `
    (Join-Path $root "validator\rule_assist.py") `
    (Join-Path $root "validator\repair.py") `
    (Join-Path $root "validator\repair_writeback.py") `
    (Join-Path $root "static-tools\capture.py")
# Optional add-on (规则生成): checked only when it is shipped.
$makerFiles = @("validator\source_maker.py", "validator\source_maker_cli.py", "validator\source_maker_edit.py", "validator\source_maker_paste.py", "validator\repair_extra.py", "workbench_maker_page.py") |
    ForEach-Object { Join-Path $root $_ } | Where-Object { Test-Path $_ }
if ($makerFiles) { & $Python -m py_compile @makerFiles; if ($LASTEXITCODE -ne 0) { throw "source maker add-on does not compile" } }
& $Python -c "import sys; sys.path.insert(0, r'$root'); import source_validator_gui; import workbench_gui; import ui_bridge; print('GUI_IMPORT_OK')"
if ($LASTEXITCODE -ne 0) { throw "GUI modules do not import" }
$pageMissing = @("index.html", "app.css", "bridge.js", "dom.js", "app.js", "fields.js", "rule-editor.js", "report.js", "verify.js", "workbench.js", "groups.js", "history.js", "repair.js") |
    Where-Object { -not (Test-Path -LiteralPath (Join-Path $root "ui\$_")) }
if ($pageMissing) { throw "page files are missing: $($pageMissing -join ', ')" }
Write-Host "Standalone static checks passed. Install requirements-validate-sources.txt before network validation."
