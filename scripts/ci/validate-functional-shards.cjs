const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { MARKS_FILE_ENV, markInvocation, readInvocationMarks } = require('./invocation-marks.cjs');
const { performance } = require('node:perf_hooks');
const { spawnSyncWithFileStdout } = require('./playwright-list.cjs');
const { PROCESS_CLEANUP_FAILURE_EXIT_CODE } = require('../playwright-exit-codes.cjs');
const { readZipEntries } = require('./flake-report.cjs');
const { RUNNER_EXCLUSIVE_TAG, helperInventoryErrors, runnerExclusiveScanErrors } = require('./runner-exclusive-scan.cjs');
const {
  declaredMediaPaths,
  declaredPathsNeverCreated,
  invocationViolations,
  knownPolluterCases,
  loadKnownPolluters,
  mediaPattern,
  regexEscape,
} = require('./functional-write-guard.cjs');

// Every functional shard loads and runs against this one fixture profile.
const FUNCTIONAL_FIXTURE_PROFILE = 'functional-core';
const EXPECTED_CONFIGS = Object.freeze([
  'playwright.config.js',
  'playwright.autoplay-allowed.config.js',
  'playwright.cover-rescan.config.js',
  'playwright.lastfm-auto-timezone.config.js',
  'playwright.non-album-rescan.config.js',
]);
// Setup groups whose cases assert the app's own start-up relation rebuild; they start on the
// golden image taken before the projections were prepared (scripts/ci/functional-golden-image.py).
const MISSING_PROJECTION_SETUP_GROUPS = Object.freeze(new Set(['startup-projection-rebuild']));
// The specs whose path makes the managed app seed every functional cover as a miss at start
// (run-playwright.cjs shouldSeedAllFunctionalCoverMisses): their start differs from the settled one.
const SEED_ALL_COVER_MISSES_SPEC = /(?:^|[\\/])sparseTagEditReconciliation\.spec\.js$/i;
const FIRST_START_CASES_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'functional-first-start-cases.json');

// The reviewed cases that assert the fixture's first start (tests/ci/functional-first-start-cases.json).
function loadFirstStartCases(filePath = FIRST_START_CASES_PATH) {
  const list = JSON.parse(fs.readFileSync(filePath, 'utf8'));
  for (const entry of list.cases || []) {
    if (!entry.case || !String(entry.reason || '').trim()) {
      throw new Error(`a first-start case needs its case and the first-start behavior it asserts: ${JSON.stringify(entry)}`);
    }
  }
  return new Set((list.cases || []).map((entry) => entry.case));
}

// The cases that always run in an invocation of their own: known polluters until fixed, and first-start
// cases, whose unsettled start the image restore contains.
function isolatedFunctionalCases(knownPolluters = loadKnownPolluters(), firstStartCases = loadFirstStartCases()) {
  return new Set([...knownPolluterCases(knownPolluters), ...firstStartCases]);
}
const OWNER_RUNTIME_ENV_KEYS = Object.freeze([
  'MUSIC_DIR',
  'MUSIC_APP_DATA_DIR',
  'PLAYWRIGHT_REAL_APP_URL',
]);

function normalizeTestPath(value) {
  return String(value || '').replaceAll('\\', '/').replace(/^\.\//, '');
}

function comparisonTestPath(value) {
  return normalizeTestPath(value).replace(/^tests\/e2e\/specs\//, '');
}

function caseKey(value) {
  return [value.config, value.project, comparisonTestPath(value.test), value.case]
    .map((part) => String(part || '').trim())
    .join('\u0000');
}

function functionalCaseAreas(ownedCase) {
  return [...new Set([
    String(ownedCase.area || '').trim(),
    ...(Array.isArray(ownedCase.relatedAreas) ? ownedCase.relatedAreas : [])
      .map((value) => String(value || '').trim()),
  ].filter(Boolean))];
}

function parseListOutput(output, config) {
  const cases = [];
  let reported = 0;
  let end = null;
  for (const line of String(output || '').split(/\r?\n/)) {
    if (line.startsWith('ALBUM_HAVEN_FUNCTIONAL_LIST_END=')) {
      end = JSON.parse(line.slice('ALBUM_HAVEN_FUNCTIONAL_LIST_END='.length));
      continue;
    }
    if (line.startsWith('ALBUM_HAVEN_FUNCTIONAL_CASE=')) {
      reported += 1;
      cases.push({
        config,
        ...JSON.parse(line.slice('ALBUM_HAVEN_FUNCTIONAL_CASE='.length)),
      });
      continue;
    }
    const match = line.match(/^\s*\[([^\]]+)\]\s+›\s+(.+?):\d+:\d+\s+›\s+(.+?)\s*$/);
    if (!match) continue;
    cases.push({
      config,
      project: match[1].trim(),
      test: normalizeTestPath(match[2].trim()),
      case: match[3].trim(),
    });
  }
  // The functional list reporter ends with the count it listed; a listing cut short has no end line or another count.
  if (reported && (end === null || end.count !== reported)) {
    throw new Error(`Playwright discovery for ${config} is incomplete: listed ${reported} cases, `
      + `${end === null ? 'without the end-of-list line' : `but the reporter ended at ${end.count}`}.`);
  }
  return cases;
}

function discoverFunctionalCases(options = {}) {
  const repoRoot = path.resolve(options.repoRoot || path.join(__dirname, '..', '..'));
  // The listing goes through a file, not a pipe (playwright-list.cjs says why).
  const spawnSyncFn = options.spawnSyncFn || spawnSyncWithFileStdout;
  const cliPath = path.join(repoRoot, 'node_modules', '@playwright', 'test', 'cli.js');
  const reporterPath = path.join(repoRoot, 'scripts', 'ci', 'playwright-functional-list-reporter.cjs');
  const discovered = [];
  for (const config of EXPECTED_CONFIGS) {
    const result = spawnSyncFn(
      process.execPath,
      [cliPath, 'test', '--list', `--reporter=${reporterPath}`, `--config=${config}`],
      {
        cwd: repoRoot,
        env: { ...process.env, PLAYWRIGHT_MANAGED_APP: '1' },
        encoding: 'utf8',
        stdio: 'pipe',
        windowsHide: true,
      },
    );
    if (result.error || result.signal || result.status !== 0) {
      const detail = [result.stderr, result.stdout, result.error?.message].filter(Boolean).join('\n').trim();
      throw new Error(`Playwright discovery failed for ${config} (status ${result.status}${result.signal ? `, ${result.signal}` : ''})${detail ? `: ${detail}` : '.'}`);
    }
    discovered.push(...parseListOutput(result.stdout, config));
  }
  return discovered;
}

// The registry (contract.cases) lists each test file's cases in the order Playwright declares them, so a run
// always meets a file's cases, and an isolated group's members, in one order. An error names the first case
// out of place and the one it must come before.
function registryOrderErrors(registryCases, discoveredCases) {
  const position = new Map(discoveredCases.map((discovered, index) => [caseKey(discovered), index]));
  const lastOfFile = new Map();
  const errors = [];
  for (const ownedCase of registryCases) {
    const at = position.get(caseKey(ownedCase));
    if (at === undefined) continue;
    const file = [ownedCase.config, ownedCase.project, comparisonTestPath(ownedCase.test)].join('\u0000');
    const previous = lastOfFile.get(file);
    if (previous && previous.at > at) {
      errors.push(`functional case is out of its file's order in the registry: ${ownedCase.case} must come before `
        + `${previous.ownedCase.case} (${normalizeTestPath(ownedCase.test)}, as Playwright declares them)`);
      continue;
    }
    lastOfFile.set(file, { at, ownedCase });
  }
  return errors;
}

function duplicateKeys(values) {
  const seen = new Set();
  const duplicates = new Set();
  for (const value of values) {
    const key = caseKey(value);
    if (seen.has(key)) duplicates.add(key);
    seen.add(key);
  }
  return duplicates;
}

// Every registry case forms its invocation group from its matrix row. The planner keeps each group whole in one lane
// and each lane's waves within their ownership rules (functional-lane-packing.cjs, executionWavesForShard per lane).
function invocationGroupErrors(owned, matrixRows) {
  try {
    functionalInvocationGroups(owned, matrixRows);
    return [];
  } catch (error) {
    return [error.message];
  }
}

function validateFunctionalShardContract(contract, discoveredCases, matrixRows = null, { repoRoot = null } = {}) {
  const errors = [];
  if (contract?.schemaVersion !== 2) errors.push('functional shard schemaVersion must be 2');
  if (contract?.browser !== 'chrome') errors.push('functional shard browser must be Chrome');
  if (contract?.workersPerInvocation !== 1) errors.push('functional shard workers must be 1');
  const planning = contract?.planning;
  if (planning?.item !== 'P9-CI-034' || !['method', 'constraints', 'approval'].every((field) => String(planning?.[field] || '').trim())) {
    errors.push('functional planning must name P9-CI-034, its method, the constraints every plan keeps, and how the owner approves them');
  }
  // Each run plans its lanes and jobs (scripts/ci/plan-ci.cjs). A second, fixed list would need every new case twice.
  for (const field of ['shards', 'jobs', 'assignment']) {
    if (contract && Object.hasOwn(contract, field)) {
      errors.push(`functional contract must not hold a fixed ${field}: each run plans its lanes from the registry`);
    }
  }
  if (!Array.isArray(contract?.cases) || contract.cases.length === 0) errors.push('functional contract must hold the case registry');
  for (const [suite, prerequisites] of Object.entries(contract?.suitePrerequisites || {})) {
    if (!Array.isArray(prerequisites) || prerequisites.length === 0) errors.push(`functional suite ${suite} must declare prerequisites`);
  }

  // The registry's cases; a lane groups them into invocations by config and project (functional-lane-packing.cjs).
  const owned = Array.isArray(contract?.cases) ? contract.cases : [];
  for (const ownedCase of owned) {
    if (!/^[a-z]+(?:-[a-z]+)*$/.test(String(ownedCase.area || ''))) {
      errors.push(`functional case requires a product area: ${ownedCase.case}`);
    }
    for (const area of functionalCaseAreas(ownedCase)) {
      if (!/^[a-z]+(?:-[a-z]+)*$/.test(area)) {
        errors.push(`functional case has an invalid product area ${area}: ${ownedCase.case}`);
      }
    }
    if (!EXPECTED_CONFIGS.includes(ownedCase.config)) {
      errors.push(`unknown functional config: ${ownedCase.config}`);
    }
    if (!Object.hasOwn(FUNCTIONAL_SUITES, ownedCase.suite)) {
      errors.push(`functional case requires a known suite: ${ownedCase.case}`);
    }
    if (
      ownedCase.config === 'playwright.autoplay-allowed.config.js'
      && ownedCase.suite !== 'playback-utilities'
    ) {
      errors.push('autoplay-allowed coverage must belong only to the playback-utilities suite');
    }
    for (const [key, value] of Object.entries(ownedCase.appEnvironment || {})) {
      if (!APP_ENVIRONMENT_KEYS.includes(key) || typeof value !== 'string') {
        errors.push(`functional case has an unsupported app environment ${key}: ${ownedCase.case}`);
      }
    }
  }
  for (const [suite, { cases }] of Object.entries(FUNCTIONAL_SUITES)) {
    const count = owned.filter((ownedCase) => ownedCase.suite === suite).length;
    if (count !== cases) {
      errors.push(`functional suite ${suite} owns ${count} cases; expected ${cases}: if the ${count > cases ? 'new' : 'removed'} case is meant, `
        + `set FUNCTIONAL_SUITES['${suite}'].cases in scripts/ci/validate-functional-shards.cjs to ${count}`);
    }
  }
  if (matrixRows) errors.push(...invocationGroupErrors(owned, matrixRows));

  const ownedDuplicates = duplicateKeys(owned);
  if (ownedDuplicates.size > 0) errors.push('duplicate functional case ownership detected');
  const discovered = Array.isArray(discoveredCases) ? discoveredCases : [];
  for (const discoveredCase of discovered) {
    if (!Object.hasOwn(discoveredCase, 'areas')) continue;
    const ownedCase = owned.find((candidate) => caseKey(candidate) === caseKey(discoveredCase));
    const missingArea = ownedCase && functionalCaseAreas(ownedCase)
      .find((area) => !discoveredCase.areas?.includes(area));
    if (missingArea) {
      errors.push(`functional case is missing native @area:${missingArea} tag: ${ownedCase.case}`);
    }
    if (ownedCase && Boolean(discoveredCase.runnerExclusive) !== (ownedCase.runnerExclusive === true)) {
      errors.push(discoveredCase.runnerExclusive
        ? `functional case is tagged ${RUNNER_EXCLUSIVE_TAG} but its contract entry is not runnerExclusive: ${ownedCase.case}`
        : `functional case is runnerExclusive in the contract but has no ${RUNNER_EXCLUSIVE_TAG} tag: ${ownedCase.case}`);
    }
  }
  errors.push(...registryOrderErrors(owned, discovered));
  const discoveredDuplicates = duplicateKeys(discovered);
  if (discoveredDuplicates.size > 0) errors.push('duplicate Playwright functional discovery detected');

  const ownedKeys = new Set(owned.map(caseKey));
  const discoveredKeys = new Set(discovered.map(caseKey));
  for (const key of discoveredKeys) {
    if (!ownedKeys.has(key)) errors.push(`unassigned discovered functional case: ${key.replaceAll('\u0000', ' | ')}`);
  }
  for (const key of ownedKeys) {
    if (!discoveredKeys.has(key)) errors.push(`orphan or unknown owned functional case: ${key.replaceAll('\u0000', ' | ')}`);
  }
  if (owned.length !== FUNCTIONAL_CASE_COUNT) {
    errors.push(`functional contract owns ${owned.length} cases; expected ${FUNCTIONAL_CASE_COUNT}: if the `
      + `${owned.length > FUNCTIONAL_CASE_COUNT ? 'new' : 'removed'} case is meant, set FUNCTIONAL_CASE_COUNT in scripts/ci/validate-functional-shards.cjs to ${owned.length}`);
  }
  if (repoRoot) {
    errors.push(...runnerExclusiveScanErrors(owned, { repoRoot }), ...helperInventoryErrors({ repoRoot }));
  }
  return errors;
}

function assertRunnerTempChild(candidatePath, runnerTemp, label) {
  const rawRoot = String(runnerTemp || '').trim();
  const rawCandidate = String(candidatePath || '').trim();
  if (!rawRoot || !rawCandidate) {
    throw new Error(`${label} must be a non-root child of RUNNER_TEMP`);
  }
  const resolvedRoot = path.resolve(rawRoot);
  const resolvedCandidate = path.resolve(rawCandidate);
  const relative = path.relative(resolvedRoot, resolvedCandidate);
  if (
    relative === ''
    || relative.startsWith('..')
    || path.isAbsolute(relative)
  ) {
    throw new Error(`${label} must be a non-root child of RUNNER_TEMP`);
  }
  return resolvedCandidate;
}

function loadFunctionalWriteAllowlist(repoRoot) {
  const allowlistPath = path.join(repoRoot, 'tests', 'ci', 'functional-write-allowlist.json');
  return JSON.parse(fs.readFileSync(allowlistPath, 'utf8'));
}

// The table:op list the proving shard's Full Rescan is expected to write (report only, P9-CI-033).
function loadExpectedFullRescanWrites(repoRoot) {
  return JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'functional-full-rescan-writes.json'), 'utf8')).tables;
}

