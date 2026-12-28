const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequire } = require('node:module');
const { readPrGates } = require('../../scripts/ci/workflow-source.cjs');
const { FUNCTIONAL_CASE_COUNT } = require('../../scripts/ci/validate-functional-shards.cjs');
const { PERFORMANCE_PROFILES } = require('../../scripts/ci/resolve-ci-shard.cjs');
// A complete run selects every target of every profile; the planner (scripts/ci/plan-ci.cjs) makes the jobs.
const ALL_PERFORMANCE = Object.fromEntries(Object.entries(PERFORMANCE_PROFILES).map(([profile, config]) => [profile, config.targets]));

const classifierPath = path.resolve(__dirname, '..', '..', 'scripts', 'ci', 'classify-pr-review-scope.cjs');
const {
  CHANGE_CLASSES,
  MERGE_CANDIDATE_LABEL,
  TEST_JOBS,
  classifyChangePaths,
  isCiControlLabel,
  selectCiJobs,
  selectClassJobs,
  selectPipelineTier,
} = require(path.resolve(__dirname, '..', '..', 'scripts', 'ci', 'pipeline-change-class.cjs'));
const {
  classifyPipelineLabels,
  classifyReviewScope,
  changesAndroidJobs,
  isAndroidPath,
  isUsableBaseline,
  isDocumentationPath,
  parseFocusedE2eRequest,
  parseNumstat,
  selectReviewDiffBase,
} = require(classifierPath);

test('forced full review classifies the complete PR delta', () => {
  assert.equal(selectReviewDiffBase({ action: 'synchronize', baseSha: 'base', lastReviewedSha: 'reviewed', forceFullReview: true }), 'base');
  assert.equal(selectReviewDiffBase({ action: 'synchronize', baseSha: 'base', lastReviewedSha: 'reviewed' }), 'reviewed');
});

test('focused E2E request parses exact cases and supported product areas', () => {
  const body = [
    'Repair notes.',
    '<!-- album-haven-focused-e2e:{"exactCases":["FTC-UTIL-PROBLEMS-007"],"areas":["problematic-files"]} -->',
  ].join('\n');
  assert.deepEqual(parseFocusedE2eRequest(body), {
    exactCases: ['FTC-UTIL-PROBLEMS-007'],
    areas: ['problematic-files'],
    performanceTargets: [],
    promotion: null,
  });
  assert.deepEqual(parseFocusedE2eRequest(
    '<!-- album-haven-focused-e2e:{"exactCases":["FTC-X"],"areas":["playback"],"promotion":{"stage":"related","headSha":"1111111111111111111111111111111111111111"}} -->',
  ).promotion, {
    stage: 'related',
    headSha: '1111111111111111111111111111111111111111',
  });
  assert.throws(
    () => parseFocusedE2eRequest('<!-- album-haven-focused-e2e:{"exactCases":[],"areas":["unknown"]} -->'),
    /unsupported focused E2E area/i,
  );
  assert.throws(
    () => parseFocusedE2eRequest(`${body}\n${body}`),
    /exactly one marker/i,
  );
  const oversized = `<!-- album-haven-focused-e2e:{"exactCases":["FTC-X"],"areas":["${'x'.repeat(4097)}"]} -->`;
  assert.throws(() => parseFocusedE2eRequest(oversized), /exceeds 4096/i);
  assert.throws(
    () => parseFocusedE2eRequest('<!-- album-haven-focused-e2e:{"exactCases":["FTC-X"],"areas":["playback"],"promotion":{"stage":"related","headSha":"stale"}} -->'),
    /promotion head/i,
  );
});

test('focused E2E request accepts exact performance targets and rejects unknown targets', () => {
  assert.deepEqual(parseFocusedE2eRequest(
    '<!-- album-haven-focused-e2e:{"performanceTargets":["scan-cached"]} -->',
  ), {
    exactCases: [],
    areas: [],
    performanceTargets: ['scan-cached'],
    promotion: null,
  });
  assert.throws(
    () => parseFocusedE2eRequest(
      '<!-- album-haven-focused-e2e:{"performanceTargets":["scan-unknown"]} -->',
    ),
    /unsupported focused performance target/i,
  );
});

test('successful baseline must exist and be an ancestor of the current head', () => {
  const calls = [];
  assert.equal(isUsableBaseline('reviewed', 'head', (...args) => calls.push(args)), true);
  assert.deepEqual(calls.map(([, args]) => args), [
    ['cat-file', '-e', 'reviewed^{commit}'],
    ['merge-base', '--is-ancestor', 'reviewed', 'head'],
  ]);

  assert.equal(isUsableBaseline('divergent', 'head', (_git, args) => {
    if (args[0] === 'merge-base') throw new Error('not an ancestor');
  }), false);
});

test('documentation paths exclude docs and root Markdown but keep functional Markdown', () => {
  assert.equal(isDocumentationPath('docs/guide/setup.md'), true);
  assert.equal(isDocumentationPath('docs/future-feature-plans/foobar-reference-assets/how-to-modal-copy.md'), true);
  assert.equal(isDocumentationPath('docs/future-feature-plans/foobar-reference-assets/text-tools-standard-preset.txt'), true);
  assert.equal(isDocumentationPath('README.md'), true);
  assert.equal(isDocumentationPath('CHANGELOG.MD'), true);
  assert.equal(isDocumentationPath('.github/codex/prompts/review.md'), false);
  assert.equal(isDocumentationPath('music_app/routes/api.py'), false);
});

for (const filename of [
  'backup_foobar_db.ps1',
  'register_foobar_db_task.ps1',
  'export_text_tools_stats.py',
]) {
  for (const [lastReviewedSha, expectedMode] of [['', 'full'], ['reviewed', 'incremental']]) {
    test(`downloadable Foobar ${filename} selects ${expectedMode} review`, () => {
      const result = classifyReviewScope({
        action: 'synchronize',
        baseSha: 'base',
        lastReviewedSha,
        headSha: 'head',
        numstat: `4\t1\tdocs/future-feature-plans/foobar-reference-assets/${filename}\n100\t50\tdocs/guide.md\n`,
      });
      assert.deepEqual(result, {
        mode: expectedMode,
        baseSha: lastReviewedSha || 'base',
        headSha: 'head',
        functionalChange: true,
        functionalLines: 5,
        hasBinaryFunctionalChange: false,
      });
    });
  }
}

test('numstat parsing identifies line counts and binary files', () => {
  assert.deepEqual(parseNumstat('10\t4\tmusic_app/a.py\n-\t-\tmusic_app/logo.png\n'), [
    { additions: 10, deletions: 4, binary: false, path: 'music_app/a.py' },
    { additions: 0, deletions: 0, binary: true, path: 'music_app/logo.png' },
  ]);
});

test('documentation-only synchronize range skips reviews after a successful baseline', () => {
  assert.deepEqual(classifyReviewScope({
    action: 'synchronize',
    baseSha: 'base',
    lastReviewedSha: 'reviewed',
    headSha: 'head',
    numstat: '12\t3\tdocs/review.md\n1\t1\tREADME.md\n',
  }), {
    mode: 'none',
    baseSha: 'reviewed',
    headSha: 'head',
    functionalChange: false,
    functionalLines: 0,
    hasBinaryFunctionalChange: false,
  });
});

