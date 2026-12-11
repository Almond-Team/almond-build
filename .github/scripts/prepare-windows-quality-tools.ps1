$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$pins = (Get-Content -LiteralPath 'resources/config/windows-tools.json' -Raw | ConvertFrom-Json).quality_tools
$root = (New-Item -ItemType Directory -Force 'build/q/quality-tools').FullName

function Assert-Hash([string] $File, [string] $Expected) {
    if (!$Expected -or (Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -ine $Expected) {
        throw "SHA-256 mismatch for $File"
    }
}

foreach ($tool in $pins.PSObject.Properties) {
    $name = $tool.Name
    $pin = $tool.Value
    $directory = (New-Item -ItemType Directory -Force (Join-Path $root $name)).FullName
    $executable = Join-Path $directory "$name.exe"
    if ($pin.archive_member) {
        $download = Join-Path $directory "$name.zip"
        Invoke-WebRequest -Uri $pin.url -OutFile $download
        Assert-Hash $download $pin.sha256
        $expanded = Join-Path $directory 'distribution'
        Expand-Archive -LiteralPath $download -DestinationPath $expanded -Force
        $members = @(Get-ChildItem -LiteralPath $expanded -Recurse -File -Filter $pin.archive_member)
        if ($members.Count -ne 1) { throw "Expected a unique $($pin.archive_member) in $download" }
        Assert-Hash $members[0].FullName $pin.executable_sha256
        Copy-Item -LiteralPath $members[0].FullName -Destination $executable
        foreach ($companion in $pin.companion_files.PSObject.Properties) {
            $path = Join-Path $members[0].DirectoryName $companion.Name
            Assert-Hash $path $companion.Value
            Copy-Item -LiteralPath $path -Destination $directory
        }
    } else {
        Invoke-WebRequest -Uri $pin.url -OutFile $executable
        Assert-Hash $executable $pin.sha256
    }
    $key = "ALMOND_$($name.ToUpperInvariant().Replace('-', '_'))_PATH"
    "$key=$executable" >> $env:GITHUB_ENV
}
