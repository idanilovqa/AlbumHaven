const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const { MAX_PARALLEL, SPLIT_GATES, gateJobs, gateMatrix, planGate } = require('../../scripts/ci/heavy-gate-parts.cjs');
const { GATES } = require('../../scripts/ci/dispatch-heavy-gates.cjs');
const { FUNCTIONAL_SUITES, functionalCaseAreas } = require('../../scripts/ci/validate-functional-shards.cjs');

const repositoryRoot = path.resolve(__dirname, '../..');
const read = (file) => fs.readFileSync(path.join(repositoryRoot, file), 'utf8').replace(/\r\n/g, '\n');
const workflow = read('.github/workflows/heavy-gates.yml');
const gateRunner = read('scripts/run-regression-gate.ps1');
const searchRunner = read('scripts/run-search-regressions.ps1');
const functionalRunner = read('scripts/run-functional-e2e-local.ps1');

function job(id) {
  const start = workflow.indexOf(`\n  ${id}:\n`);
  assert.notEqual(start, -1, `heavy-gates.yml has no job ${id}`);
  const rest = workflow.slice(start + 1);
  const next = rest.slice(1).search(/\n {2}[a-z][a-z-]*:\n/);
  // Up to the next job, without the comment that introduces it.
  return (next === -1 ? rest : rest.slice(0, next + 1)).replace(/(?:\n {2}#[^\n]*)+\n*$/, '\n');
}

function powershell() {
  for (const candidate of ['pwsh', 'powershell']) {
    if (spawnSync(candidate, ['-NoProfile', '-Command', 'exit 0']).status === 0) return candidate;
  }
  return null;
}

function gateScript(args) {
  return spawnSync(powershell(), ['-NoProfile', '-File', path.join(repositoryRoot, 'scripts/run-regression-gate.ps1'), ...args], {
    encoding: 'utf8', cwd: repositoryRoot, windowsHide: true,
  });
}

const fakePlan = (lanes) => (gate, out) => ({ sha256: `sha-of-${gate}`, lanes: lanes[gate], out });

test('a gate with a functional stage becomes one checks job and one job per planned lane; the others stay whole', () => {
  const planned = [];
  const matrix = gateMatrix(['search', 'html-reload', 'edit-tags', 'focused', 'android-update'], 'plans', (gate, out) => {
    planned.push([gate, out]);
    return fakePlan({ search: ['functional-2', 'functional-1'], 'edit-tags': ['functional-1'] })(gate, out);
  });
  assert.deepEqual(matrix, {
    whole: [{ gate: 'html-reload' }, { gate: 'focused' }],
    split: ['search', 'edit-tags'],
    search: [
      { gate: 'search', part: 'checks' },
      { gate: 'search', part: 'lane', lane: 'functional-2', sha256: 'sha-of-search' },
      { gate: 'search', part: 'lane', lane: 'functional-1', sha256: 'sha-of-search' },
    ],
    problematic_files: [],
    edit_tags: [
      { gate: 'edit-tags', part: 'checks' },
      { gate: 'edit-tags', part: 'lane', lane: 'functional-1', sha256: 'sha-of-edit-tags' },
    ],
  });
  assert.deepEqual(planned, [
    ['search', path.join('plans', 'search', 'ci-plan.json')],
    ['edit-tags', path.join('plans', 'edit-tags', 'ci-plan.json')],
  ], 'each split gate is planned once, into a folder of its own');
});

test('the split gates are gates of the helper, and every other gate runs whole', () => {
  for (const gate of Object.keys(SPLIT_GATES)) assert.ok(GATES.includes(gate), gate);
  assert.deepEqual(Object.keys(SPLIT_GATES), ['search', 'problematic-files', 'edit-tags']);
});

test('a split gate\'s plan holds exactly the cases the whole gate runs, each in one lane', (t) => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'gate-plan-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const registry = JSON.parse(read('tests/ci/functional-shards.json')).cases;
  for (const [gate, [kind, name]] of Object.entries(SPLIT_GATES)) {
    const out = path.join(directory, gate, 'ci-plan.json');
    const planned = planGate(gate, out);
    const plan = JSON.parse(fs.readFileSync(out, 'utf8'));
    const lanes = plan.jobs.filter((entry) => entry.suite === 'functional').flatMap((entry) => entry.lanes);
    assert.deepEqual(planned.lanes, lanes.map((lane) => lane.name));
    assert.equal(planned.sha256, crypto.createHash('sha256').update(fs.readFileSync(out)).digest('hex'));
    const titles = lanes.flatMap((lane) => lane.invocations.flatMap((invocation) => invocation.cases.map((owned) => owned.case)));
    const expected = registry.filter((owned) => (kind === '--suite'
      ? owned.suite === name : functionalCaseAreas(owned).includes(name))).map((owned) => owned.case);
    assert.ok(expected.length > 0, `${gate} selects cases`);
    if (kind === '--suite') assert.ok(Object.hasOwn(FUNCTIONAL_SUITES, name), name);
    assert.deepEqual([...titles].sort(), [...expected].sort(), `${gate}: every case of the selection exactly once`);
  }
});

test('the hosted split plans what the local gate runs: one selection per gate in the scripts and the planner', () => {
  const declared = (gate, key) => new RegExp(`'${gate}' = @\\{[^}]*?${key} = '([^']+)'`, 's').exec(gateRunner)?.[1];
  assert.equal(declared('search', 'FunctionalSuite'), SPLIT_GATES.search[1]);
  assert.equal(declared('edit-tags', 'FunctionalSuite'), SPLIT_GATES['edit-tags'][1]);
  assert.equal(declared('problematic-files', 'FunctionalArea'), SPLIT_GATES['problematic-files'][1]);
  assert.match(searchRunner, new RegExp(`-Suite ${SPLIT_GATES.search[1]} -PythonPath`), 'the search gate\'s own script runs the same suite');
  for (const gate of ['html-reload', 'bounded-interactions', 'focused']) {
    assert.equal(declared(gate, 'FunctionalSuite'), undefined, gate);
    assert.equal(declared(gate, 'FunctionalArea'), undefined, gate);
  }
});

test(`a gate asks for its checks job and its lanes, at most ${MAX_PARALLEL} at once; any other gate for one job`, () => {
  assert.equal(MAX_PARALLEL, 10);
  const lanesOf = (gate) => ({ search: 9, 'edit-tags': 14, 'problematic-files': 3 })[gate];
  assert.equal(gateJobs(['search'], lanesOf), 10);
  assert.equal(gateJobs(['edit-tags'], lanesOf), 10, 'max-parallel holds a gate at ten slots');
  assert.equal(gateJobs(['problematic-files'], lanesOf), 4);
  assert.equal(gateJobs(['html-reload', 'bounded-interactions', 'focused', 'android-update'], lanesOf), 4);
  assert.equal(gateJobs(['android-update', 'android-return', 'android-handover'], lanesOf), 3);
  assert.equal(gateJobs(['search', 'problematic-files', 'html-reload', 'edit-tags', 'bounded-interactions'], lanesOf), 26);
});

test('a plan job plans the split gates once, after validating the selection, and publishes the plans', () => {
  const plan = job('plan');
  const windowsGates = ['search', 'problematic-files', 'html-reload', 'edit-tags', 'bounded-interactions', 'focused'];
  assert.ok(plan.includes(`    if: \${{ ${windowsGates.map((gate) => `contains(inputs.gates, '"${gate}"')`).join(' || ')} }}\n    runs-on: ubuntu-latest\n`));
  assert.ok(plan.includes('    steps:\n      # Every job checks the whole selection'), 'validation is the first step');
  assert.match(plan, /^ {6}- &validate-selection\n {8}name: Validate gate selection/m);
  assert.match(plan, /node scripts\/ci\/heavy-gate-parts\.cjs matrix --gates "\$GATES" --plans "\$RUNNER_TEMP\/gate-plan" --github-output "\$RUNNER_TEMP\/matrix"/);
  for (const key of ['whole', 'split', 'search', 'problematic_files', 'edit_tags']) {
    assert.ok(plan.includes(`      ${key}: \${{ steps.matrix.outputs.${key} }}\n`), key);
  }
  // No attempt in the name: a re-run of failed lanes reads the plan the first attempt made.
  assert.match(plan, /uses: actions\/upload-artifact@v4\n {8}with:\n {10}name: heavy-gate-plan\n {10}path: \$\{\{ runner\.temp \}\}\/gate-plan/);
  // A tested ref from before the split has no planner for it: its gates run whole, as before.
  assert.match(plan, /if \[ -f scripts\/ci\/heavy-gate-parts\.cjs \]; then/);
});

test('the plan job hands on the lanes and the whole gates; checks and bounded-interactions have jobs of their own', {
  skip: spawnSync('bash', ['-c', 'command -v jq']).status !== 0 && 'needs bash and jq',
}, (t) => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'gate-matrix-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const plan = job('plan');
  const loop = plan.slice(plan.indexOf("          while IFS='='"), plan.indexOf('>> "$GITHUB_OUTPUT"') + 20).split('\n').map((line) => line.slice(10)).join('\n');
  const lane = { gate: 'search', part: 'lane', lane: 'functional-1', sha256: 'a' };
  fs.writeFileSync(path.join(directory, 'matrix'), ['whole=[{"gate":"html-reload"},{"gate":"bounded-interactions"}]', 'split=["search"]',
    `search=${JSON.stringify([{ gate: 'search', part: 'checks' }, lane])}`, 'problematic_files=[]', 'edit_tags=[]', ''].join('\n'));
  const out = path.join(directory, 'out');
  const result = spawnSync('bash', ['-c', loop], { encoding: 'utf8', env: { ...process.env, RUNNER_TEMP: directory, GITHUB_OUTPUT: out } });
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(fs.readFileSync(out, 'utf8').trim().split(/\r?\n/), [
    'whole=[{"gate":"html-reload"}]', 'split=["search"]', `search=${JSON.stringify([lane])}`, 'problematic_files=[]', 'edit_tags=[]']);
});

