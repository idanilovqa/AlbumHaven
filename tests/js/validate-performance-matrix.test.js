const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ciWaves = require('../../scripts/ci/ci-waves.cjs');
const { jobSource: readJob, readPrGates } = require('../../scripts/ci/workflow-source.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');
const workflowPath = path.join(repoRoot, '.github', 'workflows', 'pr-gates.yml');
const contractPath = path.join(repoRoot, 'tests', 'ci', 'performance-targets.json');
const performanceTimesPath = path.join(repoRoot, 'tests', 'ci', 'performance-times.json');
const validatorPath = path.join(repoRoot, 'scripts', 'ci', 'validate-performance-matrix.cjs');
const shardRunnerPath = path.join(repoRoot, 'scripts', 'ci', 'run-performance-shard.ps1');
const testDataMatrixPath = path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json');
const workflow = readPrGates();
const contract = JSON.parse(fs.readFileSync(contractPath, 'utf8'));
const performanceTimes = JSON.parse(fs.readFileSync(performanceTimesPath, 'utf8'));
const testDataMatrix = JSON.parse(fs.readFileSync(testDataMatrixPath, 'utf8'));
const runnerModule = require('../../scripts/run-performance-playwright.cjs');
const validator = require('../../scripts/ci/validate-performance-matrix.cjs');
const { EXPECTED } = require('../../scripts/ci/write-foundation-version-manifest.cjs');

const FIXTURE_RELEASE = 'fixtures-v1.0.30';
const FIXTURE_MANIFEST_SHA256 = '0CBF9D17930C0347B40415A5B367DEBD93EC5CA7D8439CFAB7060A7E0BB13752';
const ARTWORK_GENERATOR_COMMIT = '38aa02ef034c6235362950946fdf15a4a9a65dc4';
// One row per fixture profile; the CI planner (scripts/ci/plan-ci.cjs) makes each run's jobs from them.
const EXPECTED_SHARDS = [
  { shard: 'synthetic-large-library', fixtureProfile: 'synthetic-large-library', fixtureMode: 'preloaded-release', harness: 'managed-app', basePort: '4173', targets: 'idle-memory,all-artists,app-open-all-artists,root-album-browse,paired-search-calibration,utility-rules,album-title-search,track-title-search,gallery-source-switch' },
  { shard: 'synthetic-production-library', fixtureProfile: 'synthetic-large-library', fixtureMode: 'preloaded-release', harness: 'managed-app', basePort: '4373', targets: 'selected-artist,edit-tags-post-edit,cover-lookup,search-browse,search-all-artists,artist-family,artist-tree-scroll-navigation,notification-history,series-tree-navigation,edit-tags-split-merge,edit-tags-api-consecutive,cold-start,loose-tracks-open,search-during-scan,presses-during-scan-worker' },
  { shard: 'utility-problematic-files', fixtureProfile: 'utility-problematic-files', fixtureMode: 'preloaded-release', harness: 'managed-app', basePort: '4253', targets: 'utility-problematic-files,problematic-files-focused,edits-queue-long-albums' },
  { shard: 'playback-media', fixtureProfile: 'playback-media', fixtureMode: 'generated-isolated', harness: 'managed-app', basePort: '4213', targets: 'playback-start,gapless-playback' },
  { shard: 'scan-library', fixtureProfile: 'scan-library', fixtureMode: 'generated-isolated', harness: 'scan', basePort: '4293', targets: 'scan-cold,scan-cached,scan-add-album,scan-metadata,scan-page,scan-health,scan-error' },
  { shard: 'gallery-artwork-diversity', fixtureProfile: 'synthetic-large-library', fixtureMode: 'preloaded-derived', harness: 'managed-app', basePort: '4333', targets: 'gallery-artwork-diversity' },
];

test('Edit Tags post-edit target uses the production synthetic-large application path', () => {
  const target = runnerModule.PERFORMANCE_TARGETS['edit-tags-post-edit'];
  assert.ok(target, 'performance runner must register edit-tags-post-edit');
  assert.equal(target.kind, 'synthetic');
  assert.equal(target.fixtureProfile, 'synthetic-large-library');
  assert.equal(target.fixtureMode, 'preloaded-release');
  assert.equal(
    target.specPath,
    'tests/e2e/syntheticLargeLibrary/editTagsPostEditPerformance.spec.js',
  );
  assert.equal(target.grep, 'FTC-TAGS-026P');
  assert.equal(target.reportId, 'editTagsPostEditLocal');
  assert.equal(target.env.ALBUM_HAVEN_PERSISTENCE_LIBRARY_BROWSE, 'postgres');

  const contractTarget = contract.targets.find(({ name }) => name === 'edit-tags-post-edit');
  assert.ok(contractTarget, 'CI performance contract must own edit-tags-post-edit');
  assert.equal(contractTarget.fixtureProfile, 'synthetic-large-library');
  assert.equal(contractTarget.fixtureMode, 'preloaded-release');
  assert.equal(contractTarget.runnerClass, 'synthetic');
  // The "ci" budget follows the recorded maximum (tests/js/performance-recorded-maxima.test.js): never more than local.
  const tagEditorOpen = performanceTimes['edit-tags-post-edit.tagEditorOpenMs'];
  assert.deepEqual(tagEditorOpen.local, { targetMs: 260, graceMs: 200, hardCeilingMs: 460 });
  assert.ok(tagEditorOpen.ci.targetMs <= 260 && tagEditorOpen.ci.hardCeilingMs <= 460);
});

