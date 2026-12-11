$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

$archive = (Resolve-Path 'build/rc/out/almond-windows-x64.zip').Path
$almond = Join-Path $env:RUNNER_TEMP 'almond-release-smoke/almond.exe'
$tag = "v$env:ALMOND_VERSION"
$requirements = & $almond release requirements $tag | ConvertFrom-Json
$temp = (New-Item -ItemType Directory -Force "$env:RUNNER_TEMP/almond-gate-contract").FullName
$proof = Join-Path $temp 'synthetic-receipt.json'
'{"purpose":"exercise release verification in CI; never use as qualification evidence"}' |
    Set-Content -LiteralPath $proof -Encoding utf8
$receiptHash = (Get-FileHash -LiteralPath $proof -Algorithm SHA256).Hash
$data = @{schema_version=1; commit=$env:SOURCE_SHA; archive_sha256=$env:ARCHIVE_SHA}

function Test-Gate {
    param([string]$Case, [string]$ExpectedDiagnostic)
    $evidence = Join-Path $temp "$Case.json"
    $data | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $evidence -Encoding utf8
    $PSNativeCommandUseErrorActionPreference = $false
    $event = & $almond --format json release verify --tag $tag --commit $env:SOURCE_SHA --artifact $archive --evidence $evidence |
        ConvertFrom-Json
    $status = $LASTEXITCODE
    if ($ExpectedDiagnostic) {
        if ($status -ne 1 -or $event.status -ne 'failed' -or
            !$event.diagnostic.Contains($ExpectedDiagnostic)) {
            throw "Release gate did not reject '$Case' with the expected diagnostic."
        }
    } elseif ($status -ne 0 -or $event.result.status -ne 'verified' -or
              $event.result.prerelease -ne $requirements.prerelease) {
        throw 'Release gate did not accept the complete, synthetic test fixture.'
    }
    @{case=$Case; exit_code=$status; diagnostic=$event.diagnostic; prerelease=$event.result.prerelease}
}

$data.checks = @(
    foreach ($id in $requirements.checks) {
        @{id=$id; status='pass'; environment='synthetic'; method='CI gate test'; receipt='synthetic-receipt.json'; receipt_sha256=$receiptHash}
    }
)
$first = $data.checks[0]
$results = @(Test-Gate 'synthetic-complete')
$complete = $data.checks
$data.checks += @(
    foreach ($id in @('rider', 'visual-studio')) {
        @{id=$id; status='fail'; environment='synthetic'; method='CI gate test'; receipt=''; receipt_sha256=''}
    }
)
$results += Test-Gate 'optional-ide-failed'
$data.checks = $complete
$data.checks = @($complete | Where-Object id -ne 'managed-bazel-msvc')
$results += Test-Gate 'absent-managed-bazel' 'missing or incomplete release checks: managed-bazel-msvc'
$data.checks = $complete
$data.checks = @($data.checks | Select-Object -Skip 1)
$results += Test-Gate 'absent' "missing or incomplete release checks: $($first.id)"
$data.checks = @($first) + $data.checks
$first.status = 'fail'
$results += Test-Gate 'failed' "missing or incomplete release checks: $($first.id)"
$first.status = 'pass'
$first.method = ''
$results += Test-Gate 'incomplete' "missing or incomplete release checks: $($first.id)"
$first.method = 'CI gate test'
$data.archive_sha256 = '0' * 64
$results += Test-Gate 'different-archive' 'release evidence targets a different schema, commit or archive checksum'
$data.archive_sha256 = $env:ARCHIVE_SHA
$data.commit = '0' * 40
$results += Test-Gate 'different-commit' 'release evidence targets a different schema, commit or archive checksum'
@{commit=$env:SOURCE_SHA; archive_sha256=$env:ARCHIVE_SHA; synthetic_checks=$true; cases=$results} |
    ConvertTo-Json -Depth 6 | Set-Content 'build/rc/out/gate-contract.json' -Encoding utf8

# The Actions PowerShell wrapper propagates $LASTEXITCODE from the last native command.
exit 0
