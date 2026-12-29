const test = require('node:test');
const assert = require('node:assert/strict');
const { spawn, spawnSync } = require('node:child_process');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { _private } = require('../../scripts/run-playwright.cjs');
const TEST_RESULT_NONCE = 'unit-test-result-nonce';
const PASS_FINAL_RESULT = `[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}`;
const RUNNER_ENTRYPOINT = path.resolve(__dirname, '..', '..', 'scripts', 'run-playwright.cjs');
const BROWSERLESS_RUNNER_SELF_PROBE_CHILD_BUDGET_MS = 20_000;
const TEST_PROCESS_CREATION_IDENTITY = 'test-process-creation-identity';
const runPlaywrightProcessWithGeneratedNonce = _private.runPlaywrightProcess;
_private.runPlaywrightProcess = (passthroughArgv, childEnv, runTimeoutMs, options = {}) => (
  runPlaywrightProcessWithGeneratedNonce(passthroughArgv, childEnv, runTimeoutMs, {
    ...options,
    resultNonce: TEST_RESULT_NONCE,
    processObject: options.processObject || { exitCode: null },
  })
);

function createFakeChildProcess(pid = 4242, { autoCloseOnExit = true } = {}) {
  const child = new EventEmitter();
  const emit = child.emit.bind(child);
  child.emit = (eventName, ...args) => {
    const emitted = emit(eventName, ...args);
    if (eventName === 'exit' && autoCloseOnExit) {
      emit('close', ...args);
    }
    return emitted;
  };
  child.pid = pid;
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.kill = () => {};
  return child;
}

function createTimerHarness() {
  const timers = [];
  return {
    timers,
    setTimeoutFn(fn, delay) {
      const handle = {
        fn,
        delay,
        cleared: false,
      };
      timers.push(handle);
      return handle;
    },
    clearTimeoutFn(handle) {
      if (handle) {
        handle.cleared = true;
      }
    },
  };
}

function parseFinalResultPayloads(output) {
  return String(output || '')
    .split(/\r?\n/)
    .filter((line) => line.startsWith('[album-haven-playwright-result] '))
    .map((line) => JSON.parse(line.slice(line.indexOf('{'))));
}

async function runBrowserlessRunnerEntrypointProbe({
  outcome,
  noTests = false,
  listOnly = false,
  specSource = '',
  env = {},
}) {
  const repoRoot = path.resolve(__dirname, '..', '..');
  const tempRoot = fs.mkdtempSync(path.join(repoRoot, 'tests', '.runner-entrypoint-probe-'));
  const configPath = path.join(tempRoot, 'playwright.config.cjs');
  const specPath = path.join(tempRoot, 'probe.spec.cjs');
  const outputPath = path.join(tempRoot, 'playwright-output');
  const reporterPath = path.join(repoRoot, 'scripts', 'playwright-final-result-reporter.cjs');
  const playwrightTestPath = path.join(repoRoot, 'node_modules', '@playwright', 'test');
  fs.writeFileSync(specPath, specSource || `
    const { test, expect } = require(${JSON.stringify(playwrightTestPath)});
    test('browserless process-boundary probe', () => {
      expect('actual').toBe(${JSON.stringify(outcome)});
    });
  `, 'utf8');
  fs.writeFileSync(configPath, `
    module.exports = {
      testDir: ${JSON.stringify(tempRoot)},
      testMatch: ${JSON.stringify(noTests ? 'missing.spec.cjs' : 'probe.spec.cjs')},
      outputDir: ${JSON.stringify(outputPath)},
      workers: 1,
      retries: 0,
      reporter: [['list'], [${JSON.stringify(reporterPath)}]],
      // The probe sits inside this checkout: on a GitHub pull request the default diff capture
      // would shallow-fetch the base commit into it (tests/js/playwright-git-capture.test.js).
      captureGitInfo: { diff: false },
    };
  `, 'utf8');
  try {
    const child = spawn(process.execPath, [
      RUNNER_ENTRYPOINT,
      'test',
      '--config',
      configPath,
      ...(listOnly ? ['--list'] : []),
      `--run-timeout-ms=${BROWSERLESS_RUNNER_SELF_PROBE_CHILD_BUDGET_MS}`,
    ], {
      cwd: repoRoot,
      env: { ...process.env, ...env },
      stdio: ['ignore', 'pipe', 'pipe'],
      timeout: 30000,
      windowsHide: true,
    });
    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    let stdout = '';
    let stderr = '';
    let processError = null;
    child.stdout.on('data', (chunk) => {
      stdout += chunk;
    });
    child.stderr.on('data', (chunk) => {
      stderr += chunk;
    });
    child.on('error', (error) => {
      processError = error;
    });
    return await new Promise((resolve) => {
      child.once('close', (status, signal) => {
        resolve({
          pid: child.pid,
          status,
          signal,
          stdout,
          stderr,
          error: processError,
        });
      });
    });
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
}

function runFailureLatchProcessBoundaryProbe({ launcher, mode }) {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-runner-latch-probe-'));
  const probePath = path.join(tempRoot, 'probe.cjs');
  fs.writeFileSync(probePath, `
    const { EventEmitter } = require('node:events');
    const { _private } = require(${JSON.stringify(RUNNER_ENTRYPOINT)});
    const mode = process.argv[2];
    const nonce = 'runner-latch-process-boundary';
    const child = new EventEmitter();
    child.pid = 4242;
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();
    child.kill = () => {};
    let cleanupCalls = 0;
    const options = {
      resultNonce: nonce,
      spawnFn() { return child; },
      stopProcessTreeFn() {},
      reclaimPortFn() { return []; },
      waitForReclaimedProcessesExitedFn: async () => {},
      readProcessTreeIdentitiesFn() { return []; },
      cleanupIsolatedLibraryDatabaseFn() { cleanupCalls += 1; },
      stdout: { write() {} },
    };
    if (mode === 'natural-escape' || mode.startsWith('performance-')) {
      options.setTimeoutFn = () => ({ inactive: true });
      options.clearTimeoutFn = () => {};
    }
    const childEnv = mode.startsWith('performance-')
      ? { PLAYWRIGHT_PERF_VERIFICATION_GROUP_ID: 'latch-probe' }
      : {};
    const runPromise = _private.runPlaywrightProcess(
      ['test', 'tests/e2e/specs/processBoundaryProbe.spec.js'],
      childEnv,
      10000,
      options,
    );
    const failedMarkers = '[album-haven-playwright-result] '
      + JSON.stringify({
        version: 1,
        phase: 'tests-complete',
        nonce,
        status: 'failed',
        total: 1,
        completed: 1,
        failed: 1,
        skipped: 0,
        errors: 0,
      })
      + '\\n[album-haven-playwright-result] '
      + JSON.stringify({
        version: 1,
        phase: 'run-final',
        nonce,
        status: 'failed',
        total: 1,
        completed: 1,
        failed: 1,
        skipped: 0,
        errors: 0,
      })
      + '\\n';
    const runErrorMarker = '[album-haven-playwright-result] '
      + JSON.stringify({
        version: 1,
        phase: 'run-error',
        nonce,
        status: 'failed',
        total: 1,
        completed: 0,
        failed: 0,
        skipped: 0,
        errors: 1,
      })
      + '\\n';
    const performanceFinalMarker = failedMarkers.slice(failedMarkers.indexOf(
      '[album-haven-playwright-result] ',
      '[album-haven-playwright-result] '.length,
    ));
    child.stdout.emit('data', Buffer.from(
      mode === 'natural-escape'
        ? runErrorMarker
        : (mode.startsWith('performance-') ? performanceFinalMarker : failedMarkers),
    ));
    if (mode === 'natural-escape' || mode === 'performance-no-flush') {
      void runPromise;
    } else if (mode === 'performance-delayed-flush') {
      setTimeout(() => {
        child.stdout.emit('data', Buffer.from('[playwright-performance-reporter] flush-complete\\n'));
        process.stderr.write('[probe-performance-flush-delayed]\\n');
      }, 10);
      void runPromise;
    } else {
      setTimeout(() => child.stderr.emit('data', Buffer.from('[WebServer] delayed close log\\n')), 10);
      setTimeout(() => {
        child.emit('exit', 0, null);
        child.emit('close', 0, null);
      }, 20);
      runPromise.then((result) => {
        process.stdout.write(JSON.stringify({
          cleanupCalls,
          wrapperExitCode: result.exitCode,
          cleanupStatus: result.lifecycle.fakeDatabaseCleanup.status,
        }) + '\\n');
        const exitCode = _private.finalizeMainResult(result);
        process.exit(exitCode);
      });
    }
  `, 'utf8');
  try {
    if (launcher === 'node.cmd') {
      const nodeCommandShim = path.join(tempRoot, 'node boundary & owned.cmd');
      fs.writeFileSync(nodeCommandShim, [
        '@echo off',
        '"%ALBUM_HAVEN_NODE_EXECUTABLE%" %*',
        'exit /b %errorlevel%',
        '',
      ].join('\r\n'), 'utf8');
      const commandLine = `call "${nodeCommandShim}" "${probePath}" "${mode}"`;
      return spawnSync(process.env.ComSpec || 'cmd.exe', ['/d', '/c', commandLine], {
        cwd: path.resolve(__dirname, '..', '..'),
        env: {
          ...process.env,
          ALBUM_HAVEN_NODE_EXECUTABLE: process.execPath,
        },
        encoding: 'utf8',
        timeout: 10000,
        windowsHide: true,
        windowsVerbatimArguments: true,
      });
    }
    return spawnSync(process.execPath, [probePath, mode], {
      cwd: path.resolve(__dirname, '..', '..'),
      encoding: 'utf8',
      timeout: 10000,
      windowsHide: true,
    });
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
}

function waitForChildEvent(child, eventName, timeoutMs = 5000) {
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => {
      cleanup();
      reject(new Error(`Timed out waiting for child ${eventName}.`));
    }, timeoutMs);
    const onEvent = (...args) => {
      cleanup();
      resolve(args);
    };
    const onError = (error) => {
      cleanup();
      reject(error);
    };
    const cleanup = () => {
      clearTimeout(timeout);
      child.off(eventName, onEvent);
      child.off('error', onError);
    };

    child.once(eventName, onEvent);
    child.once('error', onError);
  });
}

function identitiesOf(entries) {
  return (pids) => new Map(pids.filter((pid) => entries.has(pid)).map((pid) => [pid, entries.get(pid)]));
}

test('stopProcessTree never runs taskkill: it kills the snapshot leaves first, one PID at a time', () => {
  const killed = [];
  const discovery = [];
  const killedPids = _private.stopProcessTree(2345, {
    expectedCreationIdentity: 'root',
    runCommandFn() { throw new Error('stopProcessTree runs no command of its own'); },
    readProcessTreeIdentitiesFn(pid, options) {
      discovery.push({ pid, options });
      return [
        { pid: 2345, creationIdentity: 'root', depth: 0 },
        { pid: 3456, creationIdentity: 'child', depth: 1 },
        { pid: 4567, creationIdentity: 'grandchild', depth: 2 },
      ];
    },
    readProcessCreationIdentitiesFn: identitiesOf(new Map([[2345, 'root'], [3456, 'child'], [4567, 'grandchild']])),
    processKillFn(...args) { killed.push(args); },
  });

  assert.deepEqual(killed, [[4567, 'SIGKILL'], [3456, 'SIGKILL'], [2345, 'SIGKILL']]);
  assert.deepEqual(killedPids, [4567, 3456, 2345]);
  assert.deepEqual(discovery, [{
    pid: 2345,
    options: { timeoutMs: 15000, rootCreationIdentity: 'root' },
  }]);
});

test('stopProcessTree skips a process whose PID identity changed after the snapshot', () => {
  const killed = [];
  const killedPids = _private.stopProcessTree(2345, {
    readProcessTreeIdentitiesFn() {
      return [
        { pid: 2345, creationIdentity: 'root', depth: 0 },
        { pid: 3456, creationIdentity: 'original-child', depth: 1 },
        { pid: 4567, creationIdentity: 'exited-child', depth: 1 },
      ];
    },
    readProcessCreationIdentitiesFn: identitiesOf(new Map([[2345, 'root'], [3456, 'reused-child']])),
    processKillFn(...args) { killed.push(args); },
  });

  assert.deepEqual(killed, [[2345, 'SIGKILL']]);
  assert.deepEqual(killedPids, [2345]);
});

test('stopProcessTree kills nothing when the snapshot root is not the expected process', () => {
  let identityReads = 0;
  let kills = 0;
  const killedPids = _private.stopProcessTree(2345, {
    expectedCreationIdentity: 'expected-root',
    readProcessTreeIdentitiesFn() {
      return [
        { pid: 2345, creationIdentity: 'reused-root', depth: 0 },
        { pid: 3456, creationIdentity: 'child', depth: 1 },
      ];
    },
    readProcessCreationIdentitiesFn() { identityReads += 1; return new Map(); },
    processKillFn() { kills += 1; },
  });

  assert.equal(identityReads, 0);
  assert.equal(kills, 0);
  assert.deepEqual(killedPids, []);
});

test('stopProcessTree accepts ESRCH from a kill', () => {
  const missingProcessError = Object.assign(new Error('No such process'), { code: 'ESRCH' });

  // A process that was already gone was not killed by this stop.
  assert.deepEqual(_private.stopProcessTree(3456, {
    processKillFn() { throw missingProcessError; },
    readProcessTreeIdentitiesFn() { return [{ pid: 3456, creationIdentity: 'root-identity', depth: 0 }]; },
    readProcessCreationIdentitiesFn: identitiesOf(new Map([[3456, 'root-identity']])),
  }), []);
});

test('stopProcessTree names a failed discovery', () => {
  assert.throws(
    () => _private.stopProcessTree(4567, {
      readProcessTreeIdentitiesFn() { throw new Error('Process tree exceeds 256 processes.'); },
      processKillFn() { throw new Error('nothing is killed without a snapshot'); },
    }),
    /Failed to stop process tree 4567\. discovery error=.*exceeds 256 processes/s,
  );
});

test('stopProcessTree reports kill errors and marks a failure as a refusal only when every kill was refused', () => {
  const refusal = Object.assign(new Error('kill EPERM'), { code: 'EPERM' });
  const other = Object.assign(new Error('kill EINVAL'), { code: 'EINVAL' });
  const tree = [
    { pid: 4567, creationIdentity: 'root-identity', depth: 0 },
    { pid: 4568, creationIdentity: 'child-identity', depth: 1 },
  ];
  const identities = identitiesOf(new Map([[4567, 'root-identity'], [4568, 'child-identity']]));

  assert.throws(
    () => _private.stopProcessTree(4567, {
      processKillFn() { throw refusal; },
      readProcessTreeIdentitiesFn() { return tree; },
      readProcessCreationIdentitiesFn: identities,
    }),
    (error) => error.code === 'EPERM' && /kill errors=.*kill EPERM/s.test(error.message),
  );
  const errors = { 4567: refusal, 4568: other };
  assert.throws(
    () => _private.stopProcessTree(4567, {
      processKillFn(pid) { throw errors[pid]; },
      readProcessTreeIdentitiesFn() { return tree; },
      readProcessCreationIdentitiesFn: identities,
    }),
    (error) => error.code === undefined && /kill EINVAL/.test(error.message),
  );
});

test('stopProcessTree ends a disposable Windows child before cleanup continues', {
  skip: process.platform !== 'win32',
  timeout: 10000,
}, async () => {
  const lifecycle = [];
  const child = spawn(
    process.execPath,
    ['-e', "process.stdout.write('ready\\n'); setInterval(() => {}, 1000);"],
    { stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true },
  );

  try {
    await waitForChildEvent(child.stdout, 'data');
    child.once('exit', () => {
      lifecycle.push('child.exit');
    });
    const creationIdentity = 'disposable-child-identity';
    const exitPromise = waitForChildEvent(child, 'exit');

    _private.stopProcessTree(child.pid, {
      readProcessTreeIdentitiesFn() {
        return [{ pid: child.pid, creationIdentity, depth: 0 }];
      },
      readProcessCreationIdentitiesFn: identitiesOf(new Map([[child.pid, creationIdentity]])),
    });

    const [exitCode, signal] = await exitPromise;
    assert.ok(exitCode !== null || signal !== null, 'expected the kill to terminate the child');
    lifecycle.push('cleanup.continue');
    assert.deepEqual(lifecycle, ['child.exit', 'cleanup.continue']);
  } finally {
    if (child.exitCode === null && child.signalCode === null) {
      child.kill('SIGKILL');
      await waitForChildEvent(child, 'exit').catch(() => {});
    }
  }
});

test('waitForReclaimedProcessesExited waits for the same PID and creation identity to disappear', async () => {
  const identities = ['638880000000000000', '638880000000000000', null];
  const sleeps = [];

  await _private.waitForReclaimedProcessesExited(
    [{ pid: 2468, creationIdentity: '638880000000000000' }],
    {
      timeoutMs: 1000,
      pollIntervalMs: 10,
      readProcessCreationIdentityFn() {
        return identities.shift();
      },
      async sleepFn(delayMs) {
        sleeps.push(delayMs);
      },
    },
  );

  assert.deepEqual(sleeps, [10, 10]);
});

test('waitForReclaimedProcessesExited treats PID reuse with a new creation identity as exited', async () => {
  let sleepCalls = 0;

  await _private.waitForReclaimedProcessesExited(
    [{ pid: 2468, creationIdentity: '638880000000000000' }],
    {
      readProcessCreationIdentityFn() {
        return '638880000000000001';
      },
      async sleepFn() {
        sleepCalls += 1;
      },
    },
  );

  assert.equal(sleepCalls, 0);
});

test('waitForReclaimedProcessesExited propagates a bounded timeout for an unchanged owner identity', async () => {
  let now = 0;

  await assert.rejects(
    _private.waitForReclaimedProcessesExited(
      [{ pid: 2468, creationIdentity: '638880000000000000' }],
      {
        timeoutMs: 20,
        pollIntervalMs: 10,
        readProcessCreationIdentityFn() {
          return '638880000000000000';
        },
        async sleepFn(delayMs) {
          now += delayMs;
        },
        nowFn() {
          return now;
        },
      },
    ),
    /Timed out after 20 ms.*pid=2468.*creationIdentity=638880000000000000/,
  );
});

test('reclaimPort snapshots creation identities before terminating each owner', () => {
  const events = [];
  const owners = [
    { pid: 2468, creationIdentity: '638880000000000000' },
    { pid: 1357, creationIdentity: '638880000000000001' },
  ];

  const reclaimed = _private.reclaimPort(4173, {
    readPortOwningProcessIdentitiesFn(port) {
      events.push(`snapshot:${port}`);
      return owners;
    },
    readProcessCreationIdentityFn(pid) {
      events.push(`identity:${pid}`);
      return owners.find((owner) => owner.pid === pid).creationIdentity;
    },
    stopProcessTreeFn(pid, options) {
      events.push(`stop:${pid}:${options.expectedCreationIdentity}`);
    },
  });

  assert.deepEqual(reclaimed, owners);
  assert.deepEqual(events, [
    'snapshot:4173',
    'identity:2468',
    'stop:2468:638880000000000000',
    'identity:1357',
    'stop:1357:638880000000000001',
  ]);
});

test('reclaimPort kills nothing when the PID is reused after the caller precheck', () => {
  let kills = 0;

  const reclaimed = _private.reclaimPort(4173, {
    readPortOwningProcessIdentitiesFn() {
      return [{ pid: 2468, creationIdentity: 'expected-owner' }];
    },
    readProcessCreationIdentityFn() {
      return 'expected-owner';
    },
    stopProcessTreeFn(pid, options) {
      _private.stopProcessTree(pid, {
        ...options,
        readProcessTreeIdentitiesFn() { return [{ pid, creationIdentity: 'reused-owner', depth: 0 }]; },
        readProcessCreationIdentitiesFn: identitiesOf(new Map([[pid, 'reused-owner']])),
        processKillFn() { kills += 1; },
      });
    },
  });

  assert.deepEqual(reclaimed, [{ pid: 2468, creationIdentity: 'expected-owner' }]);
  assert.equal(kills, 0);
});

test('reclaimPort skips absent and reused owners immediately before tree termination', () => {
  const stopCalls = [];
  const owners = [
    { pid: 2468, creationIdentity: 'original-owner' },
    { pid: 1357, creationIdentity: 'exited-owner' },
    { pid: 9753, creationIdentity: 'stable-owner' },
  ];

  const reclaimed = _private.reclaimPort(4173, {
    readPortOwningProcessIdentitiesFn() {
      return owners;
    },
    readProcessCreationIdentityFn(pid) {
      return new Map([
        [2468, 'reused-owner'],
        [1357, null],
        [9753, 'stable-owner'],
      ]).get(pid);
    },
    stopProcessTreeFn(pid) {
      stopCalls.push(pid);
    },
  });

  assert.deepEqual(reclaimed, [{ pid: 9753, creationIdentity: 'stable-owner' }]);
  assert.deepEqual(stopCalls, [9753]);
});

test('readPortOwningProcesses reports only unique positive listening owner PIDs of the exact port', () => {
  const commands = [];
  const owners = _private.readPortOwningProcesses(4173, {
    runCommandFn(command, args) {
      commands.push({ command, args });
      return {
        status: 0,
        stdout: [
          '',
          'Active Connections',
          '',
          '  Proto  Local Address          Foreign Address        State           PID',
          '  TCP    127.0.0.1:4173         0.0.0.0:0              LISTENING       111',
          '  TCP    [::]:4173              [::]:0                 LISTENING       222',
          '  TCP    0.0.0.0:4173           0.0.0.0:0              LISTENING       111',
          '  TCP    127.0.0.1:41730        0.0.0.0:0              LISTENING       333',
          '  TCP    127.0.0.1:4173         127.0.0.1:50000        ESTABLISHED     444',
          '  TCP    127.0.0.1:4173         127.0.0.1:50001        TIME_WAIT       0',
          '  TCP    127.0.0.1:50002        127.0.0.1:4173         ESTABLISHED     555',
          '  UDP    0.0.0.0:4173           *:*                                    666',
          '',
        ].join('\r\n'),
        stderr: '',
      };
    },
  });

  assert.deepEqual(owners, [111, 222]);
  assert.equal(commands.length, 1);
  assert.match(commands[0].command, /NETSTAT\.EXE$/);
  assert.deepEqual(commands[0].args, ['-ano']);
});

test('readPortOwningProcesses ignores the localized state column', () => {
  const owners = _private.readPortOwningProcesses(4173, {
    runCommandFn: () => ({
      status: 0,
      stdout: '  TCP    127.0.0.1:4173         0.0.0.0:0              ABHÖREN         777\r\n',
      stderr: '',
    }),
  });

  assert.deepEqual(owners, [777]);
});

test('readPortOwningProcesses reads a list of tens of thousands of closed connections', () => {
  const closed = '  TCP    127.0.0.1:50000        127.0.0.1:4173         TIME_WAIT       0\\r\\n';
  const listener = '  TCP    127.0.0.1:4173         0.0.0.0:0              LISTENING       777\\r\\n';
  const owners = _private.readPortOwningProcesses(4173, {
    // A child process answers in netstat's place, so the real limit of its output applies.
    runCommandFn: (_command, _args, options) => spawnSync(process.execPath,
      ['-e', `process.stdout.write('${closed}'.repeat(40000) + '${listener}')`], options),
  });

  assert.deepEqual(owners, [777]);
});

test('readPortOwningProcesses fails closed when netstat fails', () => {
  assert.throws(
    () => _private.readPortOwningProcesses(4173, {
      runCommandFn: () => ({ status: 1, stdout: '', stderr: 'denied' }),
    }),
    /Failed to list owners of port 4173: netstat exited 1/,
  );
});

const NETSTAT_LISTENER_2468 = '  TCP    127.0.0.1:4173         0.0.0.0:0              LISTENING       2468\r\n'
  + '  TCP    127.0.0.1:4173         127.0.0.1:50001        TIME_WAIT       0\r\n';

// The first command is netstat; PowerShell runs only for the listening owners it found.
function portIdentityCommands(netstatStdout, powershellResult) {
  const commands = [];
  return {
    commands,
    runCommandFn(command, args) {
      commands.push({ command, args });
      return /NETSTAT\.EXE$/.test(command)
        ? { status: 0, stdout: netstatStdout, stderr: '' }
        : powershellResult;
    },
  };
}

test('readPortOwningProcessIdentities captures creation identities of the netstat listeners only', () => {
  const probe = portIdentityCommands(NETSTAT_LISTENER_2468, {
    status: 0, stdout: '[{"pid":2468,"creationIdentity":"638880000000000000"}]', stderr: '',
  });
  const owners = _private.readPortOwningProcessIdentities(4173, { runCommandFn: probe.runCommandFn });

  assert.deepEqual(owners, [{ pid: 2468, creationIdentity: '638880000000000000' }]);
  assert.equal(probe.commands.length, 2);
  assert.match(probe.commands[1].args[1], /^\$ownerPids = @\(2468\);/);
  assert.match(probe.commands[1].args[1], /\$ownerStartTime\.ToUniversalTime\(\)\.Ticks/);
});

test('readPortOwningProcessIdentities spawns no PowerShell for an idle port or PID zero TIME_WAIT rows', () => {
  const idle = portIdentityCommands('  TCP    127.0.0.1:4173         127.0.0.1:50001        TIME_WAIT       0\r\n', null);
  assert.deepEqual(_private.readPortOwningProcessIdentities(4173, { runCommandFn: idle.runCommandFn }), []);
  assert.equal(idle.commands.length, 1, 'only netstat runs');
});

test('readPortOwningProcessIdentities skips an owner that exits during identity capture', () => {
  const probe = portIdentityCommands(NETSTAT_LISTENER_2468, { status: 0, stdout: '[]', stderr: '' });
  assert.deepEqual(_private.readPortOwningProcessIdentities(4173, { runCommandFn: probe.runCommandFn }), []);
});

test('readPortOwningProcessIdentities fails when a live owner has no creation identity', () => {
  const probe = portIdentityCommands(NETSTAT_LISTENER_2468, {
    status: 1, stdout: '', stderr: 'Process 2468 has no creation identity.',
  });
  assert.throws(
    () => _private.readPortOwningProcessIdentities(4173, { runCommandFn: probe.runCommandFn }),
    /Failed to snapshot owners of port 4173.*no creation identity/,
  );
});

test('waitForReclaimedProcessesExited observes a disposable Windows process identity after termination', {
  skip: process.platform !== 'win32',
  timeout: 20000,
}, async () => {
  const child = spawn(
    process.execPath,
    ['-e', "process.stdout.write('ready\\n'); setInterval(()=>{},1000);"],
    { stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true },
  );

  try {
    await waitForChildEvent(child.stdout, 'data');
    const creationIdentity = _private.readProcessCreationIdentity(child.pid);
    assert.match(creationIdentity, /^\d+$/);
    const exitPromise = waitForChildEvent(child, 'exit');
    child.kill('SIGKILL');
    await _private.waitForReclaimedProcessesExited([{
      pid: child.pid,
      creationIdentity,
    }], {
      timeoutMs: 5000,
      pollIntervalMs: 50,
    });
    await exitPromise;
  } finally {
    if (child.exitCode === null && child.signalCode === null) {
      child.kill('SIGKILL');
      await waitForChildEvent(child, 'exit').catch(() => {});
    }
  }
});

test('cleanupIsolatedE2ETempRoots removes only explicitly owned isolated Playwright temp workspaces', () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-isolated-e2e-cleanup-'));
  const isolatedOne = path.join(tempRoot, `${_private.ISOLATED_E2E_TEMP_PREFIX}one`);
  const isolatedTwo = path.join(tempRoot, `${_private.ISOLATED_E2E_TEMP_PREFIX}two`);
  const keepDir = path.join(tempRoot, 'keep-me');
  fs.mkdirSync(isolatedOne, { recursive: true });
  fs.mkdirSync(isolatedTwo, { recursive: true });
  fs.mkdirSync(keepDir, { recursive: true });
  fs.writeFileSync(path.join(isolatedOne, 'sample.txt'), 'temp');
  fs.writeFileSync(path.join(isolatedTwo, 'sample.txt'), 'temp');

  const removed = _private.cleanupIsolatedE2ETempRoots(tempRoot, [isolatedOne]);

  assert.deepEqual(
    removed.sort(),
    [isolatedOne],
  );
  assert.ok(!fs.existsSync(isolatedOne));
  assert.ok(fs.existsSync(isolatedTwo));
  assert.ok(fs.existsSync(keepDir));
});

