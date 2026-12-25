# Running functional E2E locally

Use the local functional E2E command for every fixture-backed Playwright case.
It plans the selected cases into lanes the way CI does, from the fallback times
in `tests/ci/ci-times-fallback.json`, or takes a given plan. Each lane gets an
invocation-owned fixture copy and PostgreSQL database and runs through the same
lane runner CI uses. Afterwards the command checks that every planned case ran
exactly once, and removes its state.

## Prerequisites

- Node dependencies are installed in this repository.
- Bootstrap and teardown prefer installed PowerShell 7 (`pwsh.exe`), falling
  back to Windows PowerShell when unavailable. Both use the same arguments and
  credential filtering; no service restart or test-contract change is implied.
- PostgreSQL 18 is installed at `C:\PostgreSQL\18` and the
  `postgresql-x64-18` service is available.
- Python resolves from `PLAYWRIGHT_PYTHON` or `PATH` and has the application test
  dependencies installed.
- The expanded `fixtures-v1.0.25` distribution is available at
  `..\album-haven-test-data\dist`. Its `profiles\functional-core` directory must
  contain `database`, `media`, and `loopback`.
- PostgreSQL passwordless automation is configured in `PGPASSFILE`. When that
  variable is unset, the command uses the current user's standard application-data
  path at `postgresql\pgpass.conf`.

- `ALBUM_HAVEN_TEST_POSTGRES_PORT` names the port of a throwaway PostgreSQL
  cluster. Outside GitHub Actions the runner refuses 5432, the installed
  server's port, which can serve real data, and never starts or changes a
  Windows service. The cluster must already be running and must be the data
  directory of the configured service; otherwise run the hosted gates.

Test-only pacing for the gallery catch-up after a restore (migration 0344), so an end-to-end case can watch its
progress. Never set them in production; unset, the catch-up runs at its defaults (250 albums per batch, no pause):

- `ALBUM_HAVEN_GALLERY_CATCH_UP_BATCH_ALBUMS`: albums per batch, clamped to 1–250.
- `ALBUM_HAVEN_GALLERY_CATCH_UP_BATCH_PAUSE_MS`: milliseconds between batches, clamped to 0–2000.

The app reads them once when a catch-up starts and logs once that they are in effect.

The runner connects through `localhost`. Do not replace it with `127.0.0.1`:
pgpass host matching is exact, and the supported local entry is scoped to
`localhost`.

## Commands

List the lanes of the plan and their exact case titles without provisioning
PostgreSQL or copying fixtures. Add any selection below to list only that
selection:

```powershell
npm run test:e2e:functional:local:list
```

Run one exact case. The command plans it into a lane of its own:

```powershell
npm run test:e2e:functional:local -- -Case "FTC-MOBILE-WEB-007 keeps ratings on one line while narrower galleries preserve selected card scale"
```

Run several exact cases. The command plans them into lanes, keeping each case's
isolated setup. Use a PowerShell array directly so each complete title remains
one argument:

```powershell
$cases = @(
  'FTC-ALBUM-DETAILS-017 orders missing track numbers by natural filename'
  'FTC-ALBUM-DETAILS-006 preserves mixed credits through an optimistic album-only split'
)
& ./scripts/run-functional-e2e-local.ps1 -Cases $cases
```

`-Case`, `-Cases`, and `-All` are mutually exclusive. Batch titles must be exact
and unique. The runner retains each case's isolated application requirements,
mutation ordering, one worker, and cleanup checks.

During release repair work, reproduce and verify the failing exact case locally,
then run the complete review-first CI pipeline. Use focused hosted runs only for
an unusually difficult or CI-specific failure that needs repeated hosted
feedback; after that focused run passes, return to the complete pipeline.
Preserve native `@area:<name>` tags for diagnosis and reporting. Do not substitute
a whole suite for exact local reproduction, or treat a lane as a product area.