function lastJsonLine(output, accept) {
  return String(output || '').trim().split(/\r?\n/).reverse()
    .map((line) => { try { return JSON.parse(line); } catch { return null; } })
    .find(accept);
}

// A start report names at most this many folders per write, the busiest first: a scan can write every
// seeded folder, and one report line must stay readable in a job log (P9-CI-033).
const START_REPORT_FOLDER_LIMIT = 3;

function boundedOwner(owner) {
  const folders = owner?.folders;
  if (!folders || typeof folders !== 'object') return owner;
  const entries = Object.entries(folders);
  if (entries.length <= START_REPORT_FOLDER_LIMIT) return owner;
  const busiest = entries.sort(([leftName, left], [rightName, right]) => right - left || leftName.localeCompare(rightName))
    .slice(0, START_REPORT_FOLDER_LIMIT);
  return { ...owner, folders: Object.fromEntries(busiest), foldersOmitted: entries.length - busiest.length };
}

const TOUCHED_OPS = Object.freeze({ inserted: 'insert', updated: 'update', deleted: 'delete' });

// The application tables (and operations) an invocation wrote that neither its cases' declared
// ownership (test-data-matrix preparationAudit.owns.tables) nor the shared allowlist covers. The guard
// fails on them only when the allowlist is enforced and every case in the invocation is a verified
// audit; otherwise they are reported.
function unownedTableWrites(touchedTables, matrixRows, allowlist) {
  const allowed = new Map();
  const allow = (table, ops) => {
    const entry = allowed.get(table) || new Set();
    for (const op of ops || []) entry.add(op);
    allowed.set(table, entry);
  };
  for (const [table, entry] of Object.entries(allowlist.tables || {})) allow(table, entry.ops);
  for (const row of matrixRows) {
    for (const owned of row.preparationAudit?.owns?.tables || []) allow(owned.table, owned.ops);
  }
  const unowned = [];
  for (const [table, counts] of Object.entries(touchedTables || {})) {
    for (const [counter, op] of Object.entries(TOUCHED_OPS)) {
      if (Number(counts?.[counter]) > 0 && !allowed.get(table)?.has(op)) unowned.push(`${table}:${op}`);
    }
  }
  return { unowned: unowned.sort(), enforced: ownershipIsEnforced(matrixRows, allowlist) };
}

// The changed media paths an invocation's cases do not own: neither a declared copy
// (mutationOwnership.filesystemCopy below media/), nor a P9-CI-011 owns.files entry on the media root,
// nor the shared allowlist (caches the app writes on any view). Enforced under the same rule as tables.
function unownedMediaChanges(changedPaths, matrixRows, allowlist) {
  const patterns = [
    ...(allowlist.media || []).map((entry) => entry.glob),
    ...matrixRows.flatMap(declaredMediaPaths),
  ].map(mediaPattern).filter(Boolean);
  const unowned = (changedPaths || []).filter((changed) => !patterns.some((pattern) => pattern.test(changed)));
  return { unowned: unowned.sort(), enforced: ownershipIsEnforced(matrixRows, allowlist) };
}

function ownershipIsEnforced(matrixRows, allowlist) {
  return allowlist.enforced === true && matrixRows.length > 0 && matrixRows.every((row) => (
    row.preparationAudit?.owns && row.preparationAudit.classification === 'verified'
  ));
}

function loadFunctionalCaseMatrix(repoRoot) {
  const matrixPath = path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json');
  const rows = JSON.parse(fs.readFileSync(matrixPath, 'utf8'));
  if (!Array.isArray(rows)) throw new Error('functional test-data matrix must be an array');
  return rows;
}

// Each case keeps the suite of the area shard that owned it before measured-runtime packing
// (P9-CI-034). Gates and focused labels select by suite, and each suite keeps its approved
// execution-wave budget wherever the packer places its cases.
// Fixed on purpose: a case that leaves both its spec and the registry is caught only here. Adding or removing
// a case raises or lowers these by hand, as a visible line in the diff.
const FUNCTIONAL_CASE_COUNT = 513;
const FUNCTIONAL_SUITES = Object.freeze({
  'gallery-search-visual': { cases: 175, maximumWave: 4 },
  'cover-providers': { cases: 76, maximumWave: 4 },
  'metadata-mutations': { cases: 119, maximumWave: 3 },
  'playback-utilities': { cases: 143, maximumWave: 6 },
});
// Application environment a case's invocation runs with; a key here must be harmless to every
// other case, because cases with different environments never share an invocation.
const APP_ENVIRONMENT_KEYS = Object.freeze(['ALBUM_HAVEN_COVER_REPAIR_MIN_EDGE', 'ALBUM_HAVEN_MB_FILE_WRITES_ENABLED',
  'ALBUM_HAVEN_RECYCLE_BIN_ENABLED', 'MUSICBRAINZ_ENRICHMENT_ENABLED']);
