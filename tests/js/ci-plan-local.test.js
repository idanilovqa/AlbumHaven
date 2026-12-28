const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const planCi = require('../../scripts/ci/plan-ci.cjs');
const { FUNCTIONAL_CASE_COUNT } = require('../../scripts/ci/validate-functional-shards.cjs');
const { functionalUnit, readRegistry } = require('../../scripts/ci/plan-functional-suite.cjs');
const { verifyLanes } = require('../../scripts/ci/functional-times-report.cjs');
const { zip } = require('./helpers/zip-archive.js');

const registry = readRegistry();
const directory = () => fs.mkdtempSync(path.join(os.tmpdir(), 'ci-plan-local-'));
const lanesOf = (plan) => plan.jobs.filter((job) => job.suite === 'functional').flatMap((job) => job.lanes);
const unitsOf = (lanes) => lanes.flatMap((lane) => lane.invocations.flatMap((invocation) => invocation.cases.map(functionalUnit)));

function local(args) {
  const out = path.join(directory(), 'ci-plan.json');
  const said = [];
  planCi.main(['local', '--out', out, ...args], { env: {}, write: (text) => said.push(text) });
  return { out, result: JSON.parse(said.join('')), plan: JSON.parse(fs.readFileSync(out, 'utf8')) };
}

test('a local run plans its selection from the fallback: every case, a suite, an area or exact titles', () => {
  const all = local([]);
  assert.deepEqual(new Set(unitsOf(lanesOf(all.plan))), new Set(registry.cases.map(functionalUnit)));
  assert.equal(all.result.cases, FUNCTIONAL_CASE_COUNT);
  assert.equal(all.result.partial, false);
  assert.deepEqual(all.result.lanes, lanesOf(all.plan).map((lane) => lane.name));
  assert.equal(all.result.sha256, crypto.createHash('sha256').update(fs.readFileSync(all.out)).digest('hex'));
  assert.equal(all.plan.times.source, 'fallback');

  const suite = local(['--suite', 'metadata-mutations']);
  assert.deepEqual(new Set(unitsOf(lanesOf(suite.plan))),
    new Set(registry.cases.filter((ownedCase) => ownedCase.suite === 'metadata-mutations').map(functionalUnit)));

  const titles = registry.cases.filter((ownedCase) => ownedCase.suite === 'cover-providers').slice(0, 2).map((ownedCase) => ownedCase.case);
  const exact = local(['--case', titles[0], '--case', titles[1]]);
  assert.deepEqual(unitsOf(lanesOf(exact.plan)).map((unit) => unit.split('|').at(-1)).sort(), [...titles].sort());

  const area = local(['--area', 'problematic-files']);
  assert.ok(area.result.cases > 0 && area.result.cases < FUNCTIONAL_CASE_COUNT);

  assert.throws(() => local(['--case', 'FTC-NOPE-001 not a case']), /^Error: Functional case must match one exact approved title: FTC-NOPE-001 not a case$/);
  assert.throws(() => local(['--case', titles[0], '--case', titles[0]]), /^Error: Duplicate functional case: /);
  assert.throws(() => local(['--suite', 'no-such-suite']), /^Error: Unknown functional suite: no-such-suite$/);
});

test('a local run repeats a given plan exactly: its lanes, or one of them, with its own SHA-256', () => {
  const given = local(['--suite', 'metadata-mutations']);
  const lane = given.result.lanes[0];
  const repeated = local(['--plan', given.out, '--lane', lane]);
  assert.deepEqual(repeated.result.lanes, [lane]);
  assert.equal(repeated.result.sha256, given.result.sha256, 'the given plan, byte for byte');
  assert.deepEqual(repeated.plan, given.plan);
  const [firstCase] = lanesOf(given.plan)[0].invocations[0].cases;
  const focused = local(['--plan', given.out, '--lane', lane, '--case', firstCase.case]);
  assert.equal(focused.result.partial, true);
  assert.equal(focused.result.cases, 1);
  assert.throws(() => local(['--plan', given.out, '--lane', 'functional-99']), /^Error: the plan .* has no lane functional-99; its lanes are /);
  assert.throws(() => local(['--plan', given.out, '--suite', 'cover-providers']),
    /^Error: a given plan already holds its selection: name a --lane or --case of it, not a --suite or --area$/);
  assert.throws(() => local(['--lane', lane]), /^Error: --lane names a lane of a given plan: add --plan <file>$/);
});

