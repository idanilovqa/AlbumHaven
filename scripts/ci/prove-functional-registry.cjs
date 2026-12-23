'use strict';

// Proves that the functional case registry (tests/ci/functional-shards.json `cases`) holds exactly the cases a
// contract with checked-in shards held, each with the same constraints: its own fields (area, related areas,
// suite, app environment, runner-exclusive), its test-data matrix row (setup scope, state mode, wave, setup
// group, fixtures, scenarios, writable data), and the invocation it belongs to as the shard runner forms it
// (wave, baseline mode, app process order, image variant, fixture scenario), with its isolated or setup-group
// neighbours in the same order. Placement (which shard, which job) is the one thing it leaves out.
//   node scripts/ci/prove-functional-registry.cjs --before <contract with shards> --after <contract with cases>
//   node scripts/ci/prove-functional-registry.cjs --before-ref <git ref with shards> [--after <contract with cases>]
// The checked-in contract no longer holds shards, so the "before" is read from a commit that did (its
// tests/ci/functional-shards.json); --after defaults to the checked-in registry.
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const { functionalInvocationGroups } = require('./validate-functional-shards.cjs');

const MATRIX_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'test-data-matrix.json');
const CONTRACT_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'functional-shards.json');
const CASE_FIELDS = ['config', 'project', 'test', 'case', 'area', 'relatedAreas', 'suite', 'appEnvironment', 'runnerExclusive'];

function caseKey(ownedCase) {
  return [ownedCase.config, ownedCase.project, String(ownedCase.test).replaceAll('\\', '/'), ownedCase.case].join(' | ');
}

// Every case of a contract, from its shards (before) or its registry (after), in the contract's order.
function contractCases(contract) {
  if (Array.isArray(contract.cases)) return contract.cases.map((ownedCase) => ({ ...ownedCase }));
  return (contract.shards || []).flatMap((shard) => shard.invocations.flatMap((invocation) => (
    invocation.cases.map((ownedCase) => ({ ...ownedCase, config: invocation.config, project: invocation.project }))
  )));
}

// Each case's constraints, keyed by case. A shared read-only invocation is one per lane, so its members are
// not neighbours; an isolated or setup-group invocation lists its members in run order.
function caseConstraints(cases, matrixRows, isolatedCases) {
  const matrix = new Map(matrixRows.map((row) => [caseKey(row), row]));
  const constraints = new Map();
  for (const group of functionalInvocationGroups(cases, matrixRows, isolatedCases)) {
    const { invocation } = group;
    const shared = invocation.baselineMode === 'shared-setup';
    for (const ownedCase of invocation.cases) {
      constraints.set(caseKey(ownedCase), JSON.stringify({
        fields: Object.fromEntries(CASE_FIELDS.filter((field) => ownedCase[field] !== undefined).map((field) => [field, ownedCase[field]])),
        matrix: matrix.get(caseKey(ownedCase)) || null,
        invocation: {
          wave: group.wave,
          baselineMode: invocation.baselineMode,
          appProcessOrder: invocation.appProcessOrder,
          imageVariant: invocation.imageVariant,
          fixtureScenario: invocation.fixtureScenario || null,
          appEnvironment: invocation.appEnvironment || null,
          neighbours: shared ? null : invocation.cases.map(caseKey),
        },
      }));
    }
  }
  return constraints;
}

function proveRegistry(before, after, matrixRows, isolatedCases) {
  const old = caseConstraints(contractCases(before), matrixRows, isolatedCases);
  const now = caseConstraints(contractCases(after), matrixRows, isolatedCases);
  const errors = [];
  for (const key of old.keys()) if (!now.has(key)) errors.push(`missing from the registry: ${key}`);
  for (const key of now.keys()) if (!old.has(key)) errors.push(`new in the registry: ${key}`);
  for (const [key, value] of old) {
    if (now.has(key) && now.get(key) !== value) errors.push(`constraints changed: ${key}\n  before ${value}\n  after  ${now.get(key)}`);
  }
  const groups = new Set([...now.values()].map((value) => JSON.parse(value).invocation.neighbours).filter(Boolean)
    .map((neighbours) => neighbours.join('\n')));
  return { cases: old.size, isolatedInvocations: groups.size, errors };
}

function argument(args, name) {
  const at = args.indexOf(name);
  return at >= 0 ? args[at + 1] : undefined;
}

function gitContract(ref) {
  return execFileSync('git', ['show', `${ref}:tests/ci/functional-shards.json`], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
}

function main(args = process.argv.slice(2), { write = (text) => process.stdout.write(text), gitShow = gitContract } = {}) {
  const read = (file) => JSON.parse(fs.readFileSync(file, 'utf8'));
  const ref = argument(args, '--before-ref');
  if (Boolean(ref) === Boolean(argument(args, '--before'))) throw new Error('name the contract with shards: --before <file> or --before-ref <git ref>');
  const before = ref ? JSON.parse(gitShow(ref)) : read(argument(args, '--before'));
  if (!(before.shards || []).length) throw new Error(`${ref || argument(args, '--before')} holds no shards to prove the registry against`);
  const result = proveRegistry(before, read(argument(args, '--after') || CONTRACT_PATH), read(MATRIX_PATH));
  for (const error of result.errors) write(`[functional-registry] ${error}\n`);
  write(`[functional-registry] ${result.cases} cases, ${result.isolatedInvocations} isolated or setup-group invocations, `
    + `${result.errors.length ? `${result.errors.length} differences` : 'every case and its constraints unchanged'}\n`);
  return result.errors.length ? 1 : 0;
}

if (require.main === module) process.exitCode = main();

module.exports = { caseConstraints, contractCases, main, proveRegistry };
