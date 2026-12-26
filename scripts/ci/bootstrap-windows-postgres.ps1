[CmdletBinding()]
param(
    # Ready: only the provision preflight's service start and readiness wait (a functional job's lane servers
    # back up the service before any provision, scripts/ci/run-functional-job.ps1).
    [Parameter(Mandatory = $true)][ValidateSet('Contract', 'Ready', 'Provision', 'Teardown')][string]$Mode,
    [string]$ServiceName,
    [ValidateSet('17', '18')][string]$ExpectedMajorVersion = '18',
    [string]$Pgbin = $env:PGBIN,
    [string]$HostName = 'localhost',
    [string]$DatabaseSuffix,
    [string]$RepositoryRoot = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)),
    [string]$RunnerTemp = $env:RUNNER_TEMP,
    [string]$GithubEnv = $env:GITHUB_ENV,
    [string]$StatePath,
    [string]$AdminRole = 'postgres',
    [string]$PythonPath = 'python',
    [int]$Port = 5432,
    [ValidateSet('Direct', 'Inherited')][string]$AppPrivilegeMode = 'Direct',
    [switch]$SkipFixtureLoad,
    # Another database this job provisioned with the same script; copied instead of migrated (see Invoke-Provision).
    [string]$TemplateDatabaseSuffix,
    # A functional lane's own base-backup server (scripts/ci/run-functional-job.ps1) instead of the service's data directory.
    [string]$ExpectedDataDirectory
)

$ErrorActionPreference = 'Stop'
Import-Module Microsoft.PowerShell.Utility -ErrorAction Stop
$allowedHosts = @('localhost', '127.0.0.1', '::1')
$requiredExecutables = @('postgres.exe', 'psql.exe', 'pg_isready.exe')
$onGithubActions = $env:GITHUB_ACTIONS -ceq 'true'

function Write-SecretMask([string]$Secret) {
    # A masking command only on GitHub Actions, which consumes it. Anywhere else it prints the secret.
    if ($onGithubActions) { [Console]::Out.WriteLine("::add-mask::$Secret") }
}

function Assert-DisposableServer {
    # Outside GitHub Actions 5432 is the installed server, which can be production's.
    if (-not $onGithubActions -and $Port -eq 5432) {
        throw 'The bootstrap refuses port 5432 outside GitHub Actions: pass the port of a throwaway cluster.'
    }
}

function Assert-ContractInputs {
    $expectedServiceName = "postgresql-x64-$ExpectedMajorVersion"
    if ($ServiceName -cne $expectedServiceName) { throw "PostgreSQL service must be $expectedServiceName." }
    $escapedMajorVersion = [regex]::Escape($ExpectedMajorVersion)
    if ([string]::IsNullOrWhiteSpace($Pgbin) -or $Pgbin -notmatch "(?i)(^|[\\/])$escapedMajorVersion([\\/])bin$") {
        throw "PGBIN must identify the PostgreSQL $ExpectedMajorVersion bin directory."
    }
    if ($HostName -cnotin $allowedHosts) { throw 'PostgreSQL host must be local loopback.' }
    if ([string]::IsNullOrWhiteSpace($DatabaseSuffix) -or $DatabaseSuffix -cnotmatch '^[a-z0-9]+(?:_[a-z0-9]+)*$') {
        throw 'Database suffix is invalid.'
    }
    if ($DatabaseSuffix.Length -gt 39) { throw 'Database suffix is too long for PostgreSQL role names.' }
    if ($TemplateDatabaseSuffix -and (
        $TemplateDatabaseSuffix -cnotmatch '^[a-z0-9]+(?:_[a-z0-9]+)*$' -or
        $TemplateDatabaseSuffix.Length -gt 39 -or
        $TemplateDatabaseSuffix -ceq $DatabaseSuffix -or
        # Direct grants name the template's own login roles, which a copy would carry over.
        $AppPrivilegeMode -cne 'Inherited'
    )) {
        throw 'Template database suffix is invalid.'
    }
    if ($Port -lt 1 -or $Port -gt 65535) { throw 'PostgreSQL port is invalid.' }
    foreach ($value in @($RepositoryRoot, $RunnerTemp, $GithubEnv, $StatePath)) {
        if ([string]::IsNullOrWhiteSpace($value) -or $value.IndexOfAny([char[]]@("`r", "`n", "`0")) -ge 0) {
            throw 'Bootstrap path contains invalid control characters.'
        }
    }
}

function Get-Names([string]$Suffix = $DatabaseSuffix) {
    $database = "album_haven_ci_$Suffix"
    $roles = [ordered]@{
        migrator = "album_haven_migrator_$Suffix"
        app = "album_haven_app_$Suffix"
        readonly = "album_haven_readonly_$Suffix"
        # Harness-only: clones the job's database from its golden test-data images
        # (scripts/ci/functional-golden-image.py). Never exported to an app or test process.
        cloner = "album_haven_cloner_$Suffix"
    }
    # Template databases the golden-image builder creates from the loaded fixture; teardown drops them.
    $imageDatabases = @('started', 'ready', 'deploy', 'missing') | ForEach-Object { "${database}_img_$_" }
    if ($database -ceq 'album_haven_core' -or $database -cnotmatch '^album_haven_ci_[a-z0-9]+(?:_[a-z0-9]+)*$') {
        throw 'Generated database name is forbidden.'
    }
    foreach ($role in $roles.Values) {
        if ($role.Length -gt 63 -or $role -cnotmatch '^album_haven_(?:migrator|app|readonly|cloner)_[a-z0-9]+(?:_[a-z0-9]+)*$') {
            throw 'Generated role name is invalid.'
        }
    }
    foreach ($imageDatabase in $imageDatabases) {
        if ($imageDatabase.Length -gt 63) { throw 'Generated image database name is too long.' }
    }
    return [pscustomobject]@{ Database = $database; Roles = $roles; ImageDatabases = $imageDatabases }
}

