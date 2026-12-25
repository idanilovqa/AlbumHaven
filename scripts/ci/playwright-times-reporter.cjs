'use strict';

// The browser suites' times for the CI planner (scripts/ci/plan-browser-suites.cjs). With CI_TIMES_PARTS_DIR set, a
// suite's Playwright config adds this reporter (withTimesReporter), which writes <suite>.json there: each spec
// file's summed test time, retries included, and whether every test in it passed (a flaky file gives no sample).
// A suite a job runs in more than one pass (the component wall-clock specs run alone) adds each pass's files to its part.
// The job's last step combines its parts into the one report the store merges and the gate verifies:
//   node scripts/ci/playwright-times-reporter.cjs finish --parts <dir> --job <id> --started-at <iso> --out <file> [--partial]
// --partial marks a focused (--grep) run: the gate accepts its files left out, and the store takes no sample from it.
// The job's setup is its time less its suites' tests spread over the group's workers.

const fs = require('node:fs');
const path = require('node:path');

const REPO_ROOT = path.join(__dirname, '..', '..');

class PlaywrightTimesReporter {
  constructor({ suite } = {}) {
    if (!suite) throw new Error('the times reporter needs its suite');
    this.suite = suite;
    this.files = new Map();
  }

  // Called once per attempt; a test's last call carries its final outcome.
  onTestEnd(test, result) {
    const file = path.relative(REPO_ROOT, test.location.file).replaceAll('\\', '/');
    const entry = this.files.get(file) || { milliseconds: 0, tests: new Map() };
    entry.milliseconds += result.duration;
    entry.tests.set(test.id, test.outcome());
    this.files.set(file, entry);
  }

  onEnd() {
    const directory = process.env.CI_TIMES_PARTS_DIR;
    const files = Object.fromEntries([...this.files].sort(([left], [right]) => left.localeCompare(right)).map(([file, entry]) => [file, {
      seconds: Math.round(entry.milliseconds / 100) / 10,
      passed: [...entry.tests.values()].every((outcome) => outcome === 'expected' || outcome === 'skipped'),
    }]));
    fs.mkdirSync(directory, { recursive: true });
    const part = path.join(directory, `${this.suite}.json`);
    const earlier = fs.existsSync(part) ? JSON.parse(fs.readFileSync(part, 'utf8')).files : {};
    fs.writeFileSync(part, `${JSON.stringify({ suite: this.suite, files: { ...earlier, ...files } })}\n`, 'utf8');
  }

  printsToStdio() {
    return false;
  }
}

// A config's reporters, with this one added when CI asks for the times.
function withTimesReporter(reporters, suite, env = process.env) {
  return env.CI_TIMES_PARTS_DIR ? [...reporters, [__filename, { suite }]] : reporters;
}

// The job's report from its suites' parts.
function finishReport({ parts, job, seconds, run, attempt, partial = false, cpu = null }) {
  const { BROWSER_CONSTRAINTS, lanesSeconds } = require('./plan-browser-suites.cjs');
  const group = job.slice(0, job.indexOf(':'));
  const workers = BROWSER_CONSTRAINTS[group]?.workers;
  if (!workers) throw new Error(`unknown browser job ${job}`);
  const units = [];
  let tests = 0;
  for (const part of parts) {
    const entries = Object.entries(part.files);
    for (const [file, { seconds: own, passed }] of entries) units.push({ unit: `${part.suite}:${file}`, seconds: own, passed });
    tests += lanesSeconds(entries.map(([, entry]) => entry.seconds), workers);
  }
  return {
    run: String(run ?? ''), attempt: String(attempt ?? ''), job, imageCase: 'usual', seconds: Math.round(seconds), units,
    setups: { [`${group}:job`]: Math.max(0, Math.round(seconds - tests)) },
    ...(partial ? { partial: true } : {}),
    ...(cpu ? { cpu } : {}),
  };
}

function argument(args, name) {
  const at = args.indexOf(name);
  return at >= 0 ? args[at + 1] : undefined;
}

function main(args = process.argv.slice(2), { env = process.env, now = Date.now() } = {}) {
  const [command, ...rest] = args;
  if (command !== 'finish') throw new Error('Usage: playwright-times-reporter.cjs finish --parts <dir> --job <id> --started-at <iso> --out <file> [--partial]');
  const directory = argument(rest, '--parts');
  const parts = fs.existsSync(directory) ? fs.readdirSync(directory).filter((name) => name.endsWith('.json')).sort()
    .map((name) => JSON.parse(fs.readFileSync(path.join(directory, name), 'utf8').replace(/^\uFEFF/, ''))) : [];
  const started = Date.parse(argument(rest, '--started-at'));
  if (!Number.isFinite(started)) throw new Error('--started-at needs the job\'s start time');
  const report = finishReport({
    parts, job: argument(rest, '--job'), seconds: (now - started) / 1000, run: env.GITHUB_RUN_ID, attempt: env.GITHUB_RUN_ATTEMPT,
    partial: rest.includes('--partial'), cpu: require('./cpu-sample.cjs').cpuModel(),
  });
  const out = argument(rest, '--out');
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, `${JSON.stringify(report)}\n`, 'utf8');
  return 0;
}

if (require.main === module) process.exitCode = main();

module.exports = PlaywrightTimesReporter;
module.exports.finishReport = finishReport;
module.exports.main = main;
module.exports.withTimesReporter = withTimesReporter;
