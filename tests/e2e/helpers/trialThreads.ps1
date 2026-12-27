# Trial branch only, never merged. Every five seconds: who has the processor and who waits for it.
param([int]$ServerPid, [int]$LoadPid, [string]$StopFile, [int]$MaxSeconds = 540)
$ErrorActionPreference = 'Stop'
(Get-Process -Id $PID).PriorityClass = 'High'
$cores = [Environment]::ProcessorCount
$last = @{}
$lastAt = $null
$until = [DateTime]::UtcNow.AddSeconds($MaxSeconds)
while ([DateTime]::UtcNow -lt $until -and -not (Test-Path -LiteralPath $StopFile)) {
  $at = [DateTime]::UtcNow
  $groups = @{}
  $ready = 0
  foreach ($process in [Diagnostics.Process]::GetProcesses()) {
    if ($process.Id -eq 0) { $process.Dispose(); continue }
    $name = $process.ProcessName
    if ($process.Id -eq $ServerPid) { $name = 'SERVER' } elseif ($process.Id -eq $LoadPid) { $name = 'LOAD' } elseif ($process.Id -eq $PID) { $name = 'reader' }
    if (-not $groups.ContainsKey($name)) { $groups[$name] = @{ running = 0; ready = 0; cpu = 0.0; base = @{}; now = @{} } }
    $group = $groups[$name]
    try {
      $cpu = $process.TotalProcessorTime.TotalMilliseconds
      if ($last.ContainsKey($process.Id)) { $group.cpu += $cpu - $last[$process.Id] }
      $last[$process.Id] = $cpu
    } catch { }
    try { $group.base[[string]$process.BasePriority] = 1 } catch { }
    try {
      foreach ($thread in $process.Threads) {
        # 1 ready, 2 running, 3 standby (chosen, about to run).
        $state = [int]$thread.ThreadState
        if ($state -eq 2) { $group.running++ }
        if ($state -eq 1 -or $state -eq 3) { $group.ready++; $ready++ }
        if ($state -ge 1 -and $state -le 3) { $group.now[[string]$thread.CurrentPriority] = 1 + [int]$group.now[[string]$thread.CurrentPriority] }
      }
    } catch { }
    $process.Dispose()
  }
  if ($null -ne $lastAt) {
    $span = ($at - $lastAt).TotalMilliseconds
    $parts = foreach ($entry in $groups.GetEnumerator() | Sort-Object { -$_.Value.cpu }) {
      $group = $entry.Value
      if ($group.cpu -lt 20 -and $group.running + $group.ready -eq 0 -and $entry.Key -notin 'SERVER', 'LOAD') { continue }
      $now = ($group.now.GetEnumerator() | Sort-Object { [int]$_.Key } | ForEach-Object { "$($_.Key)x$($_.Value)" }) -join ','
      "$($entry.Key) cpu=$([Math]::Round($group.cpu))ms running=$($group.running) ready=$($group.ready) base=$(($group.base.Keys | Sort-Object { [int]$_ }) -join '/') now=$now"
    }
    "$($at.ToString('HH:mm:ss.fff')) span=$([Math]::Round($span))ms cores=$cores ready=$ready | $($parts -join ' | ')"
  }
  $lastAt = $at
  Start-Sleep -Milliseconds 5000
}
