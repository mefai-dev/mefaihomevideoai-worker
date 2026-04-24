<#
.SYNOPSIS
    Observability helper: tails the MEFAI Home Worker worker log and prints a
    PASS/FAIL stability report over a rolling window.

.DESCRIPTION
    The worker writes structlog-rendered JSON lines to NSSM's AppStdout
    (.\out\worker.log by default). This script parses
    those lines, counts the events that matter for heartbeat stability,
    and prints a single-screen verdict.

    Two modes:
      * (default) report -- scan a rolling window and print PASS/FAIL.
        Run this after ~24h: `./heartbeat-watch.ps1`
      * -Tail            -- live-annotate new lines as they arrive.
        Ctrl-C to stop.

    PASS criteria over the window:
      - exactly 1 worker.ready   (service did not crash-restart)
      - 0 fail.report_failed     (upload reports never dropped)
      - heartbeat.send_failed    < 1% of expected beats
      - newest log line          < 3 * HeartbeatSec old (daemon alive)
      - 0 uncaught tracebacks    (no "exception" key on any event)

    No worker code changes -- this is pure log observation.

.EXAMPLE
    PS> .\scripts\heartbeat-watch.ps1
    Default: scan the last 24h of .\out\worker.log.

.EXAMPLE
    PS> .\scripts\heartbeat-watch.ps1 -SinceHours 1 -Tail
    Print a 1h snapshot first, then stream new events with color.
#>
[CmdletBinding()]
param(
    [string]$LogPath = ".\out\worker.log",
    [double]$SinceHours = 24,
    [int]$HeartbeatSec = 30,
    [switch]$Tail
)

$ErrorActionPreference = "Stop"

function Parse-LogLine {
    param([string]$Line)
    if ([string]::IsNullOrWhiteSpace($Line)) { return $null }
    try {
        return $Line | ConvertFrom-Json -ErrorAction Stop
    } catch {
        return $null
    }
}

function Format-EventLine {
    param($Entry)
    if ($null -eq $Entry) { return }

    $event = [string]$Entry.event
    $level = [string]$Entry.level
    $ts    = [string]$Entry.timestamp
    $color = switch ($level.ToLower()) {
        "error"    { "Red" }
        "critical" { "Red" }
        "warning"  { "Yellow" }
        default    { "Gray" }
    }

    # Surface job identity when present so the tail stream is readable.
    $suffix = ""
    if ($Entry.job_id)     { $suffix += " job=$($Entry.job_id)" }
    if ($Entry.duration_ms){ $suffix += " dur_ms=$($Entry.duration_ms)" }
    if ($Entry.error)      { $suffix += " error=$($Entry.error)" }

    Write-Host ("{0,-28} {1,-8} {2}{3}" -f $ts, $level, $event, $suffix) -ForegroundColor $color
}

function Scan-Window {
    param(
        [string]$Path,
        [datetime]$Since
    )

    if (-not (Test-Path -LiteralPath $Path)) {
        throw "log not found: $Path"
    }

    $stats = [ordered]@{
        total               = 0
        parsed              = 0
        in_window           = 0
        worker_ready        = 0
        heartbeat_failed    = 0
        claim_failed        = 0
        jobs_done           = 0
        jobs_failed         = 0
        fail_report_failed  = 0
        exceptions          = 0
        first_ts            = $null
        last_ts             = $null
    }

    Get-Content -LiteralPath $Path | ForEach-Object {
        $stats.total++
        $entry = Parse-LogLine $_
        if ($null -eq $entry) { return }
        $stats.parsed++

        $ts = $null
        if ($entry.timestamp) {
            try { $ts = [datetime]::Parse($entry.timestamp).ToUniversalTime() } catch { $ts = $null }
        }
        if ($null -eq $ts -or $ts -lt $Since) { return }

        $stats.in_window++
        if ($null -eq $stats.first_ts) { $stats.first_ts = $ts }
        $stats.last_ts = $ts

        switch ([string]$entry.event) {
            "worker.ready"       { $stats.worker_ready++ }
            "heartbeat.send_failed" { $stats.heartbeat_failed++ }
            "claim.failed"       { $stats.claim_failed++ }
            "job.done"           { $stats.jobs_done++ }
            "job.failed"         { $stats.jobs_failed++ }
            "fail.report_failed" { $stats.fail_report_failed++ }
        }
        if ($entry.PSObject.Properties.Name -contains "exception") {
            $stats.exceptions++
        }
    }

    return $stats
}