test('cleanupIsolatedE2ETempRoots retries Windows removal and propagates explicit root failures', () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-isolated-e2e-remove-failure-'));
  const ownedRoot = path.join(tempRoot, `${_private.ISOLATED_E2E_TEMP_PREFIX}owned`);
  const removalFailure = Object.assign(new Error('root is still busy'), { code: 'EBUSY' });
  fs.mkdirSync(ownedRoot);

  try {
    assert.throws(
      () => _private.cleanupIsolatedE2ETempRoots(tempRoot, [ownedRoot], {
        rmSyncFn(entryPath, options) {
          assert.equal(entryPath, ownedRoot);
          assert.deepEqual(options, {
            recursive: true,
            force: true,
            maxRetries: 5,
            retryDelay: 100,
          });
          throw removalFailure;
        },
      }),
      (error) => error === removalFailure,
    );
    assert.equal(fs.existsSync(ownedRoot), true);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('cleanupIsolatedE2ETempRoots rejects false success when an explicit root remains', () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-isolated-e2e-remove-remains-'));
  const ownedRoot = path.join(tempRoot, `${_private.ISOLATED_E2E_TEMP_PREFIX}owned`);
  fs.mkdirSync(ownedRoot);

  try {
    assert.throws(
      () => _private.cleanupIsolatedE2ETempRoots(tempRoot, [ownedRoot], {
        rmSyncFn() {
          // Simulate a false-success filesystem removal that leaves the directory behind.
        },
      }),
      /Runner-owned isolated Playwright temp root still exists after cleanup/,
    );
    assert.equal(fs.existsSync(ownedRoot), true);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('cleanupIsolatedE2ETempRoots leaves another runner isolated workspace untouched', () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-isolated-e2e-owner-'));
  const otherRunnerRoot = path.join(tempRoot, `${_private.ISOLATED_E2E_TEMP_PREFIX}other-runner`);
  fs.mkdirSync(otherRunnerRoot, { recursive: true });

  const removed = _private.cleanupIsolatedE2ETempRoots(tempRoot);

  assert.deepEqual(removed, []);
  assert.ok(fs.existsSync(otherRunnerRoot));
});

test('cleanupIsolatedE2ETempRoots reclaims only dead-owner leased orphans and preserves live concurrent roots', () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-isolated-e2e-leases-'));
  const deadRoot = path.join(tempRoot, `${_private.ISOLATED_E2E_TEMP_PREFIX}dead`);
  const liveRoot = path.join(tempRoot, `${_private.ISOLATED_E2E_TEMP_PREFIX}live`);
  fs.mkdirSync(deadRoot);
  fs.mkdirSync(liveRoot);
  _private.writeIsolatedE2ETempRootLease(deadRoot, { pid: 11, creationIdentity: 'dead-owner' });
  _private.writeIsolatedE2ETempRootLease(liveRoot, { pid: 22, creationIdentity: 'live-owner' });

  const removed = _private.cleanupIsolatedE2ETempRoots(tempRoot, [], {
    reclaimOrphans: true,
    readProcessCreationIdentityFn(pid) {
      return pid === 22 ? 'live-owner' : null;
    },
  });

  assert.deepEqual(removed, [deadRoot]);
  assert.equal(fs.existsSync(deadRoot), false);
  assert.equal(fs.existsSync(liveRoot), true);
});

test('cleanupIsolatedE2ETempRoots keeps orphan removal failures best-effort', () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-isolated-e2e-orphan-failure-'));
  const deadRoot = path.join(tempRoot, `${_private.ISOLATED_E2E_TEMP_PREFIX}dead`);
  fs.mkdirSync(deadRoot);
  _private.writeIsolatedE2ETempRootLease(deadRoot, { pid: 11, creationIdentity: 'dead-owner' });

  try {
    const removed = _private.cleanupIsolatedE2ETempRoots(tempRoot, [], {
      reclaimOrphans: true,
      readProcessCreationIdentityFn() {
        return null;
      },
      rmSyncFn() {
        throw Object.assign(new Error('orphan is still busy'), { code: 'EBUSY' });
      },
    });

    assert.deepEqual(removed, []);
    assert.equal(fs.existsSync(deadRoot), true);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('createOwnedIsolatedE2ETempRoot removes its directory when lease creation fails', () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-lease-failure-'));
  const originalWriteFileSync = fs.writeFileSync;
  fs.writeFileSync = (filePath, ...args) => {
    if (path.basename(String(filePath)) === _private.ISOLATED_E2E_TEMP_LEASE) {
      throw new Error('lease write failed');
    }
    return originalWriteFileSync(filePath, ...args);
  };
  try {
    assert.throws(
      () => _private.createOwnedIsolatedE2ETempRoot({
        tempRoot,
        readProcessCreationIdentityFn: () => TEST_PROCESS_CREATION_IDENTITY,
      }),
      /lease write failed/,
    );
    assert.deepEqual(fs.readdirSync(tempRoot), []);
  } finally {
    fs.writeFileSync = originalWriteFileSync;
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('retry-shaped managed attempts use fresh leased roots and clean each attempt root', async () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-retry-roots-'));
  const observedRoots = [];
  const runAttempt = async () => {
    const ownedRoot = _private.createOwnedIsolatedE2ETempRoot({
      tempRoot,
      readProcessCreationIdentityFn: () => TEST_PROCESS_CREATION_IDENTITY,
    });
    const childEnv = { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot };
    const result = await _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test'],
      childEnv,
      runTimeoutMs: 1000,
      managesScanApp: false,
      servesRealApp: false,
      supportAppPort: 4173,
      realAppPort: 5001,
      managedPorts: [],
      ownedIsolatedTempRoot: ownedRoot,
      isHeadless: true,
      browserName: 'chromium',
      async runPlaywrightProcessFn(_argv, activeEnv) {
        observedRoots.push(activeEnv.ALBUM_HAVEN_E2E_TEMP_ROOT);
        return { exitCode: 1, combinedOutput: 'port conflict' };
      },
      cleanupIsolatedE2ETempRootsFn(_ignoredTempRoot, ownedRoots) {
        return _private.cleanupIsolatedE2ETempRoots(tempRoot, ownedRoots);
      },
    });
    assert.equal(result.lifecycle.managedAttempt.tempCleanup.status, 'completed');
    assert.equal(fs.existsSync(ownedRoot), false);
  };

  try {
    await runAttempt();
    await runAttempt();
    assert.equal(observedRoots.length, 2);
    assert.notEqual(observedRoots[0], observedRoots[1]);
    assert.deepEqual(fs.readdirSync(tempRoot), []);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('managed performance attempt preserves and finally removes its runner-owned temp root', async () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-performance-owned-root-'));
  const ownedRoot = _private.createOwnedIsolatedE2ETempRoot({
    tempRoot,
    readProcessCreationIdentityFn: () => TEST_PROCESS_CREATION_IDENTITY,
  });
  const child = createFakeChildProcess(4250);
  const childEnv = { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot };
  const cleanupRoots = [];

  try {
    const result = await _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test', '-c', 'playwright.performance.config.cjs'],
      childEnv,
      runTimeoutMs: 1000,
      managesScanApp: false,
      managesIsolatedApp: true,
      servesRealApp: false,
      supportAppPort: 4173,
      realAppPort: 5001,
      isolatedAppPort: 4173,
      isolatedProviderPort: 4175,
      managedPorts: [4173, 4175],
      ownedIsolatedTempRoot: ownedRoot,
      isHeadless: true,
      browserName: 'chromium',
      async startManagedIsolatedAppFn(activeEnv) {
        assert.equal(activeEnv.ALBUM_HAVEN_E2E_TEMP_ROOT, ownedRoot);
        assert.equal(activeEnv.ALBUM_HAVEN_E2E_PRESERVE_ON_SHUTDOWN, '1');
        return child;
      },
      async stopManagedIsolatedAppFn() {
        assert.equal(fs.existsSync(ownedRoot), true);
      },
      createManagedIsolatedAppRestartControllerFn() {
        return {
          async close() {},
          getFailure() { return null; },
          getCurrentChild() { return child; },
        };
      },
      async runPlaywrightProcessFn(_argv, activeEnv) {
        assert.equal(activeEnv.ALBUM_HAVEN_E2E_TEMP_ROOT, ownedRoot);
        assert.equal(activeEnv.ALBUM_HAVEN_E2E_PRESERVE_ON_SHUTDOWN, '1');
        return { exitCode: 0, lifecycle: {} };
      },
      cleanupIsolatedLibraryDatabaseFn() {},
      cleanupIsolatedE2ETempRootsFn(_ignoredTempRoot, ownedRoots) {
        cleanupRoots.push([...ownedRoots]);
        return _private.cleanupIsolatedE2ETempRoots(tempRoot, ownedRoots);
      },
      reportManagedPortOwnersFn() { return []; },
    });

    assert.deepEqual(cleanupRoots, [[ownedRoot]]);
    assert.equal(result.lifecycle.managedAttempt.tempCleanup.status, 'completed');
    assert.equal(result.lifecycle.managedAttempt.tempCleanup.removedCount, 1);
    assert.equal(fs.existsSync(ownedRoot), false);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('a settle-only attempt starts and stops the managed app without running Playwright', async () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-settle-only-'));
  const ownedRoot = _private.createOwnedIsolatedE2ETempRoot({
    tempRoot,
    readProcessCreationIdentityFn: () => TEST_PROCESS_CREATION_IDENTITY,
  });
  const child = createFakeChildProcess(4251);
  const events = [];
  try {
    const result = await _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test', '--config=playwright.config.js', '--project=functional'],
      childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot, ALBUM_HAVEN_E2E_SETTLE_ONLY: '1' },
      runTimeoutMs: 1000,
      managesScanApp: false,
      managesIsolatedApp: true,
      preservesPreloadedDatabase: true,
      servesRealApp: false,
      supportAppPort: 4173,
      realAppPort: 5001,
      isolatedAppPort: 5001,
      isolatedProviderPort: 5003,
      managedPorts: [5001, 5003],
      ownedIsolatedTempRoot: ownedRoot,
      isHeadless: true,
      browserName: 'chrome',
      async startManagedIsolatedAppFn() { events.push('start'); return child; },
      async stopManagedIsolatedAppFn() { events.push('stop'); },
      async runPlaywrightProcessFn() { throw new Error('a settle-only start runs no Playwright'); },
      cleanupIsolatedLibraryDatabaseFn() { events.push('database-cleanup'); },
      cleanupIsolatedE2ETempRootsFn(_ignoredTempRoot, ownedRoots) {
        return _private.cleanupIsolatedE2ETempRoots(tempRoot, ownedRoots);
      },
      reportManagedPortOwnersFn() { return []; },
    });
    assert.deepEqual(events.filter((event) => event !== 'database-cleanup'), ['start', 'stop']);
    assert.equal(result.exitCode, 0);
    assert.equal(result.lifecycle.exitReason, 'settled-start');
    assert.equal(_private.hasCompletedSettledStart(result), true);
    assert.equal(_private.hasCompletedAuthoritativePassLifecycle(result), false);
    const stderr = { write() {} };
    assert.equal(_private.finalizeMainResult(result, { processObject: { exitCode: 0 }, stderr }), 0);
    const unproven = structuredClone(result);
    unproven.lifecycle.managedAttempt.isolatedAppCleanup.status = 'failed';
    assert.equal(_private.hasCompletedSettledStart(unproven), false);
    assert.notEqual(_private.finalizeMainResult(unproven, { processObject: { exitCode: 0 }, stderr }), 0);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('the settle-only flag never skips Playwright for a run the wrapper does not manage', async () => {
  let ran = false;
  await _private.runManagedPlaywrightAttempt({
    passthroughArgv: ['test'],
    childEnv: { ALBUM_HAVEN_E2E_SETTLE_ONLY: '1' },
    runTimeoutMs: 1000,
    managesScanApp: false,
    managesIsolatedApp: false,
    servesRealApp: false,
    supportAppPort: 4173,
    realAppPort: 5001,
    managedPorts: [],
    isHeadless: true,
    browserName: 'chromium',
    async runPlaywrightProcessFn() { ran = true; return { exitCode: 0, lifecycle: {} }; },
  });
  assert.equal(ran, true);
});

test('managed scan readiness failure still tears down its runner-owned leased root', async () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-readiness-root-'));
  const ownedRoot = _private.createOwnedIsolatedE2ETempRoot({
    tempRoot,
    readProcessCreationIdentityFn: () => TEST_PROCESS_CREATION_IDENTITY,
  });
  let cleanupCalls = 0;
  try {
    await assert.rejects(
      _private.runManagedPlaywrightAttempt({
        passthroughArgv: ['test', '-c', 'playwright.scan-performance.config.cjs'],
        childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot },
        runTimeoutMs: 1000,
        managesScanApp: true,
        servesRealApp: false,
        supportAppPort: 4173,
        realAppPort: 5001,
        managedPorts: [],
        ownedIsolatedTempRoot: ownedRoot,
        isHeadless: true,
        browserName: 'chromium',
        async startManagedScanAppFn() {
          throw new Error('managed scan readiness failed');
        },
        cleanupIsolatedE2ETempRootsFn(_ignoredTempRoot, ownedRoots) {
          cleanupCalls += 1;
          return _private.cleanupIsolatedE2ETempRoots(tempRoot, ownedRoots);
        },
      }),
      /managed scan readiness failed/,
    );
    assert.equal(cleanupCalls, 1);
    assert.equal(fs.existsSync(ownedRoot), false);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('managed attempt preserves a caller-owned temp path when no runner lease was allocated', async () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-caller-root-'));
  const callerRoot = path.join(tempRoot, 'caller-owned');
  fs.mkdirSync(callerRoot);
  fs.writeFileSync(path.join(callerRoot, 'sentinel.txt'), 'keep', 'utf8');
  try {
    await _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test', '--config=custom.config.cjs'],
      childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: callerRoot },
      runTimeoutMs: 1000,
      managesScanApp: false,
      servesRealApp: false,
      supportAppPort: 4173,
      realAppPort: 5001,
      managedPorts: [],
      ownedIsolatedTempRoot: '',
      isHeadless: true,
      browserName: 'chromium',
      async runPlaywrightProcessFn(_argv, activeEnv) {
        assert.equal(activeEnv.ALBUM_HAVEN_E2E_TEMP_ROOT, callerRoot);
        return { exitCode: 0 };
      },
      cleanupIsolatedE2ETempRootsFn(_ignoredTempRoot, ownedRoots) {
        assert.deepEqual(ownedRoots, []);
        return _private.cleanupIsolatedE2ETempRoots(tempRoot, ownedRoots);
      },
    });
    assert.equal(fs.readFileSync(path.join(callerRoot, 'sentinel.txt'), 'utf8'), 'keep');
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('cleanupIsolatedE2ETempRoots reclaims a real dead process lease only after preserving it while live', {
  skip: process.platform !== 'win32',
  timeout: 20000,
}, async () => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-isolated-e2e-real-lease-'));
  const leasedRoot = path.join(tempRoot, `${_private.ISOLATED_E2E_TEMP_PREFIX}owned`);
  fs.mkdirSync(leasedRoot);
  const child = spawn(process.execPath, ['-e', "process.stdout.write('ready\\n'); setInterval(()=>{},1000);"], {
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  });

  try {
    await waitForChildEvent(child.stdout, 'data');
    const creationIdentity = _private.readProcessCreationIdentity(child.pid);
    _private.writeIsolatedE2ETempRootLease(leasedRoot, { pid: child.pid, creationIdentity });
    assert.deepEqual(_private.cleanupIsolatedE2ETempRoots(tempRoot, [], { reclaimOrphans: true }), []);
    assert.equal(fs.existsSync(leasedRoot), true);

    const exitPromise = waitForChildEvent(child, 'exit');
    child.kill('SIGKILL');
    await exitPromise;

    assert.deepEqual(
      _private.cleanupIsolatedE2ETempRoots(tempRoot, [], { reclaimOrphans: true }),
      [leasedRoot],
    );
    assert.equal(fs.existsSync(leasedRoot), false);
  } finally {
    if (child.exitCode === null && child.signalCode === null) {
      child.kill('SIGKILL');
      await waitForChildEvent(child, 'exit').catch(() => {});
    }
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('resolvePlaywrightSummaryExitCode infers success from the final passed summary line', () => {
  assert.equal(
    _private.resolvePlaywrightSummaryExitCode(`
Running 1 test using 1 worker

  ok 1 [idle-memory] › tests\\e2e\\performance\\idleMemory.spec.js:16:1 › sample test (9.0s)

  1 passed (9.2s)
`),
    0,
  );
});

test('resolvePlaywrightSummaryExitCode infers failure when a failed summary line is present', () => {
  assert.equal(
    _private.resolvePlaywrightSummaryExitCode(`
  1 failed
    [synthetic-large-library] › tests\\e2e\\localRealData\\allArtistsResponsiveness.spec.js:1:1 › sample test
`),
    1,
  );
});

test('resolvePlaywrightListReporterExitCode infers success once all announced tests emitted ok lines', () => {
  assert.equal(
    _private.resolvePlaywrightListReporterExitCode(`
Running 2 tests using 1 worker

  ok 1 [synthetic-large-library] › tests\\e2e\\localRealData\\allArtistsResponsiveness.spec.js:1:1 › first test (24.7s)
  ok 2 [synthetic-large-library] › tests\\e2e\\localRealData\\allArtistsResponsiveness.spec.js:2:1 › second test (8.9s)
`),
    0,
  );
});

test('resolvePlaywrightListReporterExitCode infers failure once all announced tests emitted final results', () => {
  assert.equal(
    _private.resolvePlaywrightListReporterExitCode(`
Running 2 tests using 1 worker

  ok 1 [synthetic-large-library] › tests\\e2e\\localRealData\\allArtistsResponsiveness.spec.js:1:1 › first test (24.7s)
  not ok 2 [synthetic-large-library] › tests\\e2e\\localRealData\\allArtistsResponsiveness.spec.js:2:1 › second test (8.9s)
`),
    1,
  );
});

test('resolvePlaywrightListReporterExitCode also treats Playwright x-lines as completed failures', () => {
  assert.equal(
    _private.resolvePlaywrightListReporterExitCode(`
Running 2 tests using 1 worker

  x  1 [synthetic-large-library] › tests\\e2e\\localRealData\\allArtistsResponsiveness.spec.js:1:1 › first test (24.7s)
  ok 2 [synthetic-large-library] › tests\\e2e\\localRealData\\allArtistsResponsiveness.spec.js:2:1 › second test (8.9s)
`),
    1,
  );
});

test('resolvePlaywrightCompletionExitCode waits for the structured result after list reporter completion', () => {
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
Running 2 tests using 1 worker

  ok 1 [synthetic-large-library] › tests\\e2e\\localRealData\\allArtistsResponsiveness.spec.js:1:1 › first test (24.7s)
  ok 2 [synthetic-large-library] › tests\\e2e\\localRealData\\allArtistsResponsiveness.spec.js:2:1 › second test (8.9s)
`),
    null,
  );
});

test('hasIncompletePlaywrightListRun detects announced runs that have not emitted all final result lines yet', () => {
  assert.equal(
    _private.hasIncompletePlaywrightListRun(`
Running 3 tests using 1 worker

  ok 1 [idle-memory] вЂє tests\\e2e\\specs\\coverLookup.spec.js:4:1 вЂє first test (37.2s)
  ok 2 [idle-memory] вЂє tests\\e2e\\specs\\coverLookup.spec.js:50:1 вЂє second test (1.2m)
`),
    true,
  );
  assert.equal(
    _private.hasIncompletePlaywrightListRun(`
Running 2 tests using 1 worker

  ok 1 [idle-memory] вЂє tests\\e2e\\specs\\coverLookup.spec.js:4:1 вЂє first test (37.2s)
  x  2 [idle-memory] вЂє tests\\e2e\\specs\\loops.functional.spec.js:5:1 вЂє third test (7.8s)
`),
    false,
  );
});

test('resolvePlaywrightCompletionExitCode waits when an intermediate passed summary appears before all announced tests finish', () => {
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
Running 3 tests using 1 worker

  ok 1 [idle-memory] вЂє tests\\e2e\\specs\\coverLookup.spec.js:4:1 вЂє FTC-COVERS-012 fake-album fast cover search appears in the drawer and can be canceled and cleared (37.2s)
  ok 2 [idle-memory] вЂє tests\\e2e\\specs\\coverLookup.spec.js:50:1 вЂє FTC-COVERS-013 fake full cover lookup opens from the drawer and shows the expected staged cover art (1.2m)

  2 passed (2.3m)
`),
    null,
  );
});

test('parsePlaywrightListResults groups final result lines into suite and test entries', () => {
  const parsed = _private.parsePlaywrightListResults(`
Running 3 tests using 1 worker

  ok 1 [synthetic-large-library] > tests/e2e/syntheticLargeLibrary/allArtistsResponsiveness.spec.js:1:1 > FTC-GALLERY-STARTUP-005A local real-build All Artists responsiveness > App open renders All Artists UI (24.7s)
  not ok 2 [synthetic-large-library] > tests/e2e/syntheticLargeLibrary/allArtistsResponsiveness.spec.js:2:1 > FTC-SEARCH-NAV-003A local real-build search responsiveness > Search updates the All Artists view (8.9s)
  x  3 [synthetic-large-library] > tests/e2e/syntheticLargeLibrary/utilitiesResponsiveness.spec.js:3:1 > FTC-UTIL-RULES-002 local real-build Rules responsiveness > Rules view stays responsive (7.1s)
`);

  assert.deepEqual(parsed, [
    {
      status: 'passed',
      projectName: 'synthetic-large-library',
      filePath: 'tests/e2e/syntheticLargeLibrary/allArtistsResponsiveness.spec.js',
      suiteName: 'FTC-GALLERY-STARTUP-005A local real-build All Artists responsiveness',
      testName: 'App open renders All Artists UI',
      fullName: 'FTC-GALLERY-STARTUP-005A local real-build All Artists responsiveness > App open renders All Artists UI',
    },
    {
      status: 'failed',
      projectName: 'synthetic-large-library',
      filePath: 'tests/e2e/syntheticLargeLibrary/allArtistsResponsiveness.spec.js',
      suiteName: 'FTC-SEARCH-NAV-003A local real-build search responsiveness',
      testName: 'Search updates the All Artists view',
      fullName: 'FTC-SEARCH-NAV-003A local real-build search responsiveness > Search updates the All Artists view',
    },
    {
      status: 'failed',
      projectName: 'synthetic-large-library',
      filePath: 'tests/e2e/syntheticLargeLibrary/utilitiesResponsiveness.spec.js',
      suiteName: 'FTC-UTIL-RULES-002 local real-build Rules responsiveness',
      testName: 'Rules view stays responsive',
      fullName: 'FTC-UTIL-RULES-002 local real-build Rules responsiveness > Rules view stays responsive',
    },
  ]);
});

test('parsePlaywrightListResults also handles Playwright list reporter checkmark lines with unicode arrows', () => {
  const parsed = _private.parsePlaywrightListResults(`
Running 1 test using 1 worker

  ✓  1 [synthetic-large-library] › tests/e2e/syntheticLargeLibrary/artistFamilyResponsiveness.spec.js:44:3 › FTC-SEARCH-NAV-005A local real-build artist family responsiveness › Neal Morse family search, filters, details, settings, and clear-search flows stay responsive on real data (23.5s)
`);

  assert.deepEqual(parsed, [
    {
      status: 'passed',
      projectName: 'synthetic-large-library',
      filePath: 'tests/e2e/syntheticLargeLibrary/artistFamilyResponsiveness.spec.js',
      suiteName: 'FTC-SEARCH-NAV-005A local real-build artist family responsiveness',
      testName: 'Neal Morse family search, filters, details, settings, and clear-search flows stay responsive on real data',
      fullName: 'FTC-SEARCH-NAV-005A local real-build artist family responsiveness > Neal Morse family search, filters, details, settings, and clear-search flows stay responsive on real data',
    },
  ]);
});

test('formatPlaywrightTerminalSummary prints grouped suites, overall totals, and failed tests', () => {
  const summary = _private.formatPlaywrightTerminalSummary([
    {
      status: 'passed',
      suiteName: 'Suite Alpha',
      testName: 'passes quickly',
      fullName: 'Suite Alpha > passes quickly',
    },
    {
      status: 'failed',
      suiteName: 'Suite Alpha',
      testName: 'fails loudly',
      fullName: 'Suite Alpha > fails loudly',
    },
    {
      status: 'passed',
      suiteName: 'Suite Beta',
      testName: 'still passes',
      fullName: 'Suite Beta > still passes',
    },
  ]);

  const plainSummary = _private.stripAnsi(summary);

  assert.match(plainSummary, /=== Playwright Summary ===/);
  assert.match(plainSummary, /\[x\] Suite Alpha/);
  assert.match(plainSummary, /\[✓\] passes quickly/);
  assert.match(plainSummary, /\[x\] fails loudly/);
  assert.match(plainSummary, /\[✓\] Suite Beta/);
  assert.match(plainSummary, /Overall: 2\/3 passed/);
  assert.match(plainSummary, /Failed tests:/);
  assert.match(plainSummary, /- Suite Alpha > fails loudly/);
  assert.match(summary, /\x1b\[31m\[/);
  assert.match(summary, /\x1b\[32m✓\x1b\[0m/);
});

test('resolvePlaywrightCompletionExitCode waits for the performance reporter flush marker before completing a passing verification run', () => {
  const output = `
Running 1 test using 1 worker

  ok 1 [idle-memory] › tests\\e2e\\performance\\idleMemory.spec.js:11:1 › sample test (9.8s)

  1 passed (10.1s)
${PASS_FINAL_RESULT}
`;

  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(output, {
      childEnv: {
        PLAYWRIGHT_PERF_VERIFICATION_GROUP_ID: 'idle-memory-123',
      },
    }),
    null,
  );
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`${output}\n[playwright-performance-reporter] flush-complete`, {
      childEnv: {
        PLAYWRIGHT_PERF_VERIFICATION_GROUP_ID: 'idle-memory-123',
      },
    }),
    0,
  );
});

test('resolvePlaywrightCompletionExitCode waits for the performance reporter flush marker before completing a failing verification run', () => {
  const output = `
Running 1 test using 1 worker

  x  1 [idle-memory] › tests\\e2e\\performance\\idleMemory.spec.js:11:1 › sample test (9.8s)
`;
  const finalizedOutput = `${output}\n[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"${TEST_RESULT_NONCE}","status":"failed","total":1,"completed":1,"failed":1,"skipped":0,"errors":0}`;

  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(output, {
      childEnv: {
        PLAYWRIGHT_PERF_VERIFICATION_GROUP_ID: 'idle-memory-123',
      },
    }),
    null,
  );
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`${finalizedOutput}\n[playwright-performance-reporter] flush-complete`, {
      childEnv: {
        PLAYWRIGHT_PERF_VERIFICATION_GROUP_ID: 'idle-memory-123',
      },
    }),
    1,
  );
});

test('shouldUseReporterDrivenCompletion keeps the reporter-driven completion path available for both managed and non-managed runs', () => {
  assert.equal(
    _private.shouldUseReporterDrivenCompletion({ servesRealApp: true }),
    true,
  );
  assert.equal(
    _private.shouldUseReporterDrivenCompletion({ servesRealApp: false }),
    true,
  );
  assert.equal(
    _private.shouldUseReporterDrivenCompletion({ servesRealApp: false, listOnly: true }),
    false,
  );
});

test('usesManagedSupportAppPort treats default and isolated configs as managed support-app runs', () => {
  assert.equal(
    _private.usesManagedSupportAppPort(['test', 'tests/e2e/performance/idleMemory.spec.js']),
    true,
  );
  assert.equal(
    _private.usesManagedSupportAppPort(['test', '-c', 'playwright.performance.config.cjs']),
    true,
  );
  assert.equal(
    _private.usesManagedSupportAppPort(['test', '-c', 'playwright.scan-performance.config.cjs']),
    true,
  );
  assert.equal(
    _private.usesManagedSupportAppPort(['test', '--config=playwright.scan-performance.config.cjs']),
    true,
  );
});

test('usesManagedSupportAppPort includes the runner-managed synthetic config', () => {
  assert.equal(
    _private.usesManagedSupportAppPort(['test', '-c', 'playwright.synthetic-large-library.config.cjs']),
    true,
  );
});

test('resolveManagedPortReuseTimeoutMs never restores the removed 45-second support-app cooldown', () => {
  assert.equal(
    _private.resolveManagedPortReuseTimeoutMs({ servesRealApp: true }),
    15000,
  );
  assert.equal(
    _private.resolveManagedPortReuseTimeoutMs({ servesRealApp: false }),
    _private.MANAGED_SUPPORT_APP_PORT_REUSE_TIMEOUT_MS,
  );
  assert.equal(
    _private.MANAGED_SUPPORT_APP_PORT_REUSE_TIMEOUT_MS,
    15000,
  );
});

test('resolveExplicitPlaywrightConfig reads the explicit config path from short and inline flags', () => {
  assert.equal(
    _private.resolveExplicitPlaywrightConfig(['test', '-c', 'playwright.synthetic-large-library.config.cjs']),
    'playwright.synthetic-large-library.config.cjs',
  );
  assert.equal(
    _private.resolveExplicitPlaywrightConfig(['test', '--config=playwright.performance.config.cjs']),
    'playwright.performance.config.cjs',
  );
});

test('isSyntheticLargeLibraryConfig detects only the synthetic-large Playwright config', () => {
  assert.equal(
    _private.isSyntheticLargeLibraryConfig(['test', '-c', 'playwright.synthetic-large-library.config.cjs']),
    true,
  );
  assert.equal(
    _private.isSyntheticLargeLibraryConfig(['test', '-c', 'playwright.performance.config.cjs']),
    false,
  );
});

test('usesRunnerOwnedIsolatedTempRoot includes managed performance without changing default or synthetic-large-library rules', () => {
  assert.equal(
    _private.usesRunnerOwnedIsolatedTempRoot(['test', '-c', 'playwright.performance.config.cjs']),
    true,
  );
  assert.equal(
    _private.usesRunnerOwnedIsolatedTempRoot(['test', '-c', 'playwright.scan-performance.config.cjs']),
    true,
  );
  assert.equal(_private.usesRunnerOwnedIsolatedTempRoot(['test']), true);
  assert.equal(
    _private.usesRunnerOwnedIsolatedTempRoot(
      ['test', '-c', 'playwright.lastfm-auto-timezone.config.js'],
    ),
    true,
  );
  assert.equal(
    _private.usesRunnerOwnedIsolatedTempRoot(
      ['test', '-c', 'playwright.cover-rescan.config.js'],
    ),
    true,
  );
  assert.equal(
    _private.usesRunnerOwnedIsolatedTempRoot(
      ['test', '-c', 'playwright.non-album-rescan.config.js'],
    ),
    true,
  );
  assert.equal(
    _private.usesRunnerOwnedIsolatedTempRoot(
      ['test', '-c', 'playwright.synthetic-large-library.config.cjs'],
      { PLAYWRIGHT_ISOLATED_LIBRARY_APP: '1' },
    ),
    true,
  );
  assert.equal(
    _private.usesRunnerOwnedIsolatedTempRoot(
      ['test', '-c', 'playwright.synthetic-large-library.config.cjs'],
      {},
    ),
    true,
  );
  assert.equal(
    _private.usesRunnerOwnedIsolatedTempRoot(['test', '-c', 'playwright.unmanaged.config.cjs']),
    false,
  );
});

test('prepared performance profile sessions retain their caller-owned temp root', () => {
  const preparedSessionEnv = {
    ALBUM_HAVEN_PERFORMANCE_PROFILE_SESSION: '1',
    ALBUM_HAVEN_E2E_TEMP_ROOT: 'C:\\runner-temp\\prepared-performance-profile',
  };

  assert.equal(
    _private.usesRunnerOwnedIsolatedTempRoot(
      ['test', '-c', 'playwright.performance.config.cjs'],
      preparedSessionEnv,
    ),
    false,
  );
  assert.equal(
    _private.usesRunnerOwnedIsolatedTempRoot(
      ['test', '-c', 'playwright.scan-performance.config.cjs'],
      preparedSessionEnv,
    ),
    false,
  );
});

test('dedicated functional configs retain the managed isolated app contract', () => {
  for (const config of [
    'playwright.lastfm-auto-timezone.config.js',
    'playwright.cover-rescan.config.js',
    'playwright.non-album-rescan.config.js',
  ]) {
    assert.equal(
      _private.isManagedIsolatedLibraryConfig(['test', `--config=${config}`]),
      true,
      config,
    );
  }
  assert.equal(
    _private.isManagedIsolatedLibraryConfig(
      ['test', '--config=playwright.unmanaged.config.js'],
    ),
    false,
  );
});

test('resolvePlaywrightBrowsersPath preserves Playwright default when the repo-local cache is absent', () => {
  assert.equal(typeof _private.resolvePlaywrightBrowsersPath, 'function');
  const repoLocalBrowsersPath = path.join(
    'C:',
    'repo',
    'node_modules',
    '.cache',
    'ms-playwright',
  );

  const resolvedBrowsersPath = _private.resolvePlaywrightBrowsersPath({}, {
    defaultBrowsersPath: repoLocalBrowsersPath,
    existsSyncFn(candidatePath) {
      assert.equal(candidatePath, repoLocalBrowsersPath);
      return false;
    },
  });

  assert.equal(resolvedBrowsersPath, undefined);
});

test('resolveManagedWebServerPorts returns the complete managed port allocation', () => {
  assert.deepEqual(
    _private.resolveManagedWebServerPorts({
      servesRealApp: true,
      realAppPort: 5007,
      supportAppPort: 4173,
      managesSupportAppPort: true,
    }),
    [5007],
  );
  assert.deepEqual(
    _private.resolveManagedWebServerPorts({
      servesRealApp: false,
      supportAppPort: 4174,
      providerPort: 5174,
      managesSupportAppPort: true,
    }),
    [4174, 5174],
  );
  assert.deepEqual(
    _private.resolveManagedWebServerPorts({
      servesRealApp: false,
      supportAppPort: 4174,
      providerPort: 4176,
      managesSupportAppPort: true,
      managesProviderPort: false,
    }),
    [4174],
  );
  assert.deepEqual(
    _private.resolveManagedWebServerPorts({
      servesRealApp: false,
      supportAppPort: 4174,
      managesSupportAppPort: false,
    }),
    [],
  );
});

test('resolveRunTimeoutMs uses the longer functional wrapper default when no override is provided', () => {
  assert.equal(
    _private.resolveRunTimeoutMs(),
    3000000,
  );
});

test('resolveRunTimeoutMs preserves explicit wrapper timeout overrides', () => {
  assert.equal(
    _private.resolveRunTimeoutMs(180000),
    180000,
  );
});

test('shouldRetryManagedRealAppPortConflict retries one real-app startup failure with the known port-conflict message', () => {
  assert.equal(
    _private.shouldRetryManagedRealAppPortConflict(
      {
        exitCode: 1,
        combinedOutput: 'Error: http://127.0.0.1:5001/status is already used, make sure that nothing is running on the port/url or set reuseExistingServer:true in config.webServer.',
      },
      {
        managedPorts: [5001],
        attemptsRemaining: 1,
      },
    ),
    true,
  );
});

test('shouldRetryManagedRealAppPortConflict retries the Windows socket access bind failure once', () => {
  assert.equal(
    _private.shouldRetryManagedRealAppPortConflict(
      {
        exitCode: 1,
        combinedOutput: 'Error: Process from config.webServer was not able to start. Exit code: 1\nAn attempt was made to access a socket in a way forbidden by its access permissions',
      },
      {
        managedPorts: [5002],
        attemptsRemaining: 1,
      },
    ),
    true,
  );
});

test('shouldRetryManagedRealAppPortConflict retries WinError 10013 startup failures once', () => {
  assert.equal(
    _private.shouldRetryManagedRealAppPortConflict(
      {
        exitCode: 1,
        combinedOutput: 'OSError: [WinError 10013] An attempt was made to access a socket in a way forbidden by its access permissions',
      },
      {
        managedPorts: [5002],
        attemptsRemaining: 1,
      },
    ),
    true,
  );
});

test('shouldRetryManagedRealAppPortConflict retries Windows address-in-use 10048 startup failures once', () => {
  assert.equal(
    _private.shouldRetryManagedRealAppPortConflict(
      {
        exitCode: 1,
        combinedOutput: "OSError: [Errno 10048] error while attempting to bind on address ('127.0.0.1', 5101): [WinError 10048] Only one usage of each socket address is normally permitted",
      },
      {
        managedPorts: [5101],
        attemptsRemaining: 1,
      },
    ),
    true,
  );
});

test('shouldRetryManagedRealAppPortConflict does not retry after the one allowed retry was already spent', () => {
  assert.equal(
    _private.shouldRetryManagedRealAppPortConflict(
      {
        exitCode: 1,
        combinedOutput: 'Error: http://127.0.0.1:5001/status is already used, make sure that nothing is running on the port/url or set reuseExistingServer:true in config.webServer.',
      },
      {
        managedPorts: [5001],
        attemptsRemaining: 0,
      },
    ),
    false,
  );
});

test('shouldRetryManagedRealAppPortConflict ignores ordinary test failures', () => {
  assert.equal(
    _private.shouldRetryManagedRealAppPortConflict(
      {
        exitCode: 1,
        combinedOutput: '1 failed',
      },
      {
        managedPorts: [5001],
        attemptsRemaining: 1,
      },
    ),
    false,
  );
});

test('ensurePortReleased waits until the port is bindable, not just ownerless', async () => {
  let bindAttempts = 0;
  let sleepCalls = 0;

  const released = await _private.ensurePortReleased(5001, {
    timeoutMs: 1000,
    pollIntervalMs: 1,
    stablePollCount: 1,
    readPortOwningProcessesFn() {
      return [];
    },
    async probePortBindableFn() {
      bindAttempts += 1;
      return bindAttempts >= 3;
    },
    stopProcessTreeFn() {
      throw new Error('stopProcessTreeFn should not be called when the port has no owners');
    },
    async sleepFn() {
      sleepCalls += 1;
    },
  });

  assert.equal(released, true);
  assert.equal(bindAttempts, 3);
  assert.equal(sleepCalls, 2);
});

test('waitForPortReleased keeps owner enumeration for generic callers', async () => {
  let ownerProbeCalls = 0;
  let bindProbeCalls = 0;

  const released = await _private.waitForPortReleased(5002, {
    timeoutMs: 1000,
    pollIntervalMs: 1,
    stablePollCount: 1,
    readPortOwningProcessesFn() {
      ownerProbeCalls += 1;
      return [];
    },
    async probePortBindableFn() {
      bindProbeCalls += 1;
      return true;
    },
  });

  assert.equal(released, true);
  assert.equal(ownerProbeCalls, 1);
  assert.equal(bindProbeCalls, 1);
});

// A virtual clock for the port checks: sleepFn and Date.now share it, and the earliest sleeper wakes first, so checks
// that run at once take the longest one's time and checks one after the other take the sum.
async function runOnVirtualClock(t, start) {
  const originalDateNow = Date.now;
  let now = 0;
  const sleepers = [];
  Date.now = () => now;
  t.after(() => {
    Date.now = originalDateNow;
  });
  const sleepFn = (ms) => new Promise((resolve) => sleepers.push({ at: now + ms, resolve }));
  let settled = false;
  const outcome = start(sleepFn).then(
    (value) => ({ value }),
    (error) => ({ error }),
  ).finally(() => {
    settled = true;
  });
  while (!settled) {
    await new Promise((resolve) => setImmediate(resolve));
    if (settled || !sleepers.length) continue;
    sleepers.sort((left, right) => left.at - right.at);
    const next = sleepers.shift();
    now = next.at;
    next.resolve();
  }
  return { ...(await outcome), elapsedMs: now };
}

// Port 5201 is free at once; port 5202 stays owned for its first [busyPolls] polls (or always, with Infinity).
function portCheckOptions(sleepFn, { busyPolls }) {
  const polls = { 5201: 0, 5202: 0 };
  const stopped = [];
  return {
    polls,
    stopped,
    options: {
      timeoutMs: 15000,
      pollIntervalMs: 250,
      stablePollCount: 4,
      readPortOwningProcessesFn(port) {
        polls[port] += 1;
        return port === 5202 && polls[port] <= busyPolls ? [4242] : [];
      },
      async probePortBindableFn() {
        return true;
      },
      stopProcessTreeFn(pid) {
        stopped.push(pid);
      },
      sleepFn,
    },
  };
}

test('ensurePortsReleased checks both ports at once: the busy one blocks, and the wait is the longer one, not the sum', async (t) => {
  let check;
  const { value, error, elapsedMs } = await runOnVirtualClock(t, (sleepFn) => {
    check = portCheckOptions(sleepFn, { busyPolls: 5 });
    return _private.ensurePortsReleased([5201, 5202], check.options);
  });

  assert.equal(error, undefined);
  assert.equal(value, undefined);
  // Each port under the same rule: four stable polls, and the busy port's owner stopped on each busy poll.
  assert.deepEqual(check.polls, { 5201: 4, 5202: 9 });
  assert.deepEqual(check.stopped, [4242, 4242, 4242, 4242, 4242]);
  // The free port alone takes 3 sleeps (750 ms), the busy one 8 (2000 ms); one after the other would take 2750 ms.
  assert.equal(elapsedMs, 2000);
});

test('ensurePortsReleased waits for every port, then names the one that stayed busy', async (t) => {
  let check;
  const { error } = await runOnVirtualClock(t, (sleepFn) => {
    check = portCheckOptions(sleepFn, { busyPolls: Infinity });
    return _private.ensurePortsReleased([5201, 5202], check.options);
  });

  assert.match(error.message, /Managed port 5202 was not reusable before startup/);
  assert.doesNotMatch(error.message, /5201/);
  assert.equal(check.polls[5201], 4);
});

test('ensurePortsReleased names every port that stayed busy', async () => {
  await assert.rejects(
    _private.ensurePortsReleased([5301, 5302], {
      async ensurePortReleasedFn(port) {
        throw new Error(`Managed port ${port} was not reusable before startup after 15000 ms.`);
      },
    }),
    (error) => error instanceof AggregateError && /5301/.test(error.message) && /5302/.test(error.message),
  );
});

test('ensurePortReleased fails closed after readiness polling is exhausted so callers cannot ignore false', async (t) => {
  const originalDateNow = Date.now;
  let currentTimeMs = 0;
  Date.now = () => currentTimeMs;
  t.after(() => {
    Date.now = originalDateNow;
  });

  await assert.rejects(
    _private.ensurePortReleased(5101, {
      timeoutMs: 10,
      pollIntervalMs: 1,
      stablePollCount: 1,
      readPortOwningProcessesFn() {
        return [];
      },
      async probePortBindableFn() {
        return false;
      },
      stopProcessTreeFn() {
        throw new Error('stopProcessTreeFn should not be called when the port has no owners');
      },
      async sleepFn() {
        currentTimeMs = 11;
      },
    }),
    /port 5101.*not reusable before startup/i,
  );
});

test('runPlaywrightProcess lets managed real-app runs exit naturally after completion is observed', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const stdoutWrites = [];
  let stopCalls = 0;
  let reclaimCalls = 0;
  let waitCalls = 0;
  let spawnOptions;

  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.external-real-app.config.cjs'],
    {
      PLAYWRIGHT_SERVE_REAL_APP: '1',
      PLAYWRIGHT_REAL_APP_PORT: '5001',
      ALBUM_HAVEN_APP_DATABASE_URL: 'postgresql://album_haven_app@localhost/album_haven',
    },
    1000,
    {
      spawnFn(_command, _args, options) {
        spawnOptions = options;
        return child;
      },
      stopProcessTreeFn() {
        stopCalls += 1;
      },
      reclaimPortFn() {
        reclaimCalls += 1;
        return [];
      },
      waitForPortReleasedFn: async () => {
        waitCalls += 1;
        return true;
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: {
        write(text) {
          stdoutWrites.push(text);
        },
      },
      stderr: {
        write() {},
      },
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [synthetic-large-library] > tests/e2e/syntheticLargeLibrary/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const managedCompletionTimer = timerHarness.timers.find((timer) => timer.delay > 15000);
  assert.ok(managedCompletionTimer, 'expected a longer managed completion fallback timer');
  assert.equal(timerHarness.timers.filter((timer) => timer.delay === 1000).length, 1);
  assert.equal(spawnOptions.windowsHide, true);
  assert.equal(spawnOptions.env.PLAYWRIGHT_OPEN_PERFORMANCE_REPORT, '0');
  assert.equal(
    spawnOptions.env[_private.PLAYWRIGHT_FINAL_RESULT_NONCE_ENV],
    TEST_RESULT_NONCE,
  );

  assert.equal(stopCalls, 0);
  assert.equal(reclaimCalls, 0);
  assert.equal(waitCalls, 0);

  child.emit('exit', 0);
  const result = await runPromise;
  assert.equal(reclaimCalls, 1);
  assert.equal(result.exitCode, 0);
  assert.match(stdoutWrites.join(''), /1 passed/);
});

test('runPlaywrightProcess waits for close so stdout arriving after exit can authorize success', async () => {
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  let settled = false;
  const runPromise = _private.runPlaywrightProcess(
    ['test', '--config=custom.config.cjs'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  void runPromise.then(() => {
    settled = true;
  });

  child.emit('exit', 0);
  await Promise.resolve();
  assert.equal(settled, false);

  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  await Promise.resolve();
  assert.equal(settled, false);

  child.emit('close', 0);
  const result = await runPromise;
  assert.equal(result.exitCode, 0);
});

test('createPlaywrightResultNonce returns independent cryptographically sized run tokens', () => {
  const first = _private.createPlaywrightResultNonce();
  const second = _private.createPlaywrightResultNonce();
  assert.match(first, /^[a-f0-9]{64}$/);
  assert.match(second, /^[a-f0-9]{64}$/);
  assert.notEqual(first, second);
});

test('Playwright workers cannot see the parent-only final-result nonce', async () => {
  const repoRoot = path.resolve(__dirname, '..', '..');
  const configPath = path.join(repoRoot, 'playwright.config.js');
  const nonceEnv = _private.PLAYWRIGHT_FINAL_RESULT_NONCE_ENV;
  const previousNonce = process.env[nonceEnv];
  const privacyNonce = 'parent-only-privacy-test-nonce';

  try {
    process.env[nonceEnv] = privacyNonce;
    const { configLoader, ipc } = require('../../node_modules/playwright/lib/common/index.js');
    const fullConfig = await configLoader.loadConfigFromFile(configPath, {}, false);
    const workerConfigPayload = ipc.serializeConfig(fullConfig, true);

    assert.equal(process.env[nonceEnv], undefined);
    assert.equal(JSON.stringify(workerConfigPayload).includes(privacyNonce), false);

    const workerProbe = spawnSync(process.execPath, ['-e', `
      const config = require('./playwright.config.js');
      const nonceEnv = ${JSON.stringify(nonceEnv)};
      const reporter = config.reporter.find(([reporterPath]) =>
        String(reporterPath).includes('playwright-final-result-reporter.cjs')
      );
      process.stdout.write(JSON.stringify({
        envNonce: process.env[nonceEnv] || '',
        reporterNonce: reporter?.[1]?.nonce || '',
      }));
    `], {
      cwd: repoRoot,
      env: { ...process.env },
      encoding: 'utf8',
      windowsHide: true,
    });

    assert.equal(workerProbe.status, 0, workerProbe.stderr);
    assert.deepEqual(JSON.parse(workerProbe.stdout), {
      envNonce: '',
      reporterNonce: '',
    });
  } finally {
    if (previousNonce === undefined) {
      delete process.env[nonceEnv];
    } else {
      process.env[nonceEnv] = previousNonce;
    }
  }
});

test('resolvePlaywrightCompletionExitCode trusts the final structured failure over an earlier passing list result', () => {
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
Running 1 test using 1 worker

  ok 1 [idle-memory] > tests/e2e/specs/lastfmProductionPath.spec.js:1:1 > browser scenario (1.0s)

  1 failed

=== Playwright Summary ===
Overall: 0/1 passed
[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"${TEST_RESULT_NONCE}","status":"failed","total":1,"completed":1,"failed":1,"skipped":0,"errors":1}
`),
    1,
  );
});

test('resolvePlaywrightCompletionExitCode requires valid evidence and preserves the last authenticated result', () => {
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
Running 1 test using 1 worker
  ok 1 [idle-memory] > tests/e2e/specs/sample.spec.js:1:1 > sample (1.0s)
  1 passed (1.1s)
`),
    null,
  );
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":0,"failed":0,"skipped":0,"errors":0}
`),
    1,
  );
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
${PASS_FINAL_RESULT}
[album-haven-playwright-result] {"version":1,"status":"passed"
`, { expectedNonce: TEST_RESULT_NONCE }),
    0,
  );
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
${PASS_FINAL_RESULT}
[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"wrong-nonce","status":"failed","total":1,"completed":1,"failed":1,"skipped":0,"errors":1}
`, { expectedNonce: TEST_RESULT_NONCE }),
    0,
  );
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
${PASS_FINAL_RESULT}
[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"${TEST_RESULT_NONCE}","status":"failed","total":1,"completed":2,"failed":1,"skipped":0,"errors":1}
`, { expectedNonce: TEST_RESULT_NONCE }),
    0,
  );
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
${PASS_FINAL_RESULT}
[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"${TEST_RESULT_NONCE}","status":"failed","total":2,"completed":1,"failed":1,"skipped":1,"errors":1}
`, { expectedNonce: TEST_RESULT_NONCE }),
    0,
  );
});

test('run-error latches failure without starting cleanup or cancelling the hard timeout', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let reclaimCalls = 0;
  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'],
    {},
    1000,
    {
      spawnFn: () => child,
      reclaimPortFn() { reclaimCalls += 1; return []; },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  const hardTimeout = timerHarness.timers.find((timer) => timer.delay === 1000);
  child.stdout.emit('data', Buffer.from(
    `[album-haven-playwright-result] {"version":1,"phase":"run-error","nonce":"${TEST_RESULT_NONCE}","status":"failed","total":1,"completed":0,"failed":0,"skipped":0,"errors":1}\n`,
  ));
  assert.equal(reclaimCalls, 0);
  assert.equal(hardTimeout.cleared, false);
  assert.equal(timerHarness.timers.filter((timer) => timer.delay === 15000).length, 0);
  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  child.emit('exit', 0);
  assert.equal((await runPromise).exitCode, 1);
});

test('every authenticated terminal non-pass status immediately latches process failure', async () => {
  const terminalCases = [
    { phase: 'run-error', status: 'failed' },
    { phase: 'tests-complete', status: 'failed' },
    { phase: 'run-final', status: 'failed' },
    { phase: 'run-final', status: 'timedout' },
    { phase: 'run-final', status: 'interrupted' },
  ];
  for (const { phase, status } of terminalCases) {
    const child = createFakeChildProcess();
    const timerHarness = createTimerHarness();
    const processObject = { exitCode: null };
    const stderrWrites = [];
    const runPromise = runPlaywrightProcessWithGeneratedNonce(
      ['test', '--config=custom.config.cjs'],
      {},
      1000,
      {
        resultNonce: TEST_RESULT_NONCE,
        processObject,
        spawnFn: () => child,
        reclaimPortFn: () => [],
        setTimeoutFn: timerHarness.setTimeoutFn,
        clearTimeoutFn: timerHarness.clearTimeoutFn,
        stdout: { write() {} },
        stderr: { write(text) { stderrWrites.push(text); } },
      },
    );
    child.stdout.emit('data', Buffer.from(
      `[album-haven-playwright-result] {"version":1,"phase":"${phase}","nonce":"${TEST_RESULT_NONCE}","status":"${status}","total":1,"completed":1,"failed":1,"skipped":0,"errors":0}\n`,
    ));
    assert.equal(processObject.exitCode, 1, `${phase}:${status}`);
    assert.match(stderrWrites.join(''), new RegExp(`"status":"${status}"`));
    child.emit('exit', 0);
    const result = await runPromise;
    assert.equal(result.exitCode, 1, `${phase}:${status}`);
    assert.equal(
      _private.finalizeMainResult(
        { exitCode: 0, lifecycle: result.lifecycle },
        { processObject, stderr: { write() {} } },
      ),
      1,
      `${phase}:${status}`,
    );
    assert.equal(processObject.exitCode, 1, `${phase}:${status}`);
  }
});

test('wrong-nonce terminal failure cannot latch the runner process', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const processObject = { exitCode: null };
  const runPromise = runPlaywrightProcessWithGeneratedNonce(
    ['test', '--config=custom.config.cjs'],
    {},
    1000,
    {
      resultNonce: TEST_RESULT_NONCE,
      processObject,
      spawnFn: () => child,
      reclaimPortFn: () => [],
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  child.stdout.emit('data', Buffer.from(
    '[album-haven-playwright-result] '
    + '{"version":1,"phase":"run-final","nonce":"wrong-nonce","status":"interrupted",'
    + '"total":1,"completed":1,"failed":1,"skipped":0,"errors":0}\n',
  ));
  assert.equal(processObject.exitCode, null);
  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  child.emit('exit', 0);
  assert.equal((await runPromise).exitCode, 0);
  assert.equal(processObject.exitCode, null);
});

test('run-final cancels tests-complete grace but lets late webServer output and natural child close precede owned cleanup', async () => {
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  let reclaimCalls = 0;
  let settled = false;
  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'], {}, 1000, {
      spawnFn: () => child,
      reclaimPortFn() { reclaimCalls += 1; return []; },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} }, stderr: { write() {} },
    },
  );
  void runPromise.then(() => { settled = true; });
  const testsComplete = `[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}\n`;
  child.stdout.emit('data', Buffer.from(testsComplete));
  const grace = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(grace);
  assert.equal(reclaimCalls, 0);
  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  await Promise.resolve();
  assert.equal(grace.cleared, true);
  assert.equal(reclaimCalls, 0);
  assert.equal(settled, false);
  assert.equal(
    timerHarness.timers.some((timer) => (
      timer.delay === 45000 && timer !== grace && timer.cleared === false
    )),
    false,
  );
  assert.equal(timerHarness.timers.find((timer) => timer.delay === 1000).cleared, false);

  child.stderr.emit('data', Buffer.from('[WebServer] shutdown hydration log after run-final\n'));
  child.emit('exit', 0);
  await Promise.resolve();
  assert.equal(reclaimCalls, 0);
  assert.equal(settled, false);

  child.emit('close', 0);
  const result = await runPromise;
  assert.equal(reclaimCalls, 2);
  assert.equal(result.exitCode, 0);
  assert.match(result.combinedOutput, /shutdown hydration log after run-final/);
});

test('tests-complete cleanup starts a bounded wait for authenticated run-final', async () => {
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'],
    {},
    60000,
    {
      spawnFn: () => child,
      reclaimPortFn() { return []; },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  const testsComplete = `[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}\n`;

  child.stdout.emit('data', Buffer.from(testsComplete));
  const cleanupGrace = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(cleanupGrace);
  await cleanupGrace.fn();
  await Promise.resolve();
  const finalResultTimer = timerHarness.timers.find((timer) => (
    timer.delay === 45000 && timer !== cleanupGrace
  ));
  assert.ok(finalResultTimer, 'cleanup completion must bound the wait for run-final');

  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  await Promise.resolve();
  await Promise.resolve();
  const closeTimer = timerHarness.timers.find((timer) => (
    timer.delay === 45000 && timer !== cleanupGrace && timer !== finalResultTimer
  ));
  assert.ok(closeTimer, 'authenticated run-final must start the bounded child-close timer');
  assert.equal(cleanupGrace.cleared, true);
  assert.equal(finalResultTimer.cleared, true);
  assert.equal(closeTimer.cleared, false);

  child.emit('exit', 0, null);
  child.emit('close', 0, null);
  const result = await runPromise;
  assert.equal(result.exitCode, 0);
  assert.equal(closeTimer.cleared, true);
});

test('tests-complete cleanup stops the managed shell launch root after Python releases its ports', async () => {
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  const serviceOwner = { pid: 2468, creationIdentity: 'service-start' };
  const shellRoot = { pid: 2357, creationIdentity: 'shell-start' };
  const stopped = [];
  const waitedFor = [];
  let portSnapshotCalls = 0;
  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'],
    {},
    60000,
    {
      spawnFn: () => child,
      readProcessTreeIdentitiesFn: () => [
        { pid: child.pid, creationIdentity: 'cli-start', parentPid: 0, depth: 0 },
        { ...shellRoot, parentPid: child.pid, depth: 1 },
        { ...serviceOwner, parentPid: shellRoot.pid, depth: 2 },
      ],
      readPortOwningProcessIdentitiesFn() {
        portSnapshotCalls += 1;
        return [serviceOwner];
      },
      readProcessCreationIdentityFn(pid) {
        return new Map([
          [shellRoot.pid, shellRoot.creationIdentity],
          [serviceOwner.pid, serviceOwner.creationIdentity],
        ]).get(pid) || null;
      },
      stopProcessTreeFn(pid, options) {
        stopped.push({ pid, options });
      },
      reclaimPortFn() {
        return [];
      },
      async waitForReclaimedProcessesExitedFn(owners) {
        waitedFor.push(...owners);
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  const testsComplete = `[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}\n`;

  child.stdout.emit('data', Buffer.from(testsComplete));
  assert.equal(portSnapshotCalls, 2);
  const cleanupGrace = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(cleanupGrace);
  await cleanupGrace.fn();
  await Promise.resolve();

  assert.deepEqual(stopped, [{
    pid: shellRoot.pid,
    options: { expectedCreationIdentity: shellRoot.creationIdentity },
  }]);
  assert.deepEqual(waitedFor, [shellRoot, serviceOwner]);
  assert.equal(stopped.some(({ pid }) => pid === child.pid), false);

  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  child.emit('exit', 0, null);
  child.emit('close', 0, null);
  assert.equal((await runPromise).exitCode, 0);
});

for (const snapshotFailure of [false, true]) test(`tests-complete without run-final fails on the short finalization deadline (snapshotFailure=${snapshotFailure})`, async () => {
  const lifecycleEvents = [];
  let elapsedClock = 1000;
  const snapshotOptions = [];
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  const serviceOwner = { pid: 2468, creationIdentity: 'service-start' };
  const shellRoot = { pid: 2357, creationIdentity: 'shell-start' };
  const stopped = [];
  const stderrWrites = [];
  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'],
    {},
    600000,
    {
      spawnFn: () => child,
      nowFn: () => elapsedClock,
      processObject: { pid: process.pid, exitCode: null },
      readProcessTreeIdentitiesFn: (_pid, options) => {
        snapshotOptions.push(options);
        if (options?.timeoutMs && snapshotFailure) throw new Error('/private/snapshot --token=fixture-secret');
        return [
          { pid: child.pid, creationIdentity: 'cli-start', processName: 'node', parentPid: 0, depth: 0 },
          { ...shellRoot, processName: '/private/custom-shell', commandLine: '--token=fixture-secret', parentPid: child.pid, depth: 1 },
          { ...serviceOwner, processName: 'python', parentPid: shellRoot.pid, depth: 2 },
        ].map(owner => options?.timeoutMs && owner.pid === serviceOwner.pid
          ? { ...owner, creationIdentity: 'replacement-process' } : owner);
      },
      readPortOwningProcessIdentitiesFn: () => [serviceOwner],
      readProcessCreationIdentityFn(pid) {
        return pid === shellRoot.pid ? shellRoot.creationIdentity : null;
      },
      stopProcessTreeFn(pid) {
        lifecycleEvents.push({ type: 'stop', pid });
        stopped.push(pid);
      },
      reclaimPortFn: () => [],
      waitForReclaimedProcessesExitedFn: async () => {},
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write(text) { lifecycleEvents.push({ type: 'stderr', text }); stderrWrites.push(text); } },
    },
  );
  const testsComplete = `[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}\n`;

  child.stdout.emit('data', Buffer.from(testsComplete));
  const cleanupGrace = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(cleanupGrace);
  await cleanupGrace.fn();
  await Promise.resolve();
  assert.deepEqual(stopped, [shellRoot.pid], 'launch-root teardown must precede the run-final deadline');
  const finalResultTimer = timerHarness.timers.find((timer) => (
    timer.delay === 45000 && timer !== cleanupGrace && timer.cleared === false
  ));
  assert.ok(finalResultTimer, 'expected a short deadline instead of the 600-second run timeout');

  elapsedClock = 61000;
  await finalResultTimer.fn();
  const result = await runPromise;
  const diagnosticIndex = lifecycleEvents.findIndex(event => event.text?.startsWith('[playwright-wrapper-finalization-diagnostic] '));
  const killIndex = lifecycleEvents.findIndex(event => event.type === 'stop' && event.pid === child.pid);
  assert.ok(diagnosticIndex >= 0 && diagnosticIndex < killIndex, 'capture owned processes before terminating the Playwright child');
  const diagnostic = JSON.parse(lifecycleEvents[diagnosticIndex].text.split('] ')[1]);
  assert.equal(diagnostic.reason, 'missing-run-final');
  assert.equal(diagnostic.phase, 'tests-complete');
  assert.equal(diagnostic.elapsedMs, 60000);
  assert.deepEqual(snapshotOptions.at(-1), { timeoutMs: 5000 });
  assert.deepEqual(diagnostic.processes.find(owner => owner.pid === child.pid), {
    pid: child.pid, parentPid: process.pid, executable: 'node', role: 'playwright-cli', liveness: snapshotFailure ? 'unknown' : 'alive',
  });
  assert.equal(diagnostic.processes.find(owner => owner.pid === serviceOwner.pid).liveness, snapshotFailure ? 'unknown' : 'identity-changed');
  assert.equal(diagnostic.processes.find(owner => owner.pid === shellRoot.pid).executable, 'other');
  assert.deepEqual(diagnostic.snapshotError, snapshotFailure ? { name: 'Error' } : null);
  assert.doesNotMatch(lifecycleEvents[diagnosticIndex].text, /private|fixture-secret|commandLine|creationIdentity/);
  assert.ok(result.combinedOutput.includes(lifecycleEvents[diagnosticIndex].text));
  assert.equal(result.exitCode, 1);
  assert.deepEqual(stopped, [shellRoot.pid, child.pid]);
  assert.match(stderrWrites.join(''), /\[playwright-wrapper-diagnostic\]/);
  assert.match(stderrWrites.join(''), /"reason":"wrapper-child-lifecycle-mismatch"/);
  assert.match(stderrWrites.join(''), /"stopReason":"finalization-timeout"/);
  assert.match(result.combinedOutput, /\[playwright-wrapper-diagnostic\]/);
});

test('releaseOrphanedCrashpadHandlers stops only orphaned crashpad handlers under the run root', () => {
  const root = path.resolve('C:/temp/album-haven-e2e-abc123');
  const longRoot = 'C:/Users/runneradmin/AppData/Local/Temp/album-haven-e2e-abc123';
  const handler = (pid, parentAlive, args, creationIdentity = `start-${pid}`) => ({
    pid, parentAlive, creationIdentity, commandLine: `chrome.exe --type=crashpad-handler ${args}`,
  });
  const stopped = [];
  const released = _private.releaseOrphanedCrashpadHandlers(root, {
    realpathFn: () => longRoot,
    readCrashpadHandlersFn: () => [
      handler(11, false, `"--database=${root}\\playwright_chromiumdev_profile-x\\Crashpad"`),
      handler(12, false, `--user-data-dir=${longRoot.toUpperCase()}/playwright_chromiumdev_profile-y`),
      handler(21, true, `--database=${root}\\playwright_chromiumdev_profile-z\\Crashpad`),
      handler(22, false, '--database=C:\\temp\\album-haven-e2e-other1\\Crashpad'),
      handler(23, false, `--database=${root}0\\Crashpad`),
      handler(24, false, `--database=${root}\\Crashpad`, ''),
      handler(25, undefined, `--database=${root}\\Crashpad`),
      { pid: 26, parentAlive: false, creationIdentity: 'start-26', commandLine: `chrome.exe --type=renderer --user-data-dir=${root}\\p` },
    ],
    stopProcessTreeFn(pid, options) {
      stopped.push({ pid, options });
    },
  });

  assert.deepEqual(released, [11, 12]);
  assert.deepEqual(stopped, [
    { pid: 11, options: { expectedCreationIdentity: 'start-11' } },
    { pid: 12, options: { expectedCreationIdentity: 'start-12' } },
  ]);
});

function startCrashpadReleaseRun({ releaseFn, platform = 'win32', ownedTempRoot = 'C:/temp/album-haven-e2e-run001' } = {}) {
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  const events = [];
  const spawnOptions = [];
  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'],
    {},
    600000,
    {
      ownedTempRoot,
      spawnFn: (_command, _args, options) => {
        spawnOptions.push(options);
        return child;
      },
      processObject: { pid: process.pid, exitCode: null, platform },
      releaseOrphanedCrashpadHandlersFn(root) {
        events.push({ type: 'release', root });
        return releaseFn(root);
      },
      readProcessTreeIdentitiesFn: () => [],
      readPortOwningProcessIdentitiesFn: () => [],
      readProcessCreationIdentityFn: () => null,
      stopProcessTreeFn(pid) {
        events.push({ type: 'stop', pid });
      },
      reclaimPortFn: () => [],
      waitForReclaimedProcessesExitedFn: async () => {},
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write(text) { events.push({ type: 'stderr', text }); } },
    },
  );
  const releaseTimers = () => timerHarness.timers.filter((timer) => timer.delay === 5000);
  const emitTestsComplete = () => child.stdout.emit('data', Buffer.from(
    `[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}\n`,
  ));
  return { child, timerHarness, events, spawnOptions, runPromise, releaseTimers, emitTestsComplete };
}

test('an orphaned crashpad handler of this run is released after tests-complete and the run passes', async () => {
  const ownedTempRoot = path.resolve('C:/temp/album-haven-e2e-run001');
  const run = startCrashpadReleaseRun({
    ownedTempRoot,
    releaseFn() {
      // Releasing the orphan closes the inherited pipe; Playwright then finishes normally.
      setImmediate(() => {
        run.child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
        run.child.emit('exit', 0, null);
        run.child.emit('close', 0, null);
      });
      return [9101, 9102];
    },
  });

  assert.equal(run.spawnOptions[0].env.TEMP, ownedTempRoot);
  assert.equal(run.spawnOptions[0].env.TMP, ownedTempRoot);
  assert.deepEqual(run.releaseTimers(), [], 'nothing may be released before tests-complete');
  run.emitTestsComplete();
  run.emitTestsComplete();
  assert.equal(run.releaseTimers().length, 1);
  assert.deepEqual(run.events, []);
  run.releaseTimers()[0].fn();

  const result = await run.runPromise;
  assert.deepEqual(run.events.filter((event) => event.type === 'release'), [{ type: 'release', root: ownedTempRoot }]);
  const diagnostic = run.events.find((event) => event.text?.startsWith('[playwright-wrapper-crashpad-release] '));
  assert.deepEqual(JSON.parse(diagnostic.text.split('] ')[1]), { released: 2, pids: [9101, 9102] });
  assert.doesNotMatch(diagnostic.text, /temp|album-haven-e2e/i);
  assert.equal(result.exitCode, 0);
  assert.equal(result.lifecycle.exitReason, 'authoritative-pass');
  assert.equal(run.events.some((event) => event.type === 'stop'), false);
});

for (const scenario of ['non-windows', 'no-owned-root', 'child-closed-first']) test(`crashpad release does not run (${scenario})`, async () => {
  const run = startCrashpadReleaseRun({
    platform: scenario === 'non-windows' ? 'linux' : 'win32',
    ownedTempRoot: scenario === 'no-owned-root' ? '' : 'C:/temp/album-haven-e2e-run001',
    releaseFn: () => assert.fail('release must not run'),
  });
  if (scenario === 'no-owned-root') assert.equal(run.spawnOptions[0].env.TEMP, undefined);
  run.emitTestsComplete();
  run.child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  run.child.emit('exit', 0, null);
  run.child.emit('close', 0, null);
  const result = await run.runPromise;
  for (const timer of run.releaseTimers()) {
    assert.equal(timer.cleared, true);
    timer.fn();
  }
  assert.equal(result.exitCode, 0);
  assert.equal(run.events.some((event) => event.type === 'release'), false);
});

test('a failed crashpad release falls back to the finalization-timeout failure', async () => {
  const run = startCrashpadReleaseRun({
    releaseFn() {
      throw new Error('C:/private/music --token=fixture-secret');
    },
  });
  run.emitTestsComplete();
  run.releaseTimers()[0].fn();
  const diagnostic = run.events.find((event) => event.text?.startsWith('[playwright-wrapper-crashpad-release] '));
  assert.deepEqual(JSON.parse(diagnostic.text.split('] ')[1]), { released: 0, error: { name: 'Error' } });
  assert.doesNotMatch(diagnostic.text, /private|fixture-secret/);

  await run.timerHarness.timers.find((timer) => timer.delay === 15000).fn();
  await Promise.resolve();
  const finalizationTimer = run.timerHarness.timers.find((timer) => timer.delay === 45000 && !timer.cleared);
  assert.ok(finalizationTimer);
  await finalizationTimer.fn();
  const result = await run.runPromise;
  const stderrText = run.events.map((event) => event.text || '').join('');
  assert.equal(result.exitCode, 1);
  assert.match(stderrText, /"reason":"missing-run-final"/);
  assert.match(stderrText, /"stopReason":"finalization-timeout"/);
  assert.deepEqual(run.events.filter((event) => event.type === 'stop'), [{ type: 'stop', pid: run.child.pid }]);
});

test('recorded managed service PID reuse never stops the replacement process', async () => {
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  const recordedOwner = { pid: 2468, creationIdentity: 'original-start' };
  const shellRoot = { pid: 2357, creationIdentity: 'shell-start' };
  const stopped = [];
  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'],
    {},
    60000,
    {
      spawnFn: () => child,
      readProcessTreeIdentitiesFn: () => [
        { pid: child.pid, creationIdentity: 'cli-start', parentPid: 0, depth: 0 },
        { ...shellRoot, parentPid: child.pid, depth: 1 },
        { ...recordedOwner, parentPid: shellRoot.pid, depth: 2 },
      ],
      readPortOwningProcessIdentitiesFn: () => [recordedOwner],
      readProcessCreationIdentityFn: () => 'replacement-start',
      stopProcessTreeFn(pid) {
        stopped.push(pid);
      },
      reclaimPortFn: () => [],
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  const testsComplete = `[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}\n`;

  child.stdout.emit('data', Buffer.from(testsComplete));
  const cleanupGrace = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(cleanupGrace);
  await cleanupGrace.fn();
  await Promise.resolve();
  assert.deepEqual(stopped, []);

  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  child.emit('exit', 0, null);
  child.emit('close', 0, null);
  assert.equal((await runPromise).exitCode, 0);
  assert.deepEqual(stopped, []);
});

test('authoritative pass mismatch reports child lifecycle and cleanup diagnostics', async () => {
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  const stderrWrites = [];
  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'], {}, 1000, {
      spawnFn: () => child,
      reclaimPortFn() { return []; },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write(text) { stderrWrites.push(text); } },
    },
  );

  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  child.emit('exit', null, 'SIGTERM');
  child.emit('close', null, 'SIGTERM');
  const result = await runPromise;

  assert.equal(result.exitCode, 1);
  const diagnostic = stderrWrites.join('');
  assert.match(diagnostic, /\[playwright-wrapper-diagnostic\]/);
  assert.match(diagnostic, /"childExitCode":null/);
  assert.match(diagnostic, /"childExitSignal":"SIGTERM"/);
  assert.match(diagnostic, /"childCloseCode":null/);
  assert.match(diagnostic, /"childCloseSignal":"SIGTERM"/);
  assert.match(diagnostic, /"stopReason":"none"/);
  assert.match(diagnostic, /"cleanupOutcome":"completed"/);
  assert.match(result.combinedOutput, /\[playwright-wrapper-diagnostic\]/);
});

test('run-final preserves the tests-complete ownership snapshot when the exiting child cannot be resnapshotted', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const owner = { pid: child.pid, creationIdentity: 'captured-owner', depth: 0 };
  const reclaimOptions = [];
  let snapshotCalls = 0;
  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'], {}, 1000, {
      spawnFn: () => child,
      readProcessTreeIdentitiesFn() {
        snapshotCalls += 1;
        if (snapshotCalls === 1) return [owner];
        throw new Error('child already exited');
      },
      reclaimPortFn(_port, options) {
        reclaimOptions.push(options);
        return [];
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} }, stderr: { write() {} },
    },
  );
  const testsComplete = `[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}\n`;
  child.stdout.emit('data', Buffer.from(testsComplete));
  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  await Promise.resolve();
  assert.equal(snapshotCalls, 2);
  assert.equal(reclaimOptions.length, 0);
  child.emit('exit', 0);
  assert.equal((await runPromise).exitCode, 0);
  assert.equal(reclaimOptions.length, 2);
  assert.deepEqual(reclaimOptions[0].allowedOwners, [owner]);
});

test('a slow completion snapshot neither stops the output relay nor reaches cleanup before it settles', async () => {
  // Windows Contract job 153540725266: a synchronous PowerShell snapshot at tests-complete held the
  // wrapper's event loop past its own run timeout, so run-final was never relayed.
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const owner = { pid: child.pid, creationIdentity: 'captured-owner', depth: 0 };
  const pendingSnapshots = [];
  const reclaimOptions = [];
  const relayed = [];
  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'], {}, 1000, {
      spawnFn: () => child,
      readProcessTreeIdentitiesFn() {
        return new Promise((resolve) => pendingSnapshots.push(resolve));
      },
      reclaimPortFn(_port, options) {
        reclaimOptions.push(options);
        return [];
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write(text) { relayed.push(String(text)); } }, stderr: { write() {} },
    },
  );
  const testsComplete = `[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}\n`;
  child.stdout.emit('data', Buffer.from(testsComplete));
  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  assert.equal(pendingSnapshots.length, 2, 'each completion phase starts its snapshot at once');
  assert.match(relayed.join(''), /"phase":"run-final"/);
  child.emit('exit', 0);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(reclaimOptions.length, 0, 'port cleanup waits for the pending snapshots');
  pendingSnapshots[0]([owner]);
  pendingSnapshots[1]([]);
  assert.equal((await runPromise).exitCode, 0);
  assert.ok(reclaimOptions.length > 0);
  assert.ok(reclaimOptions.every((options) => options.allowedOwners.length === 1
    && options.allowedOwners[0] === owner));
});

function startCompletionSnapshotRun({ env = {}, readOwnersFn = () => [], ...options } = {}) {
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  const snapshots = [];
  const run = { child, timerHarness, snapshots, stopped: [], stderr: '' };
  run.promise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'], env, 600000, {
      spawnFn: () => child,
      readProcessTreeIdentitiesFn: (_pid, snapshotOptions) => {
        // The finalization diagnostic reads the current tree itself, synchronously and with its own bound.
        if (snapshotOptions?.timeoutMs) return [];
        return new Promise((resolve, reject) => {
          snapshots.push({ resolve, reject, signal: snapshotOptions?.signal });
        });
      },
      readPortOwningProcessIdentitiesFn: readOwnersFn,
      readProcessCreationIdentityFn: () => 'other-start',
      stopProcessTreeFn: (pid) => { run.stopped.push(pid); },
      reclaimPortFn: (port, reclaimOptions) => _private.reclaimPort(port, {
        ...reclaimOptions,
        readPortOwningProcessIdentitiesFn: readOwnersFn,
        readProcessCreationIdentityFn: () => 'other-start',
        stopProcessTreeFn: (pid) => { run.stopped.push(pid); },
      }),
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write(text) { run.stderr += text; } },
      ...options,
    },
  );
  run.completeTests = () => {
    child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT.replace('run-final', 'tests-complete')}\n`));
    child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  };
  run.closeChild = () => {
    child.emit('exit', 0, null);
    child.emit('close', 0, null);
  };
  return run;
}

