const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

// The measurement workflows upload artifacts from a public repository, and the coverage workflow's
// Python job generates Postgres passwords. Every file holding one is written under the runner's
// temp directory, and every uploaded folder is a plain path inside the workspace, so no upload can
// reach one.
const repoRoot = path.resolve(__dirname, '..', '..');
const read = file => fs.readFileSync(path.join(repoRoot, file), 'utf8').replaceAll('\r\n', '\n');
const WORKFLOWS = ['.github/workflows/coverage.yml', '.github/workflows/mutation-testing.yml'];
const RUNNER_TEMP = '"${{ runner.temp }}\\';

test('every artifact path of the measurement workflows is a plain folder inside the workspace', () => {
  for (const file of WORKFLOWS) {
    const paths = [...read(file).matchAll(/^ +path:(.*)$/gm)].map(match => match[1].trim());
    assert.ok(paths.length > 0, file);
    for (const value of paths) assert.match(value, /^[a-z][a-z0-9-]*(?:\/[a-z][a-z0-9-]*)*$/, `${file}: path: ${value}`);
    assert.doesNotMatch(read(file), /github\.workspace|GITHUB_WORKSPACE/, file);
  }
});

test('every file holding a generated Postgres password is written under the runner temp directory', () => {
  const lines = read('.github/workflows/coverage.yml').split('\n');
  // Each directory or file the provisioning steps name is rooted at runner.temp where it is assigned.
  const assigned = lines.filter(line => /^\s*\$(?:combinedPgpass|root|dedicatedRoot|directory) = /.test(line));
  assert.ok(assigned.length >= 5, `${assigned.length}`);
  for (const line of assigned) assert.ok(line.split(' = ')[1].startsWith(RUNNER_TEMP), line.trim());
  const statePaths = lines.filter(line => /-StatePath /.test(line));
  assert.ok(statePaths.length >= 2);
  for (const line of statePaths) assert.ok(line.trim().startsWith(`-StatePath ${RUNNER_TEMP}`), line.trim());
  // The password files themselves are named only relative to those.
  const passwordFiles = lines.filter(line => /\$pwfile = /.test(line));
  assert.ok(passwordFiles.length >= 2);
  for (const line of passwordFiles) assert.match(line, /\$pwfile = Join-Path \$(?:root|dedicatedRoot) 'pwfile'$/);
  const workerFiles = lines.filter(line => /gw\$worker\.json/.test(line));
  assert.ok(workerFiles.length >= 1);
  for (const line of workerFiles) assert.ok(line.includes('"$directory\\gw$worker.json"'), line.trim());
  // Any other quoted literal naming one of these files starts at runner.temp too.
  for (const literal of lines.flatMap(line => line.match(/"[^"]*(?:\.pgpass|state\.json|pytest-workers)[^"]*"/g) ?? [])) {
    assert.ok(literal.startsWith(RUNNER_TEMP), literal);
  }
  // The bootstrap script keeps its own pgpass file under the runner temp directory, which the workflow leaves as it is.
  assert.doesNotMatch(lines.join('\n'), /-RunnerTemp\b/);
  const bootstrap = read('scripts/ci/bootstrap-windows-postgres.ps1').split('\n').filter(line => /^\s*\$\w+ = .*\.pgpass"/.test(line));
  assert.ok(bootstrap.length >= 1);
  for (const line of bootstrap) assert.match(line, /= Join-Path \$RunnerTemp "/, line.trim());
});

test('the mutation workflow provisions no database and so holds no password file', () => {
  assert.doesNotMatch(read('.github/workflows/mutation-testing.yml'), /pgpass|pwfile|initdb|bootstrap-windows-postgres|PGPASS/i);
});
