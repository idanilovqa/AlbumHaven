const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const repoRoot = path.resolve(__dirname, '..', '..');
const workflowPath = path.join(repoRoot, '.github', 'workflows', 'pr-gates.yml');
const requirementsPath = path.join(repoRoot, 'requirements-runtime.txt');
const allowedSkipsPath = path.join(repoRoot, 'tests', 'ci', 'pytest-allowed-skips.json');
const testDataMatrixPath = path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json');
const validatorPath = path.join(repoRoot, 'scripts', 'ci', 'validate-foundation-gates.cjs');

function replaceInJob(workflow, jobName, pattern, replacement) {
  const start = workflow.indexOf(`  ${jobName}:`);
  assert.notEqual(start, -1, `missing ${jobName} job`);
  const remainder = workflow.slice(start + 1);
  const nextJob = remainder.match(/\n {2}[A-Za-z_][A-Za-z0-9_]*:\r?\n/);
  const end = nextJob ? start + 1 + nextJob.index : workflow.length;
  const job = workflow.slice(start, end);
  assert.match(job, pattern, `${jobName} lacks expected mutation target`);
  return `${workflow.slice(0, start)}${job.replace(pattern, replacement)}${workflow.slice(end)}`;
}

function assertWorkflowDrift(validator, workflow, changedWorkflow, expectedError) {
  assert.notEqual(changedWorkflow, workflow, 'workflow mutation must change the source');
  assert.match(validator.validateWorkflowContract(changedWorkflow).join('\n'), expectedError);
}

