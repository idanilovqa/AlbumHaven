const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { ARTWORK_DIVERSITY_CACHE_FILES, PERFORMANCE_PROFILES } = require('./resolve-ci-shard.cjs');
const { validatePerformanceChangeImpact } = require('./performance-change-impact.cjs');
const { quarantineProblems } = require('./performance-quarantine.cjs');
const { pipelineTriggerErrors } = require('./pipeline-change-class.cjs');
const sharedAppBatch = require('../performance-shared-app-batch.cjs');
const ciWaves = require('./ci-waves.cjs');
const { jobSource } = require('./workflow-source.cjs');

const EXPECTED_TARGET_COUNT = 37;
const EXPECTED_CASE_COUNT = 79;
const PERFORMANCE_ARTIFACT_SLOT_COUNT = 19;
const MATRIX_FIELDS = ['shard', 'fixtureProfile', 'fixtureMode', 'harness', 'basePort', 'targets'];
const CALIBRATION_POLICY = Object.freeze({
  evidenceMode: 'retained-cohorts',
  separateCampaignRequired: false,
  thresholdAuthority: 'central-performance-times-registry',
  localAndCiThresholds: 'environment-contracts',
  timingAuthority: 'tests/ci/performance-times.json',
  approvedCiOverrideCount: 5,
  fingerprintFields: [
    'runnerImage', 'chromeVersion', 'fixtureRelease',
    'fixtureSchemaVersion', 'postgresMajor', 'measurementContract',
  ],
  partitionBySourceRevision: true,
  minimumSamples: { median: 1, variance: 2, p90: 10, p95: 20 },
  exceptionsRequireOwnerApproval: true,
});
// One row per fixture profile: its preparation and every target it owns. The CI planner (scripts/ci/plan-ci.cjs)
// spreads a profile's targets over jobs from their measured times; ownership is checked here per profile.
const SHARD_DEFINITIONS = Object.freeze([
  { shard: 'synthetic-large-library', fixtureProfile: 'synthetic-large-library', fixtureMode: 'preloaded-release', harness: 'managed-app', basePort: '4173', targets: 'idle-memory,all-artists,app-open-all-artists,root-album-browse,paired-search-calibration,utility-rules,album-title-search,track-title-search,gallery-source-switch' },
  { shard: 'synthetic-production-library', fixtureProfile: 'synthetic-large-library', fixtureMode: 'preloaded-release', harness: 'managed-app', basePort: '4373', targets: 'selected-artist,edit-tags-post-edit,cover-lookup,search-browse,search-all-artists,artist-family,artist-tree-scroll-navigation,notification-history,series-tree-navigation,edit-tags-split-merge,edit-tags-api-consecutive,cold-start,loose-tracks-open,search-during-scan,presses-during-scan-worker' },
  { shard: 'utility-problematic-files', fixtureProfile: 'utility-problematic-files', fixtureMode: 'preloaded-release', harness: 'managed-app', basePort: '4253', targets: 'utility-problematic-files,problematic-files-focused,edits-queue-long-albums' },
  { shard: 'playback-media', fixtureProfile: 'playback-media', fixtureMode: 'generated-isolated', harness: 'managed-app', basePort: '4213', targets: 'playback-start,gapless-playback' },
  { shard: 'scan-library', fixtureProfile: 'scan-library', fixtureMode: 'generated-isolated', harness: 'scan', basePort: '4293', targets: 'scan-cold,scan-cached,scan-add-album,scan-metadata,scan-page,scan-health,scan-error' },
  { shard: 'gallery-artwork-diversity', fixtureProfile: 'synthetic-large-library', fixtureMode: 'preloaded-derived', harness: 'managed-app', basePort: '4333', targets: 'gallery-artwork-diversity' },
]);
const FIXTURE_DOWNLOAD_PROFILES = Object.freeze({
  'synthetic-large-library': 'synthetic-large-library',
  'synthetic-production-library': 'synthetic-large-library',
  'utility-problematic-files': 'utility-problematic-files',
  'playback-media': 'synthetic-large-library',
  'scan-library': 'synthetic-large-library',
  'gallery-artwork-diversity': 'synthetic-large-library',
});

