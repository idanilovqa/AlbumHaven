const test = require('node:test');
const assert = require('node:assert/strict');
const childProcess = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const CHECKER_PATH = path.resolve(__dirname, '..', '..', 'scripts', 'check-e2e-production-parity.cjs');
const PR_AGENT_OUTPUT_GUARD_PATH = path.resolve(
  __dirname,
  '..',
  '..',
  'scripts',
  'require-pr-agent-review-output.cjs',
);
const PACKAGE_PATH = path.resolve(__dirname, '..', '..', 'package.json');
const PR_GATES_PATH = path.resolve(__dirname, '..', '..', '.github', 'workflows', 'pr-gates.yml');
const checkerExists = fs.existsSync(CHECKER_PATH);
const contractTest = checkerExists ? test : test.skip;

function loadChecker() {
  return require(CHECKER_PATH);
}

function scanSnippet(filePath, source) {
  return loadChecker().scanSource({ filePath, source });
}

function ruleIds(result) {
  return new Set((result.violations || []).map((violation) => violation.ruleId));
}

function assertRejected(result, expectedRuleIds) {
  const actual = ruleIds(result);
  for (const expected of expectedRuleIds) {
    assert.equal(actual.has(expected), true, `Expected parity violation ${expected}; got ${[...actual].join(', ')}`);
  }
}

function makeFixtureRepo(t, files) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-parity-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  for (const [relativePath, source] of Object.entries(files)) {
    const target = path.join(root, relativePath);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, source, 'utf8');
  }
  return root;
}

function workflowJobSource(workflow, jobName, nextJobName = null) {
  const start = workflow.indexOf(`  ${jobName}:`);
  const end = nextJobName === null
    ? workflow.length
    : workflow.indexOf(`\n  ${nextJobName}:`, start);
  assert.notEqual(start, -1, `Missing workflow job ${jobName}`);
  if (nextJobName !== null) {
    assert.notEqual(end, -1, `Missing workflow job after ${jobName}: ${nextJobName}`);
  }
  return workflow.slice(start, end);
}

function workflowStepSource(jobSource, stepName, nextStepName = null) {
  const startMarker = `      - name: ${stepName}`;
  const start = jobSource.indexOf(startMarker);
  assert.notEqual(start, -1, `Missing workflow step ${stepName}`);
  if (nextStepName !== null) {
    assert.notEqual(jobSource.indexOf(`\n      - name: ${nextStepName}`, start), -1,
      `Missing workflow step after ${stepName}: ${nextStepName}`);
  }
  // A named later boundary may have new diagnostic steps inserted before it.
  // Keep assertions scoped to this step, including its own failure policy.
  const nextStep = jobSource.indexOf('\n      - ', start + startMarker.length);
  const end = nextStep === -1 ? jobSource.length : nextStep;
  return jobSource.slice(start, end);
}

for (const newline of ['\n', '\r\n']) {
  test(`workflow step extraction isolates optional diagnostics (${JSON.stringify(newline)})`, () => {
    const source = [
      '      - name: Run Codex',
      '        uses: ./.tmp/codex-action',
      '      - name: Encrypt private Codex diagnostics',
      '        if: always()',
      '        continue-on-error: true',
      '        run: encrypt',
      '      - name: Collect private Codex usage',
      '        run: collect',
    ].join(newline);
    const action = workflowStepSource(source, 'Run Codex', 'Collect private Codex usage');
    assert.match(action, /uses: \.\/\.tmp\/codex-action/);
    assert.doesNotMatch(action, /diagnostics|collect|^        (?:if|continue-on-error):/m);
    for (const policy of ['if: false', 'continue-on-error: true']) {
      const changed = source.replace('        uses:', `        ${policy}${newline}        uses:`);
      assert.match(workflowStepSource(changed, 'Run Codex', 'Collect private Codex usage'),
        /^        (?:if|continue-on-error):/m);
    }
    assert.throws(() => workflowStepSource(source, 'Run Codex', 'Missing output guard'),
      /Missing workflow step after/);
  });
}

test('production parity checker module exists', () => {
  assert.equal(
    checkerExists,
    true,
    'Missing scripts/check-e2e-production-parity.cjs',
  );
});

contractTest('exports the scanRepo, scanSource, and report API', () => {
  const checker = loadChecker();
  assert.equal(typeof checker.scanRepo, 'function');
  assert.equal(typeof checker.scanSource, 'function');
  assert.equal(typeof checker.report, 'function');
});

contractTest('package and PR gates expose a blocking static production-parity check', () => {
  const packageJson = JSON.parse(fs.readFileSync(PACKAGE_PATH, 'utf8'));
  const workflow = fs.readFileSync(PR_GATES_PATH, 'utf8');

  assert.equal(
    packageJson.scripts['check:e2e-production-parity'],
    'node scripts/check-e2e-production-parity.cjs',
  );
  assert.match(workflow, /^  e2e_production_parity:\r?$/m);
  assert.match(workflow, /run: npm run check:e2e-production-parity/);
  assert.match(workflow, /^\s+- e2e_production_parity\r?$/m);
  assert.match(workflow, /PRODUCTION_PARITY_RESULT: \$\{\{ needs\.e2e_production_parity\.result \}\}/);
  const functionalJob = workflowJobSource(workflow, 'e2e_functional', 'e2e_performance_ci');
  const performanceJob = workflowJobSource(workflow, 'e2e_performance_ci', 'review_scope');
  for (const job of [functionalJob, performanceJob]) {
    assert.doesNotMatch(job, /if: \$\{\{ false \}\}/);
    assert.match(
      job,
      /github\.event\.pull_request\.head\.repo\.full_name == github\.repository/,
    );
  }
});

contractTest('JavaScript PR gate provisions the Python used by physical-tag helper tests', () => {
  const workflow = fs.readFileSync(PR_GATES_PATH, 'utf8');
  const javascriptJob = workflowJobSource(workflow, 'test_js', 'test_python');

  assert.match(javascriptJob, /uses: actions\/setup-python@v5/);
  assert.match(javascriptJob, /python-version: "3\.11"/);
  assert.match(javascriptJob, /uv pip install --system --compile-bytecode --python "\$\{\{ env\.pythonLocation \}\}" -r requirements-runtime\.txt/);
  assert.match(
    javascriptJob,
    /\$env:PLAYWRIGHT_PYTHON = Join-Path \$env:pythonLocation "python\.exe"[\s\S]*run-node-tests\.cjs --windows/,
  );
});

contractTest('portable JavaScript gate forwards the setup-python executable to physical-tag helpers', () => {
  const workflow = fs.readFileSync(PR_GATES_PATH, 'utf8');
  const portableJob = workflowJobSource(workflow, 'test_js', 'test_components');

  assert.match(
    portableJob,
    /name: Run JavaScript tests\s+env:\s+PLAYWRIGHT_PYTHON: \$\{\{ env\.pythonLocation \}\}\/bin\/python\s+run: npm run test:js:all/,
  );
});

