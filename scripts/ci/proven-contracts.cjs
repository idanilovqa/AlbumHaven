'use strict';

// The Python contract tests of the bounded-interactions gate that one named PR Gates run has already proven on the same
// commit. They count operations, not time, so a second run of the same code tells nothing new. A test, with all its
// parameter sets, is proven only when all of this holds; anything missing, unreadable or unclear means it runs:
//   - the run tested exactly this commit and tree (proven-cases.cjs openRun);
//   - every collected parameter set of it has exactly one result, a pass, in attempt 1 of a Python job that succeeded in
//     every attempt;
//   - the same job recorded its measurement: the gate's own check (bounded-interaction-evidence.cjs) accepts it for
//     every registry entry the test is named for, and a test named for none recorded one too;
//   - it checks no time: no entry of it has a budget in ms, and its source reads no clock (python_clock_reads.py);
//   - the job's version manifest names the PostgreSQL major version and runner image of the job that takes it over
//     (sameMachine, on that job's own manifest).

const { evidenceLines, fileOf, isPython, junitTestcases, measurementErrors, pytestIdentity, testSelections } = require('./bounded-interaction-evidence.cjs');
const { jobRefusal, openRun } = require('./proven-cases.cjs');

const REGISTRY = 'tests/ci/bounded-interactions.json';
const PYTHON_JOB = /^Python Tests: (\d+)\/\d+$/;
const functionOf = (node) => node.split('[', 1)[0];

// The machine a version manifest (write-foundation-version-manifest.cjs) describes, or null when it leaves it open.
function machineOf(manifest) {
  const postgres = Math.floor(Number(manifest?.postgresServerVersionNumber) / 10000);
  return postgres > 0 && manifest.runnerImage ? { postgres, image: manifest.runnerImage } : null;
}

// Every test pytest collected, by its function. The list says how many it holds, so a cut one is refused.
function collectedTests(text) {
  const nodes = text.split(/\r?\n/).filter((line) => /^tests\/py\/[^\s:]+\.py::/.test(line));
  const count = /^(\d+) tests collected\b/m.exec(text);
  if (!count || Number(count[1]) !== nodes.length) throw new Error('its list of collected tests is incomplete');
  const functions = new Map();
  for (const node of nodes) functions.set(functionOf(node), [...(functions.get(functionOf(node)) || []), node]);
  return functions;
}

// One Python job: its results, measurements and machine, or why it proves nothing.
function readJob(name, executions, archive) {
  const refusal = jobRefusal(executions);
  if (refusal) return { name, refusal: `${name} ${refusal}` };
  try {
    const files = archive(`foundation-versions-python-windows-${PYTHON_JOB.exec(name)[1]}-1`);
    const text = (file) => files.get(file).toString('utf8');
    const results = new Map();
    for (const result of junitTestcases(text('pytest-results.xml'))) {
      const key = `${result.classname}::${result.name}`;
      results.set(key, [...(results.get(key) || []), result]);
    }
    const machine = machineOf(JSON.parse(text('foundation-version-manifest-python-windows.json')));
    if (!machine) return { name, refusal: `the version manifest of ${name} names no runner image or PostgreSQL version` };
    return { name, results, machine, lines: evidenceLines(text('bounded-interactions-evidence.jsonl')) };
  } catch (error) {
    return { name, refusal: `the results of ${name} cannot be used: ${error.message}` };
  }
}

const timed = (entry) => [...Object.keys(entry.budgets || {}), entry.growth?.metric || ''].some((metric) => metric.endsWith('_ms'));

/**
 * What the run proves of the gate's Python contract tests: `tests` [{test, jobs}] with their `evidence` lines, each
 * naming its job, and `run` [{test, reason}]. `files` holds the tests of each whole file the registry selects, and
 * `versions` the machine of each job, `unusable` why a Python job proves nothing. `tested` is as for proven-cases.cjs, with clockReads(tests): {test: reason|null}.
 */
