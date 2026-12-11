// Replays the recorded historical UI regressions (P9-COMPSDK-004): for each entry in
// regressions.json it re-introduces the regression into the working tree, runs that entry's test in
// specs/historical-regressions.spec.js, and restores the file. The run passes only when every test
// passes on the fixed code and fails on its regression with the entry's `failure` message, so a crash
// or an unrelated failure never counts as a catch. A target file must be unmodified, so an interrupted
// replay is undone with `git checkout -- <file>`.
//
//   npm run test:component:sdk:replay [-- HR-02 HR-04]

const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const repoRoot = path.join(__dirname, '..', '..');
const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, 'regressions.json'), 'utf8'));

function runTests(ids) {
  // Playwright matches the grep against the file name and title, so it is not anchored.
  const grep = `\\b(${ids.join('|')}) `;
  const cli = require.resolve('@playwright/test/cli');
  const result = spawnSync(process.execPath, [cli, 'test', '--config=playwright.component-sdk.config.js', 'historical-regressions', '--grep', grep, '--reporter=dot'], {
    cwd: repoRoot, encoding: 'utf8', env: { ...process.env, FORCE_COLOR: '0' },
  });
  return { passed: result.status === 0, output: `${result.stdout}${result.stderr}` };
}

// The regression's text, in the file's own line endings. Every edit must match exactly once, so a
// regression whose code has since moved fails loudly instead of replaying nothing.
function regress(entry) {
  const file = path.join(repoRoot, entry.file);
  if (execFileSync('git', ['status', '--porcelain', '--', entry.file], { cwd: repoRoot, encoding: 'utf8' }).trim()) {
    throw new Error(`${entry.id}: ${entry.file} has uncommitted changes; commit or set them aside before a replay.`);
  }
  const original = fs.readFileSync(file);
  const text = original.toString('utf8');
  const eol = text.includes('\r\n') ? '\r\n' : '\n';
  const regressed = entry.edits.reduce((current, { find, replace }) => {
    const needle = find.split('\n').join(eol);
    const count = current.split(needle).length - 1;
    if (count !== 1) throw new Error(`${entry.id}: expected one match in ${entry.file}, found ${count}. Re-record the regression.`);
    return current.replace(needle, () => replace.split('\n').join(eol));
  }, text);
  fs.writeFileSync(file, regressed);
  return () => fs.writeFileSync(file, original);
}

const wanted = process.argv.slice(2);
const entries = wanted.length ? catalog.filter((entry) => wanted.includes(entry.id)) : catalog;
if (!entries.length) throw new Error(`No recorded regression matches ${wanted.join(', ')}.`);

const fixed = runTests(entries.map((entry) => entry.id));
if (!fixed.passed) {
  console.error(fixed.output);
  console.error('The historical-regression tests must pass on the fixed code before a replay means anything.');
  process.exit(1);
}

const rows = [];
for (const entry of entries) {
  const restore = regress(entry);
  let regressed;
  try {
    regressed = runTests([entry.id]);
  } finally {
    restore();
  }
  const caught = !regressed.passed && regressed.output.includes(entry.failure);
  rows.push({ id: entry.id, category: entry.category, fix: entry.fix, caught });
  if (!caught) console.error(`${entry.id} did not fail on "${entry.failure}" with its regression in place:\n${regressed.output}`);
}

console.log('| Regression | Category | Fix | Passes on fix | Fails on regression |');
console.log('| --- | --- | --- | --- | --- |');
for (const row of rows) console.log(`| ${row.id} | ${row.category} | ${row.fix} | yes | ${row.caught ? 'yes' : 'NO'} |`);
process.exit(rows.every((row) => row.caught) ? 0 : 1);
