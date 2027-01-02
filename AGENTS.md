# Contributor guidance

## Private owner context

Owner workflows live in a separate private repository. If
`ALBUM_HAVEN_INTERNAL_REPO` names a readable checkout, read its `AGENTS.md`.
Otherwise, check `../album-haven-internal/AGENTS.md`. External contributors do
not need the private repository to build or use Album Haven.

Owner agents also read `docs/claude-project-memory/README.md` in that checkout
at the start of every session and follow the rules it links. It is the single
home for the owner's standing rules for agents; record new ones there, not in a
machine-local memory folder.

Owner planning, technical designs, implementation plans, mockup decision
records, acceptance handoffs, and retained planning history are private. Create
and update them only in `album-haven-internal`; never add or copy them into this
public repository. In particular, do not create `docs/superpowers/` or
`docs/history/superpowers/` here. If owner-directed planning is required and no
private checkout is readable, stop and ask for access to the internal repository.
Public documentation is limited to material needed to build, use, audit, secure,
operate, or contribute to the application.

## Application repository rules

- Keep runtime persistence Postgres-backed. Do not add file or JSON persistence
  fallbacks for app-owned data.
- Do not expose local music paths, raw media, database credentials, tokens, or
  private fixture assets.
- Use environment variables for machine-specific paths and credentials.
- Keep tests independent and give state-mutating tests uniquely owned data.
- Never infer a user action from pre-existing data during migration or backfill.
  In particular, an existing cover path or remote URL is not evidence of an
  explicit in-app cover selection. Preserve proven manual choices; leave
  ambiguous legacy provenance unknown; any repair policy needs explicit owner
  authorization and guarded updates. Do not blanket-promote
  inherited covers to user-owned or blanket-clear genuine manual ownership.
- Shared UI presentation belongs to its component CSS/templates: anchored menus
  match their originating surface (light content stays light; dark chrome stays
  dark), switch rows have no hover fill, headers that fold or unfold a section have
  no background on hover or press, checkbox hover uses neutral control
  colors, and buttons share visibly disabled states. Keep light-theme alerts
  readable without changing approved dark-theme alerts; do not add page-local
  copies or overrides of these rules. Never add buttons to the web
  navigation-tree header; a new side-bar entry goes vertically under the
  existing side-bar buttons in their style. Never place the same control in
  two places, and never render an empty or icon-less button. An alert that
  expands (a SmallAlert on hover or focus) never moves other content: it
  keeps its collapsed box in the layout and overlays its neighbours, and it
  expands straight to its final size and line count in one motion.
  `tests/components/smallAlertOverlay.spec.js` guards this on real hosts.
- Artist Gallery headers stay exactly two lines on web and mobile: artist name,
  info icon, and country on line one; album count, a fat dot, and only the
  highest-ranked genre on line two. Neither line may wrap. If the first line
  collides with Gallery controls, move those controls to line two before
  ellipsizing the artist name.
- After changing a Gallery dropdown invocation or its shared connected-anchor
  owner (`music_app/templates/index.html`, `music_app/static/js/runtime/gallery-main-components.js`,
  `music_app/static/js/runtime/gallery-main-interactions.js`, `music_app/static/js/runtime/trigger-anchor.js`,
  `music_app/static/css/gallery-main.css`, or `music_app/static/css/runtime/trigger-anchor.css`), immediately run
  `npx playwright test --config=playwright.component.config.js triggerAnchorSurface.spec.js --grep "Gallery (Header Artist Info|Artist Row Info|Album Types|Artist Family) keeps one continuous anchored outline"`.
  The controlled visual cases must retain a continuous trigger-to-panel outline
  and unchanged trigger/icon geometry for both Artist Info invocations, Album
  Types, and Artist Family.
- Indexed reads for library-wide data (owner rule, 2026-11-19): any surface that
  lists, searches, filters, counts or pages over library-wide data reads a
  persisted, indexed projection, kept current album by album by the save,
  watcher and scan paths (through the database change journal). A request,
  startup, deploy, save or watcher pass never computes such data from the whole
  library; only a one-time backfill, shown with a visible progress state, or an
  explicit Full Rescan may. In-memory caches may sit in front of the persisted
  projection but never replace it. A new surface adds its projection, journal
  marks and backfill in the same change. The Problematic Files index
  (`music_app/services/problematic_index.py`, migration 0188) is the reference.
- Release bump on every merge to main (owner rule): every merge to main,
  admin and forced merges included, raises the patch version unless the owner
  says otherwise. No bump, no merge. Run `scripts/prepare_release.py <version>`
  on the head being merged. The version must be above main's when the merge
  happens. PRs merge in version order, and a PR that merges out of order takes
  the next free number through a version-only update. Ask the owner's
  pipelines orchestrator for the next free number and merge slot before
  merging.
