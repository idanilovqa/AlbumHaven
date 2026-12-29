#Requires -Version 5.1
<#
The Windows jobs' PostgreSQL server (action.yml). binaries.json pins the vendor's archive by version and by the SHA-256
the vendor publishes beside it; raise "trim" when the trimmed copy's content rules change, because the cache key is
made of the version and that number.

Key    prints the cache key and the time, for the restore's duration.
Fill   downloads the vendor's archive, checks its hash and writes the trimmed copy.
Start  hands the restored copy to a background process (Run) and returns, so that the unpack, initdb and the service
       start run beside the job's dependency and browser installs.
Join   waits for Run, prints its times and the time this job really waited, and fails with Run's error.

The server is a Windows service set up as the vendor's installer does it (the machine's locale, UTF-8, scram, the same
postgresql.conf lines), so bootstrap-windows-postgres.ps1 finds what it finds with a preinstalled one. Data checksums,
which initdb 18 turns on, stay off as they were on 17: the timed targets compare like with like.
#>
param(
    [Parameter(Mandatory = $true)][ValidateSet('Key', 'Fill', 'Start', 'Run', 'Join')][string]$Mode,
    [string]$Archive,
    [string]$PinsPath,
    [string]$RunnerTemp = $env:RUNNER_TEMP,
    # The system drive, where the runner image keeps its own server's data. Never an installed server's folder.
    [string]$InstallRoot = "$env:SystemDrive\album-haven-postgres",
    [int]$JoinTimeoutSeconds = 300
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $Archive) { $Archive = "$env:GITHUB_WORKSPACE/.windows-postgres/postgresql.zip" }
if (-not $PinsPath) { $PinsPath = Join-Path $PSScriptRoot 'binaries.json' }
$pins = Get-Content -LiteralPath $PinsPath -Raw | ConvertFrom-Json
$major = $pins.version.Split('.')[0]
$serviceName = "postgresql-x64-$major"
# What the jobs, and the servers they start from these binaries, call.
$requiredExecutables = @('postgres', 'initdb', 'pg_ctl', 'pg_isready', 'psql', 'pg_basebackup', 'pg_dump', 'pg_restore')
if ($Mode -cnotin @('Key', 'Fill')) {
    $stateRoot = Join-Path $RunnerTemp 'windows-postgres'
    $startedPath = Join-Path $stateRoot 'started.json'
    $resultPath = Join-Path $stateRoot 'result.json'
    $localArchive = Join-Path $stateRoot 'postgresql.zip'
    $installation = [IO.Path]::Combine($InstallRoot, $major)
    $bin = [IO.Path]::Combine($installation, 'bin')
    $data = [IO.Path]::Combine($installation, 'data')
}

function Get-EpochMilliseconds { return [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() }

function Get-ElapsedSeconds([Diagnostics.Stopwatch]$Watch) { return [math]::Round($Watch.Elapsed.TotalSeconds, 1) }

function Write-Json([string]$Path, $Value) {
    # Moved into place whole: Join reads the file while Run may still be writing it.
    [IO.File]::WriteAllText("$Path.partial", (ConvertTo-Json -InputObject $Value -Compress), (New-Object Text.UTF8Encoding($false)))
    Move-Item -LiteralPath "$Path.partial" -Destination $Path -Force
}

function Write-StepLine([string]$Target, [string]$Line) {
    [IO.File]::AppendAllText($Target, "$Line`n", (New-Object Text.UTF8Encoding($false)))
}

function Write-Timing($Values) { Write-Host "[windows-postgres-timing] $(ConvertTo-Json -InputObject $Values -Compress)" }

function Invoke-Native([string]$File, [string[]]$Arguments) {
    # A native command's stderr is output here, not an error: the exit code decides.
    $ErrorActionPreference = 'Continue'
    $output = (& $File @Arguments 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw "$(Split-Path -Leaf $File) failed with exit code ${LASTEXITCODE}: $output" }
    return $output
}

function Get-Sha256([string]$Path) {
    # Not Get-FileHash: Windows PowerShell started from PowerShell 7 can inherit a module path on which it is not found.
    $algorithm = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try { return -join ($algorithm.ComputeHash($stream) | ForEach-Object { $_.ToString('x2') }) }
    finally { $stream.Dispose(); $algorithm.Dispose() }
}

function New-TrimmedArchive([string]$Destination) {
    Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Destination) | Out-Null
    $vendor = "$Destination.vendor"
    try {
        $curl = @(Get-Command curl -CommandType Application)[0].Source
        $watch = [Diagnostics.Stopwatch]::StartNew()
        Invoke-Native $curl @('--fail', '--silent', '--show-error', '--location', '--output', $vendor, $pins.url) | Out-Null
        $hash = Get-Sha256 $vendor
        if ($hash -cne $pins.sha256) { throw "The download from $($pins.url) has SHA-256 $hash, not the pinned $($pins.sha256)." }
        $downloadSeconds = Get-ElapsedSeconds $watch
        $watch.Restart()
        $kept = @{}
        $source = [IO.Compression.ZipFile]::OpenRead($vendor)
        try {
            $target = [IO.Compression.ZipFile]::Open("$Destination.partial", [IO.Compression.ZipArchiveMode]::Create)
            try {
                foreach ($entry in $source.Entries) {
                    # The server and its client tools: no pgAdmin, StackBuilder, documentation, headers, symbols, import
                    # libraries or translations.
                    if ($entry.FullName -notmatch '^pgsql/((?:bin|lib|share)/.*[^/])$') { continue }
                    $name = $Matches[1]
                    if ($name -match '^share/locale/|\.(?:lib|pdb)$') { continue }
                    $from = $entry.Open()
                    $to = $target.CreateEntry($name, [IO.Compression.CompressionLevel]::Optimal).Open()
                    try { $from.CopyTo($to) } finally { $to.Dispose(); $from.Dispose() }
                    $kept[$name] = $true
                }
            } finally { $target.Dispose() }
        } finally { $source.Dispose() }
        foreach ($name in $requiredExecutables) {
            if (-not $kept.ContainsKey("bin/$name.exe")) { throw "The vendor's archive has no pgsql/bin/$name.exe." }
        }
        Move-Item -LiteralPath "$Destination.partial" -Destination $Destination -Force
        Write-Timing ([ordered]@{ phase = 'fill'; download = $downloadSeconds; trim = Get-ElapsedSeconds $watch
            files = $kept.Count; megabytes = [math]::Round((Get-Item -LiteralPath $Destination).Length / 1MB, 1) })
    } finally {
        Remove-Item -LiteralPath $vendor, "$Destination.partial" -Force -ErrorAction SilentlyContinue
    }
}

