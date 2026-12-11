param(
    [Parameter(Mandatory)] [string] $Almond,
    [Parameter(Mandatory)] [string] $Conan,
    [Parameter(Mandatory)] [string] $Directory,
    [Parameter(Mandatory)] [ValidateSet('msvc', 'clang-cl')] [string] $Compiler,
    [Parameter(Mandatory)] [ValidateSet(20, 23)] [int] $CppStd,
    [Parameter(Mandatory)] [ValidateSet('debug', 'release', 'release-debug-info')] [string] $Mode,
    [Parameter(Mandatory)] [ValidateSet('dynamic', 'static')] [string] $Runtime,
    [ValidateSet('xmake', 'bazel')] [string[]] $Backends = @('xmake'),
    [switch] $Offline
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$root = (New-Item -ItemType Directory -Force $Directory).FullName
$manifest = @"
workspace "windows-qualification-tools"
    backend "$($Backends[0])"
    backends { $($Backends.ForEach({ '"' + $_ + '"' }) -join ', ') }
    defaultprofile "qualification"

profile "qualification"
    compiler "$Compiler"
    mode "$Mode"
    cppstd($CppStd)
    runtime "$Runtime"

project "environment"
    kind "header-only"
"@
Set-Content -LiteralPath (Join-Path $root 'almond.lua') -Value $manifest -Encoding utf8
$globalArgs = @('--format', 'json', '--non-interactive', '--workspace', $root, '--conan-path', $Conan)

function Invoke-Almond([string[]] $Arguments) {
    $PSNativeCommandUseErrorActionPreference = $false
    $raw = & $Almond @globalArgs @Arguments
    $exitCode = $LASTEXITCODE
    $reply = $raw | ConvertFrom-Json
    if ($exitCode -or $reply.status -cne 'ok') { throw "Almond $Arguments failed: $($reply.diagnostic)" }
    $reply.result
}

$profile = Invoke-Almond @('project', 'profile', 'show', 'qualification')
$tools = @{}
$windows = $null
foreach ($backend in $Backends) {
    $setupArgs = @('env', 'setup', '--backend', $backend, '--profile', 'qualification')
    if ($Offline) { $setupArgs += '--offline' }
    $prepared = Invoke-Almond $setupArgs
    if (!$prepared.windows -or $prepared.backend -cne $backend -or $prepared.profile -cne 'qualification') {
        throw "Almond returned an unexpected toolchain for $backend."
    }
    $windows = $prepared.windows
    $tools[$backend] = $prepared.tools.$backend
    $tools.conan = $prepared.tools.conan
}
$msbuild = Join-Path $windows.visual_studio 'MSBuild/Current/Bin/amd64/MSBuild.exe'
if (!(Test-Path -LiteralPath $msbuild -PathType Leaf)) { throw "MSBuild is missing from $($windows.visual_studio)." }

@{ workspace = $root; profile = $profile; windows = $windows; tools = $tools; msbuild = $msbuild } |
    ConvertTo-Json -Depth 10