const WRITE_DETAIL_ENV = 'ALBUM_HAVEN_FUNCTIONAL_WRITE_DETAIL';
// Tags written into a title (@area:<name>, @runner-exclusive) that Playwright keeps as part of it.
const INLINE_TAGS = '(?:\\s+@[a-z-]+(?::[a-z-]+)?)*';

function appEnvironmentKey(ownedCase) {
  return JSON.stringify(Object.entries(ownedCase.appEnvironment || {}).sort());
}

// The invocations a set of cases runs as, in run order within each wave: readers share one
// invocation, each mutator gets its own, and isolated app processes share their setup group.
// The shard runner executes these groups; the packer keeps each group whole on one shard.
// A case on the known-polluter list (functional-write-guard.cjs) always gets an invocation of its own.
function functionalInvocationGroups(ownedCases, matrixRows, isolatedCases = isolatedFunctionalCases()) {
  const matrixByCase = new Map(matrixRows.map((row) => [caseKey(row), row]));
  const groups = [];
  const groupByKey = new Map();
  for (const ownedCase of ownedCases) {
    const matrixRow = matrixByCase.get(caseKey(ownedCase));
    if (!matrixRow) {
      throw new Error(`functional case is missing from the test-data matrix: ${ownedCase.case}`);
    }
    const hasMusicBrainzFixture = (matrixRow.databaseScenarios || [])
      .some((scenario) => String(scenario).startsWith('musicbrainz:'));
    if (hasMusicBrainzFixture
        && (matrixRow.setupScope !== 'isolated' || matrixRow.stateMode !== 'owned-mutation')) {
      throw new Error(`MusicBrainz fixture requires isolated/owned-mutation ownership: ${ownedCase.case}`);
    }
    const isReadOnly = matrixRow.setupScope === 'suite' && matrixRow.stateMode === 'read-only';
    const isIsolated = matrixRow.setupScope === 'isolated';
    if (!isReadOnly && !isIsolated) {
      throw new Error(
        `functional case must be suite/read-only or isolated: ${ownedCase.case}`,
      );
    }
    const maximumWave = FUNCTIONAL_SUITES[ownedCase.suite]?.maximumWave ?? 4;
    const waveNumber = isReadOnly ? 1 : Number(matrixRow.executionWave);
    if (!Number.isInteger(waveNumber) || waveNumber < 1 || waveNumber > maximumWave) {
      throw new Error(
        `isolated functional case requires executionWave 1 through ${maximumWave}: ${ownedCase.case}`,
      );
    }
    const isGlobalMutation = matrixRow.stateMode === 'global-mutation';
    const isOwnedMutation = matrixRow.stateMode === 'owned-mutation';
    const fixtureScenario = String(matrixRow.fixtureScenario || '').trim();
    if (fixtureScenario && (!isOwnedMutation || !/^[A-Za-z][A-Za-z0-9]*$/.test(fixtureScenario))) {
      throw new Error(`functional fixture scenario requires an owned mutation and a manifest key: ${ownedCase.case}`);
    }
    const setupGroup = String(matrixRow.setupGroup || '').trim();
    const appProcessScope = String(matrixRow.appProcessScope || '').trim();
    if (appProcessScope && appProcessScope !== 'isolated') {
      throw new Error(`functional case has an unsupported appProcessScope: ${ownedCase.case}`);
    }
    const isIsolatedAppProcess = appProcessScope === 'isolated';
    const appProcessOrder = String(matrixRow.appProcessOrder || '').trim();
    if (appProcessOrder && !['before-shared', 'after-shared'].includes(appProcessOrder)) {
      throw new Error(`functional case has an unsupported appProcessOrder: ${ownedCase.case}`);
    }
    if (appProcessOrder && !isIsolatedAppProcess) {
      throw new Error(`functional case appProcessOrder requires isolated appProcessScope: ${ownedCase.case}`);
    }
    const groupKey = [
      waveNumber,
      ownedCase.config,
      ownedCase.project,
      appEnvironmentKey(ownedCase),
      isGlobalMutation || isOwnedMutation || isolatedCases.has(ownedCase.case)
        ? caseKey(ownedCase)
        : isIsolatedAppProcess ? setupGroup || caseKey(ownedCase) : 'compatible',
    ].join('\0');
    let group = groupByKey.get(groupKey);
    if (!group) {
      group = {
        key: groupKey,
        wave: waveNumber,
        invocation: {
          config: ownedCase.config,
          project: ownedCase.project,
          workers: 1,
          ...(fixtureScenario ? { fixtureScenario } : {}),
          ...(ownedCase.appEnvironment ? { appEnvironment: { ...ownedCase.appEnvironment } } : {}),
          baselineMode: isGlobalMutation
            ? 'global-mutation'
            : isIsolatedAppProcess
              ? 'isolated-app-process'
              : isOwnedMutation ? 'owned-mutation' : 'shared-setup',
          appProcessOrder: isIsolatedAppProcess ? appProcessOrder || 'before-shared' : null,
          imageVariant: 'ready',
          cases: [],
          fixtureCases: [],
          matrixRows: [],
        },
      };
      group.rows = group.invocation.matrixRows;
      groupByKey.set(groupKey, group);
      groups.push(group);
    }
    group.invocation.cases.push(ownedCase);
    group.invocation.matrixRows.push(matrixRow);
    if (MISSING_PROJECTION_SETUP_GROUPS.has(setupGroup)) group.invocation.imageVariant = 'missing';
    if (hasMusicBrainzFixture) group.invocation.fixtureCases.push(ownedCase.case);
  }
  return groups;
}

function executionWavesForShard(shard, matrixRows, isolatedCases = isolatedFunctionalCases()) {
  const ownedCases = (shard.invocations || []).flatMap((invocation) => (
    (invocation.cases || []).map((ownedCase) => ({
      ...ownedCase,
      config: invocation.config,
      project: invocation.project,
    }))
  ));
  const waves = new Map();
  for (const group of functionalInvocationGroups(ownedCases, matrixRows, isolatedCases)) {
    let wave = waves.get(group.wave);
    if (!wave) {
      wave = { wave: group.wave, invocations: [], rows: [] };
      waves.set(group.wave, wave);
    }
    wave.invocations.push(group.invocation);
    wave.rows.push(...group.rows);
  }

  const orderedWaves = [...waves.values()].sort((left, right) => left.wave - right.wave);
  for (const wave of orderedWaves) {
    const globalMutations = wave.rows.filter((row) => row.stateMode === 'global-mutation');
    if (globalMutations.length > 1) {
      throw new Error(`functional execution wave ${wave.wave} contains multiple global mutations`);
    }
    for (const ownershipField of ['databaseIdentity', 'filesystemCopy']) {
      const identities = wave.rows
        .map((row) => row.mutationOwnership?.[ownershipField])
        .filter(Boolean);
      if (new Set(identities).size !== identities.length) {
        throw new Error(
          `functional execution wave ${wave.wave} reuses mutation ownership ${ownershipField}`,
        );
      }
    }
    const invocationRank = (invocation) => {
      if (invocation.baselineMode === 'isolated-app-process') {
        return invocation.appProcessOrder === 'after-shared' ? 3 : 0;
      }
      return ({
        'shared-setup': 1,
        'owned-mutation': 2,
        'global-mutation': 4,
      }[invocation.baselineMode] ?? 5);
    };
    wave.invocations.sort((left, right) => invocationRank(left) - invocationRank(right));
    delete wave.rows;
  }
  return orderedWaves;
}

// Where the synthetic worker account's session on the started image lives (run-playwright.cjs
// ALBUM_HAVEN_E2E_WORKER_SESSION_FILE): the runner's temp work root, never under an uploaded path, and
// removed when the shard ends however it ends.
// The shard that makes the proving second start: the one the measured assignment predicts finishes
// first, so the proof never lengthens the longest shard.
function settleProvingShard(contract) {
  return [...(contract.shards || [])]
    .sort((left, right) => Number(left.predictedSeconds ?? Infinity) - Number(right.predictedSeconds ?? Infinity))[0]?.name;
}

function workerSessionRoot(env) {
  const workRoot = String(env.ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT || '').trim();
  return workRoot ? path.join(path.resolve(workRoot), 'worker-session') : '';
}

// Each owned case's final result in an invocation's blob report: `failed` names the cases whose final
// result failed; `withoutResult` the cases with no onTestEnd (the run stopped first, or the report is
// missing or unreadable, when `reportPresent` is false). Only a recorded failure is rerun.
function functionalCaseResults(blobFile, cases) {
  const titles = new Map();
  const collect = (entries) => {
    for (const entry of entries || []) {
      if (entry.testId) titles.set(entry.testId, String(entry.title || ''));
      else collect(entry.entries);
    }
  };
  const finalStatus = new Map();
  try {
    const report = readZipEntries(fs.readFileSync(blobFile)).get('report.jsonl');
    for (const line of String(report || '').split(/\r?\n/u)) {
      if (!line.trim()) continue;
      const event = JSON.parse(line);
      if (event.method === 'onProject') collect(event.params.project.suites);
      if (event.method === 'onTestEnd') {
        const { test, result } = event.params;
        finalStatus.set(test.testId, result.status !== 'skipped' && result.status !== (test.expectedStatus || 'passed'));
      }
    }
  } catch {
    return { reportPresent: false, failed: [], withoutResult: [...cases] };
  }
  const ended = [...finalStatus].map(([testId, failed]) => ({ title: titles.get(testId) || '', failed }));
  const endsOf = (ownedCase) => {
    const pattern = new RegExp(`^${regexEscape(ownedCase.case)}${INLINE_TAGS}$`);
    return ended.filter(({ title }) => pattern.test(title));
  };
  return {
    reportPresent: true,
    failed: cases.filter((ownedCase) => endsOf(ownedCase).some(({ failed }) => failed)),
    withoutResult: cases.filter((ownedCase) => !endsOf(ownedCase).length),
  };
}