const snapshotTimeout = () => Object.assign(new Error('powershell.exe timed out after 15000 ms'), { code: 'ETIMEDOUT' });

test('a run-final snapshot that fails before the tests-complete one settles does not end the wrapper', async () => {
  // Performance job 158890827483: both snapshots timed out, and a rejection nobody handled yet
  // ended the wrapper after its only test had passed.
  const run = startCompletionSnapshotRun();
  run.completeTests();
  assert.equal(run.snapshots.length, 2);
  const unhandled = [];
  const onUnhandled = (error) => unhandled.push(error.message);
  process.on('unhandledRejection', onUnhandled);
  try {
    run.snapshots[1].reject(snapshotTimeout());
    await new Promise((resolve) => setImmediate(resolve));
    run.snapshots[0].reject(snapshotTimeout());
    run.closeChild();
    assert.equal((await run.promise).exitCode, 0);
    await new Promise((resolve) => setImmediate(resolve));
  } finally {
    process.off('unhandledRejection', onUnhandled);
  }
  assert.deepEqual(unhandled, []);
  assert.equal(run.stderr.match(/\[playwright-wrapper-snapshot-unavailable\] /g)?.length, 2);
  assert.deepEqual(run.stopped, []);
});

test('a clean exit without managed ports does not wait for the completion snapshots and ends them', async () => {
  const run = startCompletionSnapshotRun({ env: { [_private.MANAGED_ISOLATED_APP_ENV]: '1' } });
  run.completeTests();
  run.closeChild();
  const result = await Promise.race([
    run.promise,
    new Promise((resolve) => setTimeout(() => resolve('still waiting for the snapshots'), 1000)),
  ]);
  assert.equal(result.exitCode, 0, String(result));
  assert.deepEqual(run.snapshots.map(({ signal }) => signal.aborted), [true, true]);
  for (const snapshot of run.snapshots) snapshot.reject(new Error('aborted'));
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(run.stderr, '', 'a snapshot the finished run ended is not a failure');
});

test('without managed ports a child that never closes still waits for its snapshot and is reported', async () => {
  const run = startCompletionSnapshotRun({ env: { [_private.MANAGED_ISOLATED_APP_ENV]: '1' } });
  run.completeTests();
  await new Promise((resolve) => setImmediate(resolve));
  const finalization = run.timerHarness.timers.find((timer) => timer.delay === 45000 && !timer.cleared);
  finalization.fn();
  await new Promise((resolve) => setImmediate(resolve));
  assert.doesNotMatch(run.stderr, /finalization-diagnostic/);
  const leftBehind = { pid: 5151, creationIdentity: 'browser-start', parentPid: run.child.pid, processName: 'chrome', depth: 1 };
  run.snapshots[0].resolve([leftBehind]);
  run.snapshots[1].reject(snapshotTimeout());
  await new Promise((resolve) => setImmediate(resolve));
  assert.match(run.stderr, /\[playwright-wrapper-finalization-diagnostic\] .*"pid":5151/);
  assert.deepEqual(run.stopped, [run.child.pid]);
  assert.equal((await run.promise).exitCode, 1);
});

test('a port owner no snapshot could identify is reported and never stopped', async () => {
  const run = startCompletionSnapshotRun({
    env: { PLAYWRIGHT_PORT: '4999' },
    readOwnersFn: (port) => (port === 4999 ? [{ pid: 6161, creationIdentity: 'other-start' }] : []),
  });
  run.completeTests();
  for (const snapshot of run.snapshots) snapshot.reject(snapshotTimeout());
  run.closeChild();
  assert.equal((await run.promise).exitCode, 0);
  assert.deepEqual(run.stopped, []);
  assert.match(run.stderr, /\[playwright-wrapper-port-owner-unidentified\] {"port":4999,"pid":6161}\n/);
});

test('runCommandAsync ends its own process when its signal aborts', async () => {
  const controller = new AbortController();
  const pending = _private.runCommandAsync(process.execPath, ['-e', 'setTimeout(() => {}, 30000)'], {
    timeout: 20000, signal: controller.signal,
  });
  controller.abort();
  const result = await pending;
  assert.equal(result.error?.name, 'AbortError');
  assert.notEqual(result.status, 0);
});

test('readProcessTreeIdentitiesAsync reads the snapshot without blocking and keeps its bound', async () => {
  const calls = [];
  const owners = await _private.readProcessTreeIdentitiesAsync(4242, {
    runCommandFn: async (command, args, options) => {
      calls.push({ command, options });
      return { status: 0, stdout: JSON.stringify([{ pid: 4242, parentPid: 0, processName: 'node', creationIdentity: '1', depth: 0 }]) };
    },
  });
  assert.deepEqual(owners.map(({ pid }) => pid), [4242]);
  assert.match(calls[0].command, /powershell\.exe$/i);
  assert.equal(calls[0].options.timeout, 15000);
  await assert.rejects(
    _private.readProcessTreeIdentitiesAsync(4242, { runCommandFn: async () => ({ status: 1, stderr: 'denied' }) }),
    /Failed to snapshot process tree 4242: denied/,
  );

  const started = Date.now();
  const timedOut = await _private.runCommandAsync(process.execPath, ['-e', 'setTimeout(() => {}, 30000)'], { timeout: 200 });
  assert.equal(timedOut.error?.code, 'ETIMEDOUT');
  assert.ok(Date.now() - started < 10000);
  const completed = await _private.runCommandAsync(process.execPath, ['-e', 'process.stdout.write("ok"); process.exit(3)']);
  assert.deepEqual([completed.status, completed.stdout, completed.error], [3, 'ok', null]);
});

