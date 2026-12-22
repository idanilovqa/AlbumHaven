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
      replaceInJob(workflow, 'test_python', /runs-on:\s*windows-2025/, 'runs-on: ubuntu-latest'),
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
    [workflow.replaceAll('ExpectedMajorVersion 17', 'ExpectedMajorVersion 16'), /PostgreSQL 17/i],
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

test('the short jobs start in wave two, after the long jobs have taken the first slots', () => {
  const validator = require(validatorPath);
  const workflow = fs.readFileSync(workflowPath, 'utf8');
  assert.deepEqual(validator.validateWorkflowContract(workflow), []);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'test_python', /      - start_wave_two\r?\n/, ''),
    /test_python must start in wave two/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'e2e_mobile', /needs\.start_wave_two\.result == 'success' && /, ''),
    /e2e_mobile must start in wave two/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'e2e_functional', /      - codex_review\r?\n/, '      - codex_review\n      - start_wave_two\n'),
    /e2e_functional is a long job and must not wait for start_wave_two/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'start_wave_two', /run: sleep 45/, 'run: npm ci && sleep 45'),
    /start_wave_two must only wait, on ubuntu-latest/);
  assertWorkflowDrift(validator, workflow,
    replaceInJob(workflow, 'start_wave_two', /  start_wave_two:/, '  start_wave_2:'),
    /must keep the start_wave_two job/);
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