function Get-MigrationContract {
    $migrationRoot = Join-Path $RepositoryRoot 'migrations\postgres'
    $paths = @(Get-ChildItem -LiteralPath $migrationRoot -Filter '*.sql' -File | Sort-Object Name)
    if ($paths.Count -eq 0) { throw 'No PostgreSQL migrations were found.' }
    return @($paths | ForEach-Object {
        $isNontransactional = $_.Name -ceq '0083_add_album_raw_artist_search_index.sql'
        $arguments = @('-w', '-v', 'ON_ERROR_STOP=1')
        if (-not $isNontransactional) { $arguments += '-1' }
        $arguments += @('-f', $_.Name)
        $requiredValidIndexes = @()
        $indexDefinitionVerifier = $null
        $prerequisite = $null
        if ($isNontransactional) {
            $requiredValidIndexes = @('library.local_albums_normalized_raw_artists_trgm_idx')
            $indexDefinitionVerifier = 'scripts\postgres\verify_0083_album_raw_artist_index.sql'
            $prerequisite = 'scripts\postgres\prepare_0083_pg_trgm_schema.sql'
        }
        [ordered]@{
            name = $_.Name
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
            transactional = -not $isNontransactional
            arguments = $arguments
            requiredValidIndexes = $requiredValidIndexes
            indexDefinitionVerifier = $indexDefinitionVerifier
            prerequisite = $prerequisite
            recordChecksumAfterSuccess = $true
        }
    })
}

function Get-PasswordlessUrl([string]$Role, [string]$Database) {
    # Always explicit: pytest refuses a URL without a port (tests/py/postgres_target_guard.py).
    return "postgresql://$Role@$HostName`:$Port/$Database"
}

function Get-Contract {
    $names = Get-Names
    $pgpassPath = Join-Path $RunnerTemp "album-haven-postgres-$DatabaseSuffix.pgpass"
    $migratorUrl = Get-PasswordlessUrl $names.Roles.migrator $names.Database
    $appUrl = Get-PasswordlessUrl $names.Roles.app $names.Database
    $readonlyUrl = Get-PasswordlessUrl $names.Roles.readonly $names.Database
    $clonerUrl = Get-PasswordlessUrl $names.Roles.cloner 'postgres'
    return [ordered]@{
        service = [ordered]@{
            name = $ServiceName
            expectedMajorVersion = [int]$ExpectedMajorVersion
            host = $HostName
            allowedHosts = $allowedHosts
        }
        preflight = [ordered]@{
            requiredExecutables = $requiredExecutables
            serverVersionProbe = 'show server_version_num'
            clientVersionProbe = 'psql --version'
            requiredMajorVersion = [int]$ExpectedMajorVersion
            readinessTimeoutSeconds = 60
        }
        database = $names.Database
        roles = $names.Roles
        appPrivilegeMode = $AppPrivilegeMode
        migrations = Get-MigrationContract
        privilegeProbes = [ordered]@{
            migrator = [ordered]@{
                allow = @('create-schema', 'temporary-table', 'select', 'insert', 'update', 'delete', 'sequence-usage')
                deny = @('superuser', 'createdb', 'createrole', 'replication', 'bypassrls')
            }
            app = [ordered]@{
                allow = @('connect', 'temporary-table', 'schema-usage', 'select', 'insert', 'update', 'sequence-usage')
                deny = @('create-schema', 'truncate', 'references', 'trigger', 'ops-write')
            }
            cloner = [ordered]@{
                allow = @('createdb', 'own-job-databases')
                deny = @('superuser', 'createrole', 'replication', 'bypassrls')
            }
            readonly = [ordered]@{
                allow = @('connect', 'schema-usage', 'select')
                deny = @('temporary-table', 'insert', 'update', 'delete', 'truncate', 'sequence-usage')
            }
        }
        teardown = [ordered]@{
            terminateDatabase = $names.Database
            dropDatabase = $names.Database
            dropImageDatabases = $names.ImageDatabases
            dropRoles = @($names.Roles.app, $names.Roles.readonly, $names.Roles.cloner, $names.Roles.migrator)
            stateRequired = $true
            rejectUnownedTargets = $true
        }
        pgpass = [ordered]@{
            path = $pgpassPath
            scope = 'job'
            deleteOnTeardown = $true
        }
        secrets = [ordered]@{ maskBeforeUse = $true }
        githubEnvExports = [ordered]@{
            PGPASSFILE = $pgpassPath
            ALBUM_HAVEN_CI_DATABASE = $names.Database
            DATABASE_MIGRATOR_URL = $migratorUrl
            DATABASE_APP_URL = $appUrl
            DATABASE_READONLY_URL = $readonlyUrl
            DATABASE_IMAGE_CLONER_URL = $clonerUrl
            ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL = $migratorUrl
            ALBUM_HAVEN_FAKE_E2E_DATABASE_URL = $appUrl
            ALBUM_HAVEN_APP_DATABASE_URL = $appUrl
            # The one port-5432 target the pytest guard admits (tests/py/postgres_target_guard.py). Exported from
            # the tested ref: a dispatch runs main's workflow file, whose env may predate the guard.
            ALBUM_HAVEN_CI_POSTGRES_SERVICE = "$HostName`:$Port"
        }
        fixtureLoad = [ordered]@{
            script = 'scripts/ci/load-fixture-profile.py'
            databaseUrlEnvironment = 'ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL'
            fixtureRootEnvironment = 'ALBUM_HAVEN_FIXTURE_ROOT'
            profileEnvironment = 'ALBUM_HAVEN_FIXTURE_PROFILE'
            copyRequired = $true
            analyzeRequired = $true
            beforeTestExecution = $true
        }
    }
}

function Invoke-Checked([string]$Executable, [string[]]$Arguments) {
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $Executable @Arguments 2>&1 | Write-Output
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($exitCode -ne 0) { throw "Command failed: $([IO.Path]::GetFileName($Executable))" }
}

function Invoke-PsqlText([string]$Psql, [string]$Role, [string]$Database, [string]$Sql) {
    # Terse: a failed statement's error must not quote the statement, which can hold a password.
    $Sql | & $Psql -X -w -v ON_ERROR_STOP=1 -v VERBOSITY=terse -h $HostName -p $Port -U $Role -d $Database
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL command failed.' }
}