test('Cover Lookup and exact title searches are isolated production synthetic-large targets', () => {
  const expected = {
    'cover-lookup': {
      specPath: 'tests/e2e/syntheticLargeLibrary/coverLookupPerformance.spec.js',
      grep: 'FTC-COVERS-019P',
      reportId: 'coverLookupLocal',
    },
    'album-title-search': {
      specPath: 'tests/e2e/syntheticLargeLibrary/albumTitleSearchPerformance.spec.js',
      grep: 'FTC-SEARCH-NAV-029P',
      reportId: 'albumTitleSearchLocal',
    },
    'track-title-search': {
      specPath: 'tests/e2e/syntheticLargeLibrary/trackTitleSearchPerformance.spec.js',
      grep: 'FTC-SEARCH-NAV-030P',
      reportId: 'trackTitleSearchLocal',
    },
  };

  for (const [name, fields] of Object.entries(expected)) {
    const target = runnerModule.PERFORMANCE_TARGETS[name];
    assert.ok(target, `performance runner must register ${name}`);
    assert.equal(target.kind, 'synthetic');
    assert.equal(target.fixtureProfile, 'synthetic-large-library');
    assert.equal(target.fixtureMode, 'preloaded-release');
    assert.equal(target.specPath, fields.specPath);
    assert.equal(target.grep, fields.grep);
    assert.equal(target.reportId, fields.reportId);
    assert.equal(target.env.ALBUM_HAVEN_PERSISTENCE_LIBRARY_BROWSE, 'postgres');

    const contractTarget = contract.targets.find((entry) => entry.name === name);
    assert.ok(contractTarget, `CI performance contract must own ${name}`);
    assert.equal(contractTarget.fixtureProfile, 'synthetic-large-library');
    assert.equal(contractTarget.fixtureMode, 'preloaded-release');
    assert.equal(contractTarget.runnerClass, 'synthetic');
    assert.equal(contractTarget.workers, 1);
  }

  for (const metricId of [
    'album-title-search.albumVisibleMs',
    'track-title-search.albumVisibleMs',
    'track-title-search.matchingTrackVisibleMs',
  ]) {
    assert.deepEqual(performanceTimes[metricId].local, { targetMs: 800, graceMs: 400, hardCeilingMs: 1200 });
    assert.ok(performanceTimes[metricId].ci.targetMs <= 800 && performanceTimes[metricId].ci.hardCeilingMs <= 1200, metricId);
  }
});

// The job alone, as GitHub runs it (scripts/ci/workflow-source.cjs); its copy for wave three is the same job.
function performanceJobSource(source = workflow) {
  const job = readJob(source, 'e2e_performance_ci');
  assert.ok(job, 'pr-gates.yml must define e2e_performance_ci');
  return job;
}
// The performance job's and its copy's matrix lines (tests/ci/ci-waves.json): each reads its own list of the plan.
const [MATRIX, COPY_MATRIX] = ciWaves.definitionsOf('e2e_performance_ci').map((definition) => ciWaves.matrixLine(definition, 'shard'));

function stepContaining(job, marker) {
  const blocks = job.split(/\n\s{6}- name:/).slice(1);
  const step = blocks.find((block) => block.includes(marker));
  assert.ok(step, `missing workflow step containing ${marker}`);
  return step;
}

test('approved registry keeps 37 independently schedulable targets and 79 cases', () => {
  assert.equal(contract.targets.length, 37);
  assert.equal(contract.targets.flatMap((target) => target.cases).length, 79);
  assert.deepEqual(
    contract.targets.filter((target) => target.defaultMember).map((target) => target.name),
    contract.targets.map((target) => target.name),
  );
  const nav036Owners = contract.targets.filter((target) =>
    target.cases.some((entry) => entry.case.startsWith('FTC-GALLERY-NAV-036 '))
  );
  assert.deepEqual(nav036Owners.map((target) => target.name), ['gallery-artwork-diversity']);
  const scrollNavigation = contract.targets.find((target) => (
    target.name === 'artist-tree-scroll-navigation'
  ));
  assert.equal(scrollNavigation.cases.length, 29);
  assert.deepEqual(
    scrollNavigation.cases
      .filter((entry) => entry.test.endsWith('galleryNativeScrollStability.spec.js'))
      .map((entry) => entry.case),
    [
      'FTC-GALLERY-NAV-035 synthetic-large native gallery scroll stability › mobile Cards › native touch swipes track the commanded gesture without reverse movement or layout jitter',
      'FTC-GALLERY-NAV-035 synthetic-large native gallery scroll stability › mobile Covers › native touch swipes track the commanded gesture without reverse movement or layout jitter',
      'FTC-GALLERY-NAV-035 synthetic-large native gallery scroll stability › mobile Rows › native touch swipes track the commanded gesture without reverse movement or layout jitter',
      'FTC-GALLERY-NAV-035 synthetic-large native gallery scroll stability › desktop Cards › native wheel input tracks the commanded gesture without reverse movement or layout jitter',
      'FTC-GALLERY-NAV-035 synthetic-large native gallery scroll stability › desktop Covers › native wheel input tracks the commanded gesture without reverse movement or layout jitter',
      'FTC-MBID-039 synthetic-large gallery wheeled up through rows not drawn before › desktop Cards follow the wheel alone while rows first drawn above the view take their real height',
      'FTC-MBID-039 synthetic-large gallery dragged up through rows not drawn before › phone Cards follow the finger alone while rows first drawn above the view take their real height',
    ],
  );
  for (const target of contract.targets) {
    assert.equal(target.workers, 1, target.name);
    assert.equal(target.blocking, true, target.name);
  }
});

