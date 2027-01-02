'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { record } = require('../../.github/actions/process-start-record/record.cjs');

const ROOT = path.resolve(__dirname, '..', '..');

test('a PowerShell 7 that cannot start is told from the programs that can, with counts and codes only', () => {
  const spawn = (file, args) => {
    if (file === 'pwsh.exe') return { status: 0xC0000142, stdout: 'not for the record' };
    if (file === 'tasklist.exe') return { status: 0, stdout: '"postgres.exe","1"\r\n"postgres.exe","2"\r\n"secret.exe","3"\r\n' };
    return { status: 0, stdout: args.at(-1).includes('FreeVirtualMemory') ? '2097152\r\n' : '' };
  };
  const taken = record({ spawn });
  assert.equal(taken.starts.pwsh.exit, '0xC0000142');
  assert.equal(taken.starts.cmd.exit, '0x0');
  assert.equal(taken.starts.powershell.exit, '0x0');
  assert.deepEqual([taken.processes, taken.postgresProcesses, taken.freeCommitMb], [3, 2, 2048]);
  assert.ok(taken.freeMemoryMb > 0);
  assert.doesNotMatch(JSON.stringify(taken), /secret|not for the record/u);
});

test('when nothing starts the record still says so', () => {
  const taken = record({ spawn: (file) => (file === 'cmd.exe' ? { status: null, error: { code: 'ETIMEDOUT' } } : { status: -1073741502 }) });
  assert.equal(taken.starts.cmd.exit, 'ETIMEDOUT');
  assert.equal(taken.starts.powershell.exit, '0xC0000142');
  assert.deepEqual([taken.processes, taken.postgresProcesses, taken.freeCommitMb], [null, null, null]);
});

test('the Python jobs take the record after a failure only, by the runner\'s own Node, and keep their result', () => {
  const workflow = fs.readFileSync(path.join(ROOT, '.github/workflows/pr-gates.yml'), 'utf8').replace(/\r\n/g, '\n');
  const step = workflow.split(/\n(?= {6}- name: )/u).find((text) => text.includes('actions/process-start-record'));
  assert.match(step, /\n {8}if: \$\{\{ failure\(\) \}\}\n {8}continue-on-error: true\n/u);
  const action = fs.readFileSync(path.join(ROOT, '.github/actions/process-start-record/action.yml'), 'utf8');
  assert.match(action, /using: node24\r?\n {2}main: record\.cjs/u);
});
