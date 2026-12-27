'use strict';

// Which programs used the processor during a performance attempt, for a red or slow one: a disturbed machine leaves no
// other trace. One reading before the attempt's process starts and one after it has ended (scripts/ci/processor_totals.py),
// so nothing runs while a clock runs. The attempt's own app and browser have ended by then and are not in the list;
// neither is any other program that started or ended in between: "elsewhereMs" holds the time of all of them.
// Only on a GitHub runner: anywhere else the programs are somebody's own. It judges nothing.
const childProcess = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const KEPT_PROGRAMS = 15;
const IDLE = '0';

// Trial only: every second attempt goes without a reading, so the two kinds can be compared on one machine.
let reads = null;
function trialTurn(env) {
  if (reads === null) {
    const file = path.join(env.RUNNER_TEMP || os.tmpdir(), 'processor-use-turn');
    const turn = fs.existsSync(file) ? Number(fs.readFileSync(file, 'utf8')) + 1 : 1;
    fs.writeFileSync(file, String(turn));
    reads = turn % 2 === 1;
    console.log(`[trial] processor-use attempt=${turn} on=${Number(reads)}`);
  }
  return reads;
}

// { at, totals }, or null where no reading is taken; a failed reading never fails an attempt.
function readProcessorTotals({ env = process.env, platform = process.platform, run = childProcess.spawnSync } = {}) {
  if (env.GITHUB_ACTIONS !== 'true' || platform !== 'win32') return null;
  if (env === process.env && !trialTurn(env)) return null;
  const result = run(env.PLAYWRIGHT_PYTHON || 'python', ['-I', '-S', path.join(__dirname, 'processor_totals.py')], {
    encoding: 'utf8', timeout: 10000, windowsHide: true,
  });
  try {
    return { at: Date.now(), totals: JSON.parse(result.stdout) };
  } catch (_error) {
    return null;
  }
}

function processorUse(before, after, processors = os.cpus().length) {
  if (!before || !after) return null;
  const machineMs = (after.at - before.at) * processors;
  const byProgram = new Map();
  let named = 0;
  for (const [id, total] of Object.entries(after.totals)) {
    const used = total - before.totals[id];
    if (id === IDLE || !(used > 0)) continue;
    const name = id.slice(id.indexOf(' ') + 1);
    byProgram.set(name, (byProgram.get(name) || 0) + used);
    named += used;
  }
  const busyMs = Math.max(0, machineMs - (after.totals[IDLE] - before.totals[IDLE]));
  return {
    wallMs: after.at - before.at,
    processors,
    busyMs,
    elsewhereMs: Math.max(0, busyMs - named),
    programs: [...byProgram].sort((a, b) => b[1] - a[1]).slice(0, KEPT_PROGRAMS),
  };
}

// An attempt somebody will ask about: a red one, or one with a time above its target.
const isRedOrSlow = (status, results) => process.env.GITHUB_ACTIONS === 'true' || status !== 0
  || results.some((row) => row.units === 'ms' && (row.passed === false || row.actual > row.targetMaximum));

// Writes the record beside the attempt's other artifacts and prints one line of it.
function reportProcessorUse(use, { status, results, artifactDir, attemptNumber, log = console.log }) {
  if (!use || !isRedOrSlow(status, results)) return;
  if (artifactDir) fs.writeFileSync(path.join(artifactDir, 'processor-use.json'), `${JSON.stringify(use)}\n`);
  log(`[processor-use] attempt ${attemptNumber}: ${use.programs.map(([name, ms]) => `${name} ${ms} ms`).join(', ')}; `
    + `the attempt itself and what started or ended with it ${use.elsewhereMs} ms; ${use.processors} processors for ${use.wallMs} ms`);
}

module.exports = { processorUse, readProcessorTotals, reportProcessorUse };
