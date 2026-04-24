# Bootstrap the local environment for Windows hosts.
#
# What it does:
#   1. Copies .env.example to .env (if .env does not already exist).
#   2. Generates a 32-byte base64 password for WEB_PASSWORD, if empty.
#   3. Pulls the ComfyUI image and pins its digest into COMFYUI_IMAGE_DIGEST.
#   4. Locks .env down to the current user via icacls.
#
# This script never prints secret values. If a field already has a value in
# .env, it is left alone. Re-running is safe.

#Requires -Version 5.1

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$repoRoot     = Split-Path -Parent $PSScriptRoot
$envFile      = Join-Path $repoRoot '.env'
$envExample   = Join-Path $repoRoot '.env.example'

if (-not (Test-Path -LiteralPath $envExample)) {
    throw ".env.example not found at $envExample"
}

if (-not (Test-Path -LiteralPath $envFile)) {
    Copy-Item -LiteralPath $envExample -Destination $envFile
    Write-Host "created .env from .env.example"
}

function Read-EnvLines {
    param([string]$Path)
    return Get-Content -LiteralPath $Path
}

function Write-EnvLines {
    param([string]$Path, [string[]]$Lines)
    Set-Content -LiteralPath $Path -Value $Lines -Encoding utf8
}

function Get-EnvValue {
    param([string[]]$Lines, [string]$Key)
    foreach ($line in $Lines) {
        if ($line -match "^$Key=(.*)$") {
            return $Matches[1]
        }
    }
    return $null
}

function Set-EnvValue {
    param([string[]]$Lines, [string]$Key, [string]$Value)
    $pattern = "^$Key="
    $replaced = $false
    $result = foreach ($line in $Lines) {
        if ($line -match $pattern) {
            $replaced = $true
            "$Key=$Value"
        }
        else {
            $line
        }
    }
    if (-not $replaced) {
        $result += "$Key=$Value"
    }
    return , $result
}

# --- Generate WEB_PASSWORD if empty ---
$lines      = Read-EnvLines -Path $envFile
$webPassword = Get-EnvValue -Lines $lines -Key 'WEB_PASSWORD'
if ([string]::IsNullOrWhiteSpace($webPassword)) {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $generated = [Convert]::ToBase64String($bytes)
    $lines     = Set-EnvValue -Lines $lines -Key 'WEB_PASSWORD' -Value $generated
    Write-EnvLines -Path $envFile -Lines $lines
    Write-Host "generated WEB_PASSWORD, see .env"
}
else {
    Write-Host "WEB_PASSWORD already set, left alone"
}

# --- Pin the ComfyUI image digest ---
$lines       = Read-EnvLines -Path $envFile
$image       = Get-EnvValue -Lines $lines -Key 'COMFYUI_IMAGE'
$digest      = Get-EnvValue -Lines $lines -Key 'COMFYUI_IMAGE_DIGEST'

if ([string]::IsNullOrWhiteSpace($image)) {
    throw "COMFYUI_IMAGE is empty; set it in .env before re-running."
}

function Resolve-DockerPath {
    $cmd = Get-Command 'docker' -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $fallback = 'C:\Program Files\Docker\Docker\resources\bin\docker.exe'
    if (Test-Path -LiteralPath $fallback) { return $fallback }
    throw "docker CLI not found on PATH and no Docker Desktop install detected. Start Docker Desktop or install docker, then retry."
}

if ([string]::IsNullOrWhiteSpace($digest)) {
    $dockerPath = Resolve-DockerPath

    # docker's credential helpers (e.g. docker-credential-desktop.exe) live next
    # to docker.exe. When we invoke docker via an absolute path, PATH may not
    # include that directory, which makes `docker pull` fail on any registry
    # that requires auth lookup. Prepend the docker bin dir for this process.
    $dockerBin = Split-Path -Parent $dockerPath
    if ($env:Path -notlike "*$dockerBin*") {
        $env:Path = "$dockerBin;$env:Path"
    }

    Write-Host "pulling ${image}:latest ..."
    & $dockerPath pull "${image}:latest" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "docker pull failed with exit code $LASTEXITCODE"
    }

    $repoDigests = & $dockerPath inspect --format '{{index .RepoDigests 0}}' "${image}:latest"
    if ([string]::IsNullOrWhiteSpace($repoDigests) -or $repoDigests -notmatch '@sha256:[0-9a-f]{64}$') {
        throw "could not read a sha256 digest from docker inspect output: $repoDigests"
    }
    $digest = $repoDigests.Split('@')[1]
    $lines  = Set-EnvValue -Lines $lines -Key 'COMFYUI_IMAGE_DIGEST' -Value $digest
    Write-EnvLines -Path $envFile -Lines $lines
    Write-Host "pinned COMFYUI_IMAGE_DIGEST=$digest"
}
else {
    Write-Host "COMFYUI_IMAGE_DIGEST already set, left alone"
}

# --- Lock .env down ---
$currentUser = "$env:USERDOMAIN\$env:USERNAME"
& icacls.exe $envFile /inheritance:r /grant:r "${currentUser}:(F)" | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Warning "icacls returned $LASTEXITCODE; .env permissions may be wider than intended."
}
else {
    Write-Host ".env permissions restricted to $currentUser"
}

Write-Host "bootstrap complete"