test('resolvePlaywrightCompletionExitCode accepts an authoritative final pass after retry and setup output', () => {
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
Running 1 test using 1 worker
  x 1 [idle-memory] > tests/e2e/specs/sample.spec.js:1:1 > sample (1.0s)
Retry #1
  ok 2 [idle-memory] > tests/e2e/specs/sample.spec.js:1:1 > sample (1.0s)
[WebServer] setup output that is not a test result
[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}
`),
    0,
  );
});

test('resolvePlaywrightCompletionExitCode accepts a successful list-only result without executing tests', () => {
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(`
[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":3,"completed":0,"failed":0,"skipped":0,"errors":0}
`, { listOnly: true }),
    0,
  );
});

test('a tests-complete pass can trigger cleanup but cannot authorize success before run-final', () => {
  const output = '[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"expected-nonce","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}';
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(output, { expectedNonce: 'expected-nonce' }),
    null,
  );
});

test('a static or wrong-nonce structured marker cannot spoof Playwright success', () => {
  const output = '[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"attacker-nonce","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}';
  assert.equal(
    _private.resolvePlaywrightCompletionExitCode(output, { expectedNonce: 'expected-nonce' }),
    null,
  );
});

test('runPlaywrightProcess fails closed when a zero-exit child omits the structured final result', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const runPromise = _private.runPlaywrightProcess(
    ['test', '--config=custom.config.cjs'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  child.stdout.emit('data', Buffer.from('Running 1 test using 1 worker\n  1 passed (1.1s)\n'));
  child.emit('exit', 0);

  const result = await runPromise;
  assert.equal(result.exitCode, 1);
  assert.equal(timerHarness.timers.some((timer) => timer.delay === 15000), false);
});

test('runPlaywrightProcess assembles the final stdout result across chunks without stderr interleaving drift', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const runPromise = _private.runPlaywrightProcess(
    ['test', '--config=custom.config.cjs'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {},
      reclaimPortFn() {
        return [];
      },
      waitForPortReleasedFn: async () => true,
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  const marker = `[album-haven-playwright-result] {"version":1,"phase":"run-final","nonce":"${TEST_RESULT_NONCE}","status":"failed","total":1,"completed":1,"failed":1,"skipped":0,"errors":1}\n`;
  const splitAt = Math.floor(marker.length / 2);
  child.stdout.emit('data', Buffer.from(marker.slice(0, splitAt)));
  child.stderr.emit('data', Buffer.from('fixture teardown failed\n1 failed\n'));
  child.stdout.emit('data', Buffer.from(marker.slice(splitAt)));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected final reporter evidence to start completion cleanup');
  await completionTimer.fn();
  child.emit('exit', 0);
  const result = await runPromise;
  assert.equal(result.exitCode, 1);
});

test('runPlaywrightProcess latches a nonzero child exit during reporter grace as failure', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const runPromise = _private.runPlaywrightProcess(
    ['test', '--config=custom.config.cjs'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {},
      reclaimPortFn() {
        return [];
      },
      waitForPortReleasedFn: async () => true,
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  child.emit('exit', 1);
  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer);
  await completionTimer.fn();

  const result = await runPromise;
  assert.equal(result.exitCode, 1);
});

test('runPlaywrightProcess never promotes tests-complete pass when a later teardown error arrives', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const runPromise = _private.runPlaywrightProcess(
    ['test', '--config=custom.config.cjs'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {},
      reclaimPortFn() {
        return [];
      },
      waitForPortReleasedFn: async () => true,
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  const testsComplete = `[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}\n`;
  const teardownError = `[album-haven-playwright-result] {"version":1,"phase":"run-error","nonce":"${TEST_RESULT_NONCE}","status":"failed","total":1,"completed":1,"failed":0,"skipped":0,"errors":1}\n`;

  child.stdout.emit('data', Buffer.from(testsComplete));
  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer);
  completionTimer.fn();
  await Promise.resolve();
  await Promise.resolve();
  child.stdout.emit('data', Buffer.from(teardownError));
  child.emit('exit', 1);

  const result = await runPromise;
  assert.equal(result.exitCode, 1);
});

test('runPlaywrightProcess requires run-final pass and natural zero exit after tests-complete cleanup', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const runPromise = _private.runPlaywrightProcess(
    ['test', '--config=custom.config.cjs'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      reclaimPortFn() {
        return [];
      },
      waitForPortReleasedFn: async () => true,
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  const testsComplete = `[album-haven-playwright-result] {"version":1,"phase":"tests-complete","nonce":"${TEST_RESULT_NONCE}","status":"passed","total":1,"completed":1,"failed":0,"skipped":0,"errors":0}\n`;

  child.stdout.emit('data', Buffer.from(testsComplete));
  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer);
  completionTimer.fn();
  await Promise.resolve();
  await Promise.resolve();
  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  child.emit('exit', 0);

  const result = await runPromise;
  assert.equal(result.exitCode, 0);
});

test('runPlaywrightProcess bounds a module-load no-tests failure that never closes naturally', async () => {
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  let stopCalls = 0;
  let reclaimCalls = 0;
  let cleanupCalls = 0;

  const runPromise = _private.runPlaywrightProcess(
    ['test'],
    {},
    900000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        stopCalls += 1;
      },
      reclaimPortFn() {
        reclaimCalls += 1;
        return [];
      },
      cleanupIsolatedLibraryDatabaseFn() {
        cleanupCalls += 1;
      },
      readProcessTreeIdentitiesFn() {
        return [{ pid: child.pid, creationIdentity: 'probe-child', depth: 0 }];
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  child.stderr.emit('data', Buffer.from(`ReferenceError: require is not defined\nError: No tests found.\n`));

  const failureGraceTimer = timerHarness.timers.find((timer) => (
    timer.delay === _private.PLAYWRIGHT_TERMINAL_COLLECTION_FAILURE_GRACE_MS
  ));
  assert.ok(failureGraceTimer, 'expected a prompt terminal startup-failure grace timer');
  assert.equal(failureGraceTimer.delay, 1000);
  assert.equal(
    timerHarness.timers.some((timer) => timer.delay === 45000),
    false,
    'the longer close timer must wait until terminal-failure cleanup finishes',
  );
  await failureGraceTimer.fn();
  await Promise.resolve();
  await Promise.resolve();
  const finalizationTimer = timerHarness.timers.find((timer) => timer.delay === 45000);
  assert.ok(finalizationTimer, 'expected bounded finalization after owned-port cleanup');
  await finalizationTimer.fn();
  const result = await runPromise;

  assert.equal(result.exitCode, 1);
  assert.equal(reclaimCalls, 2);
  assert.equal(stopCalls, 1);
  assert.equal(cleanupCalls, 1);
});

test('runPlaywrightProcess latches run-error without starting cleanup while tests may remain active', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let reclaimCalls = 0;
  const runPromise = _private.runPlaywrightProcess(
    ['test'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      reclaimPortFn() {
        reclaimCalls += 1;
        return [];
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  const runError = `[album-haven-playwright-result] {"version":1,"phase":"run-error","nonce":"${TEST_RESULT_NONCE}","status":"failed","total":2,"completed":1,"failed":0,"skipped":0,"errors":1}\n`;

  child.stdout.emit('data', Buffer.from(`${runError}Running 2 tests using 1 worker\n`));
  child.stderr.emit('data', Buffer.from('Error: No tests found.\n'));
  assert.equal(reclaimCalls, 0);
  assert.equal(timerHarness.timers.filter((timer) => timer.delay !== 1000).length, 0);

  child.emit('exit', 1);
  const result = await runPromise;
  assert.equal(result.exitCode, 1);
});

test('isScanPerformanceConfig limits managed scan launch to the scan config', () => {
  assert.equal(
    _private.isScanPerformanceConfig(['test', '-c', 'playwright.scan-performance.config.cjs']),
    true,
  );
  assert.equal(
    _private.isScanPerformanceConfig(['test', '-c', 'playwright.performance.config.cjs']),
    false,
  );
});

test('startManagedScanApp launches Python directly and waits for injected readiness', async () => {
  const child = createFakeChildProcess(5151);
  const calls = [];
  let probes = 0;

  const started = await _private.startManagedScanApp({
    PLAYWRIGHT_PYTHON: 'python-test.exe',
    PLAYWRIGHT_PORT: '4317',
  }, {
    spawnFn(command, args, options) {
      calls.push({ command, args, options });
      return child;
    },
    readProcessCreationIdentityFn(pid) {
      assert.equal(pid, 5151);
      return 'scan-python-start';
    },
    probeHttpStatusReadyFn: async (url) => {
      probes += 1;
      assert.equal(url, 'http://127.0.0.1:4317/health');
      return probes === 2;
    },
    sleepFn: async () => {},
    nowFn: (() => {
      let now = 0;
      return () => now++;
    })(),
    timeoutMs: 50,
    stdout: { write() {} },
    stderr: { write() {} },
  });

  assert.equal(started, child);
  assert.equal(child.albumHavenCreationIdentity, 'scan-python-start');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].command, 'python-test.exe');
  assert.deepEqual(calls[0].args, [
    _private.SCAN_PERFORMANCE_APP_PATH,
    '--port',
    '4317',
  ]);
  assert.equal(calls[0].options.shell, false);
  assert.equal(calls[0].options.windowsHide, true);
  assert.equal(calls[0].options.env[_private.MANAGED_SCAN_APP_ENV], '1');
  assert.match(
    calls[0].options.env[_private.SCAN_STATUS_SAMPLES_ENV],
    /playwright-scan-status[\\/]direct-port-4317\.jsonl$/,
  );
  assert.equal(probes, 2);
});

test('startManagedScanApp preserves an explicit performance-runner samples path', async () => {
  const child = createFakeChildProcess(5152);
  let spawnOptions;

  await _private.startManagedScanApp({
    PLAYWRIGHT_PYTHON: 'python-test.exe',
    PLAYWRIGHT_PORT: '4318',
    ALBUM_HAVEN_SCAN_STATUS_SAMPLES_PATH: 'C:\\managed\\attempt.jsonl',
  }, {
    spawnFn(_command, _args, options) {
      spawnOptions = options;
      return child;
    },
    readProcessCreationIdentityFn() {
      return 'scan-python-start';
    },
    probeHttpStatusReadyFn: async (url) => {
      assert.equal(url, 'http://127.0.0.1:4318/health');
      return true;
    },
    stdout: { write() {} },
    stderr: { write() {} },
  });

  assert.equal(
    spawnOptions.env.ALBUM_HAVEN_SCAN_STATUS_SAMPLES_PATH,
    'C:\\managed\\attempt.jsonl',
  );
});

test('waitForManagedScanAppReady rejects an app that exits before binding', async () => {
  const child = createFakeChildProcess(5252);
  child.exitCode = 7;

  await assert.rejects(
    _private.waitForManagedScanAppReady(child, 4318, {
      probePortListeningFn: async () => false,
    }),
    /exited before readiness with code 7/,
  );
});

test('waitForManagedScanAppReady ignores a listening port until the public health endpoint is ready', async () => {
  const child = createFakeChildProcess(5253);
  let portProbes = 0;
  let statusProbes = 0;

  await _private.waitForManagedScanAppReady(child, 4318, {
    probePortListeningFn: async () => {
      portProbes += 1;
      return true;
    },
    probeHttpStatusReadyFn: async (url) => {
      statusProbes += 1;
      assert.equal(url, 'http://127.0.0.1:4318/health');
      return statusProbes === 2;
    },
    sleepFn: async () => {},
    nowFn: (() => {
      let now = 0;
      return () => now++;
    })(),
    timeoutMs: 50,
  });

  assert.equal(statusProbes, 2);
  assert.equal(portProbes, 0);
});

test('stopManagedScanApp verifies the exact process exited before waiting for port reuse', async () => {
  const child = createFakeChildProcess(5353);
  child.albumHavenCreationIdentity = 'scan-python-start';
  const stopped = [];
  const processWaits = [];
  const waited = [];

  await _private.stopManagedScanApp(child, 4319, {
    readProcessCreationIdentityFn(pid) {
      assert.equal(pid, 5353);
      return 'scan-python-start';
    },
    stopProcessTreeFn(pid, options) {
      stopped.push({ pid, options });
    },
    waitForReclaimedProcessesExitedFn(processes, options) {
      processWaits.push({ processes, options });
    },
    waitForPortReleasedFn: async (port, options) => {
      waited.push({ port, options });
      return true;
    },
  });

  assert.deepEqual(stopped, [{
    pid: 5353,
    options: { expectedCreationIdentity: 'scan-python-start' },
  }]);
  assert.deepEqual(processWaits, [{
    processes: [{ pid: 5353, creationIdentity: 'scan-python-start' }],
    options: {
      timeoutMs: _private.RECLAIMED_PROCESS_EXIT_TIMEOUT_MS,
      pollIntervalMs: 250,
    },
  }]);
  assert.equal(waited.length, 1);
  assert.equal(waited[0].port, 4319);
  assert.equal(waited[0].options.timeoutMs, _private.MANAGED_SUPPORT_APP_PORT_REUSE_TIMEOUT_MS);
});

test('startManagedIsolatedApp launches Python directly with safe managed env and waits for public health', async () => {
  const child = createFakeChildProcess(5454);
  const calls = [];
  const probes = [];

  const started = await _private.startManagedIsolatedApp({
    PLAYWRIGHT_PYTHON: 'python-test.exe',
    PLAYWRIGHT_PORT: '4320',
    PLAYWRIGHT_PROVIDER_PORT: '4322',
    LASTFM_API_KEY: 'must-not-leak',
  }, {
    spawnFn(command, args, options) {
      calls.push({ command, args, options });
      return child;
    },
    readProcessCreationIdentityFn(pid) {
      assert.equal(pid, 5454);
      return 'python-start';
    },
    probeHttpStatusReadyFn: async (url) => {
      probes.push(url);
      return true;
    },
    stdout: { write() {} },
    stderr: { write() {} },
  });

  assert.equal(started, child);
  assert.equal(child.albumHavenCreationIdentity, 'python-start');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].command, 'python-test.exe');
  assert.deepEqual(calls[0].args, [
    _private.ISOLATED_LIBRARY_APP_PATH,
    '--port',
    '4320',
    '--provider-port',
    '4322',
  ]);
  assert.equal(calls[0].options.shell, false);
  assert.equal(calls[0].options.windowsHide, true);
  assert.equal(calls[0].options.env[_private.MANAGED_ISOLATED_APP_ENV], '1');
  assert.equal(calls[0].options.env.LASTFM_API_KEY, '');
  assert.equal(
    calls[0].options.env.ALBUM_HAVEN_FAKE_E2E_PROVIDER_BASE_URL,
    'http://127.0.0.1:4322',
  );
  assert.deepEqual(probes, ['http://127.0.0.1:4320/health']);
});

test('non-album rescans and sparse metadata scans seed all unrelated functional cover misses', () => {
  assert.equal(
    _private.shouldSeedAllFunctionalCoverMisses([
      '--config=playwright.non-album-rescan.config.js',
    ]),
    true,
  );
  assert.equal(
    _private.shouldSeedAllFunctionalCoverMisses([
      'tests/e2e/specs/sparseTagEditReconciliation.spec.js',
      '--config=playwright.config.js',
    ]),
    true,
  );
  for (const config of [
    'playwright.config.js',
    'playwright.cover-rescan.config.js',
    'playwright.lastfm-auto-timezone.config.js',
    'playwright.autoplay-allowed.config.js',
  ]) {
    assert.equal(
      _private.shouldSeedAllFunctionalCoverMisses([`--config=${config}`]),
      false,
      `${config} must preserve the provider-scenario cover contract`,
    );
  }
});

test('non-album rescan startup seeds provider-scenario cover misses before launching the app', async () => {
  const child = createFakeChildProcess(5456);
  const calls = [];

  await _private.startManagedIsolatedApp({
    PLAYWRIGHT_PYTHON: 'python-test.exe',
    PLAYWRIGHT_PORT: '4320',
    PLAYWRIGHT_PROVIDER_PORT: '4322',
  }, {
    seedAllFunctionalCoverMisses: true,
    spawnFn(command, args, options) {
      calls.push({ command, args, options });
      return child;
    },
    readProcessCreationIdentityFn() {
      return 'python-non-album-rescan-start';
    },
    probeHttpStatusReadyFn: async () => true,
    stdout: { write() {} },
    stderr: { write() {} },
  });

  assert.deepEqual(calls[0].args, [
    _private.ISOLATED_LIBRARY_APP_PATH,
    '--port',
    '4320',
    '--provider-port',
    '4322',
    '--seed-all-functional-cover-misses',
  ]);
});

test('functional-core app startup completes shared gallery, cover, and utility warmup before Playwright', async () => {
  const child = createFakeChildProcess(5455);
  const startupEvents = [];
  const requestHeaders = { Cookie: '__Host-album_haven_session=test-session' };

  const started = await _private.startManagedIsolatedApp({
    PLAYWRIGHT_PYTHON: 'python-test.exe',
    PLAYWRIGHT_PORT: '4324',
    PLAYWRIGHT_PROVIDER_PORT: '4326',
    ALBUM_HAVEN_FIXTURE_PROFILE: 'functional-core',
  }, {
    spawnFn() {
      return child;
    },
    readProcessCreationIdentityFn() {
      return 'python-functional-start';
    },
    probeHttpStatusReadyFn: async () => true,
    authenticateFunctionalFixtureFn: async (port) => {
      startupEvents.push({ stage: 'authenticate', port });
      return requestHeaders;
    },
    prewarmFunctionalFixtureFn: async (port, options) => {
      startupEvents.push({ stage: 'warmup', port, options });
      return true;
    },
    waitForFunctionalFixtureBackgroundIdleFn: async (managedChild, port, options) => {
      startupEvents.push({ stage: 'background-idle', managedChild, port, options });
    },
    stdout: { write() {} },
    stderr: { write() {} },
  });

  assert.equal(started, child);
  assert.equal(startupEvents.length, 3);
  assert.deepEqual(startupEvents[0], { stage: 'authenticate', port: 4324 });
  assert.equal(startupEvents[1].stage, 'warmup');
  assert.equal(startupEvents[1].port, 4324);
  assert.equal(startupEvents[1].options.fetchHttpResponseCompleteFn, undefined);
  assert.equal(startupEvents[1].options.mediaRoot, undefined);
  assert.deepEqual(startupEvents[1].options.requestHeaders, requestHeaders);
  assert.equal(typeof startupEvents[1].options.diagnosticWriteFn, 'function');
  assert.deepEqual(startupEvents[2], {
    stage: 'background-idle',
    managedChild: child,
    port: 4324,
    options: {
      fetchHttpResponseCompleteFn: undefined,
      requestHeaders,
    },
  });
});

test('a settle start runs the scan the runner names after background idle, and a test run never scans', async () => {
  // A test run's start never scans, even with the flag.
  const testRunEvents = [];
  await _private.startManagedIsolatedApp({
    PLAYWRIGHT_PYTHON: 'python-test.exe',
    PLAYWRIGHT_PORT: '4324',
    PLAYWRIGHT_PROVIDER_PORT: '4326',
    ALBUM_HAVEN_FIXTURE_PROFILE: 'functional-core',
    ALBUM_HAVEN_E2E_SETTLE_SCAN: 'full',
  }, {
    spawnFn: () => createFakeChildProcess(5460),
    readProcessCreationIdentityFn: () => 'python-functional-start',
    probeHttpStatusReadyFn: async () => true,
    authenticateFunctionalFixtureFn: async () => ({}),
    prewarmFunctionalFixtureFn: async () => true,
    waitForFunctionalFixtureBackgroundIdleFn: async () => { testRunEvents.push('background-idle'); },
    settleScanFunctionalFixtureFn: async () => { testRunEvents.push('scan'); },
    stdout: { write() {} },
    stderr: { write() {} },
  });
  assert.deepEqual(testRunEvents, ['background-idle']);

  const requestHeaders = { Cookie: '__Host-album_haven_session=test-session' };
  const settle = async (scan) => {
    const child = createFakeChildProcess(5457);
    const events = [];
    const waitIdle = async () => { events.push('background-idle'); };
    await _private.startManagedIsolatedApp({
      PLAYWRIGHT_PYTHON: 'python-test.exe',
      PLAYWRIGHT_PORT: '4324',
      PLAYWRIGHT_PROVIDER_PORT: '4326',
      ALBUM_HAVEN_FIXTURE_PROFILE: 'functional-core',
      ALBUM_HAVEN_E2E_SETTLE_ONLY: '1',
      ...(scan ? { ALBUM_HAVEN_E2E_SETTLE_SCAN: scan } : {}),
    }, {
      spawnFn: () => child,
      readProcessCreationIdentityFn: () => 'python-functional-start',
      probeHttpStatusReadyFn: async () => true,
      authenticateFunctionalFixtureFn: async () => requestHeaders,
      prewarmFunctionalFixtureFn: async () => true,
      waitForFunctionalFixtureBackgroundIdleFn: waitIdle,
      settleScanFunctionalFixtureFn: async (managedChild, port, options) => {
        events.push('full-rescan');
        assert.equal(managedChild, child);
        assert.equal(port, 4324);
        assert.deepEqual(options.requestHeaders, requestHeaders);
        assert.equal(options.waitForFunctionalFixtureBackgroundIdleFn, waitIdle);
      },
      stdout: { write() {} },
      stderr: { write() {} },
    });
    return events;
  };
  assert.deepEqual(await settle('full'), ['background-idle', 'full-rescan']);
  assert.deepEqual(await settle(null), ['background-idle']);
  // The quick scan marked the fixture's seeded tracks without a file missing (P9-CI-033 run 50984334316).
  await assert.rejects(settle('quick'), /ALBUM_HAVEN_E2E_SETTLE_SCAN must be one of full, not quick/);
});

function settleScanFetch(statuses, { refreshStatus = 200 } = {}) {
  const requests = [];
  return {
    requests,
    fetchHttpResponseCompleteFn: async (url, options) => {
      requests.push({ url, options });
      if (url.endsWith('/refresh-api')) return { ok: refreshStatus === 200, statusCode: refreshStatus, body: '{}' };
      return {
        ok: true,
        statusCode: 200,
        body: JSON.stringify(statuses.length > 1 ? statuses.shift() : statuses[0]),
        setCookieHeaders: ['__Host-album_haven_csrf=token-1; Path=/; Secure'],
      };
    },
  };
}

test('a settle scan posts as the app bar does and waits for that scan to complete, then for background idle', async () => {
  const child = createFakeChildProcess(5458);
  const { requests, fetchHttpResponseCompleteFn } = settleScanFetch([
    { scan_generation: 4, scan_in_progress: false, scan_outcome: 'completed' },
    { scan_generation: 4, scan_in_progress: false, scan_outcome: 'completed' },
    { scan_generation: 5, scan_in_progress: true, scan_outcome: 'running' },
    { scan_generation: 5, scan_in_progress: false, scan_outcome: 'completed' },
  ]);
  let idle = null;
  let now = 0;
  await _private.settleScanFunctionalFixture(child, 4324, {
    requestHeaders: { Cookie: 'session=test' },
    fetchHttpResponseCompleteFn,
    waitForFunctionalFixtureBackgroundIdleFn: async (managedChild, port, options) => { idle = { managedChild, port, options }; },
    nowFn: () => now,
    sleepFn: async (milliseconds) => { now += milliseconds; },
  });
  const post = requests.find((request) => request.url.endsWith('/refresh-api'));
  assert.equal(post.options.method, 'POST');
  assert.equal(post.options.body, JSON.stringify({ full_rescan: true }));
  assert.equal(post.options.headers.Cookie, 'session=test; __Host-album_haven_csrf=token-1');
  assert.equal(post.options.headers['x-album-haven-csrf'], 'token-1');
  assert.equal(post.options.headers.Origin, 'http://127.0.0.1:4324');
  // The status read before the POST, and two after it: the one generation-4 read still counts as unfinished.
  assert.equal(requests.filter((request) => request.url.endsWith('/status')).length, 4);
  assert.equal(idle.managedChild, child);
  assert.equal(idle.port, 4324);
  assert.deepEqual(idle.options.requestHeaders, { Cookie: 'session=test' });
});

test('a settle scan that is refused, ends other than completed, or never ends fails the settle start', async () => {
  const child = createFakeChildProcess(5459);
  const options = (fetch, extra = {}) => {
    let now = 0;
    return {
      ...fetch,
      waitForFunctionalFixtureBackgroundIdleFn: async () => assert.fail('no idle wait after a failed scan'),
      nowFn: () => now,
      sleepFn: async (milliseconds) => { now += milliseconds; },
      ...extra,
    };
  };
  await assert.rejects(_private.settleScanFunctionalFixture(child, 4324, options(settleScanFetch(
    [{ scan_generation: 1, scan_in_progress: false }], { refreshStatus: 409 },
  ))), /refused with HTTP 409/);
  await assert.rejects(_private.settleScanFunctionalFixture(child, 4324, options(settleScanFetch([
    { scan_generation: 1, scan_in_progress: false },
    { scan_generation: 2, scan_in_progress: false, scan_outcome: 'failed' },
  ]))), /ended failed/);
  await assert.rejects(_private.settleScanFunctionalFixture(child, 4324, options(settleScanFetch([
    { scan_generation: 1, scan_in_progress: false },
    { scan_generation: 2, scan_in_progress: true },
  ]), { timeoutMs: 2000 })), /Timed out after 2000 ms/);
});

test('fixture-profile startup fails instead of skipping the Problematic Files index wait when sign-in fails', async () => {
  const child = createFakeChildProcess(5456);
  let indexWaits = 0;
  await assert.rejects(_private.startManagedIsolatedApp({
    PLAYWRIGHT_PYTHON: 'python-test.exe',
    PLAYWRIGHT_PORT: '4334',
    PLAYWRIGHT_PROVIDER_PORT: '4336',
    ALBUM_HAVEN_FIXTURE_PROFILE: 'synthetic-large-library',
  }, {
    spawnFn() { return child; },
    onSpawnFn() {},
    readProcessCreationIdentityFn() { return 'python-fixture-start'; },
    probeHttpStatusReadyFn: async () => true,
    authenticateFunctionalFixtureFn: async () => {
      throw new Error('Managed functional fixture could not start a login session.');
    },
    waitForProblematicIndexReadyFn: async () => { indexWaits += 1; },
    stdout: { write() {} },
    stderr: { write() {} },
  }), /synthetic-large-library could not sign in .*Problematic Files index on port 4334/);
  assert.equal(indexWaits, 0);
});

test('the Problematic Files index is ready only when /status reports it explicitly not in progress', async () => {
  const child = createFakeChildProcess(5457);
  const statuses = [{}, { problematic_index_in_progress: true }, { problematic_index_in_progress: false }];
  let reads = 0;
  await _private.waitForProblematicIndexReady(child, 4338, {
    fetchHttpResponseCompleteFn: async () => ({ ok: true, body: JSON.stringify(statuses[reads++]) }),
    sleepFn: async () => {},
  });
  assert.equal(reads, 3);
});

test('functional fixture HTTP authentication uses the real CSRF-protected login form', async () => {
  const requests = [];
  const responses = [
    {
      ok: true,
      statusCode: 200,
      body: '<input type="hidden" name="csrf_token" value="preauth-token">',
      setCookieHeaders: ['__Host-album_haven_login_csrf=preauth-token; Path=/; HttpOnly'],
    },
    {
      ok: false,
      statusCode: 303,
      body: '',
      setCookieHeaders: [
        '__Host-album_haven_session=session-token; Path=/; HttpOnly',
        '__Host-album_haven_csrf=session-csrf; Path=/',
      ],
    },
  ];

  const headers = await _private.authenticateFunctionalFixture(4324, {
    fetchHttpResponseCompleteFn: async (url, options) => {
      requests.push({ url, options });
      return responses.shift();
    },
  });

  assert.deepEqual(headers, { Cookie: '__Host-album_haven_session=session-token' });
  assert.equal(requests[0].url, 'http://127.0.0.1:4324/login?return_to=%2Fhealth');
  assert.equal(requests[0].options.method, 'GET');
  assert.equal(requests[1].url, 'http://127.0.0.1:4324/login');
  assert.equal(requests[1].options.method, 'POST');
  assert.equal(requests[1].options.headers.Cookie, '__Host-album_haven_login_csrf=preauth-token');
  assert.equal(requests[1].options.headers.Origin, 'http://127.0.0.1:4324');
  assert.match(requests[1].options.body, /username=rendref/);
  assert.match(requests[1].options.body, /csrf_token=preauth-token/);
  assert.match(requests[1].options.body, /return_to=%2Fhealth/);
});

test('a functional start reuses the stored worker session while the app accepts it and says when it signs in', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'worker-session-'));
  const sessionFile = path.join(root, 'worker-session', 'started.json');
  const loginPage = {
    ok: true, statusCode: 200, body: '<input type="hidden" name="csrf_token" value="preauth-token">',
    setCookieHeaders: ['__Host-album_haven_login_csrf=preauth-token; Path=/; HttpOnly'],
  };
  const loggedIn = (token) => ({
    ok: false, statusCode: 303, body: '',
    setCookieHeaders: [
      `__Host-album_haven_session=${token}; Max-Age=2592000; Path=/; HttpOnly; SameSite=lax`,
      `__Host-album_haven_csrf=csrf-${token}; Max-Age=2592000; Path=/; SameSite=lax`,
    ],
  });
  const lines = [];
  const start = async (responses) => {
    const urls = [];
    const headers = await _private.authenticateFunctionalFixture(4324, {
      sessionFile,
      diagnosticWriteFn: (line) => lines.push(line),
      fetchHttpResponseCompleteFn: async (url, options) => {
        urls.push(`${options.method || 'GET'} ${new URL(url).pathname}`);
        return responses.shift();
      },
    });
    return { headers, urls };
  };
  try {
    const first = await start([loginPage, loggedIn('one')]);
    assert.deepEqual(first.headers, { Cookie: '__Host-album_haven_session=one' });
    const stored = JSON.parse(fs.readFileSync(sessionFile, 'utf8'));
    assert.deepEqual(stored.cookies.map(({ name, value, domain, path: cookiePath, httpOnly, sameSite }) => (
      [name, value, domain, cookiePath, httpOnly, sameSite])), [
      ['__Host-album_haven_session', 'one', '127.0.0.1', '/', true, 'Lax'],
      ['__Host-album_haven_csrf', 'csrf-one', '127.0.0.1', '/', false, 'Lax'],
    ]);
    assert.ok(stored.cookies.every((cookie) => cookie.expires > Date.now() / 1000));

    const reused = await start([{ ok: true, statusCode: 200, body: '{}' }]);
    assert.deepEqual(reused, { headers: { Cookie: '__Host-album_haven_session=one' }, urls: ['GET /status'] });

    const renewed = await start([{ ok: false, statusCode: 401, body: '' }, loginPage, loggedIn('two')]);
    assert.deepEqual(renewed.urls, ['GET /status', 'GET /login', 'POST /login']);
    assert.equal(JSON.parse(fs.readFileSync(sessionFile, 'utf8')).cookies[0].value, 'two');
    assert.deepEqual(lines.map((line) => JSON.parse(line.slice(line.indexOf('{')))), [
      { reused: false, reason: 'missing' }, { reused: true }, { reused: false, reason: 'rejected-401' },
    ]);
    assert.ok(lines.every((line) => !/one|two/.test(line)), 'no session value reaches the log');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('functional fixture startup waits for a stable idle production status before Playwright', async () => {
  const child = createFakeChildProcess(5456);
  const responses = [
    { scan_in_progress: false, relations_in_progress: false, covers_in_progress: true },
    {
      scan_in_progress: false,
      relations_in_progress: false,
      covers_in_progress: false,
      pending_cover_refresh_after_scan: true,
    },
    {
      scan_in_progress: false,
      relations_in_progress: false,
      covers_in_progress: false,
      pending_cover_refresh_after_scan: false,
    },
    {
      scan_in_progress: false,
      relations_in_progress: false,
      covers_in_progress: false,
      pending_cover_refresh_after_scan: false,
    },
  ];
  const requests = [];
  let now = 0;

  await _private.waitForFunctionalFixtureBackgroundIdle(child, 4324, {
    requestHeaders: { Cookie: 'session=test' },
    fetchHttpResponseCompleteFn: async (url, options) => {
      requests.push({ url, options });
      return { ok: true, body: JSON.stringify(responses.shift()) };
    },
    nowFn: () => now,
    sleepFn: async (milliseconds) => {
      now += milliseconds;
    },
    pollIntervalMs: 10,
    stablePollCount: 2,
    timeoutMs: 100,
  });

  assert.deepEqual(
    requests,
    Array(4).fill(null).map(() => ({
      url: 'http://127.0.0.1:4324/status',
      options: {
        requestTimeoutMs: 100,
        headers: { Cookie: 'session=test' },
      },
    })),
  );
});

test('functional fixture background idle waits for every one-time start-up backfill', async () => {
  const child = createFakeChildProcess(5458);
  const idle = {
    scan_in_progress: false,
    relations_in_progress: false,
    covers_in_progress: false,
    pending_cover_refresh_after_scan: false,
  };
  const responses = [
    { ...idle, file_identity_backfill_in_progress: true, folder_file_counts_backfill: null },
    { ...idle, file_identity_backfill_in_progress: false, folder_file_counts_backfill: { roots_done: 0, roots_total: 1 } },
    { ...idle, file_identity_backfill_in_progress: false, folder_file_counts_backfill: null },
    { ...idle, file_identity_backfill_in_progress: true, folder_file_counts_backfill: null },
    { ...idle, file_identity_backfill_in_progress: false, empty_album_retirement_backfill: { checked: 0 } },
    { ...idle, file_identity_backfill_in_progress: false, folder_file_counts_backfill: null },
    { ...idle, file_identity_backfill_in_progress: false, audio_read_check_backfill: { checked: 0 } },
    { ...idle, file_identity_backfill_in_progress: false, folder_file_counts_backfill: null },
    { ...idle, file_identity_backfill_in_progress: false, grouping_passes: 'Regrouped 250 of 900 albums' },
    { ...idle, file_identity_backfill_in_progress: false, folder_file_counts_backfill: null },
    { ...idle, file_identity_backfill_in_progress: false },
  ];
  let reads = 0;
  await _private.waitForFunctionalFixtureBackgroundIdle(child, 4325, {
    fetchHttpResponseCompleteFn: async () => ({ ok: true, body: JSON.stringify(responses[reads++]) }),
    sleepFn: async () => {},
    stablePollCount: 2,
  });
  // Idle only on two reads in a row with none running (a missing field is an app without that backfill).
  assert.equal(reads, 11);
});

const FIXTURE_COVER_REF = 'fixtureCoverRef0000000';

for (const pendingCode of ['search_projection_pending', 'gallery_projection_pending']) {
  test(`functional fixture warmup retries ${pendingCode} until the gallery projection is ready`, async () => {
    const coverRef = FIXTURE_COVER_REF;
    const viewRequests = [];
    let now = 0;

    const warmed = await _private.prewarmFunctionalFixture(4324, {
      nowFn: () => now,
      sleepFn: async (milliseconds) => { now += milliseconds; },
      pollIntervalMs: 10,
      timeoutMs: 100,
      fetchHttpResponseCompleteFn: async (url) => {
        if (!url.includes('/view-data?')) {
          return { ok: true, statusCode: 200, body: '<!doctype html>' };
        }
        viewRequests.push(url);
        if (viewRequests.length === 1) {
          return {
            ok: false,
            statusCode: 503,
            body: JSON.stringify({ ok: false, code: pendingCode }),
          };
        }
        return {
          ok: true,
          statusCode: 200,
          body: JSON.stringify({ albums: [{ cover_ref: coverRef }] }),
        };
      },
    });

    assert.equal(warmed, true);
    assert.equal(viewRequests.length, 2);
    assert.equal(now, 10);
  });
}

test('functional fixture warmup bounds each projection retry to the original deadline', async () => {
  const requestTimeouts = [];
  let now = 0;
  let viewAttempts = 0;

  const warmed = await _private.prewarmFunctionalFixture(4324, {
    nowFn: () => now,
    sleepFn: async (milliseconds) => { now += milliseconds; },
    pollIntervalMs: 10,
    timeoutMs: 100,
    fetchHttpResponseCompleteFn: async (url, options) => {
      if (!url.includes('/view-data?')) {
        return { ok: true, statusCode: 200, body: '<!doctype html>' };
      }
      requestTimeouts.push(options.requestTimeoutMs);
      viewAttempts += 1;
      if (viewAttempts === 1) {
        now = 80;
        return {
          ok: false,
          statusCode: 503,
          body: JSON.stringify({ ok: false, code: 'gallery_projection_pending' }),
        };
      }
      return {
        ok: true,
        statusCode: 200,
        body: JSON.stringify({
          albums: [{ cover_ref: FIXTURE_COVER_REF }],
        }),
      };
    },
  });

  assert.equal(warmed, true);
  assert.deepEqual(requestTimeouts, [100, 10]);
});

test('functional fixture warmup rereads when the library changes during its gallery read', async () => {
  let viewAttempts = 0;

  const warmed = await _private.prewarmFunctionalFixture(4324, {
    sleepFn: async () => {},
    pollIntervalMs: 1,
    timeoutMs: 1000,
    fetchHttpResponseCompleteFn: async (url) => {
      if (!url.includes('/view-data?')) {
        return { ok: true, statusCode: 200, body: '<!doctype html>' };
      }
      viewAttempts += 1;
      return viewAttempts === 1
        ? {
          ok: false,
          statusCode: 409,
          body: JSON.stringify({ ok: false, restart_required: true }),
        }
        : {
          ok: true,
          statusCode: 200,
          body: JSON.stringify({
            albums: [{ cover_ref: FIXTURE_COVER_REF }],
          }),
        };
    },
  });

  assert.equal(warmed, true);
  assert.equal(viewAttempts, 2);
});

test('functional fixture warmup derives each named cover preview once from the real gallery payload', async () => {
  const requests = [];
  const firstCover = 'fixtureCoverOne0000000';
  const secondCover = 'fixtureCoverTwo0000000';
  const warmed = await _private.prewarmFunctionalFixture(4324, {
    requestHeaders: { Cookie: 'session=test' },
    fetchHttpResponseCompleteFn: async (url, options) => {
      requests.push({ url, options });
      if (requests.length === 1) {
        return { ok: true, body: '<!doctype html>' };
      }
      if (requests.length === 2) {
        return {
          ok: true,
          body: JSON.stringify({
            albums: [
              { cover_ref: firstCover },
              { cover_ref: firstCover },
              { cover_ref: secondCover, cover_preview_url: `/cover/${secondCover}?size=480` },
              { cover_ref: null },
            ],
          }),
        };
      }
      return { ok: true, body: '' };
    },
  });

  assert.equal(warmed, true);
  const firstUrl = `http://127.0.0.1:4324/cover/${firstCover}?size=480`;
  const secondUrl = `http://127.0.0.1:4324/cover/${secondCover}?size=480`;
  assert.deepEqual(requests.map((request) => request.url), [
    'http://127.0.0.1:4324/albums',
    'http://127.0.0.1:4324/view-data?surface=albums&omit_sidebar=1',
    firstUrl,
    secondUrl,
    'http://127.0.0.1:4324/utilities/problematic-files',
    'http://127.0.0.1:4324/utilities/rules',
  ]);
  assert.ok(requests.every((request) => (
    request.options.headers.Cookie === 'session=test'
  )));
});

test('functional fixture warmup reports only the failed stage and HTTP status', async () => {
  const diagnostics = [];
  const warmed = await _private.prewarmFunctionalFixture(4324, {
    diagnosticWriteFn: (line) => diagnostics.push(line),
    fetchHttpResponseCompleteFn: async (url) => {
      if (url.includes('/view-data?')) {
        return {
          ok: true,
          statusCode: 200,
          body: JSON.stringify({
            albums: [{ cover_ref: FIXTURE_COVER_REF }],
          }),
        };
      }
      if (url.includes('/cover/')) return { ok: false, statusCode: 500, body: '' };
      return { ok: true, statusCode: 200, body: '' };
    },
  });

  assert.equal(warmed, false);
  assert.deepEqual(diagnostics, [
    '[functional-warmup-failure] {"stage":"cover-preview","statusCode":500}\n',
  ]);
});

test('functional fixture warmup passes over a named cover whose file is missing', async () => {
  const diagnostics = [];
  const requested = [];
  const warmed = await _private.prewarmFunctionalFixture(4324, {
    diagnosticWriteFn: (line) => diagnostics.push(line),
    fetchHttpResponseCompleteFn: async (url) => {
      requested.push(url);
      if (url.includes('/view-data?')) {
        return {
          ok: true,
          statusCode: 200,
          body: JSON.stringify({ albums: [{ cover_ref: FIXTURE_COVER_REF }, { cover_ref: 'danglingCoverReference' }] }),
        };
      }
      if (url.includes('/cover/danglingCoverReference')) return { ok: false, statusCode: 404, body: '' };
      return { ok: true, statusCode: 200, body: '' };
    },
  });

  assert.equal(warmed, true);
  assert.deepEqual(diagnostics, []);
  assert.ok(requested.some((url) => url.includes(`/cover/${FIXTURE_COVER_REF}`)));
});

test('waitForManagedIsolatedAppReady rejects an app that exits before status readiness', async () => {
  const child = createFakeChildProcess(5555);
  child.exitCode = 9;

  await assert.rejects(
    _private.waitForManagedIsolatedAppReady(child, 4321, {
      probeHttpStatusReadyFn: async () => false,
    }),
    /exited before readiness with code 9/,
  );
});

test('functional fixture warmup reports null status when the failed response has no status', async () => {
  const diagnostics = [];
  const warmed = await _private.prewarmFunctionalFixture(4324, {
    diagnosticWriteFn: (line) => diagnostics.push(line),
    fetchHttpResponseCompleteFn: async () => ({ ok: false }),
  });

  assert.equal(warmed, false);
  assert.deepEqual(diagnostics, [
    '[functional-warmup-failure] {"stage":"index","statusCode":null}\n',
  ]);
});

test('managed isolated spawn is handed to the outer owner before identity capture', async () => {
  const child = createFakeChildProcess(5556);
  const events = [];
  let handedChild = null;
  await assert.rejects(_private.startManagedIsolatedApp({
    PLAYWRIGHT_PYTHON: 'python-test.exe',
  }, {
    port: 4327,
    providerPort: 4329,
    spawnFn() {
      events.push('spawn');
      return child;
    },
    onSpawnFn(spawnedChild) {
      events.push('handoff');
      handedChild = spawnedChild;
    },
    readProcessCreationIdentityFn() {
      events.push('identity');
      throw new Error('identity capture failed');
    },
    stdout: { write() {} },
    stderr: { write() {} },
  }), /identity capture failed/);

  assert.equal(handedChild, child);
  assert.deepEqual(events, ['spawn', 'handoff', 'identity']);
});

test('managed isolated identity-capture failure aborts a direct spawned child and waits for both ports', async () => {
  const child = createFakeChildProcess(5557);
  const killedWith = [];
  const waitedPorts = [];
  child.kill = (signal) => {
    killedWith.push(signal);
    child.exitCode = 1;
    child.emit('exit', 1);
  };

  await assert.rejects(_private.startManagedIsolatedApp({
    PLAYWRIGHT_PYTHON: 'python-test.exe',
  }, {
    port: 4330,
    providerPort: 4332,
    spawnFn() { return child; },
    readProcessCreationIdentityFn() { return ''; },
    waitForPortReleasedFn: async (port) => {
      waitedPorts.push(port);
      return true;
    },
    stdout: { write() {} },
    stderr: { write() {} },
  }), /no creation identity/);

  assert.deepEqual(killedWith, ['SIGKILL']);
  assert.deepEqual(waitedPorts, [4330, 4332]);
});

test('stopManagedIsolatedApp refuses PID reuse without stopping the replacement process', async () => {
  const child = createFakeChildProcess(5656);
  child.albumHavenCreationIdentity = 'original-python';
  let stopCalls = 0;

  await assert.rejects(
    _private.stopManagedIsolatedApp(child, [4322, 4324], {
      requestManagedIsolatedAppShutdownFn: async () => false,
      timingWriteFn() {},
      readProcessCreationIdentityFn() {
        return 'replacement-process';
      },
      stopProcessTreeFn() {
        stopCalls += 1;
      },
    }),
    /changed creation identity/,
  );
  assert.equal(stopCalls, 0);
});

test('stopManagedIsolatedApp uses bind-only port checks after verified process-tree exit', async (t) => {
  const child = createFakeChildProcess(5657);
  child.albumHavenCreationIdentity = 'original-python';
  const stopped = [];
  const waitedForExit = [];
  const checkedPorts = [];
  const originalDateNow = Date.now;
  let currentTimeMs = 0;
  Date.now = () => currentTimeMs;
  t.after(() => {
    Date.now = originalDateNow;
  });

  await assert.rejects(
    _private.stopManagedIsolatedApp(child, [4322, 4324], {
      requestManagedIsolatedAppShutdownFn: async () => false,
      timingWriteFn() {},
      readProcessCreationIdentityFn() {
        return 'original-python';
      },
      stopProcessTreeFn(pid, options) {
        stopped.push({ pid, options });
      },
      async waitForReclaimedProcessesExitedFn(owners) {
        waitedForExit.push(owners);
      },
      async waitForPortReleasedFn(port, options) {
        checkedPorts.push({
          port,
          ownerProbeResult: options.readPortOwningProcessesFn(),
        });
        currentTimeMs = 0;
        return _private.waitForPortReleased(port, {
          ...options,
          timeoutMs: 10,
          stablePollCount: 1,
          async probePortBindableFn() {
            return port === 4322;
          },
          async sleepFn() {
            currentTimeMs = 11;
          },
        });
      },
    }),
    /port 4324 was not reusable after teardown/,
  );

  assert.deepEqual(stopped, [{
    pid: 5657,
    options: { expectedCreationIdentity: 'original-python' },
  }]);
  assert.deepEqual(waitedForExit, [[{
    pid: 5657,
    creationIdentity: 'original-python',
  }]]);
  assert.deepEqual(checkedPorts, [
    { port: 4322, ownerProbeResult: [] },
    { port: 4324, ownerProbeResult: [] },
  ]);
});

test('stopManagedIsolatedApp fails a clean stop whose app had to kill its background worker', async () => {
  const stopWith = (exitCode) => {
    const child = createFakeChildProcess(5702);
    child.exitCode = null;
    child.albumHavenCreationIdentity = 'original-python';
    const order = [];
    return _private.stopManagedIsolatedApp(child, [4322, 4324], {
      async fetchHttpResponseCompleteFn() {
        child.exitCode = exitCode;
        child.emit('exit', exitCode);
        return { ok: true, statusCode: 200, body: '{"shutdown":"requested"}' };
      },
      readProcessTreeIdentitiesFn() { return []; },
      async waitForPortReleasedFn(port) { order.push(port); return true; },
      timingWriteFn() { order.push('timing'); },
    }).then((stop) => ({ stop, order }), (error) => ({ error, order }));
  };
  // 87 is the isolated app's exit code for a worker that did not exit by itself (isolatedLibraryApp.py).
  const killed = await stopWith(87);
  assert.match(killed.error.message, /background worker did not exit by itself/);
  assert.deepEqual(killed.order, [4322, 4324, 'timing'], 'the ports are settled before the failure is raised');
  // Any other exit code keeps its meaning: the stop itself was clean.
  assert.equal((await stopWith(1)).stop, 'clean');
  assert.equal((await stopWith(0)).stop, 'clean');
});

test('stopManagedIsolatedApp stops a started app cleanly, with one process snapshot and both ports at once', async () => {
  const child = createFakeChildProcess(5701);
  child.exitCode = null;
  child.albumHavenCreationIdentity = 'original-python';
  const requests = [];
  const timings = [];
  const portsStarted = [];
  let releasePorts;
  const bothStarted = new Promise((resolve) => { releasePorts = resolve; });
  const stop = await _private.stopManagedIsolatedApp(child, [4322, 4324], {
    async fetchHttpResponseCompleteFn(url, options) {
      requests.push({ url, method: options.method, body: JSON.parse(options.body) });
      child.exitCode = 0;
      child.emit('exit', 0);
      return { ok: true, statusCode: 200, body: '{"shutdown":"requested"}' };
    },
    readProcessCreationIdentityFn() { throw new Error('a clean stop reads no PID identity'); },
    stopProcessTreeFn() { throw new Error('a clean stop kills nothing'); },
    readProcessTreeIdentitiesFn(pid) {
      assert.equal(pid, 5701);
      return [];
    },
    async waitForPortReleasedFn(port) {
      portsStarted.push(port);
      if (portsStarted.length === 2) releasePorts();
      await bothStarted;
      return true;
    },
    timingWriteFn(line) { timings.push(line); },
  });
  assert.deepEqual(requests, [{
    url: 'http://127.0.0.1:4324/app-fixture/control', method: 'POST', body: { action: 'shutdown' },
  }]);
  assert.deepEqual(portsStarted, [4322, 4324]);
  assert.equal(stop, 'clean');
  assert.equal(timings.length, 1);
  const timing = JSON.parse(timings[0].replace('[managed-app-stop-timing] ', ''));
  assert.equal(timing.stop, 'clean');
  assert.deepEqual(Object.keys(timing), ['stop', 'processesMs', 'exitMs', 'snapshotMs', 'portsMs']);
  assert.equal(timing.exitMs + timing.snapshotMs, timing.processesMs);
});

test('a clean stop checks its ports while the one process snapshot is taken', async () => {
  const child = createFakeChildProcess(5703);
  child.albumHavenCreationIdentity = _private.creationTicksAt(Date.now() - 60000).toString();
  const events = [];
  let portsStarted;
  const bothPortsStarted = new Promise((resolve) => { portsStarted = resolve; });
  const stop = await _private.stopManagedIsolatedApp(child, [4322, 4324], {
    async requestManagedIsolatedAppShutdownFn() { return true; },
    async readProcessTreeIdentitiesFn() {
      events.push('snapshot begins');
      // Sequential code would wait here for ever: the ports are only checked after the snapshot.
      await bothPortsStarted;
      events.push('snapshot ends');
      return [];
    },
    async waitForPortReleasedFn(port, options) {
      events.push(`port ${port}`);
      assert.deepEqual(options.readPortOwningProcessesFn(), []);
      if (events.filter((event) => event.startsWith('port ')).length === 2) portsStarted();
      return true;
    },
    timingWriteFn() {},
  });
  assert.equal(stop, 'clean');
  assert.deepEqual(events, ['port 4322', 'port 4324', 'snapshot begins', 'snapshot ends']);
});

test('with a survivor, the ports are checked again only after it has exited and the first check has ended', async () => {
  const child = createFakeChildProcess(5704);
  child.albumHavenCreationIdentity = _private.creationTicksAt(Date.now() - 60000).toString();
  const created = _private.creationTicksAt(Date.now() - 30000).toString();
  const events = [];
  let survivorExited;
  const exited = new Promise((resolve) => { survivorExited = resolve; });
  const rounds = new Map();
  const stop = await _private.stopManagedIsolatedApp(child, [4322, 4324], {
    async requestManagedIsolatedAppShutdownFn() { return true; },
    readProcessTreeIdentitiesFn() {
      return [
        { pid: 5704, parentPid: 0, depth: 0, creationIdentity: child.albumHavenCreationIdentity, processName: 'python' },
        { pid: 7801, parentPid: 5704, depth: 1, creationIdentity: created, processName: 'ffmpeg' },
      ];
    },
    stopProcessTreeFn(pid) { events.push(`kill ${pid}`); return [pid]; },
    async waitForReclaimedProcessesExitedFn() {
      events.push('survivor exited');
      survivorExited();
    },
    async waitForPortReleasedFn(port) {
      const round = (rounds.get(port) || 0) + 1;
      rounds.set(port, round);
      events.push(`port ${port} check ${round} begins`);
      if (round === 1) {
        // The survivor held the port: the first check ends only once it has gone, and says the port was busy.
        await exited;
        events.push(`port ${port} check 1 ends`);
        return false;
      }
      return true;
    },
    timingWriteFn() {},
    stopLogFn() {},
  });
  assert.equal(stop, 'clean-with-survivors');
  assert.deepEqual(events, [
    'port 4322 check 1 begins', 'port 4324 check 1 begins',
    'kill 7801', 'survivor exited',
    'port 4322 check 1 ends', 'port 4324 check 1 ends',
    'port 4322 check 2 begins', 'port 4324 check 2 begins',
  ]);
});

test('a failed process snapshot fails the stop only after the port checks it started have ended', async () => {
  const child = createFakeChildProcess(5705);
  child.albumHavenCreationIdentity = _private.creationTicksAt(Date.now() - 60000).toString();
  const events = [];
  let failSnapshot;
  const snapshotFailure = new Promise((_resolve, reject) => { failSnapshot = reject; });
  await assert.rejects(_private.stopManagedIsolatedApp(child, [4322, 4324], {
    async requestManagedIsolatedAppShutdownFn() { return true; },
    readProcessTreeIdentitiesFn() { return snapshotFailure; },
    async waitForPortReleasedFn(port) {
      if (port === 4324) failSnapshot(new Error('Process tree exceeds 256 processes.'));
      await new Promise((resolve) => { setImmediate(resolve); });
      events.push(`port ${port} check ends`);
      return true;
    },
    timingWriteFn() { events.push('timing'); },
  }), /Process tree exceeds 256 processes/);
  assert.deepEqual(events, ['port 4322 check ends', 'port 4324 check ends']);
});

test('stopManagedIsolatedApp stops only descendants created while the app ran, never an older or later process', async () => {
  const child = createFakeChildProcess(5702);
  const bootTime = _private.creationTicksAt(Date.now() - 3600000).toString();
  child.albumHavenCreationIdentity = _private.creationTicksAt(Date.now() - 60000).toString();
  const before = _private.creationTicksAt(Date.now() - 30000).toString();
  const after = _private.creationTicksAt(Date.now() + 3600000).toString();
  const stopped = [];
  const waited = [];
  await _private.stopManagedIsolatedApp(child, [4322, 4324], {
    async requestManagedIsolatedAppShutdownFn() { return true; },
    readProcessTreeIdentitiesFn() {
      return [
        { pid: 5702, parentPid: 0, depth: 0, creationIdentity: after },
        { pid: 7701, parentPid: 5702, depth: 1, creationIdentity: before },
        { pid: 7702, parentPid: 5702, depth: 1, creationIdentity: after },
        // A boot-time process whose dead parent's PID the app reused (FTC-TAGS-066, run 50428480151).
        { pid: 5516, parentPid: 5702, depth: 1, creationIdentity: bootTime },
        { pid: 5517, parentPid: 5516, depth: 2, creationIdentity: bootTime },
      ];
    },
    stopProcessTreeFn(pid, options) { stopped.push({ pid, options }); },
    async waitForReclaimedProcessesExitedFn(owners) { waited.push(owners.map(({ pid }) => pid)); },
    async waitForPortReleasedFn() { return true; },
    timingWriteFn() {},
  });
  assert.deepEqual(stopped, [{ pid: 7701, options: { expectedCreationIdentity: before } }]);
  assert.deepEqual(waited, [[7701]]);
});

// Run 50511889567, functional-job-17: the app's PID was the dead parent PID a boot-time process still listed,
// so a ParentProcessId walk reached services.exe and the services and Postgres backends it started while
// the app ran.
function staleParentIncident() {
  const at = (msAgo) => _private.creationTicksAt(Date.now() - msAgo).toString();
  const appStart = at(60000);
  const processes = [
    { pid: 5702, parentPid: 4, processName: 'python', creationIdentity: at(-3600000) },
    { pid: 5516, parentPid: 5702, processName: 'wininit', creationIdentity: at(3600000) },
    { pid: 944, parentPid: 5516, processName: 'services', creationIdentity: at(3600000) },
    { pid: 12680, parentPid: 944, processName: 'sppsvc', creationIdentity: at(30000) },
    { pid: 3100, parentPid: 944, processName: 'pg_ctl', creationIdentity: at(3600000) },
    { pid: 3101, parentPid: 3100, processName: 'postgres', creationIdentity: at(3600000) },
    { pid: 4410, parentPid: 3101, processName: 'postgres', creationIdentity: at(20000) },
    { pid: 7701, parentPid: 5702, processName: 'ffmpeg', creationIdentity: at(30000) },
    { pid: 7702, parentPid: 7701, processName: 'conhost', creationIdentity: at(29000) },
  ];
  return { appStart, processes };
}

test('stopManagedIsolatedApp walks only real descendants past a stale parent PID, and kills only those', async () => {
  const { appStart, processes } = staleParentIncident();
  const child = createFakeChildProcess(5702);
  child.albumHavenCreationIdentity = appStart;
  const running = new Map(processes.map((entry) => [entry.pid, entry]));
  const walk = (pid, options = {}) => _private.readProcessTreeIdentities(pid, {
    ...options, listProcessesFn: () => [...running.values()], onProtectedFn() {},
  });
  const killed = [];
  const waited = [];
  await _private.stopManagedIsolatedApp(child, [4322, 4324], {
    async requestManagedIsolatedAppShutdownFn() { return true; },
    readProcessTreeIdentitiesFn: walk,
    stopProcessTreeFn(pid, options) {
      _private.stopProcessTree(pid, {
        ...options,
        readProcessTreeIdentitiesFn: walk,
        readProcessCreationIdentitiesFn: (pids) => new Map(pids.filter((treePid) => running.has(treePid))
          .map((treePid) => [treePid, running.get(treePid).creationIdentity])),
        processKillFn(killedPid) { killed.push(killedPid); running.delete(killedPid); },
      });
    },
    async waitForReclaimedProcessesExitedFn(owners) { waited.push(owners.map(({ pid }) => pid)); },
    async waitForPortReleasedFn() { return true; },
    timingWriteFn() {},
  });
  assert.deepEqual(killed, [7702, 7701]);
  assert.deepEqual(waited, [[7701, 7702]]);
});

test('descendantsByCreationOrder follows a link only to a child created no earlier than its parent', () => {
  const tree = _private.descendantsByCreationOrder(10, [
    { pid: 10, parentPid: 1, processName: 'node', creationIdentity: '100' },
    { pid: 11, parentPid: 10, processName: 'chrome', creationIdentity: '100' },
    { pid: 12, parentPid: 11, processName: 'chrome', creationIdentity: '150' },
    { pid: 13, parentPid: 10, processName: 'old', creationIdentity: '99' },
    { pid: 14, parentPid: 13, processName: 'under-old', creationIdentity: '200' },
    { pid: 15, parentPid: 10, processName: 'unreadable', creationIdentity: null },
    { pid: 16, parentPid: 15, processName: 'under-unreadable', creationIdentity: '200' },
  ]);
  assert.deepEqual(tree.map(({ pid, parentPid, depth }) => [pid, parentPid, depth]), [
    [10, 0, 0], [11, 10, 1], [12, 11, 2],
  ]);
});

test('descendantsByCreationOrder measures the root by the given start when its PID has exited or been reused', () => {
  const processes = [
    { pid: 20, parentPid: 1, processName: 'reuser', creationIdentity: '500' },
    { pid: 21, parentPid: 20, processName: 'survivor', creationIdentity: '300' },
    { pid: 22, parentPid: 20, processName: 'older', creationIdentity: '100' },
  ];
  const tree = _private.descendantsByCreationOrder(20, processes, { rootCreationIdentity: '200' });
  assert.deepEqual(tree.map(({ pid, depth }) => [pid, depth]), [[20, 0], [21, 1]]);
  assert.deepEqual(_private.descendantsByCreationOrder(20, processes.slice(1), { rootCreationIdentity: '200' })
    .map(({ pid }) => pid), [21]);
});

test('descendantsByCreationOrder never lists or walks a protected system image, and reports it', () => {
  const reported = [];
  const tree = _private.descendantsByCreationOrder(30, [
    { pid: 30, parentPid: 1, processName: 'node', creationIdentity: '100' },
    { pid: 31, parentPid: 30, processName: 'svchost', creationIdentity: '200' },
    { pid: 32, parentPid: 31, processName: 'child-of-svchost', creationIdentity: '300' },
    { pid: 33, parentPid: 30, processName: 'ffmpeg', creationIdentity: '200' },
  ], { onProtectedFn(detail) { reported.push(detail); } });
  assert.deepEqual(tree.map(({ pid }) => pid), [30, 33]);
  assert.deepEqual(reported, [{ pid: 31, parentPid: 30, processName: 'svchost', creationIdentity: '200', depth: 1 }]);
  assert.deepEqual(_private.descendantsByCreationOrder(31, [
    { pid: 31, parentPid: 1, processName: 'services', creationIdentity: '200' },
    { pid: 32, parentPid: 31, processName: 'sppsvc', creationIdentity: '300' },
  ], { onProtectedFn() {} }), []);
});

test('descendantsByCreationOrder keeps its depth and process caps', () => {
  const chain = [{ pid: 40, parentPid: 1, processName: 'a', creationIdentity: '1' }];
  for (let pid = 41; pid <= 44; pid += 1) chain.push({ pid, parentPid: pid - 1, processName: 'a', creationIdentity: '1' });
  assert.throws(() => _private.descendantsByCreationOrder(40, chain, { maxDepth: 3 }), /maximum depth 3 at PID 43/);
  assert.throws(() => _private.descendantsByCreationOrder(40, chain, { maxProcesses: 3 }), /exceeds 3 processes/);
  assert.equal(_private.descendantsByCreationOrder(40, chain, { maxDepth: 4, maxProcesses: 5 }).length, 5);
});

test('parseProcessListRecords keeps an unreadable start time as null', () => {
  assert.deepEqual(_private.parseProcessListRecords(
    '[{"pid":7,"parentPid":4,"processName":"x","creationIdentity":"9"},{"pid":8,"parentPid":4,"processName":"y","creationIdentity":null},{"pid":0,"parentPid":0}]',
  ), [
    { pid: 7, parentPid: 4, processName: 'x', creationIdentity: '9' },
    { pid: 8, parentPid: 4, processName: 'y', creationIdentity: null },
  ]);
});

function refusedKillScenario(survivorExits) {
  const child = createFakeChildProcess(940);
  child.albumHavenCreationIdentity = _private.creationTicksAt(Date.now() - 60000).toString();
  const created = _private.creationTicksAt(Date.now() - 30000).toString();
  const logged = [];
  const waited = [];
  const options = {
    async requestManagedIsolatedAppShutdownFn() { return true; },
    readProcessTreeIdentitiesFn() {
      return [
        { pid: 940, parentPid: 0, depth: 0, creationIdentity: child.albumHavenCreationIdentity, processName: 'python' },
        { pid: 6988, parentPid: 940, depth: 1, creationIdentity: created, processName: 'ffmpeg' },
      ];
    },
    stopProcessTreeFn() {
      throw Object.assign(new Error('Failed to stop process tree 6988. Access is denied.'), { code: 'EPERM' });
    },
    async waitForReclaimedProcessesExitedFn(owners, waitOptions) {
      waited.push({ pids: owners.map(({ pid }) => pid), timeoutMs: waitOptions.timeoutMs });
      if (!survivorExits) throw new Error('Timed out waiting for reclaimed process owners to exit: pid=6988');
    },
    async waitForPortReleasedFn() { return true; },
    timingWriteFn() {},
    stopLogFn(line) { logged.push(line); },
  };
  return { child, options, logged, waited };
}

test('a survivor that refuses its kill and then exits within the bounded wait is a clean stop', async () => {
  const { child, options, logged, waited } = refusedKillScenario(true);

  assert.equal(await _private.stopManagedIsolatedApp(child, [4322, 4324], options), 'clean-with-survivors');
  assert.deepEqual(waited, [{ pids: [6988], timeoutMs: 15000 }]);
  assert.deepEqual(logged.map((line) => JSON.parse(line.replace('[managed-app-stop-refused] ', ''))), [
    { pid: 6988, image: 'ffmpeg', parentPid: 940, parentImage: 'python' },
  ]);
});

test('a survivor that refuses its kill and stays alive still fails the stop, naming its image and parent', async () => {
  const { child, options, logged } = refusedKillScenario(false);

  await assert.rejects(
    _private.stopManagedIsolatedApp(child, [4322, 4324], options),
    /refused its kill and was still running.*pid=6988 image=ffmpeg parentPid=940 parentImage=python/,
  );
  assert.equal(logged.length, 1);
});

test('a kill that fails for another reason than a refusal still fails at once', async () => {
  const { child, options, waited } = refusedKillScenario(true);
  options.stopProcessTreeFn = () => { throw new Error('taskkill timed out'); };

  await assert.rejects(_private.stopManagedIsolatedApp(child, [4322, 4324], options), /taskkill timed out/);
  assert.deepEqual(waited, []);
});

// Item 10 (run 50587190619): each PID a lane stopped is named, so a kill reaching the other lane can be proven or ruled out.
test('every survivor stopped is logged once with its image and parent image, and never a command line or path', async () => {
  const { child, options, logged } = refusedKillScenario(true);
  const created = _private.creationTicksAt(Date.now() - 30000).toString();
  options.readProcessTreeIdentitiesFn = () => [
    { pid: 940, parentPid: 0, depth: 0, creationIdentity: child.albumHavenCreationIdentity, processName: 'python' },
    { pid: 6988, parentPid: 940, depth: 1, creationIdentity: created, processName: 'ffmpeg',
      commandLine: 'ffmpeg -i C:\\Music\\private.flac' },
    { pid: 6990, parentPid: 940, depth: 1, creationIdentity: created, processName: 'C:\\Tools\\helper.exe' },
    { pid: 6991, parentPid: 940, depth: 1, creationIdentity: created, processName: 'svchost' },
  ];
  const stopped = [];
  options.stopProcessTreeFn = (pid) => {
    if (pid === 6991) throw Object.assign(new Error('Access is denied.'), { code: 'EPERM' });
    stopped.push(pid);
    // 6990's PID was reused before the stop: stopProcessTree kills nothing and says so.
    return pid === 6988 ? [6989, 6988] : [];
  };

  assert.equal(await _private.stopManagedIsolatedApp(child, [4322, 4324], options), 'clean-with-survivors');
  assert.deepEqual(stopped, [6988, 6990]);
  assert.deepEqual(logged, [
    '[managed-app-stop-killed] {"pid":6988,"image":"ffmpeg","parentPid":940,"parentImage":"python","killedPids":[6989,6988]}\n',
    '[managed-app-stop-killed] {"pid":6990,"image":"unknown","parentPid":940,"parentImage":"python","killedPids":[]}\n',
    '[managed-app-stop-refused] {"pid":6991,"image":"svchost","parentPid":940,"parentImage":"python"}\n',
  ]);
  assert.doesNotMatch(logged.join(''), /Music|Tools|private|\\/);
});

test('the wrapper names its PID and wall-clock start before anything else it does', () => {
  assert.equal(
    _private.wrapperStartedLine(4242, new Date('2026-12-19T06:14:30.123Z')),
    '[playwright-wrapper-started] {"pid":4242,"startedAt":"2026-12-19T06:14:30.123Z"}\n',
  );
  const source = fs.readFileSync(path.join(__dirname, '..', '..', 'scripts', 'run-playwright.cjs'), 'utf8');
  assert.match(source, /\nasync function main\(\) \{\r?\n  process\.stdout\.write\(wrapperStartedLine\(\)\);\r?\n/);
});

for (const [name, request] of [
  ['refuses the shutdown', { answer: { ok: false, statusCode: 0, body: '' }, exits: false }],
  ['accepts it but does not exit', { answer: { ok: true, statusCode: 200, body: '{}' }, exits: false }],
]) {
  test(`stopManagedIsolatedApp falls back to the identity-checked forced stop when the app ${name}`, async () => {
    const child = createFakeChildProcess(5703);
    child.exitCode = null;
    child.albumHavenCreationIdentity = 'original-python';
    const stopped = [];
    const timings = [];
    await _private.stopManagedIsolatedApp(child, [4322, 4324], {
      async fetchHttpResponseCompleteFn() { return request.answer; },
      waitForDirectChildExitFn: async () => { throw new Error('Timed out'); },
      readProcessCreationIdentityFn() { return 'original-python'; },
      stopProcessTreeFn(pid, options) { stopped.push({ pid, options }); },
      async waitForReclaimedProcessesExitedFn() {},
      async waitForPortReleasedFn() { return true; },
      timingWriteFn(line) { timings.push(line); },
    });
    assert.deepEqual(stopped, [{ pid: 5703, options: { expectedCreationIdentity: 'original-python' } }]);
    assert.equal(JSON.parse(timings[0].replace('[managed-app-stop-timing] ', '')).stop, 'forced');
  });
}

test('managed isolated stop request waits for shutdown without starting a replacement', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-stop-request-'));
  let finishStop;
  const stopped = new Promise((resolve) => { finishStop = resolve; });
  let starts = 0;
  try {
    const controller = _private.createManagedIsolatedAppRestartController({
      childEnv: {}, ownedIsolatedTempRoot: ownedRoot,
      initialChild: createFakeChildProcess(5660), ports: [4320, 4322],
      stopManagedIsolatedAppFn: () => stopped,
      startManagedIsolatedAppFn: async () => { starts += 1; return createFakeChildProcess(5661); },
      autoStart: false,
    });
    const requestPath = path.join(controller.controlDirectory, 'restart-request.json');
    const ackPath = path.join(controller.controlDirectory, 'restart-ack.json');
    fs.writeFileSync(requestPath, JSON.stringify({ nonce: 'stop-1', action: 'stop' }));
    const pending = controller.processPendingRequest();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(fs.existsSync(ackPath), false);
    finishStop();
    await pending;
    assert.equal(starts, 0);
    assert.equal(controller.getCurrentChild(), null);
    assert.deepEqual(JSON.parse(fs.readFileSync(ackPath)), { nonce: 'stop-1', status: 'stopped' });
    fs.writeFileSync(requestPath, JSON.stringify({ nonce: 'resume-1' }));
    await controller.processPendingRequest();
    assert.equal(starts, 1);
    assert.deepEqual(JSON.parse(fs.readFileSync(ackPath)), { nonce: 'resume-1', status: 'ready' });
    await controller.close();
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated restart controller keeps control files under the runner-owned temp root', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-controller-'));
  const childEnv = {
    ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot,
    PLAYWRIGHT_PORT: '4320',
    PLAYWRIGHT_PROVIDER_PORT: '4322',
  };

  try {
    assert.equal(
      typeof _private.createManagedIsolatedAppRestartController,
      'function',
      'the runner must own a restart controller instead of asking a spec to manage app processes',
    );
    const controller = _private.createManagedIsolatedAppRestartController({
      childEnv,
      ownedIsolatedTempRoot: ownedRoot,
      initialChild: createFakeChildProcess(5660),
      ports: [4320, 4322],
      startManagedIsolatedAppFn: async () => createFakeChildProcess(5661),
      stopManagedIsolatedAppFn: async () => {},
      autoStart: false,
    });

    const controlDirectory = path.resolve(childEnv.ALBUM_HAVEN_E2E_RESTART_CONTROL_DIR);
    assert.equal(path.dirname(controlDirectory), path.resolve(ownedRoot));
    assert.equal(fs.statSync(controlDirectory).isDirectory(), true);
    assert.equal(controller.controlDirectory, controlDirectory);
    await controller.close();
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated restart controller discards stale control messages at startup', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-stale-'));
  const controlDirectory = path.join(ownedRoot, 'restart-control');
  const requestPath = path.join(controlDirectory, 'restart-request.json');
  const ackPath = path.join(controlDirectory, 'restart-ack.json');
  fs.mkdirSync(controlDirectory, { recursive: true });
  fs.writeFileSync(requestPath, JSON.stringify({ nonce: 'stale-request' }));
  fs.writeFileSync(ackPath, JSON.stringify({ nonce: 'stale-request', status: 'ready' }));

  try {
    const controller = _private.createManagedIsolatedAppRestartController({
      childEnv: {},
      ownedIsolatedTempRoot: ownedRoot,
      initialChild: createFakeChildProcess(5660),
      ports: [4320, 4322],
      autoStart: false,
    });

    assert.equal(fs.existsSync(requestPath), false);
    assert.equal(fs.existsSync(ackPath), false);
    await controller.close();
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated restart controller ignores only a missing request between existence check and read', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-replaced-'));
  const controller = _private.createManagedIsolatedAppRestartController({
    childEnv: {},
    ownedIsolatedTempRoot: ownedRoot,
    initialChild: createFakeChildProcess(5660),
    ports: [4320, 4322],
    autoStart: false,
  });
  const requestPath = path.join(controller.controlDirectory, 'restart-request.json');
  fs.writeFileSync(requestPath, JSON.stringify({ nonce: 'replaced-request' }));
  const originalReadFileSync = fs.readFileSync;
  let readErrorCode = 'ENOENT';
  fs.readFileSync = (filename, ...args) => {
    if (path.resolve(filename) === path.resolve(requestPath)) {
      const error = new Error('Request was replaced before it could be read.');
      error.code = readErrorCode;
      throw error;
    }
    return originalReadFileSync(filename, ...args);
  };

  try {
    assert.equal(await controller.processPendingRequest(), false);
    assert.equal(controller.getFailure(), null);
    readErrorCode = 'EACCES';
    await assert.rejects(controller.processPendingRequest(), { code: 'EACCES' });
  } finally {
    fs.readFileSync = originalReadFileSync;
    await controller.close();
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

function refuseControlFile(targetPath, { code = 'EPERM', times = Infinity, method = 'readFileSync' } = {}) {
  const original = fs[method];
  let refusals = 0;
  fs[method] = (filename, ...args) => {
    if (path.resolve(String(filename)) === path.resolve(targetPath) && refusals < times) {
      refusals += 1;
      const error = new Error(`${code}: operation not permitted, open`);
      error.code = code;
      error.syscall = method === 'readFileSync' ? 'open' : 'unlink';
      throw error;
    }
    return original(filename, ...args);
  };
  return { refusals: () => refusals, restore: () => { fs[method] = original; } };
}

function createFakeControlClock() {
  let now = 0;
  return { nowFn: () => now, sleepSyncFn: (ms) => { now += ms; } };
}

test('managed isolated restart controller retries a control file Windows briefly refuses', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-refused-'));
  let starts = 0;
  const controller = _private.createManagedIsolatedAppRestartController({
    childEnv: {}, ownedIsolatedTempRoot: ownedRoot,
    initialChild: createFakeChildProcess(5660), ports: [4320, 4322],
    stopManagedIsolatedAppFn: async () => {},
    startManagedIsolatedAppFn: async () => { starts += 1; return createFakeChildProcess(5661); },
    autoStart: false, ...createFakeControlClock(),
  });
  const requestPath = path.join(controller.controlDirectory, 'restart-request.json');
  const ackPath = path.join(controller.controlDirectory, 'restart-ack.json');
  fs.writeFileSync(requestPath, JSON.stringify({ nonce: 'refused-1' }));
  const read = refuseControlFile(requestPath, { code: 'EPERM', times: 3 });
  const clear = refuseControlFile(ackPath, { code: 'EBUSY', times: 2, method: 'rmSync' });
  try {
    assert.equal(await controller.processPendingRequest(), true);
    assert.equal(read.refusals(), 3);
    assert.equal(clear.refusals() >= 2, true);
    assert.equal(controller.getFailure(), null);
    assert.equal(starts, 1);
    assert.deepEqual(JSON.parse(fs.readFileSync(ackPath, 'utf8')), { nonce: 'refused-1', status: 'ready' });
  } finally {
    clear.restore();
    read.restore();
    await controller.close();
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated restart controller fails a refusal that outlasts the retry window and names its step', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-refused-'));
  const controller = _private.createManagedIsolatedAppRestartController({
    childEnv: {}, ownedIsolatedTempRoot: ownedRoot,
    initialChild: createFakeChildProcess(5660), ports: [4320, 4322],
    autoStart: false, ...createFakeControlClock(),
  });
  const requestPath = path.join(controller.controlDirectory, 'restart-request.json');
  fs.writeFileSync(requestPath, JSON.stringify({ nonce: 'refused-2' }));
  const read = refuseControlFile(requestPath, { code: 'EPERM' });
  try {
    await assert.rejects(controller.processPendingRequest(), {
      code: 'EPERM',
      message: 'Managed app control step read-request failed: open EPERM',
    });
    assert.equal(controller.getFailure()?.code, 'EPERM');
    assert.equal(read.refusals() > 1, true, 'the refusal was retried before failing');
  } finally {
    read.restore();
    await controller.close();
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed restart control accepts only the shard-owned prepared profile root', () => {
  const runnerTemp = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-profile-control-'));
  const profileRoot = path.join(
    runnerTemp,
    'album-haven-performance-shard-scroll',
    'prepared-profile',
  );
  fs.mkdirSync(profileRoot, { recursive: true });

  try {
    assert.equal(
      _private.resolveManagedRestartControlRoot({
        RUNNER_TEMP: runnerTemp,
        ALBUM_HAVEN_PERFORMANCE_PROFILE_SESSION: '1',
        ALBUM_HAVEN_E2E_TEMP_ROOT: profileRoot,
      }),
      path.resolve(profileRoot),
    );
    assert.throws(
      () => _private.resolveManagedRestartControlRoot({
        RUNNER_TEMP: runnerTemp,
        ALBUM_HAVEN_PERFORMANCE_PROFILE_SESSION: '1',
        ALBUM_HAVEN_E2E_TEMP_ROOT: path.join(os.tmpdir(), 'outside-profile'),
      }),
      /runner-owned performance profile/i,
    );
  } finally {
    fs.rmSync(runnerTemp, { recursive: true, force: true });
  }
});

