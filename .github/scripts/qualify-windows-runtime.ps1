param([switch]$InsideContainer)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

if ($InsideContainer) {
    $runtime = Join-Path $env:SystemRoot 'System32/vcruntime140.dll'
    $ucrt = Join-Path $env:SystemRoot 'System32/ucrtbase.dll'
    $binary = 'C:\qualification\input\bin\almond.exe'
    $installer = 'C:\qualification\input\vc_redist.x64.exe'
    $env:PATH = Join-Path $env:SystemRoot 'System32'
    if (Test-Path -LiteralPath $runtime) {
        throw 'The Windows container already has vcruntime140.dll and cannot verify its absence.'
    }
    if (!(Test-Path -LiteralPath $ucrt)) {
        throw 'The base image is missing the system Universal CRT.'
    }

    Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
public static class WindowsLoader {
    [DllImport("kernel32.dll")]
    public static extern uint SetErrorMode(uint mode);
}
'@
    # A missing runtime must return without waiting for a Windows error dialog.
    $null = [WindowsLoader]::SetErrorMode(0x8003)
    $negative = Start-Process -FilePath $binary -ArgumentList '--version' -WindowStyle Hidden -PassThru
    if (!$negative.WaitForExit(20000)) {
        $negative.Kill()
        throw 'The missing-runtime probe did not exit within 20 seconds.'
    }
    if ($negative.ExitCode -ne -1073741515) {
        throw "Expected STATUS_DLL_NOT_FOUND (0xC0000135), got $($negative.ExitCode)."
    }

    $install = Start-Process -FilePath $installer -ArgumentList '/install','/quiet','/norestart' -WindowStyle Hidden -Wait -PassThru
    if ($install.ExitCode -notin 0,3010) {
        throw "Visual C++ Redistributable install failed with $($install.ExitCode)."
    }
    $installed = Get-Item -LiteralPath $runtime
    if ((& $binary --version) -cne "almond $env:ALMOND_VERSION" -or $LASTEXITCODE) {
        throw 'The archived CLI failed to start after installing the runtime.'
    }
    & $binary --workspace C:\qualification\project project init smoke --scaffold-only
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    $manifest = & $binary --workspace C:\qualification\project\smoke project info | ConvertFrom-Json
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    if ($manifest.name -cne 'smoke') { throw 'The archived CLI could not inspect its Lua scaffold.' }

    $os = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    @{
        os = $os.ProductName
        os_build = "$($os.CurrentBuild).$($os.UBR)"
        version = $env:ALMOND_VERSION
        binary_sha256 = (Get-FileHash -LiteralPath $binary -Algorithm SHA256).Hash.ToLowerInvariant()
        runtime_present_before = $false
        before_install_exit_code = '0xC0000135'
        installer_exit_code = $install.ExitCode
        runtime_path = $installed.FullName
        runtime_version = $installed.VersionInfo.FileVersion
        ucrt_version = (Get-Item -LiteralPath $ucrt).VersionInfo.FileVersion
        verified = @('--version', 'project init --scaffold-only', 'project info')
    } | ConvertTo-Json -Depth 4 | Set-Content 'C:\qualification\evidence\runtime-contract.json' -Encoding utf8
    return
}

$archive = (Resolve-Path 'build/rc/in/almond-windows-x64.zip').Path
$archiveHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
if ($archiveHash -cne $env:ARCHIVE_SHA) { throw 'Archive checksum changed.' }
$work = (New-Item -ItemType Directory -Force 'build/rc/runtime').FullName
$inputDir = (New-Item -ItemType Directory -Force (Join-Path $work 'input')).FullName
$out = (New-Item -ItemType Directory -Force (Join-Path $work 'evidence')).FullName
New-Item -ItemType Directory -Force (Join-Path $work 'project') | Out-Null
Expand-Archive -LiteralPath $archive -DestinationPath (Join-Path $inputDir 'bin')
Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $inputDir 'probe.ps1')

$installer = Join-Path $inputDir 'vc_redist.x64.exe'
Invoke-WebRequest -Uri 'https://aka.ms/vc14/vc_redist.x64.exe' -OutFile $installer
$signature = Get-AuthenticodeSignature -LiteralPath $installer
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '(?:^|, )O=Microsoft Corporation(?:,|$)') {
    throw 'Visual C++ Redistributable does not have a valid Microsoft Authenticode signature.'
}
function Get-DockerOSType {
    $PSNativeCommandUseErrorActionPreference = $false
    $type = & docker info --format '{{.OSType}}' 2>$null
    if ($LASTEXITCODE -eq 0) { $type }
}

$engine = Get-DockerOSType
if (!$engine) {
    $service = Get-Service -Name docker -ErrorAction SilentlyContinue
    if ($service) {
        Start-Service -Name docker
    } else {
        $daemon = Get-Command dockerd.exe -ErrorAction Stop
        $null = Start-Process -FilePath $daemon.Source -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $out 'dockerd.stdout.log') `
            -RedirectStandardError (Join-Path $out 'dockerd.stderr.log')
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    do {
        Start-Sleep -Seconds 2
        $engine = Get-DockerOSType
    } until ($engine -or [DateTime]::UtcNow -ge $deadline)
}
if ($engine -cne 'windows') {
    throw "A Windows container engine is required on the qualification runner. Reported engine: $engine"
}
$image = 'mcr.microsoft.com/windows/servercore:ltsc2025'
docker pull $image
$imageId = (docker image inspect --format '{{.Id}}' $image).Trim()
$digest = (docker image inspect --format '{{index .RepoDigests 0}}' $image).Trim()
$container = @(
    'run', '--rm', '--isolation', 'process', '--mount', "type=bind,source=$work,target=C:\qualification",
    '--env', "ALMOND_VERSION=$env:ALMOND_VERSION", $imageId,
    'powershell.exe', '-NoLogo', '-NoProfile', '-File', 'C:\qualification\input\probe.ps1', '-InsideContainer'
)
docker @container 2>&1 | Tee-Object -FilePath (Join-Path $out 'container.log')

$receipt = Join-Path $out 'runtime-contract.json'
$proof = Get-Content -LiteralPath $receipt -Raw | ConvertFrom-Json -AsHashtable
$binary = Join-Path $inputDir 'bin/almond.exe'
if ($proof.binary_sha256 -ine (Get-FileHash -LiteralPath $binary -Algorithm SHA256).Hash) {
    throw 'The container verified a different binary.'
}
$proof.container_image = $digest
$proof.container_image_id = $imageId
$proof.installer_sha256 = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash.ToLowerInvariant()
$proof.installer_signer = $signature.SignerCertificate.Subject
$proof.runner_image_version = $env:ImageVersion
$proof | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $receipt -Encoding utf8
$check = @{
    id = 'clean-windows-runtime'
    status = 'pass'
    environment = "GitHub Actions windows-2025, process-isolated Windows Server Core $($proof.os_build)"
    method = 'Verify DLL-not-found exit, install signed Microsoft VC++ x64 Redistributable, then run archive CLI'
    receipt = 'runtime-contract.json'
    receipt_sha256 = (Get-FileHash -LiteralPath $receipt -Algorithm SHA256).Hash
}
@{schema_version=1; commit=$env:SOURCE_SHA; archive_sha256=$archiveHash; checks=@($check)} |
    ConvertTo-Json -Depth 6 | Set-Content (Join-Path $out 'evidence.json') -Encoding utf8
