# SPDX-License-Identifier: AGPL-3.0-only
[CmdletBinding()]
param([switch] $AllowLocalData)

$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') {
    throw 'The Windows x64 portable build must run on Windows.'
}

$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$venvPython = Join-Path $root '.venv\Scripts\python.exe'
$python = if (Test-Path -LiteralPath $venvPython -PathType Leaf) { $venvPython } else { 'python.exe' }
$audit = Join-Path $root 'scripts\privacy_audit.py'
$out = Join-Path $root 'dist'
$work = Join-Path $root 'build'
$app = Join-Path $out 'LabReportStudio'
$archive = Join-Path $out 'LabReportStudio-win64-portable.zip'
$archiveTemp = Join-Path $out ('.LabReportStudio-' + [Guid]::NewGuid().ToString('N') + '.zip')

function Invoke-Checked([string] $Program, [string[]] $Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$([IO.Path]::GetFileName($Program)) returned exit code $LASTEXITCODE."
    }
}

function Test-BlockedBundlePaths {
    foreach ($relative in @(
        'data', 'config.json', 'backend\config.json', '_internal\config.json',
        '_internal\backend\config.json', '_internal\data\config.json',
        '_internal\data\templates\custom', '_internal\data\templates\imports',
        '_internal\data\skills\custom', '_internal\data\drafts', '_internal\data\outputs',
        '_internal\data\guides', '_internal\data\contexts', '_internal\data\presets', '_internal\data\logs'
    )) {
        if (Test-Path -LiteralPath (Join-Path $app $relative)) {
            throw "Blocked bundle path: $relative"
        }
    }
    $envFiles = @(Get-ChildItem -LiteralPath $app -Recurse -Force -File -Filter '.env*')
    if ($envFiles.Count -ne 0) {
        throw 'A dotenv file was bundled.'
    }
}

$previousUtf8 = [Environment]::GetEnvironmentVariable('PYTHONUTF8', 'Process')
$env:PYTHONUTF8 = '1'
Push-Location -LiteralPath $root
try {
    $auditArguments = @($audit)
    if ($AllowLocalData) { $auditArguments += '--source-only' }
    Invoke-Checked $python $auditArguments

    foreach ($directory in @($out, $work, $app, (Join-Path $root 'frontend'), (Join-Path $root 'frontend\node_modules'), (Join-Path $root 'frontend\dist'))) {
        if (Test-Path -LiteralPath $directory) {
            $item = Get-Item -LiteralPath $directory -Force
            if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw "Build requires a regular directory: $directory"
            }
        }
    }
    if (Test-Path -LiteralPath $app) { Test-BlockedBundlePaths }
    Invoke-Checked $python @('-c', "import platform, struct, sys; sys.exit(0 if platform.machine().upper() in ('AMD64', 'X86_64') and struct.calcsize('P') == 8 else 'Use x64 Python to build the Windows x64 archive.')")
    Invoke-Checked $python @('-m', 'PyInstaller', '--version')
    Push-Location -LiteralPath (Join-Path $root 'frontend')
    try {
        Invoke-Checked 'npm.cmd' @('ci', '--no-audit', '--no-fund')
        Invoke-Checked 'npm.cmd' @('run', 'build')
    } finally {
        Pop-Location
    }
    Invoke-Checked $python @($audit, (Join-Path $root 'frontend\dist'))
    Invoke-Checked $python @('-m', 'PyInstaller', 'packaging\LabReportStudio.spec', '--clean', '--noconfirm', '--distpath', $out, '--workpath', $work)

    foreach ($document in @('LICENSE', 'THIRD_PARTY_NOTICES.md', 'README.md')) {
        Copy-Item -LiteralPath (Join-Path $root $document) -Destination (Join-Path $app $document)
        Invoke-Checked $python @($audit, (Join-Path $app $document))
    }
    Test-BlockedBundlePaths
    foreach ($folder in @('_internal\frontend\dist', '_internal\data')) {
        Invoke-Checked $python @($audit, (Join-Path $app $folder))
    }

    $smokeRoot = Join-Path $work ('desktop-smoke-' + [Guid]::NewGuid().ToString('N'))
    $previousData = [Environment]::GetEnvironmentVariable('LABREPORT_DATA_DIR', 'Process')
    $previousPath = $env:PATH
    try {
        $env:LABREPORT_DATA_DIR = $smokeRoot
        $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
        $smoke = Start-Process -FilePath (Join-Path $app 'LabReportStudio.exe') `
            -ArgumentList '--smoke-test' -WorkingDirectory $app -WindowStyle Hidden -PassThru
        if (-not $smoke.WaitForExit(60000)) {
            Stop-Process -Id $smoke.Id
            throw "Frozen desktop smoke timed out. Inspect $smokeRoot\logs\app.log."
        }
        if ($smoke.ExitCode -ne 0) {
            throw "Frozen desktop smoke failed (exit $($smoke.ExitCode)). Inspect $smokeRoot\logs\app.log."
        }
    } finally {
        [Environment]::SetEnvironmentVariable('LABREPORT_DATA_DIR', $previousData, 'Process')
        $env:PATH = $previousPath
    }
    Test-BlockedBundlePaths

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::CreateFromDirectory($app, $archiveTemp, [IO.Compression.CompressionLevel]::Optimal, $true)
    Move-Item -LiteralPath $archiveTemp -Destination $archive -Force
    $sha256 = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    "$sha256  $([IO.Path]::GetFileName($archive))" | Set-Content -LiteralPath "$archive.sha256" -Encoding ASCII
    Write-Host "Windows portable archive: $archive"
    Write-Host "SHA-256: $sha256"
} finally {
    if (Test-Path -LiteralPath $archiveTemp -PathType Leaf) { Remove-Item -LiteralPath $archiveTemp }
    Pop-Location
    [Environment]::SetEnvironmentVariable('PYTHONUTF8', $previousUtf8, 'Process')
}