// How a Playwright invocation ended, for its result line and its no-result reasons: an NTSTATUS such
// as 0xC0000005 (a native crash) reads apart from taskkill /F's exit 1.
function invocationExit(result) {
  const status = Number.isInteger(result.status) ? result.status : null;
  return {
    status,
    statusHex: status === null ? null : `0x${(status >>> 0).toString(16).toUpperCase()}`,
    signal: result.signal || null,
    errorCode: result.error ? String(result.error.code || result.error.name || 'Error') : null,
  };
}

function describeInvocationExit({ status, statusHex, signal, errorCode }) {
  if (signal) return `signal ${signal}`;
  if (errorCode) return `spawn error ${errorCode}`;
  return status === null ? 'without a status' : `${status} (${statusHex})`;
}

// One `[functional-shard-timing]` line: a phase of a lane, with its wall-clock bounds so two lanes' phases line up
// against each other and the app logs. startedAt is a performance.now() reading.
function writeTiming(shardName, phase, startedAt, fields = {}, write = (text) => process.stdout.write(text)) {
  const ms = performance.now() - startedAt;
  const endedAt = new Date();
  write(`[functional-shard-timing] ${JSON.stringify({
    shard: shardName, phase, ms: Math.round(ms), ...fields,
    startedAt: new Date(endedAt.getTime() - ms).toISOString(), endedAt: endedAt.toISOString(),
  })}\n`);
}

function runFunctionalShard(contract, shardName, options = {}) {
  const sessionRoot = workerSessionRoot(options.env || process.env);
  try {
    return runFunctionalShardSteps(contract, shardName, options, sessionRoot);
  } finally {
    if (sessionRoot) fs.rmSync(sessionRoot, { recursive: true, force: true });
  }
}

