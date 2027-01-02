// Run-only, never merged: the new notification tests, run on the code before the change, must fail there.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { spawnSync } = require('node:child_process');

const NEW = ['an error that arrives while no spot is free is seen', 'an error with no free spot shows at once',
  'a warning that waits for room neither shows nor holds back', 'an error goes right under the buttons'];

test('the new notification tests are red on the code before the change', () => {
  const own = path.join(__dirname, '../runtime/notification-ui-helpers.test.js');
  const copy = path.join(__dirname, '../runtime/notification-before-copy.test.js');
  const source = fs.readFileSync(own, 'utf8').replace("fs.readFileSync(helperPath, 'utf8')",
    "fs.readFileSync(path.join(__dirname, '../red-proof/notification-ui-helpers.before.js'), 'utf8')");
  assert.match(source, /red-proof/);
  fs.writeFileSync(copy, source);
  try {
    const env = { ...process.env };
    delete env.NODE_TEST_CONTEXT;
    for (const name of NEW) {
      const run = spawnSync(process.execPath, ['--test', '--test-reporter=tap', `--test-name-pattern=${name}`, copy], { encoding: 'utf8', env });
      const failed = [...run.stdout.matchAll(/^\s*not ok \d+ - (.*)$/gmu)].map((match) => match[1]);
      console.log(`[red-proof] ${name}: exit ${run.status}; ${(run.stdout.match(/^\s*error: .*$/mu) || [''])[0].trim()}`);
      assert.ok(failed.some((title) => title.startsWith(name)), `${name} must fail before the change:\n${run.stdout.slice(0, 1500)}`);
    }
  } finally {
    fs.rmSync(copy, { force: true });
  }
});
