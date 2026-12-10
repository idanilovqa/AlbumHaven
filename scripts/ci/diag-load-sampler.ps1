# DIAGNOSTIC ONLY (claude/diag-p9-ci-032-image-load, never for main): samples runner CPU, disk and
# the busiest processes every second, so a performance target's timing can be read against the
# runner's load. Writes one CSV row per sample until the stop file appears.
param(
    [Parameter(Mandatory = $true)][string]$OutputPath,
    [Parameter(Mandatory = $true)][string]$StopPath
)
$ErrorActionPreference = 'Continue'
$counters = @(
    '\Processor(_Total)\% Processor Time',
    '\PhysicalDisk(_Total)\Disk Read Bytes/sec',
    '\PhysicalDisk(_Total)\Disk Write Bytes/sec',
    '\PhysicalDisk(_Total)\Current Disk Queue Length',
    '\Memory\Available MBytes',
    '\Process(*)\% Processor Time',
    '\Process(*)\IO Write Bytes/sec',
    '\Process(*)\IO Read Bytes/sec'
)
'utc,cpu_pct,disk_read_mb_s,disk_write_mb_s,disk_queue,avail_mb,top_cpu,top_io' | Set-Content -LiteralPath $OutputPath -Encoding utf8
while (-not (Test-Path -LiteralPath $StopPath)) {
    try {
        $sample = Get-Counter -Counter $counters -SampleInterval 1 -MaxSamples 1 -ErrorAction SilentlyContinue
        $values = $sample.CounterSamples
        $pick = { param($pattern) ($values | Where-Object { $_.Path -like $pattern } | Select-Object -First 1).CookedValue }
        $cpu = & $pick '*\processor(_total)\% processor time'
        $read = (& $pick '*\physicaldisk(_total)\disk read bytes/sec') / 1MB
        $write = (& $pick '*\physicaldisk(_total)\disk write bytes/sec') / 1MB
        $queue = & $pick '*\physicaldisk(_total)\current disk queue length'
        $avail = & $pick '*\memory\available mbytes'
        $byName = {
            param($suffix, $scale)
            $values | Where-Object { $_.Path -like "*\process(*)\$suffix" -and $_.InstanceName -notin @('_total', 'idle') } |
                Group-Object { $_.InstanceName -replace '#\d+$', '' } |
                ForEach-Object { [pscustomobject]@{ Name = $_.Name; Value = ($_.Group | Measure-Object CookedValue -Sum).Sum / $scale } } |
                Sort-Object Value -Descending | Select-Object -First 4 |
                ForEach-Object { '{0}={1:0}' -f $_.Name, $_.Value }
        }
        $topCpu = (& $byName '% processor time' 1) -join ' '
        $topIo = (& $byName 'io write bytes/sec' 1MB) -join ' '
        '{0},{1:0},{2:0.0},{3:0.0},{4:0.0},{5:0},"{6}","{7}"' -f (Get-Date).ToUniversalTime().ToString('HH:mm:ss.fff'), $cpu, $read, $write, $queue, $avail, $topCpu, $topIo |
            Add-Content -LiteralPath $OutputPath -Encoding utf8
    } catch {
        "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss.fff')),sample-error,$($_.Exception.GetType().Name)" | Add-Content -LiteralPath $OutputPath -Encoding utf8
    }
}
