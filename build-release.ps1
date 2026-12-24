param(
    [string]$Python = (Join-Path $PSScriptRoot '.venv/Scripts/python.exe'),
    [string]$Output = (Join-Path $PSScriptRoot 'dist'),
    [string]$VerifyArchive
)

$ErrorActionPreference = 'Stop'
$Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
if ($VerifyArchive) {
    $VerifyArchive = (Resolve-Path -LiteralPath $VerifyArchive).Path
}
$staging = Join-Path ([IO.Path]::GetTempPath()) ("dataflow-build-" + [guid]::NewGuid())
$null = New-Item -ItemType Directory -Path $staging
$originalPath = $env:PATH
$originalPythonPath = $env:PYTHONPATH
$originalPythonHome = $env:PYTHONHOME
$originalQtPlatform = $env:QT_QPA_PLATFORM
Push-Location $PSScriptRoot
try {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = $VerifyArchive
    if (-not $archive) {
        & $Python -m PyInstaller --noconfirm --distpath (Join-Path $staging 'package') `
            --workpath (Join-Path $staging 'work') DataFlow.spec
        if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }

        $package = Join-Path $staging 'package/DataFlow'
        Copy-Item -LiteralPath 'samples', 'docs', 'README.md' -Destination $package -Recurse
        $archive = Join-Path $staging 'DataFlow-Windows-x64.zip'
        [IO.Compression.ZipFile]::CreateFromDirectory($package, $archive, 'Optimal', $true)
    }
    $extracted = Join-Path $staging 'extracted'
    [IO.Compression.ZipFile]::ExtractToDirectory($archive, $extracted)

    $report = Join-Path $staging 'release-check.json'
    $runDirectory = Join-Path $extracted 'DataFlow'
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    $env:PYTHONPATH = $null
    $env:PYTHONHOME = $null
    $env:QT_QPA_PLATFORM = 'offscreen'
    $process = Start-Process -FilePath (Join-Path $runDirectory 'DataFlow.exe') `
        -ArgumentList "--release-test --verification-report `"$report`"" `
        -WorkingDirectory $runDirectory -WindowStyle Hidden -Wait -PassThru
    if ($process.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $report)) {
        throw 'The extracted release failed its acceptance check.'
    }
    if ((Get-Content -LiteralPath $report -Raw | ConvertFrom-Json).status -ne 'passed') {
        throw 'The extracted release did not report a passing result.'
    }
    $null = New-Item -ItemType Directory -Path $Output -Force
    if (-not $VerifyArchive) {
        Copy-Item -LiteralPath $archive -Destination $Output -Force
    }
    Copy-Item -LiteralPath $report -Destination $Output -Force
    Write-Host "Release acceptance passed. Report saved to $Output"
}
finally {
    $env:PATH = $originalPath
    $env:PYTHONPATH = $originalPythonPath
    $env:PYTHONHOME = $originalPythonHome
    $env:QT_QPA_PLATFORM = $originalQtPlatform
    Pop-Location
    $resolvedStaging = (Resolve-Path -LiteralPath $staging).Path
    if ([IO.Path]::GetDirectoryName($resolvedStaging) -eq [IO.Path]::GetTempPath().TrimEnd('\')) {
        Remove-Item -LiteralPath $resolvedStaging -Recurse -Force
    }
}
