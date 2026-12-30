// The real-server phone script (scripts/ci/android-real-server-e2e.sh) with a stand-in adb and Gradle: each class starts
// with the network back, a class whose network stays off fails by name without being run, and an adb drop is recorded.
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const source = path.resolve(__dirname, '../../scripts/ci/android-real-server-e2e.sh');
const hasBash = spawnSync('bash', ['-c', 'exit 0']).status === 0;
const posix = value => value.replace(/\\/g, '/');

// Airplane mode lives in a file; "stuck" keeps it on whatever is asked. The first log command ends at once, as when adb
// drops; the next one stays.
const FAKE_ADB = `#!/usr/bin/env bash
echo "$*" >> "$FAKE/adb.log"
case "$*" in
  *"settings get global airplane_mode_on"*) cat "$FAKE/airplane" ;;
  *"airplane-mode disable"*) [ -f "$FAKE/stuck" ] || echo 0 > "$FAKE/airplane" ;;
  *"dumpsys connectivity"*) if [ "$(cat "$FAKE/airplane")" = 0 ]; then echo "Active default network: 101"; else echo "Active default network: none"; fi ;;
  *"nice -n 19 logcat"*)
    if [ -f "$FAKE/dropped" ]; then exec sleep 30; fi
    touch "$FAKE/dropped"; echo "12-30 06:49:16.123  1  1 I test: last line before the drop" ;;
  *"devices -l"*) echo "emulator-5554 offline transport_id:1" ;;
esac
exit 0
`;
const QUIET = '#!/usr/bin/env bash\nexit 0\n';

function run({ airplane, stuck = false }) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'real-server-'));
  const bin = path.join(root, 'bin');
  const shell = path.join(root, 'apps', 'android-shell');
  const reports = path.join(root, 'reports');
  for (const directory of [bin, shell, path.join(root, 'scripts', 'ci')]) fs.mkdirSync(directory, { recursive: true });
  const script = path.join(root, 'scripts', 'ci', 'android-real-server-e2e.sh');
  // A second of waiting is not what is tested.
  fs.writeFileSync(script, fs.readFileSync(source, 'utf8').replace(/\r\n/g, '\n').replace('    sleep 2\n', '    sleep 0\n'));
  fs.writeFileSync(path.join(bin, 'adb'), FAKE_ADB, { mode: 0o755 });
  for (const name of ['sudo', 'free', 'top', 'pgrep', 'pkill']) fs.writeFileSync(path.join(bin, name), QUIET, { mode: 0o755 });
  // The class runs long enough for the drop to be recorded.
  fs.writeFileSync(path.join(shell, 'gradlew'), '#!/usr/bin/env bash\necho "$*" >> "$FAKE/gradle.log"\nsleep 2\n', { mode: 0o755 });
  fs.writeFileSync(path.join(root, 'airplane'), `${airplane}\n`);
  if (stuck) fs.writeFileSync(path.join(root, 'stuck'), '');
  const result = spawnSync('bash', [posix(script), '8443', posix(reports), 'ca.pem', 'api36-real-server-return'], {
    encoding: 'utf8', timeout: 60_000, stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, FAKE: posix(root), PATH: `${bin}${path.delimiter}${process.env.PATH}` },
  });
  const read = file => (fs.existsSync(path.join(root, file)) ? fs.readFileSync(path.join(root, file), 'utf8') : '');
  const outcome = {
    status: result.status, output: `${result.stdout}${result.stderr}`,
    gradle: read('gradle.log'), adb: read('adb.log'), drops: read('reports/adb-drops.txt'), log: read('reports/device-logcat.txt'),
  };
  fs.rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  return outcome;
}

test('a class after one that lost the phone in airplane mode starts with the network back', { skip: !hasBash && 'needs bash' }, () => {
  const result = run({ airplane: 1 });
  assert.equal(result.status, 0, result.output);
  assert.match(result.adb, /cmd connectivity airplane-mode disable/);
  assert.match(result.gradle, /class=org\.albumhaven\.shell\.ReturnWhilePlayingTest[\s\S]*class=org\.albumhaven\.shell\.OpeningWithoutServerTest/);
});

test('a class whose network does not come back fails by name and is not run', { skip: !hasBash && 'needs bash' }, () => {
  const result = run({ airplane: 1, stuck: true });
  assert.equal(result.status, 1);
  assert.match(result.output, /::error::ReturnWhilePlayingTest was not run: the phone's network did not come back/);
  assert.equal(result.gradle, '');
});

test('an adb drop is recorded and the log goes on from its last line', { skip: !hasBash && 'needs bash' }, () => {
  const result = run({ airplane: 0 });
  assert.match(result.drops, /== drop 1, noticed [\s\S]*emulator-5554 offline transport_id:1/);
  assert.match(result.drops, /== back /);
  assert.match(result.adb, /nice -n 19 logcat -v threadtime -T '12-30 06:49:16\.123'/);
  assert.match(result.log, /last line before the drop/);
});
