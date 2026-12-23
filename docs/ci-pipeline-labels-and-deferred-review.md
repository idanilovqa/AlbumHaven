# Pipeline controls and deferred review

Paid API reviews are skipped by default for trusted same-repository pull requests; no label is needed. Full test selection is unchanged, Cloud Verification Gate accepts the intentional skip, and CI records the review waiver without recording a successfully reviewed-head baseline. The local review rounds in `AGENTS.md` "Thorough local review" remain required.

Trusted same-repository pull requests support these controls:

- `ci:merge-candidate`: run the merge-candidate tier (see "Pipeline tiers") on every event while the label stays.

- `run_reviews`: opt into the calculated full or incremental Codex and PR Agent review. When both review labels are present, `run_reviews` wins.
- `skip_reviews`: redundant with the default and kept for existing pull requests; skips Codex and PR Agent without making paid review calls. Full test selection is unchanged. CI retains explicit waiver evidence and does not record a successfully reviewed-head baseline.
- `skip_tests`: skip every test family. Review selection is unchanged. Cloud Verification Gate cannot succeed because a complete passing test pipeline is still required for merge and release.
- `test_build`: not a PR Gates control; the classifier ignores it, so review and test selection are unchanged, and adding or removing it neither restarts nor cancels a running pipeline. When the repository owner adds it, `android-test-build.yml` promotes the head of the same-repository pull request to the Android sandbox channel on each owner push without waiting for any test, until the label is removed (see `docs/android-release-signing.md`). A sandbox build is never merge, release or stable evidence.

The Android jobs (`test_android`, `test_android_instrumentation`) run in full mode only when the whole pull request, not just the incremental review range, changes `apps/android-shell/`, `packages/native/` or a fixture a Kotlin test shares with a server or JS test (`tests/fixtures/android-bridge/`, `listen-sessions-v1.json`, `playback-protocol-v1.json`, `playback-handover-yield-v1.json`, `playback-seek-table-v1.json`; Markdown excluded), the server owners the phone's real-server cases drive, the tests only these jobs run (`scripts/ci/android-update-e2e.py` and `tests/py/test_playback_decoder_conformance.py`), the release-bump file `version.py`, or a line of either Android job's definition in `pr-gates.yml`. `android-promote` accepts only a head whose run passed both Android jobs, so a release head always runs them; `android-promote.yml` itself is covered by its static tests, not by the Android jobs. Both jobs check out the pull request head commit, not its merge with the base, because `android-promote` builds exactly that commit. The browser side of the shared contract fixtures runs once, in the JavaScript job's complete Node suite. Their unsigned APKs are evidence only; `android-promote` builds and signs installable APKs (see `docs/android-release-signing.md`).

## Pipeline tiers

`scripts/ci/pipeline-change-class.cjs` `selectPipelineTier` decides the tier (owner decision, 2026-12-05):

- **Merge candidate**: a pull request opened ready for review or becoming ready for review, any non-draft pull-request event while the `ci:merge-candidate` label is set, every merge-queue group for `main` (a `merge_group` event; it has no hosted review and no labels, runs in a concurrency group of its own queue ref and is never cancelled by another run), and every push to `main` (the merged head; it has no hosted review and is never cancelled by a later merge). Heavy gates stay out of the queue: they run only by dispatch. It runs the complete selection of its change class, and only its Cloud Verification Gate can succeed.
- **Main-run reuse** (`scripts/ci/main-reuse.cjs`, AGENTS.md "Review-first CI execution"): a merge-candidate pull-request run uploads an empty artifact named `pipeline-selection-<digest>`, whose digest covers every scope output that decides what runs. On a push to `main`, the scope job looks for the newest completed `pull_request` run of this repository's PR Gates workflow from the last 7 days with the pushed commit's tree and that artifact, whose head already contains main's previous tip (`github.event.before`). An equal tree alone is not enough: after main gains and reverts a change, a merge can have the head's tree while the run tested merge(base, head) with the change in it. If `before` is missing or all zeros, nothing is reused. It then skips each job whose jobs all succeeded in their latest attempt, and cuts the functional and performance matrices to the legs that did not. A job that succeeded and ran again (a complete re-run) makes that run ambiguous, and main runs everything; so does any API or git error. When a push changes `package-lock.json`, the Android Gradle files, or the artwork-diversity derivative's inputs, the jobs that save those main-scoped caches run anyway. The library-image job always runs. The gate's "Verify main-run reuse" step reads the run again and writes `Relies on run <id> attempt <n> (<url>) for: <jobs>` to its summary. The validator accepts a skipped job only if that check named it, and takes the reused run's Python contract evidence. `CI_MAIN_REUSE=off` (a repository variable) or a `CI-Full-Run: true` trailer in the merge commit's message forces the complete run. The gate's check needs GitHub's API: if the API fails at that moment, the gate fails rather than running the skipped jobs. Re-running the gate job (`gh run rerun <run-id> --failed`) or merging with the trailer recovers.
- **Intermediate**: every other pull-request event, including every draft. It runs `test_js`, `test_components`, `test_node_windows`, `test_python` and the selected Android jobs, plus `e2e_performance_ci` limited to the targets `tests/ci/performance-change-impact.json` selects for the whole pull request, and `e2e_functional` limited to the areas a PR-body marker names (`<!-- album-haven-focused-e2e:{"areas":["problematic-files"]} -->`). Production parity, Phase 7, the phone suites and hosted reviews do not run. Its Cloud Verification Gate always fails, so an intermediate run is never merge, release or review-coverage evidence.

