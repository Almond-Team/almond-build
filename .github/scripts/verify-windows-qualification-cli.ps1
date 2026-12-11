param(
    [Parameter(Mandatory)] [string] $Directory,
    [Parameter(Mandatory)] [string] $Commit
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$binary = (Resolve-Path -LiteralPath (Join-Path $Directory 'almond.exe')).Path
$receipt = Get-Content -LiteralPath (Join-Path $Directory 'build.json') -Raw | ConvertFrom-Json
if ($receipt.commit -cne $Commit) { throw 'The downloaded Almond CLI was built from another commit.' }
if ((Get-FileHash -LiteralPath $binary -Algorithm SHA256).Hash -cne $receipt.sha256) {
    throw 'The downloaded Almond CLI has a different SHA-256.'
}
$version = "almond $($receipt.version)"
if ((& $binary --version) -cne $version) { throw 'The downloaded Almond CLI version differs from Cargo.' }
$reply = & $binary --format json --version | ConvertFrom-Json
if ($reply.schema_version -ne 1 -or $reply.status -cne 'ok' -or $reply.result.text.Trim() -cne $version) {
    throw 'The downloaded Almond CLI did not return valid version JSON.'
}
Write-Output $binary
