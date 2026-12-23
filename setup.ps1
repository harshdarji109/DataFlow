param(
    [string]$PythonPath = "",
    [switch]$InstallPythonIfMissing,
    [switch]$VerifyOnly
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

function Test-DataFlowPython {
    param([string]$Executable, [string[]]$Prefix = @())

    try {
        & $Executable @Prefix -c "import struct,sys; sys.exit(0 if sys.version_info[:2] == (3,13) and struct.calcsize('P') == 8 else 1)"
        return ($LASTEXITCODE -eq 0)
    }
    catch {
        return $false
    }
}

function Find-DataFlowPythonPath {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:ProgramFiles "Python313\python.exe")
    )
    foreach ($key in @(
        "HKCU:\Software\Python\PythonCore\3.13\InstallPath",
        "HKLM:\Software\Python\PythonCore\3.13\InstallPath"
    )) {
        $registered = Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue
        if ($registered -and $registered.ExecutablePath) {
            $candidates += $registered.ExecutablePath
        }
    }
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if ((Test-Path -LiteralPath $candidate -ErrorAction SilentlyContinue) -and
            (Test-DataFlowPython -Executable $candidate)) {
            return $candidate
        }
    }
    return $null
}

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPython) {
    if (-not (Test-DataFlowPython -Executable $venvPython)) {
        throw "The existing .venv is not usable with 64-bit Python 3.13. Check that environment before continuing."
    }
}
else {
    if ($VerifyOnly) {
        throw "The virtual environment is missing. Run Setup-DataFlow.cmd first."
    }
    $executable = $null
    $prefix = @()
    if ($PythonPath) {
        if (Test-DataFlowPython -Executable $PythonPath) {
            $executable = $PythonPath
        }
    }
    elseif ((Get-Command py -ErrorAction SilentlyContinue) -and
        (Test-DataFlowPython -Executable "py" -Prefix @("-3.13"))) {
        $executable = "py"
        $prefix = @("-3.13")
    }
    elseif ((Get-Command python -ErrorAction SilentlyContinue) -and
        (Test-DataFlowPython -Executable "python")) {
        $executable = "python"
    }
    if (-not $executable -and -not $PythonPath) {
        $executable = Find-DataFlowPythonPath
    }
    if (-not $executable -and -not $PythonPath -and $InstallPythonIfMissing) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            throw "Windows Package Manager is unavailable. Install Python 3.13 from python.org and retry."
        }
        Write-Host "Python 3.13 is missing or unavailable. Installing the official 64-bit package for this Windows user."
        & winget.exe install --id Python.Python.3.13 --exact --source winget --scope user --architecture x64
        if ($LASTEXITCODE -ne 0) { throw "Python installation through winget failed." }
        $executable = Find-DataFlowPythonPath
        if (-not $executable) {
            throw "Python was not found after installation. Reopen this launcher to refresh your environment."
        }
    }
    if (-not $executable) {
        throw "64-bit Python 3.13 is unavailable. Install/repair Python from python.org, reopen PowerShell, or pass -PythonPath with the full python.exe path."
    }
    & $executable @prefix -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Virtual environment creation failed." }
}

if (-not $VerifyOnly) {
    & $venvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed." }
    & $venvPython -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
}
& $venvPython -m pip check
if ($LASTEXITCODE -ne 0) { throw "Dependency compatibility check failed." }
& $venvPython main.py --check-environment
if ($LASTEXITCODE -ne 0) { throw "Environment diagnostics failed." }
& $venvPython main.py --smoke-test
if ($LASTEXITCODE -ne 0) { throw "Desktop launch check failed." }
$previousQtPlatform = $env:QT_QPA_PLATFORM
try {
    $env:QT_QPA_PLATFORM = "offscreen"
    & $venvPython -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw "Automated tests failed." }
}
finally {
    $env:QT_QPA_PLATFORM = $previousQtPlatform
}
& $venvPython -m ruff check .
if ($LASTEXITCODE -ne 0) { throw "Ruff checks failed." }
& $venvPython -m pip freeze | Set-Content -Encoding ascii -LiteralPath requirements-lock.txt
if ($LASTEXITCODE -ne 0) { throw "Could not capture the tested dependencies." }

Write-Host "DataFlow automated checks passed."
Write-Host 'Launch: .\.venv\Scripts\python.exe main.py'