function runFunctionalShardSteps(contract, shardName, options, sessionRoot) {
  // The lane-start window (P9-CI-034): everything before the first image build is the shard setup.
  const setupStartedAt = performance.now();
  const repoRoot = path.resolve(options.repoRoot || path.join(__dirname, '..', '..'));
  const env = { ...(options.env || process.env) };
  const spawnSyncFn = options.spawnSyncFn || spawnSync;
  const ownedShard = (contract.shards || []).find((candidate) => candidate.name === shardName);
  if (!ownedShard) throw new Error(`Unknown functional shard: ${shardName}`);
  const shard = filterFunctionalShardCases(ownedShard, options.focusedCases);
  const caseMatrix = options.caseMatrix || loadFunctionalCaseMatrix(repoRoot);
  const writeAllowlist = options.writeAllowlist || loadFunctionalWriteAllowlist(repoRoot);
  const expectedFullRescanWrites = options.expectedFullRescanWrites || loadExpectedFullRescanWrites(repoRoot);
  const knownPolluters = options.knownPolluters || loadKnownPolluters();
  const firstStartCases = options.firstStartCases || loadFirstStartCases();
  const executionWaves = executionWavesForShard(shard, caseMatrix, isolatedFunctionalCases(knownPolluters, firstStartCases));
  // One shard proves the settled start settles; the others only build the started image.
  const provesSettledStart = options.provesSettledStart ?? shardName === settleProvingShard(contract);
  // Column detail in write reports, opt-in (P9-CI-033): the evidence for resolver kinds, at 0.4-0.8% of
  // a shard. Only on the images that keep their rows (ready, started).
  const writeDetail = env[WRITE_DETAIL_ENV] === '1';
  const detailArgs = (variant) => (writeDetail && ['ready', 'started'].includes(variant) ? ['--detail'] : []);
  const settledInvocations = executionWaves.flatMap((wave) => wave.invocations)
    .filter((invocation) => startsSettled(invocation, firstStartCases));
  const outputRoot = assertRunnerTempChild(
    env.ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT,
    env.RUNNER_TEMP,
    'functional output root',
  );
  const blobRoot = assertRunnerTempChild(
    env.ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT,
    env.RUNNER_TEMP,
    'functional blob root',
  );
  const within = (child, parent) => {
    const relative = path.relative(parent, child);
    return !relative || (!relative.startsWith('..') && !path.isAbsolute(relative));
  };
  if (sessionRoot && [outputRoot, blobRoot].some((uploaded) => within(sessionRoot, uploaded) || within(uploaded, sessionRoot))) {
    throw new Error('the worker session root must stay outside every uploaded functional root');
  }
  const fixtureWorkRoot = assertRunnerTempChild(
    env.ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT,
    env.RUNNER_TEMP,
    'functional fixture work root',
  );
  const immutableFixtureRoot = assertRunnerTempChild(
    env.ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT,
    env.RUNNER_TEMP,
    'functional source fixture root',
  );
  const sourceFixtureRoot = path.resolve(String(env.ALBUM_HAVEN_FIXTURE_ROOT || '').trim());
  // The media the settled start leaves, captured beside the started image (runMediaCheckpoint).
  const startedMediaRoot = path.join(fixtureWorkRoot, 'started-media', 'media');
  if (!String(env.ALBUM_HAVEN_FIXTURE_ROOT || '').trim()
    || !fs.statSync(sourceFixtureRoot, { throwIfNoEntry: false })?.isDirectory()
    || !fs.statSync(path.join(sourceFixtureRoot, 'media'), { throwIfNoEntry: false })?.isDirectory()) {
    throw new Error('functional source fixture root and media directory must exist');
  }
  const expectedFixtureRoot = path.resolve(path.join(fixtureWorkRoot, 'shared'));
  if (sourceFixtureRoot !== expectedFixtureRoot) {
    throw new Error('functional fixture root must be the prepared shared work fixture');
  }
  if (immutableFixtureRoot === sourceFixtureRoot
    || !fs.statSync(path.join(immutableFixtureRoot, 'media'), { throwIfNoEntry: false })?.isDirectory()) {
    throw new Error('functional immutable source fixture must be distinct and contain media');
  }
  const databaseUrl = String(env.DATABASE_MIGRATOR_URL || '').trim();
  const clonerUrl = String(env.DATABASE_IMAGE_CLONER_URL || '').trim();
  const pythonExecutable = String(env.PLAYWRIGHT_PYTHON || '').trim();
  if (!databaseUrl || !clonerUrl || !pythonExecutable) {
    throw new Error(
      'functional fixture reload requires DATABASE_MIGRATOR_URL, DATABASE_IMAGE_CLONER_URL and PLAYWRIGHT_PYTHON',
    );
  }
  // The write guard's row fingerprints: harness data beside the image, never uploaded.
  const guardRoot = path.join(fixtureWorkRoot, 'write-guard');
  // Outside the uploaded blob folder, whose files are merged as reports.
  const marksRoot = path.join(fixtureWorkRoot, 'invocation-marks');
  // Playwright keeps its compiled test files under TEMP, and each invocation's wrapper gives it a TEMP of its
  // own (run-playwright.cjs), so every invocation compiled them again: 2.6 s of each one's start in run
  // 51516459140. One folder for the lane, which only its own invocations use, one after another. It holds
  // compiled source keyed by each file's path and content, and nothing a case writes.
  const compileCacheRoot = path.join(fixtureWorkRoot, 'playwright-compile-cache');
  // Node's own cache of compiled modules (NODE_COMPILE_CACHE), for the wrapper, Playwright and its worker: each
  // is a new process per invocation that loads the same modules. Kept per lane for the same reason.
  const nodeCompileCacheRoot = path.join(fixtureWorkRoot, 'node-compile-cache');
  fs.mkdirSync(outputRoot, { recursive: true });
  fs.mkdirSync(blobRoot, { recursive: true });
  fs.mkdirSync(fixtureWorkRoot, { recursive: true });
  fs.mkdirSync(marksRoot, { recursive: true });
  const portBase = Number(env.ALBUM_HAVEN_FUNCTIONAL_PORT_BASE);
  if (!Number.isInteger(portBase) || portBase < 1025 || portBase > 65532) {
    throw new Error('ALBUM_HAVEN_FUNCTIONAL_PORT_BASE must be a safe TCP port base');
  }
  const runnerPath = path.join(repoRoot, 'scripts', 'run-playwright.cjs');
  const imagePath = path.join(repoRoot, 'scripts', 'ci', 'functional-golden-image.py');
  const mediaCheckpointPath = path.join(repoRoot, 'scripts', 'ci', 'restore-functional-media.cjs');
  const musicbrainzFixturePath = path.join(repoRoot, 'tests', 'e2e', 'helpers', 'musicbrainzIdentityFixture.js');
  let failed = false;
  const checkpointEnv = {
    ...env,
    ALBUM_HAVEN_FIXTURE_PROFILE: FUNCTIONAL_FIXTURE_PROFILE,
    ALBUM_HAVEN_FIXTURE_ROOT: sourceFixtureRoot,
    ALBUM_HAVEN_MEDIA_ROOT: path.join(sourceFixtureRoot, 'media'),
  };
  // Only the image tool clones databases; no app, test or fixture child receives the cloner login.
  delete checkpointEnv.DATABASE_IMAGE_CLONER_URL;
  const timing = (phase, startedAt, fields = {}) => writeTiming(shardName, phase, startedAt, fields);
  let imageKey = '';
  const runImage = (mode, variant = '', extraArgs = []) => {
    const startedAt = performance.now();
    const result = spawnSyncFn(
      pythonExecutable,
      [
        imagePath,
        `--mode=${mode}`,
        `--database-url=${databaseUrl}`,
        ...(['restore', 'build', 'freeze'].includes(mode) ? [`--cloner-url=${clonerUrl}`] : []),
        ...(mode === 'build' ? [`--fixture-root=${sourceFixtureRoot}`] : []),
        ...(['build', 'writes', 'freeze'].includes(mode) ? [`--guard-root=${guardRoot}`] : []),
        ...(variant ? [`--variant=${variant}`] : []),
        ...(['restore', 'verify', 'freeze'].includes(mode) ? [`--expected-key=${imageKey}`] : []),
        ...extraArgs,
      ],
      {
        cwd: repoRoot,
        env: checkpointEnv,
        stdio: ['ignore', 'pipe', 'inherit'],
        encoding: 'utf8',
        windowsHide: true,
      },
    );
    const output = String(result.stdout || '');
    // The writes report can name every folder of the library; the runner prints its verdict instead.
    if (output && mode !== 'writes' && mode !== 'backfills') process.stdout.write(output);
    if (mode === 'build' && !result.error && result.status === 0) {
      const summary = lastJsonLine(output, (line) => line?.golden_image === 'built');
      imageKey = /^[0-9a-f]{64}$/.test(String(summary?.key || '')) ? summary.key : '';
      if (!imageKey) return { ...result, status: 1 };
    }
    timing(`image-${mode}`, startedAt, variant ? { variant } : {});
    return result;
  };
  // A restore after an invocation also checks it: the media it changed outside its cases' ownership
  // is reported, and fails the shard (naming those cases) once ownership is enforced. The media is
  // restored either way, so the cases that follow run on restored state.
  // `variant` names the media the restore returns to: the fixture's, or (for the started image) the
  // media as the settled start left it, captured beside the image (mode 'capture').
  const runMediaCheckpoint = (mode, guarded = null, variant = 'ready') => {
    const startedAt = performance.now();
    const result = spawnSyncFn(
      process.execPath,
      [
        mediaCheckpointPath,
        `--mode=${mode}`,
        `--source-media-root=${variant === 'started' ? startedMediaRoot : path.join(immutableFixtureRoot, 'media')}`,
        `--writable-media-root=${path.join(sourceFixtureRoot, 'media')}`,
        ...(mode === 'capture' ? [`--target-media-root=${startedMediaRoot}`] : []),
        // The source a restore returns to keeps its hashes here between restores (P9-CI-033).
        ...(mode === 'restore' ? [`--source-inventory=${path.join(fixtureWorkRoot, 'media-inventory', `${variant}.json`)}`] : []),
      ],
      {
        cwd: repoRoot,
        env: checkpointEnv,
        stdio: ['ignore', 'pipe', 'inherit'],
        encoding: 'utf8',
        windowsHide: true,
      },
    );
    const output = String(result.stdout || '');
    if (output) process.stdout.write(output);
    timing(`media-${mode}`, startedAt, { variant });
    if (!guarded || mode !== 'restore' || result.error || result.status !== 0) return result;
    const report = lastJsonLine(output, (line) => Array.isArray(line?.changed));
    if (!report) return { ...result, status: 1 };
    const ownership = unownedMediaChanges(report.changed, guarded.matrixRows, writeAllowlist);
    process.stdout.write(`[functional-shard-media-ownership] ${JSON.stringify({
      shard: shardName, cases: guarded.cases.length, ...ownership,
    })}\n`);
    // Report only (P9-CI-033): declared case folders no code creates.
    const neverCreated = declaredPathsNeverCreated(guarded.matrixRows, {
      fixtureMediaRoot: path.join(immutableFixtureRoot, 'media'),
      changedPaths: report.changed,
      sourceText: caseSourceText,
    });
    if (neverCreated.length) {
      process.stdout.write(`[functional-shard-declared-paths] ${JSON.stringify({ shard: shardName, neverCreated })}\n`);
    }
    if (ownership.enforced && ownership.unowned.length) {
      process.stderr.write(
        `functional-shards: ${guarded.cases.map((ownedCase) => ownedCase.case).join('; ')} `
        + `changed media they do not own: ${ownership.unowned.slice(0, 20).join(', ')}\n`,
      );
      return { ...result, unowned: true };
    }
    return result;
  };
  // A case's spec and the E2E helpers, read once: a declared folder must at least be named there.
  const sourceTexts = new Map();
  const readSource = (relativePath) => {
    if (!sourceTexts.has(relativePath)) {
      sourceTexts.set(relativePath, fs.readFileSync(path.join(repoRoot, relativePath), 'utf8'));
    }
    return sourceTexts.get(relativePath);
  };
  let helperText = null;
  const caseSourceText = (row) => {
    if (helperText === null) {
      const helperRoot = path.join(repoRoot, 'tests', 'e2e', 'helpers');
      helperText = fs.readdirSync(helperRoot)
        .filter((name) => /\.c?js$/.test(name))
        .map((name) => fs.readFileSync(path.join(helperRoot, name), 'utf8'))
        .join('\n');
    }
    return `${readSource(normalizeTestPath(row.test))}\n${helperText}`;
  };
  // The environment every app child gets: the checkpoint env, its ports, and no owner runtime settings.
  // Only the started image holds a session from an earlier start (the settle start's), so only its
  // starts reuse one; a start on any other image signs in as it always did.
  const appChildEnv = (variant, extra = {}) => {
    const childEnv = {
      ...checkpointEnv,
      ALBUM_HAVEN_FUNCTIONAL_BROWSER_WARMUP: '1',
      PLAYWRIGHT_REAL_APP_PORT: String(portBase),
      PLAYWRIGHT_PORT: String(portBase),
      PLAYWRIGHT_PROVIDER_PORT: String(portBase + 2),
      ...extra,
    };
    for (const key of OWNER_RUNTIME_ENV_KEYS) childEnv[key] = '';
    delete childEnv.ALBUM_HAVEN_E2E_LASTFM_TIMEZONE_MODE;
    delete childEnv.ALBUM_HAVEN_E2E_WORKER_SESSION_FILE;
    if (variant === 'started' && sessionRoot) {
      childEnv.ALBUM_HAVEN_E2E_WORKER_SESSION_FILE = path.join(sessionRoot, 'started.json');
    }
    return childEnv;
  };
  // One settle-only start (run-playwright.cjs ALBUM_HAVEN_E2E_SETTLE_ONLY): the default functional
  // start of a test invocation, with no tests, ended once its background work, the one-time backfills
  // included, is idle. With `scan` ('full'), a Full Rescan follows.
  const settleStart = (label, scan = '') => {
    const startedAt = performance.now();
    const result = spawnSyncFn(
      process.execPath,
      [
        runnerPath, 'test', '--config=playwright.config.js', '--project=functional', '--workers=1',
        '--browser=chrome', '--headless', `--real-app-port=${portBase}`, `--output=${path.join(outputRoot, label)}`,
      ],
      {
        cwd: repoRoot,
        env: appChildEnv('started', {
          ALBUM_HAVEN_E2E_SETTLE_ONLY: '1',
          ...(scan ? { ALBUM_HAVEN_E2E_SETTLE_SCAN: scan } : {}),
        }),
        stdio: 'inherit',
        windowsHide: true,
      },
    );
    timing('settle-start', startedAt, { label });
    return result;
  };
  // Report only (P9-CI-033): what one start wrote since the clone of `variant`, column by column.
  const reportStartWrites = (start, variant) => {
    const writesResult = runImage('writes', variant, detailArgs(variant));
    if (writesResult.signal) return { signal: writesResult.signal };
    const report = lastJsonLine(writesResult.stdout, (line) => line?.golden_image === 'writes');
    if (writesResult.error || writesResult.status !== 0 || !report) return { ok: false };
    process.stdout.write(`[functional-shard-start-writes] ${JSON.stringify({
      shard: shardName,
      start,
      variant,
      changedTables: report.changed_tables,
      writesMs: report.writes_ms,
      writes: report.writes.map(({ table, op, rows, owner }) => ({ table, op, rows, owner: boundedOwner(owner) })),
      details: report.details,
    })}\n`);
    return { ok: true, report };
  };
  // Each table and operation a start wrote, once, sorted: the settled-start line's comparable list.
  const listChange = (expected, written) => ({
    added: written.filter((entry) => !expected.includes(entry)),
    removed: expected.filter((entry) => !written.includes(entry)),
  });
  const writtenTables = (report) => [...new Set(report.writes.map(({ table, op }) => `${table}:${op}`))].sort();
  // The persisted completion of the app's one-time backfills and the track files marked missing
  // (functional-golden-image.py backfills), reported per phase.
  const reportBackfills = (phase) => {
    const result = runImage('backfills');
    if (result.signal) return { signal: result.signal };
    const report = lastJsonLine(result.stdout, (line) => line?.golden_image === 'backfills');
    if (result.error || result.status !== 0 || !report) return { ok: false };
    const { golden_image: _kind, ...state } = report;
    process.stdout.write(`[functional-shard-backfills] ${JSON.stringify({ shard: shardName, phase, ...state })}\n`);
    return { ok: true, report };
  };
  // Freezes ready after one settled start (P9-CI-033 fix b), with the shared albums' playback caches, as the
  // started image, its rows and the media it wrote together. The start must leave every one-time backfill
  // complete in the database and mark no track file missing: no case then pays for a backfill, and the seeded
  // tracks without a file stay as the fixture has them. On the proving shard only, a second start then
  // shows it writes nothing new (reported; a write there is work that never settles), and a third start's
  // Full Rescan reports, table by table, what only a Full Rescan writes. Leaves the job database dirty and
  // the media equal to the started image's.
  const settleStartedImage = () => {
    const before = reportBackfills('ready');
    if (before.signal) return before;
    if (!before.ok) return { ok: false };
    const first = settleStart('settle-start-1');
    if (first.signal) return { signal: first.signal };
    if (first.error || first.status !== 0) return { ok: false };
    const firstWrites = reportStartWrites(1, 'ready');
    if (firstWrites.signal) return firstWrites;
    const settled = reportBackfills('settled');
    if (settled.signal) return settled;
    if (!settled.ok || !settled.report.complete
      || settled.report.missing_track_files !== before.report.missing_track_files) {
      process.stderr.write(`functional-shards: the settled start left ${JSON.stringify(settled.report || null)}; `
        + `it needs every backfill complete and ${before.report.missing_track_files} missing track files.\n`);
      return { ok: false };
    }
    // The shared albums' playback caches, built by the app's own playback writers after the report so it
    // shows the start's writes alone (functional-golden-image.py PLAYBACK_CACHE_FOLDERS).
    const caches = runImage('prepare', '', ['--preparation=playback']);
    if (caches.signal) return { signal: caches.signal };
    const captured = runMediaCheckpoint('capture');
    if (captured.signal) return { signal: captured.signal };
    const frozen = runImage('freeze');
    if (frozen.signal) return { signal: frozen.signal };
    if (!firstWrites.ok || caches.error || caches.status !== 0 || captured.error || captured.status !== 0
      || frozen.error || frozen.status !== 0) {
      return { ok: false };
    }
    if (!provesSettledStart) return { ok: true };
    const second = settleStart('settle-start-2');
    if (second.signal) return { signal: second.signal };
    if (second.error || second.status !== 0) return { ok: false };
    const secondWrites = reportStartWrites(2, 'started');
    if (secondWrites.signal) return secondWrites;
    // Once per run: the rows a Full Rescan writes on top, since the started image (reported).
    const fullRescan = settleStart('settle-start-3', 'full');
    if (fullRescan.signal) return { signal: fullRescan.signal };
    if (fullRescan.error || fullRescan.status !== 0) return { ok: false };
    const fullRescanWrites = reportStartWrites(3, 'started');
    if (fullRescanWrites.signal) return fullRescanWrites;
    const secondMedia = runMediaCheckpoint('restore', null, 'started');
    if (secondMedia.signal) return { signal: secondMedia.signal };
    process.stdout.write(`[functional-shard-settled-start] ${JSON.stringify({
      shard: shardName,
      settledInvocations: settledInvocations.length,
      secondStartWrites: secondWrites.ok ? secondWrites.report.writes.length : null,
      secondStartTables: secondWrites.ok ? writtenTables(secondWrites.report) : null,
      fullRescanWrites: fullRescanWrites.ok ? fullRescanWrites.report.writes.length : null,
      fullRescanTables: fullRescanWrites.ok ? writtenTables(fullRescanWrites.report) : null,
      // Against tests/ci/functional-full-rescan-writes.json: what the rescan wrote beyond it, and what it no longer wrote.
      fullRescanChange: fullRescanWrites.ok ? listChange(expectedFullRescanWrites, writtenTables(fullRescanWrites.report)) : null,
    })}\n`);
    return { ok: Boolean(secondWrites.ok && fullRescanWrites.ok) && !secondMedia.error && secondMedia.status === 0 };
  };
  // Report only (P9-CI-033): the rows the invocation changed that none of its cases owns. Returns the
  // signal that stopped the report, if any.
  const reportInvocationWrites = (invocation, invocationName) => {
    const writesResult = runImage('writes', invocation.imageVariant, detailArgs(invocation.imageVariant));
    if (writesResult.signal) return writesResult.signal;
    const report = lastJsonLine(writesResult.stdout, (line) => line?.golden_image === 'writes');
    if (writesResult.error || writesResult.status !== 0 || !report) {
      process.stdout.write(`[functional-shard-write-guard] ${JSON.stringify({
        shard: shardName, invocation: invocationName, error: 'writes report failed',
      })}\n`);
      if (knownPolluters.enforced) failed = true;
      return null;
    }
    const violations = invocationViolations(report, invocation.matrixRows, writeAllowlist, knownPolluters);
    process.stdout.write(`[functional-shard-write-guard] ${JSON.stringify({
      shard: shardName,
      invocation: invocationName,
      cases: invocation.cases.map((ownedCase) => ownedCase.case),
      changedTables: report.changed_tables,
      scannedRows: report.scanned_rows,
      writesMs: report.writes_ms,
      violations,
      ...(report.details ? { details: report.details } : {}),
    })}\n`);
    if (knownPolluters.enforced && violations.some((violation) => !violation.known)) failed = true;
    return null;
  };
  timing('shard-setup', setupStartedAt);
  const buildResult = runImage('build');
  if (buildResult.signal) return { exitCode: 1, signal: buildResult.signal };
  if (buildResult.error || buildResult.status !== 0) {
    return { exitCode: 1, signal: null };
  }
  // The build leaves the job database equal to the ready image; any invocation, fixture or scenario
  // load afterwards may change it.
  let pristineVariant = 'ready';
  // The variant whose media the writable tree holds ('missing' and 'deploy' use the fixture's).
  let mediaVariant = 'ready';
  const mediaOf = (variant) => (variant === 'started' ? 'started' : 'ready');
  let startedImageBuilt = false;
  if (settledInvocations.length) {
    const settled = settleStartedImage();
    if (settled.signal) return { exitCode: 1, signal: settled.signal };
    pristineVariant = null;
    if (settled.ok) {
      startedImageBuilt = true;
      mediaVariant = 'started';
      for (const invocation of settledInvocations) invocation.imageVariant = 'started';
    } else {
      // Without a started image every invocation starts on ready, as before, on the fixture's media.
      failed = true;
      const mediaReadyResult = runMediaCheckpoint('restore');
      if (mediaReadyResult.signal) return { exitCode: 1, signal: mediaReadyResult.signal };
      if (mediaReadyResult.error || mediaReadyResult.status !== 0) return { exitCode: 1, signal: null };
    }
  }

  // The state an invocation starts from: its image variant (restored when the database may differ
  // from it, and always for a rerun) and the MusicBrainz fixture cases and scenario it loads on top.
  const prepareInvocation = (invocation, childEnv, { restoreImage }) => {
    if (restoreImage) {
      const restoreResult = runImage('restore', invocation.imageVariant);
      if (restoreResult.signal) return { signal: restoreResult.signal };
      if (restoreResult.error || restoreResult.status !== 0) return { ok: false };
    }
    for (const fixtureCase of invocation.fixtureCases) {
      const fixtureResult = spawnSyncFn(
        process.execPath,
        [musicbrainzFixturePath, `--case=${fixtureCase}`],
        {
          cwd: repoRoot,
          env: {
            ...checkpointEnv,
            ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL: databaseUrl,
          },
          stdio: 'inherit',
          windowsHide: true,
        },
      );
      if (fixtureResult.signal) return { signal: fixtureResult.signal };
      if (fixtureResult.error || fixtureResult.status !== 0) return { ok: false };
    }
    if (invocation.fixtureScenario) {
      const scenarioResult = spawnSyncFn(pythonExecutable, [
        path.join(repoRoot, 'scripts', 'ci', 'load-fixture-profile.py'),
        `--fixture-root=${sourceFixtureRoot}`, `--profile=${FUNCTIONAL_FIXTURE_PROFILE}`,
        `--database-url=${databaseUrl}`, `--scenario=${invocation.fixtureScenario}`,
      ], { cwd: repoRoot, env: childEnv, stdio: 'inherit', windowsHide: true });
      if (scenarioResult.signal) return { signal: scenarioResult.signal };
      if (scenarioResult.error || scenarioResult.status !== 0) return { ok: false };
    }
    return { ok: true };
  };
  // Runs an invocation's cases in a fresh Playwright process (its own app cold start), then reports the
  // tables and rows it wrote outside its cases' ownership.
  const runCases = (invocation, invocationName, childEnv) => {
    const testPaths = [...new Set(invocation.cases.map((ownedCase) => normalizeTestPath(ownedCase.test)))];
    const titlePattern = `(?:${invocation.cases.map((ownedCase) => regexEscape(ownedCase.case)).join('|')})${INLINE_TAGS}$`;
    const blobFile = path.join(blobRoot, `${invocationName}.zip`);
    // Diagnostics: every process of the invocation appends its wall-clock marks here (invocation-marks.cjs).
    const marksFile = path.join(marksRoot, `${invocationName}.jsonl`);
    const marksEnv = { [MARKS_FILE_ENV]: marksFile };
    fs.rmSync(marksFile, { force: true });
    markInvocation('runner-spawn', { env: marksEnv });
    const invocationStartedAt = performance.now();
    const result = spawnSyncFn(
      process.execPath,
      [
        runnerPath,
        'test',
        ...testPaths,
        '--grep',
        titlePattern,
        `--config=${invocation.config}`,
        `--project=${invocation.project}`,
        '--workers=1',
        '--browser=chrome',
        '--headless',
        `--real-app-port=${portBase}`,
        `--output=${path.join(outputRoot, invocationName)}`,
        '--retries=0',
      ],
      {
        cwd: repoRoot,
        env: {
          ...childEnv,
          PLAYWRIGHT_BLOB_OUTPUT_FILE: blobFile,
          PWTEST_CACHE_DIR: compileCacheRoot,
          NODE_COMPILE_CACHE: nodeCompileCacheRoot,
          // Database and media are restored before the next invocation and before a rerun, so what an only case
          // leaves is read by nobody: it need not start and rescan the app for a next one (libraryForNextCase.js).
          ...(invocation.cases.length === 1 ? { ALBUM_HAVEN_E2E_LAST_CASE: '1' } : {}),
          ...marksEnv,
        },
        stdio: 'inherit',
        windowsHide: true,
      },
    );
    markInvocation('runner-saw-exit', { env: marksEnv });
    timing('invocation', invocationStartedAt, {
      invocation: invocationName, cases: invocation.cases.length, variant: invocation.imageVariant,
    });
    // One line per invocation with every mark, once its guard is done (the last mark).
    const reportMarks = () => {
      markInvocation('guard-done', { env: marksEnv });
      const marks = readInvocationMarks(marksFile);
      if (marks) {
        process.stdout.write(`[functional-shard-timing] ${JSON.stringify({
          shard: shardName, phase: 'invocation-marks', invocation: invocationName, ...marks,
        })}\n`);
      }
    };
    // Run 50587190619: a wrapper that ended before Playwright's onBegin left no blob and no line naming
    // how it ended. Every invocation names its exit and which of its cases reached a result.
    const outcome = functionalCaseResults(blobFile, invocation.cases);
    process.stdout.write(`[functional-shard-invocation-result] ${JSON.stringify({
      shard: shardName,
      invocation: invocationName,
      ...invocationExit(result),
      blobPresent: outcome.reportPresent,
      cases: invocation.cases.length,
      casesWithResult: invocation.cases.length - outcome.withoutResult.length,
      casesWithoutResult: outcome.withoutResult.length,
    })}\n`);
    if (result.signal || result.status === PROCESS_CLEANUP_FAILURE_EXIT_CODE) {
      reportMarks();
      return { result, outcome };
    }
    // Report only, until each case's owned rows are declared (P9-CI-011): the application tables this
    // invocation, its fixture scenario and its app wrote since the clone.
    const touchedResult = runImage('touched');
    if (touchedResult.signal) {
      reportMarks();
      return { result: { signal: touchedResult.signal }, outcome };
    }
    const touched = lastJsonLine(touchedResult.stdout, (line) => line?.golden_image === 'touched');
    if (touchedResult.error || touchedResult.status !== 0 || !touched) {
      failed = true;
    } else {
      const ownership = unownedTableWrites(touched.tables, invocation.matrixRows, writeAllowlist);
      process.stdout.write(`[functional-shard-ownership] ${JSON.stringify({
        shard: shardName, invocation: invocationName, ...ownership,
      })}\n`);
      if (ownership.enforced && ownership.unowned.length) {
        failed = true;
        process.stderr.write(
          `functional-shards: ${invocation.cases.map((ownedCase) => ownedCase.case).join('; ')} `
          + `wrote rows they do not own: ${ownership.unowned.join(', ')}\n`,
        );
      }
    }
    const writesSignal = reportInvocationWrites(invocation, invocationName);
    reportMarks();
    return { result: writesSignal ? { signal: writesSignal } : result, outcome };
  };

  let invocationIndex = 0;
  let previousInvocation = null;
  execution: for (const wave of executionWaves) {
    for (const invocation of wave.invocations) {
      if (previousInvocation) {
        const mediaRestoreResult = runMediaCheckpoint('restore', previousInvocation, mediaVariant);
        if (mediaRestoreResult.signal) return { exitCode: 1, signal: mediaRestoreResult.signal };
        if (mediaRestoreResult.unowned) failed = true;
        if (mediaRestoreResult.error || mediaRestoreResult.status !== 0) {
          failed = true;
          break execution;
        }
      }
      if (mediaVariant !== mediaOf(invocation.imageVariant)) {
        mediaVariant = mediaOf(invocation.imageVariant);
        const mediaSwitchResult = runMediaCheckpoint('restore', null, mediaVariant);
        if (mediaSwitchResult.signal) return { exitCode: 1, signal: mediaSwitchResult.signal };
        if (mediaSwitchResult.error || mediaSwitchResult.status !== 0) {
          failed = true;
          break execution;
        }
      }
      previousInvocation = invocation;
      invocationIndex += 1;
      const invocationName = [
        `wave-${String(wave.wave).padStart(2, '0')}`,
        String(invocationIndex).padStart(2, '0'),
        path.basename(invocation.config).replace(/[^a-z0-9]+/gi, '-'),
      ].join('-');
      const childEnv = appChildEnv(invocation.imageVariant);
      if (invocation.fixtureCases.length) {
        childEnv.MUSICBRAINZ_ENRICHMENT_ENABLED = '1';
        childEnv.MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED = '1';
      }
      if (invocation.fixtureCases.some((caseName) => caseName.startsWith('FTC-MBID-001 '))) {
        childEnv.ALBUM_HAVEN_E2E_MUSICBRAINZ_HYDRATION_HOLD = '1';
      }
      Object.assign(childEnv, invocation.appEnvironment || {});
      for (const key of OWNER_RUNTIME_ENV_KEYS) childEnv[key] = '';
      if (invocation.config === 'playwright.lastfm-auto-timezone.config.js') {
        childEnv.ALBUM_HAVEN_E2E_LASTFM_TIMEZONE_MODE = 'blank';
      }
      const prepared = prepareInvocation(invocation, childEnv, {
        restoreImage: pristineVariant !== invocation.imageVariant,
      });
      pristineVariant = null;
      if (prepared.signal) return { exitCode: 1, signal: prepared.signal };
      if (!prepared.ok) {
        failed = true;
        break execution;
      }
      // A case never retries inside its invocation, where the retry would start from the failed
      // attempt's state: a failed case reruns below, once, from the state its invocation started from.
      const { result, outcome } = runCases(invocation, invocationName, childEnv);
      if (result.signal) return { exitCode: 1, signal: result.signal };
      if (result.status === PROCESS_CLEANUP_FAILURE_EXIT_CODE) {
        return { exitCode: PROCESS_CLEANUP_FAILURE_EXIT_CODE, signal: null };
      }
      if (!result.error && result.status === 0) continue;
      failed = true;
      const failedCases = outcome.failed;
      // A case with no result is named, not rerun: the once-only rerun is for a recorded failure.
      const exited = describeInvocationExit(invocationExit(result));
      const noResult = outcome.withoutResult.map((ownedCase) => ({
        case: ownedCase.case,
        reason: `no-result: ${outcome.reportPresent ? 'no test end' : 'no blob report'}, invocation exited ${exited}`,
      }));
      for (const { case: caseName, reason } of noResult) process.stderr.write(`functional-shards: ${caseName}: ${reason}\n`);
      process.stdout.write(`[functional-shard-rerun] ${JSON.stringify({
        shard: shardName, invocation: invocationName, cases: failedCases.map((ownedCase) => ownedCase.case), noResult,
        // The failed attempt is not traced: its log, stack and screenshots (baseFixtures.js testArtifacts) are
        // attachments inside this invocation's blob report. Evidence written on a developer's machine can hold
        // that machine's folder paths: never paste or upload it into a pull request or an issue.
        ...(outcome.reportPresent ? {
          evidence: rerunEvidence({ invocation: invocationName, shard: shardName, job: options.job, attempt: options.runAttempt }),
        } : {}),
      })}\n`);
      if (!failedCases.length) continue;
      // The failed cases' retry, from the state their invocation started from: the media restore charges
      // the failed attempt's media writes, then the image variant, fixture cases and scenario are
      // restored, and the cases run once more, traced (playwright-trace-options.cjs). The shard fails
      // either way, as failOnFlakyTests fails a pass on Playwright's own retry.
      const mediaRestoreResult = runMediaCheckpoint('restore', invocation, mediaVariant);
      if (mediaRestoreResult.signal) return { exitCode: 1, signal: mediaRestoreResult.signal };
      if (mediaRestoreResult.error || mediaRestoreResult.status !== 0) break execution;
      const rerunInvocation = {
        ...invocation,
        cases: failedCases,
        matrixRows: failedCases.map((ownedCase) => invocation.matrixRows[invocation.cases.indexOf(ownedCase)]),
      };
      previousInvocation = rerunInvocation;
      const rerunPrepared = prepareInvocation(invocation, childEnv, { restoreImage: true });
      if (rerunPrepared.signal) return { exitCode: 1, signal: rerunPrepared.signal };
      if (!rerunPrepared.ok) break execution;
      const rerun = runCases(rerunInvocation, `${invocationName}-retry`, {
        ...childEnv, ALBUM_HAVEN_E2E_TRACE_RERUN: '1',
      }).result;
      if (rerun.signal) return { exitCode: 1, signal: rerun.signal };
      if (rerun.status === PROCESS_CLEANUP_FAILURE_EXIT_CODE) {
        return { exitCode: PROCESS_CLEANUP_FAILURE_EXIT_CODE, signal: null };
      }
    }
  }
  const mediaRestoreResult = runMediaCheckpoint('restore', previousInvocation, mediaVariant);
  if (mediaRestoreResult.signal) return { exitCode: 1, signal: mediaRestoreResult.signal };
  if (mediaRestoreResult.unowned || mediaRestoreResult.error || mediaRestoreResult.status !== 0) failed = true;
  if (startedImageBuilt) {
    // After every restore of the shard, whichever image its last invocation used: the started image's
    // playback cache rows still match their files' size and modified time, so no case rebuilds them
    // (functional-golden-image.py stale_playback_caches).
    if (mediaVariant !== 'started') {
      const mediaStartedResult = runMediaCheckpoint('restore', null, 'started');
      if (mediaStartedResult.signal) return { exitCode: 1, signal: mediaStartedResult.signal };
      if (mediaStartedResult.error || mediaStartedResult.status !== 0) failed = true;
      mediaVariant = 'started';
    }
    const startedResult = runImage('restore', 'started');
    if (startedResult.signal) return { exitCode: 1, signal: startedResult.signal };
    const cachesResult = startedResult.error || startedResult.status !== 0 ? startedResult : runImage('playback-caches');
    if (cachesResult.signal) return { exitCode: 1, signal: cachesResult.signal };
    if (cachesResult.error || cachesResult.status !== 0) failed = true;
  }
  if (mediaVariant !== 'ready') {
    const mediaReadyResult = runMediaCheckpoint('restore');
    if (mediaReadyResult.signal) return { exitCode: 1, signal: mediaReadyResult.signal };
    if (mediaReadyResult.error || mediaReadyResult.status !== 0) failed = true;
  }
  const restoreResult = runImage('restore', 'ready');
  if (restoreResult.signal) return { exitCode: 1, signal: restoreResult.signal };
  if (restoreResult.error || restoreResult.status !== 0) failed = true;
  const mediaVerifyResult = runMediaCheckpoint('verify');
  if (mediaVerifyResult.signal) return { exitCode: 1, signal: mediaVerifyResult.signal };
  if (mediaVerifyResult.error || mediaVerifyResult.status !== 0) failed = true;
  const verifyResult = runImage('verify');
  if (verifyResult.signal) return { exitCode: 1, signal: verifyResult.signal };
  if (verifyResult.error || verifyResult.status !== 0) failed = true;
  return { exitCode: failed ? 1 : 0, signal: null };
}