test('performance validator and shard runner exist', () => {
  assert.equal(fs.existsSync(validatorPath), true);
  assert.equal(fs.existsSync(shardRunnerPath), true, 'Missing scripts/ci/run-performance-shard.ps1');
});

test('workflow has six fixture profiles owning all 37 targets once, and each job reads its targets from the plan', () => {
  const job = performanceJobSource();
  const rows = validator.parseStaticPerformanceMatrix(workflow);
  assert.deepEqual(rows, EXPECTED_SHARDS);
  const owned = rows.flatMap((row) => row.targets.split(','));
  assert.equal(owned.length, 37);
  assert.equal(new Set(owned).size, 37);
  assert.deepEqual(new Set(owned), new Set(contract.targets.map((target) => target.name)));
  assert.ok(job.includes(`\n${MATRIX}\n`));
  assert.ok(readJob(workflow, 'e2e_performance_ci_wave3').includes(`\n${COPY_MATRIX}\n`));
  assert.match(job, /resolve-ci-shard\.cjs performance \$\{\{\s*matrix\.shard\s*\}\}/);
  // The plan already holds only the selected targets, an intermediate or focused run's included.
  assert.match(job, /PERFORMANCE_PLAN_JSON:\s*\$\{\{\s*needs\.review_scope\.outputs\.performance_plan_json\s*\}\}/);
  assert.doesNotMatch(job, /FOCUSED_PERFORMANCE_TARGETS_JSON|FOCUSED_STAGE/);
  assert.match(job, /fail-fast:\s*false/);
  assert.doesNotMatch(job, /max-parallel:/, 'every performance job takes a runner at once');
  assert.deepEqual(
    rows.map((row) => row.fixtureProfile),
    ['synthetic-large-library', 'synthetic-large-library', 'utility-problematic-files', 'playback-media', 'scan-library', 'synthetic-large-library'],
  );
  assert.equal(
    rows.filter((row) => row.shard === 'synthetic-production-library')
      .reduce((count, row) => count + row.targets.split(',').length, 0),
    15,
    'the production-size profile owns every production-calibration target',
  );
  assert.doesNotMatch(job, /timeout-minutes:/, 'a multi-target shard must not squeeze later targets into a shared wall-clock budget');
});

