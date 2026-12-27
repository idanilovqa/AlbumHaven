'use strict';

// The waves of pr-gates.yml's test jobs (tests/ci/ci-waves.json): which definition starts in which wave, which are split
// with a copy, and the start jobs. The planner, the model and every validator read it here, so a copy is never named by
// hand in another file.
const fs = require('node:fs');
const path = require('node:path');

const { joinShardResults } = require('./join-shard-results.cjs');

const WAVES_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'ci-waves.json');
const WAVES = JSON.parse(fs.readFileSync(WAVES_PATH, 'utf8'));
// The planner fills wave one first, so an original starts there and its copy in a later wave that has a start job.
for (const [original, { wave, copyWave }] of Object.entries(WAVES.split)) {
  if (wave !== 1 || !WAVES.startJobs[String(copyWave)]) throw new Error(`${WAVES_PATH}: ${original} must start in wave one and its copy in a later wave`);
}
for (const [definition, wave] of Object.entries(WAVES.fixed)) {
  if (wave !== 1 && !WAVES.startJobs[String(wave)]) throw new Error(`${WAVES_PATH}: ${definition}'s wave ${wave} has no start job`);
}

// Every definition with the wave it starts in: the fixed ones, each split original and each copy.
const DEFINITION_WAVES = Object.freeze({
  ...WAVES.fixed,
  ...Object.fromEntries(Object.entries(WAVES.split).flatMap(([original, { wave, copy, copyWave }]) => [[original, wave], [copy, copyWave]])),
});

// A copy's original, or the definition itself.
function originalOf(definition) {
  return Object.entries(WAVES.split).find(([, { copy }]) => copy === definition)?.[0] || definition;
}

// A definition and its copy, if it has one.
function definitionsOf(original) {
  return WAVES.split[original] ? [original, WAVES.split[original].copy] : [original];
}

function copies() {
  return Object.values(WAVES.split).map(({ copy }) => copy);
}

// The start job a wave waits for (none for wave one).
function startJobOf(wave) {
  return WAVES.startJobs[String(wave)] || null;
}

// The review_scope output that holds a split definition's matrix list: <original>_wave<n>_json.
function listOutput(definition) {
  return `${originalOf(definition)}_wave${DEFINITION_WAVES[definition]}_json`;
}

// What the workflow must say for a split definition: its matrix reads its own list, with a placeholder so that an empty
// list still makes a valid (skipped) job, and its condition skips it when the list is empty.
function listCondition(definition) {
  return `needs.review_scope.outputs.${listOutput(definition)} != '[]'`;
}

function matrixLine(definition, key) {
  const output = `needs.review_scope.outputs.${listOutput(definition)}`;
  return `        ${key}: \${{ fromJSON(${output} != '[]' && ${output} || '["none"]') }}`;
}

// A split definition's units as the matrix takes them, when this file or another names them: listed here (units: a
// Python shard's number, an Android unit leg's {leg, title}), or each leg of tests/ci/android-connected-jobs.json
// (unitsFile: {job, title, api}). Null for one whose units a run's input holds (unitsFrom).
function unitsOf(original) {
  const { units, unitsFile } = WAVES.split[original];
  if (units) return units;
  if (!unitsFile) return null;
  return JSON.parse(fs.readFileSync(path.join(__dirname, '..', '..', unitsFile), 'utf8')).jobs
    .map(({ id, title, api }) => ({ job: id, title, api }));
}

// A unit as the lists carry it: a performance or phone shard's name, a Python shard's number, an instrumentation leg's
// {job, title, api}, an Android unit leg's {leg, title}, a functional job's plan entry {name, ...}.
const unitName = (unit) => String(unit && typeof unit === 'object' ? unit.job ?? unit.leg ?? unit.name : unit);

// One split definition in a gate. lists: each definition's units from review_scope; universe: every unit the original
// runs this run; runs: whether the original is expected to run (selected, trusted, not reused). Each unit is in exactly
// one list. A definition with units must succeed; one with none must be skipped, so a skipped, cancelled or missing
// copy with planned units is red. result: the original's joined result.
function splitErrors(original, { lists, universe, results, runs }) {
  const definitions = definitionsOf(original);
  const missing = definitions.filter((definition) => !Array.isArray(lists?.[definition]));
  if (missing.length) return { errors: missing.map((definition) => `waveLists must give ${definition} its list`), result: 'failure' };
  const errors = [];
  const named = definitions.flatMap((definition) => lists[definition].map(unitName));
  const expected = (universe || []).map(unitName);
  for (const unit of new Set([...named, ...expected])) {
    const count = named.filter((own) => own === unit).length;
    if (!expected.includes(unit)) errors.push(`${original}'s lists name ${unit}, which this run does not run`);
    else if (count !== 1) errors.push(`${original}'s lists must hold ${unit} exactly once, not ${count} times`);
  }
  for (const definition of definitions) {
    const want = runs && lists[definition].length ? 'success' : 'skipped';
    if (results?.[definition] !== want) {
      errors.push(`${definition} must be ${want}: its list has ${lists[definition].length} units`);
    }
  }
  const ran = runs && definitions.some((definition) => lists[definition].length);
  return { errors, result: errors.length ? 'failure' : (ran ? 'success' : 'skipped') };
}

// A gate's results with each split original's result joined over its definitions by their lists alone: a definition
// with units counts with its result, one without must be skipped. Used where the gate has no unit universe.
function joinSplitResults(results, lists, originals = Object.keys(WAVES.split)) {
  const joined = { ...results };
  for (const original of originals) {
    const definitions = definitionsOf(original);
    if (definitions.some((definition) => !Array.isArray(lists?.[definition]))) {
      joined[original] = 'failure';
      continue;
    }
    const planned = definitions.filter((definition) => lists[definition].length);
    const unplannedRan = definitions.some((definition) => !lists[definition].length && results?.[definition] !== 'skipped');
    // join-shard-results.cjs: among the planned definitions a mix of success and skipped is a part that did not run.
    joined[original] = unplannedRan ? 'failure'
      : planned.length ? joinShardResults(planned.map((definition) => results?.[definition])) : 'skipped';
  }
  return joined;
}

module.exports = {
  DEFINITION_WAVES, WAVES, copies, definitionsOf, joinSplitResults, listCondition, listOutput, matrixLine, originalOf,
  splitErrors, startJobOf, unitName, unitsOf,
};