// An invocation starts on the settled image ('started') only when its app starts exactly as the
// runner's settle-only start did (default config and project, no app environment, fixture scenario,
// MusicBrainz fixture or cover-miss seeding) and none of its cases asserts the first start
// (firstStartCases, a reviewed list). Those keep the unsettled 'ready' image in invocations of their
// own, and 'missing' stays as it is. A case that restarts the app starts settled: a restart on a
// settled image writes nothing new.
function startsSettled(invocation, firstStartCases) {
  return invocation.imageVariant === 'ready'
    && invocation.config === 'playwright.config.js'
    && invocation.project === 'functional'
    && !invocation.appEnvironment
    && !invocation.fixtureScenario
    && !(invocation.fixtureCases || []).length
    && !invocation.cases.some((ownedCase) => (
      firstStartCases.has(ownedCase.case) || SEED_ALL_COVER_MISSES_SPEC.test(String(ownedCase.test || ''))
    ));
}

function filterFunctionalShardCases(shard, focusedCases = []) {
  const requestedCases = [...new Set(
    (Array.isArray(focusedCases) ? focusedCases : [])
      .map((value) => String(value || '').trim())
      .filter(Boolean),
  )];
  if (requestedCases.length === 0) return shard;
  const requestedSet = new Set(requestedCases);
  const ownedCases = new Set(
    (shard.invocations || []).flatMap((invocation) => (
      (invocation.cases || []).map((ownedCase) => String(ownedCase.case || '').trim())
    )),
  );
  for (const requestedCase of requestedCases) {
    if (!ownedCases.has(requestedCase)) {
      throw new Error(
        `Focused case ${requestedCase} is not owned by functional shard ${shard.name}.`,
      );
    }
  }
  return {
    ...shard,
    invocations: (shard.invocations || [])
      .map((invocation) => ({
        ...invocation,
        cases: (invocation.cases || []).filter((ownedCase) => (
          requestedSet.has(String(ownedCase.case || '').trim())
        )),
      }))
      .filter((invocation) => invocation.cases.length > 0),
  };
}

