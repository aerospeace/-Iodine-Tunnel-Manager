param(
    [Parameter(Mandatory = $true)]
    [string]$DestinationPath
)

$ErrorActionPreference = 'Stop'
$iodineVersion = '0.9.1'
$iodineHash = 'edf20c5ef8ac02b1e13fd4f6ee815a6f1385176f7da175b4847012265208aa05'
$iodineArchiveName = "iodine-$iodineVersion-windows-x86_64.zip"
$iodineUrl = "https://github.com/yarrick/iodine/releases/download/v$iodineVersion/$iodineArchiveName"
$wintunVersion = '0.14.1'
$wintunHash = '07c256185d6ee3652e09fa55c0b673e2624b565e02c4b9091c79ca7d2f24ef51'
$wintunArchiveName = "wintun-$wintunVersion.zip"
$wintunUrl = "https://www.wintun.net/builds/$wintunArchiveName"
$zlibHash = 'e32ff4e00d9d94930537635291da39e7e612703334bf6fde8c7f1686fe8a45a2'
$temporaryDirectory = Join-Path ([IO.Path]::GetTempPath()) "iodine-release-$([guid]::NewGuid().ToString('N'))"
$iodineArchivePath = Join-Path $temporaryDirectory $iodineArchiveName
$wintunArchivePath = Join-Path $temporaryDirectory $wintunArchiveName
$iodineExtractPath = Join-Path $temporaryDirectory 'iodine'
$wintunExtractPath = Join-Path $temporaryDirectory 'wintun'
$zlibLicensePath = Join-Path $temporaryDirectory 'zlib-LICENSE.txt'

try {
    $null = New-Item -ItemType Directory -Path $temporaryDirectory
    Invoke-WebRequest -Uri $iodineUrl -OutFile $iodineArchivePath
    $actualHash = (Get-FileHash -LiteralPath $iodineArchivePath -Algorithm SHA256).Hash
    if ($actualHash -ne $iodineHash) {
        throw "Iodine archive SHA-256 mismatch: expected $iodineHash, got $actualHash."
    }
    Invoke-WebRequest -Uri $wintunUrl -OutFile $wintunArchivePath
    $actualHash = (Get-FileHash -LiteralPath $wintunArchivePath -Algorithm SHA256).Hash
    if ($actualHash -ne $wintunHash) {
        throw "Wintun archive SHA-256 mismatch: expected $wintunHash, got $actualHash."
    }
    Invoke-WebRequest -Uri 'https://raw.githubusercontent.com/madler/zlib/v1.4/LICENSE' -OutFile $zlibLicensePath
    $actualHash = (Get-FileHash -LiteralPath $zlibLicensePath -Algorithm SHA256).Hash
    if ($actualHash -ne $zlibHash) {
        throw "zlib license SHA-256 mismatch: expected $zlibHash, got $actualHash."
    }

    Expand-Archive -LiteralPath $iodineArchivePath -DestinationPath $iodineExtractPath
    Expand-Archive -LiteralPath $wintunArchivePath -DestinationPath $wintunExtractPath
    $release = Join-Path $iodineExtractPath "iodine-$iodineVersion-windows-x86_64"
    $bin = Join-Path $release 'bin'
    $doc = Join-Path $release 'doc'
    $wintunDll = Join-Path $wintunExtractPath 'wintun\bin\amd64\wintun.dll'
    $wintunLicense = Join-Path $wintunExtractPath 'wintun\LICENSE.txt'
    $files = @(
        (Join-Path $bin 'iodine.exe'),
        (Join-Path $bin 'libz-1.dll'),
        (Join-Path $bin 'wintun.dll'),
        (Join-Path $doc 'LICENSE.txt'),
        (Join-Path $doc 'README-win32.txt')
    )
    foreach ($file in $files + @($wintunDll, $wintunLicense)) {
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
            throw "Required iodine release file is missing: $file."
        }
    }
    $iodineWintunHash = (Get-FileHash -LiteralPath (Join-Path $bin 'wintun.dll') -Algorithm SHA256).Hash
    $officialWintunHash = (Get-FileHash -LiteralPath $wintunDll -Algorithm SHA256).Hash
    if ($iodineWintunHash -ne $officialWintunHash) {
        throw 'The iodine release Wintun DLL does not match the licensed official Wintun binary.'
    }

    $null = New-Item -ItemType Directory -Path $DestinationPath -Force
    Copy-Item -LiteralPath $files -Destination $DestinationPath -Force
    Copy-Item -LiteralPath $wintunLicense -Destination (Join-Path $DestinationPath 'LICENSE-Wintun.txt') -Force
    Copy-Item -LiteralPath $zlibLicensePath -Destination (Join-Path $DestinationPath 'LICENSE-zlib.txt') -Force
} finally {
    if (Test-Path -LiteralPath $temporaryDirectory) {
        Remove-Item -LiteralPath $temporaryDirectory -Recurse -Force
    }
}