test('managed isolated restart request stops the old child and acknowledges only a ready replacement', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-request-'));
  const oldChild = createFakeChildProcess(5662);
  const newChild = createFakeChildProcess(5663);
  const childEnv = {
    ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot,
    PLAYWRIGHT_PORT: '4320',
    PLAYWRIGHT_PROVIDER_PORT: '4322',
  };
  const events = [];
  let markReplacementReady;
  const replacementReady = new Promise((resolve) => {
    markReplacementReady = resolve;
  });

  try {
    const controller = _private.createManagedIsolatedAppRestartController({
      childEnv,
      ownedIsolatedTempRoot: ownedRoot,
      initialChild: oldChild,
      ports: [4320, 4322],
      async stopManagedIsolatedAppFn(child, ports) {
        events.push(['stop', child.pid, ...ports]);
      },
      async startManagedIsolatedAppFn(activeEnv, options) {
        events.push(['start', options.port, options.providerPort]);
        assert.equal(activeEnv.ALBUM_HAVEN_E2E_REUSE_STATE, '1');
        assert.equal(activeEnv.ALBUM_HAVEN_E2E_PRESERVE_ON_SHUTDOWN, '1');
        options.onSpawnFn(newChild);
        await replacementReady;
        events.push(['ready', newChild.pid]);
        return newChild;
      },
      autoStart: false,
    });
    const nonce = 'cover-authority-restart-1';
    fs.writeFileSync(
      path.join(controller.controlDirectory, 'restart-request.json'),
      JSON.stringify({ nonce }),
      'utf8',
    );

    const restartPromise = controller.processPendingRequest();
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(events, [
      ['stop', 5662, 4320, 4322],
      ['start', 4320, 4322],
    ]);
    assert.equal(
      fs.existsSync(path.join(controller.controlDirectory, 'restart-ack.json')),
      false,
      'an app that has spawned but is not status-ready must not be acknowledged',
    );

    markReplacementReady();
    await restartPromise;
    assert.deepEqual(events, [
      ['stop', 5662, 4320, 4322],
      ['start', 4320, 4322],
      ['ready', 5663],
    ]);
    assert.deepEqual(
      JSON.parse(fs.readFileSync(path.join(controller.controlDirectory, 'restart-ack.json'), 'utf8')),
      { nonce, status: 'ready' },
    );
    assert.equal(controller.getCurrentChild(), newChild);
    await controller.close();
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('a managed restart without the Loose Tracks deploy step tells only the launcher, and unknown steps fail', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-deploy-step-'));
  const deploySteps = [];
  try {
    const controller = _private.createManagedIsolatedAppRestartController({
      childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot, PLAYWRIGHT_PORT: '4330', PLAYWRIGHT_PROVIDER_PORT: '4332' },
      ownedIsolatedTempRoot: ownedRoot,
      initialChild: createFakeChildProcess(5670),
      ports: [4330, 4332],
      async stopManagedIsolatedAppFn() {},
      async startManagedIsolatedAppFn(activeEnv) {
        deploySteps.push(activeEnv.ALBUM_HAVEN_E2E_DEPLOY_STEP);
        return createFakeChildProcess(5671 + deploySteps.length);
      },
      autoStart: false,
    });
    const request = (body) => fs.writeFileSync(
      path.join(controller.controlDirectory, 'restart-request.json'), JSON.stringify(body), 'utf8');
    request({ nonce: 'deploy-step-1', deployStep: 'without-loose-tracks' });
    await controller.processPendingRequest();
    request({ nonce: 'deploy-step-2' });
    await controller.processPendingRequest();
    assert.deepEqual(deploySteps, ['without-loose-tracks', 'complete']);
    request({ nonce: 'deploy-step-3', deployStep: 'skip-everything' });
    await assert.rejects(controller.processPendingRequest(), /unknown deploy step/);
    await controller.close().catch(() => {});
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed watcher cleanup derives its only path from runner media ownership', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-watcher-derived-'));
  const calls = [];
  try {
    fs.mkdirSync(path.join(ownedRoot, 'media'));
    const environment = { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot };
    await _private.cleanupManagedWatcherFixture(environment, { runCommandFn(command, args, options) {
      calls.push({ command, args, options });
      return { status: 0, signal: null };
    } });
    assert.deepEqual(calls[0].args, ['-m', 'tests.e2e.support.watcherFixture', '--owned-root', path.join(ownedRoot, 'media', 'cases', 'watcher-reconciliation')]);
    assert.equal(calls[0].options.env, environment);
    assert.ok(calls[0].options.timeout > 0);
    calls.length = 0;
    await _private.cleanupManagedWatcherFixture(environment, {
      ownedDirectoryName: 'watcher-grouped-feature-credit',
      runCommandFn(command, args, options) {
        calls.push({ command, args, options });
        return { status: 0, signal: null };
      },
    });
    assert.deepEqual(calls[0].args, [
      '-m', 'tests.e2e.support.watcherFixture', '--owned-root',
      path.join(ownedRoot, 'media', 'cases', 'watcher-grouped-feature-credit'),
    ]);
    calls.length = 0;
    await _private.cleanupManagedWatcherFixture(environment, {
      ownedDirectoryName: 'watcher-artist-collation-curly',
      runCommandFn(command, args, options) {
        calls.push({ command, args, options });
        return { status: 0, signal: null };
      },
    });
    assert.deepEqual(calls[0].args, [
      '-m', 'tests.e2e.support.watcherFixture', '--owned-root',
      path.join(ownedRoot, 'media', 'cases', 'watcher-artist-collation-curly'),
    ]);
    await assert.rejects(
      _private.cleanupManagedWatcherFixture(environment, { ownedDirectoryName: 'not-runner-owned' }),
      /owned directory/i,
    );
    const logged = [];
    const consoleError = console.error;
    console.error = (line) => logged.push(String(line));
    try {
      await assert.rejects(_private.cleanupManagedWatcherFixture(environment, { runCommandFn() {
        return { status: 1, stderr: 'private database/path detail must not enter the error' };
      } }), (error) => error.message === 'Runner-owned watcher inventory cleanup failed; evidence retained.');
      await assert.rejects(_private.cleanupManagedWatcherFixture(environment, { runCommandFn() {
        return { status: 1, stderr: 'Traceback C:\\private\\path\n{"error": "ForeignKeyViolation", "sqlstate": "23503"}\n' };
      } }), /evidence retained/u);
      await assert.rejects(_private.cleanupManagedWatcherFixture(environment, { runCommandFn() {
        return { status: 1, stderr: `${JSON.stringify({
          error: 'album_removal_mismatch', kind: 'WatcherCleanupRefused', sqlstate: null,
          counts: { removed_album_count: 0, owned_albums: 2, 'C:\\private': 1, owned_files: 'C:\\private' },
        })}\n` };
      } }), /evidence retained/u);
    } finally { console.error = consoleError; }
    // Only the failure's kind is logged, never the module's messages.
    assert.deepEqual(logged, [
      '[watcher-inventory-cleanup] {"status":1,"signal":null,"spawnError":null,"error":null,"sqlstate":null}',
      '[watcher-inventory-cleanup] {"status":1,"signal":null,"spawnError":null,"error":"ForeignKeyViolation","sqlstate":"23503"}',
      '[watcher-inventory-cleanup] {"status":1,"signal":null,"spawnError":null,"error":"album_removal_mismatch","sqlstate":null,"counts":{"removed_album_count":0,"owned_albums":2}}',
    ]);
  } finally { fs.rmSync(ownedRoot, { recursive: true, force: true }); }
});