contractTest('hosted review gates fail closed without credentials and run their review actions when configured', () => {
  const workflow = fs.readFileSync(PR_GATES_PATH, 'utf8');
  const prAgentJob = workflowJobSource(workflow, 'pr_agent_review', 'codex_review_plan');
  const codexJob = workflowJobSource(workflow, 'codex_review', 'review_prerequisites');
  const prAgentCredentialGuard = workflowStepSource(
    prAgentJob,
    'Require OpenAI credential for PR Agent review',
    'PR Agent action step',
  );
  const prAgentAction = workflowStepSource(
    prAgentJob,
    'PR Agent action step',
    'Encrypt private PR Agent usage',
  );
  const prAgentOutputGuard = workflowStepSource(prAgentJob, 'Require PR Agent review output');
  const codexCredentialGuard = workflowStepSource(
    codexJob,
    'Require OpenAI credential for Codex review',
    'Checkout',
  );
  const codexCheckout = workflowStepSource(codexJob, 'Checkout', 'Set up Node.js for review coverage');
  const codexAction = workflowStepSource(codexJob, 'Run Codex', 'Collect private Codex usage');
  const codexOutputGuard = workflowStepSource(
    codexJob,
    'Require Codex review output file',
    'Upload Codex review output',
  );
  const codexArtifact = workflowStepSource(
    codexJob,
    'Upload Codex review output',
    'Post Codex feedback',
  );
  const codexComment = workflowStepSource(codexJob, 'Post Codex feedback');

  assert.doesNotMatch(prAgentJob, /^    env:\r?\n\s+PR_AGENT_OPENAI_API_KEY:/m);
  assert.match(prAgentCredentialGuard, /PR_AGENT_OPENAI_API_KEY: \$\{\{ secrets\.OPENAI_API_KEY \}\}/);
  assert.match(prAgentCredentialGuard, /if \[\[ -z "\$\{PR_AGENT_OPENAI_API_KEY:-\}" \]\]; then[\s\S]*?exit 1/);
  assert.doesNotMatch(prAgentCredentialGuard, /^        continue-on-error:/m);
  assert.match(
    prAgentAction,
    /- name: PR Agent action step\r?\n\s+id: pr_agent\r?\n\s+uses: the-pr-agent\/pr-agent@7267ae1f7b855e7d4a3a34918d9b6c5683db3c12/,
  );
  assert.doesNotMatch(prAgentAction, /^        (?:if|continue-on-error):/m);
  assert.match(prAgentAction, /OPENAI_KEY: \$\{\{ secrets\.OPENAI_API_KEY \}\}/);
  assert.match(prAgentAction, /github_action_config\.auto_review: "\$\{\{ github\.event\.action != 'synchronize' \}\}"/);
  assert.match(prAgentAction, /github_action_config\.auto_describe: "false"/);
  assert.match(prAgentAction, /github_action_config\.auto_improve: "false"/);
  assert.match(
    prAgentAction,
    /github_action_config\.pr_actions: '\["opened", "reopened", "ready_for_review", "labeled", "unlabeled"\]'/,
  );
  assert.match(prAgentAction, /github_action_config\.handle_push_trigger: "\$\{\{ github\.event\.action == 'synchronize' \}\}"/);
  assert.match(prAgentAction, /github_action_config\.push_commands: .*\["\/review -i"\].*\["\/review"\]/);
  assert.match(prAgentAction, /github_action_config\.enable_output: "true"/);
  assert.match(prAgentOutputGuard, /PR_AGENT_REVIEW_OUTPUT: \$\{\{ steps\.pr_agent\.outputs\.review \}\}/);
  assert.match(prAgentOutputGuard, /run: node scripts\/require-pr-agent-review-output\.cjs/);
  assert.doesNotMatch(prAgentOutputGuard, /^        (?:if|continue-on-error):/m);
  assert.doesNotMatch(prAgentOutputGuard, /(?:PR_AGENT_)?OPENAI_API_KEY/);
  assert.doesNotMatch(prAgentJob, /[Ss]kip.*(?:credential|key)|if:.*PR_AGENT_OPENAI_API_KEY/);

  assert.doesNotMatch(codexJob, /^    env:\r?\n\s+CODEX_OPENAI_API_KEY:/m);
  assert.match(codexCredentialGuard, /CODEX_OPENAI_API_KEY: \$\{\{ secrets\.OPENAI_API_KEY \}\}/);
  assert.match(codexCredentialGuard, /if \[\[ -z "\$\{CODEX_OPENAI_API_KEY:-\}" \]\]; then[\s\S]*?exit 1/);
  assert.doesNotMatch(codexCredentialGuard, /^        continue-on-error:/m);
  assert.match(codexAction, /- name: Run Codex\r?\n\s+id: run_codex\r?\n\s+uses: \.\/\.tmp\/codex-action/);
  assert.doesNotMatch(codexAction, /^        (?:if|continue-on-error):/m);
  assert.match(codexAction, /openai-api-key: \$\{\{ secrets\.OPENAI_API_KEY \}\}/);
  assert.match(codexAction, /output-file: \.tmp\/codex-integration\/result\.json/);
  assert.match(codexJob, /validate-codex-review-batches\.cjs final.*--output codex-output\.md/);
  assert.match(codexCheckout, /ref: \$\{\{ github\.sha \}\}/);
  assert.match(codexJob, /^      issues: write\r?\n      pull-requests: write$/m);
  assert.match(codexOutputGuard, /run: test -s codex-output\.md/);
  assert.match(codexArtifact, /if: \$\{\{ always\(\) \}\}/);
  assert.match(codexArtifact, /uses: actions\/upload-artifact@v4/);
  assert.match(codexArtifact, /name: codex-review-output/);
  assert.match(codexArtifact, /path: codex-output\.md/);
  assert.match(codexArtifact, /if-no-files-found: error/);
  assert.match(codexComment, /uses: actions\/github-script@v7/);
  assert.match(codexComment, /fs\.readFileSync\('codex-output\.md', 'utf8'\)\.trim\(\)/);
  assert.match(codexComment, /Buffer\.byteLength\(report, 'utf8'\) <= 60000/);
  assert.match(codexComment, /codex-review-output artifact/);
  assert.match(codexComment, /body,/);
  for (const repositoryControlledStep of [codexCheckout, codexOutputGuard, codexArtifact, codexComment]) {
    assert.doesNotMatch(repositoryControlledStep, /OPENAI_API_KEY|CODEX_OPENAI_API_KEY/);
  }
  assert.doesNotMatch(codexJob, /^    outputs:/m);
  assert.doesNotMatch(workflow, /^  codex_review_comment:/m);
  assert.doesNotMatch(workflow, /needs\.codex_review\.outputs|steps\.run_codex\.outputs/);
  assert.doesNotMatch(codexJob, /[Ss]kip.*(?:credential|key)|if:.*CODEX_OPENAI_API_KEY/);

});