function Install-Server($Seconds) {
    # A service on port 5432: on any other machine that can be an installed server's port and name.
    if ($env:GITHUB_ACTIONS -cne 'true') { throw 'The PostgreSQL service is installed on GitHub runners only.' }
    if (Test-Path -LiteralPath $installation) { throw "$installation already exists." }
    $watch = [Diagnostics.Stopwatch]::StartNew()
    if (-not (Test-Path -LiteralPath $localArchive -PathType Leaf)) {
        New-TrimmedArchive $localArchive
        $Seconds.download = Get-ElapsedSeconds $watch
        $watch.Restart()
    }

    # Granted before the unpack, so every file inherits it. initdb and pg_ctl drop the Administrators group, so the
    # runner's account needs a grant of its own; the service runs as Network Service (S-1-5-20).
    New-Item -ItemType Directory -Path $data | Out-Null
    Invoke-Native 'icacls.exe' @($installation, '/grant', "${env:USERNAME}:(OI)(CI)F", '*S-1-5-20:(OI)(CI)RX', '/Q') | Out-Null
    Invoke-Native 'icacls.exe' @($data, '/grant', '*S-1-5-20:(OI)(CI)F', '/Q') | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($localArchive, $installation)
    Remove-Item -LiteralPath $localArchive -Force
    foreach ($name in $requiredExecutables) {
        if (-not (Test-Path -LiteralPath (Join-Path $bin "$name.exe") -PathType Leaf)) { throw "The trimmed archive has no bin/$name.exe." }
    }
    $Seconds.unpack = Get-ElapsedSeconds $watch
    $watch.Restart()

    # The superuser gets the login the runner image gives its own disposable server and exports to every process.
    if (-not $env:PGPASSWORD) { throw "The runner image's PGPASSWORD is not set." }
    $loginFile = Join-Path $stateRoot 'superuser-login'
    [IO.File]::WriteAllText($loginFile, $env:PGPASSWORD, (New-Object Text.UTF8Encoding($false)))
    try {
        Invoke-Native (Join-Path $bin 'initdb.exe') @('-D', $data, '-U', 'postgres', '-E', 'UTF8', '--auth=scram-sha-256',
            "--pwfile=$loginFile", '--no-data-checksums') | Out-Null
    } finally { Remove-Item -LiteralPath $loginFile -Force }
    [IO.File]::AppendAllText((Join-Path $data 'postgresql.conf'), (@('', "listen_addresses = '*'", 'port = 5432',
        "log_destination = 'stderr'", 'logging_collector = on', "log_line_prefix = '%t '", '') -join "`n"))
    $Seconds.initdb = Get-ElapsedSeconds $watch
    $watch.Restart()

    Invoke-Native (Join-Path $bin 'pg_ctl.exe') @('register', '-N', $serviceName, '-U', 'NT AUTHORITY\NetworkService', '-D', $data, '-w') | Out-Null
    Start-Service -Name $serviceName
    $connection = @('-h', '127.0.0.1', '-p', '5432', '-U', 'postgres')
    while ($true) {
        & (Join-Path $bin 'pg_isready.exe') @connection -q
        if ($LASTEXITCODE -eq 0) { break }
        if ($watch.Elapsed.TotalSeconds -ge 60) { throw "$serviceName does not accept connections after 60 s." }
        Start-Sleep -Milliseconds 250
    }
    $Seconds.serviceReady = Get-ElapsedSeconds $watch
    $identity = "select format('PostgreSQL %s, encoding %s, collate %s, ctype %s, data checksums %s', current_setting('server_version'), " +
        "pg_encoding_to_char(encoding), datcollate, datctype, current_setting('data_checksums')) from pg_database where datname = 'postgres'"
    return Invoke-Native (Join-Path $bin 'psql.exe') (@('-X', '-w', '-At', '-d', 'postgres') + $connection + @('-c', $identity))
}