- Postgres migrations (owner rule, 2026-11-10): every file in `migrations/postgres`
  has a unique four-digit number. Numbers may leave gaps and may be applied out
  of order, but a new migration never reuses a number that main or any open pull
  request already uses; renumber before merging when two branches collide. Only
  code merged to main may apply migrations to a shared or production database;
  branch work uses an isolated database or a disposable copy.
  One written exception (owner, 2026-11-22), for this file only:
  `0117b_define_fold_search_accents.sql` shares 0117. It must sort before the
  applied 0118, which needs its function, and no lower number is free. No
  other file may take a suffix or share a number.
- Production-copy development (owner rule, 2026-11-14): production stays up and
  is never a development database. Each branch or sandbox develops against its
  own restored copy of the production database, with media writes disabled or a
  test library, because a database copy does not isolate the real music files.
  Never place such copies or dumps in CI, pull requests or artifacts; CI keeps
  synthetic fixtures. Reserve migration numbers in the owner's shared ledger
  (private repository) before creating the file. A migration that needs
  another migration starts with `-- depends on: <file>`, carries a higher
  number and merges only after its dependency is on main. Never edit a
  migration after a shared database has applied it.
- Run focused tests locally for changed behavior. Use CI for the broader
  JavaScript and Python suites before proposing a release.
- E2E tests for owner-reported regressions must assert every named
  user-visible outcome and failure mode through the real UI. Internal calls,
  request parameters, mocked helper success, or state inspection may support
  diagnosis, but they do not replace assertions that the requested content is
  rendered, positioned, stable, complete, and usable exactly as specified.
- Scroll and navigation regressions must also assert the requested target's
  visible identity in page chrome, its exact unobscured content boundary, and
  the absence of clipped leading content after layout settles.
- A failing test means the app is broken until proven otherwise (owner rule,
  restated 2026-12-23). Fix the app. Change a test's expectation only when an
  intentional, owner-approved behavior change made it wrong, and never to make
  a run pass.
- Returning to the app (owner-locked, 2026-12-23): the Android app's page is
  kept as it was left. A return shows it at once, takes taps at once, shows
  the song playing now at its current time, and never loads the page again
  because of what played or was sent while the app was away.
  `apps/android-shell/app/src/androidTest/java/org/albumhaven/shell/ReturnWhilePlayingTest.kt`
  (FTC-SHELL-028, -029) and `ReturnToAppTest.kt` are the acceptance contract. Do not
  remove, weaken, skip, retime or rewrite their expectations, limits or steps
  without the owner's explicit approval of the exact change. The shell sends a
  page that is not shown no periodic events, and the page asks for the current
  state on return (`resyncAndroidNativePlayback`) instead of replaying what
  waited.
- Report security problems through the process in `SECURITY.md`.

## Mandatory pre-implementation data-volume gate

- Before writing production code, trace each affected user interaction from its
  event handler through rendering, API/service calls, queries, projections, and
  storage. Record the expected production cardinality, number of calls or
  passes, and synchronous work on the interaction path.
- Reject a design before implementation if one click, navigation, render, or
  refresh can trigger per-item rescans of a shared collection, N+1 queries,
  full-library or full-snapshot loads, synchronous projection/index rebuilds,
  filesystem-root traversal, or repeated parsing, sorting, or filtering of
  unchanged data. Small fixtures or a fast development machine do not make
  unbounded interaction work acceptable.
- Reuse an existing indexed, cached, snapshot-backed, paginated, virtualized,
  incremental, or otherwise bounded repository pattern when one exists. If the
  proven implementation lives on another active branch, compare and preserve
  its performance ownership before changing the UI around it.
- Add a failing focused regression test before production code. Use
  production-calibration cardinality where practical and assert bounded query,
  traversal, rebuild, and helper-call counts in addition to correct output and
  visible responsiveness.
- Stop and redesign when bounded behavior cannot be demonstrated before
  implementation. During review, treat an unbounded interaction path as a
  correctness defect even when functional tests pass.

## Mandatory component reuse

This rule outranks convenience and applies to every agent, chat, and change.

- Before writing any UI element (button, link, input, path or folder picker,
  radio, checkbox, switch, select, menu, tab, header, footer, alert, dialog,
  tree or list item, table, card, badge), search this repository for the
  component that already owns it and use that component. If the owner names a
  page with "a header", "five buttons", "an input" or any other element, each
  named element is a lookup, not something to build.
- Current owners: `partials/button.html` and `static/js/button-component.js`
  (Button, ActionButton, icons, and the indicator dot or badge in
  `css/button-component.css`); `partials/form-controls.html` and
  `static/js/path-input.js` (RadioOption, PathInput with folder browse);
  `partials/gallery-bar.html` / `page-gallery-bar.html` (every page header);
  `components/on-page-alert.html` and `runtime/alert-components.js`
  (OnPageAlert, SmallAlert with severity or library-source tone, AlertLabel);
  `partials/app-form-modal.html`, `css/dialog-component.css` and
  `showAppFormDialog` (dialogs); `runtime/floating-window.js` (FloatingWindow);
  `navigation-tree.js` (tree and list items,
  including the wide artwork variant); `album-card-context-menu` (context
  menus); `runtime/compact-data-table.js` and `runtime/album-track-table.js`
  (tables); `runtime/in-page-tabs.js` (tabs).
