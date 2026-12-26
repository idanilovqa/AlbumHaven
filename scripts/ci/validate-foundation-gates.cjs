const fs = require('node:fs');
const path = require('node:path');
const { pipelineTriggerErrors } = require('./pipeline-change-class.cjs');
const { listPlaywrightTests } = require('./playwright-list.cjs');
const { discoverNodeTestFiles } = require('./run-node-tests.cjs');

const MINIMUM_PYTEST_CASES = 3037;
const MINIMUM_PYTEST_MODULES = 147;
const COMPONENT_CONFIG = 'playwright.component.config.js';
const TEST_DATA_MATRIX = 'tests/ci/test-data-matrix.json';

// Jobs are found by name, aliases expanded (workflow-source.cjs). Jobs may be reordered, so no rule may depend on
// which job follows another.
const { jobSource, keysOf, needsOf } = require('./workflow-source.cjs');
// Start order: GitHub has no job priority, so the jobs start in the waves of tests/ci/ci-waves.json, each wave created
// when its start job ends. The gate requires each start job whenever a job of its wave or a later one runs.
const ciWaves = require('./ci-waves.cjs');

// The run's one ownership check (ci_ownership): both contracts list their tests once, on the platform the jobs run
// on, and in no other job.
const OWNERSHIP_COMMANDS = Object.freeze([
  'node scripts/ci/validate-functional-shards.cjs --list',
  'node scripts/ci/validate-performance-matrix.cjs --list',
]);

function ownershipErrors(workflow) {
  const job = jobSource(workflow, 'ci_ownership');
  if (!job) return ['foundation workflow must keep the ci_ownership job'];
  const errors = [];
  if (!/runs-on: windows-2025\n/.test(job)) errors.push('ci_ownership must list the tests on windows-2025, as the jobs run them');
  if (!/needs\.review_scope\.outputs\.run_functional == 'true' \|\| needs\.review_scope\.outputs\.run_performance == 'true'/.test(job)) {
    errors.push('ci_ownership must run whenever functional or performance runs');
  }
  for (const command of OWNERSHIP_COMMANDS) {
    const runs = workflow.split(command).length - 1;
    if (!job.includes(`run: ${command}\n`) || runs !== 1) errors.push(`only ci_ownership runs ${command}, once`);
  }
  if (/\n  [A-Za-z0-9_-]+:\n(?:    .*\n|\n)*?      - ci_ownership\n/.test(workflow.replace(/\r\n/g, '\n').replace(jobSource(workflow, 'cloud_verification_gate', { raw: true }), ''))) {
    errors.push('no job but the Cloud Verification Gate may wait for ci_ownership');
  }
  return errors;
}