function selectFunctionalCases(contract, { exactCases = [], areas = [], suites = [] } = {}) {
  const requestedCases = new Set(exactCases.map((value) => String(value || '').trim()).filter(Boolean));
  const requestedAreas = new Set(areas.map((value) => String(value || '').trim()).filter(Boolean));
  const requestedSuites = new Set(suites.map((value) => String(value || '').trim()).filter(Boolean));
  for (const suite of requestedSuites) {
    if (!Object.hasOwn(FUNCTIONAL_SUITES, suite)) throw new Error(`Unknown functional suite: ${suite}`);
  }
  const matchesCase = (title) => [...requestedCases].some((selector) => (
    title === selector || title.startsWith(`${selector} `)
  ));
  const matches = (ownedCase) => (
    matchesCase(String(ownedCase.case || '').trim())
    || functionalCaseAreas(ownedCase).some((area) => requestedAreas.has(area))
    || requestedSuites.has(ownedCase.suite)
  );
  // A run's lanes (a plan's), or the registry's cases as one lane.
  const lanes = contract.shards || [{ name: 'registry', invocations: [{ cases: contract.cases || [] }] }];
  const shards = lanes.map((shard) => ({
    ...shard,
    invocations: (shard.invocations || []).map((invocation) => ({
      ...invocation,
      cases: (invocation.cases || []).filter(matches),
    })).filter((invocation) => invocation.cases.length > 0),
  })).filter((shard) => shard.invocations.length > 0);
  const selectedCases = shards.flatMap((shard) => shard.invocations)
    .flatMap((invocation) => invocation.cases);
  if ((requestedCases.size || requestedAreas.size || requestedSuites.size) && !selectedCases.length) {
    throw new Error('Focused functional selection did not match any owned case.');
  }
  for (const selector of requestedCases) {
    const matches = selectedCases.filter((ownedCase) => (
      ownedCase.case === selector || ownedCase.case.startsWith(`${selector} `)
    ));
    // A case id selects every title that carries it (one case can have a title per variant), as the heavy-gates
    // dispatch helper does; a title selects itself alone.
    const caseId = /^FTC-[A-Z0-9]+(?:-[A-Z0-9]+)*$/.test(selector);
    if (caseId ? matches.length === 0 : matches.length !== 1) {
      throw new Error(`Focused case selector ${selector} matched ${matches.length} owned cases; expected ${caseId ? 'at least one' : 'exactly one'}.`);
    }
  }
  return { shards, selectedCases };
}