# Migrations that need nothing around them, applied in order in one psql session instead of two psql processes
# each (the file, then its ledger row): a psql start costs about 75 ms on a runner, which made 209 migrations take
# 32 s. Each file keeps its own transaction, with its ledger row inside it, and DISCARD ALL after its commit gives
# the next file a clean session (a file's SET, temporary table or advisory lock does not reach it). An error stops
# the session (ON_ERROR_STOP); its message names the file, and so does the exception. Each file's time is the
# server clock between the end of the file before and its own. The session starts with client_min_messages=warning
# (PGOPTIONS, for this one psql call): the files' thousands of NOTICE lines stay out of the log, while warnings and
# errors still print. A start option is the session's default, so DISCARD ALL's RESET ALL keeps it for every file,
# where a SET in the driver would hold for the first file only.
function Invoke-MigrationSession([string]$Psql, $Names, [string]$Root, [object[]]$Migrations, $Seconds) {
    if ($Migrations.Count -eq 0) { return }
    $driver = [Text.StringBuilder]::new()
    [void]$driver.AppendLine("select '[migration-start] ' || extract(epoch from clock_timestamp());")
    foreach ($migration in $Migrations) {
        if ($migration.name -notmatch '^[\w.-]+$') { throw "Invalid migration file name: $($migration.name)" }
        $file = (Join-Path $Root $migration.name).Replace('\', '/')
        [void]$driver.AppendLine('begin;').AppendLine("\i '$file'")
        [void]$driver.AppendLine("insert into ops.schema_migrations (migration_name, checksum) values ('$($migration.name)', '$($migration.sha256)') on conflict (migration_name) do update set checksum=excluded.checksum, applied_at=now();")
        [void]$driver.AppendLine('commit;').AppendLine('discard all;')
        [void]$driver.AppendLine("select '[migration-done] $($migration.name) ' || extract(epoch from clock_timestamp());")
    }
    $driverPath = Join-Path $RunnerTemp "album-haven-migrations-$DatabaseSuffix.sql"
    [IO.File]::WriteAllText($driverPath, $driver.ToString(), [Text.UTF8Encoding]::new($false))
    $started = $null
    $done = @{}
    $previousErrorActionPreference = $ErrorActionPreference
    $previousPgOptions = $env:PGOPTIONS
    try {
        $ErrorActionPreference = 'Continue'
        $env:PGOPTIONS = "$previousPgOptions -c client_min_messages=warning".Trim()
        & $Psql -X -w -q -At -v ON_ERROR_STOP=1 -h $HostName -p "$Port" -U $Names.Roles.migrator -d $Names.Database -f $driverPath 2>&1 | ForEach-Object {
            if ("$_" -match '^\[migration-start\] ([\d.]+)$') { $started = [double]$Matches[1] }
            elseif ("$_" -match '^\[migration-done\] (\S+) ([\d.]+)$') { $done[$Matches[1]] = [double]$Matches[2] }
            else { Write-Output $_ }
        }
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
        $env:PGOPTIONS = $previousPgOptions
        Remove-Item -LiteralPath $driverPath -Force -ErrorAction SilentlyContinue
    }
    $previous = $started
    foreach ($migration in $Migrations) {
        if (-not $done.Contains($migration.name)) { throw "Migration failed: $($migration.name)" }
        $Seconds[$migration.name] = [math]::Round($done[$migration.name] - $previous, 2)
        $previous = $done[$migration.name]
    }
    if ($exitCode -ne 0) { throw 'Command failed: psql.exe' }
}

function Get-MigrationIndexState(
    [string]$Psql,
    [string]$Role,
    [string]$Database,
    [string]$VerifierRelativePath
) {
    if ($VerifierRelativePath -cne 'scripts\postgres\verify_0083_album_raw_artist_index.sql') {
        throw "Invalid migration index verifier: $VerifierRelativePath"
    }
    $root = [IO.Path]::GetFullPath($RepositoryRoot)
    $verifierPath = [IO.Path]::GetFullPath((Join-Path $root $VerifierRelativePath))
    if (
        -not (Test-Path -LiteralPath $verifierPath -PathType Leaf)
    ) {
        throw 'The 0083 index-definition verifier is missing or unsafe.'
    }
    $verifierSql = Get-Content -LiteralPath $verifierPath -Raw
    $state = (& $Psql -X -w -v ON_ERROR_STOP=1 -h $HostName -p $Port -U $Role -d $Database -tAc $verifierSql 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'Could not inspect the 0083 index definition.' }
    if ($state -cnotin @('missing', 'ready', 'mismatched')) {
        throw "The 0083 index-definition verifier returned an invalid state: $state"
    }
    return $state
}

function Remove-InvalidMigrationIndexes(
    [string]$Psql,
    [string]$Role,
    [string]$Database,
    [string[]]$IndexNames,
    [string]$VerifierRelativePath
) {
    foreach ($indexName in $IndexNames) {
        if ($indexName -cnotmatch '^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$') {
            throw "Invalid migration index name: $indexName"
        }
        $indexState = Get-MigrationIndexState $Psql $Role $Database $VerifierRelativePath
        if ($indexState -ceq 'mismatched') {
            Invoke-PsqlText $Psql $Role $Database "drop index concurrently if exists $indexName;"
        }
    }
}

function New-Secret {
    return ([guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N'))
}

function Set-AdminAuthentication {
    $secret = [string]$env:POSTGRESQL_ADMIN_PASSWORD
    if ([string]::IsNullOrWhiteSpace($secret)) { $secret = 'root' }
    Write-SecretMask $secret
    $previous = [Environment]::GetEnvironmentVariable('PGPASSWORD', 'Process')
    [Environment]::SetEnvironmentVariable('PGPASSWORD', $secret, 'Process')
    return $previous
}

function Restore-AdminAuthentication([AllowNull()][string]$Previous) {
    [Environment]::SetEnvironmentVariable('PGPASSWORD', $Previous, 'Process')
}

function Clear-AdminAuthentication {
    [Environment]::SetEnvironmentVariable('PGPASSWORD', $null, 'Process')
}

function Wait-ServiceReady([object]$Contract) {
    foreach ($name in $requiredExecutables) {
        if (-not (Test-Path -LiteralPath (Join-Path $Pgbin $name) -PathType Leaf)) {
            throw "PGBIN executable is missing: $name"
        }
    }
    $ready = Join-Path $Pgbin 'pg_isready.exe'
    & $ready -h $HostName -p $Port -q
    $alreadyReady = $LASTEXITCODE -eq 0
    if (-not $alreadyReady) {
        # Outside GitHub Actions the named service is the installed server, whatever port was asked for.
        if (-not $onGithubActions) { throw 'The bootstrap never starts or changes a service outside GitHub Actions: start the throwaway cluster first.' }
        $service = Get-Service -Name $ServiceName -ErrorAction Stop
        if ($service.Name -cne $ServiceName) { throw 'Unexpected PostgreSQL service.' }
        if ($service.StartType -ne 'Automatic') { Set-Service -Name $ServiceName -StartupType Automatic }
        if ($service.Status -ne 'Running') { Start-Service -Name $ServiceName }

        $deadline = [DateTime]::UtcNow.AddSeconds($Contract.preflight.readinessTimeoutSeconds)
        do {
            & $ready -h $HostName -p $Port -q
            if ($LASTEXITCODE -eq 0) { break }
            Start-Sleep -Milliseconds 500
        } while ([DateTime]::UtcNow -lt $deadline)
        if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL readiness timeout expired.' }
    }
}

function Assert-ProvisionPreflight([object]$Contract) {
    Wait-ServiceReady $Contract
    $psql = Join-Path $Pgbin 'psql.exe'
    $clientVersion = (& $psql --version 2>&1 | Out-String)
    $escapedMajorVersion = [regex]::Escape($ExpectedMajorVersion)
    if ($LASTEXITCODE -ne 0 -or $clientVersion -notmatch "^(?s).*\b$escapedMajorVersion(?:\.|\b)") {
        throw "PostgreSQL client version is not $ExpectedMajorVersion."
    }
    $serverVersion = (& $psql -X -w -h $HostName -p $Port -U $AdminRole -d postgres -tAc 'show server_version_num' 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $serverVersion -notmatch "^$escapedMajorVersion\d{4}$") {
        throw "PostgreSQL server version is not $ExpectedMajorVersion."
    }

    $serverIdentity = (& $psql -X -w -h $HostName -p $Port -U $AdminRole -d postgres -F "`t" -tAc "select split_part(pg_read_file('postmaster.pid', 0, 64), E'\n', 1), current_setting('data_directory')" 2>&1 | Out-String).Trim()
    $identityParts = $serverIdentity -split "`t", 2
    if ($LASTEXITCODE -ne 0 -or $identityParts.Count -ne 2 -or $identityParts[0] -notmatch '^\d+$') {
        throw 'PostgreSQL server identity could not be verified.'
    }
    $serverProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $($identityParts[0])" -ErrorAction Stop
    $serviceConfig = Get-CimInstance Win32_Service -Filter "Name = '$ServiceName'" -ErrorAction Stop
    if ($serviceConfig.PathName -notmatch '(?i)(?:^|\s)-D\s+(?:"([^"]+)"|(\S+))') {
        throw 'PostgreSQL service data directory could not be verified.'
    }
    $serviceDataDirectory = if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
    $expectedExecutable = [IO.Path]::GetFullPath((Join-Path $Pgbin 'postgres.exe'))
    # Windows hides another account's executable path from non-elevated shells.
    $serverBinDirectory = if ($serverProcess.ExecutablePath) {
        Split-Path -Parent $serverProcess.ExecutablePath
    } else {
        (& $psql -X -w -h $HostName -p $Port -U $AdminRole -d postgres -tAc "select setting from pg_config where name = 'BINDIR'" 2>&1 | Out-String).Trim()
    }
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($serverBinDirectory)) {
        throw 'PostgreSQL server executable could not be verified.'
    }
    $actualExecutable = [IO.Path]::GetFullPath((Join-Path $serverBinDirectory 'postgres.exe'))
    $expectedDataDirectory = [IO.Path]::GetFullPath($(if ($ExpectedDataDirectory) { $ExpectedDataDirectory } else { $serviceDataDirectory }))
    $actualDataDirectory = [IO.Path]::GetFullPath($identityParts[1])
    if (-not $actualExecutable.Equals($expectedExecutable, [StringComparison]::OrdinalIgnoreCase) -or
        -not $actualDataDirectory.Equals($expectedDataDirectory, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'PostgreSQL server does not match the configured service boundary.'
    }
    return $psql
}

# Names a query that waits on another's lock, which the app log shows only as a slow request (FTC-GALLERY-NAV-036, run
# 50591244234). A wait is reported after deadlock_timeout, which is also when Postgres looks for a deadlock: a real one
# ends sooner, and nothing else changes. A statement over 500 ms is logged too, a COMMIT included: run 51022548035 held
# two requests 2.2 s with no lock wait. Parameter values stay out of the log. A statement that ran 250 ms also leaves
# its plan: a slow one may have a plan here that no other server gives it. Such a plan can hold the call's values;
# write-postgres-server-log.ps1 prints them as '?'. Nothing is measured inside a statement (log_analyze would slow
# every one). Server-wide, so only on a GitHub runner's own server.
function Enable-LockWaitLog([string]$Psql) {
    if (-not $onGithubActions) { return }
    foreach ($setting in @(
        "log_lock_waits = on", "deadlock_timeout = '200ms'", "log_checkpoints = on",
        "log_min_duration_statement = '500ms'", "log_parameter_max_length = 0", "log_parameter_max_length_on_error = 0",
        "session_preload_libraries = 'auto_explain'", "auto_explain.log_min_duration = '250ms'",
        "auto_explain.log_analyze = off", "auto_explain.log_timing = off", "auto_explain.log_buffers = off",
        "auto_explain.log_nested_statements = off", "auto_explain.log_parameter_max_length = 0"
    )) {
        Invoke-PsqlText $Psql $AdminRole 'postgres' "alter system set $setting;"
    }
    Invoke-PsqlText $Psql $AdminRole 'postgres' 'select pg_reload_conf();'
}

# The provision's own steps, timed (P9-CI: the 55-60 s a functional lane spends here): one line a phase, and the
# slowest migrations, for the job log. Printing changes nothing the provision does.
$script:provisionPhaseStarted = $null
function Write-ProvisionTiming([string]$Phase, [hashtable]$Extra = @{}) {
    $now = [DateTime]::UtcNow
    $line = [ordered]@{ phase = $Phase; ms = [int][math]::Round(($now - $script:provisionPhaseStarted).TotalMilliseconds) }
    foreach ($key in $Extra.Keys) { $line[$key] = $Extra[$key] }
    Write-Host "[postgres-provision-timing] $(ConvertTo-Json -InputObject $line -Compress -Depth 4)"
    $script:provisionPhaseStarted = $now
}

function Invoke-Provision([object]$Contract) {
    $script:provisionPhaseStarted = [DateTime]::UtcNow
    $previousAdminAuthentication = Set-AdminAuthentication
    try {
        $psql = Assert-ProvisionPreflight $Contract
    } catch {
        Restore-AdminAuthentication $previousAdminAuthentication
        throw
    }
    Write-ProvisionTiming 'preflight'
    [IO.Directory]::CreateDirectory($RunnerTemp) | Out-Null
    $secrets = [ordered]@{ migrator = New-Secret; app = New-Secret; readonly = New-Secret; cloner = New-Secret }
    foreach ($secret in $secrets.Values) { Write-SecretMask $secret }

    $names = Get-Names
    $collisionSql = "select (select count(*) from pg_roles where rolname in ('$($names.Roles.migrator)','$($names.Roles.app)','$($names.Roles.readonly)','$($names.Roles.cloner)')) + (select count(*) from pg_database where datname in ('$($names.Database)','$($names.ImageDatabases -join "','")'));"
    $collisionCount = (& $psql -X -w -h $HostName -p $Port -U $AdminRole -d postgres -tAc $collisionSql 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $collisionCount -cne '0') {
        Restore-AdminAuthentication $previousAdminAuthentication
        throw 'Bootstrap targets already exist or could not be inspected.'
    }
    $appRoleGrantClause = if ($AppPrivilegeMode -ceq 'Inherited') {
        'inherit in role album_haven_app'
    } else {
        'noinherit'
    }
    $roleSql = @"
-- These statements carry the new roles' secrets as text: none is logged, however slow.
set log_min_duration_statement = -1;
begin;
do `$bootstrap`$
begin
  if not exists (select 1 from pg_roles where rolname='album_haven_migrator') then create role album_haven_migrator nologin; end if;
  if not exists (select 1 from pg_roles where rolname='album_haven_app') then create role album_haven_app nologin; end if;
  if not exists (select 1 from pg_roles where rolname='album_haven_readonly') then create role album_haven_readonly nologin; end if;
end `$bootstrap`$;
create role $($names.Roles.migrator) login password '$($secrets.migrator)' nosuperuser nocreatedb nocreaterole noreplication nobypassrls in role album_haven_migrator;
create role $($names.Roles.app) login password '$($secrets.app)' nosuperuser nocreatedb nocreaterole noreplication nobypassrls $appRoleGrantClause;
create role $($names.Roles.readonly) login password '$($secrets.readonly)' nosuperuser nocreatedb nocreaterole noreplication nobypassrls in role album_haven_readonly;
-- CREATEDB and the job migrator's ownership: enough to clone and drop only this job's databases.
create role $($names.Roles.cloner) login password '$($secrets.cloner)' nosuperuser createdb nocreaterole noreplication nobypassrls noinherit;
grant $($names.Roles.migrator) to $($names.Roles.cloner) with inherit true, set true;
commit;
"@
    $state = [ordered]@{
        schemaVersion = 1
        suffix = $DatabaseSuffix
        database = $names.Database
        roles = $names.Roles
        pgpass = $Contract.pgpass.path
        host = $HostName
        port = $Port
    }
    try {
        [IO.File]::WriteAllText($StatePath, ($state | ConvertTo-Json -Depth 8), (New-Object Text.UTF8Encoding($false)))
        Enable-LockWaitLog $psql
        Invoke-PsqlText $psql $AdminRole 'postgres' $roleSql
        if ($TemplateDatabaseSuffix) {
            # A byte copy of the template, which ran every migration and the probes moments ago. Its objects belong
            # to the template's migrator: REASSIGN OWNED hands them over, ACL entries included, but it also takes
            # the template database itself, which goes back. Fails, without waiting, if anything is connected.
            $template = Get-Names $TemplateDatabaseSuffix
            Invoke-PsqlText $psql $AdminRole 'postgres' "create database $($names.Database) template $($template.Database) owner $($names.Roles.migrator);"
            Invoke-PsqlText $psql $AdminRole $names.Database "reassign owned by $($template.Roles.migrator) to $($names.Roles.migrator); alter database $($template.Database) owner to $($template.Roles.migrator); revoke execute on function pg_catalog.pg_stat_reset_single_table_counters(oid) from $($template.Roles.migrator);"
            # REASSIGN OWNED leaves default privileges behind: move the template migrator's to this one.
            $moveDefaultPrivilegesSql = @"
do `$move_default_privileges`$
declare
  statements text[];
  statement text;
begin
  select coalesce(array_agg(format('alter default privileges for role %I %s %s %s on %s %s %s%s',
           role_name, case when d.defaclnamespace = 0 then '' else format('in schema %I', n.nspname) end,
           action, a.privilege_type, kind.word, case when action = 'grant' then 'to' else 'from' end,
           case when a.grantee = 0 then 'public' else quote_ident(a.grantee::regrole::text) end,
           case when action = 'grant' and a.is_grantable then ' with grant option' else '' end)
         order by action desc, d.oid, a.grantee, a.privilege_type), '{}')
    into statements
  from pg_catalog.pg_default_acl d
  left join pg_catalog.pg_namespace n on n.oid = d.defaclnamespace
  cross join lateral aclexplode(d.defaclacl) a
  join (values ('r', 'tables'), ('S', 'sequences'), ('f', 'functions'), ('T', 'types'), ('n', 'schemas')) kind(code, word)
    on kind.code = d.defaclobjtype::text
  cross join (values ('grant', '$($names.Roles.migrator)'), ('revoke', '$($template.Roles.migrator)')) step(action, role_name)
  where d.defaclrole = '$($template.Roles.migrator)'::regrole and a.grantee <> d.defaclrole;
  foreach statement in array statements loop execute statement; end loop;
end `$move_default_privileges`$;
"@
            Invoke-PsqlText $psql $AdminRole $names.Database $moveDefaultPrivilegesSql
        } else {
            Invoke-PsqlText $psql $AdminRole 'postgres' "create database $($names.Database) owner $($names.Roles.migrator);"
        }
        Invoke-PsqlText $psql $AdminRole $names.Database "revoke all on database $($names.Database) from public; grant connect on database $($names.Database) to album_haven_app, album_haven_readonly, $($names.Roles.app); grant temporary on database $($names.Database) to album_haven_app, $($names.Roles.app);"
        # Owner-approved 2026-12-05: pytest's shared baseline resets autovacuum counters (isolatedPostgres.py); migrator only.
        Invoke-PsqlText $psql $AdminRole $names.Database "grant execute on function pg_catalog.pg_stat_reset_single_table_counters(oid) to $($names.Roles.migrator);"
        if (-not $TemplateDatabaseSuffix) {
            $pgTrgmPrerequisitePath = Join-Path $RepositoryRoot 'scripts\postgres\prepare_0083_pg_trgm_schema.sql'
            $pgTrgmPrerequisiteArguments = @(
                '-X', '-w', '-v', 'ON_ERROR_STOP=1', '-1',
                '-h', $HostName, '-p', $Port, '-U', $AdminRole,
                '-d', $names.Database, '-f', $pgTrgmPrerequisitePath
            )
            Invoke-Checked $psql $pgTrgmPrerequisiteArguments
        }
    } finally {
        Clear-AdminAuthentication
    }

    $pgpassLines = @(
        "$HostName`:$Port`:$($names.Database)`:$($names.Roles.migrator)`:$($secrets.migrator)",
        "$HostName`:$Port`:$($names.Database)`:$($names.Roles.app)`:$($secrets.app)",
        "$HostName`:$Port`:$($names.Database)`:$($names.Roles.readonly)`:$($secrets.readonly)",
        "$HostName`:$Port`:postgres`:$($names.Roles.cloner)`:$($secrets.cloner)"
    )
    [IO.File]::WriteAllLines($Contract.pgpass.path, $pgpassLines, (New-Object Text.UTF8Encoding($false)))
    $env:PGPASSFILE = $Contract.pgpass.path

    Write-ProvisionTiming $(if ($TemplateDatabaseSuffix) { 'roles-and-database-copy' } else { 'roles-and-database' })
    $migrationSeconds = [ordered]@{}
    $migrationRoot = Join-Path $RepositoryRoot 'migrations\postgres'
    # A copy carries the template's ledger, which must be this checkout's migration set exactly.
    if ($TemplateDatabaseSuffix) {
        [string[]]$expectedLedger = @($Contract.migrations | ForEach-Object { "$($_.name):$($_.sha256)" })
        [string[]]$copiedLedger = @(& $psql -X -w -h $HostName -p $Port -U $names.Roles.migrator -d $names.Database -tAc "select migration_name || ':' || checksum from ops.schema_migrations;")
        if ($LASTEXITCODE -ne 0) { throw 'Could not read the copied migration ledger.' }
        [Array]::Sort($expectedLedger, [StringComparer]::Ordinal)
        [Array]::Sort($copiedLedger, [StringComparer]::Ordinal)
        if (($expectedLedger -join "`n") -cne ($copiedLedger -join "`n")) { throw 'The template database does not carry this checkout''s migrations.' }
    }
    $session = [Collections.Generic.List[object]]::new()
    foreach ($migration in $Contract.migrations) {
        if ($TemplateDatabaseSuffix) { break }
        if ($migration.transactional -and -not $migration.prerequisite -and $migration.requiredValidIndexes.Count -eq 0) {
            $session.Add($migration)
            continue
        }
        Invoke-MigrationSession $psql $names $migrationRoot $session.ToArray() $migrationSeconds
        $session.Clear()
        $migrationStarted = [DateTime]::UtcNow
        $path = Join-Path $migrationRoot $migration.name
        if ($migration.prerequisite) {
            $prerequisitePath = Join-Path $RepositoryRoot $migration.prerequisite
            $prerequisiteArguments = @(
                '-X', '-w', '-v', 'ON_ERROR_STOP=1', '-1',
                '-h', $HostName, '-p', $Port, '-U', $names.Roles.migrator,
                '-d', $names.Database, '-f', $prerequisitePath
            )
            & $psql @prerequisiteArguments
            if ($LASTEXITCODE -ne 0) {
                throw "Migration prerequisite failed: $($migration.prerequisite)"
            }
        }
        $migrationArguments = @('-X', '-w', '-v', 'ON_ERROR_STOP=1')
        if ($migration.transactional) { $migrationArguments += '-1' }
        $migrationArguments += @('-h', $HostName, '-p', "$Port", '-U', $names.Roles.migrator, '-d', $names.Database, '-f', $path)
        $attemptLimit = if ($migration.requiredValidIndexes.Count -gt 0) { 2 } else { 1 }
        for ($attempt = 1; $attempt -le $attemptLimit; $attempt++) {
            try {
                if ($migration.requiredValidIndexes.Count -gt 0) {
                    Remove-InvalidMigrationIndexes $psql $names.Roles.migrator $names.Database $migration.requiredValidIndexes $migration.indexDefinitionVerifier
                }
                Invoke-Checked $psql $migrationArguments
                foreach ($indexName in $migration.requiredValidIndexes) {
                    $indexState = Get-MigrationIndexState $psql $names.Roles.migrator $names.Database $migration.indexDefinitionVerifier
                    if ($indexState -cne 'ready') {
                        throw "Migration $($migration.name) left a nonconforming index: $indexName"
                    }
                }
                break
            } catch {
                if ($migration.requiredValidIndexes.Count -gt 0) {
                    Remove-InvalidMigrationIndexes $psql $names.Roles.migrator $names.Database $migration.requiredValidIndexes $migration.indexDefinitionVerifier
                }
                if ($attempt -lt $attemptLimit) { continue }
                throw
            }
        }
        $ledgerSql = "insert into ops.schema_migrations (migration_name, checksum) values ('$($migration.name)', '$($migration.sha256)') on conflict (migration_name) do update set checksum=excluded.checksum, applied_at=now();"
        Invoke-PsqlText $psql $names.Roles.migrator $names.Database $ledgerSql
        $migrationSeconds[$migration.name] = [math]::Round(([DateTime]::UtcNow - $migrationStarted).TotalSeconds, 2)
    }
    Invoke-MigrationSession $psql $names $migrationRoot $session.ToArray() $migrationSeconds
    $slowest = [ordered]@{}
    foreach ($entry in @($migrationSeconds.GetEnumerator() | Sort-Object Value -Descending | Select-Object -First 5)) { $slowest[$entry.Key] = $entry.Value }
    Write-ProvisionTiming 'migrations' @{ count = $migrationSeconds.Count; slowestSeconds = $slowest }

    # Functional jobs use direct privileges because their mutation cases revoke
    # grants from only their own login. The Python migration suite explicitly
    # selects inherited mode because it verifies base-role grant repair.
    $copyAppPrivilegesSql = @"
do `$copy_app_privileges`$
declare
  privilege record;
begin
  for privilege in
    select allowed.privilege_type, namespace.nspname as object_name
    from pg_catalog.pg_namespace namespace
    cross join (values ('USAGE'), ('CREATE')) allowed(privilege_type)
    where namespace.nspname not like 'pg\_%' escape '\'
      and namespace.nspname <> 'information_schema'
      and has_schema_privilege('album_haven_app', namespace.oid, allowed.privilege_type)
  loop
    execute format('grant %s on schema %I to %I', privilege.privilege_type, privilege.object_name, '$($names.Roles.app)');
  end loop;

  for privilege in
    select allowed.privilege_type, relation.oid::regclass as object_name
    from pg_catalog.pg_class relation
    join pg_catalog.pg_namespace namespace on namespace.oid=relation.relnamespace
    cross join (values ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')) allowed(privilege_type)
    where namespace.nspname not like 'pg\_%' escape '\'
      and namespace.nspname <> 'information_schema'
      and relation.relkind in ('r','p','v','m','f')
      and has_table_privilege('album_haven_app', relation.oid, allowed.privilege_type)
  loop
    execute format('grant %s on table %s to %I', privilege.privilege_type, privilege.object_name, '$($names.Roles.app)');
  end loop;

  -- Column-only grants (for example UPDATE (kind) on library.cover_references).
  for privilege in
    select allowed.privilege_type, relation.oid::regclass as object_name, attribute.attname as column_name
    from pg_catalog.pg_class relation
    join pg_catalog.pg_namespace namespace on namespace.oid=relation.relnamespace
    join pg_catalog.pg_attribute attribute on attribute.attrelid=relation.oid
      and attribute.attnum>0 and not attribute.attisdropped and attribute.attacl is not null
    cross join (values ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) allowed(privilege_type)
    where namespace.nspname not like 'pg\_%' escape '\'
      and namespace.nspname <> 'information_schema'
      and relation.relkind in ('r','p','v','m','f')
      and not has_table_privilege('album_haven_app', relation.oid, allowed.privilege_type)
      and has_column_privilege('album_haven_app', relation.oid, attribute.attnum, allowed.privilege_type)
  loop
    execute format('grant %s (%I) on table %s to %I', privilege.privilege_type, privilege.column_name, privilege.object_name, '$($names.Roles.app)');
  end loop;

  for privilege in
    select allowed.privilege_type, relation.oid::regclass as object_name
    from pg_catalog.pg_class relation
    join pg_catalog.pg_namespace namespace on namespace.oid=relation.relnamespace
    cross join (values ('USAGE'), ('SELECT'), ('UPDATE')) allowed(privilege_type)
    where namespace.nspname not like 'pg\_%' escape '\'
      and namespace.nspname <> 'information_schema'
      and relation.relkind='S'
      and has_sequence_privilege('album_haven_app', relation.oid, allowed.privilege_type)
  loop
    execute format('grant %s on sequence %s to %I', privilege.privilege_type, privilege.object_name, '$($names.Roles.app)');
  end loop;

  for privilege in
    select allowed.privilege_type, routine.oid::regprocedure as object_name
    from pg_catalog.pg_proc routine
    join pg_catalog.pg_namespace namespace on namespace.oid=routine.pronamespace
    cross join (values ('EXECUTE')) allowed(privilege_type)
    where namespace.nspname not like 'pg\_%' escape '\'
      and namespace.nspname <> 'information_schema'
      and has_function_privilege('album_haven_app', routine.oid, allowed.privilege_type)
  loop
    execute format('grant %s on function %s to %I', privilege.privilege_type, privilege.object_name, '$($names.Roles.app)');
  end loop;
end
`$copy_app_privileges`$;
"@
    if ($AppPrivilegeMode -ceq 'Direct') {
        Invoke-PsqlText $psql $names.Roles.migrator $names.Database $copyAppPrivilegesSql
    }
    Write-ProvisionTiming 'app-privileges'

    $migratorProbeSql = @'
begin;
create schema ci_privilege_probe_schema;
create temporary table ci_privilege_probe (id bigint generated always as identity, value text);
insert into ci_privilege_probe (value) values ('created');
update ci_privilege_probe set value='updated';
delete from ci_privilege_probe;
select nextval(pg_get_serial_sequence('ci_privilege_probe','id'));
rollback;
do $probe$
begin
  if exists (
    select 1
    from pg_roles
    where rolname=current_user
      and (rolsuper or rolcreatedb or rolcreaterole or rolreplication or rolbypassrls)
  ) then
    raise exception 'migrator role attributes are overbroad';
  end if;
end $probe$;
'@
    $appProbeSql = @'
begin;
create temporary table ci_app_privilege_probe (value text);
insert into ci_app_privilege_probe (value) values ('temporary');
insert into library.libraries (name, library_kind, metadata) values ('CI app privilege probe','local','{"probe":true}'::jsonb);
update library.libraries set metadata='{"probe":"updated"}'::jsonb where name='CI app privilege probe';
rollback;
do $probe$
begin
  begin
    truncate table library.libraries;
    raise exception 'app unexpectedly truncated library.libraries';
  exception when insufficient_privilege then null;
  end;
  begin
    insert into ops.schema_migrations (migration_name, checksum) values ('ci-probe','forbidden');
    raise exception 'app unexpectedly wrote ops.schema_migrations';
  exception when insufficient_privilege then null;
  end;
  if not (
    has_database_privilege(current_user,current_database(),'temporary')
    and has_schema_privilege(current_user,'app','usage')
    and has_schema_privilege(current_user,'library','usage')
    and has_schema_privilege(current_user,'integration','usage')
    and has_schema_privilege(current_user,'ops','usage')
    and has_table_privilege(current_user,'library.libraries','select,insert,update')
    and has_table_privilege(current_user,'integration.lastfm_settings','select,insert,update')
    and has_sequence_privilege(current_user,'library.libraries_id_seq','usage')
    and not has_schema_privilege(current_user,'app','create')
    and not has_table_privilege(current_user,'library.libraries','truncate,references,trigger')
    and not has_table_privilege(current_user,'ops.schema_migrations','insert')
  ) then
    raise exception 'app privilege boundary is incomplete or overbroad';
  end if;
end $probe$;
'@
$readonlyProbeSql = @'
select 1 from library.libraries limit 1;
do $probe$
begin
  begin
    create temporary table ci_readonly_privilege_probe (value text);
    raise exception 'readonly unexpectedly created a temporary table';
  exception when insufficient_privilege then null;
  end;
  begin
    create temporary table ci_readonly_privilege_probe (value text);
    raise exception 'readonly unexpectedly created a temporary table';
  exception when insufficient_privilege then null;
  end;
  begin
    insert into library.libraries (name) values ('forbidden');
    raise exception 'readonly unexpectedly inserted library.libraries';
  exception when insufficient_privilege then null;
  end;
  begin
    update library.libraries set name=name;
    raise exception 'readonly unexpectedly updated library.libraries';
  exception when insufficient_privilege then null;
  end;
  begin
    delete from library.libraries;
    raise exception 'readonly unexpectedly deleted library.libraries';
  exception when insufficient_privilege then null;
  end;
  begin
    truncate table library.libraries;
    raise exception 'readonly unexpectedly truncated library.libraries';
  exception when insufficient_privilege then null;
  end;
  if not (
    has_schema_privilege(current_user,'library','usage')
    and has_table_privilege(current_user,'library.libraries','select')
    and not has_database_privilege(current_user,current_database(),'temporary')
    and not has_table_privilege(current_user,'library.libraries','insert,update,delete,truncate')
    and not has_sequence_privilege(current_user,'library.libraries_id_seq','usage')
  ) then
    raise exception 'readonly privilege boundary is incomplete or overbroad';
  end if;
end $probe$;
'@
    # The probes roll back, but a sequence they advance stays advanced. The template ran them once already,
    # as a migrated database does, so a copy puts its sequences back afterwards.
    $sequenceStateSql = "select coalesce(string_agg(format('select setval(%L, %s, %L::boolean);', quote_ident(s.schemaname) || '.' || quote_ident(s.sequencename), coalesce(s.last_value, s.start_value), s.last_value is not null), ' ' order by s.schemaname, s.sequencename), '') from pg_catalog.pg_sequences s where s.schemaname in ('app', 'integration', 'library', 'ops');"
    if ($TemplateDatabaseSuffix) {
        $restoreSequencesSql = ((& $psql -X -w -h $HostName -p $Port -U $names.Roles.migrator -d $names.Database -tAc $sequenceStateSql 2>&1 | Out-String).Trim())
        if ($LASTEXITCODE -ne 0) { throw 'Could not read the copied sequence states.' }
    }
    Invoke-PsqlText $psql $names.Roles.migrator $names.Database $migratorProbeSql
    Invoke-PsqlText $psql $names.Roles.app $names.Database $appProbeSql
    Invoke-PsqlText $psql $names.Roles.readonly $names.Database $readonlyProbeSql
    if ($TemplateDatabaseSuffix -and $restoreSequencesSql) {
        Invoke-PsqlText $psql $names.Roles.migrator $names.Database $restoreSequencesSql
    }
    $clonerProbeSql = @"
do `$probe`$
begin
  if not exists (
    select 1 from pg_roles
    where rolname=current_user and rolcreatedb
      and not (rolsuper or rolcreaterole or rolreplication or rolbypassrls)
  ) then
    raise exception 'cloner role attributes are missing or overbroad';
  end if;
  if not pg_has_role(current_user, '$($names.Roles.migrator)', 'usage') then
    raise exception 'cloner role cannot own the job database';
  end if;
end `$probe`$;
"@
    Invoke-PsqlText $psql $names.Roles.cloner 'postgres' $clonerProbeSql
    Write-ProvisionTiming 'privilege-probes'

    foreach ($entry in $Contract.githubEnvExports.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key, [string]$entry.Value, 'Process')
    }
    if (-not $SkipFixtureLoad) {
        $loader = Join-Path $RepositoryRoot $Contract.fixtureLoad.script
        Invoke-Checked $PythonPath @($loader, '--fixture-root', $env:ALBUM_HAVEN_FIXTURE_ROOT, '--profile', $env:ALBUM_HAVEN_FIXTURE_PROFILE, '--database-url', $Contract.githubEnvExports.DATABASE_MIGRATOR_URL)
        Write-ProvisionTiming 'fixture-load'
    }

    $lines = @($Contract.githubEnvExports.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" })
    $githubEnvWriter = [IO.StreamWriter]::new(
        $GithubEnv,
        $true,
        (New-Object Text.UTF8Encoding($false))
    )
    try {
        foreach ($line in $lines) { $githubEnvWriter.WriteLine($line) }
    } finally {
        $githubEnvWriter.Dispose()
    }
}

function Invoke-Teardown {
    if (-not (Test-Path -LiteralPath $StatePath -PathType Leaf)) { throw 'Bootstrap state is required for teardown.' }
    try { $state = Get-Content -LiteralPath $StatePath -Raw | ConvertFrom-Json } catch { throw 'Bootstrap state is invalid.' }
    $names = Get-Names
    if ($state.schemaVersion -ne 1 -or [string]$state.suffix -cne $DatabaseSuffix -or [string]$state.database -cne $names.Database) {
        throw 'Bootstrap state contains an unowned teardown target.'
    }
    if ($state.database -ceq 'album_haven_core' -or $state.database -cnotmatch '^album_haven_ci_') { throw 'Forbidden teardown database.' }
    foreach ($key in @('migrator', 'app', 'readonly', 'cloner')) {
        if ([string]$state.roles.$key -cne [string]$names.Roles[$key]) { throw 'Bootstrap state contains an unowned role.' }
    }
    if (
        [string]$state.pgpass -cne [string]$contract.pgpass.path -or
        [string]$state.host -cne $HostName -or
        [int]$state.port -ne $Port
    ) {
        throw 'Bootstrap state contains an unowned teardown resource.'
    }
    $psql = Join-Path $Pgbin 'psql.exe'
    if (-not (Test-Path -LiteralPath $psql -PathType Leaf)) { throw 'PGBIN psql.exe is missing.' }
    $previousAdminAuthentication = Set-AdminAuthentication
    try {
        Invoke-PsqlText $psql $AdminRole 'postgres' "select pg_terminate_backend(pid) from pg_stat_activity where datname='$($names.Database)' and pid<>pg_backend_pid(); drop database if exists $($names.Database); $(($names.ImageDatabases | ForEach-Object { "drop database if exists $_;" }) -join ' ') drop role if exists $($names.Roles.app); drop role if exists $($names.Roles.cloner); drop role if exists $($names.Roles.readonly); drop role if exists $($names.Roles.migrator);"
    } finally {
        Restore-AdminAuthentication $previousAdminAuthentication
    }
    if (Test-Path -LiteralPath $state.pgpass) { Remove-Item -LiteralPath $state.pgpass -Force }
    Remove-Item -LiteralPath $StatePath -Force
}

if (-not $ServiceName) { $ServiceName = "postgresql-x64-$ExpectedMajorVersion" }
if ([string]::IsNullOrWhiteSpace($StatePath)) { $StatePath = Join-Path $RunnerTemp "album-haven-postgres-$DatabaseSuffix.state.json" }
Assert-ContractInputs
if ($Mode -cne 'Contract') { Assert-DisposableServer }
$contract = Get-Contract
switch ($Mode) {
    'Contract' { $contract | ConvertTo-Json -Depth 12 -Compress }
    'Ready' { Wait-ServiceReady $contract }
    'Provision' { Invoke-Provision $contract }
    'Teardown' { Invoke-Teardown }
}
