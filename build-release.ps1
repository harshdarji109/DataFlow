param(
    [string]$Python = (Join-Path $PSScriptRoot '.venv/Scripts/python.exe'),
    [string]$Output = (Join-Path $PSScriptRoot 'dist'),
    [string]$VerifyArchive,
    [string]$StagingRoot = $env:DATAFLOW_STAGING_ROOT
)

$ErrorActionPreference = 'Stop'
$Output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
if ($VerifyArchive) {
    $VerifyArchive = (Resolve-Path -LiteralPath $VerifyArchive).Path
}
if (-not $StagingRoot) {
    $StagingRoot = [IO.Path]::GetTempPath()
    $localBuild = Join-Path $PSScriptRoot 'build'
    if ($StagingRoot.Length -gt 110 -and $localBuild.Length -lt $StagingRoot.Length) {
        $StagingRoot = $localBuild
    }
}
$null = New-Item -ItemType Directory -Path $StagingRoot -Force
$StagingRoot = (Resolve-Path -LiteralPath $StagingRoot).Path
$staging = Join-Path $StagingRoot ("df-" + [guid]::NewGuid().ToString('N').Substring(0, 16))
$qtPlugin = 'extracted/DataFlow/_internal/PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll'
if ((Join-Path $staging $qtPlugin).Length -ge 260) {
    throw 'The build staging path is too long. Pass -StagingRoot with a shorter writable folder.'
}
$null = New-Item -ItemType Directory -Path $staging
$originalPath = $env:PATH
$originalPythonPath = $env:PYTHONPATH
$originalPythonHome = $env:PYTHONHOME
$originalQtPlatform = $env:QT_QPA_PLATFORM
$originalTemp = $env:TEMP
$originalTmp = $env:TMP
Push-Location $PSScriptRoot
try {
    $env:TEMP = $staging
    $env:TMP = $staging
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = $VerifyArchive
    if (-not $archive) {
        & $Python -m PyInstaller --noconfirm --distpath (Join-Path $staging 'package') `
            --workpath (Join-Path $staging 'work') DataFlow.spec
        if ($LASTEXITCODE -ne 0) {
            throw 'PyInstaller failed. See its output above. For path errors, use a shorter -StagingRoot.'
        }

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
        $outputDirectory = (Resolve-Path -LiteralPath $Output).Path
        $publication = Join-Path $outputDirectory ([IO.Path]::GetFileName($staging))
        $null = New-Item -ItemType Directory -Path $publication
        $installed = Join-Path $outputDirectory 'DataFlow'
        $pending = Join-Path $publication 'DataFlow'
        $previous = Join-Path $publication 'previous'
        $published = $false
        try {
            Copy-Item -LiteralPath $runDirectory -Destination $pending -Recurse
            if (Test-Path -LiteralPath $installed) {
                [IO.Directory]::Move($installed, $previous)
            }
            try {
                [IO.Directory]::Move($pending, $installed)
                $published = $true
            }
            catch {
                if (Test-Path -LiteralPath $previous) {
                    [IO.Directory]::Move($previous, $installed)
                }
                throw
            }
        }
        finally {
            $resolvedPublication = (Resolve-Path -LiteralPath $publication).Path
            if ($resolvedPublication -eq $publication -and
                [IO.Path]::GetDirectoryName($resolvedPublication) -eq $outputDirectory -and
                ($published -or -not (Test-Path -LiteralPath $previous))) {
                Remove-Item -LiteralPath $resolvedPublication -Recurse -Force
            }
        }
        Write-Host "Packaged app updated at $installed"
    }
    Copy-Item -LiteralPath $report -Destination $Output -Force
    Write-Host "Release acceptance passed. Report saved to $Output"
}
finally {
    $env:PATH = $originalPath
    $env:PYTHONPATH = $originalPythonPath
    $env:PYTHONHOME = $originalPythonHome
    $env:QT_QPA_PLATFORM = $originalQtPlatform
    $env:TEMP = $originalTemp
    $env:TMP = $originalTmp
    Pop-Location
    $resolvedStaging = (Resolve-Path -LiteralPath $staging).Path
    if ([IO.Path]::GetDirectoryName($resolvedStaging) -eq $StagingRoot.TrimEnd('\')) {
        Remove-Item -LiteralPath $resolvedStaging -Recurse -Force
    }
}