function Invoke-Run {
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $seconds = [ordered]@{}
    $result = [ordered]@{ ok = $false; server = ''; error = ''; seconds = $seconds }
    try {
        $result.server = [string](Install-Server $seconds)
        $result.ok = $true
    } catch {
        $result.error = "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
        $logs = @(Get-ChildItem -Path (Join-Path $data 'log') -File -ErrorAction SilentlyContinue)
        if ($logs.Count) { $result.error += "`nServer log:`n$(@($logs | Get-Content -Tail 40) -join "`n")" }
    }
    $seconds.background = Get-ElapsedSeconds $watch
    Write-Json $resultPath $result
}

function Invoke-Start {
    $restoredAt = Get-EpochMilliseconds
    New-Item -ItemType Directory -Path $stateRoot | Out-Null
    $restored = Test-Path -LiteralPath $Archive -PathType Leaf
    if ($restored) {
        # Out of the checkout before any later step reads it.
        Move-Item -LiteralPath $Archive -Destination $localArchive
        Remove-Item -LiteralPath (Split-Path -Parent $Archive) -Recurse -Force
    } else {
        Write-Host "::warning::The PostgreSQL $($pins.version) binaries are not in the cache: this job downloads them itself."
    }
    foreach ($line in @("PGBIN=$bin", "PGROOT=$installation", "PGDATA=$data")) { Write-StepLine $env:GITHUB_ENV $line }
    # Through the shell (no redirection, no -NoNewWindow): the process inherits none of this step's output handles, so
    # the step ends at once instead of waiting for them to close.
    $script, $pinsFile, $temp, $root = @($PSCommandPath, $PinsPath, $RunnerTemp, $InstallRoot) | ForEach-Object { "`"$_`"" }
    $process = Start-Process -FilePath (Get-Process -Id $PID).Path -WindowStyle Hidden -PassThru -ArgumentList @(
        '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $script, '-Mode', 'Run',
        '-PinsPath', $pinsFile, '-RunnerTemp', $temp, '-InstallRoot', $root)
    $restoreSeconds = if ($env:RESTORE_STARTED_MS) { [math]::Round(($restoredAt - [long]$env:RESTORE_STARTED_MS) / 1000, 1) } else { $null }
    Write-Json $startedPath ([ordered]@{ processId = $process.Id; restored = $restored; cacheRestore = $restoreSeconds })
    Write-Host "PostgreSQL $($pins.version) starts in the background, binaries from the $(if ($restored) { 'cache' } else { 'vendor' })."
}

function Invoke-Join {
    if (-not (Test-Path -LiteralPath $startedPath -PathType Leaf)) { throw 'No PostgreSQL start to wait for: the job must start it first.' }
    $started = Get-Content -LiteralPath $startedPath -Raw | ConvertFrom-Json
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $problem = ''
    while (-not (Test-Path -LiteralPath $resultPath -PathType Leaf)) {
        if (-not (Get-Process -Id $started.processId -ErrorAction SilentlyContinue)) {
            # It may have written the result between the two checks.
            if (-not (Test-Path -LiteralPath $resultPath -PathType Leaf)) { $problem = 'the background process ended without a result' }
            break
        }
        if ($watch.Elapsed.TotalSeconds -ge $JoinTimeoutSeconds) {
            $problem = "the background process did not finish within $JoinTimeoutSeconds s of waiting"
            Stop-Process -Id $started.processId -Force
            break
        }
        Start-Sleep -Milliseconds 200
    }
    $line = [ordered]@{ phase = 'join'; binaries = $(if ($started.restored) { 'cache' } else { 'vendor' }); cacheRestore = $started.cacheRestore }
    $server = ''
    if (-not $problem) {
        $result = Get-Content -LiteralPath $resultPath -Raw | ConvertFrom-Json
        foreach ($entry in $result.seconds.PSObject.Properties) { $line[$entry.Name] = $entry.Value }
        $server = $result.server
        if (-not $result.ok) { $problem = $result.error }
    }
    $line.waited = Get-ElapsedSeconds $watch
    Write-Timing $line
    if ($problem) { throw "PostgreSQL $($pins.version) did not start: $problem" }
    Write-Host $server
}

switch ($Mode) {
    'Key' {
        Write-StepLine $env:GITHUB_OUTPUT "key=postgres-windows-x64-$($pins.version)-trim-$($pins.trim)"
        Write-StepLine $env:GITHUB_OUTPUT "started_ms=$(Get-EpochMilliseconds)"
    }
    'Fill' { New-TrimmedArchive $Archive }
    'Start' { Invoke-Start }
    'Run' { Invoke-Run }
    'Join' { Invoke-Join }
}
