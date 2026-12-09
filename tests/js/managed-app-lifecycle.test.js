const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const repoRoot = path.resolve(__dirname, '..', '..');
const helperUrl = pathToFileURL(
  path.join(repoRoot, 'tests', 'e2e', 'helpers', 'managedAppLifecycle.js'),
).href;

async function loadManagedAppLifecycle() {
  return import(helperUrl);
}

test('stop waits for the matching stopped acknowledgment before fixture restoration', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();
  let polls = 0;
  try {
    const lifecycle = createManagedAppLifecycle({
      environment: createValidEnvironment(root, controlDirectory),
      createNonce: () => 'fixture-stop',
      pollIntervalMs: 1,
      timeoutMs: 10_000, // Real file writes; the fake sleep drives polling.
      async sleep() {
        polls += 1;
        assert.deepEqual(JSON.parse(fs.readFileSync(path.join(controlDirectory, 'restart-request.json'))), {
          nonce: 'fixture-stop', action: 'stop',
        });
        fs.writeFileSync(path.join(controlDirectory, 'restart-ack.json'), JSON.stringify({
          nonce: 'fixture-stop', status: polls === 1 ? 'ready' : 'stopped',
        }));
      },
    });
    assert.deepEqual(await lifecycle.stop(), { nonce: 'fixture-stop', status: 'stopped' });
    assert.equal(polls, 2);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('a pending stop cannot be mistaken for a completed restart', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();
  let finishStop;
  try {
    const lifecycle = createManagedAppLifecycle({
      environment: createValidEnvironment(root, controlDirectory),
      createNonce: () => 'pending-stop',
      async sleep() {
        await new Promise((resolve) => { finishStop = resolve; });
        fs.writeFileSync(path.join(controlDirectory, 'restart-ack.json'), JSON.stringify({
          nonce: 'pending-stop', status: 'stopped',
        }));
      },
    });
    const pending = lifecycle.stop();
    await assert.rejects(lifecycle.restart(), /stop.*in progress/i);
    finishStop();
    await pending;
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

function createValidEnvironment(root, controlDirectory) {
  return {
    PLAYWRIGHT_MANAGED_APP: '1',
    ALBUM_HAVEN_E2E_TEMP_ROOT: root,
    ALBUM_HAVEN_E2E_RESTART_CONTROL_DIR: controlDirectory,
    ALBUM_HAVEN_FAKE_E2E_DATABASE_URL:
      'postgresql://album_haven_app@localhost:5432/album_haven_fake_e2e',
  };
}

function createOwnedDirectories() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-managed-lifecycle-'));
  const controlDirectory = path.join(root, 'restart-control');
  fs.mkdirSync(controlDirectory);
  return { root, controlDirectory };
}

test('createManagedAppLifecycle rejects an unmanaged Playwright process', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();

  try {
    const environment = createValidEnvironment(root, controlDirectory);
    delete environment.PLAYWRIGHT_MANAGED_APP;
    assert.throws(
      () => createManagedAppLifecycle({ environment }),
      /PLAYWRIGHT_MANAGED_APP=1/,
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('createManagedAppLifecycle requires existing runner-owned control directories', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();

  try {
    fs.rmSync(controlDirectory, { recursive: true, force: true });
    assert.throws(
      () => createManagedAppLifecycle({
        environment: createValidEnvironment(root, controlDirectory),
      }),
      /restart control directory.*exist/i,
    );

    const missingRoot = path.join(root, 'missing-root');
    assert.throws(
      () => createManagedAppLifecycle({
        environment: createValidEnvironment(
          missingRoot,
          path.join(missingRoot, 'restart-control'),
        ),
      }),
      /temp root.*exist/i,
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('createManagedAppLifecycle rejects a control directory outside its owned root', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root } = createOwnedDirectories();
  const outsideControl = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-restart-control-'));

  try {
    assert.throws(
      () => createManagedAppLifecycle({
        environment: createValidEnvironment(root, outsideControl),
      }),
      /control directory.*temp root/i,
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
    fs.rmSync(outsideControl, { recursive: true, force: true });
  }
});

test('createManagedAppLifecycle accepts only an owned isolated E2E database identity', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();

  try {
    const environment = createValidEnvironment(root, controlDirectory);
    environment.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL =
      'postgresql://album_haven_migrator@localhost:5432/album_haven';
    assert.throws(
      () => createManagedAppLifecycle({ environment }),
      /album_haven_fake_e2e.*album_haven_ci_<suffix>/,
    );

    environment.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL =
      'postgresql://album_haven_app_run_1@127.0.0.1:5432/album_haven_ci_run_1';
    assert.doesNotThrow(() => createManagedAppLifecycle({ environment }));

    for (const unsafeUrl of [
      'postgresql://album_haven_migrator@127.0.0.1:5432/album_haven_fake_e2e',
      'postgresql://album_haven_app_other@127.0.0.1:5432/album_haven_ci_run_1',
      'postgresql://album_haven_app_run_1@example.com:5432/album_haven_ci_run_1',
      'postgresql://album_haven_app_run_1@127.0.0.1:5432/album_haven_ci_run_1?host=example.com',
      'postgresql://album_haven_app_run_1:secret@127.0.0.1:5432/album_haven_ci_run_1',
    ]) {
      environment.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL = unsafeUrl;
      assert.throws(
        () => createManagedAppLifecycle({ environment }),
        /owned isolated E2E database identity|exact album_haven_ci_<suffix>/i,
      );
    }
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('restart writes one atomic nonce request and resolves only its ready acknowledgment', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();
  const nonce = 'cover-authority-restart-nonce';
  const requestPath = path.join(controlDirectory, 'restart-request.json');
  const ackPath = path.join(controlDirectory, 'restart-ack.json');
  let sleepCalls = 0;
  // A fake clock advanced only by polling keeps the timeout independent of runner file I/O speed.
  let currentTime = 0;

  try {
    fs.writeFileSync(ackPath, JSON.stringify({ nonce: 'stale-nonce', status: 'ready' }));
    const lifecycle = createManagedAppLifecycle({
      environment: createValidEnvironment(root, controlDirectory),
      createNonce: () => nonce,
      now: () => currentTime,
      pollIntervalMs: 1,
      timeoutMs: 100,
      async sleep(milliseconds) {
        currentTime += milliseconds;
        sleepCalls += 1;
        assert.deepEqual(JSON.parse(fs.readFileSync(requestPath, 'utf8')), { nonce });
        assert.equal(
          fs.readdirSync(controlDirectory).some((entry) => entry.endsWith('.tmp')),
          false,
          'restart request publication must leave no partially published file',
        );
        fs.writeFileSync(
          ackPath,
          JSON.stringify({
            nonce: sleepCalls === 1 ? 'wrong-nonce' : nonce,
            status: 'ready',
          }),
        );
      },
    });

    const acknowledgment = await lifecycle.restart();

    assert.equal(sleepCalls, 2);
    assert.deepEqual(acknowledgment, { nonce, status: 'ready' });
    assert.deepEqual(JSON.parse(fs.readFileSync(requestPath, 'utf8')), { nonce });
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

for (const [label, options] of [['the device copy switched off', { appCopy: 'off' }], ['the change catch-up switched on', { changeCatchUp: 'on' }]]) {
  test(`a restart with ${label} asks for exactly that and waits for ready`, async () => {
    const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
    const { root, controlDirectory } = createOwnedDirectories();
    try {
      const lifecycle = createManagedAppLifecycle({
        environment: createValidEnvironment(root, controlDirectory), createNonce: () => 'option-restart',
        pollIntervalMs: 1, timeoutMs: 100,
        async sleep() {
          assert.deepEqual(JSON.parse(fs.readFileSync(path.join(controlDirectory, 'restart-request.json'), 'utf8')),
            { nonce: 'option-restart', ...options });
          fs.writeFileSync(path.join(controlDirectory, 'restart-ack.json'), JSON.stringify({ nonce: 'option-restart', status: 'ready' }));
        },
      });
      assert.deepEqual(await lifecycle.restart(options), { nonce: 'option-restart', status: 'ready' });
    } finally { fs.rmSync(root, { recursive: true, force: true }); }
  });
}

for (const ownedDirectoryName of ['watcher-grouped-feature-credit', 'watcher-artist-collation-curly']) {
  test(`watcher cleanup emits validated ${ownedDirectoryName} identity and waits for ready acknowledgment`, async () => {
    const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
    const { root, controlDirectory } = createOwnedDirectories();
    try {
      const lifecycle = createManagedAppLifecycle({
        environment: createValidEnvironment(root, controlDirectory), createNonce: () => 'watcher-cleanup-2',
        pollIntervalMs: 1, timeoutMs: 10_000,
        async sleep() {
          assert.deepEqual(JSON.parse(fs.readFileSync(path.join(controlDirectory, 'restart-request.json'), 'utf8')),
            {
              nonce: 'watcher-cleanup-2',
              operation: 'watcher-cleanup',
              ownedDirectoryName,
            });
          fs.writeFileSync(path.join(controlDirectory, 'restart-ack.json'), JSON.stringify({ nonce: 'watcher-cleanup-2', status: 'ready' }));
        },
      });
      assert.equal(typeof lifecycle.cleanupWatcherFixture, 'function');
      assert.deepEqual(
        await lifecycle.cleanupWatcherFixture(ownedDirectoryName),
        { nonce: 'watcher-cleanup-2', status: 'ready' },
      );
    } finally { fs.rmSync(root, { recursive: true, force: true }); }
  });
}

test('watcher cleanup rejects unowned directories without sending a lifecycle request', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();
  try {
    const lifecycle = createManagedAppLifecycle({ environment: createValidEnvironment(root, controlDirectory) });
    for (const directory of ['arbitrary-directory', '../watcher-artist-collation-curly', 'watcher-artist-collation-curly/child']) {
      await assert.rejects(lifecycle.cleanupWatcherFixture(directory), /runner-owned directory identity/);
    }
    assert.equal(fs.existsSync(path.join(controlDirectory, 'restart-request.json')), false);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('concurrent watcher cleanups with different owners are serialized independently', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();
  const nonces = ['watcher-cleanup-first', 'watcher-cleanup-second'];
  const requests = [];
  try {
    const lifecycle = createManagedAppLifecycle({
      environment: createValidEnvironment(root, controlDirectory),
      createNonce: () => nonces.shift(),
      pollIntervalMs: 1,
      timeoutMs: 10_000,
      async sleep() {
        const request = JSON.parse(fs.readFileSync(
          path.join(controlDirectory, 'restart-request.json'),
          'utf8',
        ));
        requests.push(request);
        fs.writeFileSync(
          path.join(controlDirectory, 'restart-ack.json'),
          JSON.stringify({ nonce: request.nonce, status: 'ready' }),
        );
      },
    });

    const first = lifecycle.cleanupWatcherFixture('watcher-reconciliation');
    const second = lifecycle.cleanupWatcherFixture('gallery-native-response-overlap');
    const acknowledgments = await Promise.all([first, second]);

    assert.deepEqual(requests.map(request => request.ownedDirectoryName), [
      'watcher-reconciliation',
      'gallery-native-response-overlap',
    ]);
    assert.deepEqual(acknowledgments.map(result => result.nonce), [
      'watcher-cleanup-first',
      'watcher-cleanup-second',
    ]);
  } finally { fs.rmSync(root, { recursive: true, force: true }); }
});

test('restart reports a clear timeout when no matching ready acknowledgment arrives', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();
  const nonce = 'cover-authority-timeout-nonce';
  let currentTime = 0;

  try {
    const lifecycle = createManagedAppLifecycle({
      environment: createValidEnvironment(root, controlDirectory),
      createNonce: () => nonce,
      now: () => currentTime,
      pollIntervalMs: 5,
      timeoutMs: 10,
      async sleep(milliseconds) {
        currentTime += milliseconds;
      },
    });

    await assert.rejects(
      lifecycle.restart(),
      /timed out.*restart.*cover-authority-timeout-nonce/i,
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('restart promptly throws a matching failed acknowledgment instead of polling to timeout', async () => {
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();
  const nonce = 'cover-authority-failed-restart-nonce';
  const ackPath = path.join(controlDirectory, 'restart-ack.json');
  let currentTime = 0;
  let sleepCalls = 0;

  try {
    const lifecycle = createManagedAppLifecycle({
      environment: createValidEnvironment(root, controlDirectory),
      createNonce: () => nonce,
      now: () => currentTime,
      pollIntervalMs: 100,
      timeoutMs: 120_000,
      async sleep() {
        sleepCalls += 1;
        currentTime = 120_000;
        fs.writeFileSync(
          ackPath,
          JSON.stringify({
            nonce,
            status: 'failed',
            phase: 'start-replacement',
            error: 'replacement status readiness failed',
          }),
          'utf8',
        );
      },
    });

    await assert.rejects(
      lifecycle.restart(),
      /managed app restart.*failed.*start-replacement.*replacement status readiness failed/i,
    );
    assert.equal(sleepCalls, 1, 'matching failure acknowledgment must stop polling immediately');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

for (const outcome of ['acknowledged', 'timeout-reported', 'timeout-unreported']) {
  test(`reportFailure retains a pending restart error: ${outcome}`, async () => {
    const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
    const { root, controlDirectory } = createOwnedDirectories();
    const ackPath = path.join(controlDirectory, 'restart-ack.json');
    const requestPath = path.join(controlDirectory, 'restart-request.json');
    let clock = 0, nonceIndex = 0, releaseRestart;
    const restartWait = new Promise(resolve => { releaseRestart = resolve; });
    try {
      const lifecycle = createManagedAppLifecycle({
        environment: createValidEnvironment(root, controlDirectory),
        createNonce: () => `preserve-error-${++nonceIndex}`,
        now: () => clock, timeoutMs: 10, pollIntervalMs: 10,
        async sleep() {
          const request = JSON.parse(fs.readFileSync(requestPath, 'utf8'));
          if (!request.operation) {
            await restartWait;
            if (outcome === 'acknowledged') {
              fs.writeFileSync(ackPath, JSON.stringify({ nonce: request.nonce, status: 'failed', phase: 'start-replacement', error: 'original restart failure' }));
            } else clock += 11;
          } else if (outcome === 'timeout-unreported') clock += 11;
          else fs.writeFileSync(ackPath, JSON.stringify({ nonce: request.nonce, status: 'failed', phase: 'fixture-cleanup', error: 'terminal fixture cleanup failure' }));
        },
      });
      const originalResult = lifecycle.restart().catch(error => error);
      const reportResult = lifecycle.reportFailure().then(value => ({ value }), error => ({ error }));
      releaseRestart();
      const original = await originalResult;
      assert.ok(original instanceof Error);
      const reported = await reportResult;
      if (outcome === 'timeout-unreported') {
        assert.ok(reported.error instanceof AggregateError);
        assert.equal(reported.error.errors[0], original);
        assert.match(reported.error.errors[1].message, /Timed out.*preserve-error-2/);
      } else {
        assert.equal(reported.error, original, 'terminal reporting must retain the prior restart failure');
        assert.equal(JSON.parse(fs.readFileSync(ackPath, 'utf8')).status, 'failed');
      }
    } finally {
      fs.rmSync(root, { recursive: true, force: true });
    }
  });
}

test('an acknowledgment read that races the runner replacing it is retried, and a lasting one is invalid', async () => {
  const { REPLACING_READ_LIMIT } = require('../../scripts/playwright-control-file.cjs');
  const { createManagedAppLifecycle } = await loadManagedAppLifecycle();
  const { root, controlDirectory } = createOwnedDirectories();
  const ackPath = path.join(controlDirectory, 'restart-ack.json');
  const realReadFileSync = fs.readFileSync;
  let deniedReads = 0;
  let denyLimit = 0;
  // Windows fails an open of a file that is pending deletion with EPERM.
  fs.readFileSync = function readFileSyncRacingReplacement(target, ...rest) {
    if (path.resolve(String(target)) === ackPath && deniedReads < denyLimit) {
      deniedReads += 1;
      throw Object.assign(new Error('operation not permitted'), { code: 'EPERM' });
    }
    return realReadFileSync.call(this, target, ...rest);
  };
  const runLifecycle = (nonce) => createManagedAppLifecycle({
    environment: createValidEnvironment(root, controlDirectory),
    createNonce: () => nonce,
    pollIntervalMs: 1,
    timeoutMs: 10_000,
    async sleep() {
      fs.writeFileSync(ackPath, JSON.stringify({ nonce, status: 'ready' }));
    },
  }).restart();
  try {
    denyLimit = 2;
    assert.deepEqual(await runLifecycle('raced-restart'), { nonce: 'raced-restart', status: 'ready' });
    assert.equal(deniedReads, 2);

    deniedReads = 0;
    denyLimit = Infinity;
    await assert.rejects(runLifecycle('denied-restart'), /acknowledgment is invalid: operation not permitted/);
    assert.equal(deniedReads, REPLACING_READ_LIMIT + 1);
  } finally {
    fs.readFileSync = realReadFileSync;
    fs.rmSync(root, { recursive: true, force: true });
  }
});