test('no job time report upload continues on error: the gate reads each one as its evidence', () => {
  const validator = require(validatorPath);
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  const uploads = [...workflow.matchAll(/( +)- name: Upload the job's time report\r?\n/g)];
  assert.equal(uploads.length, 6);
  for (const upload of uploads) {
    const at = upload.index + upload[0].length;
    const changed = `${workflow.slice(0, at)}${upload[1]}  continue-on-error: true\n${workflow.slice(at)}`;
    assert.match(validator.validateWorkflowContract(changed).join('\n'),
      /^the ci-times-\S+ upload must not continue on error: the Cloud Verification Gate reads that report as its evidence that each planned unit ran, and a green job whose upload failed is never rerun by gh run rerun --failed$/m);
  }
});

// download-artifact with a run-id lists only the run's first 100 artifacts (run 51474791425: 100 of 182, half the
// Python shards). A download by name asks for that name and is complete.
test('no download from another run selects artifacts by pattern with download-artifact', () => {
  const validator = require(validatorPath);
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  const byName = /(\n +)name: ci-plan(\r?\n +run-id: \$\{\{ steps\.candidate\.outputs\.run_id \}\})/;
  assert.match(workflow, byName);
  assert.deepEqual(validator.validateWorkflowContract(workflow).filter((error) => /first 100/.test(error)), []);
  const changed = workflow.replace(byName, '$1pattern: ci-plan*$2');
  assert.match(validator.validateWorkflowContract(changed).join('\n'),
    /^the download of ci-plan\* from another run must use gh run download: download-artifact with a run-id and a pattern lists only the run's first 100 artifacts$/m);
});

test('foundation workflow uses a published Chrome pin and matches component snapshots to Windows', () => {
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  for (const jobName of ['test_js', 'test_components']) {
    const start = workflow.indexOf(`  ${jobName}:`);
    const next = workflow.slice(start + 1).match(/\n {2}[A-Za-z_][A-Za-z0-9_]*:\r?\n/);
    const job = workflow.slice(start, next ? start + 1 + next.index : workflow.length);
    assert.match(job, /chrome-version:\s*["']151\.0\.7922\.138["']/);
    if (jobName === 'test_components') assert.match(job, /runs-on:\s*windows-2025/);
  }
  for (const jobName of ['test_node_windows', 'test_python']) {
    const start = workflow.indexOf(`  ${jobName}:`);
    const next = workflow.slice(start + 1).match(/\n {2}[A-Za-z_][A-Za-z0-9_]*:\r?\n/);
    const job = workflow.slice(start, next ? start + 1 + next.index : workflow.length);
    assert.match(job, /name:\s*Write .*foundation version manifest[\s\S]*?run:\s*\|\r?\n\s+\$env:PGPASSWORD = \$null/);
  }
  // Each functional lane writes its own manifest after clearing the inherited admin password (P9-CI-041).
  const functionalJob = workflow.slice(workflow.indexOf('  e2e_functional:'), workflow.indexOf('\n  e2e_performance_ci:'));
  assert.match(functionalJob, /run-functional-job\.ps1/);
  assert.doesNotMatch(functionalJob, /name:\s*Write functional foundation version manifest/);
  const functionalLane = fs.readFileSync(path.join(__dirname, '..', '..', 'scripts', 'ci', 'run-functional-lane.ps1'), 'utf8');
  assert.match(functionalLane, /\$env:PGPASSWORD = \$null[\s\S]*?write-foundation-version-manifest\.cjs --profile=windows/);
  const performanceStart = workflow.indexOf('  e2e_performance_ci:');
  const performanceEnd = workflow.indexOf('\n  pr_agent_review:', performanceStart);
  const performanceJob = workflow.slice(performanceStart, performanceEnd);
  assert.match(performanceJob, /run-performance-shard\.ps1/);
  assert.doesNotMatch(performanceJob, /name:\s*Write performance foundation version manifest/);
});

test('performance CI isolates application, trusted workflow, and pinned generator checkouts', () => {
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  const start = workflow.indexOf('  e2e_performance_ci:');
  const remainder = workflow.slice(start + 1);
  const nextJob = remainder.match(/\n {2}[A-Za-z_][A-Za-z0-9_]*:\r?\n/);
  const job = workflow.slice(start, nextJob ? start + 1 + nextJob.index : workflow.length);

  assert.match(job, /name:\s*Checkout pull request[\s\S]*?ref:\s*\$\{\{\s*github\.sha\s*\}\}[\s\S]*?path:\s*album-haven-app/);
  assert.match(job, /name:\s*Checkout trusted fixture downloader[\s\S]*?TRUSTED_ROOT:\s*\$\{\{\s*github\.workspace\s*\}\}\\album-haven-trusted-ci\s/);
  assert.match(job, /repository:\s*idanilovqa\/album-haven-test-data/);
  assert.match(job, /ref:\s*38aa02ef034c6235362950946fdf15a4a9a65dc4/);
  assert.match(job, /path:\s*album-haven-test-data/);
  assert.doesNotMatch(job, /path:\s*album-haven-app[\\/]album-haven-test-data/);
  assert.match(job, /working-directory:\s*\$\{\{\s*github\.workspace\s*\}\}\\album-haven-app/);
});

test('dedicated Phase 7 and phone jobs select their pinned Chrome executable', () => {
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  for (const jobName of ['e2e_phase7', 'e2e_mobile']) {
    const start = workflow.indexOf(`  ${jobName}:`);
    const next = workflow.slice(start + 1).match(/\n {2}[A-Za-z_][A-Za-z0-9_]*:\r?\n/);
    const job = workflow.slice(start, next ? start + 1 + next.index : workflow.length);
    assert.match(job, /PLAYWRIGHT_BROWSER:\s*chrome/);
    assert.match(job, /PLAYWRIGHT_CHROME_EXECUTABLE/);
  }
  for (const configName of ['playwright.phase7-auth.config.js', 'playwright.phase7-admin.config.js']) {
    const config = fs.readFileSync(path.join(repoRoot, configName), 'utf8');
    assert.match(config, /resolveBrowserProjectUse\(process\.env\.PLAYWRIGHT_BROWSER \|\| 'chromium'\)/);
  }
});

test('foundation validator enforces the approved portable and Windows gate contract', () => {
  assert.equal(
    fs.existsSync(validatorPath),
    true,
    'Missing scripts/ci/validate-foundation-gates.cjs',
  );

  const validator = require(validatorPath);
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  const requirements = fs.readFileSync(requirementsPath, 'utf8');

  assert.deepEqual(validator.validateWorkflowContract(workflow), []);
  assert.deepEqual(validator.validateDependencyContract(requirements), []);
  assert.equal(validator.parsePlaywrightList([
    'Listing tests:',
    '  coverLookupTaskCard.spec.js:30:1 › first component case',
    '  [chromium] › loopRangeControls.spec.js:68:1 › second component case',
    'Total: 2 tests in 2 files',
  ].join('\n')).length, 2);
  const matrix = JSON.parse(fs.readFileSync(testDataMatrixPath, 'utf8'));
  const componentCases = validator.discoverComponentCases(repoRoot);
  assert.deepEqual(validator.validateComponentDiscovery(componentCases, matrix), []);
  const missingEntry = matrix.findIndex((entry) => entry.config === 'playwright.component.config.js');
  assert.deepEqual(
    validator.validateComponentDiscovery(componentCases, matrix.toSpliced(missingEntry, 1)),
    [`component discovery found ${componentCases.length} cases but tests/ci/test-data-matrix.json owns ${componentCases.length - 1}`],
  );

  assert.deepEqual(
    validator.validatePytestCollection(
      { collectedCases: 3037, collectedModules: 147, skipped: [] },
      { allowedSkips: [] },
    ),
    [],
  );
  const liveProviderJunit = [
    '<testsuites><testsuite>',
    '<testcase classname="tests.py.test_cover_lookup_live_provider_smoke" ',
    'name="test_live_music_service_cover_lookup_smoke_logs_duration_and_returns_candidates[apple-Apple Music]">',
    '<skipped message="Set ALBUM_HAVEN_RUN_LIVE_PROVIDER_TESTS=1 to run live provider smoke tests."/>',
    '</testcase></testsuite></testsuites>',
  ].join('');
  assert.deepEqual(
    validator.validatePytestCollection(
      {
        collectedCases: 3037,
        collectedModules: 147,
        skipped: validator.parsePytestJunit(liveProviderJunit),
      },
      { allowedSkips: JSON.parse(fs.readFileSync(allowedSkipsPath, 'utf8')) },
    ),
    [],
  );
  const junitWithLeadingSelfClosingPass = liveProviderJunit.replace(
    '<testsuites><testsuite>',
    '<testsuites><testsuite><testcase classname="tests.py.test_passing" name="test_passes" time="0.1" />',
  );
  assert.deepEqual(validator.parsePytestJunit(junitWithLeadingSelfClosingPass), [{
    nodeId: 'tests.py.test_cover_lookup_live_provider_smoke::test_live_music_service_cover_lookup_smoke_logs_duration_and_returns_candidates[apple-Apple Music]',
    reason: 'Set ALBUM_HAVEN_RUN_LIVE_PROVIDER_TESTS=1 to run live provider smoke tests.',
  }]);
  assert.deepEqual(
    validator.validatePytestCollection(
      { collectedCases: 3100, collectedModules: 150, skipped: [] },
      { allowedSkips: [] },
    ),
    [],
  );
  assert.match(
    validator.validatePytestCollection(
      { collectedCases: 3036, collectedModules: 146, skipped: [] },
      { allowedSkips: [] },
    ).join('\n'),
    /3,?037 cases.*147 modules/i,
  );
  const parsedCollection = validator.parsePytestCollectionOutput([
    'tests/py/test_alpha.py::test_one',
    'tests\\py\\test_alpha.py::test_two',
    'tests/py/test_beta.py::test_three',
    '3037 tests collected in 1.00s',
  ].join('\n'), repoRoot);
  assert.equal(parsedCollection.collectedCases, 3037);
  assert.equal(parsedCollection.collectedModules, 2);
  assert.match(
    validator.validatePytestCollection(parsedCollection, { allowedSkips: [] }).join('\n'),
    /147 modules/i,
  );
  assert.match(
    validator.validatePytestCollection(
      {
        collectedCases: 3037,
        collectedModules: 147,
        skipped: [{ nodeId: 'tests/py/test_example.py::test_requires_postgres', reason: 'missing database' }],
      },
      { allowedSkips: [] },
    ).join('\n'),
    /unexpected skip/i,
  );
  assert.deepEqual(
    validator.validatePytestCollection(
      {
        collectedCases: 3037,
        collectedModules: 147,
        skipped: [{ nodeId: 'tests/py/test_example.py::test_platform_only', reason: 'approved platform limit' }],
      },
      { allowedSkips: ['tests/py/test_example.py::test_platform_only'] },
    ),
    [],
  );

  const triggerDrift = workflow.replace(/^on:\r?\n\s+pull_request:/m, 'on:\n  push:\n  pull_request:');
  assert.match(validator.validateWorkflowContract(triggerDrift).join('\n'), /only for pull requests, merge-queue groups and pushes to main/i);

  const queueDrift = workflow.replace(/^ {2}merge_group:\r?\n {4}types:\r?\n {6}- checks_requested\r?\n/m, '');
  assert.notEqual(queueDrift, workflow);
  assert.match(validator.validateWorkflowContract(queueDrift).join('\n'), /only for pull requests, merge-queue groups and pushes to main/i);

  const dispatchDrift = workflow.replace(/^on:\r?\n/m, 'on:\n  workflow_dispatch:\n');
  assert.match(validator.validateWorkflowContract(dispatchDrift).join('\n'), /only for pull requests, merge-queue groups and pushes to main/i);

  const branchDrift = workflow.replace(/^( {6}- main)\r?$/m, '$1\n      - develop');
  assert.notEqual(branchDrift, workflow);
  assert.match(validator.validateWorkflowContract(branchDrift).join('\n'), /only for pull requests, merge-queue groups and pushes to main/i);

  const unguardedWindows = workflow.replace(
    /if:\s*\$\{\{[^\n]*github\.event\.pull_request\.head\.repo\.full_name\s*==\s*github\.repository[^\n]*\}\}/,
    'if: ${{ always() }}',
  );
  assert.match(
    validator.validateWorkflowContract(unguardedWindows).join('\n'),
    /same-repository pull request/i,
  );

  const missingFunctional = workflow.replace(/^\s{2}e2e_functional:/m, '  removed_e2e_functional:');
  assert.match(validator.validateWorkflowContract(missingFunctional).join('\n'), /functional job/i);

  const missingPerformance = workflow.replace(/^\s{2}e2e_performance_ci:/m, '  removed_e2e_performance_ci:');
  assert.match(validator.validateWorkflowContract(missingPerformance).join('\n'), /performance job/i);

  const workflowMutations = [
    [
      replaceInJob(workflow, 'test_js', /runs-on:\s*ubuntu-latest/, 'runs-on: windows-2025'),
      /portable.*ubuntu/i,
    ],
    [
      replaceInJob(workflow, 'e2e_production_parity', /runs-on:\s*ubuntu-latest/, 'runs-on: windows-2025'),
      /production parity.*ubuntu/i,
    ],
    [
      replaceInJob(workflow, 'test_node_windows', /runs-on:\s*windows-2025/, 'runs-on: ubuntu-latest'),
      /Windows Node.*windows-2025/i,
    ],
    [
      replaceInJob(workflow, 'test_python', /runs-on: &python-runs-on windows-2025/, 'runs-on: &python-runs-on ubuntu-latest'),
      /Windows Python.*windows-2025/i,
    ],
    [
      replaceInJob(workflow, 'test_js', /run: node scripts\/ci\/validate-bounded-interactions\.cjs/, 'run: node scripts/ci/validate-bounded-interactions.cjs --list'),
      /bounded interaction inventory/i,
    ],
    [
      replaceInJob(workflow, 'test_js', /run: node scripts\/run-bounded-interactions\.cjs --node-evidence/, 'run: node scripts/run-bounded-interactions.cjs --changed-paths none.txt'),
      /skip-free bounded interaction JavaScript contracts/i,
    ],
    [workflow.replaceAll('node-version: "22"', 'node-version: "20"'), /Node(?:\.js)? 22/i],
    [workflow.replaceAll('python-version: "3.11"', 'python-version: "3.12"'), /Python 3\.11/i],
    [workflow.replaceAll('151.0.7922.138', '151.0.7922.139'), /Chrome 151\.0\.7922\.138/i],
    [workflow.replaceAll('ExpectedMajorVersion 18', 'ExpectedMajorVersion 16'), /PostgreSQL 18/i],
    [
      workflow.replaceAll('9.0.2-essentials_build-www.gyan.dev', '9.0.3-essentials_build-www.gyan.dev'),
      /FFmpeg 9\.0\.2-essentials_build-www\.gyan\.dev/i,
    ],
    [
      replaceInJob(workflow, 'test_js', /cache:\s*npm/, 'cache: false'),
      /npm cache/i,
    ],
    [
      replaceInJob(workflow, 'test_js', /cache-dependency-path:\s*package-lock\.json/, 'cache-dependency-path: package.json'),
      /package-lock\.json/i,
    ],
    [
      replaceInJob(workflow, 'test_components', /uses: actions\/checkout@v5\r?\n/, 'uses: actions/checkout@v5\n        with:\n'),
      /empty with: block/i,
    ],
    [
      replaceInJob(workflow, 'e2e_phase7', /      admin_result: [^\r\n]*\r?\n/, ''),
      /Phase 7 job must output the admin suite's own result/,
    ],
    [
      replaceInJob(workflow, 'e2e_phase7', /(id: phase7_results\r?\n\s+if: )\$\{\{ always\(\) \}\}/, '$1${{ success() }}'),
      /always-running suite result report/,
    ],
    [
      workflow.replace("${{ needs.e2e_phase7.outputs.auth_result || 'skipped' }}", '${{ needs.e2e_phase7.result }}'),
      /every verification gate must read the Phase 7 auth suite's own result/,
    ],
    [
      workflow.replace("PHASE7_ADMIN_BOUNDARY_RESULT: ${{ needs.e2e_phase7_boundary.outputs.admin_result || 'skipped' }}", ''),
      /every verification gate must read the Phase 7 admin suite as both shards' joined result/,
    ],
    [
      replaceInJob(workflow, 'e2e_phase7_boundary', /      admin_result: [^\r\n]*\r?\n/, ''),
      /Phase 7 capability-boundary job must output its admin shard's own result/,
    ],
    [
      replaceInJob(workflow, 'test_python', /enable-cache:\s*false/, 'enable-cache: true'),
      /pinned uncached uv/i,
    ],
    [
      replaceInJob(workflow, 'test_python', /-r requirements\.txt/, '-r requirements-runtime.txt'),
      /uv install of requirements\.txt/i,
    ],
    [
      replaceInJob(workflow, 'test_js', /-r requirements-runtime\.txt/, '-r requirements.lock'),
      /uv install of requirements-runtime\.txt/i,
    ],
    [
      replaceInJob(workflow, 'test_js', /^\s+timeout-minutes:.*\r?\n/m, ''),
      /timeout/i,
    ],
    [workflow.replaceAll('--allowed-skips', '--ignore-skips'), /allowed skips/i],
    [workflow.replaceAll('--pytest-collection', '--ignore-collection'), /pytest collection/i],
    [
      replaceInJob(workflow, 'test_js', /if:\s*\$\{\{\s*always\(\)\s*\}\}/, 'if: ${{ success() }}'),
      /version manifest.*always/i,
    ],
    [
      replaceInJob(workflow, 'test_js', /version-manifest/g, 'tool-versions'),
      /version manifest/i,
    ],
    [
      replaceInJob(workflow, 'test_js', /steps:/, 'env:\n      LEAKED_TOKEN: ${{ secrets.ALBUM_HAVEN_FIXTURES_TOKEN }}\n    steps:'),
      /portable.*secret|fork.*secret/i,
    ],
  ];
  for (const [changedWorkflow, expectedError] of workflowMutations) {
    assertWorkflowDrift(validator, workflow, changedWorkflow, expectedError);
  }

  const unpinnedFfmpeg = requirements.replace('imageio-ffmpeg==0.8.2', 'imageio-ffmpeg');
  assert.match(
    validator.validateDependencyContract(unpinnedFfmpeg).join('\n'),
    /imageio-ffmpeg 0\.8\.2/i,
  );
});


test('foundation validator rejects every test family losing its review-success dependency or condition', () => {
  const validator = require(validatorPath);
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  for (const job of [
    'test_js', 'test_components', 'test_node_windows', 'test_python', 'e2e_production_parity',
    'e2e_phase7', 'e2e_mobile', 'e2e_functional', 'e2e_performance_ci', 'e2e_performance_library_image',
  ]) {
    assertWorkflowDrift(validator, workflow,
      replaceInJob(workflow, job, /      - review_prerequisites\r?\n/, ''),
      /review_prerequisites dependency/);
    assertWorkflowDrift(validator, workflow,
      replaceInJob(workflow, job, /needs\.review_prerequisites\.result == 'success'/, "needs.review_prerequisites.result != 'cancelled'"),
      /successful review prerequisite/);
    assertWorkflowDrift(validator, workflow,
      replaceInJob(workflow, job, /!cancelled\(\)/, 'always()'),
      /cancellable job condition/);
  }
});

test('each job starts in its wave of tests/ci/ci-waves.json, after the longer jobs have taken the first slots', () => {
  const validator = require(validatorPath);
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  assert.deepEqual(validator.validateWorkflowContract(workflow), []);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'test_android_instrumentation_wave2', /      - start_wave_two\r?\n/, ''),
    /test_android_instrumentation_wave2 must start in wave 2: it needs start_wave_two alone/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'test_python_wave2', /      - start_wave_two\r?\n/, ''),
    /test_python_wave2 must start in wave 2/);
  // Python, phone and Android unit jobs start in wave one, their copies in wave two.
  for (const original of ['test_python', 'e2e_mobile', 'test_android']) {
    assertWorkflowDrift(validator, workflow,
      replaceInJob(workflow, original, /      - codex_review\r?\n/, '      - codex_review\n      - start_wave_two\n'),
      new RegExp(`${original} starts in wave one and must not wait for start_wave_two`));
  }
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'test_js', /needs\.start_wave_three\.result == 'success' && /, ''),
    /test_js must start in wave 3/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'ci_ownership', /      - start_wave_three\r?\n/, '      - start_wave_two\n'),
    /ci_ownership must start in wave 3/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'e2e_functional', /      - codex_review\r?\n/, '      - codex_review\n      - start_wave_two\n'),
    /e2e_functional starts in wave one and must not wait for start_wave_two/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'start_wave_two', /run: echo "[^"]*"/, 'run: npm ci'),
    /start_wave_two must only order the waves, on ubuntu-latest: one step that echoes, no timer/);
  // A timer is back.
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'start_wave_three', /run: echo "[^"]*"/, 'run: sleep 45'),
    /start_wave_three must only order the waves, on ubuntu-latest: one step that echoes, no timer/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'start_wave_three', /      - start_wave_two\r?\n/, ''),
    /start_wave_three must need only review_scope, review_prerequisites, start_wave_two/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'start_wave_two', /  start_wave_two:/, '  start_wave_2:'),
    /must keep the start_wave_two job/);
  // A test job the waves file does not name, and a name it holds that the workflow does not define.
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'e2e_production_parity', /  e2e_production_parity:/, '  e2e_production_parity_two:'),
    /names e2e_production_parity, which pr-gates.yml does not define\ne2e_production_parity_two runs with the tests but has no wave/);
});