test('validator accepts selectable shards and rejects routing and case drift', () => {
  assert.deepEqual(validator.validateWorkflowContract(workflow, contract, runnerModule, testDataMatrix), []);

  const missingResolver = workflow.replace(
    'resolve-ci-shard.cjs performance',
    'resolve-ci-shard.cjs disabled',
  );
  assert.match(validator.validateWorkflowContract(missingResolver, contract, runnerModule, testDataMatrix).join('\n'), /resolve.*checked-in registry/i);

  const unclassifiedMatrix = workflow.replace(MATRIX, '        shard: [synthetic-large-library]');
  assert.match(validator.validateWorkflowContract(unclassifiedMatrix, contract, runnerModule, testDataMatrix).join('\n'), /classified checked-in shard names/i);
  // The copy reading the original's list would run its shards twice; lists made from anything but the run's shards.
  const copyReadsOriginal = workflow.replace(COPY_MATRIX, MATRIX);
  assert.match(validator.validateWorkflowContract(copyReadsOriginal, contract, runnerModule, testDataMatrix).join('\n'), /e2e_performance_ci_wave3 must use its list/);
  const listsFromElsewhere = workflow.replace(/PERFORMANCE_RUN_JSON: \$\{\{ steps\.reuse\.outputs\.performance_shards_run_json \|\| /, 'PERFORMANCE_RUN_JSON: ${{ ');
  assert.notEqual(listsFromElsewhere, workflow);
  assert.match(validator.validateWorkflowContract(listsFromElsewhere, contract, runnerModule, testDataMatrix).join('\n'), /lists must be made from the classified checked-in shard names this run runs/);

  const throttled = workflow.replace(MATRIX, `${MATRIX}\n      max-parallel: 4`);
  assert.notEqual(throttled, workflow);
  assert.match(validator.validateWorkflowContract(throttled, contract, runnerModule, testDataMatrix).join('\n'), /throttled by max-parallel/);

  const missingCaseContract = structuredClone(contract);
  missingCaseContract.targets[0].cases.pop();
  assert.match(validator.validateWorkflowContract(workflow, missingCaseContract, runnerModule, testDataMatrix).join('\n'), /79 cases/);

  const paidCampaign = structuredClone(contract);
  paidCampaign.calibrationPolicy.separateCampaignRequired = true;
  assert.match(
    validator.validateWorkflowContract(workflow, paidCampaign, runnerModule, testDataMatrix).join('\n'),
    /retained cohorts.*central explicit local\/CI environment contracts/i,
  );
});

test('validator compares real Playwright discovery with all approved identities', () => {
  const discovered = contract.targets.flatMap((target) => target.cases.map((ownedCase) => ({
    ...ownedCase,
    test: path.basename(ownedCase.test),
  })));
  assert.deepEqual(validator.validateDiscoveredCases(contract, discovered), []);
  assert.match(validator.validateDiscoveredCases(contract, discovered.slice(1)).join('\n'), /undiscovered owned performance case/);
});

test('profile runners remain same-repository PR-context Windows Chrome jobs', () => {
  const job = performanceJobSource();
  assert.deepEqual(require('../../scripts/ci/pipeline-change-class.cjs').pipelineTriggerErrors(workflow), []);
  assert.match(job, /name:\s*["']?E2E Performance: \$\{\{\s*matrix\.shard\s*\}\}["']?/);
  assert.match(job, /github\.event\.pull_request\.head\.repo\.full_name\s*==\s*github\.repository/);
  assert.match(job, /runs-on:\s*windows-2025/);
  assert.doesNotMatch(job, /continue-on-error:/);
  assert.match(job, /Browser\s*=\s*["']chrome["']/);
  assert.match(job, /run-performance-shard\.ps1/);
  assert.match(job, /Targets\s*=\s*["']\$\{\{\s*steps\.shard\.outputs\.targets\s*\}\}["']/);
  assert.match(job, /BasePort\s*=\s*["']\$\{\{\s*steps\.shard\.outputs\.base_port\s*\}\}["']/);
});

test('performance foundations are written only after shared shard PostgreSQL provisioning', () => {
  const job = performanceJobSource();
  const shardRunner = fs.readFileSync(shardRunnerPath, 'utf8');
  assert.doesNotMatch(
    job,
    /name:\s*Write performance foundation version manifest/,
    'the workflow cannot verify a PostgreSQL server before the shard runner provisions it',
  );
  assert.ok(shardRunner.indexOf('& $bootstrap @provisionArguments -SkipFixtureLoad') < shardRunner.indexOf('& $nodePath $foundationWriter'));
  assert.match(shardRunner, /foundation-version-manifest-performance-\$unitTarget\.json/);
});

test('performance Windows runners expand the IPv4 dynamic port range before browser work', () => {
  const job = performanceJobSource();
  const portRangeStep = stepContaining(job, 'Expand Windows IPv4 dynamic port range');
  assert.match(
    portRangeStep,
    /netsh\s+interface\s+ipv4\s+set\s+dynamicport\s+tcp\s+start=10000\s+num=55535/i,
  );
  assert.ok(job.indexOf(portRangeStep) < job.indexOf('- name: Run sequential isolated performance shard'));
});

test('Windows jobs and foundation manifests provision one exact cross-platform Chrome build', () => {
  const expectedChrome = '151.0.7922.138';
  assert.equal(EXPECTED.windowsChrome, expectedChrome);
  for (const marker of [
    'Set up pinned Windows Node Chrome for Testing',
    'Set up pinned Python Chrome for Testing',
    'Set up pinned functional Chrome for Testing',
    'Set up pinned performance Chrome for Testing',
  ]) {
    const step = stepContaining(workflow, marker);
    assert.match(step, /uses:\s*browser-actions\/setup-chrome@v2/);
    assert.match(step, new RegExp(`chrome-version:\\s*["']?${expectedChrome.replaceAll('.', '\\.')}["']?`));
  }

  for (const [marker, setupId] of [
    ['Write Windows Node foundation version manifest', 'setup_windows_node_chrome'],
    ['Run Windows JavaScript tests', 'setup_windows_node_chrome'],
    ['Write Python foundation version manifest', 'setup_python_chrome'],
    // Each functional lane writes its foundation manifest inside this step (scripts/ci/run-functional-lane.ps1).
    ['Run functional lanes', 'setup_functional_chrome'],
    ['Run sequential isolated performance shard', 'setup_performance_chrome'],
  ]) {
    assert.match(
      stepContaining(workflow, marker),
      new RegExp(`PLAYWRIGHT_CHROME_EXECUTABLE:\\s*\\$\\{\\{\\s*steps\\.${setupId}\\.outputs\\.chrome-path\\s*\\}\\}`),
    );
  }
});

test('each shard fetches an immutable profile or cover seed before pull-request executable code', () => {
  const job = performanceJobSource();
  const trustedCheckout = stepContaining(job, 'github.event.pull_request.base.sha');
  const fixtureFetch = stepContaining(job, 'fetch-test-fixtures.ps1');
  assert.doesNotMatch(trustedCheckout, /\n\s+if:/);
  assert.doesNotMatch(fixtureFetch, /\n\s+if:/);
  assert.doesNotMatch(trustedCheckout, /secrets\./);
  assert.match(fixtureFetch, /-Profile\s+\$\{\{\s*startsWith\(matrix\.shard,\s*'utility-problematic-files'\)\s*&&\s*'utility-problematic-files'\s*\|\|\s*'synthetic-large-library'\s*\}\}/);
  assert.ok(fixtureFetch.includes(`'${FIXTURE_RELEASE}-production-calibration' || '${FIXTURE_RELEASE}'`));
  assert.ok(fixtureFetch.includes(`|| '${FIXTURE_MANIFEST_SHA256}'`));
  assert.ok(job.indexOf('Fetch immutable performance fixture') < job.indexOf('Install Node dependencies'));
  assert.ok(job.indexOf('Fetch immutable performance fixture') < job.indexOf('Resolve performance shard configuration'));
  assert.ok(job.indexOf('Fetch immutable performance fixture') < job.indexOf('Run sequential isolated performance shard'));
  assert.match(job, /ALBUM_HAVEN_APPROVED_COVER_ROOT=\$approvedCoverRoot/);
  assert.match(job, /ALBUM_HAVEN_FIXTURE_ROOT= /);
  assert.match(job, /ALBUM_HAVEN_MEDIA_ROOT= /);
});

test('artwork-diversity CI pins a sibling generator checkout and passes it only to the derived shard', () => {
  const job = performanceJobSource();
  const pullRequestCheckout = stepContaining(job, 'ref: ${{ github.sha }}');
  const trustedCheckout = stepContaining(job, 'github.event.pull_request.base.sha');
  const generatorCheckout = stepContaining(job, 'idanilovqa/album-haven-test-data');
  const generatorDependencies = stepContaining(job, 'album-haven-test-data\\requirements.txt');
  const runner = stepContaining(job, 'run-performance-shard.ps1');

  assert.match(job, /defaults:\s*\r?\n\s+run:\s*\r?\n\s+working-directory:\s*\$\{\{\s*github\.workspace\s*\}\}\\album-haven-app/);
  assert.match(pullRequestCheckout, /path:\s*album-haven-app/);
  assert.match(pullRequestCheckout, /persist-credentials:\s*false/);
  assert.match(trustedCheckout, /TRUSTED_ROOT:\s*\$\{\{\s*github\.workspace\s*\}\}\\album-haven-trusted-ci\s/);
  assert.match(generatorCheckout, /if:\s*(?:\$\{\{\s*)?startsWith\(matrix\.shard,\s*['"]gallery-artwork-diversity['"]\)(?:\s*\}\})?/);
  assert.match(generatorCheckout, new RegExp(`ref:\\s*${ARTWORK_GENERATOR_COMMIT}`));
  assert.match(generatorCheckout, /path:\s*album-haven-test-data/);
  assert.match(generatorCheckout, /token:\s*\$\{\{\s*secrets\.ALBUM_HAVEN_FIXTURES_TOKEN\s*\}\}/);
  assert.match(generatorCheckout, /persist-credentials:\s*false/);
  assert.match(generatorDependencies, /if:\s*(?:\$\{\{\s*)?startsWith\(matrix\.shard,\s*['"]gallery-artwork-diversity['"]\)(?:\s*\}\})?/);
  assert.match(generatorDependencies, /python\s+-m\s+pip\s+install\s+-r\s+[^\r\n]*album-haven-test-data\\requirements\.txt/i);
  assert.match(job, /cache-dependency-path:\s*album-haven-app\/package-lock\.json/);
  assert.match(job, /uv pip install --system --compile-bytecode --python "\$\{\{ env\.pythonLocation \}\}" -r requirements-runtime\.txt/);
  // The generator's own pins (imageio-ffmpeg 0.6.0) install first, so the application's pins win and the
  // foundation manifest finds the application's imageio-ffmpeg.
  assert.ok(
    job.indexOf('album-haven-test-data\\requirements.txt') < job.indexOf('-r requirements-runtime.txt'),
    'generator dependencies install before the application dependencies',
  );
  assert.match(job, /album-haven-trusted-ci\\scripts\\ci\\fetch-test-fixtures\.ps1/);

  assert.match(runner, /fixture_mode\s*\}\}"\s+-eq\s+['"]preloaded-derived['"]/);
  assert.match(runner, /Join-Path\s+['"]\$\{\{\s*github\.workspace\s*\}\}['"]\s+['"]album-haven-test-data['"]/);
  assert.match(runner, /git\s+-C\s+\$generatorCheckout\s+rev-parse\s+HEAD/);
  assert.match(runner, new RegExp(`\\$generatorHead\\s+-ne\\s+['"]${ARTWORK_GENERATOR_COMMIT}['"]`));
  for (const [parameter, value] of [
    ['GeneratorCheckout', '\\$generatorCheckout'],
    ['ExpectedFixtureRelease', `["']${FIXTURE_RELEASE.replaceAll('.', '\\.')}["']`],
    ['BaseManifestSha256', `["']${FIXTURE_MANIFEST_SHA256}["']`],
    ['GeneratorCommit', `["']${ARTWORK_GENERATOR_COMMIT}["']`],
    ['VariantCount', '512'],
    ['SourceMaxEdge', '960'],
  ]) {
    assert.match(runner, new RegExp(`${parameter}\\s*=\\s*${value}`));
  }
  assert.match(runner, /run-performance-shard\.ps1\s+@runnerArguments/);
  assert.match(job, /path:\s*album-haven-app\/test-results\/playwright-performance-targets/);
  assert.match(job, /album-haven-app\/test-results\/playwright-artifacts/);
});

test('a focused heavy-gates run derives the artwork-diversity fixture with the same pinned generator', () => {
  const heavyGates = fs.readFileSync(path.join(repoRoot, '.github', 'workflows', 'heavy-gates.yml'), 'utf8');
  const gateRunner = fs.readFileSync(path.join(repoRoot, 'scripts', 'run-regression-gate.ps1'), 'utf8');
  assert.match(heavyGates, /repository:\s*idanilovqa\/album-haven-test-data/);
  assert.match(heavyGates, new RegExp(`ref:\\s*${ARTWORK_GENERATOR_COMMIT}`));
  assert.match(heavyGates, /ALBUM_HAVEN_ARTWORK_GENERATOR_CHECKOUT=/);
  assert.ok(
    heavyGates.indexOf('.artwork-generator\\requirements.txt') < heavyGates.indexOf('pip install -r requirements.txt'),
    'generator dependencies install before the application dependencies, so the application pins win',
  );
  assert.match(gateRunner, new RegExp(`\\$generatorCommit\\s*=\\s*'${ARTWORK_GENERATOR_COMMIT}'`));
  for (const [parameter, value] of [
    ['GeneratorCheckout', '\\$generatorCheckout'],
    ['ExpectedFixtureRelease', `'${FIXTURE_RELEASE.replaceAll('.', '\\.')}'`],
    ['BaseManifestSha256', `'${FIXTURE_MANIFEST_SHA256}'`],
    ['GeneratorCommit', '\\$generatorCommit'],
    ['VariantCount', '512'],
    ['SourceMaxEdge', '960'],
  ]) {
    assert.match(gateRunner, new RegExp(`${parameter}\\s*=\\s*${value}`));
  }
  assert.match(gateRunner, /-PerformanceContract local `\s*\r?\n\s*@derivedFixture/);
});

test('each target retains individual result, diagnostics, and foundation artifacts', () => {
  const job = performanceJobSource();
  for (let slot = 1; slot <= 19; slot += 1) {
    const expression = `\${{ steps.shard.outputs.target${slot} }}`;
    const result = stepContaining(job, `performance-result-${expression}`);
    const foundation = stepContaining(job, `foundation-versions-performance-${expression}`);
    const diagnostics = stepContaining(job, `performance-diagnostics-${expression}`);
    assert.match(result, /uses:\s*actions\/upload-artifact@v4/);
    assert.match(result, /always\(\)/);
    assert.match(result, /playwright-performance-targets/);
    assert.match(result, /retention-days:\s*14/);
    assert.match(foundation, /retention-days:\s*14/);
    assert.match(diagnostics, /failure\(\)/);
    assert.match(diagnostics, /retention-days:\s*7/);
  }
});

test('functional shards and all performance target artifacts remain present without report jobs', () => {
  assert.match(workflow, /^\s{2}e2e_functional:/m);
  assert.match(workflow, /run-functional-job\.ps1/);
  assert.match(workflow, /name:\s*performance-result-\$\{\{\s*steps\.shard\.outputs\.target16\s*\}\}/);
  assert.match(workflow, /name:\s*performance-result-\$\{\{\s*steps\.shard\.outputs\.target17\s*\}\}/);
  assert.match(workflow, /name:\s*performance-result-\$\{\{\s*steps\.shard\.outputs\.target19\s*\}\}/);
  assert.doesNotMatch(workflow, /^  (?:merge_cloud_reports|deploy_cloud_reports):/m);
});

test('a performance quarantine entry must name its reason, owning pull request, failed run and start date', () => {
  const { quarantineProblems } = require('../../scripts/ci/performance-quarantine.cjs');
  assert.deepEqual(quarantineProblems({ reason: 'Over its hard ceiling.', owner: '#65', failedRun: '45489013188', since: '2026-11-25' }), []);
  assert.deepEqual(quarantineProblems({ reason: ' ', owner: '65', failedRun: 'run', since: 'today' }), [
    'quarantine.reason is missing or malformed',
    'quarantine.owner is missing or malformed',
    'quarantine.failedRun is missing or malformed',
    'quarantine.since is missing or malformed',
  ]);
  assert.deepEqual(quarantineProblems(true), ['quarantine must be an object']);
});

test('the production-calibration shards restore the cached library image on a hit and wait for no image job', () => {
  const performanceJob = validator.performanceJobSource(workflow);
  assert.deepEqual(validator.validateLibraryImage(workflow, performanceJob), []);
  const imageJob = workflow.slice(workflow.indexOf('\n  e2e_performance_library_image:'), workflow.indexOf('\n  test_android:'));
  // The cache key is the PostgreSQL major, the fixture release and manifest, the migration set and the preparation code, nothing else.
  const key = imageJob.match(/\n\s+key: (performance-library-image-.+)/)[1];
  assert.equal(key.replace(/\r$/, ''), "performance-library-image-postgres-18-fixtures-v1.0.30-production-calibration-8A2D3DF55A3944338D0D2948BFF21C873EC27DB21140527DF62E9F8EA42B5D97-migrations-${{ hashFiles('album-haven-app/migrations/postgres/**') }}-preparation-${{ hashFiles('album-haven-app/scripts/ci/load-fixture-profile.py', 'album-haven-app/scripts/ci/functional-golden-image.py', 'album-haven-app/music_app/**') }}");
  const lf = workflow.replace(/\r\n/g, '\n');
  const broken = (from, to) => {
    assert.ok(lf.includes(from), from);
    const changed = lf.replace(from, to);
    return validator.validateLibraryImage(changed, validator.performanceJobSource(changed));
  };
  for (const [from, to, message] of [
    ["-preparation-${{ hashFiles('album-haven-app/scripts/ci/load-fixture-profile.py', 'album-haven-app/scripts/ci/functional-golden-image.py', 'album-haven-app/music_app/**') }}", '', 'cache key'],
    ['-migrations-${{', '-migrations-${{ github.sha }}-${{', 'cache key'],
    ['key: performance-library-image-postgres-18-', 'key: performance-library-image-postgres-17-', 'PostgreSQL major'],
    ['          lookup-only: true\n', '', 'lookup-only'],
    ['  e2e_performance_ci:\n    name: "E2E Performance: ${{ matrix.shard }}"\n    needs:\n',
      '  e2e_performance_ci:\n    name: "E2E Performance: ${{ matrix.shard }}"\n    needs:\n      - e2e_performance_library_image\n',
      'must not wait for'],
    ['          key: ${{ steps.library_image_cache.outputs.cache-primary-key }}\n',
      '          key: ${{ steps.library_image_cache.outputs.cache-primary-key }}\n\n      - name: Upload the library image\n        uses: actions/upload-artifact@v4\n',
      'never as a run artifact'],
    ['-LibraryImageExport "', '-LibraryImage "', '-LibraryImageExport'],
    ['if ("${{ steps.library_image_cache.outputs.cache-hit }}" -eq "true") {', 'if ("${{ matrix.shard }}".StartsWith("synthetic-production-library-")) {', 'only a hit may pass -LibraryImage'],
    ["$runnerArguments += @{ LibraryImage = ", '$unused = @{ LibraryImage = ', 'only a hit may pass -LibraryImage'],
  ]) {
    assert.ok(broken(from, to).some((error) => error.includes(message)), `${from} -> ${message}`);
  }
  const buildStep = validator.namedWorkflowStep(imageJob.replace(/\r\n/g, '\n'), 'Build and dump the library image');
  assert.ok(broken(buildStep, buildStep.replace(/\n\s+if: .+/, '')).some((error) => error.includes('only on a cache miss')));
  // Without the fixed fixture path in either job, a restored image stores another runner's media root.
  for (const condition of ["if: ${{ steps.library_image_cache.outputs.cache-hit != 'true' }}\n        run: |\n          $fixed",
    "if: ${{ startsWith(matrix.shard, 'synthetic-production-library-') }}\n        run: |\n          $fixed"]) {
    const from = `${condition} = Join-Path "\${{ runner.temp }}" 'album-haven-fixtures-production-calibration'`;
    assert.ok(broken(from, from.replace('production-calibration', 'random')).some((error) => error.includes('fixed path')), condition);
  }
  // A shard's restore key that drifts from the image job's would never hit what that job saved.
  const shardRestore = validator.namedWorkflowStep(lf.slice(lf.indexOf('\n  e2e_performance_ci:')), 'Restore the cached library image');
  assert.ok(broken(shardRestore, shardRestore.replace('-migrations-${{', '-migrations-v2-${{')).some((error) => error.includes("under the image job's key")));
  const { PERFORMANCE_PROFILES } = require('../../scripts/ci/resolve-ci-shard.cjs');
  assert.deepEqual(Object.keys(PERFORMANCE_PROFILES).filter((profile) => PERFORMANCE_PROFILES[profile].libraryImage),
    ['synthetic-production-library']);
});

test('an app change still finds the raw library image, which only the image job saves after its own load', () => {
  const lf = workflow.replace(/\r\n/g, '\n');
  const broken = (from, to) => {
    assert.ok(lf.includes(from), from);
    const changed = lf.split(from).join(to);
    return validator.validateLibraryImage(changed, validator.performanceJobSource(changed));
  };
  const imageJob = lf.slice(lf.indexOf('\n  e2e_performance_library_image:'), lf.indexOf('\n  test_android:'));
  const rawKey = validator.namedWorkflowStep(imageJob, 'Restore the cached raw library image').match(/\n\s+key: (.+)/)[1];
  assert.ok(rawKey.startsWith('performance-library-raw-image-postgres-18-fixtures-v1.0.30-production-calibration-8A2D3DF55A3944338D0D2948BFF21C873EC27DB21140527DF62E9F8EA42B5D97-migrations-'));
  assert.doesNotMatch(rawKey, /music_app/);
  const shardJob = lf.slice(lf.indexOf('\n  e2e_performance_ci:'));
  assert.equal(validator.namedWorkflowStep(shardJob, 'Restore the cached raw library image').match(/\n\s+key: (.+)/)[1], rawKey);
  for (const [from, to, message] of [
    ['key: performance-library-raw-image-postgres-18-', 'key: performance-library-raw-image-', 'PostgreSQL major'],
    // The app code in the raw key would make every app change a raw miss too.
    ["'album-haven-app/scripts/postgres/**') }}", "'album-haven-app/scripts/postgres/**', 'album-haven-app/music_app/**') }}", 'never the app code'],
    // Every input of the load must be in the key, or a changed load restores a stale raw image.
    ["'album-haven-app/scripts/ci/bootstrap-windows-postgres.ps1', ", '', 'never the app code'],
    ["          key: performance-library-raw-image-", "          lookup-only: true\n          key: performance-library-raw-image-", 'never the app code'],
    // A raw image restored after it was built (prepared hit) or saved after a raw hit would carry nothing new.
    ["steps.library_image_cache.outputs.cache-hit != 'true' && steps.raw_library_image_cache.outputs.cache-hit != 'true' }}",
      "steps.library_image_cache.outputs.cache-hit != 'true' }}", 'only after the image job loaded the fixture'],
    ['key: ${{ steps.raw_library_image_cache.outputs.cache-primary-key }}', 'key: ${{ steps.library_image_cache.outputs.cache-primary-key }}',
      'only after the image job loaded the fixture'],
    ['@{ RawLibraryImageExport = ', '@{ Unused = ', 'export it after its own load'],
    ["if: ${{ startsWith(matrix.shard, 'synthetic-production-library-') && steps.library_image_cache.outputs.cache-hit != 'true' }}",
      "if: ${{ startsWith(matrix.shard, 'synthetic-production-library-') }}", 'only on a prepared miss'],
    ['$runnerArguments += @{ RawLibraryImage = ', '$unused = @{ RawLibraryImage = ', 'only a raw hit may pass -RawLibraryImage'],
  ]) {
    assert.ok(broken(from, to).some((error) => error.includes(message)), `${from} -> ${message}`);
  }
});

test('gallery-artwork-diversity caches its derivative on the generator inputs and saves only a checked one', () => {
  const lf = workflow.replace(/\r\n/g, '\n');
  const shardJob = validator.performanceJobSource(lf);
  assert.deepEqual(validator.validateArtworkDiversityDerivative(shardJob), []);
  const broken = (from, to) => {
    assert.ok(shardJob.includes(from), from);
    return validator.validateArtworkDiversityDerivative(shardJob.split(from).join(to));
  };
  for (const [from, to, message] of [
    // A key without the app's own inputs would restore a derivative of another generator or fixture.
    ['-generator-38aa02ef034c6235362950946fdf15a4a9a65dc4-512-960-', '-generator-512-960-', 'pinned generator inputs'],
    ["'album-haven-app/requirements-runtime.txt') }}", "'album-haven-app/requirements-runtime.txt', 'album-haven-app/music_app/**') }}", 'never the app code'],
    // Any requirements file in the key would make a new 834 MB derivative for a file the generator never reads.
    ["'album-haven-app/requirements-runtime.txt') }}", "'album-haven-app/requirements*.txt') }}", 'never the app code'],
    // The runner's pinned commit changing without the key would leave the old derivative in place.
    ['GeneratorCommit = "38aa02ef034c6235362950946fdf15a4a9a65dc4"', 'GeneratorCommit = "0000000000000000000000000000000000000000"', 'pinned generator inputs'],
    ['ArtworkDiversityCache = Join-Path', 'Unused = Join-Path', 'as -ArtworkDiversityCache'],
    // Only a derivative whose checks passed (the marker comes last) is saved, and never over a hit.
    ["&& hashFiles('artwork-diversity-derivative/derivative.json') != '' ", '', 'once its checked marker exists'],
    ["steps.artwork_diversity_cache.outputs.cache-hit != 'true' && ", '', 'only after a miss'],
  ]) {
    assert.ok(broken(from, to).some((error) => error.includes(message)), `${from} -> ${message}`);
  }
});

test('a cache over 500 MB is saved by main only: the 834 MB artwork-diversity derivative', () => {
  const lf = workflow.replace(/\r\n/g, '\n');
  const shardJob = validator.performanceJobSource(lf);
  const guard = "github.ref == 'refs/heads/main' && ";
  assert.ok(shardJob.includes(`if: \${{ always() && ${guard}steps.artwork_diversity_cache.outcome == 'success'`), 'the save step runs on main only');
  // Any other ref restores main's copy, or generates without saving when its change alters the key.
  assert.ok(validator.validateArtworkDiversityDerivative(shardJob.split(guard).join(''))
    .some((error) => error.includes('a cache over 500 MB is saved by main only')));
  const restore = shardJob.slice(shardJob.indexOf('- name: Restore the cached artwork-diversity derivative'), shardJob.indexOf('- name: Run sequential isolated performance shard'));
  assert.doesNotMatch(restore, /github\.ref/, 'every ref restores');
  // The key and the rule that makes main run the leg name the same files.
  const { ARTWORK_DIVERSITY_CACHE_FILES } = require('../../scripts/ci/resolve-ci-shard.cjs');
  assert.ok(restore.includes(`hashFiles(${ARTWORK_DIVERSITY_CACHE_FILES.map((file) => `'album-haven-app/${file}'`).join(', ')})`));
  const owner = require('../../scripts/ci/main-reuse.cjs').CACHE_OWNERS.find((entry) => entry.legs?.e2e_performance_ci?.includes('gallery-artwork-diversity'));
  for (const file of ARTWORK_DIVERSITY_CACHE_FILES) assert.match(file, owner.paths);
  assert.doesNotMatch('requirements.txt', owner.paths);
});

test('the shard runner prepares the library from a raw image instead of loading the fixture', () => {
  const runner = fs.readFileSync(path.join(repoRoot, 'scripts', 'ci', 'run-performance-shard.ps1'), 'utf8').replace(/\r\n/g, '\n');
  const build = runner.slice(runner.indexOf('function Build-PerformanceImage {'), runner.indexOf('\n}\n', runner.indexOf('function Build-PerformanceImage {')));
  assert.match(build, /if \(\$RawLibraryImage\) \{[\s\S]*'--mode=restore-library-image', '--kind=raw', '--variants=missing'[\s\S]*\$arguments \+= '--from-library-image'\s*\n\s*\} else \{\s*\n\s*Import-FixtureIntoDatabase 'missing'/);
  assert.match(runner, /\} elseif \(\$RawLibraryImage -or \(\$FixtureMode -eq 'preloaded-release' -and \$restoresDatabase\)\) \{\s*\n\s*Build-PerformanceImage/);
  assert.match(runner, /if \(\$RawLibraryImageExport\) \{ \$exports\.raw = \$RawLibraryImageExport \}/);
  assert.match(runner, /throw 'Only the image job exports the raw library image, and only when it loaded the fixture itself\.'/);
});

test('the shard runner restores a given library image instead of building one and freezes it per target', () => {
  const runner = fs.readFileSync(shardRunnerPath, 'utf8');
  assert.match(runner, /if \(\$LibraryImageExport\) \{\s*Build-PerformanceImage\s*Export-PerformanceLibraryImage\s*\} elseif \(\$LibraryImage\) \{\s*Restore-PerformanceLibraryImage\s*\}/);
  assert.match(runner, /'--mode=restore-library-image'/);
  // Its targets' declared fixture states, then 'ready' (run-performance-shard-contract.test.js runs the expression).
  assert.match(runner, /\$variants = @\(\$fixtureStates\) \+ @\('ready'\)/);
  assert.match(runner, /\$env:ALBUM_HAVEN_PERFORMANCE_IMAGE_KEY = \[string\]\$restored\.key\s*\r?\n\s*\[void\]\(Invoke-PerformanceImage @\('--mode=verify'/);
  assert.match(runner, /The library image holds only the released synthetic-large-library fixture/);
});
