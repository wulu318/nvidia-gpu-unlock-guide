[CmdletBinding()]
param(
    [string]$Destination = "",
    [switch]$NoExtract
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$repoRoot = Split-Path $PSScriptRoot -Parent
$lockPath = Join-Path $repoRoot "releases\current.json"
if (-not (Test-Path -LiteralPath $lockPath)) {
    throw "Missing release lock: $lockPath"
}
if ([string]::IsNullOrWhiteSpace($Destination)) {
    $Destination = Join-Path $repoRoot "vendor\nv-uefi-unlocker"
}

$lock = Get-Content -LiteralPath $lockPath -Raw | ConvertFrom-Json
$version = [string]$lock.recommended_stable.tag
$baseUrl = "https://github.com/physicsdolphin/nv-uefi-unlocker/releases/download/$version"
$hashFile = Join-Path $Destination "SHA256SUMS.txt"

function Get-PinnedFile {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Sha256
    )

    $target = Join-Path $Destination $Name
    if (Test-Path -LiteralPath $target) {
        $existing = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($existing -eq $Sha256) {
            Write-Host "OK (cached) $Name"
            return
        }
        Remove-Item -LiteralPath $target -Force
    }

    $part = "$target.part"
    if (Test-Path -LiteralPath $part) {
        Remove-Item -LiteralPath $part -Force
    }

    $url = "$baseUrl/$Name"
    Write-Host "Downloading $Name"
    Invoke-WebRequest -Uri $url -OutFile $part -UseBasicParsing
    $actual = (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $Sha256) {
        Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
        throw "SHA-256 mismatch for $Name. Expected $Sha256, got $actual"
    }
    Move-Item -LiteralPath $part -Destination $target -Force
    Write-Host "OK $Name"
}

New-Item -ItemType Directory -Force -Path $Destination | Out-Null
$manifestSource = Join-Path $repoRoot "releases\current-manifest.txt"
if (-not (Test-Path -LiteralPath $manifestSource)) {
    throw "Missing generated manifest: $manifestSource"
}
Copy-Item -LiteralPath $manifestSource -Destination $hashFile -Force

$zipName = ""
foreach ($property in $lock.assets.PSObject.Properties) {
    $name = [string]$property.Name
    $sha256 = [string]$property.Value.sha256
    Get-PinnedFile -Name $name -Sha256 $sha256
    if ($name.EndsWith(".zip", [System.StringComparison]::OrdinalIgnoreCase)) {
        $zipName = $name
    }
}

if (-not $NoExtract) {
    if ([string]::IsNullOrWhiteSpace($zipName)) {
        throw "The release lock does not contain a zip maker kit."
    }
    $releaseDir = Join-Path $Destination "release"
    if (Test-Path -LiteralPath $releaseDir) {
        Remove-Item -LiteralPath $releaseDir -Recurse -Force
    }
    Expand-Archive -LiteralPath (Join-Path $Destination $zipName) -DestinationPath $releaseDir -Force
    Write-Host "Extracted to $releaseDir"
}

Write-Host "Pinned release $version verified in $Destination"