The pipeline runs PR Agent Review and Codex PR Review independently and holds
test jobs until both applicable reviews succeed. Intentional review skips must match the classified
scope and pull-request context. Collect all review results before fixing their
findings; once reviews pass, collect the complete test failure inventory. If a
validated review finding requires a new commit, preserve its evidence and cancel
the superseded run. Verify its jobs have stopped, fix and verify locally, then
push to a new complete native pull-request pipeline. Held or cancelled runs do
not record review coverage or authorize publication. Final full CI must pass.

GitHub may withhold downloadable job logs until the job finishes. For live case
progress, use the signed-in Actions job page. An unchanged test-execution step
alone does not prove a hang.

Run one suite, or one product area (`-Area`). Each case of the registry in
`tests/ci/functional-shards.json` names its `suite` (`gallery-search-visual`,
`cover-providers`, `metadata-mutations`, `playback-utilities`), which the
regression gates select by:

```powershell
npm run test:e2e:functional:local -- -Suite metadata-mutations
```

Repeat a red hosted functional job: download its run's `ci-plan` artifact and
run its lane, or every lane of the plan without `-Lane`. The lane keeps its
cases, their order and their neighbours. It does not keep the load: a hosted job
runs its two lanes side by side on one runner, while this runs them one after
another on this machine. A failure that does not repeat may have needed that
load. `-Case` or `-Cases` narrows the lane to those cases:

```powershell
npm run test:e2e:functional:local -- -Plan .\ci-plan.json -Lane functional-7
```

Run every functional case, lane after lane:

```powershell
npm run test:e2e:functional:local -- -All
```

With no arguments, `test:e2e:functional:local` also runs every case. Only one
Playwright process runs at a time. The fixed shard assignment is gone: an old
`-Shard` command stops and names `-Suite`, `-Cases` or `-Plan` instead.

Advanced direct PowerShell usage can override the expanded fixture distribution
or Python executable without changing the supported setup path:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run-functional-e2e-local.ps1 `
  -Suite metadata-mutations `
  -FixtureDistribution $env:ALBUM_HAVEN_TEST_DATA_DIST `
  -PythonPath $env:PLAYWRIGHT_PYTHON
```

## What the command owns

Every lane receives a unique child directory under the system temporary
directory, a unique PostgreSQL database and three roles, and a checked free app
and provider port pair. The runner copies `functional-core`, loads its normal
PostgreSQL projection, clears owner runtime paths from the child environment,
and invokes `scripts/ci/validate-functional-shards.cjs` with the plan and the
lane. The plan stays in the run's `album-haven-functional-local-*-run` root, so
the run can be repeated with `-Plan`.

Read-only cases share an invocation. Each mutating case runs in its own app
invocation, with the captured PostgreSQL and media baseline restored before the
next invocation. An ordinary test failure is retained in the final result while
the remaining cases continue from that baseline.

Successful runs remove their temporary fixture, reports, database, and roles.
After ordinary test failures, the runner tears down PostgreSQL and removes the
large fixture copies, retaining Playwright output and blob reports at the
printed `album-haven-functional-local-*` path for diagnosis.

Exit code 2 means the runner could not verify an owned process had stopped. It
stops the remaining cases and lanes, preserves the database, fixture, and
failure evidence, and prints their temporary root. Verify the recorded owned
process tree and scoped ports are clear before cleaning up those exact resources
or starting another test wave. The command never targets the owner's
application process, database, music library, or media paths.

## Avoid the low-level runner

Do not invoke `scripts/run-playwright.cjs` directly for fixture-backed functional
cases. It assumes the fixture projection, isolated database, ports, and cleanup
have already been prepared. Likewise, `npm run test:e2e:functional` is the
low-level multi-config Playwright command; use the `:local` command when running
the approved fixture-backed functional cases on a developer machine.

If setup fails before Playwright starts, verify the fixture release, PostgreSQL
18 service, Python dependency environment, and the throwaway cluster's
`localhost:<port>` postgres entry in `PGPASSFILE`. No interactive password
prompt should be required.
