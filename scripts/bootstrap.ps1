
[CmdletBinding()]
param(
    [string]$Python,
    [string]$Manifest,
    [string]$CacheDir,
    [string[]]$Tool = @(),
    [string]$VsRoot,
    [string]$SdkRoot,
    [string]$ClangCl,
    [switch]$Offline
)

$ErrorActionPreference = 'Stop'
$pythonArgs = @()
if (-not $Python) {
    $installed = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($installed) {
        $Python = $installed.Source
    } else {
        $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
        if (-not $launcher) { throw 'Python was not found. Supply -Python with its executable path.' }
        $Python = $launcher.Source
        $pythonArgs += '-3'
    }
}

$pythonArgs += @('-B', (Join-Path $PSScriptRoot 'bootstrap.py'))
if ($Manifest) { $pythonArgs += @('--manifest', $Manifest) }
if ($CacheDir) { $pythonArgs += @('--cache-dir', $CacheDir) }
if ($VsRoot) { $pythonArgs += @('--vs-root', $VsRoot) }
if ($SdkRoot) { $pythonArgs += @('--sdk-root', $SdkRoot) }
if ($ClangCl) { $pythonArgs += @('--clang-cl', $ClangCl) }
if ($Offline) { $pythonArgs += '--offline' }
foreach ($selection in $Tool) { $pythonArgs += @('--tool', $selection) }

& $Python @pythonArgs
exit $LASTEXITCODE