function startOrderErrors(workflow) {
  const errors = [];
  const starts = Object.keys(ciWaves.WAVES.startJobs).map(Number).sort((left, right) => left - right).map(ciWaves.startJobOf);
  starts.forEach((start, index) => {
    const source = jobSource(workflow, start);
    if (!source) {
      errors.push(`foundation workflow must keep the ${start} job that orders the waves of tests/ci/ci-waves.json`);
      return;
    }
    const needs = ['review_scope', 'review_prerequisites', ...starts.slice(index - 1, index)];
    if (needsOf(source).join(',') !== needs.join(',')) errors.push(`${start} must need only ${needs.join(', ')}`);
    // It only orders the waves: one step that echoes, no timer (GitHub starts queued jobs in the order it created them).
    const runs = [...source.matchAll(/^ +run: (.*)$/gm)].map((match) => match[1]);
    if (!/runs-on: ubuntu-latest/.test(source) || runs.length !== 1 || !/^echo "[^"$`\\]*"$/.test(runs[0])) {
      errors.push(`${start} must only order the waves, on ubuntu-latest: one step that echoes, no timer`);
    }
  });
  for (const [definition, wave] of Object.entries(ciWaves.DEFINITION_WAVES)) {
    const source = jobSource(workflow, definition);
    if (!source) {
      errors.push(`tests/ci/ci-waves.json names ${definition}, which pr-gates.yml does not define`);
      continue;
    }
    const own = ciWaves.startJobOf(wave);
    // A start job it needs, and one its condition reads: both must be its own wave's alone.
    const needed = starts.filter((start) => needsOf(source).includes(start));
    const read = starts.filter((start) => source.includes(`needs.${start}.result`));
    const waits = [...new Set([...needed, ...read])];
    if (own ? needed.join(',') !== own || read.join(',') !== own || !source.includes(`needs.${own}.result == 'success'`) : waits.length) {
      errors.push(own ? `${definition} must start in wave ${wave}: it needs ${own} alone and runs only after it succeeded`
        : `${definition} starts in wave one and must not wait for ${waits.join(', ')}`);
    }
  }
  // Every test job has its wave: a job that runs with the tests (skip_tests) and is not a start job.
  const jobs = [...jobNames(workflow)].filter((job) => !starts.includes(job)
    && /^    if: .*needs\.review_scope\.outputs\.skip_tests != 'true'/m.test(jobSource(workflow, job)));
  for (const job of jobs) {
    if (!Object.hasOwn(ciWaves.DEFINITION_WAVES, job)) errors.push(`${job} runs with the tests but has no wave in tests/ci/ci-waves.json`);
  }
  return errors;
}

function jobNames(workflow) {
  const text = workflow.replace(/\r\n/g, '\n');
  const jobs = text.slice(text.search(/^jobs:\n/m));
  return new Set([...jobs.matchAll(/^  ([A-Za-z0-9_-]+):\n/gm)].map((match) => match[1]));
}

// A split definition and its copy (tests/ci/ci-waves.json) are one source: every key but the id, needs, if and the
// matrix list is the same (and in the copy an alias of the original's anchor), the condition differs only by the start
// job and the list it reads, and each reads its own list with the empty-list guard.
const SPLIT_DIFFERS = Object.freeze(['needs', 'if', 'strategy']);

function splitDefinitionErrors(workflow) {
  const errors = [];
  for (const [original, { copy }] of Object.entries(ciWaves.WAVES.split)) {
    const sources = { [original]: jobSource(workflow, original), [copy]: jobSource(workflow, copy) };
    if (!sources[original] || !sources[copy]) {
      errors.push(`pr-gates.yml must define ${original} and its copy ${copy}`);
      continue;
    }
    const [own, copied] = [original, copy].map((definition) => keysOf(sources[definition], 4));
    const raw = keysOf(jobSource(workflow, copy, { raw: true }), 4);
    for (const key of new Set([...Object.keys(own), ...Object.keys(copied)])) {
      if (SPLIT_DIFFERS.includes(key)) continue;
      if (own[key] !== copied[key]) errors.push(`${copy} must keep ${original}'s ${key}`);
      else if (!/^    [A-Za-z0-9_-]+: \*[A-Za-z0-9_-]+$/.test(raw[key] || '')) errors.push(`${copy}'s ${key} must be an alias of ${original}'s`);
    }
    const [ownStrategy, copiedStrategy] = [own, copied].map((keys) => keysOf(`  strategy:\n${(keys.strategy || '').split('\n').slice(1).join('\n')}`, 6));
    for (const key of new Set([...Object.keys(ownStrategy), ...Object.keys(copiedStrategy)])) {
      if (key !== 'matrix' && ownStrategy[key] !== copiedStrategy[key]) errors.push(`${copy} must keep ${original}'s strategy ${key}`);
    }
    const bare = (definition, keys) => Object.values(ciWaves.WAVES.startJobs)
      .reduce((condition, start) => condition.replaceAll(`needs.${start}.result == 'success' && `, ''),
        (keys.if || '').replace(ciWaves.listCondition(definition), 'LIST'));
    if (bare(original, own) !== bare(copy, copied)) errors.push(`${copy}'s condition must be ${original}'s but for its start job and its list`);
    const ownNeeds = (definition) => needsOf(sources[definition]).filter((need) => !Object.values(ciWaves.WAVES.startJobs).includes(need));
    if (ownNeeds(original).join(',') !== ownNeeds(copy).join(',')) errors.push(`${copy} must need what ${original} needs but for its start job`);
    for (const definition of [original, copy]) {
      const matrix = /^      matrix:\n(        [A-Za-z0-9_-]+: .*)\n/m.exec(sources[definition])?.[1] || '';
      const key = /^ +([A-Za-z0-9_-]+):/.exec(matrix)?.[1] || '';
      if (matrix !== ciWaves.matrixLine(definition, key)) errors.push(`${definition}'s matrix must read only its own list, ${ciWaves.listOutput(definition)}`);
      if (!(/^    if: .*$/m.exec(sources[definition])?.[0] || '').includes(` && ${ciWaves.listCondition(definition)} `)) {
        errors.push(`${definition} must be skipped when its list is empty`);
      }
    }
  }
  return errors;
}

function parsePlaywrightList(output) {
  return String(output || '').split(/\r?\n/).filter(
    (line) => /^\s*(?:\[[^\]]+\]\s+›\s+)?[^:]+:\d+:\d+\s+›\s+.+/.test(line),
  );
}