contractTest('hosted review jobs run after scope and before E2E without test dependencies', () => {
  const workflow = fs.readFileSync(PR_GATES_PATH, 'utf8');
  const prAgentJob = workflowJobSource(workflow, 'pr_agent_review', 'codex_review_plan');
  const codexJob = workflowJobSource(workflow, 'codex_review', 'review_prerequisites');

  for (const reviewJob of [prAgentJob, codexJob]) {
    const condition = reviewJob.match(/^    if: .*$/m)?.[0] || '';
    assert.match(reviewJob, /needs:\s*\r?\n\s+- review_scope/);
    assert.doesNotMatch(reviewJob, /needs:[\s\S]*?- e2e_/);
    assert.match(condition, /if: \$\{\{ !cancelled\(\)/);
    assert.match(condition, /needs\.review_scope\.result == 'success'/);
  }
});

test('PR Agent review-output guard accepts the flat clear-finding schema without gating review metadata', () => {
  const { parseReviewOutput } = require(PR_AGENT_OUTPUT_GUARD_PATH);
  for (const security of [undefined, 'No', ' none\n', 'FALSE', false]) {
    const review = {
      key_issues_to_review: [], security_concerns: security,
      'estimated_effort_to_review_[1-5]': 5, score: 20, relevant_tests: 'No',
    };
    const raw = JSON.stringify(review);
    assert.deepEqual(parseReviewOutput(raw), JSON.parse(raw));
  }
});

test('PR Agent review-output guard rejects actionable key issues and security concerns', () => {
  const { parseReviewOutput } = require(PR_AGENT_OUTPUT_GUARD_PATH);
  const finding = { relevant_file: 'music_app/routes/auth_asgi.py', issue_header: 'Cookie Invalidation',
    issue_content: 'An invalid link clears an existing transaction.', start_line: 645, end_line: 655 };
  for (const review of [
    { key_issues_to_review: [finding], security_concerns: 'No', score: 100 },
    { key_issues_to_review: [], security_concerns: 'Cross-site state invalidation: an active flow can be cancelled.' },
    { key_issues_to_review: [], security_concerns: 'No exposed secrets, but SQL injection remains.' },
  ]) assert.throws(() => parseReviewOutput(JSON.stringify(review)), /issues|security/i);
});

test('PR Agent review-output guard rejects missing findings and malformed or unknown schemas', () => {
  const { parseReviewOutput } = require(PR_AGENT_OUTPUT_GUARD_PATH);
  for (const invalid of [undefined, '', ' ', 'null', '[]', '"review"', '{}', '{broken',
    JSON.stringify({ review: { key_issues_to_review: [] } }),
    JSON.stringify({ 'estimated_effort_to_review_[1-5]': 2 }),
    ...[null, false, 'No', {}, 0].map(value => JSON.stringify({ key_issues_to_review: value })),
    ...[null, '', true, 0, [], {}].map(value => JSON.stringify({ key_issues_to_review: [], security_concerns: value })),
    JSON.stringify({ key_issues_to_review: [], security_findings: ['unrecognized finding schema'] }),
  ]) assert.throws(() => parseReviewOutput(invalid));
});

test('PR Agent review-output guard CLI fails closed for missing output', () => {
  const env = { ...process.env };
  delete env.PR_AGENT_REVIEW_OUTPUT;
  const missing = childProcess.spawnSync(process.execPath, [PR_AGENT_OUTPUT_GUARD_PATH], {
    cwd: path.dirname(PR_AGENT_OUTPUT_GUARD_PATH),
    encoding: 'utf8',
    env,
  });
  assert.equal(missing.status, 1);
  assert.match(missing.stderr, /::error::PR Agent completed without producing/);

  const valid = childProcess.spawnSync(process.execPath, [PR_AGENT_OUTPUT_GUARD_PATH], {
    cwd: path.dirname(PR_AGENT_OUTPUT_GUARD_PATH),
    encoding: 'utf8',
    env: { ...process.env, PR_AGENT_REVIEW_OUTPUT: '{"key_issues_to_review":[],"security_concerns":"No","estimated_effort_to_review_[1-5]":2}' },
  });
  assert.equal(valid.status, 0, valid.stderr);
  const findings = childProcess.spawnSync(process.execPath, [PR_AGENT_OUTPUT_GUARD_PATH], {
    encoding: 'utf8', env: { ...process.env,
      PR_AGENT_REVIEW_OUTPUT: '{"key_issues_to_review":[{"issue_content":"Must block downstream tests"}],"security_concerns":"No"}' },
  });
  assert.equal(findings.status, 1);
  assert.match(findings.stderr, /::error::PR Agent.*issues/i);
});

contractTest('allows isolated pre-start setup, generated media, and annotated read-only measurement', () => {
  const setup = scanSnippet('tests/e2e/support/seedIsolatedLibrary.py', `
def seed_before_start(connection, temp_root, provider_port):
    connection.execute("select payload from app.e2e_problematic_file_fixture_seeds")
    generated_media = temp_root / "generated" / "track.mp3"
    provider_base_url = f"http://127.0.0.1:{provider_port}/musicbrainz"
    seed_normal_product_tables(connection, generated_media, provider_base_url)
  `);
  const browser = scanSnippet('tests/e2e/helpers/performanceMeasurements.js', `
// parity-check: allow-read-only-measurement-evaluate -- browser performance sampling
const metrics = await page.evaluate(() => ({
  heap: performance.memory?.usedJSHeapSize || 0,
  width: document.documentElement.clientWidth,
}));
// parity-check: allow-read-only-measurement-evaluate -- local calculations over DOM measurements
const bounds = await locator.evaluate((element) => {
  const rect = element.getBoundingClientRect();
  const width = rect.width;
  const keys = Object.keys(element.dataset).sort();
  return { keys, width, visible: width > 0 };
});
  `);

  assert.deepEqual(setup.violations, []);
  assert.deepEqual(browser.violations, []);
});

contractTest('atomic evaluateAll reads require a nearby annotation without allowing mutation', () => {
  const unannotated = scanSnippet('tests/e2e/actions/coverLookupActions.js', `
return cards.evaluateAll((elements, selectors) => elements.map((card) => ({
  resolution: card.querySelector(selectors.resolution)?.textContent || '',
})), { resolution: pom.localCoverResolutionWithinCardSelector });
  `);
  assertRejected(unannotated, ['behavior-driving-evaluate']);

  const annotated = scanSnippet('tests/e2e/actions/coverLookupActions.js', `
// parity-check: allow-read-only-measurement-evaluate -- atomically read rendered cover candidate evidence
return cards.evaluateAll((elements, selectors) => elements.map((card) => ({
  resolution: card.querySelector(selectors.resolution)?.textContent || '',
})), { resolution: pom.localCoverResolutionWithinCardSelector });
  `);
  assert.deepEqual(annotated.violations, []);

  const annotatedMutation = scanSnippet('tests/e2e/actions/coverLookupActions.js', `
// parity-check: allow-read-only-measurement-evaluate -- annotation must not permit mutation
return cards.evaluateAll((elements) => {
  elements[0].setAttribute('data-selected', '1');
  return elements.length;
});
  `);
  assertRejected(annotatedMutation, ['behavior-driving-evaluate']);
});

contractTest('a service worker outage probe is the one annotated GET evaluate may send', () => {
  const probe = (annotation, receiver, body) => scanSnippet('tests/e2e/helpers/instantReturnHelpers.js', `
${annotation}
const answers = await Promise.all(context.serviceWorkers().map(worker => ${receiver}.evaluate(() => (
  ${body}
))));
  `);
  const annotation = '// parity-check: allow-service-worker-outage-probe: only the worker\'s own GET proves its network is cut.';
  const allowed = "fetch('/app-copy/account', { cache: 'no-store' }).then(() => 'online', () => 'offline')";
  assert.deepEqual(probe(annotation, 'worker', allowed).violations, []);

  assertRejected(probe('', 'worker', allowed), ['behavior-driving-evaluate']);
  assertRejected(
    probe('// parity-check: allow-read-only-measurement-evaluate: a GET', 'worker', allowed),
    ['behavior-driving-evaluate'],
  );
  assertRejected(probe(annotation, 'page', allowed), ['behavior-driving-evaluate']);
  for (const body of [
    "fetch('/app-copy/account', { cache: 'no-store', method: 'POST' }).then(() => 'online', () => 'offline')",
    "fetch('/app-copy/account').then(() => 'online', () => 'offline')",
    "fetch('/app-copy/account', { cache: 'no-store' }).then((response) => response.text())",
    `${allowed} && fetch('/app-copy/account', { cache: 'no-store' }).then(() => 'online', () => 'offline')`,
    `${allowed} && localStorage.setItem('offline', '1')`,
  ]) {
    assertRejected(probe(annotation, 'worker', body), ['behavior-driving-evaluate']);
  }
});

contractTest('rejects production branches and production references to test-only seams', () => {
  for (const [filePath, source] of [
    ['app.py', 'if os.environ.get("PLAYWRIGHT_MANAGED_APP"): start_fixture_app()'],
    ['config.py', 'TESTING = os.getenv("TESTING") == "1"'],
    ['music_app/routes/read.py', 'if E2E: return fixture_payload'],
    ['music_app/services/library.py', 'select * from app.e2e_problematic_file_fixture_seeds'],
    ['music_app/routes/debug.py', '@router.get("/__e2e/ready")'],
  ]) {
    assertRejected(scanSnippet(filePath, source), ['production-test-seam']);
  }
});

contractTest('rejects support apps that augment or internally initialize the production app', () => {
  const result = scanSnippet('tests/e2e/support/augmentedApp.py', `
app = create_asgi_app()
app.include_router(test_router)
app.add_middleware(FixtureMiddleware)
app.state.library_state = injected_state
hydrate_library_state_for_config(app.state.library_state, config)
start_runtime_workers(app)
  `);

  assertRejected(result, ['production-app-augmentation']);
});

contractTest('rejects support decorators, arbitrary app state injection, and post-factory control hooks', () => {
  const augmentations = [
    "@app.get('/__e2e/state')\ndef e2e_state(): return {}",
    "@app.post('/__e2e/reset')\ndef e2e_reset(): return {'ok': True}",
    "@app.middleware('http')\nasync def fixture_middleware(request, call_next): return await call_next(request)",
    'app.state.fixture_payload = seeded_payload',
    'app.state.sampler = install_sampler(app)',
    'state_service.init_state(app)',
    'start_background_refresh_for_state(app.state.library_state)',
    'start_sampler(app)',
    'install_control_hooks(app)',
  ];
  for (const augmentation of augmentations) {
    const result = scanSnippet(
      'tests/e2e/support/controlledApp.py',
      `app = create_asgi_app()\n${augmentation}`,
    );
    assertRejected(result, ['production-app-augmentation']);
  }
});

contractTest('allows the exact production worker launcher call and no other worker start', () => {
  const scanWorkerApp = (body, importLine = 'from music_app.worker.supervisor import start_worker_supervisor') => (
    scanSnippet('tests/e2e/support/workerModeApp.py', `${importLine}\napp = create_asgi_app()\n${body}`)
  );
  const exact = 'worker_supervisor = start_worker_supervisor(app.state.config, source=ROOT)';
  assert.deepEqual(scanWorkerApp(exact).violations, []);
  assert.deepEqual(scanWorkerApp(
    'worker_supervisor = start_worker_supervisor(app.state.config, source=ROOT, stderr_path=worker_log_path)',
  ).violations, []);

  for (const augmentation of [
    'start_worker_supervisor_fixture(app)',
    'start_fixture_worker(app)',
    'install_worker_supervisor(app)',
    'start_worker_supervisor(fixture_config, source=ROOT)',
    'start_worker_supervisor(app.state.config, source=ROOT, command=[sys.executable, "fixture_worker.py"])',
    'start_worker_supervisor(app.state.config, source=ROOT, extra_arguments=["--fixture"])',
    'start_worker_supervisor(app.state.config, source=ROOT, environment={"FIXTURE": "1"})',
    'start_worker_supervisor(app.state.config, source=ROOT, python=fixture_python)',
    'start_worker_supervisor(app.state.config, source=ROOT, identity_marker="fixture")',
    'start_worker_supervisor(app.state.config, source=ROOT, **fixture_options)',
    'start_worker_supervisor(app.state.config, source=ROOT, stderr_path=worker_log_path, command=fixture)',
  ]) {
    assertRejected(scanWorkerApp(augmentation), ['production-app-augmentation']);
  }

  // The exempt call must be the production function: imported from its module and bound to nothing else.
  for (const importLine of [
    '',
    'from fixture_workers import start_worker_supervisor',
    'from fixture_workers import start_fixture as start_worker_supervisor',
    'from music_app.worker.supervisor import start_worker_supervisor\ndef start_worker_supervisor(config, source): pass',
    'from music_app.worker.supervisor import start_worker_supervisor\nstart_worker_supervisor = start_fixture',
  ]) {
    assertRejected(scanWorkerApp(exact, importLine), ['production-app-augmentation']);
  }
});

contractTest('rejects general Playwright and E2E observation in production but ignores harmless TESTING prose', () => {
  for (const [filePath, source] of [
    ['app.py', 'port = os.getenv("PLAYWRIGHT_PORT")'],
    ['config.py', 'if config.get("PLAYWRIGHT_BROWSER"): enable_browser_mode()'],
    ['music_app/runtime.py', 'enabled = os.environ.get("E2E_MODE") == "1"'],
    ['music_app/routes/read.py', 'if settings.E2E_SEED_KEY: return fixture_payload'],
    ['music_app/services/runtime.py', 'if config.get("TESTING"): return fixture_payload'],
  ]) {
    assertRejected(scanSnippet(filePath, source), ['production-test-seam']);
  }

  const harmless = scanSnippet('music_app/services/library.py', `
# TESTING notes belong in contributor prose, not runtime behavior.
HELP_TEXT = "TESTING guidance is documented for maintainers."
def load_library(config): return config['ALBUM_HAVEN_APP_DATABASE_URL']
  `);
  assert.deepEqual(harmless.violations, []);
});

contractTest('allows sampler helper declarations before app startup', () => {
  const pythonHelper = scanSnippet('tests/e2e/support/sampler.py', `
def start_sampler(sample_interval, output_path):
    return Sampler(sample_interval, output_path)
  `);
  const javascriptHelper = scanSnippet('tests/e2e/helpers/sampler.js', `
export function startSampler(page, intervalMs) {
  return new BrowserSampler(page, intervalMs);
}
  `);

  assert.deepEqual(pythonHelper.violations, []);
  assert.deepEqual(javascriptHelper.violations, []);
});

contractTest('rejects production fixture-file magic', () => {
  for (const source of [
    'payload = json.loads(Path("tests/e2e/fixtures/problematic.json").read_text())',
    'fixture_path = os.getenv("PROBLEMATIC_FIXTURE_PATH")\nreturn fixture_path.read_text()',
    'return load_fixture_payload(config["FIXTURE_FILE"])',
  ]) {
    assertRejected(
      scanSnippet('music_app/services/problematic_albums.py', source),
      ['production-test-seam'],
    );
  }
});

contractTest('rejects Playwright routing for quoted, regex, identifier, and delegated handler forms', () => {
  const result = scanSnippet('tests/e2e/specs/problematicFiles.spec.js', `
await page.route('**/utilities/problematic-files', async route => {
  await route.fulfill({ json: { items: fixtureItems } });
});
await context.route(/\/view-data(?:\?.*)?$/, route => route.abort());
const routePattern = /\/status$/;
const delegatedHandler = async route => route.continue();
await page.route(routePattern, delegatedHandler);
  `);

  assertRejected(result, ['request-interception']);
});

contractTest('allows only the exact pre-navigation production-search host-telemetry route', () => {
  const filePath = 'tests/e2e/productionRealData/searchFirstVisible.spec.js';
  const safetyRoute = `
const hostTelemetryRequests = [];
await context.route('**/*', async (route) => {
  const request = route.request();
  if (isProductionSearchHostTelemetryRequest({
    method: request.method(),
    url: request.url(),
    allowedOrigin: ALLOWED_ORIGIN,
  })) {
    const url = new URL(request.url());
    hostTelemetryRequests.push({
      method: request.method(),
      origin: url.origin,
      pathname: url.pathname,
    });
    await route.abort('blockedbyclient');
    return;
  }
  await route.continue();
});
await galleryActions.goto('/?surface=albums');
  `;

  assert.deepEqual(scanSnippet(filePath, safetyRoute).violations, []);
  const rejectedVariants = [
    [
      'tests/e2e/productionRealData/other.spec.js',
      safetyRoute,
    ],
    [
      filePath,
      safetyRoute.replace(
        "const hostTelemetryRequests = [];",
        "await galleryActions.goto('/?surface=albums');\nconst hostTelemetryRequests = [];",
      ),
    ],
    [filePath, safetyRoute.replace('isProductionSearchHostTelemetryRequest({', 'isOtherRequest({')],
    [filePath, safetyRoute.replace("route.abort('blockedbyclient')", "route.fulfill({ status: 204 })")],
    [filePath, safetyRoute.replace('pathname: url.pathname,', 'pathname: url.pathname,\n      url: request.url(),')],
    [filePath, `${safetyRoute}\nawait page.route('/extra', handler);`],
  ];
  for (const [variantPath, source] of rejectedVariants) {
    assertRejected(scanSnippet(variantPath, source), ['request-interception']);
  }
});

contractTest('rejects routeFromHAR and standalone interception operations', () => {
  for (const source of [
    "await page.routeFromHAR('fixtures/api.har');",
    "await context.routeFromHAR(harPath, { update: false });",
    "await renamedFixture.routeFromHAR('fixtures/api.har');",
    "await transport.routeWebSocket('/socket', handler);",
    "await renamedFixture.unroute('/api', handler);",
    'await arbitraryOwner.unrouteAll();',
    "await renamedFixture.route('/api', handler);",
    "await page['route'](routePattern, delegatedHandler);",
    "await context['routeFromHAR'](harPath);",
    'async function handleRoute(route) { await route.fulfill({ json: payload }); }',
    'async function rejectRoute(route) { await route.abort(); }',
    'async function passRoute(route) { await route.continue(); }',
    'const fulfillLater = route.fulfill.bind(route);',
  ]) {
    assertRejected(
      scanSnippet('tests/e2e/support/requestInterception.js', source),
      ['request-interception'],
    );
  }
});

contractTest('scans executable template substitutions while ignoring regex literal bodies', () => {
  assertRejected(
    scanSnippet(
      'tests/e2e/support/templateInterception.js',
      'const result = `intercepted: ${page.route(pattern, handler)}`;',
    ),
    ['request-interception'],
  );

  const regexProse = scanSnippet(
    'tests/e2e/support/regexAssertions.js',
    String.raw`const forbiddenSyntax = /page\.route\(|route\.continue\(\/api\//;`,
  );
  assert.deepEqual(regexProse.violations, []);

  for (const source of [
    String.raw`if (ready && matches(value)) /page\.route\(|route\.continue\(/.test(source);`,
    String.raw`if (ready) observe(); else /page\.route\(/.test(source);`,
    String.raw`do /page\.route\(/.test(source); while (ready);`,
    String.raw`while (ready) /page\.route\(/.test(source);`,
    String.raw`for (const value of values) /page\.route\(/.test(value);`,
    String.raw`async function inspect(values) { for await (const value of values) /page\.route\(/.test(value); }`,
  ]) {
    const controlStatementRegex = scanSnippet(
      'tests/e2e/support/controlStatementRegex.js',
      source,
    );
    assert.deepEqual(controlStatementRegex.violations, [], source);
  }
});

contractTest('allows unrelated member names and passive Playwright observation', () => {
  const result = scanSnippet('tests/e2e/support/benignWorkflow.js', `
workflow.continue();
router.route('/health');
page.on('request', request => observedUrls.push(request.url()));
page.on('response', response => observedStatuses.push(response.status()));
  `);

  assert.deepEqual(result.violations, []);
});

contractTest('allows benign request observation and ignores interception prose', () => {
  const result = scanSnippet('tests/e2e/support/requestObservations.js', `
page.on('request', request => observedUrls.push(request.url()));
page.on('response', response => observedStatuses.push(response.status()));
const prose = 'page.route(routePattern, handler) and route.fulfill() are forbidden';
// context.route(/api/, handler) is forbidden too.
  `);

  assert.deepEqual(result.violations, []);
});

contractTest('rejects selectors owned by nested retained specs, actions, and helpers', () => {
  const violations = [
    ['tests/e2e/actions/nested/galleryActions.js', `page.locator('.album-card')`],
    ['tests/e2e/helpers/nested/readiness.js', 'document.querySelector(`[data-album="${albumKey}"]`)'],
    ['tests/e2e/localRealData/nested/core.spec.js', `document.querySelector(buildSelector(albumKey))`],
    ['tests/e2e/localRealData/nested/core.spec.js', `page['locator']('#toast-layer .toast.is-error')`],
  ];
  for (const [filePath, source] of violations) {
    assertRejected(scanSnippet(filePath, source), ['selector-ownership']);
  }
});

contractTest('rejects literal locators in retained specs for every executable script extension', () => {
  for (const extension of ['js', 'jsx', 'cjs', 'mjs', 'ts', 'tsx']) {
    assertRejected(
      scanSnippet(
        `tests/e2e/localRealData/nested/selectorOwnership.spec.${extension}`,
        `page.locator('.album-card')`,
      ),
      ['selector-ownership'],
    );
  }
});

contractTest('allows POM-owned selectors and selector references consumed by retained actions', () => {
  const pom = scanSnippet('tests/e2e/poms/nested/galleryPage.js', `
this.cards = page.locator('.album-card');
document.querySelector(buildSelector(albumKey));
  `);
  const action = scanSnippet('tests/e2e/actions/nested/galleryActions.js', `
document.querySelector(selectors.albumCardSelector);
document.querySelectorAll(expected.sidebarArtistSelector);
  `);

  assert.deepEqual(pom.violations, []);
  assert.deepEqual(action.violations, []);
});

contractTest('rejects browser startup script injection for page, context, browser, and arbitrary receivers', () => {
  for (const source of [
    `await page.addInitScript(() => { localStorage.setItem('mode', 'test'); });`,
    `await context.addInitScript(() => { window.__fixture = true; });`,
    `await browser.addInitScript({ content: 'document.body.dataset.ready = "1"' });`,
    `await arbitraryOwner.addInitScript(runtimeMutation);`,
    `await renamedFixture['addInitScript'](() => state.ready = true);`,
    `const result = ` + '`${context.addInitScript(() => window.injected = true)}`' + `;`,
  ]) {
    assertRejected(
      scanSnippet('tests/e2e/support/runtimeMutation.js', source),
      ['browser-init-script'],
    );
  }
});

contractTest('ignores browser startup script syntax in strings, comments, and regex literals', () => {
  const result = scanSnippet('tests/e2e/support/initScriptProse.js', String.raw`
const prose = 'page.addInitScript(runtimeMutation) is forbidden';
// context.addInitScript(runtimeMutation) is forbidden too.
const syntax = /browser\.addInitScript\(/;
  `);

  assert.deepEqual(result.violations, []);
});

contractTest('rejects behavior-driving evaluate blocks while permitting no unannotated evaluate escape hatch', () => {
  const result = scanSnippet('tests/e2e/actions/problematicFilesActions.js', `
await page.evaluate(() => {
  state.utility.selectedProblemFilters = ['missing-year'];
  window.__fixtureReady = true;
  renderUtilityModalContent();
  reconcileProblematicSelectionForFilters([]);
  hydrateLibrary();
  document.querySelector('button').click();
  document.body.dispatchEvent(new Event('change'));
  return fetch('/utilities/problematic-files');
});
  `);

  assertRejected(result, ['behavior-driving-evaluate']);
});

contractTest('read-only evaluate annotations cannot permit DOM, state, or interaction mutations', () => {
  for (const source of [
    `// parity-check: allow-read-only-measurement-evaluate -- invalid mutation
await locator.evaluate((element) => { element.setAttribute('data-ready', 'true'); });`,
    `// parity-check: allow-read-only-measurement-evaluate -- invalid state write
await page.evaluate(() => { state.ready = true; });`,
    `// parity-check: allow-read-only-measurement-evaluate -- invalid interaction
await frame.evaluate(() => document.querySelector('button').click());`,
    `// parity-check: allow-read-only-measurement-evaluate -- invalid dataset write
await locator.evaluate((element) => { element.dataset.ready = '1'; });`,
    `// parity-check: allow-read-only-measurement-evaluate -- invalid style write
await locator.evaluate((element) => { element.style.display = 'none'; });`,
    `// parity-check: allow-read-only-measurement-evaluate -- invalid arbitrary property write
await locator.evaluate((element) => { element.testState ||= {}; });`,
    `// parity-check: allow-read-only-measurement-evaluate -- invalid mutating method
await page.evaluate(() => { document.body.style.setProperty('display', 'none'); });`,
    `// parity-check: allow-read-only-measurement-evaluate -- invalid callback collection mutation
await frame.evaluate((values) => { values.push('synthetic'); }, []);`,
  ]) {
    assertRejected(
      scanSnippet('tests/e2e/helpers/measurements.js', source),
      ['behavior-driving-evaluate'],
    );
  }
});

contractTest('rejects behavior-driving inline and aliased browser polling callbacks', () => {
  for (const source of [
    `await page.waitForFunction(() => document.querySelector('button').click());`,
    `await frame.waitForFunction(() => { state.utility.ready = true; return true; });`,
    `await page.waitForFunction(() => { localStorage.setItem('ready', '1'); return true; });`,
    `await actions.waitForPageCondition(() => {
  document.body.setAttribute('data-ready', '1');
  return true;
});`,
    `const driveApplication = () => {
  document.querySelector('[data-open-utility]').click();
  return true;
};
await page.waitForFunction(driveApplication);`,
    `function mutateApplicationState() {
  state.utility.selectedProblemFilters.push('missing-year');
  return true;
}
await actions.waitForPageCondition(mutateApplicationState);`,
  ]) {
    assertRejected(
      scanSnippet('tests/e2e/actions/problematicFilesActions.js', source),
      ['behavior-driving-poll'],
    );
  }
});

contractTest('allows annotated and ordinary read-only browser polling callbacks', () => {
  const result = scanSnippet('tests/e2e/helpers/readiness.js', `
await page.waitForFunction((selectors) => (
  document.querySelector(selectors.readySelector)?.getAttribute('data-ready') === '1'
), { readySelector: pageModel.readySelector });
// parity-check: allow-read-only-measurement-evaluate -- readiness telemetry only
await frame.waitForFunction(() => Number(performance.now()) > 0);
const readOnlyReady = (selectors) => {
  const row = document.querySelector(selectors.problemRowSelector);
  return row instanceof HTMLElement && !row.hidden && row.textContent.trim().length > 0;
};
await actions.waitForPageCondition(readOnlyReady, {}, { problemRowSelector: pageModel.problemRowSelector });
  `);

  assert.deepEqual(result.violations, []);
});

contractTest('rejects direct dispatchEvent calls and synthetic browser events', () => {
  const result = scanSnippet('tests/e2e/actions/problematicFilesActions.js', `
await checkbox.dispatchEvent('change');
const event = new MouseEvent('click', { bubbles: true });
  `);

  assertRejected(result, ['synthetic-browser-event']);
});

contractTest('rejects forced actions and force-enabled defaults', () => {
  const forcedClick = scanSnippet('tests/e2e/actions/problematicFilesActions.js', `
await problemRow.click({ force: true });
  `);
  const forceDefault = scanSnippet('tests/e2e/actions/problematicFilesActions.js', `
async function activate(locator, { force = true } = {}) {
  await locator.click({ force });
}
  `);

  assertRejected(forcedClick, ['forced-browser-action']);
  assertRejected(forceDefault, ['forced-browser-action']);
});

contractTest('rejects behavior and image-success fallbacks', () => {
  const result = scanSnippet('tests/e2e/actions/galleryActions.js', `
await waitForVisibleCovers({ allowPendingRemoteFallback: true });
const loaded = image.complete && (image.naturalWidth > 0 || image.naturalWidth === 0);
try { await requiredProductAction(); } catch (_error) { return fallbackPayload; }
  `);

  assertRejected(result, ['behavior-fallback', 'image-success-fallback']);
});

contractTest('rejects direct CI skips in retained core suites', () => {
  const result = scanSnippet('tests/e2e/specs/problematicFiles.spec.js', `
test.skip(process.env.CI === 'true', 'not stable in CI');
if (process.env.CI) test.skip();
  `);

  assertRejected(result, ['core-ci-skip']);
});

contractTest('rejects multiline CI fixme and describe skip variants', () => {
  const result = scanSnippet('tests/e2e/specs/problematicFiles.spec.js', `
test.describe.skip(
  process.env.CI === 'true',
  'not stable in CI',
);
if (CI) {
  test.fixme();
}
  `);

  assertRejected(result, ['core-ci-skip']);
});

contractTest('rejects swallowed required requests and conditional populated success', () => {
  const result = scanSnippet('tests/e2e/actions/problematicFilesActions.js', `
const payload = await request.get('/utilities/problematic-files').catch(() => null);
if (payload?.items?.length) {
  await expect(listItems).not.toHaveCount(0);
} else {
  await expect(emptyState).toBeVisible();
}
  `);

  assertRejected(result, ['swallowed-required-request', 'conditional-populated-success']);
});

contractTest('rejects swallowed browser failures and timeout-to-success paths', () => {
  const result = scanSnippet('tests/e2e/actions/problematicFilesActions.js', `
await problemRows.first().waitFor().catch(() => {});
try {
  await expect(problemRows.first()).toBeVisible({ timeout: 250 });
} catch (error) {
  if (error.name === 'TimeoutError') return false;
  throw error;
}
  `);

  assertRejected(result, ['swallowed-browser-failure']);
});

contractTest('rejects comment-only swallowed catches and catch callbacks', () => {
  for (const source of [
    `try { await locator.click(); } catch (_error) { /* ignored */ }`,
    `try { await locator.click(); } catch { // best effort only
    }`,
    `await locator.click().catch(() => { /* ignored */ });`,
  ]) {
    assertRejected(
      scanSnippet('tests/e2e/actions/problematicFilesActions.js', source),
      ['swallowed-browser-failure'],
    );
  }

  const rethrown = scanSnippet('tests/e2e/actions/problematicFilesActions.js', `
try { await locator.click(); } catch (error) {
  console.error(error);
  throw error;
}
  `);
  assert.equal(ruleIds(rethrown).has('swallowed-browser-failure'), false);
});

contractTest('rejects response-conditional assertions', () => {
  const result = scanSnippet('tests/e2e/specs/problematicFiles.spec.js', `
const response = await page.waitForResponse('**/utilities/problematic-files');
if (response.ok()) {
  await expect(problemRows).toHaveCount(3);
}
  `);

  assertRejected(result, ['conditional-response-assertion']);
});

contractTest('rejects braceless and aliased response-result conditional assertions', () => {
  for (const source of [
    `if (response.ok()) await expect(problemRows).toHaveCount(3);`,
    `const result = response;
if (result.ok) {
  await expect(problemRows).toHaveCount(3);
}`,
    `if (requestOutcome.success) assert.equal(problemRows.length, 3);`,
  ]) {
    assertRejected(
      scanSnippet('tests/e2e/specs/problematicFiles.spec.js', source),
      ['conditional-response-assertion'],
    );
  }

  const unconditionalAssertion = scanSnippet('tests/e2e/specs/problematicFiles.spec.js', `
if (response.ok()) recordResponse(response);
await expect(problemRows).toHaveCount(3);
  `);
  assert.equal(ruleIds(unconditionalAssertion).has('conditional-response-assertion'), false);
});

contractTest('rejects permissive fallback-success flags and defaults', () => {
  for (const source of [
    'await waitForRows({ allowPendingRemoteFallback: true });',
    'async function waitForRows({ allowMissing = true } = {}) {}',
    'const options = { fallbackSuccess: true };',
    'await waitForRows({ ignoreErrors: true });',
  ]) {
    assertRejected(
      scanSnippet('tests/e2e/actions/problematicFilesActions.js', source),
      ['behavior-fallback'],
    );
  }
});

contractTest('allows ignore_errors only for Python temporary-directory cleanup', () => {
  const result = scanSnippet('tests/e2e/support/isolatedLibraryApp.py', `
shutil.rmtree(temp_root, ignore_errors=True)
  `);

  assert.deepEqual(result.violations, []);
});

contractTest('scanRepo aggregates file findings and report renders a failing summary', (t) => {
  const root = makeFixtureRepo(t, {
    'music_app/routes/debug.py': '@router.get("/__e2e/state")\ndef state(): return {}',
    'tests/e2e/specs/core.spec.js': "test.skip(process.env.CI === 'true');",
    'tests/e2e/helpers/deep/nested/readiness.js': "document.querySelector(buildSelector(albumKey));",
  });
  const checker = loadChecker();
  const result = checker.scanRepo(root);
  const output = checker.report(result);

  assert.equal(result.ok, false);
  assert.equal(result.violations.length >= 2, true);
  assert.match(output, /production parity/i);
  assert.match(output, /production-test-seam/);
  assert.match(output, /core-ci-skip/);
  assert.match(output, /selector-ownership/);
});

contractTest('scanRepo excludes the repository temporary-artifact directory', (t) => {
  const root = makeFixtureRepo(t, {
    'tests/e2e/support/seed.py': 'seed_normal_product_tables(connection)',
    '.tmp/playwright-artifacts/deep/generated.spec.js': "test.skip(process.env.CI === 'true');",
  });
  const originalReaddirSync = fs.readdirSync;
  let temporaryDirectoryVisits = 0;
  fs.readdirSync = function parityFixtureReaddirSync(directory, ...args) {
    if (path.basename(String(directory)) === '.tmp') {
      temporaryDirectoryVisits += 1;
      throw new Error('Parity checker traversed the repository temporary-artifact directory.');
    }
    return originalReaddirSync.call(this, directory, ...args);
  };
  t.after(() => {
    fs.readdirSync = originalReaddirSync;
  });

  const result = loadChecker().scanRepo(root);

  assert.equal(temporaryDirectoryVisits, 0);
  assert.equal(result.ok, true);
  assert.deepEqual(result.violations, []);
});

contractTest('CLI exits zero for a clean tree and nonzero with the parity report for violations', (t) => {
  const cleanRoot = makeFixtureRepo(t, {
    'tests/e2e/support/seed.py': 'seed_normal_product_tables(connection)',
  });
  const dirtyRoot = makeFixtureRepo(t, {
    'music_app/routes/debug.py': '@router.get("/__e2e/state")\ndef state(): return {}',
    'tests/e2e/actions/deep/nested/galleryActions.js': "page.locator('.album-card');",
  });

  const clean = childProcess.spawnSync(process.execPath, [CHECKER_PATH, '--root', cleanRoot], {
    encoding: 'utf8',
  });
  const dirty = childProcess.spawnSync(process.execPath, [CHECKER_PATH, '--root', dirtyRoot], {
    encoding: 'utf8',
  });

  assert.equal(clean.status, 0, clean.stderr || clean.stdout);
  assert.equal(dirty.status, 1);
  assert.match(`${dirty.stdout}\n${dirty.stderr}`, /production-test-seam/);
  assert.match(`${dirty.stdout}\n${dirty.stderr}`, /selector-ownership/);
});

// A recorder installed with evaluateHandle is held to evaluate's rule. It may write to its own record; the page stays
// untouched whatever the annotation says.
contractTest('evaluateHandle needs the read-only annotation, may write its own record, and may not write the page', () => {
  const ANNOTATION = '// parity-check: allow-read-only-measurement-evaluate -- records frames; reads only';
  const handle = (body, annotation = ANNOTATION) => scanSnippet('tests/e2e/poms/galleryPage.js', `
${annotation}
const handle = await page.evaluateHandle((selectors) => {
${body}
}, selectors);
  `);
  const recorder = `
  const record = { frames: [], seen: false, count: 0 };
  const byName = Object.fromEntries(selectors.names.map((name) => [name, null]));
  let state = { shown: false };
  const painted = new MessageChannel();
  painted.port1.onmessage = () => { record.count += 1; };
  const observer = new MutationObserver(() => {
    record.seen = Boolean(document.querySelector(selectors.card));
    byName[selectors.names[0]] = performance.now();
    state = { shown: true };
    painted.port2.postMessage(0);
  });
  observer.observe(document.body, { childList: true, subtree: true });
  record.observer = observer;
  return { read: () => ({ record, byName, state }), stop: () => { observer.disconnect(); painted.port1.close(); } };`;
  assert.deepEqual(handle(recorder).violations, []);
  assertRejected(handle(recorder, ''), ['behavior-driving-evaluate']);
  for (const [name, body] of Object.entries({
    'a write to the document': "document.title = 'x';",
    'a write to an element found by query': "const node = document.querySelector(selectors.card); node.value = 'x';",
    'a hidden element': 'const node = document.querySelector(selectors.card); node.hidden = true;',
    'an expando on a queried element': 'const el = document.querySelector(selectors.card); el.foo = 1;',
    'an alias of the document': "const d = document; d.title = 'x';",
    'a page object two levels into a record': 'const box = { el: document.body }; box.el.foo = 1;',
    'a two-step alias': 'const b = document.body; const box = { b }; box.b.hidden = true;',
    'a window global': 'window.__recorded = 1;',
    'a scroll position': 'const node = document.querySelector(selectors.card); node.scrollTop = 0;',
    'a write to the argument from Node': 'selectors.names.push(1);',
    'closing something that is no channel': 'const target = document.querySelector(selectors.card); target.close();',
    'a wrapped page function': 'const record = { calls: 0 }; const fetchNow = window.fetch; window.fetch = (...args) => { record.calls += 1; return fetchNow(...args); };',
    'Object.assign on a page object': 'Object.assign(document.body, { hidden: true });',
    'Reflect.set': "Reflect.set(document, 'title', 'x');",
    'a prototype': 'EventTarget.prototype.addEventListener = () => {};',
    '__proto__': 'const record = {}; record.__proto__ = document;',
    'Object.setPrototypeOf': 'Object.setPrototypeOf(document.body, null);',
  })) {
    assertRejected(handle(body), ['behavior-driving-evaluate'], name);
  }
});

contractTest('a detached measuring canvas may take a font; a canvas of the page or one attached may not', () => {
  const measure = (setup) => scanSnippet('tests/e2e/poms/navigationPanel.js', `
// parity-check: allow-read-only-measurement-evaluate -- read the label's glyph ink extent
return label.evaluate((node) => {
  const style = getComputedStyle(node);
  ${setup}
  return context.measureText(node.textContent).width;
});
  `);
  assert.deepEqual(measure("const context = Object.assign(document.createElement('canvas').getContext('2d'), { font: style.font });").violations, []);
  assertRejected(measure("const context = Object.assign(document.querySelector('canvas').getContext('2d'), { font: style.font });"), ['behavior-driving-evaluate']);
  assertRejected(measure("const canvas = document.createElement('canvas'); document.body.appendChild(canvas); const context = Object.assign(canvas.getContext('2d'), { font: style.font });"), ['behavior-driving-evaluate']);
  assertRejected(measure("const canvas = document.createElement('canvas'); const context = Object.assign(canvas.getContext('2d'), { font: style.font });"), ['behavior-driving-evaluate']);
});

contractTest('an indirect write is a write in evaluate and in a polling callback too', () => {
  for (const body of [
    'Object.assign(document.body, { hidden: true })',
    "Reflect.set(document, 'title', 'x')",
    'Object.setPrototypeOf(document.body, null)',
    "Object.defineProperty(document, 'title', { value: 'x' })",
    'Object.defineProperties(document.body, { hidden: { value: true } })',
    "Reflect.defineProperty(document.body, 'hidden', { value: true })",
    "document.body.__defineGetter__('hidden', () => true)",
    "document.body.__defineSetter__('hidden', () => {})",
  ]) {
    assertRejected(scanSnippet('tests/e2e/poms/galleryPage.js', `
// parity-check: allow-read-only-measurement-evaluate -- annotation must not permit an indirect write
return page.evaluate(() => { ${body}; return 1; });
    `), ['behavior-driving-evaluate']);
    assertRejected(scanSnippet('tests/e2e/poms/galleryPage.js', `
await page.waitForFunction(() => { ${body}; return true; });
    `), ['behavior-driving-poll']);
  }
});

contractTest('a function passed by name is judged by its body: declared in the file, or imported from tests/e2e', () => {
  const ANNOTATION = '// parity-check: allow-read-only-measurement-evaluate -- reads the shown state';
  const scan = (source, files = {}) => loadChecker().scanSource({
    filePath: 'tests/e2e/poms/galleryPage.js',
    source,
    readSource: (relativePath) => files[relativePath] || '',
  });
  const clean = 'function readShown(element) { return { shown: !element.hidden, box: element.getBoundingClientRect() }; }';

  assert.deepEqual(scan(`${clean}\n${ANNOTATION}\nreturn locator.evaluate(readShown);`).violations, []);
  assert.deepEqual(scan(`${ANNOTATION}\nconst value = await locator.evaluate(readShown, options);\n${clean}`).violations, [], 'declared after the call');
  assert.deepEqual(scan(`await page.waitForFunction(readShown, element);\n${clean}`).violations, []);

  for (const [label, declaration] of [
    ['a declaration before the call', 'function readShown(element) { element.hidden = true; return 1; }'],
    ['an async declaration', 'async function readShown(element) { element.click(); return 1; }'],
    ['an arrow kept in a constant', 'const readShown = (element) => { element.scrollIntoView(); return 1; };'],
    ['a function expression', 'const readShown = function (element) { document.title = "x"; return 1; };'],
    ['a write through its own parameter', 'function readShown(list) { list.items.push(1); return 1; }'],
    ['an image of its own that loads an address', 'async function readShown(url) { const image = new Image(); image.src = url; await image.decode(); return image.naturalWidth; }'],
  ]) {
    assertRejected(scan(`${declaration}\n${ANNOTATION}\nreturn locator.evaluate(readShown);`), ['behavior-driving-evaluate']);
    assert.equal(
      scan(`${ANNOTATION}\nreturn locator.evaluate(readShown);\n${declaration}`).violations.length,
      1,
      `${label}, declared after the call`,
    );
    assertRejected(scan(`${declaration}\nawait page.waitForFunction(readShown);`), ['behavior-driving-poll']);
  }

  const importing = (specifier) => `import { ${specifier} } from '../helpers/shownState.js';\n${ANNOTATION}\nreturn locator.evaluate(readShown);`;
  const helper = 'tests/e2e/helpers/shownState.js';
  assert.deepEqual(scan(importing('readShown'), { [helper]: `export ${clean}` }).violations, []);
  assertRejected(
    scan(importing('readShown'), { [helper]: 'export function readShown(element) { element.remove(); }' }),
    ['behavior-driving-evaluate'],
  );
  assertRejected(
    scan(importing('writeShown as readShown'), { [helper]: `export ${clean}\nexport const writeShown = (element) => { element.hidden = true; };` }),
    ['behavior-driving-evaluate'],
  );
  assertRejected(
    scan(`import { readShown } from '../helpers/shownState.js';\nawait page.waitForPageCondition(readShown);`, {
      [helper]: 'export function readShown() { localStorage.setItem("a", "b"); return true; }',
    }),
    ['behavior-driving-poll'],
  );
});

contractTest('a function the check cannot read needs the annotation to say so', () => {
  const scan = (source, files = {}) => loadChecker().scanSource({
    filePath: 'tests/e2e/poms/galleryPage.js',
    source,
    readSource: (relativePath) => files[relativePath] || '',
  });
  const PLAIN = '// parity-check: allow-read-only-measurement-evaluate -- install the sampler';
  const DYNAMIC = '// parity-check: allow-read-only-measurement-evaluate -- dynamic function: the caller passes a sampler declared beside it; each is judged where it is sent';
  const call = 'async function start(page, recorder) {\n  ANNOTATION\n  return page.evaluateHandle(recorder);\n}';

  const unannotated = scan(call.replace('ANNOTATION', PLAIN));
  assertRejected(unannotated, ['behavior-driving-evaluate']);
  assert.match(unannotated.violations[0].message, /dynamic function/u);
  assert.deepEqual(scan(call.replace('ANNOTATION', DYNAMIC)).violations, []);

  const poll = 'async function waitFor(page, callback) {\n  ANNOTATION\n  await page.waitForFunction(callback);\n}';
  assertRejected(scan(poll.replace('ANNOTATION', '')), ['behavior-driving-poll']);
  assertRejected(scan(poll.replace('ANNOTATION', PLAIN)), ['behavior-driving-poll']);
  assert.deepEqual(scan(poll.replace('ANNOTATION', DYNAMIC)).violations, []);

  for (const [label, source, files] of [
    ['an import from outside tests/e2e', `import { readShown } from '../../../scripts/shown.cjs';\n${PLAIN}\nreturn page.evaluate(readShown);`, { 'scripts/shown.cjs': 'function readShown() { return 1; }' }],
    ['an import whose file does not declare it', `import { readShown } from '../helpers/shownState.js';\n${PLAIN}\nreturn page.evaluate(readShown);`, { 'tests/e2e/helpers/shownState.js': "export { readShown } from './other.js';" }],
    ['an import of a file that is not there', `import { readShown } from '../helpers/shownState.js';\n${PLAIN}\nreturn page.evaluate(readShown);`, {}],
    ['a value some call returned', `const readShown = pickReader(kind);\n${PLAIN}\nreturn page.evaluate(readShown);`, {}],
  ]) {
    assert.equal(scan(source, files).violations.length, 1, label);
  }

  assert.deepEqual(
    scan(`const expression = '(' + clauses.join(' && ') + ')';\n${PLAIN}\nreturn page.evaluate(expression);`).violations,
    [],
    'an expression kept as a string is not a function passed by name',
  );

  // The words do not excuse a write: a function that is found is still judged.
  assertRejected(
    scan(`function readShown(element) { element.hidden = true; }\n${DYNAMIC}\nreturn locator.evaluate(readShown);`),
    ['behavior-driving-evaluate'],
  );
});

contractTest('a record of its own is excused in a named function sent with evaluateHandle, not with evaluate', () => {
  const scan = (call) => scanSnippet('tests/e2e/poms/galleryPage.js', `
function record(alert) {
  const list = [];
  const observer = new MutationObserver(() => list.push(alert.className));
  list.stop = () => observer.disconnect();
  return list;
}
// parity-check: allow-read-only-measurement-evaluate -- observe the alert's class
return alert.${call}(record);
  `);
  assert.deepEqual(scan('evaluateHandle').violations, []);
  assertRejected(scan('evaluate'), ['behavior-driving-evaluate']);
});

contractTest('reading back a displayed image is a fetch only behind a guard that refuses every address a server could answer', () => {
  const ANNOTATION = '// parity-check: allow-read-only-measurement-evaluate -- the displayed image\'s own bytes';
  const GUARD = `const sourceUrl = new URL(expected.currentSrc);
  if (sourceUrl.protocol !== 'data:'
      && (sourceUrl.protocol !== 'blob:' || sourceUrl.origin !== location.origin)) {
    throw new Error('Not a browser-owned address.');
  }`;
  const FETCH = "const response = await fetch(expected.currentSrc, { mode: 'same-origin' });";
  const scan = (body) => scanSnippet('tests/e2e/actions/coverLookupActions.js', `
export async function readBytes(element, expected) {
  ${body}
  return Array.from(new Uint8Array(await response.arrayBuffer()));
}
${ANNOTATION}
const bytes = await image.evaluate(readBytes, displayedState);
  `);

  assert.deepEqual(scan(`${GUARD}\n  ${FETCH}`).violations, []);
  for (const [label, body] of [
    ['no guard', FETCH],
    ['the guard after the fetch', `${FETCH}\n  ${GUARD}`],
    ['a guard that lets http through', `${GUARD.replace("!== 'blob:' ||", "!== 'blob:' && sourceUrl.protocol !== 'http:' ||")}\n  ${FETCH}`],
    ['a guard without the origin of a blob', `${GUARD.replace(" || sourceUrl.origin !== location.origin", '')}\n  ${FETCH}`],
    ['a guard that only logs', `${GUARD.replace('throw new Error', 'console.warn')}\n  ${FETCH}`],
    ['a guard on another address', `${GUARD.replace('expected.currentSrc', 'expected.otherSrc')}\n  ${FETCH}`],
    ['a second fetch of another address', `${GUARD}\n  ${FETCH}\n  await fetch('/cover/1');`],
    ['a fetch that may follow to a server', `${GUARD}\n  ${FETCH.replace(", { mode: 'same-origin' }", '')}`],
  ]) {
    assertRejected(scan(body), ['behavior-driving-evaluate']);
    assert.equal(scan(body).violations.length, 1, label);
  }
});

contractTest('an element method replaced through a descriptor is a write, under the annotation and in a recorder too', () => {
  const replaced = `
// parity-check: allow-read-only-measurement-evaluate -- observe the measurements a restore makes
await scroll.CALL((element, key) => {
  const records = [];
  const measure = element.getBoundingClientRect;
  Object.defineProperty(element, 'getBoundingClientRect', {
    configurable: true,
    value(...args) {
      const rect = measure.apply(this, args);
      records.push(rect.width);
      return rect;
    },
  });
  return records;
}, recordsKey);
  `;
  for (const call of ['evaluate', 'evaluateHandle']) {
    const result = scanSnippet('tests/e2e/poms/mobileTouchFeedbackPage.js', replaced.replace('CALL', call));
    assertRejected(result, ['behavior-driving-evaluate']);
    assert.match(result.violations[0].message, /annotations cannot permit mutation/u);
  }
  assertRejected(scanSnippet('tests/e2e/poms/mobileTouchFeedbackPage.js', `
// parity-check: allow-read-only-measurement-evaluate -- keep the records on the element
await scroll.evaluateHandle((element, key) => {
  const records = [];
  Object.defineProperty(element, Symbol.for(key), { value: records });
  return records;
}, recordsKey);
  `), ['behavior-driving-evaluate']);
});