The change class below prunes both tiers.

## Change classes

`scripts/ci/pipeline-change-class.cjs` classifies the whole pull request (owner-approved map, 2026-12-05) and the classifier records the class as `change_class` and its jobs as `selected_jobs_json`. Documentation (`docs/**`, root Markdown) joins any class; every other changed path must belong to one class:

| Class | Paths | Test jobs |
| --- | --- | --- |
| `docs-only` | only documentation | none; the review scope and Cloud Verification Gate still run |
| `ci-only` | `.github/workflows/**`, `scripts/ci/**` | `test_js`, plus each job whose `pr-gates.yml` definition changed or whose commands, npm scripts or test suites load a changed file |
| `android-only` | `apps/android-shell/**`, `packages/native/**` | `test_js`, `test_android`, `test_android_instrumentation` |
| `shared-fixture` | `tests/fixtures/playback-*`, `listen-sessions-*`, `android-bridge/**` | `test_js`, `test_python`, `test_node_windows` and both Android jobs, plus `e2e_performance_ci` shards that `tests/ci/performance-change-impact.json` selects |
| `full` | anything else, a mix of classes, or no change | every test job; the Android jobs follow the rule above |

A CI-only change that reaches what selects the jobs (the classifier's own `require` graph, the `review_scope` job, or the workflow lines before its first job) runs the full matrix. Cloud Verification Gate accepts a skipped test job only when the recorded class allows that skip, requires each selected job to succeed, and rejects a selection the class does not allow. Source checks that read Android files from a web job run in `test_js`, so an Android-only change runs them (for example the `PlaybackNetwork.kt` check in `tests/js/runtime/playback-ownership-helpers.test.js`).

The phone suites (`playwright.mobile-layout.config.js` and `playwright.mobile-feedback.config.js`, run by `npm run test:e2e:mobile:layout` and `npm run test:e2e:mobile:feedback`) run in the `e2e_mobile` job on every merge-candidate pipeline that its change class does not prune. The job runs like the Phase 7 jobs: Windows, pinned Chrome and an isolated PostgreSQL database. Cloud Verification Gate requires it to succeed, so a phone failure blocks merge and release. Focused E2E runs skip it.

Every performance target in `tests/ci/performance-targets.json` is blocking, whether or not it is calibrated, and `validate-performance-matrix.cjs` rejects a nonblocking target. A hard-fail (a timing above its target plus grace) fails the target's process, which fails its `e2e_performance_ci` shard and therefore Cloud Verification Gate.

Every performance target in `tests/ci/performance-targets.json` is blocking, whether or not it is calibrated, and `validate-performance-matrix.cjs` rejects a nonblocking target. A hard-fail (a timing above its target plus grace) fails the target's process, which fails its `e2e_performance_ci` shard and therefore Cloud Verification Gate.

Start order: GitHub has no job priority, and the account runs 40 jobs at once. The short jobs (`test_js`, `test_components`, `test_node_windows`, `test_python`, `e2e_production_parity`, `e2e_mobile` and `ci_ownership`) need `start_wave_two`, a job that only waits 45 s. GitHub therefore creates them, and queues them behind the long jobs (functional, performance, Phase 7 and Android), about a minute later. `validate-foundation-gates.cjs` keeps that split. The Cloud Verification Gate requires `start_wave_two` to succeed whenever one of its jobs runs: if it fails or is cancelled, the gate fails under its name, and its skipped jobs never pass as skipped by the change class. Each functional job takes about 10.5 min at normal machine speed, so a 1.4x slower machine still finishes in under 15 min.

Ownership: `ci_ownership` lists the functional cases and the performance targets once per run and proves that the committed contracts own each exactly once (`validate-functional-shards.cjs --list`, `validate-performance-matrix.cjs --list`). No job waits for it. The Cloud Verification Gate requires it to succeed whenever functional or performance runs, so a missing, skipped, cancelled or failed check blocks the merge.

The `synthetic-production-library-*` shards restore a cached prepared synthetic library. It is cached across runs under the fixture release and manifest, the migration set and the preparation code (`load-fixture-profile.py`, `functional-golden-image.py` and `music_app/**`, whose projection code the preparation runs). On a cache hit each such shard restores it, re-applies the migrated database's grants, proves its rows against the dump's inventory and that it stores this runner's media root, and freezes it as its per-target images; a mismatch fails the shard. The stored track and cover paths are absolute, so the image job and these shards move the fetched fixture to one fixed folder, `album-haven-fixtures-production-calibration` under the runner's temp folder, before they build or restore it. The image has a second, raw level: the fixture as loaded, before any preparation. Loading runs only SQL, never `music_app` (three builds from two app commits and from no app at all gave identical data apart from load-time timestamps and transaction ids), so the raw image is cached under the fixture, the migrations and the loader alone, and an app change still finds it. On a prepared miss each shard restores the raw image, proves it the same way, and only prepares the library. A restore also refuses journal transaction ids this server has not reached. Without either image a shard loads the fixture as before. `e2e_performance_library_image` builds, dumps and saves the prepared image for later runs, and saves the raw image only after loading the fixture itself. No performance shard waits for that job; on a hit it only looks the key up. Cloud Verification Gate requires it to succeed whenever a production-calibration shard ran, and to be skipped otherwise.

The `gallery-artwork-diversity` shard derives 512 artwork variants from the released fixture with the pinned `album-haven-test-data` generator, which took about 4 min of its 7 min of setup. The derivative depends only on the generator commit, the base fixture, the variant count and edge, `prepare-artwork-diversity-fixture.ps1` and the Python packages (`requirements*.txt`), never on `music_app`, so it is cached under exactly those. On a hit the derive script copies it in instead of running the generator and still runs every check it runs on a fresh derivative: generator commit and cleanliness, base manifest, release, distinct pixel and 480-pixel hashes, dimensions, database seed, archive and logical tree. On a miss it fills the cache only after those checks pass, writing its `derivative.json` marker last, and the job saves only a cache with that marker. `validate-performance-matrix.cjs` keeps the key on the runner's pinned inputs. The database load (about 3 min) is not cached yet.

Forks cannot activate repository-owner controls. Adding or removing `run_reviews`, `skip_tests` or a `ci:*` label starts a new native pull-request run that cancels the running one; any other label event leaves the running pipeline alone, skips every job and reports an "Ignored label event" check instead of Cloud Verification Gate. Complete passing tests remain mandatory for merge and release regardless of review selection.

The owner authorized PR1 to merge and publish after all required tests pass, with `skip_reviews` retained and `skip_tests` absent. This is an explicit review waiver, not evidence of zero findings or complete review coverage. Existing test assertions, isolation requirements, retries and performance limits remain unchanged.

## Preserved review scope

Before applying the waiver, two remote branches were preserved:

- `codex/pr1-review-snapshot-2026-09-10`: `4167a9072d5ef013de2f2b193fb09ea77657e37a`.
- `codex/pr1-review-base-2026-09-10`: `e0845f83552e1b0043cf435dcb82d5b959e31a05`.

Keep both branches unchanged. The first contains the current implementation and eight verified repairs; the second retains its original comparison base. Comparing the snapshot to main after PR1 merges would hide the original changes, so future full reviews must compare the preserved base to the snapshot instead.

When the owner chooses to resume paid reviews, use a separate review-only PR from the snapshot to the preserved base, or supply the equivalent Git diff to the batch reviewer. Do not create or trigger that review until requested. Do not merge into the preserved base. Validate findings against current main, implement still-applicable fixes on a new branch from current main, and publish those fixes as a separate PR. Track resolved, obsolete and rejected findings against their source review. A clear later review describes that reviewed revision and scope; it cannot guarantee that future reviews will never identify another issue.

PR1's current test-only release work may make further test-driven repairs after the snapshot. Its release commit remains separately identifiable by the merge commit and release tag; the preserved snapshot must not move to include those changes.

## PR2 gallery release review waiver

On September 12, 2026, the owner authorized the gallery PR2 release to use
`skip_reviews`, with `skip_tests` absent. This waives hosted Codex and PR Agent
reviews for the gallery branch, including its release metadata and test-driven
repairs. It does not waive local review or any required test suite.

Merge and publication still require the complete passing CI pipeline. Preserve
existing assertions, fixture isolation, retries, and performance limits. Record
the waiver as waived review coverage; do not claim paid review coverage, a
successfully reviewed-head baseline, or zero findings from skipped reviewers.

The PR1 snapshot and comparison-base branches above remain unchanged. This PR2
waiver neither moves those snapshots nor starts the deferred paid-review work.