function discoverComponentCases(repoRoot) {
  return parsePlaywrightList(listPlaywrightTests(repoRoot, COMPONENT_CONFIG));
}

// The test-data matrix contract checks case names; this count stops the
// component job from passing when its own discovery loses cases.
function validateComponentDiscovery(componentCases, matrix) {
  const owned = matrix.filter((entry) => entry.config === COMPONENT_CONFIG).length;
  return componentCases.length === owned
    ? []
    : [`component discovery found ${componentCases.length} cases but ${TEST_DATA_MATRIX} owns ${owned}`];
}

// setup-uv publishes no floating major tag (`@v10` does not resolve), so the action is pinned by commit.
const PINNED_UV = [
  /astral-sh\/setup-uv@[0-9a-f]{40}[^\r\n]*\r?\n\s+with:\s*\r?\n\s+version:\s*["']\d+\.\d+\.\d+["']\s*\r?\n\s+enable-cache:\s*false/,
  'pinned uncached uv',
];

function uvInstall(requirements) {
  const file = requirements.replaceAll('.', '\\.');
  return [
    new RegExp(`uv pip install --system --compile-bytecode --python "\\$\\{\\{ env\\.pythonLocation \\}\\}" -r ${file}\\s`),
    `uv install of ${requirements}`,
  ];
}

function validateDependencyContract(requirements) {
  const lines = String(requirements || '').split(/\r?\n/).map((line) => line.trim().toLowerCase());
  return lines.includes('imageio-ffmpeg==0.8.2')
    ? []
    : ['CI requires imageio-ffmpeg 0.8.2 for the approved bundled FFmpeg contract'];
}

function skipAllowed(skip, allowedSkips) {
  return (allowedSkips || []).some((allowed) => {
    if (typeof allowed === 'string') return allowed === skip.nodeId;
    if (!allowed || typeof allowed !== 'object') return false;
    const nodePattern = new RegExp(allowed.nodeIdPattern || '^$');
    const reasonPattern = new RegExp(allowed.reasonPattern || '.*');
    return nodePattern.test(skip.nodeId) && reasonPattern.test(skip.reason || '');
  });
}

function validatePytestCollection(observed, policy) {
  const errors = [];
  const cases = Number(observed?.collectedCases);
  const modules = Number(observed?.collectedModules);
  if (!Number.isInteger(cases) || cases < MINIMUM_PYTEST_CASES
    || !Number.isInteger(modules) || modules < MINIMUM_PYTEST_MODULES) {
    errors.push(`pytest collection must retain at least 3,037 cases across 147 modules`);
  }
  for (const skip of observed?.skipped || []) {
    if (!skipAllowed(skip, policy?.allowedSkips || [])) {
      errors.push(`unexpected skip: ${skip.nodeId}${skip.reason ? ` (${skip.reason})` : ''}`);
    }
  }
  return errors;
}

function requirePatterns(source, patterns, label, errors) {
  for (const [pattern, description] of patterns) {
    if (!pattern.test(source)) errors.push(`${label} is missing ${description}`);
  }
}

// A job's time report (ci-times-*) is the Cloud Verification Gate's evidence that each planned unit ran (plan-ci.cjs
// verify). Its upload fails the job, so gh run rerun --failed writes it again; a green job with no report would leave
// the gate red with nothing to rerun.
function timeReportUploadErrors(workflow) {
  return workflow.split(/\r?\n(?= +- )/)
    .filter((step) => /uses: actions\/upload-artifact@/.test(step) && /\n +name: ci-times-/.test(step) && /\n +continue-on-error:/.test(step))
    .map((step) => `the ${/\n +name: (ci-times-\S*)/.exec(step)[1].replace(/\$\{\{.*/, '')}* upload must not continue on error: the Cloud `
      + 'Verification Gate reads that report as its evidence that each planned unit ran, and a green job whose upload failed '
      + 'is never rerun by gh run rerun --failed');
}

// actions/download-artifact with a run-id lists only that run's first 100 artifacts, so a pattern can silently miss
// some (run 51474791425: 100 of 182, half the Python shards). A download by name asks for that name; a pattern from
// another run goes through gh run download, which reads the whole list.
function crossRunPatternErrors(workflow) {
  return workflow.split(/\r?\n(?= +- )/)
    .filter((step) => /uses: actions\/download-artifact@/.test(step) && /\n +run-id:/.test(step) && /\n +pattern:/.test(step))
    .map((step) => `the download of ${/\n +pattern: *(\S+)/.exec(step)[1]} from another run must use gh run download: `
      + 'download-artifact with a run-id and a pattern lists only the run\'s first 100 artifacts');
}

function validateWorkflowContract(workflow) {
  const errors = [...pipelineTriggerErrors(workflow), ...startOrderErrors(workflow), ...splitDefinitionErrors(workflow),
    ...ownershipErrors(workflow), ...timeReportUploadErrors(workflow), ...crossRunPatternErrors(workflow)];
  // GitHub rejects the whole workflow file when a step keeps a `with:` whose last input was removed.
  if (/^( +)with:[ \t]*\r?\n(?!\1 +\S)/m.test(workflow)) errors.push('foundation workflow has an empty with: block');
  requirePatterns(workflow, [
    [/ExpectedMajorVersion\s+18/, 'PostgreSQL 18'],
    [/9\.0\.2-essentials_build-www\.gyan\.dev/,'FFmpeg 9.0.2-essentials_build-www.gyan.dev'],
  ], 'foundation workflow', errors);

  const jobs = {
    // The performance shards' shared library image (P9-CI-047); validate-performance-matrix.cjs owns its steps.
    libraryImage: jobSource(workflow, 'e2e_performance_library_image'),
    portable: jobSource(workflow, 'test_js'),
    components: jobSource(workflow, 'test_components'),
    windowsNode: jobSource(workflow, 'test_node_windows'),
    python: jobSource(workflow, 'test_python'),
    parity: jobSource(workflow, 'e2e_production_parity'),
    phase7: jobSource(workflow, 'e2e_phase7'),
    phase7Boundary: jobSource(workflow, 'e2e_phase7_boundary'),
    mobile: jobSource(workflow, 'e2e_mobile'),
    functional: jobSource(workflow, 'e2e_functional'),
    performance: jobSource(workflow, 'e2e_performance_ci'),
  };
  if (!jobs.functional) errors.push('foundation workflow must preserve the functional job');
  if (!jobs.performance) errors.push('foundation workflow must preserve the performance job');

  for (const [name, source] of Object.entries(jobs)) {
    if (!source && !['functional', 'performance'].includes(name)) {
      errors.push(`foundation workflow is missing ${name} job`);
    }
  }

  for (const [name, source] of Object.entries(jobs)) {
    if (!source) continue;
    requirePatterns(source, [
      [/^      - review_prerequisites\r?$/m, 'review_prerequisites dependency'],
      [/^    if: \$\{\{ !cancelled\(\) && needs\.review_prerequisites\.result == 'success'/m, 'successful review prerequisite and cancellable job condition'],
    ], `${name} job`, errors);
  }

  for (const [name, source] of [['portable', jobs.portable], ['production parity', jobs.parity]]) {
    if (!source) continue;
    if (!/runs-on:\s*ubuntu-latest/.test(source)) errors.push(`${name} job must run on Ubuntu`);
    if (/github\.event\.pull_request\.head\.repo\.full_name\s*==\s*github\.repository/.test(source)) {
      errors.push(`${name} portable job must remain available to forks without secrets`);
    }
    if (/secrets\./.test(source)) errors.push(`${name} portable job must not receive secrets`);
  }

  if (jobs.components) {
    if (!/runs-on:\s*windows-2025/.test(jobs.components)) {
      errors.push('components job must run on windows-2025 for its approved win32 snapshots');
    }
    if (/github\.event\.pull_request\.head\.repo\.full_name\s*==\s*github\.repository/.test(jobs.components)) {
      errors.push('components job must remain available to forks without secrets');
    }
    if (/secrets\./.test(jobs.components)) errors.push('components job must not receive secrets');
  }

  if (jobs.libraryImage && (!/runs-on:\s*windows-2025/.test(jobs.libraryImage)
    || !/github\.event\.pull_request\.head\.repo\.full_name\s*==\s*github\.repository/.test(jobs.libraryImage))) {
    errors.push('performance library image job must run on windows-2025 and be limited to a same-repository pull request');
  }

  for (const [name, source] of [['windows Node', jobs.windowsNode], ['Windows Python', jobs.python]]) {
    if (!source) continue;
    if (!/runs-on:\s*windows-2025/.test(source)) errors.push(`${name} job must run on windows-2025`);
    if (!/github\.event\.pull_request\.head\.repo\.full_name\s*==\s*github\.repository/.test(source)) {
      errors.push(`${name} job must be limited to a same-repository pull request`);
    }
    requirePatterns(source, [
      [/node-version:\s*["']22["']/, 'Node.js 22'],
      [/python-version:\s*["']3\.11["']/, 'Python 3.11'],
      [/cache:\s*npm/, 'npm cache'],
      PINNED_UV,
      uvInstall(name === 'Windows Python' ? 'requirements.txt' : 'requirements-runtime.txt'),
      [/-Mode\s+Provision/, 'isolated PostgreSQL provision'],
      [/-Mode\s+Teardown/, 'isolated PostgreSQL teardown'],
      [/\$env:PGPASSWORD\s*=\s*\$null[\s\S]*write-foundation-version-manifest\.cjs\s+--profile=windows/, 'clear inherited PostgreSQL admin password before version manifest'],
      [/write-foundation-version-manifest\.cjs\s+--profile=windows/, 'Windows version manifest validation'],
      [/foundation-versions-[^\r\n]*github\.run_attempt/, 'run-attempt version manifest artifact'],
      [/if:\s*\$\{\{\s*always\(\)\s*\}\}/, 'always-running evidence upload'],
    ], name, errors);
  }

  requirePatterns(jobs.portable, [
    [/node-version:\s*["']22["']/, 'Node.js 22'],
    [/python-version:\s*["']3\.11["']/, 'Python 3.11'],
    [/cache:\s*npm/, 'npm cache'],
    [/cache-dependency-path:\s*package-lock\.json/, 'package-lock.json cache dependency path'],
    PINNED_UV,
    uvInstall('requirements-runtime.txt'),
    [/npm run test:js:all -- --reports="\$RUNNER_TEMP\/node-tests"\s*$/m, 'complete glob-discovered Node suite with reports'],
    [/run: node scripts\/ci\/validate-bounded-interactions\.cjs\s*$/m, 'complete bounded interaction inventory validation'],
    [/run: node scripts\/run-bounded-interactions\.cjs --node-evidence "\$RUNNER_TEMP\/node-tests"\s*$/m, 'skip-free bounded interaction JavaScript contracts'],
    [/timeout-minutes:\s*45/, 'bounded timeout'],
    [/write-foundation-version-manifest\.cjs\s+--profile=component/, 'version manifest validation'],
    [/version-manifest/, 'version manifest artifact'],
    [/if:\s*\$\{\{\s*always\(\)\s*\}\}/, 'version manifest upload must always run'],
  ], 'portable JavaScript job', errors);
  requirePatterns(jobs.components, [
    [/node-version:\s*["']22["']/, 'Node.js 22'],
    [/chrome-version:\s*["']151\.0\.7922\.138["']/, 'published pinned Chrome 151.0.7922.138'],
    [/PLAYWRIGHT_CHROME_EXECUTABLE/, 'pinned Chrome executable handoff'],
    // Playwright's CLI with node: npm and npx hand a planned job's file list to cmd.exe, which stops at 8,191 characters.
    [/node node_modules\/@playwright\/test\/cli\.js test --config=playwright\.component\.config\.js/, 'all component cases'],
    [/write-foundation-version-manifest\.cjs\s+--profile=component/, 'component version manifest'],
  ], 'component job', errors);
  requirePatterns(jobs.windowsNode, [
    [/node scripts\/ci\/run-node-tests\.cjs --windows "--reports=\$env:RUNNER_TEMP\\node-tests"\s*$/m, 'Windows-dependent Node tests with reports'],
  ], 'Windows Node job', errors);
  requirePatterns(jobs.python, [
    [/pytest\s+--collect-only\s+-q/, 'pytest collection inventory'],
    [/--pytest-collection=/, 'pytest collection-floor validation'],
    [/pytest\s+-q\s+--junitxml=/, 'complete pytest JUnit run'],
    [/--pytest-junit=/, 'unexpected-skip validation'],
    [/--allowed-skips=/, 'allowed skips option'],
    [/pytest-allowed-skips\.json/, 'explicit skip allowlist'],
  ], 'Python job', errors);
  requirePatterns(jobs.parity, [
    [/npm run check:e2e-production-parity/, 'production parity command'],
  ], 'production parity job', errors);

  for (const [name, source, command] of [
    ['Phase 7 auth', jobs.phase7, 'node node_modules/@playwright/test/cli.js test --config=playwright.phase7-auth.config.js'],
    ['Phase 7 admin', jobs.phase7, 'node node_modules/@playwright/test/cli.js test --config=playwright.phase7-admin.config.js'],
    ['Phase 7 admin capability boundary', jobs.phase7Boundary, 'node node_modules/@playwright/test/cli.js test --config=playwright.phase7-admin.config.js'],
    ['Phone layout', jobs.mobile, 'node node_modules/@playwright/test/cli.js test --config=playwright.mobile-layout.config.js'],
    ['Phone feedback', jobs.mobile, 'node node_modules/@playwright/test/cli.js test --config=playwright.mobile-feedback.config.js'],
  ]) {
    if (!source) continue;
    if (!/runs-on:\s*windows-2025/.test(source)) errors.push(`${name} job must run on windows-2025`);
    if (!/github\.event\.pull_request\.head\.repo\.full_name\s*==\s*github\.repository/.test(source)) {
      errors.push(`${name} job must be limited to a same-repository pull request`);
    }
    for (const dependency of ['review_scope', 'pr_agent_review', 'codex_review']) {
      if (!new RegExp(`- ${dependency}(?:\\r?\\n|$)`).test(source)) {
        errors.push(`${name} job is missing review dependency ${dependency}`);
      }
    }
    requirePatterns(source, [
      [/node-version:\s*["']22["']/, 'Node.js 22'],
      [/python-version:\s*["']3\.11["']/, 'Python 3.11'],
      [/chrome-version:\s*["']151\.0\.7922\.138["']/, 'pinned Chrome'],
      [/PLAYWRIGHT_BROWSER:\s*chrome/, 'pinned Chrome selection'],
      [/PLAYWRIGHT_CHROME_EXECUTABLE/, 'pinned Chrome executable handoff'],
      [/-Mode\s+Provision/, 'isolated PostgreSQL provision'],
      [/-Mode\s+Teardown/, 'isolated PostgreSQL teardown'],
      [new RegExp(command.replaceAll(':', '\\:')), 'dedicated Playwright command'],
    ], name, errors);
  }

  // Both Phase 7 suites share one job (P9-CI-051); an always-running last step reports each suite's
  // own result, which every verification gate reads under the suite's own name.
  requirePatterns(jobs.phase7, [
    [/- name: Report Phase 7 suite results\r?\n\s+id: phase7_results\r?\n\s+if: \$\{\{ always\(\) \}\}/, 'always-running suite result report'],
  ], 'Phase 7 job', errors);
  for (const suite of ['auth', 'admin']) {
    if (!jobs.phase7.includes(`${suite}_result: \${{ steps.phase7_results.outputs.${suite}_result }}`)) {
      errors.push(`Phase 7 job must output the ${suite} suite's own result`);
    }
  }
  if (!jobs.phase7Boundary.includes('admin_result: ${{ steps.phase7_results.outputs.admin_result }}')) {
    errors.push("Phase 7 capability-boundary job must output its admin shard's own result");
  }
  // Question 41: the admin suite runs as two shards (e2e_phase7 and e2e_phase7_boundary); every gate
  // reads auth from e2e_phase7 and admin as both shards' joined result (scripts/ci/join-shard-results.cjs).
  const count = (needle) => workflow.split(needle).length - 1;
  if (count("${{ needs.e2e_phase7.outputs.auth_result || 'skipped' }}") !== 2
    || !workflow.includes('e2e_phase7_auth: needs.e2e_phase7.outputs.auth_result || "skipped",')) {
    errors.push("every verification gate must read the Phase 7 auth suite's own result");
  }
  if (count("${{ needs.e2e_phase7.outputs.admin_result || 'skipped' }}") !== 2
    || count("${{ needs.e2e_phase7_boundary.outputs.admin_result || 'skipped' }}") !== 2
    || count('e2e_phase7_admin = [string](node scripts/ci/join-shard-results.cjs $env:PHASE7_ADMIN_RESULT $env:PHASE7_ADMIN_BOUNDARY_RESULT)') !== 2
    || !/e2e_phase7_admin: require\("\.\/scripts\/ci\/join-shard-results\.cjs"\)\.joinShardResults\(\[\s*needs\.e2e_phase7\.outputs\.admin_result \|\| "skipped",\s*needs\.e2e_phase7_boundary\.outputs\.admin_result \|\| "skipped",/.test(workflow)) {
    errors.push("every verification gate must read the Phase 7 admin suite as both shards' joined result");
  }

  for (const source of [jobs.functional, jobs.performance]) {
    if (!source) continue;
    for (const dependency of ['review_scope', 'pr_agent_review', 'codex_review']) {
      if (!new RegExp(`- ${dependency}(?:\\r?\\n|$)`).test(source)) {
        errors.push(`heavy browser job is missing review dependency ${dependency}`);
      }
    }
  }
  // Each functional lane writes its own manifest (P9-CI-041), so the lane script is part of the job.
  const functionalLane = jobs.functional && fs.readFileSync(path.join(__dirname, 'run-functional-lane.ps1'), 'utf8');
  requirePatterns(jobs.functional && `${jobs.functional}\n${functionalLane}`, [
    [/\$env:PGPASSWORD\s*=\s*\$null[\s\S]*write-foundation-version-manifest\.cjs\s+--profile=windows/, 'clear inherited PostgreSQL admin password before version manifest'],
    [/write-foundation-version-manifest\.cjs\s+--profile=windows/, 'Windows version manifest validation'],
    [/foundation-versions-[^\r\n]*github\.run_attempt/, 'run-attempt version manifest artifact'],
    [/if:\s*\$\{\{\s*always\(\)\s*\}\}/, 'always-running version manifest upload'],
  ], 'functional browser job', errors);
  requirePatterns(jobs.performance, [
    [/run-performance-shard\.ps1/, 'shared PostgreSQL performance shard runner'],
    [/foundation-versions-performance-[^\r\n]*github\.run_attempt/, 'per-target run-attempt version manifest artifact'],
    [/if:\s*\$\{\{\s*always\(\)/, 'always-running version manifest upload'],
  ], 'performance browser job', errors);
  if (/name:\s*Write performance foundation version manifest/.test(jobs.performance)) {
    errors.push('performance browser job must not probe the PostgreSQL version before shard provisioning');
  }
  return errors;
}

function parsePytestCollectionOutput(output, repoRoot) {
  const source = String(output || '');
  const match = source.match(/(\d+) tests? collected/i);
  const modules = new Set();
  for (const line of source.split(/\r?\n/)) {
    const moduleMatch = /^\s*(tests[\\/]py[\\/]test_[^:\s]+\.py)(?:::|\s|$)/.exec(line);
    if (moduleMatch) modules.add(moduleMatch[1].replaceAll('\\', '/'));
  }
  return { collectedCases: match ? Number(match[1]) : 0, collectedModules: modules.size, skipped: [] };
}

function decodeXml(value) {
  return String(value || '')
    .replaceAll('&quot;', '"')
    .replaceAll('&apos;', "'")
    .replaceAll('&lt;', '<')
    .replaceAll('&gt;', '>')
    .replaceAll('&amp;', '&');
}

function parsePytestJunit(xml) {
  const skipped = [];
  const testCasePattern = /<testcase\b([^>]*?)(?<!\/)>([\s\S]*?)<\/testcase>/g;
  for (const match of String(xml || '').matchAll(testCasePattern)) {
    if (!/<skipped\b/.test(match[2])) continue;
    const attributes = match[1];
    const className = /(?:^|\s)classname="([^"]*)"/.exec(attributes)?.[1] || '';
    const name = /(?:^|\s)name="([^"]*)"/.exec(attributes)?.[1] || '';
    const skipTag = /<skipped\b([^>]*)/.exec(match[2])?.[1] || '';
    const reason = /message="([^"]*)"/.exec(skipTag)?.[1] || '';
    skipped.push({ nodeId: `${decodeXml(className)}::${decodeXml(name)}`, reason: decodeXml(reason) });
  }
  return skipped;
}

module.exports = {
  splitDefinitionErrors,
  discoverComponentCases,
  parsePlaywrightList,
  parsePytestCollectionOutput,
  parsePytestJunit,
  validateComponentDiscovery,
  validateDependencyContract,
  validatePytestCollection,
  validateWorkflowContract,
};

if (require.main === module) {
  try {
    const repoRoot = path.resolve(__dirname, '..', '..');
    const workflow = fs.readFileSync(path.join(repoRoot, '.github', 'workflows', 'pr-gates.yml'), 'utf8');
    const requirements = fs.readFileSync(path.join(repoRoot, 'requirements-runtime.txt'), 'utf8');
    const errors = [
      ...validateWorkflowContract(workflow),
      ...validateDependencyContract(requirements),
    ];
    if (process.argv.includes('--list')) {
      const nodeFiles = discoverNodeTestFiles(repoRoot);
      if (nodeFiles.length === 0) errors.push('Node test discovery is empty');
      errors.push(...validateComponentDiscovery(
        discoverComponentCases(repoRoot),
        JSON.parse(fs.readFileSync(path.join(repoRoot, TEST_DATA_MATRIX), 'utf8')),
      ));
    }
    const collectionArg = process.argv.find((arg) => arg.startsWith('--pytest-collection='));
    if (collectionArg) {
      const collectionPath = collectionArg.slice('--pytest-collection='.length);
      errors.push(...validatePytestCollection(
        parsePytestCollectionOutput(fs.readFileSync(collectionPath, 'utf8'), repoRoot),
        { allowedSkips: [] },
      ));
    }
    const junitArg = process.argv.find((arg) => arg.startsWith('--pytest-junit='));
    if (junitArg) {
      const allowlistArg = process.argv.find((arg) => arg.startsWith('--allowed-skips='));
      if (!allowlistArg) throw new Error('--allowed-skips is required with --pytest-junit');
      const allowedSkips = JSON.parse(fs.readFileSync(allowlistArg.slice('--allowed-skips='.length), 'utf8'));
      const skipped = parsePytestJunit(fs.readFileSync(junitArg.slice('--pytest-junit='.length), 'utf8'));
      errors.push(...validatePytestCollection(
        { collectedCases: MINIMUM_PYTEST_CASES, collectedModules: MINIMUM_PYTEST_MODULES, skipped },
        { allowedSkips },
      ));
    }
    if (errors.length > 0) {
      for (const error of errors) process.stderr.write(`${error}\n`);
      process.exitCode = 1;
    } else {
      process.stdout.write('foundation gates validated\n');
    }
  } catch (error) {
    process.stderr.write(`${error?.message || error}\n`);
    process.exitCode = 1;
  }
}
