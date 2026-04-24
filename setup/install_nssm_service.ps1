# Install the MEFAI Home Worker worker as a Windows service via NSSM.
#
# Run from an elevated PowerShell (Admin). Expects NSSM installed at the
# path in $Nssm (override with -NssmPath if it lives elsewhere) and the
# worker repo at -RepoRoot (default .).
#
# Log rotation is configured to 10 MB per file with 4 rotated backups
# (= ~50 MB steady-state worst case), matching the Phase 2 brief.
#
# Idempotent: running it twice just updates the service config - it does
# not double-install.

[CmdletBinding()]
param(
    [string]$ServiceName = "MefaiWorker",
    [string]$RepoRoot    = ".",
    [string]$NssmPath    = "C:\tools\nssm\nssm.exe",
    # Override if running on system Python (no venv) or a different interpreter.
    [string]$PythonExe   = "",
    # Extra directories appended to PATH for the service. Needed when a
    # binary the worker shells out to (e.g. ffmpeg installed via winget)
    # lives on the current user's PATH but not the Machine PATH that
    # LocalSystem services inherit.
    [string[]]$ExtraPath = @()
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $NssmPath)) {
    throw "NSSM not found at $NssmPath. Install from https://nssm.cc/ or pass -NssmPath."
}

$WorkerDir = Join-Path $RepoRoot "worker"
if (-not $PythonExe) {
    $PythonExe = Join-Path $WorkerDir ".venv\Scripts\python.exe"
}
$LogDir    = Join-Path $WorkerDir "out"
$LogOut    = Join-Path $LogDir "worker.log"
$LogErr    = Join-Path $LogDir "worker.err"

foreach ($p in @($WorkerDir, $PythonExe)) {
    if (-not (Test-Path $p)) { throw "Missing expected path: $p" }
}
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "[nssm] Service $ServiceName exists - updating config"
    if ($existing.Status -eq "Running") { Stop-Service $ServiceName }
} else {
    Write-Host "[nssm] Installing $ServiceName"
    & $NssmPath install $ServiceName $PythonExe "-m" "mefai_worker"
    if ($LASTEXITCODE -ne 0) { throw "nssm install failed ($LASTEXITCODE)" }
}

& $NssmPath set $ServiceName Application     $PythonExe
& $NssmPath set $ServiceName AppDirectory    $WorkerDir
& $NssmPath set $ServiceName AppStdout       $LogOut
& $NssmPath set $ServiceName AppStderr       $LogErr

# Extend the service's PATH with user-supplied directories (e.g. ffmpeg
# bin installed per-user via winget). LocalSystem would otherwise only
# see the Machine PATH and miss binaries the worker shells out to.
if ($ExtraPath.Count -gt 0) {
    $machinePath = [System.Environment]::GetEnvironmentVariable('Path','Machine')
    $joined      = (@($machinePath) + $ExtraPath) -join ';'
    & $NssmPath set $ServiceName AppEnvironmentExtra "PATH=$joined"
}

# Log rotation: 10 MB per file, keep up to 4 rotated copies. NSSM rotates
# by renaming worker.log -> worker.log.1 ... .4; older ones are discarded.
& $NssmPath set $ServiceName AppRotateFiles    1
& $NssmPath set $ServiceName AppRotateOnline   1
& $NssmPath set $ServiceName AppRotateSeconds  0
& $NssmPath set $ServiceName AppRotateBytes    10485760  # 10 MiB

# Start at boot, restart on crash after a 5-second backoff.
& $NssmPath set $ServiceName Start             SERVICE_AUTO_START
& $NssmPath set $ServiceName AppExit           Default Restart
& $NssmPath set $ServiceName AppRestartDelay   5000

# Graceful shutdown: SIGTERM equivalent, then 10 s to drain before KILL.
& $NssmPath set $ServiceName AppStopMethodSkip    0
& $NssmPath set $ServiceName AppStopMethodConsole 10000

Write-Host "[nssm] Starting $ServiceName"
Start-Service $ServiceName
Get-Service   $ServiceName

Write-Host ""
Write-Host "Install + start complete. Tail the log with:"
Write-Host "  Get-Content -Wait '$LogOut'"