const CONFIG = 'playwright.config.js';
const ownedCase = (title) => ({ test: 'tests/e2e/specs/a.functional.spec.js', case: title });
const lanePlan = { jobs: [{ suite: 'functional', name: 'functional-job-1', lanes: [
  { name: 'functional-1', invocations: [{ config: CONFIG, project: 'functional', cases: [ownedCase('FTC-A-001 one'), ownedCase('FTC-A-002 two')] }] },
  { name: 'functional-2', invocations: [{ config: CONFIG, project: 'functional', cases: [ownedCase('FTC-A-003 three')] }] },
] }] };
const ran = (...titles) => [{ config: CONFIG, project: 'functional', wallSeconds: 1, tests: titles.map((title) => ({ file: 'a.functional.spec.js', title, seconds: 1, status: 'passed' })) }];
const unit = (title) => `functional:${CONFIG}|functional|tests/e2e/specs/a.functional.spec.js|${title}`;

// One invocation's Playwright blob report, as validate-functional-shards.cjs --run-shard writes it.
const blobReport = (...titles) => zip({ 'report.jsonl': [
  { method: 'onConfigure', params: { config: { configFile: `C:\\repo\\${CONFIG}` } } },
  { method: 'onProject', params: { project: { name: 'functional', suites: [{ title: 'a.functional.spec.js', entries: titles.map((title, index) => ({ testId: `t${index}`, title })) }] } } },
  ...titles.map((title, index) => ({ method: 'onTestEnd', params: { test: { testId: `t${index}` }, result: { duration: 1000, status: 'passed' } } })),
  { method: 'onEnd', params: { result: { startTime: 1000, duration: 5000 } } },
].map((event) => JSON.stringify(event)).join('\n') });

// The command the local runner starts (run-functional-e2e-local.ps1), run as its own process.
function localVerify(laneBlobs, lanes) {
  const root = directory();
  const plan = path.join(root, 'ci-plan.json');
  fs.writeFileSync(plan, JSON.stringify(lanePlan));
  for (const [lane, titles] of Object.entries(laneBlobs)) {
    fs.mkdirSync(path.join(root, 'blobs', lane), { recursive: true });
    fs.writeFileSync(path.join(root, 'blobs', lane, 'wave-1.zip'), blobReport(...titles));
  }
  return spawnSync(process.execPath, [path.join(__dirname, '..', '..', 'scripts', 'ci', 'plan-ci.cjs'), 'local-verify',
    '--plan', plan, '--blobs', path.join(root, 'blobs'), ...lanes.flatMap((lane) => ['--lane', lane])], { encoding: 'utf8' });
}

test('local-verify, started as the local runner starts it, proves the lanes ran from their blobs and names a case that did not', () => {
  const lanes = ['functional-1', 'functional-2'];
  const proven = localVerify({ 'functional-1': ['FTC-A-001 one', 'FTC-A-002 two'], 'functional-2': ['FTC-A-003 three'] }, lanes);
  assert.equal(proven.status, 0, proven.stderr);
  assert.equal(proven.stdout, '[ci-plan] every planned case of functional-1, functional-2 ran exactly once\n');
  const missing = localVerify({ 'functional-1': ['FTC-A-001 one'], 'functional-2': ['FTC-A-003 three'] }, lanes);
  assert.equal(missing.status, 1);
  assert.equal(missing.stderr, `[ci-plan] ${unit('FTC-A-002 two')} did not run\n`);
});

test('a local run proves every planned case of the lanes it ran ran exactly once, and names any that did not', () => {
  const lanes = ['functional-1', 'functional-2'];
  assert.deepEqual(verifyLanes(lanePlan, { 'functional-1': ran('FTC-A-001 one', 'FTC-A-002 two'), 'functional-2': ran('FTC-A-003 three') }, { lanes }), []);
  assert.deepEqual(verifyLanes(lanePlan, { 'functional-1': ran('FTC-A-001 one'), 'functional-2': ran('FTC-A-003 three', 'FTC-A-002 two') }, { lanes }), [
    `${unit('FTC-A-002 two')} ran in functional-2 but was planned for functional-1`,
  ]);
  assert.deepEqual(verifyLanes(lanePlan, { 'functional-1': ran('FTC-A-001 one'), 'functional-2': ran('FTC-A-003 three') }, { lanes }), [
    `${unit('FTC-A-002 two')} did not run`,
  ]);
  // A focused run of a given plan proves exactly its named cases.
  assert.deepEqual(verifyLanes(lanePlan, { 'functional-1': ran('FTC-A-002 two') }, { lanes: ['functional-1'], cases: ['FTC-A-002 two'] }), []);
  assert.deepEqual(verifyLanes(lanePlan, { 'functional-1': ran('FTC-A-001 one', 'FTC-A-002 two') }, { lanes: ['functional-1'], cases: ['FTC-A-002 two'] }), [
    `${unit('FTC-A-001 one')} ran but was not planned`,
  ]);
});