test('managed watcher cleanup serves the Problematic Files profile whose target owns a missing-album case', async () => {
  const fixtureRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-watcher-profile-'));
  try {
    fs.mkdirSync(path.join(fixtureRoot, 'media'));
    const calls = [];
    await _private.cleanupManagedWatcherFixture({
      ALBUM_HAVEN_FIXTURE_PROFILE: 'utility-problematic-files',
      ALBUM_HAVEN_FIXTURE_ROOT: fixtureRoot,
      ALBUM_HAVEN_MEDIA_ROOT: path.join(fixtureRoot, 'media'),
    }, {
      ownedDirectoryName: 'problematic-files-missing-album',
      runCommandFn(_command, args) {
        calls.push(args);
        return { status: 0, signal: null };
      },
    });
    assert.deepEqual(calls[0].slice(2), [
      '--owned-root', path.join(fs.realpathSync(fixtureRoot), 'media', 'cases', 'problematic-files-missing-album'),
    ]);
  } finally { fs.rmSync(fixtureRoot, { recursive: true, force: true }); }
});

test('managed watcher cleanup rejects a request-supplied path or unknown directory before touching inventory', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-watcher-request-'));
  let controller;
  try {
    controller = _private.createManagedIsolatedAppRestartController({
      childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot }, ownedIsolatedTempRoot: ownedRoot,
      initialChild: createFakeChildProcess(5564), ports: [4320, 4322], autoStart: false,
      async stopManagedIsolatedAppFn() { assert.fail('invalid request must not stop the app'); },
      async cleanupWatchedInventoryFn() { assert.fail('must not accept client-selected inventory'); },
      async startManagedIsolatedAppFn() { assert.fail('must not restart for an invalid operation'); },
    });
    fs.writeFileSync(path.join(controller.controlDirectory, 'restart-request.json'), JSON.stringify({
      nonce: 'untrusted-path', operation: 'watcher-cleanup', ownedRoot: path.join(ownedRoot, 'outside'),
    }));
    await assert.rejects(controller.processPendingRequest(), /runner-owned directory identity/);
    assert.equal(controller.getCurrentChild().pid, 5564);
    fs.writeFileSync(path.join(controller.controlDirectory, 'restart-request.json'), JSON.stringify({
      nonce: 'untrusted-directory', operation: 'watcher-cleanup', ownedDirectoryName: 'outside',
    }));
    await assert.rejects(controller.processPendingRequest(), /owned directory/i);
    assert.equal(controller.getCurrentChild().pid, 5564);
  } finally { await controller?.close(); fs.rmSync(ownedRoot, { recursive: true, force: true }); }
});

for (const cleanupFails of [false, true]) {
  test(`managed watcher cleanup runs between stopped writers and replacement hydration (failure=${cleanupFails})`, async () => {
    const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-watcher-controller-'));
    const events = [];
    const cachedRows = ['owned fixture row'];
    let releaseStop;
    const stopped = new Promise((resolve) => { releaseStop = resolve; });
    let controller;
    try {
      controller = _private.createManagedIsolatedAppRestartController({
        childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot }, ownedIsolatedTempRoot: ownedRoot,
        initialChild: createFakeChildProcess(5562), ports: [4320, 4322], autoStart: false,
        async stopManagedIsolatedAppFn() { events.push('stop'); await stopped; events.push('drained'); },
        async cleanupWatchedInventoryFn(environment) {
          assert.equal(environment.ALBUM_HAVEN_E2E_TEMP_ROOT, ownedRoot);
          events.push('cleanup');
          if (cleanupFails) throw new Error('scoped inventory cleanup failed');
          cachedRows.length = 0;
        },
        async startManagedIsolatedAppFn(_environment, options) {
          events.push('hydrate');
          assert.deepEqual(cachedRows, [], 'replacement must never hydrate pre-cleanup fixture rows');
          const replacement = createFakeChildProcess(5563);
          options.onSpawnFn(replacement);
          return replacement;
        },
      });
      fs.writeFileSync(path.join(controller.controlDirectory, 'restart-request.json'), JSON.stringify({ nonce: 'watcher-cleanup-1', operation: 'watcher-cleanup' }));
      const result = controller.processPendingRequest().catch((error) => error);
      await new Promise((resolve) => setImmediate(resolve));
      assert.deepEqual(events, ['stop']);
      assert.equal(fs.existsSync(path.join(controller.controlDirectory, 'restart-ack.json')), false);
      releaseStop();
      const outcome = await result;
      assert.deepEqual(events, cleanupFails ? ['stop', 'drained', 'cleanup'] : ['stop', 'drained', 'cleanup', 'hydrate']);
      const ack = JSON.parse(fs.readFileSync(path.join(controller.controlDirectory, 'restart-ack.json'), 'utf8'));
      assert.equal(ack.status, cleanupFails ? 'failed' : 'ready');
      if (cleanupFails) {
        assert.equal(outcome.exitCode, 2);
        assert.equal(controller.getFailure(), outcome);
        assert.deepEqual(cachedRows, ['owned fixture row']);
      } else assert.equal(outcome, true);
    } finally {
      releaseStop?.();
      await controller?.close();
      fs.rmSync(ownedRoot, { recursive: true, force: true });
    }
  });
}

test('after an invocation\'s only case the watcher cleanup starts no app for a next one', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-watcher-last-case-'));
  const events = [];
  let controller;
  try {
    controller = _private.createManagedIsolatedAppRestartController({
      childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot, ALBUM_HAVEN_E2E_LAST_CASE: '1' }, ownedIsolatedTempRoot: ownedRoot,
      initialChild: createFakeChildProcess(5565), ports: [4320, 4322], autoStart: false,
      async stopManagedIsolatedAppFn() { events.push('stop'); },
      async cleanupWatchedInventoryFn() { events.push('cleanup'); },
      async startManagedIsolatedAppFn(_environment, options) {
        events.push('start');
        const replacement = createFakeChildProcess(5566);
        options.onSpawnFn(replacement);
        return replacement;
      },
    });
    const run = async (request) => {
      fs.writeFileSync(path.join(controller.controlDirectory, 'restart-request.json'), JSON.stringify(request));
      assert.equal(await controller.processPendingRequest(), true);
      return JSON.parse(fs.readFileSync(path.join(controller.controlDirectory, 'restart-ack.json'), 'utf8')).status;
    };
    assert.equal(await run({ nonce: 'last-1', operation: 'watcher-cleanup' }), 'ready');
    assert.deepEqual(events, ['stop', 'cleanup'], 'the files and rows still go, with no writer running');
    assert.equal(controller.getCurrentChild(), null);
    assert.equal(await run({ nonce: 'last-2' }), 'ready');
    assert.deepEqual(events, ['stop', 'cleanup', 'start'], 'a restart the case asks for still starts the app');
  } finally { await controller?.close(); fs.rmSync(ownedRoot, { recursive: true, force: true }); }
});

test('a managed restart may start the app with its device copy switched off, and only a restart may', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-copy-off-'));
  const started = [];
  let pid = 5700;
  let controller;
  try {
    controller = _private.createManagedIsolatedAppRestartController({
      childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot }, ownedIsolatedTempRoot: ownedRoot,
      initialChild: createFakeChildProcess(pid), ports: [4320, 4322], autoStart: false,
      async stopManagedIsolatedAppFn() {},
      async startManagedIsolatedAppFn(activeEnv, options) {
        started.push(activeEnv.ALBUM_HAVEN_APP_COPY);
        pid += 1;
        const child = createFakeChildProcess(pid);
        options.onSpawnFn(child);
        return child;
      },
    });
    const request = (body) => fs.writeFileSync(path.join(controller.controlDirectory, 'restart-request.json'), JSON.stringify(body));
    request({ nonce: 'copy-off', appCopy: 'off' });
    await controller.processPendingRequest();
    request({ nonce: 'copy-back' });
    await controller.processPendingRequest();
    assert.deepEqual(started, ['off', undefined], 'the next plain restart starts the app as configured');

    request({ nonce: 'copy-on', appCopy: 'on' });
    await assert.rejects(controller.processPendingRequest(), /only switch the device copy off/);
    assert.equal(controller.getCurrentChild().pid, pid);
  } finally {
    await controller?.close();
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('a managed restart may pace the gallery catch-up so its progress can be watched, and only a restart may', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-catch-up-pacing-'));
  const started = [];
  let pid = 5800;
  let controller;
  try {
    controller = _private.createManagedIsolatedAppRestartController({
      childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot }, ownedIsolatedTempRoot: ownedRoot,
      initialChild: createFakeChildProcess(pid), ports: [4320, 4322], autoStart: false,
      async stopManagedIsolatedAppFn() {},
      async startManagedIsolatedAppFn(activeEnv, options) {
        started.push([activeEnv.ALBUM_HAVEN_GALLERY_CATCH_UP_BATCH_ALBUMS, activeEnv.ALBUM_HAVEN_GALLERY_CATCH_UP_BATCH_PAUSE_MS]);
        pid += 1;
        const child = createFakeChildProcess(pid);
        options.onSpawnFn(child);
        return child;
      },
    });
    const request = (body) => fs.writeFileSync(path.join(controller.controlDirectory, 'restart-request.json'), JSON.stringify(body));
    request({ nonce: 'observable', galleryCatchUpPacing: 'observable' });
    await controller.processPendingRequest();
    request({ nonce: 'production-pacing' });
    await controller.processPendingRequest();
    assert.deepEqual(started, [['1', '100'], [undefined, undefined]], 'the next plain restart paces it as in production');

    request({ nonce: 'fast', galleryCatchUpPacing: 'fast' });
    await assert.rejects(controller.processPendingRequest(), /only make the gallery catch-up observable/);
  } finally {
    await controller?.close();
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('a managed restart may run the library change catch-up, only switched on and only on a restart', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-catch-up-'));
  const started = [];
  let pid = 5800;
  let controller;
  try {
    controller = _private.createManagedIsolatedAppRestartController({
      childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot }, ownedIsolatedTempRoot: ownedRoot,
      initialChild: createFakeChildProcess(pid), ports: [4330, 4332], autoStart: false,
      async stopManagedIsolatedAppFn() {},
      async startManagedIsolatedAppFn(activeEnv, options) {
        started.push(activeEnv.ALBUM_HAVEN_LIBRARY_CHANGE_CATCH_UP);
        pid += 1;
        const child = createFakeChildProcess(pid);
        options.onSpawnFn(child);
        return child;
      },
    });
    const request = (body) => fs.writeFileSync(path.join(controller.controlDirectory, 'restart-request.json'), JSON.stringify(body));
    request({ nonce: 'catch-up-on', changeCatchUp: 'on' });
    await controller.processPendingRequest();
    request({ nonce: 'catch-up-back' });
    await controller.processPendingRequest();
    assert.deepEqual(started, ['on', undefined], 'the next plain restart starts the app as configured');

    for (const body of [{ nonce: 'catch-up-off', changeCatchUp: 'off' }, { nonce: 'stop-on', action: 'stop', changeCatchUp: 'on' }]) {
      request(body);
      await assert.rejects(controller.processPendingRequest(), /only switch the change catch-up on/);
    }
    assert.equal(controller.getCurrentChild().pid, pid);
  } finally {
    await controller?.close();
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('a managed stop never carries a device copy switch', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-stop-copy-off-'));
  let controller;
  try {
    controller = _private.createManagedIsolatedAppRestartController({
      childEnv: { ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot }, ownedIsolatedTempRoot: ownedRoot,
      initialChild: createFakeChildProcess(5720), ports: [4320, 4322], autoStart: false,
      async stopManagedIsolatedAppFn() { assert.fail('an invalid request must not stop the app'); },
      async startManagedIsolatedAppFn() { assert.fail('an invalid request must not start the app'); },
    });
    fs.writeFileSync(path.join(controller.controlDirectory, 'restart-request.json'),
      JSON.stringify({ nonce: 'stop-copy-off', action: 'stop', appCopy: 'off' }));
    await assert.rejects(controller.processPendingRequest(), /only switch the device copy off/);
    assert.equal(controller.getCurrentChild().pid, 5720);
  } finally {
    await controller?.close();
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated restart failure is fail-closed and retains the spawned child for final cleanup', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-failure-'));
  const oldChild = createFakeChildProcess(5664);
  const failedReplacement = createFakeChildProcess(5665);
  const childEnv = {
    ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot,
    PLAYWRIGHT_PORT: '4320',
    PLAYWRIGHT_PROVIDER_PORT: '4322',
  };

  try {
    const controller = _private.createManagedIsolatedAppRestartController({
      childEnv,
      ownedIsolatedTempRoot: ownedRoot,
      initialChild: oldChild,
      ports: [4320, 4322],
      stopManagedIsolatedAppFn: async () => {},
      async startManagedIsolatedAppFn(_activeEnv, options) {
        options.onSpawnFn(failedReplacement);
        throw new Error('replacement status readiness failed');
      },
      autoStart: false,
    });
    const nonce = 'cover-authority-restart-failure';
    fs.writeFileSync(
      path.join(controller.controlDirectory, 'restart-request.json'),
      JSON.stringify({ nonce }),
      'utf8',
    );

    await assert.rejects(
      controller.processPendingRequest(),
      /replacement status readiness failed/,
    );
    assert.deepEqual(
      JSON.parse(fs.readFileSync(
        path.join(controller.controlDirectory, 'restart-ack.json'),
        'utf8',
      )),
      {
        nonce,
        status: 'failed',
        phase: 'start-replacement',
        error: 'replacement status readiness failed',
      },
      'a failed restart must publish a concise nonce-matched acknowledgment',
    );
    assert.equal(controller.getCurrentChild(), failedReplacement);
    assert.match(String(controller.getFailure()?.message || ''), /replacement status readiness failed/);
    await controller.close();
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated child lifecycle latches an unexpected initial exit once with generation details', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-child-lifecycle-initial-'));
  const initialChild = createFakeChildProcess(5666, { autoCloseOnExit: false });

  try {
    const controller = _private.createManagedIsolatedAppRestartController({
      childEnv: {},
      ownedIsolatedTempRoot: ownedRoot,
      initialChild,
      ports: [4320, 4322],
      autoStart: false,
    });

    initialChild.emit('exit', 0, null);
    initialChild.emit('close', 0, null);

    const failure = controller.getFailure();
    assert.equal(failure?.code, 'MANAGED_ISOLATED_APP_UNEXPECTED_EXIT');
    assert.match(String(failure?.message || ''), /managed isolated app.*unexpectedly exited/i);
    const exitDetails = failure?.lifecycle?.managedIsolatedAppExit;
    assert.deepEqual({
      generation: exitDetails?.generation,
      pid: exitDetails?.pid,
      creationIdentity: exitDetails?.creationIdentity,
      event: exitDetails?.event,
      exitCode: exitDetails?.exitCode,
      signal: exitDetails?.signal,
      phase: exitDetails?.phase,
    }, {
      generation: 1,
      pid: 5666,
      creationIdentity: null,
      event: 'exit',
      exitCode: 0,
      signal: null,
      phase: 'playwright-run',
    });
    assert.equal(typeof exitDetails?.timestamp, 'string');
    assert.notEqual(exitDetails.timestamp.trim(), '');
    assert.equal(Number.isNaN(Date.parse(exitDetails.timestamp)), false);
    assert.equal(failure?.lifecycle?.exitReason, 'managed-isolated-app-unexpected-exit');
    await controller.close();
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated child lifecycle cancels a pending Playwright run before rejecting the attempt', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-child-lifecycle-fast-fail-'));
  const initialChild = createFakeChildProcess(5667, { autoCloseOnExit: false });
  const events = [];
  let rejectPlaywrightRun;
  const playwrightRun = new Promise((_resolve, reject) => {
    rejectPlaywrightRun = reject;
  });

  try {
    const attemptPromise = _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
      managesScanApp: false, managesIsolatedApp: true, servesRealApp: false,
      supportAppPort: 4320, realAppPort: 5001,
      isolatedAppPort: 4320, isolatedProviderPort: 4322,
      managedPorts: [4320, 4322], ownedIsolatedTempRoot: ownedRoot,
      isHeadless: true, browserName: 'chromium',
      async startManagedIsolatedAppFn() { return initialChild; },
      async runPlaywrightProcessFn(_argv, _env, _timeoutMs, runOptions) {
        runOptions.signal.addEventListener('abort', () => {
          events.push('playwright-cancelled');
          rejectPlaywrightRun(runOptions.signal.reason);
        }, { once: true });
        return playwrightRun;
      },
      async stopManagedIsolatedAppFn() {},
      cleanupIsolatedLibraryDatabaseFn() {},
      cleanupIsolatedE2ETempRootsFn() { return []; },
      reportManagedPortOwnersFn() { return []; },
    });
    await new Promise((resolve) => setImmediate(resolve));
    initialChild.emit('exit', 0, null);
    initialChild.emit('close', 0, null);

    let attemptError = null;
    try {
      await attemptPromise;
    } catch (error) {
      events.push('attempt-rejected');
      attemptError = error;
    }
    assert.deepEqual(events, ['playwright-cancelled', 'attempt-rejected']);
    assert.equal(attemptError?.code, 'MANAGED_ISOLATED_APP_UNEXPECTED_EXIT');
    assert.equal(
      attemptError?.lifecycle?.exitReason,
      'managed-isolated-app-unexpected-exit',
    );
  } finally {
    rejectPlaywrightRun?.(new Error('test cleanup'));
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated app failure cancels and settles Playwright before cleanup begins', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-child-lifecycle-cancel-'));
  const initialChild = createFakeChildProcess(5677, { autoCloseOnExit: false });
  const events = [];
  let finishPlaywrightRun;
  const playwrightRun = new Promise((resolve) => {
    finishPlaywrightRun = resolve;
  });

  try {
    const attemptPromise = _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
      managesScanApp: false, managesIsolatedApp: true, servesRealApp: false,
      supportAppPort: 4320, realAppPort: 5001,
      isolatedAppPort: 4320, isolatedProviderPort: 4322,
      managedPorts: [4320, 4322], ownedIsolatedTempRoot: ownedRoot,
      isHeadless: true, browserName: 'chromium',
      async startManagedIsolatedAppFn() { return initialChild; },
      async runPlaywrightProcessFn(_argv, _env, _timeoutMs, runOptions) {
        events.push('playwright-started');
        if (runOptions?.signal) {
          runOptions.signal.addEventListener('abort', () => {
            events.push(`playwright-cancelled:${runOptions.signal.reason?.code}`);
            setImmediate(() => {
              events.push('playwright-settled');
              finishPlaywrightRun({ exitCode: 1, lifecycle: {} });
            });
          }, { once: true });
        }
        return playwrightRun;
      },
      async stopManagedIsolatedAppFn() { events.push('managed-app-cleanup'); },
      cleanupIsolatedLibraryDatabaseFn() { events.push('database-cleanup'); },
      cleanupIsolatedE2ETempRootsFn() {
        events.push('temp-cleanup');
        return [];
      },
      reportManagedPortOwnersFn() { return []; },
    });
    await new Promise((resolve) => setImmediate(resolve));
    initialChild.emit('exit', 0, null);
    initialChild.emit('close', 0, null);

    await assert.rejects(attemptPromise, {
      code: 'MANAGED_ISOLATED_APP_UNEXPECTED_EXIT',
    });
    assert.deepEqual(events, [
      'playwright-started',
      'playwright-cancelled:MANAGED_ISOLATED_APP_UNEXPECTED_EXIT',
      'playwright-settled',
      'managed-app-cleanup',
      'database-cleanup',
      'temp-cleanup',
    ]);
  } finally {
    finishPlaywrightRun?.({ exitCode: 1, lifecycle: {} });
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated child lifecycle ignores the controller-owned stop during restart', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-child-lifecycle-restart-stop-'));
  const initialChild = createFakeChildProcess(5668, { autoCloseOnExit: false });
  const replacementChild = createFakeChildProcess(5669, { autoCloseOnExit: false });

  try {
    const controller = _private.createManagedIsolatedAppRestartController({
      childEnv: {},
      ownedIsolatedTempRoot: ownedRoot,
      initialChild,
      ports: [4320, 4322],
      async stopManagedIsolatedAppFn(child) {
        child.emit('exit', 0, null);
        child.emit('close', 0, null);
      },
      async startManagedIsolatedAppFn(_env, options) {
        options.onSpawnFn(replacementChild);
        return replacementChild;
      },
      autoStart: false,
    });
    fs.writeFileSync(
      path.join(controller.controlDirectory, 'restart-request.json'),
      JSON.stringify({ nonce: 'intentional-restart-stop' }),
      'utf8',
    );

    await controller.processPendingRequest();

    assert.equal(controller.getFailure(), null);
    assert.equal(controller.getCurrentChild(), replacementChild);
    await controller.close();
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated child lifecycle latches an unexpected replacement close with its generation', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-child-lifecycle-replacement-'));
  const initialChild = createFakeChildProcess(5670, { autoCloseOnExit: false });
  const replacementChild = createFakeChildProcess(5671, { autoCloseOnExit: false });

  try {
    const controller = _private.createManagedIsolatedAppRestartController({
      childEnv: {},
      ownedIsolatedTempRoot: ownedRoot,
      initialChild,
      ports: [4320, 4322],
      async stopManagedIsolatedAppFn() {},
      async startManagedIsolatedAppFn(_env, options) {
        options.onSpawnFn(replacementChild);
        return replacementChild;
      },
      autoStart: false,
    });
    fs.writeFileSync(
      path.join(controller.controlDirectory, 'restart-request.json'),
      JSON.stringify({ nonce: 'replacement-exit-generation' }),
      'utf8',
    );
    await controller.processPendingRequest();

    replacementChild.emit('close', null, 'SIGTERM');

    const failure = controller.getFailure();
    assert.equal(failure?.code, 'MANAGED_ISOLATED_APP_UNEXPECTED_EXIT');
    const exitDetails = failure?.lifecycle?.managedIsolatedAppExit;
    assert.deepEqual({
      generation: exitDetails?.generation,
      pid: exitDetails?.pid,
      creationIdentity: exitDetails?.creationIdentity,
      event: exitDetails?.event,
      exitCode: exitDetails?.exitCode,
      signal: exitDetails?.signal,
      phase: exitDetails?.phase,
    }, {
      generation: 2,
      pid: 5671,
      creationIdentity: null,
      event: 'close',
      exitCode: null,
      signal: 'SIGTERM',
      phase: 'playwright-run',
    });
    assert.equal(typeof exitDetails?.timestamp, 'string');
    assert.notEqual(exitDetails.timestamp.trim(), '');
    assert.equal(Number.isNaN(Date.parse(exitDetails.timestamp)), false);
    await controller.close();
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated child lifecycle ignores the final cleanup stop', async () => {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-child-lifecycle-final-stop-'));
  const child = createFakeChildProcess(5672, { autoCloseOnExit: false });

  try {
    const result = await _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
      managesScanApp: false, managesIsolatedApp: true, servesRealApp: false,
      supportAppPort: 4320, realAppPort: 5001,
      isolatedAppPort: 4320, isolatedProviderPort: 4322,
      managedPorts: [4320, 4322], ownedIsolatedTempRoot: ownedRoot,
      isHeadless: true, browserName: 'chromium',
      async startManagedIsolatedAppFn() { return child; },
      async runPlaywrightProcessFn() {
        return { exitCode: 0, lifecycle: { exitReason: 'authoritative-pass' } };
      },
      async stopManagedIsolatedAppFn(stoppedChild) {
        stoppedChild.emit('exit', 0, null);
        stoppedChild.emit('close', 0, null);
      },
      cleanupIsolatedLibraryDatabaseFn() {},
      cleanupIsolatedE2ETempRootsFn() { return []; },
      reportManagedPortOwnersFn() { return []; },
    });

    assert.equal(result.exitCode, 0);
    assert.equal(result.lifecycle.exitReason, 'authoritative-pass');
    assert.equal(result.lifecycle.managedAttempt.isolatedAppCleanup.status, 'completed');
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
});

test('managed isolated attempt final cleanup follows the child replaced by the restart controller', async () => {
  const initialChild = createFakeChildProcess(5666);
  const replacementChild = createFakeChildProcess(5667);
  const stopped = [];

  await _private.runManagedPlaywrightAttempt({
    passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
    managesScanApp: false, managesIsolatedApp: true, servesRealApp: false,
    supportAppPort: 4320, realAppPort: 5001,
    isolatedAppPort: 4320, isolatedProviderPort: 4322,
    managedPorts: [4320, 4322], ownedIsolatedTempRoot: '',
    isHeadless: true, browserName: 'chromium',
    async startManagedIsolatedAppFn() { return initialChild; },
    createManagedIsolatedAppRestartControllerFn({ onCurrentChildChanged }) {
      onCurrentChildChanged(replacementChild);
      return {
        getCurrentChild() { return replacementChild; },
        getFailure() { return null; },
        async close() {},
      };
    },
    async runPlaywrightProcessFn() {
      return {
        exitCode: 0,
        lifecycle: {
          authoritativeResult: {
            phase: 'run-final', status: 'passed', total: 1, completed: 1,
            failed: 0, skipped: 0, errors: 0,
          },
          exitReason: 'authoritative-pass',
        },
      };
    },
    async stopManagedIsolatedAppFn(child) { stopped.push(child); },
    cleanupIsolatedLibraryDatabaseFn() {},
    cleanupIsolatedE2ETempRootsFn() { return []; },
    reportManagedPortOwnersFn() { return []; },
  });

  assert.deepEqual(stopped, [replacementChild]);
});

async function runFunctionalAttemptWithDataDirFiles(fileNames) {
  const ownedRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-data-dir-check-'));
  const events = [];
  try {
    fs.mkdirSync(path.join(ownedRoot, 'app-data', 'nested'), { recursive: true });
    for (const fileName of fileNames) fs.writeFileSync(path.join(ownedRoot, 'app-data', fileName), '');
    const result = await _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
      managesScanApp: false, managesIsolatedApp: true, servesRealApp: false,
      supportAppPort: 4320, realAppPort: 5001,
      isolatedAppPort: 4320, isolatedProviderPort: 4322,
      managedPorts: [4320, 4322], ownedIsolatedTempRoot: ownedRoot,
      checksDataDirStores: true,
      isHeadless: true, browserName: 'chromium',
      async startManagedIsolatedAppFn() { return createFakeChildProcess(5668); },
      createManagedIsolatedAppRestartControllerFn({ initialChild }) {
        return {
          getCurrentChild() { return initialChild; },
          getFailure() { return null; },
          async close() {},
        };
      },
      async runPlaywrightProcessFn() {
        return {
          exitCode: 0,
          lifecycle: {
            authoritativeResult: {
              phase: 'run-final', status: 'passed', total: 1, completed: 1,
              failed: 0, skipped: 0, errors: 0,
            },
            exitReason: 'authoritative-pass',
          },
        };
      },
      async stopManagedIsolatedAppFn() { events.push('app-stopped'); },
      cleanupIsolatedLibraryDatabaseFn() {},
      cleanupIsolatedE2ETempRootsFn() { events.push('temp-removed'); return []; },
      reportManagedPortOwnersFn() { return []; },
    });
    return { result, events };
  } finally {
    fs.rmSync(ownedRoot, { recursive: true, force: true });
  }
}

test('functional attempt fails and names the store files its app left in DATA_DIR', async (t) => {
  const errors = [];
  t.mock.method(console, 'error', (message) => { errors.push(String(message)); });

  const { result, events } = await runFunctionalAttemptWithDataDirFiles([
    'x.json',
    path.join('nested', 'y.sqlite'),
    'cover.jpg',
  ]);

  assert.equal(result.exitCode, 1);
  assert.equal(result.lifecycle.exitReason, 'data-dir-store-error');
  assert.equal(_private.hasCompletedAuthoritativePassLifecycle(result), false);
  assert.deepEqual(events, ['app-stopped', 'temp-removed']);
  assert.equal(errors.length, 1);
  assert.match(errors[0], /x\.json/);
  assert.ok(errors[0].includes(path.join('nested', 'y.sqlite')));
  assert.doesNotMatch(errors[0], /cover\.jpg/);
});

test('functional attempt passes when DATA_DIR holds only media', async () => {
  const { result } = await runFunctionalAttemptWithDataDirFiles(['cover.jpg', 'loop.mp3']);

  assert.equal(result.exitCode, 0);
  assert.equal(result.lifecycle.exitReason, 'authoritative-pass');
});

test('managed isolated attempt waits for run-final result before app stop and database cleanup', async () => {
  const events = [];
  const child = createFakeChildProcess(5757);
  const result = await _private.runManagedPlaywrightAttempt({
    passthroughArgv: ['test'],
    childEnv: {},
    runTimeoutMs: 1000,
    managesScanApp: false,
    managesIsolatedApp: true,
    servesRealApp: false,
    supportAppPort: 4323,
    realAppPort: 5001,
    managedPorts: [4323, 4325],
    ownedIsolatedTempRoot: '',
    isHeadless: true,
    browserName: 'chromium',
    async startManagedIsolatedAppFn(env, options) {
      events.push('app-start');
      assert.equal(env.PLAYWRIGHT_MANAGED_APP, '1');
      assert.equal(options.port, 4323);
      assert.equal(options.providerPort, 4325);
      assert.equal(typeof options.onSpawnFn, 'function');
      options.onSpawnFn(child);
      return child;
    },
    async runPlaywrightProcessFn(_argv, env) {
      events.push('run-final');
      assert.equal(env.PLAYWRIGHT_MANAGED_APP, '1');
      return {
        exitCode: 0,
        lifecycle: {
          authoritativeResult: {
            phase: 'run-final', status: 'passed', total: 1, completed: 1,
            failed: 0, skipped: 0, errors: 0,
          },
          fakeDatabaseCleanup: { status: 'not-required', error: null },
          exitReason: 'authoritative-pass',
        },
      };
    },
    async stopManagedIsolatedAppFn(stoppedChild, ports) {
      events.push('app-stop');
      assert.equal(stoppedChild, child);
      assert.deepEqual(ports, [4323, 4325]);
    },
    cleanupIsolatedLibraryDatabaseFn() {
      events.push('database-cleanup');
    },
    cleanupIsolatedE2ETempRootsFn() {
      events.push('temp-cleanup');
      return [];
    },
    reportManagedPortOwnersFn() {
      return [];
    },
  });

  assert.deepEqual(events.slice(0, 4), [
    'app-start', 'run-final', 'app-stop', 'database-cleanup',
  ]);
  assert.equal(result.lifecycle.fakeDatabaseCleanup.status, 'completed');
  assert.equal(result.lifecycle.managedAttempt.isolatedAppCleanup.status, 'completed');
});

test('managed isolated synthetic-large-library attempt uses real-app-derived ports through start and cleanup', async () => {
  const fixtureRoot = path.resolve(__dirname, '..', '..', 'test-results', 'fixture-contract');
  const selected = _private.resolveManagedIsolatedAppPorts(
    ['test', '-c', 'playwright.synthetic-large-library.config.cjs'],
    { realAppPort: 5011, supportAppPort: 4173, providerPort: 4175 },
  );
  assert.deepEqual(selected, { appPort: 5011, providerPort: 5013 });
  assert.deepEqual(
    _private.resolveManagedIsolatedAppPorts(
      ['test', '-c', 'playwright.performance.config.cjs'],
      { realAppPort: 5011, supportAppPort: 4181, providerPort: 5199 },
    ),
    { appPort: 4181, providerPort: 5199 },
  );

  const events = [];
  await _private.runManagedPlaywrightAttempt({
    passthroughArgv: ['test', '-c', 'playwright.synthetic-large-library.config.cjs'],
    childEnv: {
      ALBUM_HAVEN_APP_DATABASE_URL:
        'postgresql://album_haven_app_contract@localhost/album_haven_ci_contract',
      ALBUM_HAVEN_FAKE_E2E_DATABASE_URL:
        'postgresql://album_haven_app_contract@localhost/album_haven_ci_contract',
      ALBUM_HAVEN_FIXTURE_PROFILE: 'synthetic-large-library',
      ALBUM_HAVEN_FIXTURE_ROOT: fixtureRoot,
      ALBUM_HAVEN_MEDIA_ROOT: path.join(fixtureRoot, 'media'),
    }, runTimeoutMs: 1000, managesScanApp: false,
    managesIsolatedApp: true, servesRealApp: true,
    supportAppPort: 4173, realAppPort: 5011,
    isolatedAppPort: selected.appPort,
    isolatedProviderPort: selected.providerPort,
    managedPorts: [selected.appPort, selected.providerPort],
    ownedIsolatedTempRoot: '', isHeadless: true, browserName: 'chromium',
    async startManagedIsolatedAppFn(_env, options) {
      events.push(['start', options.port, options.providerPort]);
      return createFakeChildProcess(5758);
    },
    async runPlaywrightProcessFn() {
      return { exitCode: 1, lifecycle: {} };
    },
    async stopManagedIsolatedAppFn(_child, ports) {
      events.push(['stop', ...ports]);
    },
    cleanupIsolatedLibraryDatabaseFn() {},
    cleanupIsolatedE2ETempRootsFn() { return []; },
    reportManagedPortOwnersFn() { return []; },
  });

  assert.deepEqual(events, [
    ['start', 5011, 5013],
    ['stop', 5011, 5013],
  ]);
});

test('managed synthetic attempt rejects an unsafe database before app startup', async () => {
  const fixtureRoot = path.resolve(__dirname, '..', '..', 'test-results', 'fixture-contract');
  let startupCalls = 0;
  let tempCleanupCalls = 0;
  let tempCleanupOwnedRoots = null;
  await assert.rejects(
    _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test', '-c', 'playwright.synthetic-large-library.config.cjs'],
      childEnv: {
        ALBUM_HAVEN_APP_DATABASE_URL:
          'postgresql://album_haven_app@localhost/album_haven_fake_e2e',
        ALBUM_HAVEN_FAKE_E2E_DATABASE_URL:
          'postgresql://album_haven_app@localhost/album_haven_fake_e2e',
        ALBUM_HAVEN_FIXTURE_PROFILE: 'synthetic-large-library',
        ALBUM_HAVEN_FIXTURE_ROOT: fixtureRoot,
        ALBUM_HAVEN_MEDIA_ROOT: path.join(fixtureRoot, 'media'),
      },
      runTimeoutMs: 1000,
      managesScanApp: false,
      managesIsolatedApp: true,
      servesRealApp: false,
      supportAppPort: 4173,
      realAppPort: 5011,
      isolatedAppPort: 5011,
      isolatedProviderPort: 5013,
      ownedIsolatedTempRoot: 'owned-synthetic-temp-root',
      async startManagedIsolatedAppFn() {
        startupCalls += 1;
        return createFakeChildProcess(5759);
      },
      cleanupIsolatedE2ETempRootsFn(_tempRoot, ownedRoots) {
        tempCleanupCalls += 1;
        tempCleanupOwnedRoots = ownedRoots;
        return ownedRoots;
      },
      reportManagedPortOwnersFn() { return []; },
    }),
    /album_haven_ci_<suffix>/,
  );
  assert.equal(startupCalls, 0);
  assert.equal(tempCleanupCalls, 1);
  assert.deepEqual(tempCleanupOwnedRoots, ['owned-synthetic-temp-root']);
});

test('managed isolated attempt stops the app after a missing run-final result', async () => {
  const events = [];
  await _private.runManagedPlaywrightAttempt({
    passthroughArgv: ['test'],
    childEnv: {},
    runTimeoutMs: 1000,
    managesScanApp: false,
    managesIsolatedApp: true,
    servesRealApp: false,
    supportAppPort: 4324,
    realAppPort: 5001,
    managedPorts: [4324, 4326],
    ownedIsolatedTempRoot: '',
    isHeadless: true,
    browserName: 'chromium',
    async startManagedIsolatedAppFn() {
      events.push('app-start');
      return createFakeChildProcess(5858);
    },
    async runPlaywrightProcessFn() {
      events.push('cli-close-without-run-final');
      return { exitCode: 1, lifecycle: { exitReason: 'wrapper-child-mismatch' } };
    },
    async stopManagedIsolatedAppFn() {
      events.push('app-stop');
    },
    cleanupIsolatedLibraryDatabaseFn() {
      events.push('database-cleanup');
    },
    cleanupIsolatedE2ETempRootsFn() {
      return [];
    },
    reportManagedPortOwnersFn() {
      return [];
    },
  });

  assert.deepEqual(events, [
    'app-start', 'cli-close-without-run-final', 'app-stop', 'database-cleanup',
  ]);
});

test('managed isolated readiness failure still stops the spawned app before database cleanup', async () => {
  const events = [];
  let playwrightCalls = 0;
  await assert.rejects(_private.runManagedPlaywrightAttempt({
    passthroughArgv: ['test'],
    childEnv: {},
    runTimeoutMs: 1000,
    managesScanApp: false,
    managesIsolatedApp: true,
    servesRealApp: false,
    supportAppPort: 4326,
    realAppPort: 5001,
    managedPorts: [4326, 4328],
    ownedIsolatedTempRoot: '',
    isHeadless: true,
    browserName: 'chromium',
    async startManagedIsolatedAppFn(_env, options) {
      events.push('app-spawn');
      options.onSpawnFn(createFakeChildProcess(6060));
      throw new Error('status readiness failed');
    },
    async runPlaywrightProcessFn() {
      playwrightCalls += 1;
      return { exitCode: 0 };
    },
    async stopManagedIsolatedAppFn() {
      events.push('app-stop');
    },
    cleanupIsolatedLibraryDatabaseFn() {
      events.push('database-cleanup');
    },
    cleanupIsolatedE2ETempRootsFn() {
      events.push('temp-cleanup');
      return [];
    },
    reportManagedPortOwnersFn() {
      return [];
    },
  }), /status readiness failed/);

  assert.equal(playwrightCalls, 0);
  assert.deepEqual(events, [
    'app-spawn', 'app-stop', 'database-cleanup', 'temp-cleanup',
  ]);
});