function normalizeTestPath(value) {
  return String(value || '').replaceAll('\\', '/').replace(/^\.\//, '');
}

function caseKey(value) {
  return [value.config, value.project, path.posix.basename(normalizeTestPath(value.test)), value.case]
    .map((part) => String(part || '').trim()).join('\0');
}

// The job as GitHub runs it: its anchors and its copy's aliases expanded (workflow-source.cjs), CRLF read as LF.
function performanceJobSource(workflow) {
  const job = jobSource(workflow, 'e2e_performance_ci');
  if (!job) throw new Error('pr-gates.yml must contain a bounded e2e_performance_ci job');
  return job;
}

function parseStaticPerformanceMatrixRaw(workflow) {
  const job = performanceJobSource(workflow);
  // The performance job and its copy (tests/ci/ci-waves.json) each run their own list of the plan's shards, and the
  // lists are made from the classified checked-in shard names this run still runs (plan-ci.cjs wave-lists).
  for (const definition of ciWaves.definitionsOf('e2e_performance_ci')) {
    if (!jobSource(workflow, definition).includes(`\n${ciWaves.matrixLine(definition, 'shard')}\n`)) {
      throw new Error(`performance matrix of ${definition} must use its list of the classified checked-in shard names`);
    }
  }
  if (!/--performance-run "\$PERFORMANCE_RUN_JSON"/.test(jobSource(workflow, 'review_scope'))
    || !/PERFORMANCE_RUN_JSON: \$\{\{ steps\.reuse\.outputs\.performance_shards_run_json \|\| steps\.plan\.outputs\.performance_shards_json \|\| '\[\]' \}\}/.test(jobSource(workflow, 'review_scope'))) {
    throw new Error('performance matrix lists must be made from the classified checked-in shard names this run runs');
  }
  if (!/resolve-ci-shard\.cjs performance \$\{\{\s*matrix\.shard\s*\}\}/.test(job)) {
    throw new Error('performance matrix must resolve each selected shard through the checked-in registry');
  }
  return Object.entries(PERFORMANCE_PROFILES).map(([shard, config]) => {
    const row = {
      shard,
      fixtureProfile: config.fixtureProfile,
      fixtureDownloadProfile: config.fixtureDownloadProfile,
      fixtureMode: config.fixtureMode,
      harness: config.harness,
      basePort: String(config.basePort),
      targets: config.targets.join(','),
    };
    for (let slot = 1; slot <= PERFORMANCE_ARTIFACT_SLOT_COUNT; slot += 1) row[`target${slot}`] = config.targets[slot - 1] || 'none';
    return row;
  });
}

function parseStaticPerformanceMatrix(workflow) {
  return parseStaticPerformanceMatrixRaw(workflow).map((row) => Object.fromEntries(
    MATRIX_FIELDS.map((field) => [field, row[field]]),
  ));
}

function expectedRows() {
  return SHARD_DEFINITIONS.map((row) => ({ ...row }));
}

function namedWorkflowStep(job, name) {
  const escapedName = String(name).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return job.match(new RegExp(`\\n\\s{6}- name:\\s*${escapedName}\\r?\\n([\\s\\S]*?)(?=\\n\\s{6}- name:|$)`))?.[0] || '';
}

// The cached synthetic-library image (P9-CI-047, owner questions 47 and 59): cached under the fixture release and
// manifest, the migration set and the preparation code, which includes music_app (the preparation runs the app's
// projection code). Only the production-calibration shards restore it, straight from the cache on a hit; on a miss
// they build their own library. Its own job only saves it on a miss, and no shard waits for that job.
const LIBRARY_IMAGE_JOB = 'e2e_performance_library_image';
const LIBRARY_IMAGE_SHARD_PREFIX = 'synthetic-production-library-';
// Both levels' keys name the server's major, so an image one major dumped is never restored into another.
const POSTGRES_MAJOR = require('../../.github/actions/windows-postgres/binaries.json').version.split('.')[0];
const LIBRARY_IMAGE_KEY_INPUTS = Object.freeze([
  "hashFiles('album-haven-app/migrations/postgres/**')",
  "hashFiles('album-haven-app/scripts/ci/load-fixture-profile.py', 'album-haven-app/scripts/ci/functional-golden-image.py', 'album-haven-app/music_app/**')",
]);

// The raw level (the fixture as loaded, functional-golden-image.py LIBRARY_IMAGE_KINDS): loading runs only SQL, so
// its key names every input of the load and the dump format and never the app code, and an app change still finds it.
const RAW_LIBRARY_IMAGE_KEY_INPUTS = Object.freeze([
  "hashFiles('album-haven-app/migrations/postgres/**')",
  "hashFiles('album-haven-app/scripts/ci/load-fixture-profile.py', 'album-haven-app/scripts/ci/functional-golden-image.py', "
    + "'album-haven-app/scripts/ci/functional_write_guard.py', 'album-haven-app/tests/e2e/support/localPostgresGuard.py', "
    + "'album-haven-app/tests/e2e/support/preloadedFixturePaths.py', 'album-haven-app/scripts/ci/bootstrap-windows-postgres.ps1', "
    + "'album-haven-app/scripts/postgres/**')",
]);

function validateRawLibraryImage(job, performanceJob, release, manifest) {
  const errors = [];
  const restore = namedWorkflowStep(job, 'Restore the cached raw library image');
  const key = restore.match(/\n\s+key:\s*(.+)/)?.[1] || '';
  if (!/uses:\s*actions\/cache\/restore@v4/.test(restore) || /lookup-only/.test(restore)
    || !/\n\s+id:\s*raw_library_image_cache\s/.test(restore)
    || !/if:\s*\$\{\{\s*steps\.library_image_cache\.outputs\.cache-hit != 'true'\s*\}\}/.test(restore)
    || !key.startsWith(`performance-library-raw-image-postgres-${POSTGRES_MAJOR}-`) || !release || !manifest
    || !key.includes(release) || !key.includes(manifest) || /music_app/.test(key)
    || !RAW_LIBRARY_IMAGE_KEY_INPUTS.every((input) => key.includes(input))
    || (key.match(/\$\{\{/g) || []).length !== RAW_LIBRARY_IMAGE_KEY_INPUTS.length) {
    errors.push('the image job must restore the raw library image on a prepared miss, under the PostgreSQL major, the fixture release and manifest, the migrations and the loader, never the app code');
  }
  const build = namedWorkflowStep(job, 'Build and dump the library image');
  if (!/if \("\$\{\{ steps\.raw_library_image_cache\.outputs\.cache-hit \}\}" -eq "true"\) \{\s*\n\s*@\{ RawLibraryImage = [^\n]*\n\s*\} else \{\s*\n\s*@\{ RawLibraryImageExport = /.test(build)
    || !/\n\s+@rawImage\s*\n/.test(build)) {
    errors.push('the image job must prepare from the raw image on a hit and export it after its own load on a miss');
  }
  const save = namedWorkflowStep(job, 'Save the raw library image to the cache');
  if (!/if:\s*\$\{\{\s*steps\.library_image_cache\.outputs\.cache-hit != 'true' && steps\.raw_library_image_cache\.outputs\.cache-hit != 'true'\s*\}\}/.test(save)
    || !/key:\s*\$\{\{\s*steps\.raw_library_image_cache\.outputs\.cache-primary-key\s*\}\}/.test(save)) {
    errors.push('the raw library image is saved only after the image job loaded the fixture, under the key it was restored with');
  }
  const shardRestore = namedWorkflowStep(performanceJob, 'Restore the cached raw library image');
  if (!/uses:\s*actions\/cache\/restore@v4/.test(shardRestore) || /lookup-only/.test(shardRestore)
    || !/\n\s+id:\s*raw_library_image_cache\s/.test(shardRestore)
    || !/if:\s*\$\{\{\s*startsWith\(matrix\.shard,\s*'synthetic-production-library-'\) && steps\.library_image_cache\.outputs\.cache-hit != 'true'\s*\}\}/.test(shardRestore)
    || (shardRestore.match(/\n\s+key:\s*(.+)/)?.[1] || '') !== key
    || !/\} elseif \("\$\{\{ steps\.raw_library_image_cache\.outputs\.cache-hit \}\}" -eq "true"\) \{\s*\n\s*\$runnerArguments \+= @\{ RawLibraryImage = /.test(performanceJob)) {
    errors.push('production-calibration shards must restore the raw library image under the image job\'s raw key only on a prepared miss, and only a raw hit may pass -RawLibraryImage');
  }
  return errors;
}

function workflowJob(workflow, name) {
  const start = workflow.indexOf(`\n  ${name}:`);
  if (start === -1) return '';
  const next = workflow.slice(start + 1).search(/\n {2}[a-z0-9_]+:\s*\n/);
  return next === -1 ? workflow.slice(start) : workflow.slice(start, start + 1 + next);
}

// gallery-artwork-diversity's derivative (P9-CI-056) is cached on the generator's inputs: the runner's pinned
// generator commit, base fixture, variant count and edge, the derive script and the Python packages, never the app.
const ARTWORK_DIVERSITY_KEY_INPUTS = Object.freeze([
  `hashFiles(${ARTWORK_DIVERSITY_CACHE_FILES.map((file) => `'album-haven-app/${file}'`).join(', ')})`,
]);

function validateArtworkDiversityDerivative(performanceJob) {
  const errors = [];
  const pinned = (name) => performanceJob.match(new RegExp(`\\n\\s+${name} = "?([^"\\r\\n]+)"?\\r?\\n`))?.[1] || '';
  const inputs = ['ExpectedFixtureRelease', 'BaseManifestSha256', 'GeneratorCommit', 'VariantCount', 'SourceMaxEdge'].map(pinned);
  const restore = namedWorkflowStep(performanceJob, 'Restore the cached artwork-diversity derivative');
  const key = restore.match(/\n\s+key:\s*(.+)/)?.[1] || '';
  if (!/uses:\s*actions\/cache\/restore@v4/.test(restore) || /lookup-only/.test(restore)
    || !/\n\s+id:\s*artwork_diversity_cache\s/.test(restore)
    || !/if:\s*\$\{\{\s*steps\.shard\.outputs\.fixture_mode == 'preloaded-derived'\s*\}\}/.test(restore)
    || !/\n\s+path:\s*artwork-diversity-derivative\s/.test(restore)
    || !key.startsWith('performance-artwork-diversity-derivative-') || inputs.some((input) => !input || !key.includes(input))
    || /music_app/.test(key) || !ARTWORK_DIVERSITY_KEY_INPUTS.every((input) => key.includes(input))
    || (key.match(/\$\{\{/g) || []).length !== ARTWORK_DIVERSITY_KEY_INPUTS.length) {
    errors.push("gallery-artwork-diversity must restore its derivative under the runner's pinned generator inputs, the derive script and the Python packages, never the app code");
  }
  if (!/\n\s+ArtworkDiversityCache = Join-Path "\$\{\{ github\.workspace \}\}" "artwork-diversity-derivative"\r?\n/.test(performanceJob)) {
    errors.push('gallery-artwork-diversity must hand the restored derivative folder to the runner as -ArtworkDiversityCache');
  }
  const save = namedWorkflowStep(performanceJob, 'Save the artwork-diversity derivative to the cache');
  if (!/uses:\s*actions\/cache\/save@v4/.test(save)
    || !save.includes("steps.artwork_diversity_cache.outputs.cache-hit != 'true'")
    || !save.includes("hashFiles('artwork-diversity-derivative/derivative.json') != ''")
    || !/\n\s+path:\s*artwork-diversity-derivative\s/.test(save)
    || !/key:\s*\$\{\{\s*steps\.artwork_diversity_cache\.outputs\.cache-primary-key\s*\}\}/.test(save)) {
    errors.push('the artwork-diversity derivative is saved only after a miss, once its checked marker exists, under the key it was restored with');
  }
  // A pull request cannot read another pull request's cache, so a copy saved off main serves one branch and takes
  // its size from the repository's 10 GB; the derivative is 834 MB.
  if (!/if:\s*\$\{\{\s*always\(\) && github\.ref == 'refs\/heads\/main' && /.test(save)) {
    errors.push('a cache over 500 MB is saved by main only: the artwork-diversity derivative is restored on every ref and saved on refs/heads/main');
  }
  return errors;
}

function validateLibraryImage(workflow, performanceJob) {
  const errors = [];
  // The planner numbers this profile's jobs <profile>-<n>, which the workflow recognises by prefix.
  for (const [shard, config] of Object.entries(PERFORMANCE_PROFILES)) {
    if ((config.libraryImage === true) !== `${shard}-`.startsWith(LIBRARY_IMAGE_SHARD_PREFIX)) {
      errors.push(`performance profile ${shard} must restore the library image exactly when its jobs are ${LIBRARY_IMAGE_SHARD_PREFIX}* shards`);
    }
    if (config.libraryImage && (config.fixtureMode !== 'preloaded-release' || config.fixtureProfile !== 'synthetic-large-library')) {
      errors.push(`performance shard ${shard} may restore the library image only for the released synthetic library`);
    }
  }
  const job = workflowJob(workflow, LIBRARY_IMAGE_JOB);
  if (!job) return [...errors, `pr-gates.yml must define the ${LIBRARY_IMAGE_JOB} job`];
  const fetch = namedWorkflowStep(performanceJob, 'Fetch immutable performance fixture');
  const release = fetch.match(/startsWith\(matrix\.shard,\s*'synthetic-production-library-'\)\s*&&\s*'(fixtures-[^']+)'/)?.[1];
  const manifest = fetch.match(/-ManifestSha256\s+\$\{\{\s*startsWith\(matrix\.shard,\s*'synthetic-production-library-'\)\s*&&\s*'([0-9A-F]{64})'/)?.[1];
  const restore = namedWorkflowStep(job, 'Restore the cached library image');
  const key = restore.match(/\n\s+key:\s*(.+)/)?.[1] || '';
  // The image job only checks for the key: the shards restore it themselves.
  if (!/\n\s+lookup-only:\s*true\s/.test(restore)) errors.push('the library image job must only look up the cached image (lookup-only: true)');
  if (!/uses:\s*actions\/cache\/restore@v4/.test(restore) || !release || !manifest
    || !key.startsWith(`performance-library-image-postgres-${POSTGRES_MAJOR}-`)
    || !key.includes(release) || !key.includes(manifest) || !LIBRARY_IMAGE_KEY_INPUTS.every((input) => key.includes(input))
    || (key.match(/\$\{\{/g) || []).length !== LIBRARY_IMAGE_KEY_INPUTS.length) {
    errors.push('the library image cache key must be the PostgreSQL major, the shards\' fixture release and manifest, the migration set and the preparation code');
  }
  const miss = /if:\s*\$\{\{\s*steps\.library_image_cache\.outputs\.cache-hit != 'true'\s*\}\}/;
  for (const name of ['Fetch immutable performance fixture', 'Build and dump the library image', 'Save the library image to the cache']) {
    if (!miss.test(namedWorkflowStep(job, name))) errors.push(`library image step "${name}" must run only on a cache miss`);
  }
  if (!/-LibraryImageExport\s/.test(namedWorkflowStep(job, 'Build and dump the library image'))
    || !/-FixtureProfile synthetic-large-library/.test(job) || !new RegExp(`-Release ${release?.replace(/\./g, '\\.')}\\s`).test(job)) {
    errors.push('the library image job must build the released synthetic library through run-performance-shard.ps1 -LibraryImageExport');
  }
  if (!/key:\s*\$\{\{\s*steps\.library_image_cache\.outputs\.cache-primary-key\s*\}\}/.test(namedWorkflowStep(job, 'Save the library image to the cache'))) {
    errors.push('the library image cache must be saved under the key it was restored with');
  }
  if (/upload-artifact|download-artifact/.test(job) || /name:\s*performance-library-image\s/.test(performanceJob)) {
    errors.push('the library image travels only through the Actions cache, never as a run artifact');
  }
  if (!/if:\s*\$\{\{[^\n]*contains\(needs\.review_scope\.outputs\.performance_shards_json,\s*'"synthetic-production-library-'\)/.test(job)) {
    errors.push('the library image job must run exactly when a production-calibration shard is selected');
  }
  // The image stores absolute media paths: the fixture sits at one fixed path in the image job and in every shard
  // that restores or builds it, or every app start from a restored image rewrites every stored path.
  const pinned = (source, condition) => {
    const step = namedWorkflowStep(source, 'Place the production-calibration fixture at its fixed path');
    return step.includes("Join-Path \"${{ runner.temp }}\" 'album-haven-fixtures-production-calibration'")
      && step.includes(condition) && source.indexOf(step) > source.indexOf('- name: Fetch immutable performance fixture');
  };
  if (!pinned(job, "if: ${{ steps.library_image_cache.outputs.cache-hit != 'true' }}")
    || !pinned(performanceJob, "if: ${{ startsWith(matrix.shard, 'synthetic-production-library-') }}")) {
    errors.push('the image job and the production-calibration shards must place the fixture at its fixed path after the fetch');
  }
  // No performance shard waits for the image job: a miss there must not delay any shard.
  if (new RegExp(`\\n {6}- ${LIBRARY_IMAGE_JOB}\\r?\\n`).test(performanceJob)) {
    errors.push(`e2e_performance_ci must not wait for ${LIBRARY_IMAGE_JOB}`);
  }
  const shardRestore = namedWorkflowStep(performanceJob, 'Restore the cached library image');
  if (!/uses:\s*actions\/cache\/restore@v4/.test(shardRestore) || /lookup-only/.test(shardRestore)
    || !/\n\s+id:\s*library_image_cache\s/.test(shardRestore)
    || !/if:\s*\$\{\{\s*startsWith\(matrix\.shard,\s*'synthetic-production-library-'\)\s*\}\}/.test(shardRestore)
    || (shardRestore.match(/\n\s+key:\s*(.+)/)?.[1] || '') !== key
    || !/if \("\$\{\{ steps\.library_image_cache\.outputs\.cache-hit \}\}" -eq "true"\) \{\s*\n\s*\$runnerArguments \+= @\{ LibraryImage = /.test(performanceJob)) {
    errors.push('production-calibration shards must restore the cached library image under the image job\'s key, and only a hit may pass -LibraryImage');
  }
  errors.push(...validateRawLibraryImage(job, performanceJob, release, manifest));
  return errors;
}

function validateRegistry(errors, contract, runnerModule, testDataMatrix) {
  if (contract?.schemaVersion !== 1) errors.push('performance target schemaVersion must be 1');
  if (contract?.approvalGate?.gate !== 7 || contract?.approvalGate?.status !== 'approved') {
    errors.push('performance target Gate 7 must be approved');
  }
  if (JSON.stringify(contract?.calibrationPolicy) !== JSON.stringify(CALIBRATION_POLICY)) {
    errors.push('performance calibration must use retained cohorts and the central explicit local/CI environment contracts');
  }
  const targets = Array.isArray(contract?.targets) ? contract.targets : [];
  const cases = targets.flatMap((target) => target.cases || []);
  if (targets.length !== EXPECTED_TARGET_COUNT) errors.push(`performance registry must contain ${EXPECTED_TARGET_COUNT} targets`);
  if (cases.length !== EXPECTED_CASE_COUNT) errors.push(`performance registry must contain ${EXPECTED_CASE_COUNT} cases`);
  const names = targets.map((target) => target.name);
  if (new Set(names).size !== names.length) errors.push('duplicate performance target registration');
  for (const target of targets) {
    if (target.workers !== 1) errors.push(`performance target ${target.name} must use one worker`);
    if (!target.defaultMember) errors.push(`performance target ${target.name} must be a default member`);
    const runnerScale = runnerModule?.PERFORMANCE_TARGETS?.[target.name]?.env?.ALBUM_HAVEN_SYNTHETIC_SCALE_PRESET;
    if (target.fixtureScale !== runnerScale) {
      errors.push(`performance target ${target.name} fixtureScale disagrees with its runner scale preset`);
    }
    // Owner-approved (2026-11-29): every performance target blocks the pipeline on a hard-fail.
    if (target.blocking !== true) errors.push(`performance target ${target.name} must be blocking`);
  }
  const runnerTargets = runnerModule?.PERFORMANCE_TARGETS || {}; if (JSON.stringify(Object.keys(runnerTargets).filter((name) => names.includes(name))) !== JSON.stringify(names)) errors.push('performance runner registry disagrees with reviewed target contract'); const defaultNames = runnerModule?._private?.listDefaultPerformanceTargets?.().map((target) => target.aliasNames?.[0] || target.specPath) || []; if (JSON.stringify(defaultNames.filter((name) => names.includes(name))) !== JSON.stringify(names)) errors.push('performance runner default group disagrees with reviewed target contract'); const ownedKeys = cases.map(caseKey);
  for (const entry of cases) {
    if (entry.quarantine !== undefined) {
      for (const problem of quarantineProblems(entry.quarantine)) errors.push(`performance case ${caseKey(entry)} ${problem}`);
    }
  }
  if (new Set(ownedKeys).size !== ownedKeys.length) errors.push('duplicate performance case ownership');
  const matrixKeys = new Set((testDataMatrix || []).map(caseKey));
  for (const key of ownedKeys) if (!matrixKeys.has(key)) errors.push(`performance case is missing from the test-data matrix: ${key}`);
}

function validateShardRows(errors, rawRows, contract) {
  const rows = rawRows.map((row) => Object.fromEntries(MATRIX_FIELDS.map((field) => [field, row[field]])));
  if (rows.length !== SHARD_DEFINITIONS.length) errors.push(`performance matrix must contain exactly ${SHARD_DEFINITIONS.length} profile runners`);
  if (JSON.stringify(rows) !== JSON.stringify(expectedRows())) errors.push('performance shard rows disagree with the reviewed compatible allocation');
  const targetsByName = new Map((contract.targets || []).map((target) => [target.name, target]));
  const owned = [];
  for (const row of rawRows) {
    if (row.fixtureDownloadProfile !== FIXTURE_DOWNLOAD_PROFILES[row.shard]) {
      errors.push(`performance shard ${row.shard} has the wrong immutable fixture download profile`);
    }
    const names = String(row.targets || '').split(',').filter(Boolean);
    owned.push(...names);
    for (const [index, name] of names.entries()) {
      if (row[`target${index + 1}`] !== name) errors.push(`performance shard ${row.shard} artifact slots disagree with targets`);
      const target = targetsByName.get(name);
      if (!target) continue;
      const compatibleHarness = row.harness === 'managed-app'
        ? ['isolated', 'synthetic'].includes(target.runnerClass)
        : target.runnerClass === row.harness;
      if (target.fixtureProfile !== row.fixtureProfile || target.fixtureMode !== row.fixtureMode || !compatibleHarness) {
        errors.push(`performance shard ${row.shard} contains incompatible fixture or harness target ${name}`);
      }
      const expectedScale = `${row.shard}-`.startsWith(LIBRARY_IMAGE_SHARD_PREFIX) ? 'production-calibration' : undefined;
      if (target.fixtureScale !== expectedScale) {
        errors.push(`performance shard ${row.shard} contains target ${name} for the wrong library size`);
      }
    }
    for (let slot = names.length + 1; slot <= PERFORMANCE_ARTIFACT_SLOT_COUNT; slot += 1) {
      if (row[`target${slot}`] !== 'none') errors.push(`performance shard ${row.shard} must fill unused artifact slots with none`);
    }
  }
  const registered = (contract.targets || []).map((target) => target.name);
  if (owned.length !== registered.length || new Set(owned).size !== registered.length
    || registered.some((name) => !owned.includes(name))) {
    errors.push(`all ${EXPECTED_TARGET_COUNT} performance targets must be owned exactly once across ${SHARD_DEFINITIONS.length} profile runners`);
  }
}

function validateWorkflowContract(workflow, contract, runnerModule, testDataMatrix) {
  const errors = [];
  let rawRows;
  let job;
  try {
    rawRows = parseStaticPerformanceMatrixRaw(workflow);
    job = performanceJobSource(workflow);
  } catch (error) {
    return [error.message];
  }
  validateRegistry(errors, contract, runnerModule, testDataMatrix);
  validateShardRows(errors, rawRows, contract);

  const patterns = [
    [/name:\s*["']E2E Performance: \$\{\{\s*matrix\.shard\s*\}\}["']/, 'visible shard job name'],
    [/runs-on:\s*windows-2025/, 'Windows 2025 runner'],
    [/fail-fast:\s*false/, 'fail-fast false'],
    [/github\.event\.pull_request\.head\.repo\.full_name\s*==\s*github\.repository/, 'same-repository guard'],
    [/run-performance-shard\.ps1/, 'sequential shard runner'],
    [/Targets\s*=\s*["']\$\{\{\s*steps\.shard\.outputs\.targets\s*\}\}["']/, 'resolved shard targets'],
    [/BasePort\s*=\s*["']\$\{\{\s*steps\.shard\.outputs\.base_port\s*\}\}["']/, 'target-owned port base'],
    [/Browser\s*=\s*["']chrome["']/, 'Chrome selection'],
  ];
  for (const [pattern, label] of patterns) if (!pattern.test(job)) errors.push(`performance workflow is missing ${label}`);
  if (/continue-on-error:/.test(job)) errors.push('performance process failures must not be hidden');
  // Every performance job takes a runner at once, however many the plan has (owner, 2026-12-08).
  if (/max-parallel:/.test(job)) errors.push('performance jobs must not be throttled by max-parallel');
  const trustedCheckout = namedWorkflowStep(job, 'Checkout trusted fixture downloader');
  const fixtureFetch = namedWorkflowStep(job, 'Fetch immutable performance fixture');
  if (/\n\s+if:/.test(trustedCheckout) || /\n\s+if:/.test(fixtureFetch)) errors.push('trusted fixture seed must be fetched for every performance shard');
  if (!/TRUSTED_BASE_SHA:\s*\$\{\{\s*github\.event\.pull_request\.base\.sha \|\| github\.event\.merge_group\.base_sha \|\| github\.event\.before\s*\}\}/.test(trustedCheckout)
    || !/TRUSTED_ROOT:\s*\$\{\{\s*github\.workspace\s*\}\}\\album-haven-trusted-ci\s/.test(trustedCheckout)
    || /secrets\./.test(trustedCheckout)) errors.push('performance shards must use a trusted base checkout');
  if (!/-Profile\s+\$\{\{\s*startsWith\(matrix\.shard,\s*'utility-problematic-files'\)\s*&&\s*'utility-problematic-files'\s*\|\|\s*'synthetic-large-library'\s*\}\}/.test(fixtureFetch)) errors.push('performance fixture fetch must use the static reviewed download-profile mapping');
  if (!/-Release\s+\$\{\{\s*startsWith\(matrix\.shard,\s*'synthetic-production-library-'\)\s*&&\s*'fixtures-v1\.0\.30-production-calibration'\s*\|\|\s*'fixtures-v1\.0\.30'\s*\}\}/.test(fixtureFetch)
    || !/-ManifestSha256\s+\$\{\{\s*startsWith\(matrix\.shard,\s*'synthetic-production-library-'\)\s*&&\s*'[0-9A-F]{64}'\s*\|\|\s*'[0-9A-F]{64}'\s*\}\}/.test(fixtureFetch)) {
    errors.push('performance fixture fetch must pin the reviewed release for each shard library size');
  }
  if (!/generated-isolated[\s\S]*ALBUM_HAVEN_APPROVED_COVER_ROOT[\s\S]*ALBUM_HAVEN_FIXTURE_ROOT[\s\S]*ALBUM_HAVEN_MEDIA_ROOT/.test(job)) errors.push('generated shards must isolate a verified released cover seed from runtime fixture roots');
  if (job.indexOf('Fetch immutable performance fixture') > job.indexOf('Install Node dependencies')
    || job.indexOf('Fetch immutable performance fixture') > job.indexOf('Resolve performance shard configuration')
    || job.indexOf('Fetch immutable performance fixture') > job.indexOf('Run sequential isolated performance shard')) {
    errors.push('secret-bearing fixture fetch must precede pull-request executable code');
  }
  for (let slot = 1; slot <= 12; slot += 1) {
    const expression = `\\$\\{\\{\\s*steps\\.shard\\.outputs\\.target${slot}\\s*\\}\\}`;
    const resultPattern = new RegExp(`name:\\s*performance-result-${expression}-\\$\\{\\{\\s*github\\.run_attempt\\s*\\}\\}`);
    const diagnosticsPattern = new RegExp(`name:\\s*performance-diagnostics-${expression}-\\$\\{\\{\\s*github\\.run_attempt\\s*\\}\\}`);
    const foundationPattern = new RegExp(`name:\\s*foundation-versions-performance-${expression}-\\$\\{\\{\\s*github\\.run_attempt\\s*\\}\\}`);
    if (!resultPattern.test(job)) errors.push(`performance result artifact slot ${slot} is missing`);
    if (!diagnosticsPattern.test(job)) errors.push(`performance diagnostics artifact slot ${slot} is missing`);
    if (!foundationPattern.test(job)) errors.push(`performance foundation artifact slot ${slot} is missing`);
  }
  errors.push(...validateLibraryImage(workflow, job));
  errors.push(...validateArtworkDiversityDerivative(job));
  errors.push(...pipelineTriggerErrors(workflow));
  return errors;
}

function parseListOutput(output, config) {
  const cases = [];
  for (const line of String(output || '').split(/\r?\n/)) {
    const match = line.match(/^\s*\[([^\]]+)\]\s+›\s+(.+?):\d+:\d+\s+›\s+(.+?)\s*$/);
    if (match) cases.push({ config, project: match[1].trim(), test: match[2].trim(), case: match[3].trim() });
  }
  return cases;
}

// `playwright test --list` for one config, optionally narrowed to spec paths and a grep.
function listPlaywrightCases(repoRoot, spawnSyncFn, config, selection = []) {
  const cliPath = path.join(repoRoot, 'node_modules', '@playwright', 'test', 'cli.js');
  const result = spawnSyncFn(process.execPath, [cliPath, 'test', '--list', '--reporter=line', `--config=${config}`, ...selection], {
    cwd: repoRoot,
    env: { ...process.env, ALBUM_HAVEN_PLAYWRIGHT_INVENTORY_DISCOVERY: '1', PLAYWRIGHT_MANAGED_APP: '1' },
    encoding: 'utf8',
    stdio: 'pipe',
    windowsHide: true,
  });
  if (result.error || result.signal || result.status !== 0) {
    const detail = String(result.stderr || result.stdout || result.error?.message || '').trim();
    throw new Error(`Playwright performance discovery failed for ${[config, ...selection].join(' ')}${detail ? `: ${detail}` : ''}`);
  }
  return parseListOutput(result.stdout, config);
}

function discoverPerformanceCases(contract, options = {}) {
  const repoRoot = path.resolve(options.repoRoot || path.join(__dirname, '..', '..'));
  const configs = [...new Set((contract.targets || []).flatMap((target) => (target.cases || []).map((ownedCase) => ownedCase.config)))];
  return configs.flatMap((config) => listPlaywrightCases(repoRoot, options.spawnSyncFn || spawnSync, config));
}

function validateDiscoveredCases(contract, discoveredCases) {
  const isRunnerOnlyCalibration = (entry) => String(entry?.test || entry?.case || '').includes('searchPreviewPairedCalibration.spec.js');
  const ownedKeys = (contract.targets || []).flatMap((target) => target.cases || []).filter((entry) => !isRunnerOnlyCalibration(entry)).map(caseKey);
  const discoveredKeys = (discoveredCases || []).filter((entry) => !isRunnerOnlyCalibration(entry)).map(caseKey);
  const errors = [];
  if (new Set(discoveredKeys).size !== discoveredKeys.length) errors.push('duplicate performance discovery');
  const ownedSet = new Set(ownedKeys);
  const discoveredSet = new Set(discoveredKeys);
  for (const key of discoveredSet) if (!ownedSet.has(key)) errors.push(`unowned discovered performance case: ${key}`);
  for (const key of ownedSet) if (!discoveredSet.has(key)) errors.push(`undiscovered owned performance case: ${key}`);
  return errors;
}

// A shared-app batch must run exactly its members' own cases, in the order they run one at a time.
function validateSharedAppBatchSelections(runnerModule, options = {}) {
  const repoRoot = path.resolve(options.repoRoot || path.join(__dirname, '..', '..'));
  const spawnSyncFn = options.spawnSyncFn || spawnSync;
  const errors = [];
  for (const [batch, names] of Object.entries(sharedAppBatch.SHARED_APP_BATCHES)) {
    const targets = names.map((name) => runnerModule.PERFORMANCE_TARGETS[name]);
    const runnerArgs = runnerModule._private.buildTargetRunnerArgs(targets[0], {});
    const config = runnerArgs[runnerArgs.indexOf('-c') + 1];
    const listKeys = (specPaths, grep) => listPlaywrightCases(
      repoRoot, spawnSyncFn, config, [...specPaths, ...(grep ? [`--grep=${grep}`] : [])],
    ).map(caseKey);
    const batched = listKeys(sharedAppBatch.sharedAppBatchSpecPaths(targets), sharedAppBatch.sharedAppBatchGrep(targets));
    const alone = targets.flatMap((target) => listKeys([target.specPath], target.grep));
    if (batched.length === 0 || JSON.stringify(batched) !== JSON.stringify(alone)) {
      errors.push(`shared-app batch ${batch} selects ${batched.length} cases, not its members' ${alone.length} cases in order`);
    }
  }
  return errors;
}

function loadInputs(repoRoot) {
  return {
    workflow: fs.readFileSync(path.join(repoRoot, '.github', 'workflows', 'pr-gates.yml'), 'utf8'),
    contract: JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'performance-targets.json'), 'utf8')),
    testDataMatrix: JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'), 'utf8')),
    runnerModule: require(path.join(repoRoot, 'scripts', 'run-performance-playwright.cjs')),
    changeImpact: JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'performance-change-impact.json'), 'utf8')),
  };
}

module.exports = {
  validateArtworkDiversityDerivative,
  SHARD_DEFINITIONS,
  caseKey,
  discoverPerformanceCases,
  expectedRows,
  namedWorkflowStep,
  parseListOutput,
  parseStaticPerformanceMatrix,
  performanceJobSource,
  validateDiscoveredCases,
  validateLibraryImage,
  validateSharedAppBatchSelections,
  validateWorkflowContract,
};

if (require.main === module) {
  try {
    const repoRoot = path.resolve(__dirname, '..', '..');
    const inputs = loadInputs(repoRoot);
    const errors = validateWorkflowContract(inputs.workflow, inputs.contract, inputs.runnerModule, inputs.testDataMatrix);
    errors.push(...validatePerformanceChangeImpact(
      inputs.changeImpact,
      inputs.contract.targets.map(({ name }) => name),
    ));
    if (process.argv.includes('--list')) {
      errors.push(...validateDiscoveredCases(inputs.contract, discoverPerformanceCases(inputs.contract, { repoRoot })));
      errors.push(...validateSharedAppBatchSelections(inputs.runnerModule, { repoRoot }));
    }
    if (errors.length > 0) {
      for (const error of errors) process.stderr.write(`${error}\n`);
      process.exitCode = 1;
    } else {
      process.stdout.write(`performance matrix: ${SHARD_DEFINITIONS.length} profile runners, ${EXPECTED_TARGET_COUNT} targets, ${EXPECTED_CASE_COUNT} cases\n`);
    }
  } catch (error) {
    process.stderr.write(`${error?.message || error}\n`);
    process.exitCode = 1;
  }
}