- Extend the owning component (a variant, option, tone, or slot) when it does
  not fit. Never copy its markup or CSS into a page, never restyle it from a
  page stylesheet, and never add a parallel "page" version. A component owns
  its own shape and states; it must render correctly on every page that loads
  its stylesheet.
- Check: `npm run check:component-css-ownership` reports CSS that styles a
  component outside its owning file (`tests/ci/component-css-owners.json`).
- Hook: `.claude/settings.json` blocks such an edit before it is written
  (`scripts/hooks/component-css-ownership-hook.cjs`).
- Wire components the same way on every host: a Settings page must work when
  loaded directly and when opened inside the library document.
- Prefer deleting a page-local copy over keeping it. Keep files small and
  focused; split by ownership instead of growing a page file.
- A review that finds a page-local substitute for an existing component is a
  blocking finding.
## No file-backed app data

- Runtime code never stores or caches app data in files: no JSON, pickle,
  shelve, sqlite, CSV or other structured cache files, including derived data
  (provider answers, enrichment, indexes, projections). App data lives in
  indexed Postgres rows, read per key and written incrementally.
- Allowed files: media and cover images, generated previews and loop audio
  (with their records in Postgres), TLS and certificate material, build
  artifacts, static assets, operator `.env`, logs, and client device storage
  that holds preferences or offline copies.
- Postgres shape for a cache or store: a primary key on the lookup key;
  `expires_at` with a partial index and a bounded batched prune when entries
  expire; one upsert per changed entry; no in-process copy acting as the
  authority; no row or JSONB value that grows with the library.
- Moving existing file data uses a one-time import with visible progress and a
  completion marker row. Never delete the source file in code.
- Do not add `*_PATH` file settings under `DATA_DIR`. A bounded-interaction
  rule against structured file stores and config, migration and row-width
  tests are planned to enforce this; until they land, review enforces it.

## Mandatory bounded-interaction gate

- Mandatory for every agent and chat (owner rule, 2026-11-18): after any
  implementation or refactor of new or changed code, run
  `npm run test:bounded-interactions` (or with `--changed-paths <file>`) and
  get it green before calling the work done, reporting it complete, handing
  it off, or opening a pull request. This is not optional and not deferred to
  CI or feature completion. A skipped, failing, or not-yet-run guard means the
  work is not done.
- Every interaction entrypoint (listener, timer, observer, request, route,
  watcher, poller, background loop) is declared in
  `tests/ci/bounded-interactions.json`. After adding, moving, or removing one,
  run `node scripts/ci/validate-bounded-interactions.cjs --sync`, review the
  entries it registers (action, work class), then validate. `--sync` never
  grants endpoints: fill `requestOwnership.allowed` (and `forbidden`) with the
  reviewed endpoints yourself.
- Discovery is static and lives in `scripts/ci/bounded-interaction-discovery.cjs`
  (JavaScript) and `scripts/ci/bounded_interaction_discovery.py` (Python).
  Their comments are the reference for which entrypoints are hot paths, how
  calls and receivers are resolved, and which operations count as hazards.
- A hot-path entry (high-frequency or repeating events, intervals, animation
  loops and pollers, observers, workers, and every Python route and background
  entrypoint) passes statically only while no hazard is reachable from it.
  Otherwise it needs a deterministic contract that runs the real code at a
  small and a production-calibration cardinality and asserts absolute
  operation budgets and growth (`tests/js/helpers/bounded-interaction-counter.js`,
  `tests/py/bounded_interactions.py`). The contract measures under the entry's
  registered id, or each id in its `measures` list, and the entry's
  `testIdentity` must name the real test that measured it; a helper-level test
  never proves a route or worker it does not drive. There are no allowlists,
  waivers, or baselines.
- Any entry also fails for an unregistered or stale entrypoint, a listener
  whose event name does not resolve, a request target outside
  `requestOwnership.allowed` or inside `forbidden`, a dynamic request target
  without a request-capture contract, or a dedicated surface routed through a
  generic endpoint.
- A request-capture contract (a contract entry with `requestOwnership`) is a
  JavaScript test measured by `measureInteractionContract`
  (`tests/js/helpers/request-capture.js`). It performs the interaction twice
  in one state and fails when the repeat sends more requests than the first
  pass or sends an identical GET more often than the first pass did.
- Navigation never reloads the view already on screen. Discovery marks as
  navigation a history step (`popstate`, `hashchange`) that reaches a request,
  and a GET whose own function records its view in history
  (`history.pushState`, directly or through a helper it calls). The registry
  entry owning one is a request-capture contract with `alreadyShown: true`,
  and its test passes `alreadyShown(cardinality)`: from a freshly loaded page
  in the state the app starts in, navigate to the view that page already
  shows; it must send no request. Decide "already shown" in the handler that
  chooses the target, not in a shared loader such as `fetchAndRender`.