test('preloaded managed attempts release only database ownership after proven shutdown', async () => {
  const events = [];
  const common = {
    passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
    managesScanApp: false, managesIsolatedApp: true, preservesPreloadedDatabase: true,
    servesRealApp: false, supportAppPort: 4325, realAppPort: 5001, managedPorts: [],
    ownedIsolatedTempRoot: '', isHeadless: true, browserName: 'chromium',
    async startManagedIsolatedAppFn() { return createFakeChildProcess(5959); },
    async runPlaywrightProcessFn() { return { exitCode: 0, lifecycle: {} }; },
    async stopManagedIsolatedAppFn() { events.push('stopped'); },
    cleanupIsolatedLibraryDatabaseFn(_env, options) { assert.equal(options.lockOnly, true); events.push('lock-only'); },
    cleanupIsolatedE2ETempRootsFn() { events.push('temp'); return []; },
    reportManagedPortOwnersFn() { return []; },
  };
  const result = await _private.runManagedPlaywrightAttempt(common);
  assert.deepEqual(events, ['stopped', 'lock-only', 'temp']);
  assert.equal(result.lifecycle.fakeDatabaseCleanup.mode, 'lock-only');
  assert.equal(_private.buildAuthoritativePassFinalDecisionDiagnostic(result).fakeDatabaseCleanup.mode, 'lock-only');
  events.length = 0;
  await assert.rejects(_private.runManagedPlaywrightAttempt({ ...common,
    async stopManagedIsolatedAppFn() { throw new Error('shutdown unproven'); },
  }), /shutdown unproven/);
  assert.deepEqual(events, []);
});

test('a cleanup failure is logged with its message and frames, never a URL, path or credential', () => {
  function stopManagedIsolatedApp() {
    return new Error(
      'Failed to stop process tree 1234. taskkill status=128; '
      + 'stderr="spawn C:\\Windows\\System32\\taskkill.exe ETIMEDOUT"; '
      + 'url=http://user:pw@127.0.0.1:5350/app-fixture/control token=abc123 at /tmp/album-haven-e2e-x/lease \u00e9',
    );
  }
  const detail = _private.safeCleanupFailureDetail(stopManagedIsolatedApp());

  assert.equal(detail.name, 'Error');
  assert.equal(
    detail.message,
    'Failed to stop process tree 1234. taskkill status=128; stderr="spawn <path> ETIMEDOUT"; '
    + 'url=<url> token=<redacted> at <path> ?',
  );
  assert.equal(detail.frames[0], 'stopManagedIsolatedApp');
  assert.equal(_private.safeCleanupFailureDetail(new Error('x'.repeat(500))).message.length, 400);
  assert.deepEqual(_private.safeCleanupFailureDetail(null), { message: '', frames: [] });
});

test('a preloaded attempt skips the lock-only cleanup only after a clean stop that exited 0', async () => {
  const attemptWith = async (stop, exitCode) => {
    const events = [];
    const child = createFakeChildProcess(5960);
    const result = await _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
      managesScanApp: false, managesIsolatedApp: true, preservesPreloadedDatabase: true,
      servesRealApp: false, supportAppPort: 4325, realAppPort: 5001, managedPorts: [],
      ownedIsolatedTempRoot: '', isHeadless: true, browserName: 'chromium',
      async startManagedIsolatedAppFn() { return child; },
      async runPlaywrightProcessFn() { return { exitCode: 0, lifecycle: {} }; },
      async stopManagedIsolatedAppFn() { child.exitCode = exitCode; events.push('stopped'); return stop; },
      cleanupIsolatedLibraryDatabaseFn(_env, options) { assert.equal(options.lockOnly, true); events.push('lock-only'); },
      cleanupIsolatedE2ETempRootsFn() { events.push('temp'); return []; },
      reportManagedPortOwnersFn() { return []; },
    });
    return { events, cleanup: result.lifecycle.fakeDatabaseCleanup };
  };
  assert.deepEqual(await attemptWith('clean', 0), {
    events: ['stopped', 'temp'],
    cleanup: { status: 'not-required', error: null, mode: 'lock-only' },
  });
  for (const [stop, exitCode] of [['clean', 1], ['clean-with-survivors', 0], ['forced', 0], ['forced', null]]) {
    const { events, cleanup } = await attemptWith(stop, exitCode);
    assert.deepEqual(events, ['stopped', 'lock-only', 'temp'], `${stop} exiting ${exitCode}`);
    assert.equal(cleanup.status, 'completed');
  }
});

test('lock-only cleanup command retains the validated scoped database environment', () => {
  let command;
  _private.cleanupIsolatedLibraryDatabase({PLAYWRIGHT_PYTHON: 'python-for-test',
    ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL: 'postgresql://album_haven_migrator_job@localhost/album_haven_ci_job',
    ALBUM_HAVEN_FAKE_E2E_DATABASE_URL: 'postgresql://album_haven_app_job@localhost/album_haven_ci_job',
  }, {lockOnly:true, runCommandFn(_exe, args, options) {command={args,options};return {status:0};}});
  assert.deepEqual(command.args, [_private.ISOLATED_LIBRARY_APP_PATH, '--cleanup-lock-only']);
  assert.match(command.options.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL, /album_haven_ci_job$/);
});

test('managed isolated cleanup and database failures fail the attempt closed', async () => {
  const common = {
    passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
    managesScanApp: false, managesIsolatedApp: true, servesRealApp: false,
    supportAppPort: 4325, realAppPort: 5001, managedPorts: [4325, 4327],
    ownedIsolatedTempRoot: '', isHeadless: true, browserName: 'chromium',
    async startManagedIsolatedAppFn() { return createFakeChildProcess(5959); },
    async runPlaywrightProcessFn() { return { exitCode: 1, lifecycle: {} }; },
    cleanupIsolatedE2ETempRootsFn() { return []; },
    reportManagedPortOwnersFn() { return []; },
  };
  let databaseCleanupCalls = 0;
  await assert.rejects(_private.runManagedPlaywrightAttempt({
    ...common,
    async stopManagedIsolatedAppFn() { throw new Error('port still owned'); },
    cleanupIsolatedLibraryDatabaseFn() { databaseCleanupCalls += 1; },
  }), /port still owned/);
  assert.equal(databaseCleanupCalls, 0);

  await assert.rejects(_private.runManagedPlaywrightAttempt({
    ...common,
    async stopManagedIsolatedAppFn() {},
    cleanupIsolatedLibraryDatabaseFn() { throw new Error('database cleanup failed'); },
  }), (error) => {
    assert.match(error.message, /database cleanup failed/);
    assert.equal(error.lifecycle.fakeDatabaseCleanup.status, 'failed');
    assert.deepEqual(error.lifecycle.fakeDatabaseCleanup.error, { name: 'Error' });
    assert.equal(error.lifecycle.exitReason, 'fake-database-cleanup-error');
    return true;
  });
});

test('managed database cleanup failure retains the owned fixture and original error', async () => {
  const fixture = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-test-dbcleanup-'));
  const evidence = path.join(fixture, 'retained-evidence.txt');
  fs.writeFileSync(evidence, 'fixture evidence');
  const databaseError = new Error('database cleanup failed');
  const child = createFakeChildProcess(5959);
  const events = [];
  try {
    await assert.rejects(_private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
      managesScanApp: false, managesIsolatedApp: true, servesRealApp: false,
      supportAppPort: 4325, realAppPort: 5001, managedPorts: [],
      ownedIsolatedTempRoot: fixture, isHeadless: true, browserName: 'chromium',
      async startManagedIsolatedAppFn() { return child; },
      createManagedIsolatedAppRestartControllerFn() {
        return { async close() {}, getCurrentChild() { return child; } };
      },
      async runPlaywrightProcessFn() { return { exitCode: 0, lifecycle: {} }; },
      async stopManagedIsolatedAppFn() { events.push('app-stopped'); },
      cleanupIsolatedLibraryDatabaseFn() { events.push('database-failed'); throw databaseError; },
      cleanupIsolatedE2ETempRootsFn() {
        events.push('fixture-deleted');
        fs.rmSync(fixture, { recursive: true, force: true });
        return [fixture];
      },
      reportManagedPortOwnersFn() { return []; },
    }), error => {
      assert.equal(error, databaseError);
      assert.equal(error.lifecycle.exitReason, 'fake-database-cleanup-error');
      return true;
    });
    assert.deepEqual(events, ['app-stopped', 'database-failed']);
    assert.equal(fs.readFileSync(evidence, 'utf8'), 'fixture evidence');
  } finally {
    fs.rmSync(fixture, { recursive: true, force: true });
  }
});

test('runPlaywrightProcess prevents inherited report auto-open without changing headed mode', async () => {
  const child = createFakeChildProcess();
  let spawnedCommand;
  let spawnedArgs;
  let spawnOptions;
  const childEnv = {
    PLAYWRIGHT_HEADLESS: 'false',
    PLAYWRIGHT_OPEN_PERFORMANCE_REPORT: '1',
    PLAYWRIGHT_PORT: '4173',
    PLAYWRIGHT_PROVIDER_PORT: '4175',
  };

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    childEnv,
    0,
    {
      spawnFn(command, args, options) {
        spawnedCommand = command;
        spawnedArgs = args;
        spawnOptions = options;
        return child;
      },
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  child.emit('exit', 0);
  await runPromise;

  assert.equal(spawnOptions.env.PLAYWRIGHT_OPEN_PERFORMANCE_REPORT, '0');
  assert.equal(spawnOptions.env.PLAYWRIGHT_HEADLESS, 'false');
  assert.equal(childEnv.PLAYWRIGHT_OPEN_PERFORMANCE_REPORT, '1');
  assert.equal(spawnedCommand, process.execPath);
  assert.match(spawnedArgs[0], /playwright[\\/]cli\.js$/);
  assert.notEqual(spawnOptions.shell, true);
});

test('runPlaywrightProcess invokes isolated-library cleanup-only after forced default-config termination and port release', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const events = [];
  const cleanupCommands = [];
  const childEnv = {
    PLAYWRIGHT_PYTHON: 'python-for-test',
    PLAYWRIGHT_PORT: '4173',
    PLAYWRIGHT_PROVIDER_PORT: '4175',
  };

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    childEnv,
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        events.push('process.stop');
      },
      reclaimPortFn(port) {
        events.push(`port.reclaim:${port}`);
        return [];
      },
      async waitForPortReleasedFn(port) {
        events.push(`port.released:${port}`);
        return true;
      },
      cleanupIsolatedLibraryDatabaseFn(cleanupEnv) {
        events.push('database.cleanup');
        _private.cleanupIsolatedLibraryDatabase(cleanupEnv, {
          runCommandFn(command, args, options) {
            cleanupCommands.push({ command, args, options });
            return { status: 0, stdout: '', stderr: '' };
          },
        });
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [chromium] > tests/e2e/specs/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');
  await completionTimer.fn();
  child.emit('exit', 0);

  const result = await runPromise;
  assert.equal(result.exitCode, 0);
  assert.deepEqual(events, [
    'port.reclaim:4173',
    'port.reclaim:4175',
    'database.cleanup',
  ]);
  assert.equal(cleanupCommands.length, 1);
  assert.equal(cleanupCommands[0].command, 'python-for-test');
  assert.deepEqual(cleanupCommands[0].args, [
    _private.ISOLATED_LIBRARY_APP_PATH,
    '--cleanup-only',
  ]);
  assert.equal(
    cleanupCommands[0].options.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL,
    _private.DEFAULT_FAKE_E2E_SETUP_DATABASE_URL,
  );
  assert.equal(
    cleanupCommands[0].options.env.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL,
    _private.DEFAULT_FAKE_E2E_RUNTIME_DATABASE_URL,
  );
});

test('runPlaywrightProcess waits for reclaimed process identities before isolated database cleanup', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const events = [];
  let releaseOwnerWait;
  const ownerWaitPromise = new Promise((resolve) => {
    releaseOwnerWait = resolve;
  });

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        events.push('process.stop');
      },
      reclaimPortFn(port) {
        events.push(`port.reclaim:${port}`);
        return [{ pid: 2468, creationIdentity: '638880000000000000' }];
      },
      async waitForPortReleasedFn(port) {
        events.push(`port.released:${port}`);
        return true;
      },
      async waitForReclaimedProcessesExitedFn(owners) {
        events.push(`process.wait:${owners.length}`);
        await ownerWaitPromise;
        events.push('process.exited');
      },
      cleanupIsolatedLibraryDatabaseFn() {
        events.push('database.cleanup');
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [chromium] > tests/e2e/specs/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');
  child.emit('exit', 0);
  await Promise.resolve();
  await Promise.resolve();

  assert.equal(events.includes('database.cleanup'), false);
  assert.equal(events.includes('process.wait:2'), true);

  releaseOwnerWait();
  const result = await runPromise;
  assert.equal(result.exitCode, 0);
  assert.ok(events.indexOf('process.exited') < events.indexOf('database.cleanup'));
});

test('runPlaywrightProcess propagates reclaimed process identity wait failures before database cleanup', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let cleanupCalls = 0;

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {},
      reclaimPortFn() {
        return [{ pid: 2468, creationIdentity: '638880000000000000' }];
      },
      async waitForPortReleasedFn() {
        return true;
      },
      async waitForReclaimedProcessesExitedFn() {
        throw new Error('reclaimed owner identity did not exit');
      },
      cleanupIsolatedLibraryDatabaseFn() {
        cleanupCalls += 1;
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [chromium] > tests/e2e/specs/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');
  completionTimer.fn();
  child.emit('exit', 0);

  await assert.rejects(runPromise, /reclaimed owner identity did not exit/);
  assert.equal(cleanupCalls, 0);
});

test('runPlaywrightProcess propagates owner snapshot failures before isolated database cleanup', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let cleanupCalls = 0;

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {},
      reclaimPortFn() {
        throw new Error('creation identity unavailable');
      },
      async waitForPortReleasedFn() {
        return true;
      },
      cleanupIsolatedLibraryDatabaseFn() {
        cleanupCalls += 1;
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [chromium] > tests/e2e/specs/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');
  completionTimer.fn();
  child.emit('exit', 0);

  await assert.rejects(runPromise, /creation identity unavailable/);
  assert.equal(cleanupCalls, 0);
});

test('runPlaywrightProcess completes cleanup-only without a post-pass port-release barrier', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const events = [];
  let releasePort;
  let settlement = 'pending';
  const portReleasePromise = new Promise((resolve) => {
    releasePort = resolve;
  });

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    {
      PLAYWRIGHT_PORT: '4173',
      PLAYWRIGHT_PROVIDER_PORT: '4175',
    },
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        events.push('process.stop');
        child.emit('exit', 0);
      },
      reclaimPortFn(port) {
        events.push(`port.reclaim:${port}`);
        return [];
      },
      waitForPortReleasedFn(port) {
        events.push(`port.wait:${port}`);
        return port === 4173 ? portReleasePromise : Promise.resolve(true);
      },
      cleanupIsolatedLibraryDatabaseFn() {
        events.push('database.cleanup.start');
        events.push('database.cleanup.complete');
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  runPromise.then(
    () => {
      settlement = 'resolved';
      events.push('run.resolved');
    },
    () => {
      settlement = 'rejected';
      events.push('run.rejected');
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [chromium] > tests/e2e/specs/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');
  completionTimer.fn();
  child.emit('exit', 0);
  await Promise.resolve();

  assert.equal(settlement, 'resolved');
  assert.deepEqual(events, [
    'port.reclaim:4173',
    'port.reclaim:4175',
    'database.cleanup.start',
    'database.cleanup.complete',
    'run.resolved',
  ]);

  const result = await runPromise;
  await Promise.resolve();

  assert.equal(result.exitCode, 0);
  assert.equal(settlement, 'resolved');
  assert.deepEqual(events, [
    'port.reclaim:4173',
    'port.reclaim:4175',
    'database.cleanup.start',
    'database.cleanup.complete',
    'run.resolved',
  ]);
});

test('runPlaywrightProcess propagates reporter cleanup-only failures after synchronous child exit', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let releasePort;
  let settlement = 'pending';
  const portReleasePromise = new Promise((resolve) => {
    releasePort = resolve;
  });

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        child.emit('exit', 0);
      },
      reclaimPortFn() {
        return [];
      },
      waitForPortReleasedFn(port) {
        return port === 4173 ? portReleasePromise : Promise.resolve(true);
      },
      cleanupIsolatedLibraryDatabaseFn() {
        throw new Error('cleanup-only failed');
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  runPromise.then(
    () => {
      settlement = 'resolved';
    },
    () => {
      settlement = 'rejected';
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [chromium] > tests/e2e/specs/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');
  completionTimer.fn();
  child.emit('exit', 0);
  await Promise.resolve();

  assert.equal(settlement, 'pending');
  releasePort(true);
  await assert.rejects(runPromise, /cleanup-only failed/);
  await Promise.resolve();
  assert.equal(settlement, 'rejected');
});

test('runPlaywrightProcess hard timeout cannot preempt immediate owned cleanup-only', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const events = [];
  let releasePort;
  let settlement = 'pending';
  const portReleasePromise = new Promise((resolve) => {
    releasePort = resolve;
  });

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        events.push('process.stop');
      },
      reclaimPortFn(port) {
        events.push(`port.reclaim:${port}`);
        return [];
      },
      waitForPortReleasedFn(port) {
        events.push(`port.wait:${port}`);
        return port === 4173 ? portReleasePromise : Promise.resolve(true);
      },
      cleanupIsolatedLibraryDatabaseFn() {
        events.push('database.cleanup');
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  runPromise.then(
    () => {
      settlement = 'resolved';
    },
    () => {
      settlement = 'rejected';
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [chromium] > tests/e2e/specs/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  const hardTimeoutTimer = timerHarness.timers.find((timer) => timer.delay === 1000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');
  assert.ok(hardTimeoutTimer, 'expected the hard timeout timer to be scheduled');

  completionTimer.fn();
  child.emit('exit', 0);
  await Promise.resolve();
  hardTimeoutTimer.fn();
  await Promise.resolve();

  assert.equal(settlement, 'resolved');
  assert.deepEqual(events, [
    'port.reclaim:4173',
    'port.reclaim:4175',
    'database.cleanup',
  ]);

  const result = await runPromise;
  await Promise.resolve();

  assert.equal(result.exitCode, 0);
  assert.equal(settlement, 'resolved');
  assert.deepEqual(events, [
    'port.reclaim:4173',
    'port.reclaim:4175',
    'database.cleanup',
  ]);
});

test('runPlaywrightProcess retains the original hard timeout while run-final awaits natural child close', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const events = [];
  let settlement = 'pending';

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        events.push('process.stop');
      },
      reclaimPortFn(port) {
        events.push(`port.reclaim:${port}`);
        return [];
      },
      async waitForPortReleasedFn(port) {
        events.push(`port.released:${port}`);
        return true;
      },
      cleanupIsolatedLibraryDatabaseFn() {
        events.push('database.cleanup');
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  runPromise.then(
    () => {
      settlement = 'resolved';
    },
    () => {
      settlement = 'rejected';
    },
  );

  const hardTimeoutTimer = timerHarness.timers.find((timer) => timer.delay === 1000);
  assert.ok(hardTimeoutTimer, 'expected the hard timeout timer to be scheduled');

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [chromium] > tests/e2e/specs/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');
  assert.equal(hardTimeoutTimer.cleared, false);

  assert.equal(settlement, 'pending');
  assert.deepEqual(events, []);

  child.emit('exit', 0);
  const result = await runPromise;
  await Promise.resolve();

  assert.equal(result.exitCode, 0);
  assert.equal(settlement, 'resolved');
  assert.deepEqual(events, [
    'port.reclaim:4173',
    'port.reclaim:4175',
    'database.cleanup',
  ]);
});

test('runPlaywrightProcess hard timeout cannot hide reporter cleanup-only errors', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let releasePort;
  let stopCalls = 0;
  const portReleasePromise = new Promise((resolve) => {
    releasePort = resolve;
  });

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        stopCalls += 1;
      },
      reclaimPortFn() {
        return [];
      },
      waitForPortReleasedFn(port) {
        return port === 4173 ? portReleasePromise : Promise.resolve(true);
      },
      cleanupIsolatedLibraryDatabaseFn() {
        throw new Error('cleanup-only race failure');
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  const rejection = assert.rejects(runPromise, /cleanup-only race failure/);

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [chromium] > tests/e2e/specs/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  const hardTimeoutTimer = timerHarness.timers.find((timer) => timer.delay === 1000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');
  assert.ok(hardTimeoutTimer, 'expected the hard timeout timer to be scheduled');

  completionTimer.fn();
  child.emit('exit', 0);
  await Promise.resolve();
  hardTimeoutTimer.fn();
  releasePort(true);

  await rejection;
  assert.equal(stopCalls, 0);
});

test('runPlaywrightProcess hard timeout still rejects while the child is running', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let stopCalls = 0;

  const runPromise = _private.runPlaywrightProcess(
    ['test', 'tests/e2e/specs/sample.spec.js'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        stopCalls += 1;
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );
  const rejection = assert.rejects(
    runPromise,
    /Timed out after 1000 ms while running Playwright/,
  );

  const hardTimeoutTimer = timerHarness.timers.find((timer) => timer.delay === 1000);
  assert.ok(hardTimeoutTimer, 'expected the hard timeout timer to be scheduled');
  hardTimeoutTimer.fn();

  await rejection;
  assert.equal(stopCalls, 1);
});

test('runPlaywrightProcess excludes managed real-app and nondefault configs from forced cleanup-only', async () => {
  const cases = [
    {
      name: 'managed real-app',
      argv: ['test', 'tests/e2e/specs/sample.spec.js'],
      childEnv: {
        PLAYWRIGHT_SERVE_REAL_APP: '1',
        PLAYWRIGHT_REAL_APP_PORT: '5001',
      },
    },
    {
      name: 'nondefault isolated config',
      argv: ['test', '-c', 'playwright.performance.config.cjs'],
      childEnv: {},
    },
  ];

  for (const testCase of cases) {
    const child = createFakeChildProcess();
    const timerHarness = createTimerHarness();
    let cleanupCalls = 0;
    const runPromise = _private.runPlaywrightProcess(testCase.argv, testCase.childEnv, 1000, {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {},
      reclaimPortFn() {
        return [];
      },
      waitForPortReleasedFn: async () => true,
      cleanupIsolatedLibraryDatabaseFn() {
        cleanupCalls += 1;
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    });

    child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [chromium] > tests/e2e/specs/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

    const completionTimer = timerHarness.timers.find((timer) => (
      testCase.name === 'managed real-app' ? timer.delay > 15000 : timer.delay === 15000
    ));
    assert.ok(completionTimer, `expected a completion timer for ${testCase.name}`);
    await completionTimer.fn();
    child.emit('exit', 0);
    const result = await runPromise;

    assert.equal(result.exitCode, 0, testCase.name);
    assert.equal(cleanupCalls, 0, testCase.name);
  }
});

test('runPlaywrightProcess fails closed when a managed real-app child never exits after run-final', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let stopCalls = 0;
  let reclaimCalls = 0;
  let waitCalls = 0;
  const stderrWrites = [];

  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.external-real-app.config.cjs'],
    {
      PLAYWRIGHT_SERVE_REAL_APP: '1',
      PLAYWRIGHT_REAL_APP_PORT: '5001',
      ALBUM_HAVEN_APP_DATABASE_URL: 'postgresql://album_haven_app@localhost/album_haven',
    },
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        stopCalls += 1;
      },
      reclaimPortFn() {
        reclaimCalls += 1;
        return [];
      },
      waitForPortReleasedFn: async () => {
        waitCalls += 1;
        return true;
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: {
        write() {},
      },
      stderr: {
        write(text) { stderrWrites.push(text); },
      },
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [synthetic-large-library] > tests/e2e/syntheticLargeLibrary/sample.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const managedCompletionTimer = timerHarness.timers.find((timer) => timer.delay > 15000);
  assert.ok(managedCompletionTimer, 'expected a longer managed completion fallback timer');
  assert.equal(managedCompletionTimer.cleared, true);
  const hardTimeoutTimer = timerHarness.timers.find((timer) => timer.delay === 1000);
  assert.ok(hardTimeoutTimer, 'expected the original bounded run timeout');
  hardTimeoutTimer.fn();
  const result = await runPromise;

  assert.equal(stopCalls, 1);
  assert.equal(reclaimCalls, 1);
  assert.equal(waitCalls, 0);
  assert.equal(result.exitCode, 1);
  assert.match(stderrWrites.join(''), /"stopReason":"run-timeout-after-authoritative-final"/);
  assert.match(stderrWrites.join(''), /"cleanupOutcome":"completed"/);
});

test('runPlaywrightProcess terminates a never-closing child once when run-final cleanup fails', async () => {
  const child = createFakeChildProcess(4242, { autoCloseOnExit: false });
  const timerHarness = createTimerHarness();
  let stopCalls = 0;
  let ownerWaitCalls = 0;

  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.external-real-app.config.cjs'],
    {
      PLAYWRIGHT_SERVE_REAL_APP: '1',
      PLAYWRIGHT_REAL_APP_PORT: '5001',
      ALBUM_HAVEN_APP_DATABASE_URL: 'postgresql://album_haven_app@localhost/album_haven',
    },
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        stopCalls += 1;
      },
      reclaimPortFn() {
        return [{ pid: 2468, creationIdentity: 'owned-support-process' }];
      },
      async waitForReclaimedProcessesExitedFn() {
        ownerWaitCalls += 1;
        throw new Error('owned support cleanup failed');
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  const hardTimeoutTimer = timerHarness.timers.find((timer) => timer.delay === 1000);
  assert.ok(hardTimeoutTimer, 'expected the original bounded run timeout');
  hardTimeoutTimer.fn();

  await assert.rejects(runPromise, (error) => {
    assert.match(error.message, /owned support cleanup failed/);
    assert.equal(_private.finalizeMainResult(
      { exitCode: 1, lifecycle: error.lifecycle },
      { processObject: { exitCode: null }, stderr: { write() {} } },
    ), 2);
    return true;
  });
  assert.equal(ownerWaitCalls, 1);
  assert.equal(stopCalls, 1);
});

test('runPlaywrightProcess accepts non-real-app completion only after final evidence and natural exit', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let stopCalls = 0;
  let reclaimCalls = 0;
  let waitCalls = 0;
  const waitOptions = [];
  const stderrWrites = [];

  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        stopCalls += 1;
      },
      reclaimPortFn() {
        reclaimCalls += 1;
        return [];
      },
      waitForPortReleasedFn: async (_port, options) => {
        waitCalls += 1;
        waitOptions.push(options);
        return true;
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: {
        write() {},
      },
      stderr: {
        write(text) {
          stderrWrites.push(text);
        },
      },
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [idle-memory] > tests/e2e/performance/idleMemory.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');

  await completionTimer.fn();
  child.emit('exit', 0);
  const result = await runPromise;

  assert.equal(stopCalls, 0);
  assert.equal(reclaimCalls, 2);
  assert.equal(waitCalls, 0);
  assert.deepEqual(waitOptions, []);
  assert.deepEqual(stderrWrites, []);
  assert.equal(result.exitCode, 0);
});

test('runPlaywrightProcess does not impose a post-pass exclusive port-rebinding cooldown', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let stopCalls = 0;
  let reclaimCalls = 0;
  let waitCalls = 0;
  const waitOptions = [];
  const stderrWrites = [];

  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {
        stopCalls += 1;
      },
      reclaimPortFn() {
        reclaimCalls += 1;
        return [];
      },
      waitForPortReleasedFn: async (_port, options) => {
        waitCalls += 1;
        waitOptions.push(options);
        return false;
      },
      readPortOwningProcessesFn() {
        return [];
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: {
        write() {},
      },
      stderr: {
        write(text) {
          stderrWrites.push(text);
        },
      },
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [idle-memory] > tests/e2e/performance/idleMemory.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');

  await completionTimer.fn();
  child.emit('exit', 0);
  const result = await runPromise;

  assert.equal(stopCalls, 0);
  assert.equal(reclaimCalls, 2);
  assert.equal(waitCalls, 0);
  assert.deepEqual(waitOptions, []);
  assert.equal(result.exitCode, 0);
  assert.equal(stderrWrites.join(''), '');
});

test('runPlaywrightProcess never treats a later unrelated port binder as owned cleanup work', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const reclaimOptions = [];

  const runPromise = _private.runPlaywrightProcess(
    ['test', '-c', 'playwright.performance.config.cjs'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {},
      reclaimPortFn(_port, options) {
        reclaimOptions.push(options);
        return [];
      },
      readProcessTreeIdentitiesFn() {
        return [{ pid: child.pid, creationIdentity: 'current-run', depth: 0 }];
      },
      waitForPortReleasedFn: async () => false,
      readPortOwningProcessesFn() {
        return [1234];
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      stdout: {
        write() {},
      },
      stderr: {
        write() {},
      },
    },
  );

  child.stdout.emit('data', Buffer.from(`
Running 1 test using 1 worker

  ok 1 [idle-memory] > tests/e2e/performance/idleMemory.spec.js:1:1 > sample test (1.0s)

  1 passed (1.1s)
${PASS_FINAL_RESULT}
`));

  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer, 'expected the reporter completion timer to be scheduled');

  await completionTimer.fn();
  child.emit('exit', 0);
  const result = await runPromise;
  assert.equal(result.exitCode, 0);
  assert.equal(reclaimOptions.length, 2);
  assert.deepEqual(reclaimOptions[0].allowedOwners, [{
    pid: child.pid,
    creationIdentity: 'current-run',
    depth: 0,
  }]);
});

test('top-level lifecycle leaves a later unrelated binder alive after inner settlement', async () => {
  let binderAlive = false;
  let cleanupCalls = 0;
  let destructivePortReleaseCalls = 0;
  const passivelyInspectedPorts = [];

  const result = await _private.runManagedPlaywrightAttempt({
    passthroughArgv: ['test', '-c', 'playwright.performance.config.cjs'],
    childEnv: {},
    runTimeoutMs: 1000,
    managesScanApp: false,
    servesRealApp: false,
    supportAppPort: 4173,
    realAppPort: 5001,
    managedPorts: [5001],
    ownedIsolatedTempRoot: '',
    isHeadless: true,
    browserName: 'chromium',
    async runPlaywrightProcessFn() {
      binderAlive = true;
      return { exitCode: 0 };
    },
    cleanupIsolatedE2ETempRootsFn() {
      cleanupCalls += 1;
    },
    reportManagedPortOwnersFn(port) {
      assert.equal(binderAlive, true);
      passivelyInspectedPorts.push(port);
      return [9090];
    },
    async ensurePortReleasedFn() {
      destructivePortReleaseCalls += 1;
      binderAlive = false;
      return true;
    },
  });

  assert.equal(result.exitCode, 0);
  assert.equal(result.lifecycle.managedAttempt.tempCleanup.status, 'completed');
  assert.equal(result.lifecycle.managedAttempt.passivePortDiagnostics[0].status, 'completed');
  assert.equal(cleanupCalls, 1);
  assert.deepEqual(passivelyInspectedPorts, [5001]);
  assert.equal(destructivePortReleaseCalls, 0);
  assert.equal(binderAlive, true);
});

test('owned temp cleanup failure rejects authoritative pass while passive diagnostics remain best effort', async () => {
  const result = await _private.runManagedPlaywrightAttempt({
    passthroughArgv: ['test', '-c', 'playwright.performance.config.cjs'],
    childEnv: {},
    runTimeoutMs: 1000,
    managesScanApp: false,
    servesRealApp: false,
    supportAppPort: 4173,
    realAppPort: 5001,
    managedPorts: [5001],
    ownedIsolatedTempRoot: 'owned-temp-root',
    isHeadless: true,
    browserName: 'chromium',
    async runPlaywrightProcessFn() {
      return {
        exitCode: 0,
        lifecycle: {
          authoritativeResult: {
            status: 'passed',
            total: 1,
            completed: 1,
            failed: 0,
            skipped: 0,
            errors: 0,
          },
          exitReason: 'authoritative-pass',
        },
      };
    },
    cleanupIsolatedE2ETempRootsFn() {
      throw new Error('temp cleanup diagnostic failed');
    },
    reportManagedPortOwnersFn() {
      throw new Error('passive port diagnostic failed');
    },
  });

  assert.equal(result.exitCode, 1);
  assert.equal(result.lifecycle.exitReason, 'owned-temp-cleanup-error');
  assert.equal(_private.hasCompletedAuthoritativePassLifecycle(result), false);
  assert.equal(result.lifecycle.managedAttempt.tempCleanup.status, 'failed');
  assert.deepEqual(result.lifecycle.managedAttempt.tempCleanup.error, { name: 'Error' });
  assert.equal(result.lifecycle.managedAttempt.passivePortDiagnostics[0].status, 'failed');
  assert.deepEqual(
    result.lifecycle.managedAttempt.passivePortDiagnostics[0].error,
    { name: 'Error' },
  );
});

test('owned port capture rejection preserves safe context before database cleanup', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  let databaseCleanupCalls = 0;
  const runPromise = _private.runPlaywrightProcess(['test'], {}, 1000, {
    spawnFn() { return child; },
    stopProcessTreeFn() {},
    reclaimPortFn() { return []; },
    readProcessTreeIdentitiesFn() { return []; },
    readPortOwningProcessIdentitiesFn() {
      throw Object.assign(new Error('port identity probe failed: password="hidden" C:\\private\\music.mp3'), { code: 'EACCES' });
    },
    cleanupIsolatedLibraryDatabaseFn() { databaseCleanupCalls += 1; },
    setTimeoutFn: timerHarness.setTimeoutFn,
    clearTimeoutFn: timerHarness.clearTimeoutFn,
    stdout: { write() {} }, stderr: { write() {} },
  });
  child.stdout.emit('data', Buffer.from(`Running 1 test using 1 worker\n1 passed (1.1s)\n${PASS_FINAL_RESULT.replace('"run-final"', '"tests-complete"')}\n`));
  child.stdout.emit('data', Buffer.from(`${PASS_FINAL_RESULT}\n`));
  await timerHarness.timers.find((timer) => timer.delay === 15000).fn();
  child.emit('exit', 0);
  await assert.rejects(runPromise, (error) => {
    assert.equal(databaseCleanupCalls, 0);
    assert.equal(error.lifecycle.exitReason, 'owned-process-cleanup-error');
    const diagnostic = _private.buildAuthoritativePassFinalDecisionDiagnostic({
      lifecycle: { fakeDatabaseCleanup: { status: 'failed', error } },
    });
    const failures = diagnostic.fakeDatabaseCleanup.error.cleanup.failures;
    assert.ok(failures.length > 0);
    assert.equal(failures[0].cleanup.phase, 'capture-port-owner');
    assert.equal(failures[0].cleanup.error.code, 'EACCES');
    assert.ok(Number.isInteger(failures[0].cleanup.port));
    assert.match(failures[0].cleanup.message, /port identity probe failed/);
    assert.doesNotMatch(JSON.stringify(diagnostic), /hidden|private|music\.mp3/);
    return true;
  });
});

