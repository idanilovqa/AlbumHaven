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
    '\Process(*)\IO Read Bytes/sec',
    '\Process(*)\ID Process'
)
$lastTaskScan = [datetime]::MinValue
$samplerStart = Get-Date
$boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime
@(
    "sampler_start_utc=$($samplerStart.ToUniversalTime().ToString('o'))",
    "last_boot_utc=$($boot.ToUniversalTime().ToString('o'))",
    "uptime_min_at_start=$([math]::Round(($samplerStart - $boot).TotalMinutes, 1))",
    # Get-PSDrive, not Get-Volume: Get-Volume loads the storage management provider this sampler observes.
    "free_gb=$((Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Used -ne $null } | ForEach-Object { '{0}:{1:0.0}/{2:0.0}' -f $_.Name, ($_.Free / 1GB), (($_.Free + $_.Used) / 1GB) }) -join ' ')"
) | Set-Content -LiteralPath "$OutputPath.meta.txt" -Encoding utf8
'utc,cpu_pct,disk_read_mb_s,disk_write_mb_s,disk_queue,avail_mb,c_free_gb,d_free_gb,top_cpu,top_io_write,top_io_read,hot_services,running_tasks' | Set-Content -LiteralPath $OutputPath -Encoding utf8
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
        $topRead = (& $byName 'io read bytes/sec' 1MB) -join ' '
        # Name the services inside every busy shared host (svchost) and the servicing worker.
        $hot = $values | Where-Object { $_.Path -like '*\% processor time' -and $_.InstanceName -match '^(svchost|tiworker|taskhostw|wmiprvse)' -and $_.CookedValue -ge 30 }
        $hotServices = foreach ($instance in $hot) {
            $idPath = $instance.Path -replace '% processor time$', 'id process'
            $processId = ($values | Where-Object { $_.Path -eq $idPath } | Select-Object -First 1).CookedValue
            $names = @(Get-CimInstance Win32_Service -Filter "ProcessId = $([int]$processId)" -ErrorAction SilentlyContinue | ForEach-Object Name) -join '+'
            '{0}[{1}]={2:0}:{3}' -f $instance.InstanceName, [int]$processId, $instance.CookedValue, $names
        }
        $runningTasks = ''
        if ($hot -and ((Get-Date) - $lastTaskScan).TotalSeconds -ge 10) {
            $lastTaskScan = Get-Date
            $runningTasks = @(Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object State -eq 'Running' | ForEach-Object { "$($_.TaskPath)$($_.TaskName)" }) -join ' '
        }
        $cFree = [math]::Round((Get-PSDrive C -ErrorAction SilentlyContinue).Free / 1GB, 2)
        $dFree = [math]::Round((Get-PSDrive D -ErrorAction SilentlyContinue).Free / 1GB, 2)
        '{0},{1:0},{2:0.0},{3:0.0},{4:0.0},{5:0},{6},{7},"{8}","{9}","{10}","{11}","{12}"' -f (Get-Date).ToUniversalTime().ToString('HH:mm:ss.fff'), $cpu, $read, $write, $queue, $avail, $cFree, $dFree, $topCpu, $topIo, $topRead, ($hotServices -join ' '), $runningTasks |
            Add-Content -LiteralPath $OutputPath -Encoding utf8
    } catch {
        "$((Get-Date).ToUniversalTime().ToString('HH:mm:ss.fff')),sample-error,$($_.Exception.GetType().Name)" | Add-Content -LiteralPath $OutputPath -Encoding utf8
    }
}
# On stop: every event the storage stack logged while sampling, to name what started StorSvc's work.
$events = foreach ($log in @(Get-WinEvent -ListLog '*Stor*', '*StorageSense*', '*Defrag*', '*Volume*' -ErrorAction SilentlyContinue | Where-Object RecordCount)) {
    Get-WinEvent -FilterHashtable @{ LogName = $log.LogName; StartTime = $samplerStart } -ErrorAction SilentlyContinue |
        ForEach-Object { '{0:HH:mm:ss.fff} [{1}] id={2} {3}' -f $_.TimeCreated.ToUniversalTime(), $log.LogName, $_.Id, (($_.Message -replace '\s+', ' ') -replace '^(.{0,300}).*$', '$1') }
}
$events += Get-WinEvent -FilterHashtable @{ LogName = 'System'; StartTime = $samplerStart } -ErrorAction SilentlyContinue |
    Where-Object { $_.ProviderName -match 'Stor|Defrag|Ntfs|Volume|Service Control' } |
    ForEach-Object { '{0:HH:mm:ss.fff} [System/{1}] id={2} {3}' -f $_.TimeCreated.ToUniversalTime(), $_.ProviderName, $_.Id, (($_.Message -replace '\s+', ' ') -replace '^(.{0,300}).*$', '$1') }
Set-Content -LiteralPath "$OutputPath.events.txt" -Encoding utf8 -Value @(@($events | Sort-Object) + "events=$(@($events).Count)")