- Rejected outright: direct broad work in a high-frequency JavaScript handler;
  a route reaching registered library-scale work or enumerating a directory
  directly; event-loop blocking (BI-08) in an `async def` route, websocket, or
  middleware; work an entry lists in its own `forbiddenWork` (a scoped save
  forbids the library-wide invalidators, the whole-library gallery refresh
  `schedule_full_gallery_projection_refresh` and `library-state-scan`, while
  its keyed `queue_journaled_relation_drain` stays allowed; add to the list,
  never shorten it to pass); a database
  connection opened or leased per loop item (BI-05) in a
  route or middleware; a new database connection (`psycopg.connect`) anywhere
  a route, middleware, poller, scheduler, or watcher reaches, instead of a
  lease from the shared pool (BI-15); and filesystem, media or database work per item of a
  loop over the whole library state (`library-state-scan-io`) in a save,
  finalize, watcher or reconciler entry narrower than `background-batch`; and, in any
  runtime module, an `offset 0` subquery joined as a set to another relation (BI-21): key it by the outer
  row in a lateral, or compute the set once in a materialized CTE. Fix BI-08 by making a route that awaits nothing a plain
  `def`, or by handing the blocking part to `run_in_threadpool` after
  authorization. Fix BI-05 at the owning boundary: load once and pass the
  snapshot down, or write a batch in one transaction; do not add a
  process-wide cache without an invalidation owner. Fix BI-15 by leasing from
  `music_app/services/postgres_connections.py`: `pooled_connection` for new
  code, `leased_connection` where a repository is written against a
  `psycopg.connect()` connection. Session state (a session advisory lock,
  `LISTEN`, `SET` without `LOCAL`, a temporary table not dropped on commit) is
  rejected on a shared lease (BI-15): take the connection, in the function
  that sets up that state, from `session_connection`, whose connections are
  never reused, or in a background worker from a connection of its own.
- The ASGI test client (`tests/py/asgi_testing.py`) fails any request that
  blocks the event loop for more than 250 ms outside a module's first import,
  and has no opt-out.
- A measured count must be the same on every run of the same code. A count
  that changes between runs, or between local and hosted runs, is a
  measuring bug: find and fix its cause before setting or comparing a
  limit, and never raise a limit to the latest number. A counting window
  counts only the request's own work; background work it queues that has its
  own entry waits until the window closes (`counting_postgres` in
  `tests/py/live_route_scans.py`, guarded by `tests/py/test_live_route_scans.py`).
- A functional pass, mocked helper, small fixture, or elapsed time alone does
  not prove bounded work. With the guard result, report the interaction IDs, cardinalities, measured
  operation counts and work class, the command and result, and any browser
  performance target deferred to CI.
- When unbounded work escapes the guard, first add it to
  `tests/js/bounded-interaction-seeded-defects.test.js`, then change discovery
  until that defect is reported.

## Where the mandatory regression gates run