test('a synchronize event without a successful review baseline reviews functional changes but skips documentation-only changes', () => {
  for (const [numstat, expectedMode] of [
    ['4\t1\tdocs/review.md\n', 'none'],
    ['1\t0\tmusic_app/change.py\n', 'full'],
  ]) {
    const result = classifyReviewScope({
      action: 'synchronize',
      baseSha: 'base',
      lastReviewedSha: '',
      headSha: 'head',
      numstat,
    });
    assert.equal(result.mode, expectedMode);
    assert.equal(result.baseSha, expectedMode === 'full' ? 'base' : 'base');
  }
});

for (const [lines, expectedMode] of [[249, 'incremental'], [250, 'full'], [251, 'full']]) {
  test(`${lines} functional lines select ${expectedMode} mode on synchronize`, () => {
    const result = classifyReviewScope({
      action: 'synchronize',
      baseSha: 'base',
      lastReviewedSha: 'reviewed',
      headSha: 'head',
      numstat: `${lines}\t0\tmusic_app/change.py\n4\t2\tdocs/note.md\n`,
    });
    assert.equal(result.mode, expectedMode);
    assert.equal(result.functionalLines, lines);
    assert.equal(result.baseSha, expectedMode === 'incremental' ? 'reviewed' : 'base');
  });
}

test('binary functional changes force a whole-PR review', () => {
  const result = classifyReviewScope({
    action: 'synchronize',
    baseSha: 'base',
    lastReviewedSha: 'reviewed',
    headSha: 'head',
    numstat: '-\t-\tmusic_app/static/icon.png\n',
  });
  assert.equal(result.mode, 'full');
  assert.equal(result.baseSha, 'base');
  assert.equal(result.hasBinaryFunctionalChange, true);
});

test('non-synchronize functional events review the whole PR', () => {
  for (const action of ['opened', 'reopened', 'ready_for_review']) {
    const result = classifyReviewScope({
      action,
      baseSha: 'base',
      lastReviewedSha: 'reviewed',
      headSha: 'head',
      numstat: '1\t0\tmusic_app/change.py\n',
    });
    assert.equal(result.mode, 'full');
    assert.equal(result.baseSha, 'base');
  }
});

test('mixed documentation and functional changes count only functional lines', () => {
  const result = classifyReviewScope({
    action: 'synchronize',
    baseSha: 'base',
    lastReviewedSha: 'reviewed',
    headSha: 'head',
    numstat: '100\t50\tdocs/large.md\n10\t5\t.github/codex/prompts/review.md\n',
  });
  assert.equal(result.mode, 'incremental');
  assert.equal(result.functionalLines, 15);
});

test('full-review label forces a whole-PR review only when functional changes exist', () => {
  assert.equal(classifyReviewScope({
    action: 'synchronize',
    baseSha: 'base',
    lastReviewedSha: 'reviewed',
    headSha: 'head',
    numstat: '1\t0\tmusic_app/change.py\n',
    forceFullReview: true,
  }).mode, 'full');
  assert.equal(classifyReviewScope({
    action: 'synchronize',
    baseSha: 'base',
    lastReviewedSha: 'reviewed',
    headSha: 'head',
    numstat: '1\t0\tdocs/release.md\n',
    forceFullReview: true,
  }).mode, 'none');
});

test('focused E2E labels select only named functional suites, Phase 7 targets, and performance profiles', () => {
  assert.deepEqual(classifyPipelineLabels([
    'ci:focused-e2e',
    'ci:e2e:gallery-search-visual',
    'ci:e2e:phase7-auth',
    'ci:e2e-performance:playback-media',
    'unrelated-label',
  ]), {
    pipelineMode: 'focused-e2e',
    focusedStage: 'exact',
    focusedExactCases: [],
    focusedAreas: [],
    focusedPerformanceTargets: [],
    forceFullReview: false,
    focusedFunctionalSuites: ['gallery-search-visual'],
    focusedPhase7Targets: ['phase7-auth'],
    focusedPerformanceProfiles: ['playback-media'],
  });
});

test('functional family labels select their suites, not physical shards', () => {
  assert.deepEqual(classifyPipelineLabels([
    'ci:focused-e2e',
    'ci:e2e:cover-providers',
    'ci:e2e:playback-utilities',
  ]).focusedFunctionalSuites, ['cover-providers', 'playback-utilities']);
});

test('an exact performance target selects no profile label, so it runs alone', () => {
  const request = parseFocusedE2eRequest(
    '<!-- album-haven-focused-e2e:{"performanceTargets":["scan-cached"]} -->',
  );
  const result = classifyPipelineLabels(['ci:focused-e2e'], request);
  assert.equal(result.focusedStage, 'exact');
  assert.deepEqual(result.focusedPerformanceTargets, ['scan-cached']);
  assert.deepEqual(result.focusedPerformanceProfiles, []);
});

test('a Phase 7 target accepts exact FTC cases without a functional area', () => {
  const request = parseFocusedE2eRequest(
    '<!-- album-haven-focused-e2e:{"exactCases":["FTC-PERMISSIONS-009"]} -->',
  );
  const result = classifyPipelineLabels(
    ['ci:focused-e2e', 'ci:e2e:phase7-admin'],
    request,
  );
  assert.equal(result.focusedStage, 'exact');
  assert.deepEqual(result.focusedExactCases, ['FTC-PERMISSIONS-009']);
  assert.deepEqual(result.focusedAreas, []);
  assert.deepEqual(result.focusedPhase7Targets, ['phase7-admin']);
});

test('focused E2E mode requires a supported target and rejects misspelled target labels', () => {
  assert.throws(
    () => classifyPipelineLabels(['ci:focused-e2e']),
    /at least one supported target label/,
  );
  assert.throws(
    () => classifyPipelineLabels(['ci:focused-e2e', 'ci:e2e:playbak-utilities']),
    /Unsupported focused E2E target label/,
  );
});

test('focused E2E promotion is bound to the current head and resets safely on a new head', () => {
  const request = {
    exactCases: ['FTC-UTIL-PROBLEMS-007'],
    areas: ['problematic-files'],
    promotion: {
      stage: 'related',
      headSha: '1111111111111111111111111111111111111111',
    },
  };
  const exact = classifyPipelineLabels(['ci:focused-e2e'], request);
  assert.equal(exact.focusedStage, 'exact');
  assert.deepEqual(exact.focusedExactCases, request.exactCases);
  const related = classifyPipelineLabels(
    ['ci:focused-e2e', 'ci:focused-related'],
    request,
    'labeled',
    request.promotion.headSha,
  );
  assert.equal(related.focusedStage, 'related');
  assert.deepEqual(related.focusedAreas, request.areas);

  const newHead = classifyPipelineLabels(
    ['ci:focused-e2e', 'ci:focused-related'],
    request,
    'synchronize',
    '2222222222222222222222222222222222222222',
  );
  assert.equal(newHead.focusedStage, 'exact');
  assert.deepEqual(newHead.focusedExactCases, request.exactCases);

  const fullRequest = {
    ...request,
    promotion: { stage: 'full', headSha: request.promotion.headSha },
  };
  assert.equal(classifyPipelineLabels(
    ['ci:full-review'], fullRequest, 'labeled', request.promotion.headSha,
  ).pipelineMode, 'focused-e2e');
  assert.equal(classifyPipelineLabels(
    ['ci:full-review'], fullRequest, 'synchronize', request.promotion.headSha,
  ).pipelineMode, 'full');
  const racedFull = classifyPipelineLabels(
    ['ci:full-review'], fullRequest, 'synchronize', '2222222222222222222222222222222222222222',
  );
  assert.equal(racedFull.pipelineMode, 'focused-e2e');
  assert.equal(racedFull.focusedStage, 'exact');
});