test('the remainder job plans with the trusted code, reads the tested ref as data, and only with a proof run', () => {
  const remainder = job('remainder');
  assert.match(remainder, /\n {4}needs: plan\n {4}if: \$\{\{ inputs\.proof_run != '' \}\}\n {4}runs-on: ubuntu-latest\n {4}timeout-minutes: 70\n/);
  assert.ok(remainder.includes('    steps:\n      - *validate-selection\n'));
  assert.match(remainder, /ref: \$\{\{ inputs\.ref \}\}\n {10}path: tested\n {10}persist-credentials: false/);
  assert.match(remainder, /with: &trusted-planner\n {10}ref: \$\{\{ github\.sha \}\}\n {10}path: \.trusted-proof\n/);
  // Nothing of the tested checkout is run: git reads it, and the planner gets its path.
  assert.doesNotMatch(remainder, /node (?!\.trusted-proof\/)(?!-e )|working-directory|npm |tested\/scripts/);
  assert.match(remainder, /node \.trusted-proof\/scripts\/ci\/heavy-gate-proof\.cjs remainder --gates "\$GATES" --run "\$PROOF_RUN" --ref "\$REF" --tested tested /);
  // An input or an output reaches a script only through the environment.
  const script = remainder.slice(remainder.indexOf('- name: Plan what is left to run')).split('run: |')[1].split('\n\n')[0];
  assert.doesNotMatch(script, /\$\{\{/);
  assert.equal(workflow.match(/^permissions:\n(?: {2}.*\n)+/m)[0].replace(/ {2}#.*\n/g, ''), 'permissions:\n  contents: read\n  actions: read\n');
  assert.doesNotMatch(workflow, /^ {4}permissions:/m);
});

test('bounded-interactions waits for the remainder and takes over only through the trusted reader; without it, it runs whole', () => {
  const gate = job('bounded-interactions');
  assert.match(gate, /name: "Gate: bounded-interactions"\n {4}needs: \[plan, remainder\]\n {4}if: \$\{\{ !cancelled\(\) && needs\.plan\.result == 'success' && contains\(fromJSON\(inputs\.gates\), 'bounded-interactions'\) \}\}/);
  assert.match(gate, /- gate: bounded-interactions\n {12}proven: "\$\{\{ needs\.remainder\.outputs\.bounded \}\}"\n {4}steps: \*gate-steps\n/);
  const steps = job('gate');
  for (const name of ['Checkout the trusted proof reader', 'Download what PR Gates proved', 'Take over what PR Gates proved on the same PostgreSQL and image']) {
    assert.ok(steps.includes(`      - name: ${name}\n        if: \${{ matrix.proven == 'true' }}\n`), name);
  }
  assert.ok(steps.indexOf('heavy-gate-proof.cjs accept') < steps.indexOf('- name: Run ${{ matrix.gate }} gate'));
  assert.match(steps, /node \.trusted-proof\/scripts\/ci\/write-foundation-version-manifest\.cjs --profile=windows/);
});

test('whole gates run in the gate job; each split gate has its checks job and a lane matrix from the plans, with the same steps', () => {
  const gate = job('gate');
  assert.match(gate, /^ {4}needs: plan\n {4}if: \$\{\{ needs\.plan\.outputs\.whole != '\[\]' \}\}\n {4}runs-on: windows-2025/m);
  assert.match(gate, /include: \$\{\{ fromJSON\(needs\.plan\.outputs\.whole\) \}\}/);
  assert.match(gate, /^ {4}steps: &gate-steps\n/m);
  for (const [id, key] of [['search', 'search'], ['problematic-files', 'problematic_files'], ['edit-tags', 'edit_tags']]) {
    // The checks and measured targets wait for the plan alone, never for a proof.
    const checks = job(`${id}-checks`);
    assert.ok(checks.includes(`\n    name: "${id}: checks and measured targets"\n    needs: plan\n    if: \${{ contains(fromJSON(needs.plan.outputs.split), '${id}') }}\n    runs-on: windows-2025\n`), id);
    assert.ok(checks.includes(`\n          - gate: ${id}\n            part: checks\n    steps: *gate-steps\n`), id);
    const part = job(id);
    // Skipped only when the remainder job says every case is proven; without its output the whole plan runs.
    assert.ok(part.includes(`\n    needs: [plan, remainder]\n    if: \${{ !cancelled() && needs.plan.result == 'success' && needs.plan.outputs.${key} != '[]' && needs.remainder.outputs.${key} != '[]' }}\n    runs-on: windows-2025\n`), id);
    assert.ok(part.includes(`\n      fail-fast: false\n      max-parallel: ${MAX_PARALLEL - 1}\n      matrix:\n        include: \${{ fromJSON(needs.remainder.outputs.${key} || needs.plan.outputs.${key}) }}\n`), id);
    assert.ok(part.trimEnd().endsWith('    steps: *gate-steps'), `${id} runs the gate job's steps, not a copy`);
  }
});

test('a lane job runs its lane of the run\'s plan, checked by its SHA-256, and publishes the lane\'s blobs', () => {
  const steps = job('gate');
  assert.match(steps, /- name: Download the run's gate plan\n {8}if: \$\{\{ matrix\.part == 'lane' \}\}\n {8}uses: actions\/download-artifact@v4\n {8}with:\n {10}name: \$\{\{ matrix\.plan \|\| 'heavy-gate-plan' \}\}\n {10}path: \$\{\{ runner\.temp \}\}\/gate-plan/);
  assert.match(steps, /GATE_PART: \$\{\{ matrix\.part \}\}\n {10}GATE_LANE: \$\{\{ matrix\.lane \}\}\n {10}GATE_PLAN_SHA256: \$\{\{ matrix\.sha256 \}\}/);
  assert.match(steps, /if \(\$env:GATE_PART\) \{ \$selection\.Part = \$env:GATE_PART \}/);
  assert.match(steps, /if \(\$env:GATE_PART -eq "lane"\) \{\n\s+\$selection\.Plan = Join-Path \$env:RUNNER_TEMP "gate-plan\\\$\{\{ matrix\.gate \}\}\\ci-plan\.json"\n\s+\$selection\.Lane = \$env:GATE_LANE\n\s+\$selection\.PlanSha256 = \$env:GATE_PLAN_SHA256\n\s+\$selection\.BlobsOut = Join-Path \$env:RUNNER_TEMP "lane-blobs"/);
  // One artifact per lane, replaced by a later attempt, so the verdict reads each lane's last run only.
  assert.match(steps, /- name: Upload the lane's blobs\n {8}if: \$\{\{ always\(\) && matrix\.part == 'lane' \}\}\n {8}uses: actions\/upload-artifact@v4\n {8}with:\n {10}name: heavy-gate-blobs-\$\{\{ matrix\.gate \}\}-\$\{\{ matrix\.lane \}\}\n {10}path: \$\{\{ runner\.temp \}\}\/lane-blobs\n {10}overwrite: true/);
  assert.match(steps, /name: heavy-gate-\$\{\{ matrix\.gate \}\}\$\{\{ matrix\.part && format\('-\{0\}', matrix\.lane \|\| matrix\.part\) \|\| '' \}\}-\$\{\{ github\.run_attempt \}\}/);
  // The trusted listing names the part's fixtures, so a lane downloads only its own.
  assert.match(steps, /\$part = @\{\}\n\s+if \(\$env:GATE_PART\) \{ \$part = @\{ Part = \$env:GATE_PART \} \}/);
  assert.match(steps, /@replay @part -ListFixtureProfiles\)\)/);
});

test('each split gate has a verdict job of its own name that waits for that gate alone and proves every planned case ran exactly once', () => {
  assert.equal(workflow.includes('\n  verdict:\n'), false, 'no verdict that waits for every split gate');
  for (const gate of Object.keys(SPLIT_GATES)) {
    const verdict = job(`${gate}-verdict`);
    const output = gate.replace(/-/g, '_');
    // A static name: a gate the run did not select shows as a skipped job under the gate's name.
    assert.ok(verdict.includes(`\n    name: "Gate: ${gate}"\n`), gate);
    // Its own gate only, so a fast gate's verdict does not wait for the slowest gate's lanes.
    assert.ok(verdict.includes(`\n    needs: [plan, remainder, ${gate}-checks, ${gate}]\n    if: \${{ always() && needs.plan.result == 'success' && needs.plan.outputs.${output} != '[]' }}\n    runs-on: ubuntu-latest\n`), gate);
    assert.ok(verdict.includes(`\n    env:\n      GATE: ${gate}\n      CHECKS_RESULT: \${{ needs.${gate}-checks.result }}\n      LANES_RESULT: \${{ needs.${gate}.result }}\n`), gate);
    assert.ok(verdict.includes(`\n      REMAINDER: \${{ needs.remainder.outputs.${output} }}\n`), gate);
    assert.doesNotMatch(verdict, /matrix/, gate);
    assert.match(verdict, /\n {4}steps: [&*]verdict-steps\n/, gate);
  }
  // One step list for the three, written once.
  assert.equal(workflow.match(/&verdict-steps/g).length, 1);
  assert.equal(workflow.match(/\*verdict-steps/g).length, Object.keys(SPLIT_GATES).length - 1);
  const steps = job(`${Object.keys(SPLIT_GATES)[0]}-verdict`);
  assert.match(steps, /pattern: heavy-gate-blobs-\$\{\{ env\.GATE \}\}-\*\n {10}path: \$\{\{ runner\.temp \}\}\/blobs\n {10}merge-multiple: true/);
  assert.ok(steps.includes("PARTS_RESULT: ${{ env.CHECKS_RESULT == 'success' && env.LANES_RESULT || env.CHECKS_RESULT }}"), 'both the checks and the lanes');
  // With a proof the trusted check comes first; the tested ref's own proof of its lanes is left out only without lanes.
  const trusted = steps.indexOf('node .trusted-proof/scripts/ci/heavy-gate-proof.cjs check --gate "$GATE"');
  assert.ok(trusted > 0 && trusted < steps.indexOf('node scripts/ci/heavy-gate-parts.cjs verdict'));
  assert.ok(steps.includes("- name: Check that every case was planned or taken over\n        if: ${{ env.REMAINDER != '' }}\n"));
  assert.ok(steps.includes("- name: Give the gate's verdict\n        if: ${{ env.REMAINDER != '[]' }}\n"));
  assert.match(steps, /node scripts\/ci\/heavy-gate-parts\.cjs verdict --gate "\$GATE" --result "\$PARTS_RESULT" --plan "\$RUNNER_TEMP\/gate-plan\/\$GATE\/ci-plan\.json" --blobs "\$RUNNER_TEMP\/blobs"/);
});

test('the verdict fails for a part that did not succeed and for a failed exactly-once proof over every lane of the plan', (t) => {
  const { verdict } = require('../../scripts/ci/heavy-gate-parts.cjs');
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'gate-verdict-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const plan = { jobs: [{ suite: 'functional', lanes: [{ name: 'functional-1' }, { name: 'functional-2' }] }] };
  const planFile = path.join(directory, 'ci-plan.json');
  fs.writeFileSync(planFile, JSON.stringify(plan));
  const seen = [];
  const verify = (given) => { seen.push(given); return 0; };
  assert.deepEqual(verdict({ gate: 'search', result: 'success', plan: planFile, blobs: 'blobs' }, verify), []);
  assert.deepEqual(seen, [['local-verify', '--plan', planFile, '--blobs', 'blobs', '--lane', 'functional-1', '--lane', 'functional-2']]);
  assert.deepEqual(verdict({ gate: 'search', result: 'failure', plan: planFile, blobs: 'blobs' }, verify),
    ['search: its checks and lane jobs ended as failure, not success']);
  assert.deepEqual(verdict({ gate: 'search', result: 'success', plan: planFile, blobs: 'blobs' }, () => 1),
    ['search: not every planned case ran exactly once (the lines above name them)']);
});

test('without -Part the gate runs every stage; the hosted parts change which stages run, never what a stage is', {
  skip: !powershell() && 'needs PowerShell',
}, () => {
  assert.match(gateRunner, /\[ValidateSet\('', 'checks', 'lane'\)\]\[string\]\$Part = ''/);
  assert.match(searchRunner, /\[ValidateSet\('', 'checks'\)\]\[string\]\$Part = ''/);
  // The functional stage is skipped only for the checks part, in the gate runner and in the search gate's own script.
  assert.match(gateRunner, /if \(\$Part -ne 'checks'\) \{\n {4}if \(\$definition\.FunctionalSuite\) \{/);
  assert.match(searchRunner, /if \(\$Part -ne 'checks'\) \{\n {4}Invoke-Checked \{\n {8}& \$functionalRunner `\n {12}-Suite gallery-search-visual/);
  const profiles = (...args) => {
    const result = gateScript([...args, '-ListFixtureProfiles']);
    assert.equal(result.status, 0, result.stderr);
    return result.stdout.split(/\r?\n/).filter(Boolean);
  };
  assert.deepEqual(profiles('-Gate', 'search'), ['functional-core', 'synthetic-production-library']);
  assert.deepEqual(profiles('-Gate', 'search', '-Part', 'checks'), ['synthetic-production-library']);
  assert.deepEqual(profiles('-Gate', 'edit-tags', '-Part', 'checks'), ['synthetic-large-library', 'synthetic-production-library']);
  assert.deepEqual(profiles('-Gate', 'problematic-files', '-Part', 'lane'), ['functional-core']);
  const whole = gateScript(['-Gate', 'html-reload', '-Part', 'checks', '-ListFixtureProfiles']);
  assert.notEqual(whole.status, 0, 'a gate without a functional stage has no parts');
  assert.match(`${whole.stdout}${whole.stderr}`, /-Part goes with a gate that has a functional stage/);
  const noLane = gateScript(['-Gate', 'search', '-Part', 'lane', '-Lane', 'functional-1']);
  assert.notEqual(noLane.status, 0);
  assert.match(`${noLane.stdout}${noLane.stderr}`, /-Part lane needs -Plan, -Lane and -PlanSha256/);
});

test('a lane refuses a plan that is not the run\'s plan before anything runs', {
  skip: !powershell() && 'needs PowerShell',
}, (t) => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'gate-lane-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const plan = path.join(directory, 'ci-plan.json');
  const planText = '{"jobs":[]}';
  fs.writeFileSync(plan, planText);
  const planSha256 = crypto.createHash('sha256').update(planText).digest('hex');
  const result = gateScript(['-Gate', 'search', '-Part', 'lane', '-Lane', 'functional-1', '-Plan', plan, '-PlanSha256', '0'.repeat(64)]);
  assert.notEqual(result.status, 0);
  // The whole refusal on one line of its own: the shell's error view wraps a long message, or shortens it to the
  // script's source line, by the console's width, and the job log must show both hashes whole.
  const refusal = `The plan ${plan} is not the run's plan: its SHA-256 is ${planSha256}, the run's is ${'0'.repeat(64)}.`;
  assert.ok(result.stderr.split(/\r?\n/).includes(refusal), `no line of the error output is the refusal:\n${result.stderr}`);
});

test('the functional runner hands a lane\'s blobs to the caller, passed or failed, before it removes them', () => {
  assert.match(functionalRunner, /\[string\]\$BlobsOut,/);
  const copy = functionalRunner.indexOf('if ($BlobsOut -and (Test-Path -LiteralPath (Join-Path $runRoot \'blobs\'))) {');
  assert.notEqual(copy, -1);
  assert.ok(copy < functionalRunner.indexOf('if ($overallFailed) {\n    Write-Host "The plan and the lanes\' blobs are kept at'), 'copied before the failed exit');
  assert.ok(copy > functionalRunner.indexOf("'local-verify'"), 'copied after the lanes ran');
});

test('a planned job is checked as data before any step uses it: the plan job runs the tested ref\'s planner', {
  skip: spawnSync('bash', ['-c', 'exit 0']).status !== 0 && 'needs bash',
}, () => {
  const steps = job('gate');
  assert.ok(steps.includes('      - *validate-selection\n\n      # The matrix comes from the plan job'), 'right after the selection is validated');
  const script = steps.slice(steps.indexOf('      - name: Validate the planned job\n')).split('run: |\n')[1].split('\n\n')[0]
    .split('\n').map((line) => line.slice(10)).join('\n');
  const check = (planned) => spawnSync('bash', ['-c', script], {
    encoding: 'utf8', env: { ...process.env, GATES: '["search","html-reload"]', GATE: 'search', PART: '', LANE: '', SHA256: '', PLAN: '', ...planned },
  }).status;
  const sha = 'a'.repeat(64);
  assert.equal(check({ GATE: 'html-reload' }), 0);
  assert.equal(check({ PART: 'checks' }), 0);
  assert.equal(check({ PART: 'lane', LANE: 'functional-12', SHA256: sha }), 0);
  assert.notEqual(check({ GATE: 'edit-tags' }), 0, 'a gate outside the selection');
  assert.notEqual(check({ GATE: 'search"; exit 0; "' }), 0);
  assert.notEqual(check({ PART: 'everything' }), 0);
  assert.notEqual(check({ PART: 'lane', LANE: 'functional-1; whoami', SHA256: sha }), 0);
  assert.notEqual(check({ PART: 'lane', LANE: 'functional-1', SHA256: 'abc' }), 0);
  assert.notEqual(check({ PART: 'checks', LANE: 'functional-1' }), 0);
  assert.equal(check({ PART: 'lane', LANE: 'functional-1', SHA256: sha, PLAN: 'heavy-gate-remainder' }), 0);
  assert.notEqual(check({ PART: 'lane', LANE: 'functional-1', SHA256: sha, PLAN: 'other-artifact' }), 0);
  assert.notEqual(check({ PART: 'checks', PLAN: 'heavy-gate-remainder' }), 0);
  // A planned part, lane or SHA-256 reaches a script only through the environment, a condition or an artifact name.
  for (const line of steps.split('\n').filter((text) => /matrix\.(?:part|lane|sha256|plan|proven)\b/.test(text) && !text.trim().startsWith('#'))) {
    assert.match(line, /^ {8,10}(?:if|name|[A-Z0-9_]+): /, line);
  }
});