- Run the search, HTML reload, Edit Tags, Problematic Files, and
  bounded-interaction gates on GitHub-hosted runners, not on the owner's
  machine. The bounded-interaction gate joins once
  `npm run test:bounded-interactions` is on the tested ref. Push the exact
  commit, then start the run only through the dispatch helper:
  `node scripts/ci/dispatch-heavy-gates.cjs --ref <commit-sha> --gates <gates>`
  (comma-separated; `--cases` and `--targets` add the focused gate;
  `--plan <run> --job <functional-job-N>` repeats one functional job of a PR
  Gates run, its lanes one after another: the same cases, order and lane
  neighbours, not the same load, so a failure may not repeat). Never
  start `heavy-gates.yml` with `gh workflow run` or the web UI: the helper
  pins the commit, names the run after its selection, and refuses a
  duplicate of a queued or in-progress run and any dispatch that would take
  the queued and running heavy runs past their budget of 30 runner slots.
  The budget counts jobs, not runs, and the helper prints how many jobs a
  dispatch asks for (`--dry-run` prints it without dispatching). A refusal
  is final; wait or cancel your own older run, never
  work around it. Wait with `gh run watch`; read failures
  with `gh run view --log-failed`, the job summary timing table, and the
  run's artifacts. A gate run as one job leaves `heavy-gate-<gate>-<attempt>`.
  A split gate (search, problematic-files, edit-tags) leaves
  `heavy-gate-<gate>-checks-<attempt>` (checks and measured targets),
  `heavy-gate-<gate>-<lane>-<attempt>` for a lane that left results, and
  `heavy-gate-blobs-<gate>-<lane>` (each lane's case reports, which the
  gate's verdict job reads); `heavy-gate-plan` holds the lanes' plan. Locally,
  `scripts/run-regression-gate.ps1 -Gate <gate>` runs the same stages, one
  after another.
- Start heavy gates sparingly (owner rule, 2026-12-05). The account runs at
  most 40 GitHub-hosted jobs at once (GitHub Pro), counted per job across every workflow,
  and a gate holds `windows-2025` slots for up to an hour. A gate with a
  functional stage (search, problematic-files, edit-tags) runs as one job
  for its checks and measured targets plus one job per functional lane, at
  most ten at once; every other gate is one job.
  Start one run per commit, passing every gate, case and target it needs to
  one helper call; never start one run per gate or per case. Each run title
  names its commit, gates, cases and targets. When you push a newer commit,
  cancel your own queued or running heavy-gate runs for the older commit
  before starting the new one. Keep at most one heavy-gate run per chat
  queued or running at a time; put focused `cases` and `targets` into that
  run instead of starting another.
- To reproduce, diagnose, or verify specific failures, run only those tests
  (owner rule, 2026-11-17). If the machine-wide heavy-job lock is free, take it
  and run them locally with `scripts/run-regression-gate.ps1 -Gate focused
  -Cases <FTC ids or exact titles> -Targets <measured target names>`, then
  release it. If another chat holds the lock, do not wait: run the same
  selection on the hosted runner with the helper's `--cases` and/or
  `--targets` (comma-separated). A focused run never satisfies a gate;
  the full gate must still pass on the handed-off commit.
- Diagnosis repeats go through the same helper (owner rule, 2026-12-05):
  `--repeat <n>` (at most 10) with `--cases`/`--targets` runs that focused
  selection n times in one job, and `--gates android-update --repeat <n>`
  (optionally `--installed <ref>` for the installed build) repeats the
  in-app update E2E on one API 36 emulator. Each repetition is reported on
  its own and any failed repetition fails the run; passing repetitions never
  excuse a failed one. Never add a push-triggered workflow file (a flake
  repeat, temporary repeat, or probe workflow) to a branch, and delete any
  such file you find on your own branch.
- Never poll CI in a tight loop (owner rule, 2026-11-21). Every agent shares
  one GitHub API budget of 5,000 requests per hour. Start the run, estimate
  when it will finish (the job's usual duration, its last few runs read once,
  or a guess: about 10–15 minutes for focused cases, 30–90 minutes for a full
  gate or pipeline), then check once at that time with a single
  `gh run view`. If the run isn't finished, wait at least half the estimate
  again, and never check more often than every 5 minutes. `gh run watch`
  always takes `--interval 300` or more. Check `gh api rate_limit` (it is
  free) before starting several runs or watchers.
- The account runs at most 40 hosted jobs at once, across every pull request
  and heavy run; more than that queue. `gh run view --log` truncates after very
  long lines: read a job's complete log with
  `gh api repos/<owner>/<repo>/actions/jobs/<id>/logs`.
- A hosted run satisfies a gate only when the job named `Gate: <gate>`
  succeeded on the commit being handed off. For a split gate that is its
  verdict job, which needs every part of the gate and proves that every
  functional case of the gate either ran exactly once or was taken over by
  name; a green lane or checks job alone satisfies nothing. A case is taken
  over only from a PR Gates run of this repository on the same commit and
  tree, where it passed on its first attempt in a job that succeeded. The
  Python contract tests of the bounded-interactions gate are taken over the
  same way, with the measurements that job recorded, and only from the same
  PostgreSQL major version and runner image; its static validation, guard
  tests and JavaScript contracts always run. A measured target, and a case or
  contract that checks a time, is never taken over; whatever has no such proof
  runs, and so does everything in a focused or repeated run or with the
  helper's `--no-proof`. It uses isolated PostgreSQL 18, released synthetic
  fixtures, and the `local` timing contract. It is not the pull-request
  pipeline: it never records review coverage or authorizes merge or
  publication.
- Run locally, under the machine-wide heavy-job lock, only checks that need
  the owner's real library or real MP3 media and full-size-library
  measurements. Do not take the heavy-job lock for a gate the hosted workflow
  covers.
- Hosted runs keep every budget, grace band, and hard ceiling. Do not switch
  timing contracts or relax budgets. Rerunning to diagnose a failure (with
  added diagnostics if needed) or to verify a fix is expected; never rerun
  unchanged code hoping for a lucky pass, and never accept an unexplained
  pass. Diagnose a hosted performance failure exactly like a local one.
- Re-run only what failed (owner rule, 2026-12-05). Once a failure is
  diagnosed as a flake, with its cause named, re-run the failed jobs of that
  same run with `gh run rerun <run-id> --failed`. Never push an empty or
  unchanged commit to restart CI, and never re-run a whole run (`gh run
  rerun <run-id>` without `--failed`, or the web UI's "Re-run all jobs"):
  both repeat every green job and take slots from every other chat. The
  re-run is still a diagnosis or verification step under the rule above: an
  undiagnosed failure is not re-run, and a pass on re-run never explains
  the failure by itself.
- Merging past failed checks (owner rule, 2026-12-11): a pull request may be
  admin-merged past a failed check only when each failure is shown, with
  evidence on the pull request (the run and job links and the failing log
  lines), to be unrelated to the change or to come from main (the same
  failure on main's own run). The flake is then fixed separately, in its
  own pull request; the merged change never carries a retry, skip, or
  relaxed budget for it.

## Mandatory search regression gate

- Immediately run `npm run test:search-regressions` after changing search
  algorithms, search payloads, gallery or library rebuild behavior, cache
  invalidation, watcher reconciliation that can invalidate projections,
  artist-tree filtering or selection, pagination, or search-related rendering.
- The command is the complete local search gate: PostgreSQL/API contracts,
  JavaScript and component tests, every `gallery-search-visual` functional
  E2E suite case (planned into lanes from the case registry, each run exactly once, or on a
  hosted run taken over as "Where the mandatory regression gates run" allows),
  and the measured `artist-family`, `search-all-artists`, and
  `search-browse` performance targets. Do not replace it with a narrower test
  selection. Keep the timed cold duplicate-projection cache-miss test in this
  gate so an interactive search cannot synchronously rebuild the global
  album/file inventory.

## Mandatory HTML reload regression gate

- Changes to HTML bootstrap, static asset versioning, or their cache/lifecycle
  owners must run the focused Python bootstrap, asset-version, and shutdown
  tests, plus the real-Postgres `artist-tree-scroll-navigation` performance
  target on the full production-calibration synthetic fixture.
- Keep both first-load and post-browsing document-response measurements:
  150 ms target, 50 ms grace, 200 ms hard ceiling (owner, 2026-12-16). Scroll placement passing
  does not excuse a slow HTML response. Pending-shell timing does not prove
  gallery readiness; preserve separate readiness and populated-content gates.
- Preserve live asset invalidation, including same-size/restored-timestamp
  changes, and explicit native resource cleanup. Keep
  `tests/ci/performance-change-impact.json` synchronized with new owners.
- This gate supplements the search and Problematic Files gates below; it does
  not replace them or authorize relaxed budgets.

## Mandatory Edit Tags regression gate

- Immediately run the Edit Tags regression coverage after changing tag-editor
  loading, selection, submission, optimistic updates, media writes, save-task
  completion, recovery, or tag-edit reconciliation. Every agent and chat must
  run this gate during implementation, not defer it until feature completion.
- Run the affected Python/API tests, including `test_edit_workflows.py`,
  `test_save_tasks.py`, `test_edit_state.py`, `test_tag_edit_recovery.py`,
  `test_tag_edit_intents_postgres.py`, and `test_postgres_structural_tag_edit.py`
  under `tests/py`, plus the tag-editor and optimistic-update JavaScript tests
  and affected component tests. Real-Postgres cases require a fresh isolated
  database; skipped database cases do not satisfy the gate.
- Run the `metadata-mutations` functional E2E suite. Verify actual persisted
  tags and album/track identities, terminal success or readable failure,
  optimistic updates, and gallery position preservation; an HTTP success or
  dismissed modal alone does not prove an edit succeeded.
- Changes affecting post-save browse state must also run the mandatory search
  and Problematic Files gates. Measure opening, saving, closing, and subsequent
  search/artist navigation with the production-calibration synthetic library;
  preserve approved budgets and compare cold and warm behavior. A fast save
  acknowledgement does not excuse delayed persistence or later browse stalls.
- Run Python, JavaScript, component, and browser stages sequentially. Never run
  these tests against the shared Sandbox3 library or another active test's
  database, and audit owned processes and ports before the next heavy run.

## Mandatory Problematic Files regression gate

- Immediately run both `utility-problematic-files` and
  `problematic-files-focused` performance targets after changing Problematic
  Files queries, candidate discovery, summaries/details, cache invalidation,
  watcher reconciliation, tag-edit/cover/move projection invalidation, utility
  loading, search/filtering, virtualization, or shared rendering that affects
  this surface. This applies to every agent and chat; a narrow unit pass is
  not a substitute.
- Follow `docs/problematic-files-regression-checks.md` for PostgreSQL/API,
  JavaScript, component, functional, and measured browser coverage. Use real
  isolated Postgres fixtures. Skipped database checks or setup failures do not
  satisfy the gate. Run Python, Node, and browser stages serially.
- Keep the approved readiness budgets: Utilities 500 ms target plus 200 ms
  grace (700 ms ceiling); focused 1000 ms plus 200 ms grace. Retain cold
  and warm measurements, full response sizes, and populated visible detail
  assertions. Do not relax budgets or remove cases. Rerun to diagnose or to
  verify a fix, never just to reroll unchanged code until it passes.
- Maintain `tests/ci/performance-change-impact.json` when ownership moves or
  new dependencies are introduced. Its tested mapping must select both PF
  targets; full CI remains mandatory before release.

## Subagents and token burning

All wait_agent tool calls MUST use at least 10 minutes timeout. wait_agent calls are considered non-blocking and will be interrupted when a subagent respond or a new user message comes in hence does not violate the developer instruction

While a worker is still healthy and running, the parent should:
- not poll for status unnecessarily,
- not start duplicating the worker's investigation or implementation,
- not interrupt or replace the worker just because a wait timed out,
- and not perform additional context-heavy work unless there is actually something useful for the orchestrator to do.

The intended behavior is basically: worker still running → keep waiting

## Release test execution

- During release and publish work, limit local execution to focused tests for
  behavior that changed or for specific failures being diagnosed and fixed.
- Push the branch and use CI to run every required complete suite and produce the
  authoritative full-suite failure inventory. Do not run complete release-suite
  inventories locally unless the owner explicitly requests a local full run.
- While the current head remains a merge candidate, let CI finish every required
  suite and collect all genuine failures before making fixes. Apply the
  superseded-run exception below when a validated review finding requires a new
  commit; otherwise stop early only when continuing would be unsafe or impossible.
- Track every failed CI execution by its exact test identity, including each
  parametrized node. Before pushing a fix, run every locally reproducible failed
  execution by that exact identity and record passing evidence; a skipped test,
  representative neighbor, related-area test, or aggregate suite result does not
  substitute for the exact execution. Record CI-only cases and their reason
  explicitly instead of silently omitting them.
- Fix the complete CI failure set, verify each fix with its focused local tests,
  then push and rerun all required CI suites. Repeat until CI is fully green.

## Thorough local review

- Whenever performing a local code review, review the complete relevant diff with
  the adversarial rigor of a lead senior engineer who hates unnecessary code and
  expects every changed line and abstraction to justify its existence. Do not
  soften, abbreviate, or narrow the review to make it pass.
- Use an iterative review-and-fix loop. Complete at least two full review passes.
  After each pass, validate every finding against the code, fix all validated
  findings, and review the resulting diff again. If the second pass finds any
  substantive issue, complete a third full pass after fixing it. Continue beyond
  the third pass when needed; never stop with a known validated finding.
- In every pass, look beyond correctness and tests. Challenge convoluted or
  verbose code, needless indirection, duplication, weak naming, hidden coupling,
  leaky boundaries, stack and repository antipatterns, and violations of the
  approved component system or architecture plans.
- Prefer deletion, reuse, simplification, and changes at the responsible shared
  boundary over ad hoc helpers or isolated spot fixes. Check whether an existing
  component, service, utility, contract, or platform feature already owns the
  behavior before accepting new code.
- Review each change against the planned package boundaries and division of
  responsibilities across future subpackages, including plans that do not yet
  have live implementations. Before Wave 1 begins, reject choices that create
  misplaced ownership, incompatible contracts, or migration debt for those
  planned boundaries.
- A later pass must reassess the whole relevant diff, including the fixes from
  earlier passes. It is not limited to confirming that earlier findings were
  edited. Local review supplements all required hosted review, CI, manual
  acceptance, security, and release gates; it never replaces or weakens them.

## Review-first CI execution

- Hosted reviewers are skipped by default for trusted same-repository pull
  requests: the waiver is intentional, tests proceed, and no review coverage is
  recorded. Owner-controlled labels are independent: `run_reviews` opts into
  review-first gating and wins over the now-redundant `skip_reviews`;
  `skip_tests` skips test jobs and cannot satisfy the merge/release gate.
  Complete tests and the local review rounds in "Thorough local review" remain
  mandatory for publication. PR1 has an explicit owner-authorized review waiver;
  its preserved review snapshot and later separate review-fixes workflow are
  documented in `docs/ci-pipeline-labels-and-deferred-review.md`.

- PR Gates has two tiers (owner decision, 2026-12-05). A push to a draft pull
  request, or to one without the `ci:merge-candidate` label, runs the
  intermediate tier: review scope, `test_js`, the selected Android jobs, Python,
  Components, JS Windows, and only the E2E that
  `tests/ci/performance-change-impact.json` or the PR body's focused areas
  select. Hosted reviews do not run there, and its Cloud Verification Gate
  always fails: an intermediate run is never merge evidence. A pull request that
  is opened ready for review or becomes ready for review, one labeled
  `ci:merge-candidate`, and every merged head on `main` run the merge-candidate
  tier, the complete pipeline; on `main`, the jobs that main-run reuse (below)
  takes from the merged pull request's own run count as that tier's. Add
  `ci:merge-candidate` when a pull request is ready to merge; the label stays,
  so later pushes keep that tier. Adding or removing any label other than
  `run_reviews`, `skip_tests` or a `ci:*` label neither restarts nor cancels a
  run.
- Main-run reuse (2026-12-22; amends the two-tier rule of 2026-12-05): a merged
  head on `main` whose exact tree already ran the merge-candidate tier on its
  own pull request, in this repository, within 7 days and with the same job
  selection, where that run's head already contained main's previous tip, reuses
  that run's jobs that succeeded in their latest attempt, and runs every other
  selected job again: each one that failed, was cancelled or was merged past,
  and each one the pull request skipped. A run whose jobs were re-run after they
  had succeeded is not reused; a re-run of failed jobs is, and the gate names
  the attempt. Results never carry across different trees, other events or
  dispatches. Jobs that keep main's shared caches current always run when the
  push changes those caches' inputs. The Cloud Verification Gate reads the named
  run again and lists in its summary every job it relies on. Any doubt,
  ambiguity or API error, or an unknown previous tip, runs the complete
  pipeline. The repository variable `CI_MAIN_REUSE=off` or a `CI-Full-Run: true`
  commit trailer forces it. Flake and timing statistics count only jobs that
  ran.
- Change classes (owner-approved map, 2026-12-05) prune both tiers. Docs-only,
  CI-only, Android-only and shared contract fixture changes skip the jobs that
  cannot observe them (see `docs/ci-pipeline-labels-and-deferred-review.md`),
  and any other mix keeps the full matrix. Cloud Verification Gate accepts a
  skipped test job only where the recorded class skips it.
- When `run_reviews` is set, classify review scope first in the authoritative
  merge-candidate pull-request pipeline and run PR Agent Review and Codex PR Review independently when applicable. Start test and E2E jobs only
  after every applicable reviewer succeeds. A failed, cancelled, missing, or
  unexpectedly skipped review holds tests; intentional skips are checked against
  the exact review scope and pull-request context. Collect all applicable review
  results, then the complete test failure inventory after reviews pass.
- If a hosted-review finding is validated against the code and requires another
  commit, preserve the review evidence and cancel that superseded run before
  expensive tests start. Verify its jobs have stopped, fix the finding, run
  focused local checks, and push to a new complete native pull-request pipeline.
  Review failures keep tests blocked while their cause is investigated. The
  replacement head still requires a successful full pipeline; a held or cancelled
  pipeline never records review coverage or authorizes merge or publication.
- Review only functional or E2E-relevant changes. Documentation-only changes
  skip hosted review. On a synchronize event with a valid successfully reviewed
  baseline, fewer than 250 changed functional lines uses incremental review;
  250 or more lines, a binary functional change, an unavailable baseline, or
  `ci:full-review` uses whole-PR review.
- Reproduce and verify failing cases locally, then push directly to the complete review-first CI pipeline. Use focused hosted tests only for unusually difficult failures or CI-specific infrastructure diagnosis; state the reason and return to full CI as soon as the focused failure is fixed. Keep native area tags and focused-selection tooling available. A focused result never authorizes merge or publication.
  The Heavy Regression Gates workflow in "Where the mandatory regression gates
  run" is the normal way to run those gates and is not this focused exception.
  If the focused exception is needed, follow the authenticated PR-head promotion procedure in the private E2E investigation workflow. Never use `workflow_dispatch` for hosted reviews or assume a `GITHUB_TOKEN` label write emits a new workflow event.
- Only a successful merge-candidate pipeline may record review coverage,
  authorize merge, or authorize publication. Focused verification never weakens or replaces an
  existing E2E acceptance contract.

## Post-Migration Wave 2+ feature workflow

Every Wave 2 or later product feature must move through this sequence:

1. Read the roadmap item, its complete companion plan, the current implementation,
   and any technical documents triggered by the feature.
2. Ask the owner to approve the permission and capability model, deployment modes,
   and client-support matrix before treating those choices as settled.
3. Produce a technical design. For visible UI work, capture the current UI and
   prepare mockups.
4. Obtain owner approval for the technical design and each exact visual artifact.
5. Record functional cases and the automated-test proposal, then add failing unit
   or integration tests for the approved behavior.
6. Implement one complete vertical slice on the existing UI stack. Moving to
   React is separate, not-yet-started work; a feature never migrates a screen to
   React as a side effect.
7. Run focused verification and give the owner an exact manual test script or
   build.
8. Wait for the owner's manual acceptance.
9. Add the approved functional E2E coverage. Add performance E2E coverage only
   when the feature's required performance assessment identifies measurable risk,
   then run the required regression, review, and publish flow.

Each feature plan must classify web, Tauri, Android, TV, and Apple support as
`required`, `optional`, or `unsupported`. Leave feature-specific permission and
capability choices open until stage 2. Each planned or implemented action must
be added to the private owner registry at `docs/permissions-and-capabilities.md`
when that repository is available; ask the owner to approve its capabilities,
scope, reusable role-preset membership, deployment modes, and client constraints
before technical design approval. Never infer access from an existing screen or
tier name. When the private owner
repository is available, every visible post-migration surface must also map to
`docs/ui-component-system.md`. Reuse approved components and tokens. If the
catalog is insufficient, obtain owner approval for a reusable extension before
implementation instead of hardcoding a page-local button, menu, select, table,
bar, navigation element, panel, dialog, notification pattern, or visual token.
An independently complete slice may merge and publish before its feature family is
finished, but broken flows and partially exposed user journeys must not merge.

The private repository is not accepting external pull requests at this time.
See `CONTRIBUTING.md` for the current contribution policy.