test('full mode is the default and accepts the explicit full-review label', () => {
  assert.deepEqual(classifyPipelineLabels([]), {
    pipelineMode: 'full',
    focusedStage: 'full',
    focusedExactCases: [],
    focusedAreas: [],
    focusedPerformanceTargets: [],
    forceFullReview: false,
    focusedFunctionalSuites: [],
    focusedPhase7Targets: [],
    focusedPerformanceProfiles: [],
  });
  assert.equal(classifyPipelineLabels(['ci:full-review']).forceFullReview, true);
});

for (const forceFull of [false, true]) {
  test(`whole-PR classification excludes advanced-base changes (forced=${forceFull})`, () => {
    const fs = require('node:fs'), os = require('node:os');
    const { execFileSync, spawnSync } = require('node:child_process');
    const fixture = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-review-base-'));
    const git = (...args) => execFileSync('git', args, { cwd: fixture, encoding: 'utf8', windowsHide: true }).trim();
    try {
      git('init', '-q'); git('config', 'user.name', 'Fixture'); git('config', 'user.email', 'fixture@example.invalid');
      fs.writeFileSync(path.join(fixture, 'base.txt'), 'common\n'); git('add', '.'); git('commit', '-qm', 'common');
      const common = git('rev-parse', 'HEAD');
      git('checkout', '-qb', 'feature'); fs.writeFileSync(path.join(fixture, 'README.md'), 'docs only\n');
      git('add', '.'); git('commit', '-qm', 'documentation'); const head = git('rev-parse', 'HEAD');
      git('checkout', '-qb', 'advanced-base', common); fs.writeFileSync(path.join(fixture, 'runtime.js'), 'new base feature\n');
      git('add', '.'); git('commit', '-qm', 'base feature'); const base = git('rev-parse', 'HEAD');
      const result = spawnSync(process.execPath, [classifierPath], { cwd: fixture, encoding: 'utf8', windowsHide: true,
        env: { ...process.env, PR_EVENT_ACTION: 'synchronize', PR_BASE_SHA: base, PR_HEAD_SHA: head,
          PR_LAST_REVIEWED_SHA: '', PR_BODY: '', PR_LABELS_JSON: JSON.stringify(forceFull ? ['ci:full-review'] : []),
          GITHUB_OUTPUT: path.join(fixture, 'outputs.txt') } });
      assert.equal(result.status, 0, result.stderr);
      const scope = JSON.parse(result.stdout);
      assert.equal(scope.mode, 'none'); assert.equal(scope.functionalChange, false);
      assert.equal(scope.functionalLines, 0); assert.equal(scope.baseSha, base);
    } finally { fs.rmSync(fixture, { recursive: true, force: true }); }
  });
}

test('Android paths cover native and hybrid playback owners, shared fixtures, Android tests and release bumps only', () => {
  for (const filePath of [
    'version.py', 'apps/android-shell/app/build.gradle.kts', 'apps/android-shell/gradle/libs.versions.toml',
    'apps\\android-shell\\app\\src\\main\\java\\Shell.kt', 'packages/native/native-media/android/Engine.kt',
    'tests/fixtures/android-bridge/v1.json', 'tests/fixtures/android-bridge/stable-shells.json',
    'tests/fixtures/listen-sessions-v1.json', 'tests/fixtures/playback-protocol-v1.json',
    'scripts/ci/android-update-e2e.py', 'tests/py/test_playback_decoder_conformance.py',
    'music_app/static/js/runtime/android-bridge-client.js',
    'music_app/static/js/runtime/playback-engine.js',
    'music_app/static/js/runtime/player-browser-playback-integration.js',
    'music_app/static/js/runtime/player-streaming-engine.js',
    'music_app/static/js/runtime/player-state-persistence-helpers.js',
    'scripts/ci/classify-pr-review-scope.cjs',
    'tests/e2e/android-handover/phoneWebHandover.spec.js', 'playwright.android-handover.config.js',
    'scripts/ci/android-real-server-e2e.sh', 'scripts/ci/make-test-server-certificate.sh',
    'scripts/ci/check-release-network-security.sh',
    // Server claim, handover, playback route and listen-write owners the phone's real-server cases drive.
    'music_app/services/playback_claims_postgres.py', 'music_app/services/playback_handover.py',
    'music_app/routes/playback_control_asgi.py', 'music_app/routes/playback_stream_asgi.py',
    'music_app/services/lastfm_sync_bridge.py',
  ]) assert.equal(isAndroidPath(filePath), true, filePath);
  for (const filePath of [
    'apps/android-shell/README.md', 'docs/android-update-artifacts.md',
    'music_app/static/js/runtime/utility-renderers-and-actions.js',
    'music_app/routes/playback_notes.md', 'music_app/services/playback_io.py',
    'tests/e2e/support/phase7AuthApp.py', 'tests/e2e/support/phase7PlaybackFixture.py',
    'tests/fixtures/android-attestation/akita-tee-ec.pem', 'apps/android-shell-other/x.kt', '.github/workflows/pr-gates.yml',
    '.github/workflows/android-promote.yml', 'docs/version.py', 'CHANGELOG.md', 'README.md',
  ]) assert.equal(isAndroidPath(filePath), false, filePath);
});

const repoRoot = path.resolve(__dirname, '..', '..');

function readSources(dir, include, skipDirs = new Set()) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return skipDirs.has(full) || ['build', '.gradle', 'node_modules'].includes(entry.name)
      ? [] : readSources(full, include, skipDirs);
    const file = path.relative(repoRoot, full).split(path.sep).join('/');
    return include(file) ? [{ file, text: fs.readFileSync(full, 'utf8') }] : [];
  });
}

/**
 * Fixtures a Kotlin test reads (a `tests/fixtures/...` string literal) that a server or JS test
 * also reads (the path's segments after `fixtures`, joined by slashes, quotes or commas), and that
 * do not select the Android jobs.
 */