function Print-Report {
    param([hashtable]$Stats, [double]$Hours, [int]$HeartbeatSec)

    $expectedBeats = [int](($Hours * 3600) / [math]::Max($HeartbeatSec, 1))
    $hbFailRatio = if ($expectedBeats -gt 0) {
        $Stats.heartbeat_failed / $expectedBeats
    } else { 0 }

    $ageSec = if ($Stats.last_ts) {
        ((Get-Date).ToUniversalTime() - $Stats.last_ts).TotalSeconds
    } else { -1 }

    $ageDetail = if ($ageSec -lt 0) { "no-events-in-window" } else { "last_line_age={0:N0}s" -f $ageSec }

    $checks = @(
        @{ name = "restarts (worker.ready == 1)";           pass = ($Stats.worker_ready -eq 1);      detail = "$($Stats.worker_ready)" }
        @{ name = "upload reports (fail.report_failed==0)"; pass = ($Stats.fail_report_failed -eq 0); detail = "$($Stats.fail_report_failed)" }
        @{ name = "heartbeat failure ratio < 1%";           pass = ($hbFailRatio -lt 0.01);           detail = ("{0}/{1} ({2:P2})" -f $Stats.heartbeat_failed, $expectedBeats, $hbFailRatio) }
        @{ name = ("freshness < {0}s" -f (3 * $HeartbeatSec)); pass = ($ageSec -ge 0 -and $ageSec -lt (3 * $HeartbeatSec)); detail = $ageDetail }
        @{ name = "no exception tracebacks";                pass = ($Stats.exceptions -eq 0);         detail = "$($Stats.exceptions)" }
    )

    Write-Host ""
    Write-Host ("window          : last {0} hour(s)" -f $Hours)
    Write-Host ("log path        : $LogPath")
    Write-Host ("lines total     : $($Stats.total)  parsed=$($Stats.parsed)  in_window=$($Stats.in_window)")
    if ($Stats.first_ts) {
        Write-Host ("first event     : $($Stats.first_ts.ToString('o'))")
        Write-Host ("last event      : $($Stats.last_ts.ToString('o'))")
    }
    Write-Host ("jobs            : done=$($Stats.jobs_done)  failed=$($Stats.jobs_failed)")
    Write-Host ("claim.failed    : $($Stats.claim_failed)")
    Write-Host ""

    $overall = $true
    foreach ($c in $checks) {
        $tag = if ($c.pass) { "PASS" } else { $overall = $false; "FAIL" }
        $color = if ($c.pass) { "Green" } else { "Red" }
        Write-Host ("  [{0}] {1,-48} {2}" -f $tag, $c.name, $c.detail) -ForegroundColor $color
    }
    Write-Host ""

    if ($overall) {
        Write-Host "VERDICT: PASS" -ForegroundColor Green
    } else {
        Write-Host "VERDICT: FAIL" -ForegroundColor Red
    }

    return $overall
}

# --- main -----------------------------------------------------------------

$since = (Get-Date).ToUniversalTime().AddHours(-$SinceHours)

Write-Host "MEFAI Home Worker worker -- heartbeat watch"
Write-Host "  log        : $LogPath"
Write-Host "  since      : $($since.ToString('o'))  (last $SinceHours h)"
Write-Host "  heartbeat  : every $HeartbeatSec s"
Write-Host ""

$stats = Scan-Window -Path $LogPath -Since $since
$ok = Print-Report -Stats $stats -Hours $SinceHours -HeartbeatSec $HeartbeatSec

if (-not $Tail) {
    exit ([int](-not $ok))
}

Write-Host ""
Write-Host "tailing $LogPath  (Ctrl-C to exit)" -ForegroundColor Cyan
Get-Content -LiteralPath $LogPath -Wait -Tail 0 | ForEach-Object {
    $e = Parse-LogLine $_
    if ($null -ne $e) { Format-EventLine -Entry $e }
}