// A Python shard's name and its pytest shard carry the total of tests/ci/ci-waves.json's units, since a copy's
// strategy.job-total is only its own list's length: test_python_wave2 running shards 1 to 7 would otherwise name them n/7.
test('the Python shards carry the total of their units, not the job-total of the definition that runs them', () => {
  const { unitsOf } = require('../../scripts/ci/ci-waves.cjs');
  const { jobSource } = require('../../scripts/ci/workflow-source.cjs');
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  const total = unitsOf('test_python').length;
  assert.equal(total, 12);
  for (const definition of ['test_python', 'test_python_wave2']) {
    const job = jobSource(workflow, definition);
    assert.match(job, new RegExp(`name: "Python Tests: \\$\\{\\{ matrix\\.shard \\}\\}/${total}"`), definition);
    assert.match(job, new RegExp(`ALBUM_HAVEN_PYTEST_SHARD: \\$\\{\\{ matrix\\.shard \\}\\}/${total}\\r?\\n`), definition);
    assert.doesNotMatch(job, /strategy\.job-(total|index)/, definition);
  }
});

// One source. A copy differs from its original only in its id,
// needs, if and matrix list; every other key is an alias of the original's anchor, so a change to the original is a
// change to the copy, and each definition reads its own list behind the empty-list guard.
test('a split job and its copy are one source but for id, needs, if and matrix list', () => {
  const validator = require(validatorPath);
  // A Windows checkout ends its lines with CRLF (core.autocrlf): the rule holds on both, and each drift below is
  // written on LF lines and checked with either line end, so no mutation passes because its text was not found.
  const checkedOut = fs.readFileSync(workflowPath, 'utf8');
  const workflow = checkedOut.replace(/\r\n/g, '\n');
  for (const lineEnds of [workflow, workflow.replace(/\n/g, '\r\n')]) assert.deepEqual(validator.splitDefinitionErrors(lineEnds), []);
  const drift = (job, pattern, replacement, expected) => {
    const changed = replaceInJob(workflow, job, pattern, replacement);
    assert.notEqual(changed, workflow);
    for (const lineEnds of [changed, changed.replace(/\n/g, '\r\n')]) {
      assert.match(validator.splitDefinitionErrors(lineEnds).join('\n'), expected);
    }
  };
  // A key written out instead of aliased, though the same today.
  drift('test_android_instrumentation_wave2', /    runs-on: \*instrumentation-runs-on\n/, '    runs-on: ubuntu-latest\n',
    /test_android_instrumentation_wave2's runs-on must be an alias of test_android_instrumentation's/);
  // A key the copy changes, adds or drops: services, env and permissions are shared as much as the steps.
  drift('test_android_instrumentation_wave2', /    timeout-minutes: \*instrumentation-timeout-minutes\n/, '    timeout-minutes: 45\n',
    /test_android_instrumentation_wave2 must keep test_android_instrumentation's timeout-minutes/);
  drift('test_android_instrumentation_wave2', /    services: \*instrumentation-services\n/, '',
    /test_android_instrumentation_wave2 must keep test_android_instrumentation's services/);
  drift('test_android_instrumentation_wave2', /    env: \*instrumentation-env\n/, '    env:\n      UPDATE_LEG: false\n',
    /test_android_instrumentation_wave2 must keep test_android_instrumentation's env/);
  drift('test_android_instrumentation_wave2', /    permissions: \*instrumentation-permissions\n/, '    permissions: *instrumentation-permissions\n    concurrency: one\n',
    /test_android_instrumentation_wave2 must keep test_android_instrumentation's concurrency/);
  drift('e2e_performance_ci_wave3', /    defaults: \*performance-defaults\n/, '', /e2e_performance_ci_wave3 must keep e2e_performance_ci's defaults/);
  drift('e2e_performance_ci_wave3', /      fail-fast: \*performance-fail-fast\n/, '      fail-fast: true\n', /must keep e2e_performance_ci's strategy fail-fast/);
  drift('e2e_performance_ci_wave3', /      fail-fast: \*performance-fail-fast\n/, '      fail-fast: *performance-fail-fast\n      max-parallel: 2\n', /must keep e2e_performance_ci's strategy max-parallel/);
  // The condition differs from the original's by more than its start job and list; the needs by more than the start job.
  drift('test_android_instrumentation_wave2', /needs\.review_scope\.outputs\.run_android == 'true'/, "needs.review_scope.outputs.run_test_js == 'true'",
    /test_android_instrumentation_wave2's condition must be test_android_instrumentation's but for its start job and its list/);
  drift('e2e_performance_ci_wave3', /      - codex_review\n/, '', /e2e_performance_ci_wave3 must need what e2e_performance_ci needs but for its start job/);
  // A definition that reads another's list, has no empty-list guard, or loses the placeholder of an empty matrix.
  drift('test_android_instrumentation_wave2', /fromJSON\(needs\.review_scope\.outputs\.test_android_instrumentation_wave2_json != '\[\]' && needs\.review_scope\.outputs\.test_android_instrumentation_wave2_json/,
    "fromJSON(needs.review_scope.outputs.test_android_instrumentation_wave1_json != '[]' && needs.review_scope.outputs.test_android_instrumentation_wave1_json",
    /test_android_instrumentation_wave2's matrix must read only its own list, test_android_instrumentation_wave2_json/);
  drift('e2e_performance_ci', / && needs\.review_scope\.outputs\.e2e_performance_ci_wave1_json != '\[\]' /, ' ', /e2e_performance_ci must be skipped when its list is empty/);
  drift('e2e_performance_ci_wave3', / \|\| '\["none"\]'\) \}\}/, ') }}', /e2e_performance_ci_wave3's matrix must read only its own list/);
  // A missing copy.
  drift('test_android_instrumentation_wave2', /  test_android_instrumentation_wave2:/, '  test_android_instrumentation_two:',
    /pr-gates.yml must define test_android_instrumentation and its copy test_android_instrumentation_wave2/);
  // Every copy, the four of 0.12.211 too: missing, steps written out, the reuse key or empty-list guard changed.
  const ciWaves = require('../../scripts/ci/ci-waves.cjs');
  assert.equal(ciWaves.copies().length, 6);
  for (const [original, { copy }] of Object.entries(ciWaves.WAVES.split)) {
    drift(copy, new RegExp(`  ${copy}:`), `  ${copy}_other:`, new RegExp(`pr-gates.yml must define ${original} and its copy ${copy}`));
    drift(copy, /    steps: \*[a-z-]+\n/, '    steps:\n      - run: echo one\n', new RegExp(`${copy} must keep ${original}'s steps`));
    drift(copy, new RegExp(`'${original}'\\) \\}\\}`), `'${copy}') }}`,
      new RegExp(`${copy}'s condition must be ${original}'s but for its start job and its list`));
    drift(original, new RegExp(` && needs\\.review_scope\\.outputs\\.${ciWaves.listOutput(original)} != '\\[\\]' `), ' ',
      new RegExp(`${original} must be skipped when its list is empty`));
    drift(copy, new RegExp(` && needs\\.review_scope\\.outputs\\.${ciWaves.listOutput(copy)} != '\\[\\]' `), ' ',
      new RegExp(`${copy} must be skipped when its list is empty`));
  }
});

test('workflow rules find each job by name, so reordering jobs changes no result', () => {
  const validator = require(validatorPath);
  const workflow = fs.readFileSync(workflowPath, 'utf8').replace(/\r\n/g, '\n');
  const header = /^ {2}e2e_functional:\n/m.exec(workflow);
  const next = /^ {2}[A-Za-z0-9_-]+:\n/m.exec(workflow.slice(header.index + header[0].length));
  const end = header.index + header[0].length + next.index;
  const functional = workflow.slice(header.index, end);
  const without = workflow.slice(0, header.index) + workflow.slice(end);
  const jobs = without.indexOf('\njobs:\n') + '\njobs:\n'.length;
  const moved = `${without.slice(0, jobs)}${functional}${without.slice(jobs)}`;
  assert.notEqual(moved, workflow);
  assert.deepEqual(validator.validateWorkflowContract(moved), []);
});

test('the ownership checks run once, in ci_ownership, on Windows, and nothing but the gate waits for them', () => {
  const validator = require(validatorPath);
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  assert.deepEqual(validator.validateWorkflowContract(workflow), []);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'ci_ownership', /runs-on: windows-2025/, 'runs-on: ubuntu-latest'),
    /ci_ownership must list the tests on windows-2025/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'ci_ownership', / \|\| needs\.review_scope\.outputs\.run_performance == 'true'/, ''),
    /ci_ownership must run whenever functional or performance runs/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'e2e_functional', /      - name: Run functional lanes\r?\n/,
      '      - name: Validate functional shard ownership\n        run: node scripts/ci/validate-functional-shards.cjs --list\n\n      - name: Run functional lanes\n'),
    /only ci_ownership runs node scripts\/ci\/validate-functional-shards\.cjs --list, once/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'ci_ownership', /      - name: Validate performance matrix ownership\r?\n        run: [^\n]+\n/, ''),
    /only ci_ownership runs node scripts\/ci\/validate-performance-matrix\.cjs --list, once/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'e2e_functional', /      - codex_review\r?\n/, '      - codex_review\n      - ci_ownership\n'),
    /no job but the Cloud Verification Gate may wait for ci_ownership/);
});