function unlistedSharedFixtures(kotlinTests, serverTests) {
  const kotlinFixtures = new Set(kotlinTests.flatMap(({ text }) => [...text.matchAll(/"[^"\n]*tests\/fixtures\/([^"\n]+)"/g)]
    .map((match) => match[1])));
  return [...kotlinFixtures].filter((fixture) => {
    const segments = ['fixtures', ...fixture.split('/')].map((part) => part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    const read = new RegExp(`(?<![\\w-])${segments.join('[\\s\'"`,/\\\\]+')}(?![\\w.-])`);
    return serverTests.some(({ text }) => read.test(text)) && !isAndroidPath(`tests/fixtures/${fixture}`);
  }).map((fixture) => `tests/fixtures/${fixture}`).sort();
}

test('every fixture shared by Kotlin and server or JS tests selects the Android jobs', () => {
  const kotlinTests = readSources(path.join(repoRoot, 'apps', 'android-shell'),
    (file) => /\/src\/(test|androidTest)\/.*\.kt$/.test(file));
  const serverTests = readSources(path.join(repoRoot, 'tests'),
    (file) => /\.(c|m)?js$|\.py$/.test(file) && file !== 'tests/js/pr-review-scope.test.js',
    new Set([path.join(repoRoot, 'tests', 'fixtures')]));
  assert.ok(kotlinTests.length > 0 && serverTests.length > 0, 'discovery found the Kotlin and server/JS tests');
  assert.deepEqual(unlistedSharedFixtures(kotlinTests, serverTests), []);
});

test('the shared-fixture guard reports a seeded fixture both sides read but the list omits', () => {
  const kotlinTests = [{ file: 'apps/android-shell/app/src/test/java/SeededTest.kt', text: [
    'val shared = File("../../../tests/fixtures/seeded-unlisted-v1.json").readText()',
    'val listed = File("../../../tests/fixtures/playback-seek-table-v1.json").readText()',
    'val kotlinOnly = File("../../../tests/fixtures/kotlin-only-v1.json").readText()',
  ].join('\n') }];
  const serverTests = [
    { file: 'tests/py/test_seeded.py', text: 'FIXTURE = Path(__file__).parents[1] / "fixtures" / "seeded-unlisted-v1.json"' },
    { file: 'tests/js/seeded.test.js', text: "path.join(__dirname, '..', 'fixtures', 'playback-seek-table-v1.json')" },
    { file: 'tests/js/near-miss.test.js', text: "path.join(__dirname, '..', 'fixtures', 'kotlin-only-v1.json.bak')" },
  ];
  assert.deepEqual(unlistedSharedFixtures(kotlinTests, serverTests), ['tests/fixtures/seeded-unlisted-v1.json']);
});

const WORKFLOW = [
  'jobs:', //                                   1
  '  test_android:', //                         2
  '    runs-on: ubuntu-latest', //              3
  '', //                                        4
  '  test_android_instrumentation:', //         5
  '    runs-on: ubuntu-latest', //              6
  '  test_js:', //                              7
  '    runs-on: ubuntu-latest', //              8
  '', //                                        9
].join('\n');

test('editing an Android job definition runs the Android jobs; other pipeline edits do not', () => {
  const hunk = (header) => `diff --git a/x b/x\n${header}\n`;
  for (const header of ['@@ -3 +3 @@', '@@ -3,0 +4 @@', '@@ -6,2 +6,0 @@', '@@ -1,2 +1,3 @@', '@@ -5,1 +5,1 @@']) {
    assert.equal(changesAndroidJobs(hunk(header), WORKFLOW), true, header);
  }
  for (const header of ['@@ -1 +1 @@', '@@ -8 +8 @@', '@@ -8,0 +9 @@', '@@ -7,0 +7,0 @@']) {
    assert.equal(changesAndroidJobs(hunk(header), WORKFLOW), false, header);
  }
  assert.equal(changesAndroidJobs('', WORKFLOW), false);
  assert.equal(changesAndroidJobs(hunk('@@ -3 +3 @@'), WORKFLOW.replace(/\n/g, '\r\n')), true);
});

function runScopeCli({
  labels = [], numstatByBase, focusedBody = '', workflowDiff = '', workflow = WORKFLOW, repoFiles = {},
  action = 'synchronize', eventName = 'pull_request', draft = false,
}) {
  const filename = classifierPath;
  const localRequire = createRequire(filename);
  let output = '';
  const written = {};
  const module = { exports: {} };
  vm.runInNewContext(fs.readFileSync(filename, 'utf8'), {
    module, __dirname: path.dirname(filename),
    require(name) {
      if (name === 'node:fs') return {
        readFileSync: (file, encoding) => {
          if (String(file).endsWith('event.json')) {
            return JSON.stringify({ pull_request: { head: { repo: { full_name: 'owner/app' } } } });
          }
          const repoFile = path.relative(process.cwd(), String(file)).split(path.sep).join('/');
          return Object.hasOwn(repoFiles, repoFile) ? repoFiles[repoFile] : fs.readFileSync(file, encoding);
        },
        appendFileSync: (_filename, value) => { output += value; },
        mkdirSync: () => {},
        writeFileSync: (file, value) => { written[file] = value; },
      };
      if (name === 'node:child_process') return { execFileSync: (_command, args) => {
        if (args[0] === 'merge-base') return 'a'.repeat(40);
        if (args[0] === 'diff' && args[1] === '--unified=0') return workflowDiff;
        if (args[0] === 'show') return workflow;
        if (args[0] === 'diff') return numstatByBase[args[3]];
        if (args[0] === 'ls-files') return Object.keys(repoFiles).join(String.fromCharCode(0));
        return '';
      } };
      return localRequire(name);
    },
    process: { stdout: { write() {} }, stderr: { write() {} } },
  }, { filename });
  module.exports.runCli({
    PR_EVENT_NAME: eventName, PR_EVENT_ACTION: action, PR_DRAFT: String(draft),
    PR_BASE_SHA: 'b'.repeat(40), PR_HEAD_SHA: 'd'.repeat(40),
    PR_LAST_REVIEWED_SHA: numstatByBase['c'.repeat(40)] === undefined ? '' : 'c'.repeat(40),
    PR_LABELS_JSON: JSON.stringify(labels), PR_BODY: focusedBody, GITHUB_EVENT_PATH: 'event.json',
    GITHUB_REPOSITORY: 'owner/app', GITHUB_OUTPUT: 'output', FUNCTIONAL_CASES_FILE: 'functional-cases.json',
  });
  const values = Object.fromEntries(output.trim().split('\n').map((line) => {
    const split = line.indexOf('=');
    return [line.slice(0, split), line.slice(split + 1)];
  }));
  // The selected functional cases the plan reads (plan-ci.cjs --functional-cases), from the file the classifier wrote.
  return { ...values, functionalCases: JSON.parse(written[values.functional_cases_file] || 'null') };
}

test('Android jobs follow the whole pull request even when the review is incremental', () => {
  const mergeBase = 'a'.repeat(40);
  const reviewed = 'c'.repeat(40);
  const android = '3\t1\tapps/android-shell/app/build.gradle.kts\n';
  const web = '2\t0\tmusic_app/app.py\n';
  const incremental = runScopeCli({ numstatByBase: { [mergeBase]: `${android}${web}`, [reviewed]: web } });
  assert.equal(incremental.run_android, 'true');
  assert.equal(runScopeCli({ numstatByBase: { [mergeBase]: web } }).run_android, 'false');
  // Markdown under a native path selects no Android job by path, but its change class is Android-only.
  assert.equal(isAndroidPath('apps/android-shell/README.md'), false);
  assert.equal(runScopeCli({ numstatByBase: { [mergeBase]: '1\t0\tapps/android-shell/README.md\n' } }).change_class, 'android-only');
  assert.equal(runScopeCli({ numstatByBase: { [mergeBase]: android } }).run_android, 'true');
  for (const sharedContract of [
    'tests/fixtures/playback-handover-yield-v1.json', 'tests/fixtures/playback-seek-table-v1.json',
    'music_app/services/playback_seek_table.py',
  ]) assert.equal(runScopeCli({ numstatByBase: { [mergeBase]: `1\t1\t${sharedContract}\n` } }).run_android, 'true',
    `${sharedContract} alone runs the Kotlin tests that read its contract`);
  const releaseBump = '1\t1\tversion.py\n4\t0\tCHANGELOG.md\n1\t1\tpackage.json\n';
  assert.equal(runScopeCli({ numstatByBase: { [mergeBase]: releaseBump } }).run_android, 'true',
    'a release bump verifies the head stable promotion builds');
  assert.equal(runScopeCli({ numstatByBase: { [mergeBase]: '4\t0\tCHANGELOG.md\n' } }).run_android, 'false');
  assert.equal(runScopeCli({
    labels: ['ci:focused-e2e', 'ci:e2e:metadata-mutations'], numstatByBase: { [mergeBase]: android },
  }).run_android, 'false', 'focused runs never authorize and skip Android jobs');
  const pipeline = { [mergeBase]: '2\t1\t.github/workflows/pr-gates.yml\n' };
  assert.equal(runScopeCli({ numstatByBase: pipeline, workflowDiff: '@@ -3 +3 @@\n' }).run_android, 'true');
  assert.equal(runScopeCli({ numstatByBase: pipeline, workflowDiff: '@@ -8 +8 @@\n' }).run_android, 'false');
});

const PIPELINE = [
  'name: PR Gates', //                                   1
  'on:', //                                              2
  '  pull_request:', //                                  3
  'jobs:', //                                            4
  '  review_scope:', //                                  5
  '    run: node scripts/ci/classify-pr-review-scope.cjs', // 6
  '  test_js:', //                                       7
  '    run: npm run test:js:all', //                      8
  '  test_python:', //                                   9
  '    run: ./scripts/ci/bootstrap-windows-postgres.ps1', // 10
  '  e2e_functional:', //                                11
  '    run: node scripts/ci/run-shard.cjs', //            12
  '  test_android:', //                                  13
  '    run: scripts/ci/android-real-server-e2e.sh', //    14
  '  cloud_verification_gate:', //                       15
  '    run: node scripts/ci/validate-cloud-verification-gate.cjs', // 16
].join('\n');
const REPO = {
  'package.json': JSON.stringify({ scripts: { 'test:js:all': 'node scripts/ci/run-node-tests.cjs' } }),
  'scripts/ci/classify-pr-review-scope.cjs': "require('./pipeline-change-class.cjs'); const data = 'scripts/ci/android-real-server-e2e.sh';",
  'scripts/ci/pipeline-change-class.cjs': "require('./performance-change-impact.cjs');",
  'scripts/ci/performance-change-impact.cjs': '',
  'scripts/ci/run-node-tests.cjs': '',
  'scripts/ci/bootstrap-windows-postgres.ps1': '. $PSScriptRoot/postgres-helpers.ps1',
  'scripts/ci/postgres-helpers.ps1': '',
  'scripts/ci/run-shard.cjs': "require('./shard-plan.cjs');",
  'scripts/ci/shard-plan.cjs': '',
  'scripts/ci/android-real-server-e2e.sh': '',
  'scripts/ci/validate-cloud-verification-gate.cjs': "require('./pipeline-change-class.cjs');",
  'scripts/ci/unused-helper.cjs': '',
  'scripts/ci/python-helper.py': '',
  'tests/py/test_helper.py': 'from scripts.ci.python_helper import x',
  'scripts/ci/python_helper.py': '',
  '.github/workflows/heavy-gates.yml': 'run: node scripts/ci/shard-plan.cjs',
  'tests/js/workflows.test.js': "read('.github/workflows/heavy-gates.yml')",
};
const repo = { files: Object.keys(REPO), read: (file) => REPO[file] ?? '', npmScripts: JSON.parse(REPO['package.json']).scripts };
const ci = (changedPaths, workflowDiff = '') => selectCiJobs({ changedPaths, workflowDiff, headWorkflow: PIPELINE, repo });

test('a change to the performance library image job runs the performance job it prepares', () => {
  const pipeline = [
    'name: PR Gates', 'on:', '  pull_request:', 'jobs:', //                  1-4
    '  review_scope:', '    run: node scripts/ci/classify-pr-review-scope.cjs', // 5-6
    '  test_js:', '    run: npm run test:js:all', //                           7-8
    '  e2e_performance_library_image:', '    run: ./scripts/ci/image-only.ps1', // 9-10
    '  e2e_performance_ci:', '    run: ./scripts/ci/shard-only.ps1', //          11-12
  ].join('\n');
  const files = { ...REPO, 'scripts/ci/image-only.ps1': '', 'scripts/ci/shard-only.ps1': '' };
  const imageRepo = { files: Object.keys(files), read: (file) => files[file] ?? '', npmScripts: repo.npmScripts };
  const select = (changedPaths, workflowDiff = '') => selectCiJobs({ changedPaths, workflowDiff, headWorkflow: pipeline, repo: imageRepo });
  assert.deepEqual(select(['.github/workflows/pr-gates.yml'], '@@ -10 +10 @@\n'), ['test_js', 'e2e_performance_ci']);
  assert.deepEqual(select(['scripts/ci/image-only.ps1']), ['test_js', 'e2e_performance_ci']);
  assert.deepEqual(select(['scripts/ci/shard-only.ps1']), ['test_js', 'e2e_performance_ci']);
});

// A copy (tests/ci/ci-waves.json) runs its original's tests: a change to its needs, condition or list selects the original.
test('a change to a split job\'s copy selects the job it copies', () => {
  const pipeline = [
    'name: PR Gates', 'on:', '  pull_request:', 'jobs:', //                                   1-4
    '  review_scope:', '    run: node scripts/ci/classify-pr-review-scope.cjs', //           5-6
    '  test_js:', '    run: npm run test:js:all', //                                         7-8
    '  e2e_performance_ci:', '    steps: &performance-steps', '      - run: ./scripts/ci/shard-only.ps1', // 9-11
    '  e2e_performance_ci_wave3:', '    needs:', '      - start_wave_three', '    steps: *performance-steps', // 12-15
  ].join('\n');
  const files = { ...REPO, 'scripts/ci/shard-only.ps1': '' };
  const copyRepo = { files: Object.keys(files), read: (file) => files[file] ?? '', npmScripts: repo.npmScripts };
  const select = (changedPaths, workflowDiff = '') => selectCiJobs({ changedPaths, workflowDiff, headWorkflow: pipeline, repo: copyRepo });
  assert.deepEqual(select(['.github/workflows/pr-gates.yml'], '@@ -14 +14 @@\n'), ['test_js', 'e2e_performance_ci']);
  assert.deepEqual(select(['scripts/ci/shard-only.ps1']), ['test_js', 'e2e_performance_ci']);
});

test('each change class maps to the approved job set', () => {
  const docs = (file) => isDocumentationPath(file);
  for (const [paths, changeClass] of [
    [['docs/guide.md', 'README.md'], 'docs-only'],
    [['scripts/ci/run-shard.cjs', '.github/workflows/heavy-gates.yml', 'docs/ci.md'], 'ci-only'],
    [['apps/android-shell/app/src/main/java/Shell.kt', 'packages/native/native-media/android/Engine.kt', 'apps/android-shell/README.md'], 'android-only'],
    [['tests/fixtures/playback-seek-table-v1.json', 'tests/fixtures/listen-sessions-v1.json', 'tests/fixtures/android-bridge/v1.json'], 'shared-fixture'],
    // Any other mix keeps the full matrix.
    [['apps/android-shell/app/src/main/java/Shell.kt', 'tests/fixtures/playback-seek-table-v1.json'], 'full'],
    [['apps/android-shell/app/src/main/java/Shell.kt', 'scripts/ci/run-shard.cjs'], 'full'],
    [['apps/android-shell/app/src/main/java/Shell.kt', 'music_app/services/playback_handover.py'], 'full'],
    [['docs/guide.md', 'music_app/app.py'], 'full'],
    [['scripts/run-bounded-interactions.cjs'], 'full'],
    [['tests/js/pr-review-scope.test.js'], 'full'],
    [['tests/fixtures/android-attestation/akita-tee-ec.pem'], 'full'],
    [['version.py'], 'full'],
    [['docs/run-helper.ps1'], 'full'],
    [[], 'full'],
  ]) assert.equal(classifyChangePaths(paths, docs), changeClass, paths.join(','));
  assert.deepEqual(selectClassJobs({ changeClass: 'docs-only', runAndroid: false }), []);
  assert.deepEqual(selectClassJobs({ changeClass: 'android-only', runAndroid: true }), ['test_js', 'test_android', 'test_android_instrumentation']);
  assert.deepEqual(selectClassJobs({ changeClass: 'shared-fixture', runAndroid: true }),
    ['test_js', 'test_node_windows', 'test_python', 'test_android', 'test_android_instrumentation']);
  assert.deepEqual(selectClassJobs({ changeClass: 'shared-fixture', runAndroid: true, impactPerformance: true }),
    ['test_js', 'test_node_windows', 'test_python', 'e2e_performance_ci', 'test_android', 'test_android_instrumentation']);
  assert.deepEqual(selectClassJobs({ changeClass: 'full', runAndroid: false }), TEST_JOBS.filter((job) => !job.startsWith('test_android')));
  assert.deepEqual(selectClassJobs({ changeClass: 'full', runAndroid: true }), TEST_JOBS);
  assert.deepEqual(selectClassJobs({ changeClass: 'ci-only', runAndroid: false, ciJobs: ['test_js', 'test_python'] }), ['test_js', 'test_python']);
  assert.throws(() => selectClassJobs({ changeClass: 'other' }), /Unknown change class/);
  // Every class's own selection is one the gate accepts.
  for (const changeClass of Object.keys(CHANGE_CLASSES)) {
    for (const runAndroid of changeClass === 'full' || changeClass === 'ci-only' ? [false, true] : [changeClass !== 'docs-only']) {
      const selected = selectClassJobs({ changeClass, runAndroid, ciJobs: ['test_js'] });
      assert.ok(CHANGE_CLASSES[changeClass].required.every((job) => selected.includes(job)), changeClass);
      assert.ok(selected.every((job) => CHANGE_CLASSES[changeClass].allowed.includes(job)), changeClass);
    }
  }
});

test('a CI-only change runs test_js and the jobs whose definitions or scripts changed', () => {
  assert.deepEqual(ci(['scripts/ci/unused-helper.cjs']), ['test_js']);
  assert.deepEqual(ci(['.github/workflows/heavy-gates.yml']), ['test_js'], 'other workflows are static-tested by test_js');
  assert.deepEqual(ci(['scripts/ci/postgres-helpers.ps1']), ['test_js', 'test_python'], 'a script a job script loads');
  assert.deepEqual(ci(['scripts/ci/shard-plan.cjs']), ['test_js', 'e2e_functional']);
  assert.deepEqual(ci(['scripts/ci/python_helper.py']), ['test_js', 'test_python'], 'a module a job suite imports');
  assert.deepEqual(ci(['scripts/ci/android-real-server-e2e.sh']), ['test_js', 'test_android'],
    'a path the classifier only names as data is not its own reach');
  assert.deepEqual(ci(['scripts/ci/run-node-tests.cjs']), ['test_js'], 'npm run names expand to their command');
  assert.deepEqual(ci(['scripts/ci/validate-cloud-verification-gate.cjs']), ['test_js'], 'the gate always runs');
  // Workflow hunks select the job they edit.
  assert.deepEqual(ci([PIPELINE_WORKFLOW_PATH], '@@ -10 +10 @@\n'), ['test_js', 'test_python']);
  assert.deepEqual(ci([PIPELINE_WORKFLOW_PATH], '@@ -15,2 +14,0 @@\n'), ['test_js', 'test_android'], 'a deletion belongs to the job it was cut from');
  assert.deepEqual(ci([PIPELINE_WORKFLOW_PATH], '@@ -16 +16 @@\n'), ['test_js']);
  // What selects the jobs runs everything.
  for (const [paths, diff] of [
    [['scripts/ci/classify-pr-review-scope.cjs'], ''],
    [['scripts/ci/performance-change-impact.cjs'], ''],
    [[PIPELINE_WORKFLOW_PATH], '@@ -6 +6 @@\n'],
    [[PIPELINE_WORKFLOW_PATH], '@@ -2,0 +3 @@\n'],
    [[PIPELINE_WORKFLOW_PATH], '@@ -1 +1 @@\n'],
  ]) assert.equal(ci(paths, diff), null, `${paths} ${diff}`);
});

const PIPELINE_WORKFLOW_PATH = '.github/workflows/pr-gates.yml';

test('the classifier records the change class and per-job flags of each class', () => {
  const mergeBase = 'a'.repeat(40);
  const run = (numstat, options = {}) => runScopeCli({
    numstatByBase: { [mergeBase]: numstat }, action: 'ready_for_review', ...options,
  });
  const jobs = (values) => JSON.parse(values.selected_jobs_json);
  const docs = run('3\t1\tdocs/guide.md\n');
  assert.equal(docs.change_class, 'docs-only');
  assert.deepEqual(jobs(docs), []);
  for (const flag of ['run_test_js', 'run_components', 'run_node_windows', 'run_python', 'run_production_parity',
    'run_functional', 'run_performance', 'run_phase7_auth', 'run_phase7_admin', 'run_mobile_e2e', 'run_android']) {
    assert.equal(docs[flag], 'false', flag);
  }
  const android = run('3\t1\tapps/android-shell/app/src/main/java/org/albumhaven/shell/playback/PlaybackNetwork.kt\n');
  assert.equal(android.change_class, 'android-only');
  assert.deepEqual(jobs(android), ['test_js', 'test_android', 'test_android_instrumentation']);
  assert.equal(android.run_python, 'false', 'the PlaybackNetwork.kt source assertion runs in test_js');
  assert.equal(android.run_functional, 'false');
  const fixture = run('3\t1\ttests/fixtures/playback-protocol-v1.json\n');
  assert.equal(fixture.change_class, 'shared-fixture');
  assert.deepEqual(jobs(fixture), ['test_js', 'test_node_windows', 'test_python', 'test_android', 'test_android_instrumentation']);
  assert.equal(fixture.run_performance, 'false');
  const ciOnly = run('3\t1\tscripts/ci/shard-plan.cjs\n', { workflow: PIPELINE, repoFiles: REPO });
  assert.equal(ciOnly.change_class, 'ci-only');
  assert.deepEqual(jobs(ciOnly), ['test_js', 'e2e_functional']);
  assert.equal(ciOnly.functionalCases.length, FUNCTIONAL_CASE_COUNT, 'every functional case');
  const selector = run('3\t1\tscripts/ci/performance-change-impact.cjs\n', { workflow: PIPELINE, repoFiles: REPO });
  assert.equal(selector.change_class, 'full');
  const mixed = run('3\t1\tapps/android-shell/app/build.gradle.kts\n2\t0\tmusic_app/app.py\n');
  assert.equal(mixed.change_class, 'full');
  assert.deepEqual(jobs(mixed), TEST_JOBS);
  assert.deepEqual(JSON.parse(mixed.performance_selection_json), ALL_PERFORMANCE);
  const focused = run('3\t1\tdocs/guide.md\n', { labels: ['ci:focused-e2e', 'ci:e2e:metadata-mutations'] });
  assert.deepEqual(jobs(focused), [], 'focused runs select no full-matrix job');
  assert.equal(focused.run_functional, 'true');
});

test('the merge-candidate tier follows the event, draft state and ci:merge-candidate label', () => {
  const tier = (eventName, action, isDraft, labels = []) => selectPipelineTier({ eventName, action, isDraft, labels });
  for (const action of ['opened', 'synchronize', 'reopened', 'ready_for_review', 'labeled', 'unlabeled']) {
    // A draft never runs the complete pipeline, whatever the event or label.
    assert.equal(tier('pull_request', action, true, [MERGE_CANDIDATE_LABEL]), 'intermediate', `draft ${action}`);
    assert.equal(tier('pull_request', action, false, [MERGE_CANDIDATE_LABEL]), 'merge-candidate', `labelled ${action}`);
    assert.equal(tier('pull_request', action, false, ['run_reviews', 'skip_tests', 'ci:full-review', 'test_build']),
      ['opened', 'ready_for_review'].includes(action) ? 'merge-candidate' : 'intermediate', `unlabelled ${action}`);
  }
  // The merged head and every merge-queue group always run the complete pipeline.
  assert.equal(tier('push', 'push', false), 'merge-candidate');
  assert.equal(tier('merge_group', 'checks_requested', false), 'merge-candidate');
});

test('merge-queue groups run PR Gates in a group per queue ref, and heavy gates stay out of the queue', () => {
  const workflow = readPrGates().replace(/\r\n/g, '\n');
  const triggers = workflow.slice(workflow.indexOf('\non:'), workflow.indexOf('\npermissions:'));
  assert.match(triggers, /\n {2}merge_group:\n {4}types:\n {6}- checks_requested\n/);
  const concurrency = workflow.slice(workflow.indexOf('concurrency:'), workflow.indexOf('jobs:'));
  assert.ok(concurrency.includes('|| github.event.pull_request.number || github.event.merge_group.head_ref || github.sha }}'));
  assert.ok(concurrency.includes("cancel-in-progress: ${{ github.event_name == 'pull_request' &&"), 'a queue group is never cancelled by another');
  // Every trusted-context expression that admits the merged head admits a queue group too.
  assert.ok(!workflow.includes("github.event_name == 'push' || github.event.pull_request"), 'a trust check without merge_group');
  assert.ok(!workflow.includes('github.event.pull_request.base.sha || github.event.before'), 'a base sha without the queue base');
  const heavy = fs.readFileSync(path.join(repoRoot, '.github', 'workflows', 'heavy-gates.yml'), 'utf8');
  assert.ok(!heavy.includes('merge_group'), 'heavy gates run only by dispatch');
});

test('only CI-control labels restart the pipeline', () => {
  for (const label of ['run_reviews', 'skip_tests', 'ci:merge-candidate', 'ci:focused-e2e', 'ci:e2e:metadata-mutations']) {
    assert.equal(isCiControlLabel(label), true, label);
  }
  for (const label of ['skip_reviews', 'test_build', 'bug', 'ci', 'run_reviews ', 'CI:merge-candidate', '']) {
    assert.equal(isCiControlLabel(label), false, label);
  }
  // The workflow's own expression names exactly these labels, so an ignored event never reaches the classifier.
  const workflow = readPrGates();
  const ignored = "(github.event.action == 'labeled' || github.event.action == 'unlabeled') && github.event.label.name != 'run_reviews' && github.event.label.name != 'skip_tests' && !startsWith(github.event.label.name, 'ci:')";
  const concurrency = workflow.slice(workflow.indexOf('concurrency:'), workflow.indexOf('jobs:'));
  assert.ok(concurrency.includes(ignored), 'ignored label events join no cancelling group');
  const scope = workflow.slice(workflow.indexOf('  review_scope:'), workflow.indexOf('  pr_agent_review:'));
  assert.ok(scope.includes(`if: \${{ !(${ignored}) }}`), 'ignored label events skip the classifier');
  const gate = workflow.slice(workflow.indexOf('  cloud_verification_gate:'));
  assert.ok(gate.includes(`name: \${{ (${ignored}) && 'Ignored label event' || 'Cloud Verification Gate' }}`),
    'an ignored label event never reports the required check');
});

test('intermediate pushes run the reduced tier and never the full E2E matrix', () => {
  const mergeBase = 'a'.repeat(40);
  const web = '2\t1\tmusic_app/services/postgres_connections.py\n';
  const values = (options) => runScopeCli({ numstatByBase: { [mergeBase]: web }, ...options });
  const jobs = (output) => JSON.parse(output.selected_jobs_json);
  for (const options of [{ action: 'synchronize' }, { action: 'opened', draft: true }, { action: 'ready_for_review', draft: true },
    { action: 'labeled', labels: ['run_reviews'] }, { action: 'unlabeled', labels: ['skip_reviews'] }, { action: 'reopened' }]) {
    const output = values(options);
    assert.equal(output.pipeline_mode, 'intermediate', JSON.stringify(options));
    assert.equal(output.mode, 'none', 'hosted reviews run only for the merge candidate');
    assert.deepEqual(jobs(output), ['test_js', 'test_components', 'test_node_windows', 'test_python', 'e2e_performance_ci']);
    assert.equal(output.run_production_parity, 'false');
    assert.equal(output.run_phase7_auth, 'false');
    assert.equal(output.run_phase7_admin, 'false');
    assert.equal(output.run_mobile_e2e, 'false');
    assert.equal(output.run_functional, 'false', 'no areas named');
    const targets = JSON.parse(output.focused_performance_targets_json);
    assert.ok(targets.includes('edit-tags-split-merge') && targets.includes('cover-lookup'), 'impact-selected targets');
    // Only the impact targets, each in its own profile.
    const selection = JSON.parse(output.performance_selection_json);
    assert.deepEqual(Object.values(selection).flat().sort(), [...targets].sort());
  }
  const areas = values({ focusedBody: '<!-- album-haven-focused-e2e:{"areas":["problematic-files"]} -->' });
  assert.equal(areas.run_functional, 'true');
  assert.deepEqual(JSON.parse(areas.focused_areas_json), ['problematic-files']);
  assert.equal(areas.focused_stage, 'related');
  const { functionalUnit, readRegistry } = require('../../scripts/ci/plan-functional-suite.cjs');
  const { functionalCaseAreas } = require('../../scripts/ci/validate-functional-shards.cjs');
  const areaCases = readRegistry().cases.filter((ownedCase) => functionalCaseAreas(ownedCase).includes('problematic-files'));
  assert.ok(areaCases.length > 0);
  assert.deepEqual(areas.functionalCases, areaCases.map(functionalUnit), 'the named area\'s cases, and no other case');
  assert.equal(areas.functional_case_count, String(areaCases.length));
  // A draft that names exact cases runs just those: an id selects every title that carries it.
  const named = values({ focusedBody: '<!-- album-haven-focused-e2e:{"exactCases":["FTC-ANCHOR-JOIN-001"]} -->' });
  assert.equal(named.run_functional, 'true');
  const anchorCases = readRegistry().cases.filter((ownedCase) => ownedCase.case.startsWith('FTC-ANCHOR-JOIN-001 '));
  assert.equal(anchorCases.length, 3, 'one title per display scale');
  assert.deepEqual(named.functionalCases, anchorCases.map(functionalUnit), 'the named case\'s titles, and no other case');
  assert.deepEqual(JSON.parse(named.focused_exact_cases_json), ['FTC-ANCHOR-JOIN-001']);
  // An area of the registry that the old fixed list left out.
  const settings = values({ focusedBody: '<!-- album-haven-focused-e2e:{"areas":["settings"]} -->' });
  assert.equal(settings.run_functional, 'true');
  const settingsCases = readRegistry().cases.filter((ownedCase) => functionalCaseAreas(ownedCase).includes('settings'));
  assert.deepEqual(settings.functionalCases, settingsCases.map(functionalUnit));
  // Cases and an area together: each selected case once.
  const both = values({ focusedBody: '<!-- album-haven-focused-e2e:{"exactCases":["FTC-ANCHOR-JOIN-001"],"areas":["log-history"]} -->' });
  const logCases = readRegistry().cases.filter((ownedCase) => functionalCaseAreas(ownedCase).includes('log-history'));
  assert.equal(both.functional_case_count, String(new Set([...anchorCases, ...logCases]).size));
  // A marker may name cases of other runners (Phase 7, performance) for the focused label's own flow. The
  // intermediate tier runs the functional ones and leaves the others alone: it never fails the scope over them.
  const foreign = values({ focusedBody: '<!-- album-haven-focused-e2e:{"exactCases":["FTC-PERMISSIONS-009"]} -->' });
  assert.equal(foreign.run_functional, 'false');
  assert.deepEqual(JSON.parse(foreign.focused_exact_cases_json), []);
  assert.deepEqual(JSON.parse(foreign.selected_jobs_json), jobs(values({})), 'as a draft without a marker');
  const mixed = values({ focusedBody: '<!-- album-haven-focused-e2e:{"exactCases":["FTC-PERMISSIONS-009","FTC-ANCHOR-JOIN-001"]} -->' });
  assert.deepEqual(mixed.functionalCases, anchorCases.map(functionalUnit));
  assert.deepEqual(JSON.parse(mixed.focused_exact_cases_json), ['FTC-ANCHOR-JOIN-001']);
  const quiet = runScopeCli({ numstatByBase: { [mergeBase]: '2\t1\tmusic_app/services/unmapped_helper.py\n' } });
  assert.equal(quiet.run_performance, 'false', 'no impact target, no performance shard');
  // The intermediate tier still prunes by class.
  assert.deepEqual(jobs(runScopeCli({ numstatByBase: { [mergeBase]: '1\t0\tdocs/guide.md\n' } })), []);
  assert.deepEqual(jobs(runScopeCli({ numstatByBase: { [mergeBase]: '1\t0\tapps/android-shell/app/build.gradle.kts\n' } })),
    ['test_js', 'test_android', 'test_android_instrumentation']);
  for (const options of [{ action: 'ready_for_review' }, { action: 'opened' }, { action: 'synchronize', labels: [MERGE_CANDIDATE_LABEL] },
    { action: 'labeled', labels: [MERGE_CANDIDATE_LABEL, 'run_reviews'] }, { eventName: 'push', action: 'push' },
    { eventName: 'merge_group', action: 'checks_requested' }]) {
    const output = values(options);
    assert.equal(output.pipeline_mode, 'full', JSON.stringify(options));
    assert.deepEqual(jobs(output), TEST_JOBS.filter((job) => !job.startsWith('test_android')));
    assert.deepEqual(JSON.parse(output.performance_selection_json), ALL_PERFORMANCE);
    assert.equal(output.functionalCases.length, FUNCTIONAL_CASE_COUNT, 'every functional case');
    assert.equal(output.functional_case_count, String(FUNCTIONAL_CASE_COUNT));
  }
  const merged = values({ eventName: 'push', action: 'push', labels: ['run_reviews'] });
  assert.equal(merged.mode, 'none', 'the merged head has no hosted review');
  const queued = values({ eventName: 'merge_group', action: 'checks_requested' });
  assert.equal(queued.mode, 'none', 'a merge-queue group has no hosted review');
  assert.equal(queued.skip_tests, 'false', 'a queue group carries no labels, so it never skips tests');
  assert.equal(values({ action: 'ready_for_review', labels: ['run_reviews'] }).mode, 'full');
  const focused = values({ labels: ['ci:focused-e2e', 'ci:e2e:metadata-mutations', MERGE_CANDIDATE_LABEL] });
  assert.equal(focused.pipeline_mode, 'focused-e2e', 'a focused request stays focused');
});

test('the planner receives labelled profiles whole and exact focused targets alone', () => {
  const mergeBase = 'a'.repeat(40);
  const docs = { numstatByBase: { [mergeBase]: '1\t0\tdocs/guide.md\n' } };
  const selection = (options) => JSON.parse(runScopeCli({ ...docs, ...options }).performance_selection_json);
  assert.deepEqual(selection({
    labels: ['ci:focused-e2e'],
    focusedBody: '<!-- album-haven-focused-e2e:{"performanceTargets":["scan-cached","cover-lookup"]} -->',
  }), { 'synthetic-production-library': ['cover-lookup'], 'scan-library': ['scan-cached'] });
  assert.deepEqual(selection({ labels: ['ci:focused-e2e', 'ci:e2e-performance:playback-media'] }),
    { 'playback-media': ['playback-start', 'gapless-playback'] });
  // A label names a profile; the planner's job names are not labels.
  assert.throws(() => runScopeCli({ ...docs, labels: ['ci:focused-e2e', 'ci:e2e-performance:synthetic-production-library-3'] }),
    /Unsupported focused E2E target label/);
});

test('the focused marker takes every area of the functional registry, and only those', () => {
  const { functionalCaseAreas } = require('../../scripts/ci/validate-functional-shards.cjs');
  const { readRegistry } = require('../../scripts/ci/plan-functional-suite.cjs');
  const areas = [...new Set(readRegistry().cases.flatMap(functionalCaseAreas))];
  assert.ok(areas.length >= 12);
  for (const area of areas) {
    assert.deepEqual(parseFocusedE2eRequest(`<!-- album-haven-focused-e2e:{"areas":["${area}"]} -->`).areas, [area]);
  }
  for (const area of ['utility-rules', 'unknown', 'Settings']) {
    assert.throws(() => parseFocusedE2eRequest(`<!-- album-haven-focused-e2e:{"areas":["${area}"]} -->`),
      new RegExp(`Unsupported focused E2E area: ${area}\\. The registry's areas are: .*settings`), area);
  }
});

test('a case id selects every title that carries it; an exact title still selects exactly one', () => {
  const { selectFunctionalCases } = require('../../scripts/ci/validate-functional-shards.cjs');
  const cases = [
    { case: 'FTC-A-001 opens at scale 1', suite: 'playback-utilities' },
    { case: 'FTC-A-001 opens at scale 1 and a half', suite: 'playback-utilities' },
    { case: 'FTC-A-0011 is another case', suite: 'playback-utilities' },
  ];
  assert.deepEqual(selectFunctionalCases({ cases }, { exactCases: ['FTC-A-001'] }).selectedCases.map((owned) => owned.case),
    ['FTC-A-001 opens at scale 1', 'FTC-A-001 opens at scale 1 and a half']);
  assert.throws(() => selectFunctionalCases({ cases }, { exactCases: ['FTC-A-001 opens at scale 1'] }),
    /matched 2 owned cases; expected exactly one/, 'a title that also begins another title is ambiguous, as before');
  assert.deepEqual(selectFunctionalCases({ cases }, { exactCases: ['FTC-A-0011 is another case'] }).selectedCases.length, 1);
  assert.throws(() => selectFunctionalCases({ cases }, { exactCases: ['FTC-A-002'] }), /did not match any owned case/);
  assert.throws(() => selectFunctionalCases({ cases }, { exactCases: ['FTC-A-001', 'FTC-A-002'] }), /FTC-A-002 matched 0 owned cases/);
});
