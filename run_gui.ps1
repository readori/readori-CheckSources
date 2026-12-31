param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $Arguments
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

function Show-StartupError([string] $message) {
    try {
        Add-Type -AssemblyName PresentationFramework -ErrorAction Stop
        [System.Windows.MessageBox]::Show($message, "Readori Source Validator") | Out-Null
    } catch {
        Write-Error $message
    }
}

function Resolve-BootstrapPython {
    $candidates = @(
        (Get-Command py -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1),
        (Get-Command python -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1),
        (Join-Path $root "python\python.exe")
    )
    return $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
}

$bootstrapPython = Resolve-BootstrapPython
$venv = Join-Path $root ".venv"
$venvPython = Join-Path $venv "Scripts\python.exe"
if (-not $bootstrapPython -and -not (Test-Path -LiteralPath $venvPython)) {
    Show-StartupError "Python 3.12+ was not found. Install Python first, then run this launcher again."
    exit 1
}

if (-not (Test-Path -LiteralPath $venvPython)) {
    try {
        & $bootstrapPython -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw "venv creation failed with exit code $LASTEXITCODE" }
    } catch {
        Show-StartupError "Could not create the local Python environment.`n$($_.Exception.Message)"
        exit 1
    }
}

# A warning on stderr is not a failure: with "Stop", Windows PowerShell 5.1 would turn it into an error.
function Test-Import([string] $modules) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $venvPython -c "import $modules" 2>&1 | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $previous
    }
}

$depsReady = Test-Import "requests, bs4, jsonpath_ng"

# The launcher itself runs hidden, so pip gets its own visible console: the first start shows what is happening.
function Install-WithProgress([string] $requirements, [string] $log) {
    $arguments = "-m pip install --disable-pip-version-check --log `"$log`" -r `"$requirements`""
    try {
        $process = Start-Process -FilePath $venvPython -ArgumentList $arguments -WindowStyle Normal -Wait -PassThru
        return $process.ExitCode
    } catch {
        return 1
    }
}

if (-not $depsReady) {
    $logDir = Join-Path $root "output"
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    $installLog = Join-Path $logDir "dependency_install.log"
    $pipExitCode = Install-WithProgress (Join-Path $root "requirements-validate-sources.txt") $installLog
    if ($pipExitCode -ne 0) {
        Show-StartupError "Required validator dependencies could not be installed (pip exit code $pipExitCode).`nSee: $installLog"
        exit 1
    }
}

# The new window needs pywebview.  It is optional: when it cannot be installed the classic window opens instead.
# A failed attempt leaves a marker (date and requirements.txt hash): tried again after a day or when the list changes.
function Get-RequirementsStamp([string] $requirements) {
    return (Get-FileHash -LiteralPath $requirements -Algorithm SHA256).Hash
}

function Test-WindowInstallDue([string] $marker, [string] $requirements, [datetime] $now) {
    if (-not (Test-Path -LiteralPath $marker)) { return $true }
    $lines = @(Get-Content -LiteralPath $marker)
    $failedAt = [datetime]::MinValue
    $culture = [Globalization.CultureInfo]::InvariantCulture
    if ($lines.Count -lt 2 -or -not [datetime]::TryParse($lines[0], $culture, [Globalization.DateTimeStyles]::RoundtripKind, [ref] $failedAt)) {
        return $true
    }
    if ($lines[1] -ne (Get-RequirementsStamp $requirements)) { return $true }
    return ($now.ToUniversalTime() - $failedAt.ToUniversalTime()).TotalDays -ge 1
}

# Installs when due; the marker is written whenever the module still cannot be imported, even if pip said it worked.
function Install-WindowIfDue([string] $marker, [string] $requirements, [string] $log) {
    if (Test-Import "webview") { return }
    if (-not (Test-WindowInstallDue $marker $requirements (Get-Date))) { return }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $marker) | Out-Null
    $null = Install-WithProgress $requirements $log
    if (-not (Test-Import "webview")) {
        @((Get-Date).ToUniversalTime().ToString("o"), (Get-RequirementsStamp $requirements)) |
            Set-Content -LiteralPath $marker -Encoding ascii
        Write-Host "The new window could not be installed; run install_dependencies.ps1 to try again."
    }
}

$outputDir = Join-Path $root "output"
Install-WindowIfDue (Join-Path $outputDir "window_install_failed.flag") (Join-Path $root "requirements.txt") (Join-Path $outputDir "window_install.log")

try {
    & $venvPython (Join-Path $root "source_validator_gui.py") @Arguments
    exit $LASTEXITCODE
} catch {
    Show-StartupError "Could not start the Readori validator GUI.`n$($_.Exception.Message)"
    exit 1
}