function collectContracts(api, runId, tested) {
  const proof = { run: [], runId, tests: [], files: {}, evidence: [], versions: {}, unusable: [], error: null };
  try {
    const entries = JSON.parse(tested.readSource(REGISTRY)).interactions.filter((entry) => entry.proof === 'contract');
    const { jobs, archive } = openRun(api, runId, tested);
    const functions = collectedTests(archive('foundation-versions-python-windows-1-1').get('pytest-collection.txt')?.toString('utf8') || '');
    const names = [...new Set(jobs.map((job) => job.name).filter((name) => PYTHON_JOB.test(name)))];
    const read = names.map((name) => readJob(name, jobs.filter((job) => job.name === name), archive));
    const usable = read.filter((job) => !job.refusal);
    proof.unusable = read.flatMap((job) => job.refusal || []);

    const selections = [...new Set(entries.flatMap((entry) => testSelections(entry.command)).filter(isPython))];
    for (const file of selections.filter((selection) => !selection.includes('::'))) {
      proof.files[file] = [...functions.keys()].filter((name) => fileOf(name) === file);
    }
    const wanted = [...new Set(selections.flatMap((selection) => proof.files[selection] || [selection]))].sort();
    const clocks = tested.clockReads(wanted);

    const prove = (test) => {
      const { classname, name } = pytestIdentity(test);
      const nodes = functions.get(test) || [];
      if (!nodes.length) return { reason: 'it was not collected' };
      if ([...functions.keys()].some((other) => other !== test && pytestIdentity(other).name === name)) return { reason: 'another test shares its name' };
      const own = entries.filter((entry) => testSelections(entry.command).some((selection) => selection === test || selection === fileOf(test)));
      if (own.some(timed)) return { reason: 'it is named for a budget of a time' };
      if (clocks[test] !== null) return { reason: clocks[test] || 'its source was not read' };
      const ranIn = new Set();
      for (const node of nodes) {
        const key = `${classname}::${name}${node.slice(test.length)}`;
        const results = usable.flatMap((job) => (job.results.get(key) || []).map((result) => ({ job, result })));
        if (!results.length) return { reason: 'it has no result in a Python job that proves one' };
        if (results.length > 1) return { reason: `it has ${results.length} results` };
        if (!results[0].result.passed) return { reason: 'it did not pass' };
        ranIn.add(results[0].job);
      }
      const lines = [...ranIn].flatMap((job) => job.lines.filter((line) => line.test === name).map((line) => ({ ...line, job: job.name })));
      if (!lines.length) return { reason: 'its job recorded no measurement of it' };
      const errors = measurementErrors(own.filter((entry) => entry.testIdentity === name), lines);
      return errors.length ? { reason: errors[0] } : { jobs: [...ranIn].map((job) => job.name), lines };
    };
    for (const test of wanted) {
      const { reason, jobs: ranIn, lines } = prove(test);
      if (reason) {
        proof.run.push({ test, reason });
      } else {
        proof.tests.push({ test, jobs: ranIn });
        proof.evidence.push(...lines);
      }
    }
    proof.versions = Object.fromEntries(usable.map((job) => [job.name, job.machine]));
  } catch (error) {
    return { ...proof, tests: [], evidence: [], files: {}, run: [], error: `run ${runId} proves nothing: ${error.message}` };
  }
  return proof;
}

/** The proof cut to the tests whose jobs ran on the machine this version manifest describes. */
function sameMachine(proof, manifest) {
  const here = machineOf(manifest);
  const shown = (machine) => (machine ? `PostgreSQL ${machine.postgres} on ${machine.image}` : 'an unknown machine');
  const kept = { ...proof, tests: [], run: [...proof.run] };
  for (const item of proof.tests) {
    const other = item.jobs.find((name) => !here || proof.versions[name]?.postgres !== here.postgres || proof.versions[name]?.image !== here.image);
    if (other) kept.run.push({ test: item.test, reason: `${other} had ${shown(proof.versions[other])}, this job has ${shown(here)}` });
    else kept.tests.push(item);
  }
  const names = new Set(kept.tests.map(({ test }) => pytestIdentity(test).name));
  kept.evidence = proof.evidence.filter((line) => names.has(line.test));
  return kept;
}

module.exports = { PYTHON_JOB, collectContracts, sameMachine };