// Where a failed first attempt's attachments are: blobs are uploaded a lane, and a job runs two lanes under a name
// of its own, so the line names the lane's artifact and the job a reader is looking at.
function rerunEvidence({ invocation, shard, job, attempt }) {
  return `${invocation}.zip (report.jsonl) in artifact functional-blob-${shard}-${attempt || '<run attempt>'}`
    + (job ? `, a lane of job ${job}` : '');
}

// The job of the run's plan that runs a lane (shardsForRun has checked the plan's hash).
function planJobOf(argv, lane) {
  const plan = argv.find((argument) => String(argument).startsWith('--plan='))?.slice('--plan='.length);
  return JSON.parse(fs.readFileSync(plan, 'utf8')).jobs
    .find((job) => job.suite === 'functional' && job.lanes.some((candidate) => candidate.name === lane))?.name;
}

// The lanes a --run-shard runs from: those of the run's plan (--plan, checked against --plan-sha256). There is no
// other list of lanes.
function shardsForRun(argv) {
  const value = (name) => argv.find((argument) => String(argument).startsWith(`--${name}=`))?.slice(name.length + 3);
  const plan = value('plan');
  if (!plan) throw new Error('--run-shard runs a lane of the run\'s plan: add --plan=<ci-plan.json> and --plan-sha256=<its hash>');
  return require('./plan-functional-suite.cjs').readPlanLanes(plan, value('plan-sha256'));
}

function main(argv = process.argv.slice(2)) {
  const repoRoot = path.resolve(path.join(__dirname, '..', '..'));
  const contractPath = path.join(repoRoot, 'tests', 'ci', 'functional-shards.json');
  const contract = JSON.parse(fs.readFileSync(contractPath, 'utf8'));
  // A lane's run times its own discovery and registry check (the lane-start window); a bare validation prints nothing.
  const laneName = argv.find((argument) => String(argument).startsWith('--run-shard='))?.slice('--run-shard='.length);
  const laneTiming = laneName ? (phase, startedAt, fields) => writeTiming(laneName, phase, startedAt, fields) : () => {};
  const discoveryStartedAt = performance.now();
  const discovered = discoverFunctionalCases({ repoRoot });
  laneTiming('discovery', discoveryStartedAt, { configs: EXPECTED_CONFIGS.length });
  const checkStartedAt = performance.now();
  const errors = validateFunctionalShardContract(contract, discovered, loadFunctionalCaseMatrix(repoRoot), { repoRoot });
  laneTiming('registry-check', checkStartedAt);
  if (errors.length > 0) {
    for (const error of errors) process.stderr.write(`functional-shards: ${error}\n`);
    return 1;
  }
  const shardArgument = argv.find((argument) => String(argument).startsWith('--run-shard='));
  if (shardArgument) {
    const runContract = { ...contract, shards: shardsForRun(argv) };
    let focusedCases = argv
      .filter((argument) => String(argument).startsWith('--run-case='))
      .map((argument) => String(argument).slice('--run-case='.length));
    const focusedAreas = argv
      .filter((argument) => String(argument).startsWith('--run-area='))
      .map((argument) => String(argument).slice('--run-area='.length));
    const focusedSuites = argv
      .filter((argument) => String(argument).startsWith('--run-suite='))
      .map((argument) => String(argument).slice('--run-suite='.length));
    if (focusedCases.length || focusedAreas.length || focusedSuites.length) {
      const selected = selectFunctionalCases(runContract, {
        exactCases: focusedCases,
        areas: focusedAreas,
        suites: focusedSuites,
      });
      const selectedShard = selected.shards.find((shard) => (
        shard.name === shardArgument.slice('--run-shard='.length)
      ));
      const shardCaseNames = (selectedShard?.invocations || []).flatMap((invocation) => (
        invocation.cases.map((ownedCase) => ownedCase.case)
      ));
      // An exact-only selection must be owned here; with a suite or area beside it, another
      // shard may own the exact case while this one runs its share of the suite or area.
      const exactOnly = !focusedAreas.length && !focusedSuites.length;
      if (!selectedShard || (exactOnly && focusedCases.some((selector) => !shardCaseNames.some((caseName) => (
        caseName === String(selector).trim() || caseName.startsWith(`${String(selector).trim()} `)
      ))))) {
        throw new Error(`Focused selection contains cases not owned by functional shard ${shardArgument.slice('--run-shard='.length)}.`);
      }
      focusedCases = shardCaseNames;
    }
    const result = runFunctionalShard(runContract, shardArgument.slice('--run-shard='.length), {
      repoRoot,
      focusedCases,
      job: planJobOf(argv, shardArgument.slice('--run-shard='.length)),
      runAttempt: process.env.GITHUB_RUN_ATTEMPT,
    });
    if (result.signal) {
      process.kill(process.pid, result.signal);
      return 1;
    }
    return result.exitCode;
  }
  if (argv.includes('--list')) {
    process.stdout.write(`${JSON.stringify({
      schemaVersion: 1,
      cases: discovered.length,
      suites: Object.fromEntries(Object.keys(FUNCTIONAL_SUITES).map((suite) => [
        suite,
        contract.cases.filter((ownedCase) => ownedCase.suite === suite).length,
      ])),
    })}\n`);
  }
  return 0;
}

module.exports = {
  EXPECTED_CONFIGS,
  FUNCTIONAL_CASE_COUNT,
  FUNCTIONAL_SUITES,
  assertRunnerTempChild,
  functionalCaseAreas,
  functionalInvocationGroups,
  discoverFunctionalCases,
  executionWavesForShard,
  functionalCaseResults,
  writeTiming,
  filterFunctionalShardCases,
  selectFunctionalCases,
  parseListOutput,
  unownedMediaChanges,
  unownedTableWrites,
  runFunctionalShard,
  startsSettled,
  settleProvingShard,
  loadFirstStartCases,
  registryOrderErrors,
  shardsForRun,
  validateFunctionalShardContract,
  planJobOf,
  rerunEvidence,
};

if (require.main === module) {
  process.exitCode = main();
}
