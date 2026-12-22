const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');

// Playwright's JSON and blob reports copy the resolved config, webServer.env included. That is the
// whole environment of the run, and the reports are uploaded from a public repository.

const repoRoot = path.resolve(__dirname, '..', '..');
const configs = fs.readdirSync(repoRoot).filter(name => /^playwright\.(.*\.)?config\.[cm]?js$/.test(name));

/** What each config asks for with both report files requested. `managed`: the runner starts the app. */
function loadConfigs(managed) {
  const script = `
    const environment = { ...process.env };
    const outcome = {};
    for (const name of ${JSON.stringify(configs)}) {
      for (const key of Object.keys(process.env)) delete process.env[key];
      Object.assign(process.env, environment);
      for (const key of Object.keys(require.cache)) if (!key.includes('node_modules')) delete require.cache[key];
      process.argv = [process.execPath, 'playwright-cli', '--list'];
      try {
        const config = require('./' + name);
        const reporters = [].concat(config.reporter || []).map(entry => [].concat(entry)[0]);
        outcome[name] = {
          records: reporters.includes('json') || reporters.includes('blob'),
          environment: [].concat(config.webServer || []).some(server => Boolean(server.env)),
        };
      } catch (error) { outcome[name] = { refused: error.message }; }
    }
    process.stdout.write(JSON.stringify(outcome));`;
  const result = spawnSync(process.execPath, ['-e', script], {
    cwd: repoRoot,
    encoding: 'utf8',
    env: {
      ...process.env,
      ALBUM_HAVEN_PLAYWRIGHT_INVENTORY_DISCOVERY: '1',
      PLAYWRIGHT_BLOB_OUTPUT_FILE: 'report.zip',
      PLAYWRIGHT_JSON_OUTPUT_FILE: 'report.json',
      PLAYWRIGHT_MANAGED_APP: managed,
      PLAYWRIGHT_MANAGED_SCAN_APP: managed,
    },
    windowsHide: true,
  });
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout);
}

test('no Playwright config writes a report that would copy the web server environment', () => {
  const managed = loadConfigs('1');
  const direct = loadConfigs('');
  for (const outcome of [managed, direct]) {
    assert.deepEqual(Object.entries(outcome)
      .filter(([, { records, environment }]) => records && environment).map(([name]) => name), []);
  }
  // A config that fails to load proves nothing, so each must load when the runner starts the app.
  assert.deepEqual(Object.entries(managed).filter(([, { refused }]) => refused), []);
  assert.equal(managed['playwright.config.js'].records, true);
  assert.equal(managed['playwright.scan-performance.config.cjs'].records, true);
  assert.match(direct['playwright.config.js'].refused, /blob report needs the app started/);
  assert.match(direct['playwright.scan-performance.config.cjs'].refused, /JSON report needs the app started/);
});