test('owned cleanup diagnostics redact secrets and paths without hiding the exception', () => {
  let failure;
  assert.throws(() => _private.cleanupIsolatedLibraryDatabase({
    PGPASSWORD: 'raw-environment-secret',
    DATABASE_APP_URL: 'postgresql://user:password@host/database',
  }, { runCommandFn() {
    return {
      status: 1, signal: null,
      stderr: 'Traceback\nFile "N:\\Music\\Private Artist\\song.mp3"\n'
        + 'RuntimeError: ownership lock unavailable\n'
        + 'postgresql://other:credentials@host/db https://private.example/image\n'
        + 'password="hidden phrase" raw-environment-secret\n'
        + '{"token":"unlisted-json-secret"} {\'password\': \'unlisted-dict-secret\'}\n'
        + 'Authorization: Bearer unlisted-auth-secret\n'
        + '/mnt/music/private/song.flac\n\\\\server\\music\\track.mp3\n',
      stdout: 'cleanup phase: acquire',
    };
  } }), (error) => { failure = error; return true; });
  const diagnostic = _private.buildAuthoritativePassFinalDecisionDiagnostic({
    lifecycle: { fakeDatabaseCleanup: { status: 'failed', error: failure } },
  });
  const cleanup = diagnostic.fakeDatabaseCleanup.error.cleanup;
  assert.equal(cleanup.exitCode, 1);
  assert.match(cleanup.stderr, /RuntimeError: ownership lock unavailable/);
  assert.equal(cleanup.stdout, 'cleanup phase: acquire');
  assert.doesNotMatch(JSON.stringify(diagnostic), /raw-environment-secret|hidden phrase|unlisted-|credentials|private\.example|Private Artist|song\.flac|track\.mp3|postgresql:\/\//);
  assert.equal(failure.message, 'Isolated library database cleanup failed.');
});

test('owned cleanup diagnostics preserve bounded spawn failure context', () => {
  let failure;
  assert.throws(() => _private.cleanupIsolatedLibraryDatabase({}, { runCommandFn() {
    return { status: null, signal: 'SIGTERM',
      error: Object.assign(new Error('spawn C:\\private\\python.exe timed out'), { code: 'ETIMEDOUT' }),
      stderr: 'x'.repeat(10000), stdout: '',
    };
  } }), (error) => { failure = error; return true; });
  const diagnostic = _private.buildAuthoritativePassFinalDecisionDiagnostic({
    lifecycle: { fakeDatabaseCleanup: { status: 'failed', error: failure } },
  });
  const cleanup = diagnostic.fakeDatabaseCleanup.error.cleanup;
  assert.equal(cleanup.exitCode, null);
  assert.equal(cleanup.signal, 'SIGTERM');
  assert.deepEqual(cleanup.spawnError, { name: 'Error', code: 'ETIMEDOUT' });
  assert.equal(cleanup.stderr.length, 2048);
  assert.doesNotMatch(cleanup.message, /private|python\.exe/);
});

test('authoritative pass cleanup rejection carries safe final-decision evidence', async () => {
  const child = createFakeChildProcess();
  const timerHarness = createTimerHarness();
  const runPromise = _private.runPlaywrightProcess(
    ['test'],
    {},
    1000,
    {
      spawnFn() {
        return child;
      },
      stopProcessTreeFn() {},
      reclaimPortFn() {
        return [];
      },
      readProcessTreeIdentitiesFn() {
        return [];
      },
      setTimeoutFn: timerHarness.setTimeoutFn,
      clearTimeoutFn: timerHarness.clearTimeoutFn,
      cleanupIsolatedLibraryDatabaseFn() {
        _private.cleanupIsolatedLibraryDatabase({}, { runCommandFn() {
          return { status: 1, stderr: 'RuntimeError: ownership lock unavailable' };
        } });
      },
      stdout: { write() {} },
      stderr: { write() {} },
    },
  );

  child.stdout.emit('data', Buffer.from(`Running 1 test using 1 worker\n1 passed (1.1s)\n${PASS_FINAL_RESULT}\n`));
  const completionTimer = timerHarness.timers.find((timer) => timer.delay === 15000);
  assert.ok(completionTimer);
  await completionTimer.fn();
  child.emit('exit', 0);

  await assert.rejects(runPromise, (error) => {
    assert.equal(error.lifecycle.authoritativeResult.status, 'passed');
    assert.equal(error.lifecycle.fakeDatabaseCleanup.status, 'failed');
    assert.equal(error.lifecycle.fakeDatabaseCleanup.error.name, 'Error');
    const diagnostic = _private.buildAuthoritativePassFinalDecisionDiagnostic({ lifecycle: error.lifecycle });
    assert.equal(diagnostic.fakeDatabaseCleanup.error.cleanup.exitCode, 1);
    assert.equal(diagnostic.fakeDatabaseCleanup.error.cleanup.stderr, 'RuntimeError: ownership lock unavailable');
    assert.equal(error.lifecycle.exitReason, 'fake-database-cleanup-error');
    return true;
  });
});

test('owned scan teardown failure records all remaining cleanup evidence before failing closed', async () => {
  let tempCleanupCalls = 0;
  const passivelyInspectedPorts = [];
  await assert.rejects(
    _private.runManagedPlaywrightAttempt({
      passthroughArgv: ['test', '-c', 'playwright.scan-performance.config.cjs'],
      childEnv: {},
      runTimeoutMs: 1000,
      managesScanApp: true,
      servesRealApp: false,
      supportAppPort: 4173,
      realAppPort: 5001,
      managedPorts: [4173, 4175],
      ownedIsolatedTempRoot: 'owned-temp-root',
      isHeadless: true,
      browserName: 'chromium',
      async startManagedScanAppFn() {
        return { pid: 1234 };
      },
      async stopManagedScanAppFn() {
        throw new Error('owned scan teardown failed');
      },
      async runPlaywrightProcessFn() {
        return {
          exitCode: 0,
          lifecycle: {
            authoritativeResult: {
              phase: 'run-final',
              status: 'passed',
              total: 1,
              completed: 1,
              failed: 0,
              skipped: 0,
              errors: 0,
            },
            fakeDatabaseCleanup: { status: 'not-required', error: null },
            exitReason: 'authoritative-pass',
          },
        };
      },
      cleanupIsolatedE2ETempRootsFn() {
        tempCleanupCalls += 1;
        return ['owned-temp-root'];
      },
      reportManagedPortOwnersFn(port) {
        passivelyInspectedPorts.push(port);
        return [];
      },
    }),
    (error) => {
      assert.match(error.message, /owned scan teardown failed/);
      assert.equal(error.lifecycle.exitReason, 'managed-scan-cleanup-error');
      assert.equal(error.lifecycle.managedAttempt.scanAppCleanup.status, 'failed');
      assert.deepEqual(error.lifecycle.managedAttempt.scanAppCleanup.error, {
        name: 'Error',
      });
      assert.equal(error.lifecycle.managedAttempt.tempCleanup.status, 'pending');
      assert.equal(error.lifecycle.managedAttempt.tempCleanup.removedCount, 0);
      assert.deepEqual(
        error.lifecycle.managedAttempt.passivePortDiagnostics.map(({ port, status }) => ({ port, status })),
        [
          { port: 4173, status: 'completed' },
          { port: 4175, status: 'completed' },
        ],
      );
      return true;
    },
  );
  assert.equal(tempCleanupCalls, 0);
  assert.deepEqual(passivelyInspectedPorts, [4173, 4175]);
});

test('main final decision preserves the process cleanup failure exit code', () => {
  const cases = [
    { name: 'reserved result', resultCode: 2, expected: 2 },
    { name: 'reserved prior exit', priorCode: 2, expected: 2 },
    ...['scanAppCleanup', 'isolatedAppCleanup'].flatMap((stage) => (
      ['failed', 'pending', 'running'].map((status) => ({
        name: `${stage}:${status}`, stage, status, expected: 2,
      }))
    )),
    { name: 'scan cleanup error', reason: 'managed-scan-cleanup-error', expected: 2 },
    { name: 'isolated cleanup error', reason: 'managed-isolated-app-cleanup-error', expected: 2 },
    { name: 'ordinary test failure after completed cleanup', expected: 1 },
  ];
  const actual = cases.map((testCase) => {
    const processObject = { exitCode: testCase.priorCode ?? null };
    const managedAttempt = {
      scanAppCleanup: { status: 'completed' },
      isolatedAppCleanup: { status: 'completed' },
    };
    if (testCase.stage) managedAttempt[testCase.stage].status = testCase.status;
    const exitCode = _private.finalizeMainResult({
      exitCode: testCase.resultCode ?? 1,
      lifecycle: {
        exitReason: testCase.reason ?? 'authoritative-fail',
        authoritativeResult: {
          phase: 'run-final', status: 'failed', total: 1, completed: 1,
          failed: 1, skipped: 0, errors: 0,
        },
        managedAttempt,
      },
    }, { processObject, stderr: { write() {} } });
    return [testCase.name, exitCode, processObject.exitCode];
  });
  assert.deepEqual(actual, cases.map(({ name, expected }) => [name, expected, expected]));
});

test('main final decision reports every post-pass lifecycle stage before returning nonzero', () => {
  const writes = [];
  const processObject = { exitCode: null };
  const exitCode = _private.finalizeMainResult(
    {
      exitCode: 1,
      lifecycle: {
        authoritativeResult: {
          phase: 'run-final',
          status: 'passed',
          total: 3,
          completed: 3,
          failed: 0,
          skipped: 0,
          errors: 0,
        },
        fakeDatabaseCleanup: { status: 'failed', error: { name: 'Error', code: '', message: 'cleanup failed' } },
        managedAttempt: {
          attemptReturn: { exitCode: 0, exitReason: 'authoritative-pass' },
          tempCleanup: { status: 'completed', removedCount: 1, error: null },
          passivePortDiagnostics: [
            { port: 4173, status: 'failed', ownerCount: 0, error: { name: 'Error', code: '', message: 'probe failed' } },
          ],
        },
        exitReason: 'fake-database-cleanup-error',
      },
    },
    {
      processObject,
      stderr: { write(text) { writes.push(text); } },
    },
  );

  assert.equal(exitCode, 2);
  assert.equal(processObject.exitCode, 2);
  assert.equal(writes.length, 1);
  assert.match(writes[0], /^\[playwright-wrapper-final-decision\] /);
  const payload = JSON.parse(writes[0].slice(writes[0].indexOf('{')));
  assert.deepEqual(payload.attemptReturn, { exitCode: 0, exitReason: 'authoritative-pass' });
  assert.equal(payload.fakeDatabaseCleanup.status, 'failed');
  assert.equal(payload.tempCleanup.status, 'completed');
  assert.equal(payload.passivePortDiagnostics[0].status, 'failed');
  assert.deepEqual(payload.finalSummary, {
    phase: 'run-final',
    status: 'passed',
    total: 3,
    completed: 3,
    failed: 0,
    skipped: 0,
    errors: 0,
    listOnly: false,
  });
  assert.equal(payload.exitReason, 'fake-database-cleanup-error');
});

test('final-decision marker never exposes raw credential URL, private path, or command text', () => {
  const writes = [];
  const sensitiveMessage = [
    'postgresql://owner:sentinel-password@localhost/private?sslkey=sentinel-key',
    'C:\\Users\\PrivateOwner\\Music\\secret.flac',
    'powershell.exe -Command sentinel-command',
  ].join(' | ');
  _private.finalizeMainResult(
    {
      exitCode: 1,
      lifecycle: {
        authoritativeResult: {
          phase: 'run-final',
          status: 'passed',
          total: 1,
          completed: 1,
          failed: 0,
          skipped: 0,
          errors: 0,
        },
        fakeDatabaseCleanup: {
          status: 'failed',
          error: { name: 'Error', code: 'ESECRET', message: sensitiveMessage },
        },
        managedAttempt: {
          attemptReturn: { exitCode: 0, exitReason: 'authoritative-pass' },
          scanAppCleanup: {
            status: 'failed',
            error: { name: 'Error', code: 'ESECRET', message: sensitiveMessage },
          },
          tempCleanup: {
            status: 'failed',
            error: { name: 'Error', code: 'ESECRET', message: sensitiveMessage },
          },
          passivePortDiagnostics: [{
            port: 4173,
            status: 'failed',
            ownerCount: 0,
            error: { name: 'Error', code: 'ESECRET', message: sensitiveMessage },
          }],
        },
        exitReason: 'managed-scan-cleanup-error',
      },
    },
    {
      processObject: { exitCode: null },
      stderr: { write(text) { writes.push(text); } },
    },
  );

  assert.equal(writes.length, 1);
  assert.doesNotMatch(writes[0], /sentinel-password|sentinel-key|PrivateOwner|secret\.flac|sentinel-command/);
  assert.match(writes[0], /"name":"Error","code":"ESECRET"/);
});

test('final-decision marker rebuilds injected lifecycle data from a closed safe schema', () => {
  const writes = [];
  const sentinel = 'postgresql://owner:sentinel-password@localhost/private?token=sentinel-query'
    + ' C:\\Users\\SentinelOwner\\secret.flac powershell.exe -Command sentinel-command';
  _private.finalizeMainResult(
    {
      exitCode: 1,
      lifecycle: {
        authoritativeResult: {
          phase: 'run-final',
          status: 'passed',
          total: 1,
          completed: 1,
          failed: 0,
          skipped: 0,
          errors: 0,
          injected: sentinel,
        },
        fakeDatabaseCleanup: {
          status: sentinel,
          injected: sentinel,
          error: { name: sentinel, code: sentinel, message: sentinel, command: sentinel },
        },
        managedAttempt: {
          attemptReturn: {
            exitCode: 0,
            exitReason: sentinel,
            message: sentinel,
            command: sentinel,
            extra: sentinel,
          },
          scanAppCleanup: {
            status: sentinel,
            injected: sentinel,
            error: { name: sentinel, code: sentinel, message: sentinel },
          },
          isolatedAppCleanup: {
            status: sentinel,
            injected: sentinel,
            error: { name: sentinel, code: sentinel, message: sentinel },
          },
          tempCleanup: {
            status: sentinel,
            removedCount: 2,
            injected: sentinel,
            error: { name: sentinel, code: sentinel, message: sentinel },
          },
          passivePortDiagnostics: [{
            port: 4173,
            status: sentinel,
            ownerCount: 2,
            injected: sentinel,
            error: { name: sentinel, code: sentinel, message: sentinel },
          }],
          injected: sentinel,
        },
        exitReason: sentinel,
        injected: sentinel,
      },
    },
    {
      processObject: { exitCode: null },
      stderr: { write(text) { writes.push(text); } },
    },
  );

  assert.equal(writes.length, 1);
  assert.doesNotMatch(
    writes[0],
    /sentinel-password|sentinel-query|SentinelOwner|secret\.flac|sentinel-command/,
  );
  const payload = JSON.parse(writes[0].slice(writes[0].indexOf('{')));
  assert.deepEqual(payload, {
    wrapperExitCode: 2,
    attemptReturn: { exitCode: 0, exitReason: 'unknown' },
    fakeDatabaseCleanup: { status: 'unknown', error: null },
    scanAppCleanup: { status: 'unknown', error: null },
    isolatedAppCleanup: { status: 'unknown', error: null },
    tempCleanup: { status: 'unknown', error: null, removedCount: 2 },
    passivePortDiagnostics: [{
      port: 4173,
      status: 'unknown',
      error: null,
      ownerCount: 2,
    }],
    finalSummary: {
      phase: 'run-final',
      status: 'passed',
      total: 1,
      completed: 1,
      failed: 0,
      skipped: 0,
      errors: 0,
      listOnly: false,
    },
    exitReason: 'unknown',
  });
});

test('failed authoritative markers survive managed isolated cleanup as a nonzero OS exit', () => {
  const runnerPath = path.resolve(__dirname, '..', '..', 'scripts', 'run-playwright.cjs');
  const script = `
    const { EventEmitter } = require('node:events');
    const { _private } = require(${JSON.stringify(runnerPath)});
    const nonce = 'failed-managed-cleanup-process-boundary';
    const child = new EventEmitter();
    child.pid = 4242;
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();
    child.kill = () => {};
    let databaseCleanupCalls = 0;

    (async () => {
      const runPromise = _private.runPlaywrightProcess(
        ['test', 'tests/e2e/specs/lastfmProductionPath.spec.js'],
        {},
        10000,
        {
          resultNonce: nonce,
          spawnFn() { return child; },
          stopProcessTreeFn() {},
          reclaimPortFn() { return []; },
          waitForPortReleasedFn: async () => true,
          waitForReclaimedProcessesExitedFn: async () => {},
          readPortOwningProcessesFn() { return []; },
          readProcessTreeIdentitiesFn() { return []; },
          cleanupIsolatedLibraryDatabaseFn() { databaseCleanupCalls += 1; },
          stdout: { write() {} },
          stderr: { write() {} },
        },
      );
      setImmediate(() => {
        child.stdout.emit('data', Buffer.from(
          '[album-haven-playwright-result] '
          + JSON.stringify({
            version: 1,
            phase: 'tests-complete',
            nonce,
            status: 'failed',
            total: 1,
            completed: 1,
            failed: 1,
            skipped: 0,
            errors: 0,
          })
          + '\\n[album-haven-playwright-result] '
          + JSON.stringify({
            version: 1,
            phase: 'run-final',
            nonce,
            status: 'failed',
            total: 1,
            completed: 1,
            failed: 1,
            skipped: 0,
            errors: 0,
          })
          + '\\n',
        ));
        child.emit('exit', 0, null);
        child.emit('close', 0, null);
      });
      const result = await runPromise;
      if (databaseCleanupCalls !== 1) throw new Error('expected one isolated database cleanup');
      if (result.lifecycle.fakeDatabaseCleanup.status !== 'completed') {
        throw new Error('expected completed isolated database cleanup lifecycle');
      }
      process.stdout.write(JSON.stringify({
        wrapperExitCode: result.exitCode,
        databaseCleanupCalls,
        finalStatus: result.lifecycle.authoritativeResult?.status,
      }));
      _private.finalizeMainResult(result, { stderr: { write() {} } });
    })().catch((error) => {
      console.error(error);
      process.exitCode = 99;
    });
  `;

  const result = spawnSync(process.execPath, ['-e', script], {
    cwd: path.resolve(__dirname, '..', '..'),
    encoding: 'utf8',
    windowsHide: true,
  });

  assert.equal(result.status, 1, result.stderr);
  assert.deepEqual(JSON.parse(result.stdout), {
    wrapperExitCode: 1,
    databaseCleanupCalls: 1,
    finalStatus: 'failed',
  });
});

test('main process boundary preserves pass zero and fails test or no-tests outcomes', () => {
  const cases = [
    {
      name: 'pass',
      result: {
        exitCode: 0,
        lifecycle: {
          authoritativeResult: {
            phase: 'run-final',
            status: 'passed',
            total: 1,
            completed: 1,
            failed: 0,
            skipped: 0,
            errors: 0,
          },
          fakeDatabaseCleanup: { status: 'not-required', error: null },
          exitReason: 'authoritative-pass',
        },
      },
      expected: 0,
    },
    {
      name: 'failed test',
      result: {
        exitCode: 1,
        lifecycle: {
          authoritativeResult: {
            phase: 'run-final',
            status: 'failed',
            total: 1,
            completed: 1,
            failed: 1,
            skipped: 0,
            errors: 0,
          },
        },
      },
      expected: 1,
    },
    {
      name: 'unverified zero result',
      result: { exitCode: 0 },
      expected: 1,
    },
    {
      name: 'ordinary incomplete zero result',
      result: {
        exitCode: 0,
        lifecycle: {
          authoritativeResult: {
            phase: 'run-final',
            status: 'passed',
            total: 2,
            completed: 0,
            failed: 0,
            skipped: 0,
            errors: 0,
          },
          listOnly: false,
          fakeDatabaseCleanup: { status: 'not-required', error: null },
          exitReason: 'authoritative-pass',
        },
      },
      expected: 1,
    },
    {
      name: 'explicit list-only zero result',
      result: {
        exitCode: 0,
        lifecycle: {
          authoritativeResult: {
            phase: 'run-final',
            status: 'passed',
            total: 2,
            completed: 0,
            failed: 0,
            skipped: 0,
            errors: 0,
          },
          listOnly: true,
          fakeDatabaseCleanup: { status: 'not-required', error: null },
          exitReason: 'authoritative-pass',
        },
      },
      expected: 0,
    },
    {
      name: 'no tests collected',
      result: {
        exitCode: 1,
        lifecycle: {
          authoritativeResult: {
            phase: 'run-final',
            status: 'failed',
            total: 0,
            completed: 0,
            failed: 0,
            skipped: 0,
            errors: 1,
          },
        },
      },
      expected: 1,
    },
  ];

  for (const testCase of cases) {
    const processObject = { exitCode: null };
    const exitCode = _private.finalizeMainResult(testCase.result, {
      processObject,
      stderr: { write() {} },
    });
    assert.equal(exitCode, testCase.expected, testCase.name);
    assert.equal(processObject.exitCode, testCase.expected, testCase.name);
  }
});

test('browserless runner self-probe budget stays separate from the production default', () => {
  assert.equal(BROWSERLESS_RUNNER_SELF_PROBE_CHILD_BUDGET_MS, 20_000);
  assert.equal(_private.resolveRunTimeoutMs(), 3_000_000);
});

test('direct Node runner entrypoint explicitly exits zero for pass and one for failed spec or no-tests', async () => {
  const runnerSource = fs.readFileSync(RUNNER_ENTRYPOINT, 'utf8');
  assert.match(runnerSource, /main\(\)\.then\([\s\S]*finalizeMainResult\(result\)[\s\S]*process\.exit\(exitCode\)/);
  assert.match(runnerSource, /finalizeMainResult\(\{ exitCode: 1, lifecycle \}\)[\s\S]*process\.exit\(exitCode\)/);

  const callerRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-caller-owned-root-'));
  const callerSentinel = path.join(callerRoot, 'caller-owned.txt');
  fs.writeFileSync(callerSentinel, 'preserve', 'utf8');
  try {
    const passing = await runBrowserlessRunnerEntrypointProbe({
      outcome: 'actual',
      env: { ALBUM_HAVEN_E2E_TEMP_ROOT: callerRoot },
    });
    assert.equal(passing.signal, null, `${passing.stderr}\n${passing.stdout}`);
    assert.equal(passing.status, 0, `${passing.stderr}\n${passing.stdout}`);
    const passingPayloads = parseFinalResultPayloads(passing.stdout);
    assert.equal(passingPayloads.at(-1)?.phase, 'run-final');
    assert.equal(passingPayloads.at(-1)?.status, 'passed');
    assert.match(passing.stderr, /\[playwright-wrapper-final-decision\]/);
    assert.match(passing.stderr, /"wrapperExitCode":0/);
    assert.match(passing.stderr, /"exitReason":"authoritative-pass"/);
    assert.equal(fs.readFileSync(callerSentinel, 'utf8'), 'preserve');
  } finally {
    fs.rmSync(callerRoot, { recursive: true, force: true });
  }

  const listOnly = await runBrowserlessRunnerEntrypointProbe({
    outcome: 'actual',
    listOnly: true,
  });
  assert.equal(listOnly.signal, null, `${listOnly.stderr}\n${listOnly.stdout}`);
  assert.equal(listOnly.status, 0, `${listOnly.stderr}\n${listOnly.stdout}`);
  assert.match(listOnly.stderr, /"wrapperExitCode":0/);
  assert.match(listOnly.stderr, /"listOnly":true/);

  const failing = await runBrowserlessRunnerEntrypointProbe({ outcome: 'expected' });
  assert.equal(failing.signal, null, `${failing.stderr}\n${failing.stdout}`);
  assert.equal(failing.status, 1, `${failing.stderr}\n${failing.stdout}`);
  const failingPayloads = parseFinalResultPayloads(failing.stdout);
  assert.deepEqual(
    failingPayloads.map(({ phase, status }) => ({ phase, status })),
    [
      { phase: 'tests-complete', status: 'failed' },
      { phase: 'run-final', status: 'failed' },
    ],
  );
  assert.equal(new Set(failingPayloads.map(({ nonce }) => nonce)).size, 1);

  const noTests = await runBrowserlessRunnerEntrypointProbe({ outcome: 'actual', noTests: true });
  assert.equal(noTests.signal, null, `${noTests.stderr}\n${noTests.stdout}`);
  assert.equal(noTests.status, 1, `${noTests.stderr}\n${noTests.stdout}`);
  const noTestsPayloads = parseFinalResultPayloads(noTests.stdout);
  assert.equal(noTestsPayloads.at(0)?.phase, 'run-error');
  assert.equal(noTestsPayloads.at(-1)?.phase, 'run-final');
  assert.ok(noTestsPayloads.every(({ status }) => status === 'failed'));
  assert.equal(new Set(noTestsPayloads.map(({ nonce }) => nonce)).size, 1);
});

test('failed lifecycle markers latch OS failure through delayed close and cleanup via direct exe and node.cmd', {
  skip: process.platform !== 'win32',
}, () => {
  for (const launcher of ['direct-exe', 'node.cmd']) {
    const result = runFailureLatchProcessBoundaryProbe({ launcher, mode: 'delayed-close' });
    assert.equal(result.signal, null, `${launcher}: ${result.stderr}\n${result.stdout}`);
    assert.equal(result.status, 1, `${launcher}: ${result.stderr}\n${result.stdout}`);
    assert.match(result.stderr, /\[playwright-wrapper-failure-latched\]/, launcher);
    assert.match(result.stderr, /\[WebServer\] delayed close log/, launcher);
    assert.match(result.stderr, /\[playwright-wrapper-final-decision\]/, launcher);
    assert.match(result.stderr, /"wrapperExitCode":1/, launcher);
    assert.match(result.stderr, /"phase":"run-final","status":"failed"/, launcher);
    const lifecycle = JSON.parse(result.stdout.trim());
    assert.deepEqual(lifecycle, {
      cleanupCalls: 1,
      wrapperExitCode: 1,
      cleanupStatus: 'completed',
    });
  }
});

test('authenticated failure latch survives natural event-loop escape without lifecycle settlement', () => {
  const result = runFailureLatchProcessBoundaryProbe({
    launcher: 'direct-exe',
    mode: 'natural-escape',
  });

  assert.equal(result.signal, null, `${result.stderr}\n${result.stdout}`);
  assert.equal(result.status, 1, `${result.stderr}\n${result.stdout}`);
  assert.match(result.stderr, /\[playwright-wrapper-failure-latched\]/);
  assert.match(result.stderr, /"phase":"run-error"/);
  assert.doesNotMatch(result.stderr, /\[playwright-wrapper-final-decision\]/);
});

test('performance run-final failure latches before absent or delayed flush on natural escape', () => {
  for (const mode of ['performance-no-flush', 'performance-delayed-flush']) {
    const result = runFailureLatchProcessBoundaryProbe({
      launcher: 'direct-exe',
      mode,
    });
    assert.equal(result.signal, null, `${mode}: ${result.stderr}\n${result.stdout}`);
    assert.equal(result.status, 1, `${mode}: ${result.stderr}\n${result.stdout}`);
    assert.match(result.stderr, /\[playwright-wrapper-failure-latched\]/, mode);
    assert.match(result.stderr, /"phase":"run-final"/, mode);
    assert.doesNotMatch(result.stderr, /\[playwright-wrapper-final-decision\]/, mode);
    if (mode === 'performance-delayed-flush') {
      assert.match(result.stderr, /\[probe-performance-flush-delayed\]/);
    }
  }
});

test('real runner entrypoint fails an all-skipped suite but passes a mixed pass-and-skip suite', async () => {
  const repoRoot = path.resolve(__dirname, '..', '..');
  const playwrightTestPath = path.join(repoRoot, 'node_modules', '@playwright', 'test');
  const actualNonceEnv = _private.PLAYWRIGHT_FINAL_RESULT_NONCE_ENV;
  const reviewNamedNonceEnv = 'ALBUM_HAVEN_PLAYWRIGHT_FINAL_RESULT_NONCE';
  const diagnosticSecret = 'postgresql://owner:all-skipped-sentinel@localhost/private';
  const allSkipped = await runBrowserlessRunnerEntrypointProbe({
    specSource: `
      const { expect, test } = require(${JSON.stringify(playwrightTestPath)});
      test('discovered but intentionally skipped', async ({}, testInfo) => {
        expect(process.env[${JSON.stringify(reviewNamedNonceEnv)}]).toBeUndefined();
        expect(process.env[${JSON.stringify(actualNonceEnv)}]).toBeUndefined();
        const workerVisibleState = JSON.stringify({
          envKeys: Object.keys(process.env),
          config: testInfo.config,
          project: testInfo.project,
        }).toLowerCase();
        expect(workerVisibleState).not.toContain('album_haven_playwright_final_result_nonce');
        expect(workerVisibleState).not.toContain('album_haven_playwright_result_nonce');
        test.skip(true, 'intentional skip after worker nonce privacy assertions');
      });
    `,
    env: { ALBUM_HAVEN_PRIVATE_DIAGNOSTIC_PROBE: diagnosticSecret },
  });

  assert.equal(allSkipped.signal, null, `${allSkipped.stderr}\n${allSkipped.stdout}`);
  assert.equal(allSkipped.status, 1, `${allSkipped.stderr}\n${allSkipped.stdout}`);
  const allSkippedPayloads = parseFinalResultPayloads(allSkipped.stdout);
  assert.deepEqual(
    allSkippedPayloads.map(({ phase, status }) => ({ phase, status })),
    [
      { phase: 'tests-complete', status: 'failed' },
      { phase: 'run-final', status: 'failed' },
    ],
  );
  assert.ok(allSkippedPayloads.every((payload) => (
    payload.nonce
    && payload.nonce === allSkippedPayloads[0].nonce
    && payload.total === 1
    && payload.completed === 1
    && payload.failed === 0
    && payload.skipped === 1
    && payload.errors === 0
  )));
  assert.doesNotMatch(`${allSkipped.stdout}\n${allSkipped.stderr}`, /all-skipped-sentinel/);

  const mixed = await runBrowserlessRunnerEntrypointProbe({
    specSource: `
      const { expect, test } = require(${JSON.stringify(playwrightTestPath)});
      test('passing test', async ({}, testInfo) => {
        expect(process.env[${JSON.stringify(reviewNamedNonceEnv)}]).toBeUndefined();
        expect(process.env[${JSON.stringify(actualNonceEnv)}]).toBeUndefined();
        const workerVisibleState = JSON.stringify({
          envKeys: Object.keys(process.env),
          config: testInfo.config,
          project: testInfo.project,
        }).toLowerCase();
        expect(workerVisibleState).not.toContain('album_haven_playwright_final_result_nonce');
        expect(workerVisibleState).not.toContain('album_haven_playwright_result_nonce');
      });
      test.skip('intentionally skipped companion', () => {});
    `,
    env: { ALBUM_HAVEN_PRIVATE_DIAGNOSTIC_PROBE: diagnosticSecret },
  });

  assert.equal(mixed.signal, null, `${mixed.stderr}\n${mixed.stdout}`);
  assert.equal(mixed.status, 0, `${mixed.stderr}\n${mixed.stdout}`);
  const mixedPayloads = parseFinalResultPayloads(mixed.stdout);
  assert.deepEqual(
    mixedPayloads.map(({ phase, status }) => ({ phase, status })),
    [
      { phase: 'tests-complete', status: 'passed' },
      { phase: 'run-final', status: 'passed' },
    ],
  );
  assert.ok(mixedPayloads.every((payload) => (
    payload.nonce
    && payload.nonce === mixedPayloads[0].nonce
    && payload.total === 2
    && payload.completed === 2
    && payload.failed === 0
    && payload.skipped === 1
    && payload.errors === 0
  )));
  assert.doesNotMatch(`${mixed.stdout}\n${mixed.stderr}`, /all-skipped-sentinel/);
});

test('real runner entrypoint main rejection sets a nonzero OS status before Playwright starts', () => {
  const repoRoot = path.resolve(__dirname, '..', '..');
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-runner-catch-probe-'));
  const invalidTempPath = path.join(tempRoot, 'not-a-directory');
  fs.writeFileSync(invalidTempPath, 'sentinel', 'utf8');
  try {
    const result = spawnSync(process.execPath, [
      RUNNER_ENTRYPOINT,
      'test',
      '--grep',
      '^__runner_main_rejection_probe__$',
      '--run-timeout-ms=5000',
    ], {
      cwd: repoRoot,
      env: {
        ...process.env,
        TEMP: invalidTempPath,
        TMP: invalidTempPath,
      },
      encoding: 'utf8',
      timeout: 10000,
      windowsHide: true,
    });

    assert.equal(result.signal, null, result.stderr);
    assert.equal(result.status, 1, result.stderr);
    assert.equal(parseFinalResultPayloads(result.stdout).length, 0);
    assert.match(result.stderr, /album-haven-e2e-|not-a-directory|ENOTDIR|ENOENT/i);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

for (const failureStage of ['isolated-app', 'scan-app', 'restart-controller', 'owned-process', 'failure-signal']) {
  test(`managed attempt retains its leased fixture when ${failureStage} cleanup is unproven`, async () => {
    const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-preserve-failed-cleanup-'));
    const ownedRoot = _private.createOwnedIsolatedE2ETempRoot({
      tempRoot,
      readProcessCreationIdentityFn: () => TEST_PROCESS_CREATION_IDENTITY,
    });
    const sentinel = path.join(ownedRoot, 'fixture.txt');
    fs.writeFileSync(sentinel, 'still owned by the live application');
    let databaseCleanupCalls = 0;
    let rootCleanupCalls = 0;
    let result;
    let failure;
    try {
      try {
        result = await _private.runManagedPlaywrightAttempt({
          passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
          managesScanApp: failureStage === 'scan-app',
          managesIsolatedApp: failureStage !== 'scan-app', servesRealApp: false,
          supportAppPort: 4325, realAppPort: 5001, managedPorts: [],
          ownedIsolatedTempRoot: ownedRoot, isHeadless: true, browserName: 'chromium',
          async startManagedScanAppFn() { return createFakeChildProcess(7575); },
          async startManagedIsolatedAppFn() { return createFakeChildProcess(7576); },
          createManagedIsolatedAppRestartControllerFn() {
            return {
              async close() { if (failureStage === 'restart-controller') throw new Error('cleanup unproven'); },
              getFailureSignal() {
                return failureStage === 'failure-signal' ? Promise.resolve(new Error('primary restart failure')) : undefined;
              },
            };
          },
          async runPlaywrightProcessFn() {
            if (failureStage === 'failure-signal') await new Promise((resolve) => setImmediate(resolve));
            return ['owned-process', 'failure-signal'].includes(failureStage)
              ? { exitCode: 2, lifecycle: { exitReason: 'owned-process-cleanup-error' } }
              : { exitCode: 1, lifecycle: {} };
          },
          async stopManagedScanAppFn() { throw new Error('cleanup unproven'); },
          async stopManagedIsolatedAppFn() { if (failureStage === 'isolated-app') throw new Error('cleanup unproven'); },
          cleanupIsolatedLibraryDatabaseFn() { databaseCleanupCalls += 1; },
          cleanupIsolatedE2ETempRootsFn(_base, roots) {
            rootCleanupCalls += 1;
            return _private.cleanupIsolatedE2ETempRoots(tempRoot, roots);
          },
          reportManagedPortOwnersFn() { return []; },
        });
      } catch (error) {
        failure = error;
      }
      if (failureStage === 'failure-signal') {
        assert.ok(failure, 'the primary restart failure must survive child settlement');
        assert.match(failure.message, /primary restart failure/);
      }
      assert.equal(fs.existsSync(sentinel), true, 'the actual managed-attempt cleanup must retain the owned fixture');
      assert.equal(rootCleanupCalls, 0);
      assert.equal(databaseCleanupCalls, 0, 'unproven process cleanup must not reset its database');
      assert.equal(_private.finalizeMainResult(result || { exitCode: 1, lifecycle: failure?.lifecycle }, {
        processObject: { exitCode: null }, stderr: { write() {} },
      }), 2);
    } finally {
      fs.rmSync(tempRoot, { recursive: true, force: true });
    }
  });
}

test('fixture cleanup channel aborts the managed attempt and retains its database and owned root', async () => {
  const { pathToFileURL } = require('node:url');
  const { createManagedAppLifecycle } = await import(pathToFileURL(path.resolve(__dirname, '../e2e/helpers/managedAppLifecycle.js')).href);
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'run-playwright-fixture-failure-'));
  const ownedRoot = _private.createOwnedIsolatedE2ETempRoot({ tempRoot, readProcessCreationIdentityFn: () => TEST_PROCESS_CREATION_IDENTITY });
  const sentinel = path.join(ownedRoot, 'fixture.txt');
  fs.writeFileSync(sentinel, 'retained failed fixture');
  let controller, reporting, failure, aborted = false;
  let databaseCleanups = 0, tempCleanups = 0;
  const childEnv = { PLAYWRIGHT_MANAGED_APP: '1', ALBUM_HAVEN_E2E_TEMP_ROOT: ownedRoot,
    ALBUM_HAVEN_FAKE_E2E_DATABASE_URL: 'postgresql://album_haven_app@localhost:5432/album_haven_fake_e2e' };
  try {
    try {
      await _private.runManagedPlaywrightAttempt({
        passthroughArgv: ['test'], childEnv, runTimeoutMs: 1000, managesScanApp: false,
        managesIsolatedApp: true, servesRealApp: false, supportAppPort: 4325, realAppPort: 5001,
        managedPorts: [], ownedIsolatedTempRoot: ownedRoot, isHeadless: true, browserName: 'chromium',
        async startManagedIsolatedAppFn() { return createFakeChildProcess(7579); },
        async stopManagedIsolatedAppFn() {},
        createManagedIsolatedAppRestartControllerFn(options) {
          controller = _private.createManagedIsolatedAppRestartController({ ...options, autoStart: false });
          return controller;
        },
        async runPlaywrightProcessFn(_argv, env, _timeout, { signal }) {
          let currentTime = 0;
          const lifecycle = createManagedAppLifecycle({ environment: env, timeoutMs: 100, pollIntervalMs: 1,
            now: () => currentTime,
            async sleep(milliseconds) {
              currentTime += milliseconds;
              try { await controller.processPendingRequest(); } catch (_error) {}
              const ack = JSON.parse(fs.readFileSync(controller.ackPath, 'utf8'));
              assert.equal(ack.status, 'failed');
              assert.ok(controller.getFailure(), 'failure must be recorded before acknowledgment is visible');
            },
          });
          assert.equal(typeof lifecycle.reportFailure, 'function');
          const stopped = new Promise(resolve => signal.addEventListener('abort', () => {
            aborted = true; resolve({ exitCode: 1, lifecycle: {} });
          }, { once: true }));
          reporting = lifecycle.reportFailure();
          reporting.catch(() => {});
          return stopped;
        },
        cleanupIsolatedLibraryDatabaseFn() { databaseCleanups += 1; },
        cleanupIsolatedE2ETempRootsFn() { tempCleanups += 1; return []; },
        reportManagedPortOwnersFn() { return []; },
      });
    } catch (error) { failure = error; }
    await reporting;
    assert.ok(aborted);
    assert.equal(failure?.exitCode, 2);
    assert.equal(failure?.lifecycle?.exitReason, 'fake-database-cleanup-error');
    assert.equal(_private.finalizeMainResult({ exitCode: 1, lifecycle: failure.lifecycle }, { processObject: { exitCode: null }, stderr: { write() {} } }), 2);
    assert.equal(databaseCleanups, 0);
    assert.equal(tempCleanups, 0);
    assert.equal(fs.existsSync(sentinel), true);
  } finally {
    await controller?.close();
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('scan startup direct cleanup failure retains both readiness and cleanup errors', async () => {
  const child = createFakeChildProcess(7851);
  const readiness = new Error('scan readiness rejected'), cleanup = new Error('scan stop rejected');
  await assert.rejects(_private.startManagedScanApp({}, {
    spawnFn: () => child, readProcessCreationIdentityFn: () => 'owned-scan',
    probeHttpStatusReadyFn: async () => { throw readiness; },
    stopProcessTreeFn: () => { throw cleanup; }, stdout: { write() {} }, stderr: { write() {} },
  }), error => {
    assert.ok(error instanceof AggregateError);
    assert.deepEqual(error.errors, [readiness, cleanup]);
    assert.equal(_private.finalizeMainResult({ exitCode: 1, lifecycle: error.lifecycle }, { processObject: {}, stderr: { write() {} } }), 2);
    return true;
  });
});

test('scan startup hands child ownership to the attempt before readiness fails', async () => {
  const child = createFakeChildProcess(7852);
  const readiness = new Error('scan readiness rejected'), cleanup = new Error('scan stop rejected');
  let outerStops = 0, rootCleanup = 0, browserRuns = 0;
  await assert.rejects(_private.runManagedPlaywrightAttempt({
    passthroughArgv: ['test'], childEnv: {}, runTimeoutMs: 1000,
    managesScanApp: true, managesIsolatedApp: false, servesRealApp: false,
    supportAppPort: 4325, realAppPort: 5001, managedPorts: [], ownedIsolatedTempRoot: '',
    isHeadless: true, browserName: 'chromium',
    async startManagedScanAppFn(env, options) {
      return _private.startManagedScanApp(env, { ...options,
        spawnFn: () => child, readProcessCreationIdentityFn: () => 'owned-scan',
        probeHttpStatusReadyFn: async () => { throw readiness; },
        stopProcessTreeFn: () => { throw cleanup; }, stdout: { write() {} }, stderr: { write() {} },
      });
    },
    async stopManagedScanAppFn(owned) { assert.equal(owned, child); outerStops += 1; throw cleanup; },
    async runPlaywrightProcessFn() { browserRuns += 1; },
    cleanupIsolatedE2ETempRootsFn() { rootCleanup += 1; return []; },
    reportManagedPortOwnersFn() { return []; },
  }), error => {
    assert.equal(outerStops, 1, 'the owning attempt must retain and stop the spawned child');
    assert.equal(rootCleanup, 0); assert.equal(browserRuns, 0);
    assert.ok(error instanceof AggregateError); assert.deepEqual(error.errors, [readiness, cleanup]);
    assert.equal(error.lifecycle.exitReason, 'managed-scan-cleanup-error');
    assert.equal(_private.finalizeMainResult({ exitCode: 1, lifecycle: error.lifecycle }, { processObject: {}, stderr: { write() {} } }), 2);
    return true;
  });
});
