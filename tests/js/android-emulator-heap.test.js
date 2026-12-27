const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const script = path.join(__dirname, '..', '..', 'scripts', 'ci', 'android-emulator-heap.sh');
const bash = spawnSync('bash', ['-c', 'true']).status === 0 ? 'bash' : null;

// A fake adb whose device answers like an emulator just after boot. Its state lives in files under
// FAKE_ADB_DIR, so every call sees what earlier calls did. A 512m heap and its 1024 MB main-space mapping
// make the heap check pass, so only the root wait decides the outcome.
const FAKE_ADB = `#!/usr/bin/env bash
dir="$FAKE_ADB_DIR"
echo "$*" >> "$dir/calls"
count() { local n; n=$(( $(cat "$dir/$1" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$dir/$1"; echo "$n"; }
# The first call of any kind finds the connection closing, as in run 51432945934.
if [ "$(count all)" = 1 ]; then echo "adb: unable to connect for root: closed" >&2; exit 1; fi
rooted() { [ -f "$dir/rooted" ]; }
case "$*" in
  get-state)
    # adbd restarting after a root request: one poll sees the device offline.
    if [ -f "$dir/restarting" ]; then rm "$dir/restarting"; echo "error: device offline" >&2; exit 1; fi
    echo device ;;
  root)
    if [ "$FAKE_ADB_MODE" = never ]; then echo "adbd cannot run as root in production builds"; exit 0; fi
    echo "restarting adbd as root"; touch "$dir/rooted" "$dir/restarting" ;;
  wait-for-device) ;;
  "shell id -u") if rooted; then printf '0\\r\\n'; else printf '2000\\r\\n'; fi ;;
  "shell getprop dalvik.vm.heapsize") printf '512m\\r\\n' ;;
  shell\\ grep*) printf '12c00000-52c00000 rw-p 00000000 00:00 0 [anon:dalvik-main space]\\r\\n' ;;
  *) echo "unexpected adb call: $*" >&2; exit 2 ;;
esac
`;

function run(t, mode, extraEnv = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'fake-adb-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const adb = path.join(dir, 'adb');
  fs.writeFileSync(adb, FAKE_ADB, { mode: 0o755 });
  const result = spawnSync(bash, [script, '512m'], {
    encoding: 'utf8',
    env: { ...process.env, ADB: adb, FAKE_ADB_DIR: dir, FAKE_ADB_MODE: mode, ...extraEnv },
    timeout: 60000,
  });
  const calls = fs.readFileSync(path.join(dir, 'calls'), 'utf8').trim().split('\n');
  return { ...result, calls };
}

test('a closed connection, then a non-root shell, ends in a root shell before the heap is read', (t) => {
  if (!bash) return t.skip('needs bash');
  const { status, stdout, stderr, calls } = run(t, 'roots');
  assert.equal(status, 0, `script failed:\n${stdout}\n${stderr}`);
  assert.match(stdout, /dalvik\.vm\.heapsize=512m \(expected 512m\); system_server heap limit: 512 MB/);
  // Root was asked for only once the connection answered without it, and the heap was read only
  // after a shell on the restarted adbd answered as root, never through the old connection.
  const firstNonRoot = calls.indexOf('shell id -u');
  const rootRequest = calls.indexOf('root');
  const heapRead = calls.indexOf('shell getprop dalvik.vm.heapsize');
  assert.ok(firstNonRoot >= 0 && rootRequest > firstNonRoot, calls.join(' | '));
  assert.ok(calls.slice(rootRequest + 1, heapRead).includes('shell id -u'), calls.join(' | '));
  assert.ok(heapRead > rootRequest, calls.join(' | '));
});

test('a device that never gives a root shell fails at the deadline with its last state', (t) => {
  if (!bash) return t.skip('needs bash');
  const { status, stdout, stderr, calls } = run(t, 'never', { ANDROID_ROOT_WAIT_SECONDS: '4' });
  assert.notEqual(status, 0, `script passed without root:\n${stdout}\n${stderr}`);
  assert.match(stdout + stderr,
    /::error::The emulator gave no root adb shell within 4 s\. Last state: get-state device, shell uid 2000, last root request answered adbd cannot run as root in production builds\./);
  assert.ok(!calls.includes('shell getprop dalvik.vm.heapsize'), calls.join(' | '));
});
