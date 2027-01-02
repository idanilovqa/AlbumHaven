const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const repositoryRoot = path.resolve(__dirname, '../..');
const script = path.join(repositoryRoot, 'scripts/ci/install-android-emulator.sh');
const workflow = fs.readFileSync(path.join(repositoryRoot, '.github/workflows/pr-gates.yml'), 'utf8').replace(/\r\n/g, '\n');
const hasBash = spawnSync('bash', ['-c', 'exit 0']).status === 0;

// A stand-in sdkmanager: each "--install <package>" call reads the next word of the package's plan (good or
// corrupt) and unpacks a working or a broken package, printing the warning the real one prints and exiting 0.
// Like the real one it keeps a download it did not finish unpacking and picks it up again: while that file is
// there, every install of the package is the corrupt one.
const FAKE_SDKMANAGER = `#!/usr/bin/env bash
package="$2"
name="\${package//[;]/_}"
count_file="$FAKE_STATE/$name.count"
count=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
echo "$count" > "$count_file"
outcome=$(cut -d, -f"$count" <<<"$(cat "$FAKE_STATE/$name.plan")")
kept="$ANDROID_HOME/.downloadIntermediates/$name"
if [ -f "$kept" ]; then outcome=corrupt; fi
if [ "$outcome" = corrupt ]; then mkdir -p "$ANDROID_HOME/.downloadIntermediates" "$ANDROID_HOME/.temp"; touch "$kept" "$ANDROID_HOME/.temp/$name"; fi
if [ "$package" = emulator ]; then
  mkdir -p "$ANDROID_HOME/emulator"
  # The launcher is unpacked either way and cannot be asked: on a hosted runner a good one answers -version with a
  # failure (run 51655932884). Only a finished install has the package record and the engine the launcher starts.
  printf '#!/usr/bin/env bash\\nexit 1\\n' > "$ANDROID_HOME/emulator/emulator"; chmod +x "$ANDROID_HOME/emulator/emulator"
  if [ "$outcome" = good ]; then
    mkdir -p "$ANDROID_HOME/emulator/qemu/linux-x86_64"
    touch "$ANDROID_HOME/emulator/package.xml"; cp "$ANDROID_HOME/emulator/emulator" "$ANDROID_HOME/emulator/qemu/linux-x86_64/qemu-system-x86_64"
    chmod +x "$ANDROID_HOME/emulator/qemu/linux-x86_64/qemu-system-x86_64"
  else echo "Warning: An error occurred while preparing SDK package Android Emulator: Error reading Zip content from a SeekableByteChannel."; fi
else
  folder="$ANDROID_HOME/\${package//;//}"
  mkdir -p "$folder"
  touch "$folder/package.xml"
  if [ "$outcome" = good ]; then
    case "$package" in
      platforms*) echo jar > "$folder/android.jar" ;;
      build-tools*) printf '#!/usr/bin/env bash\\n' > "$folder/aapt2"; chmod +x "$folder/aapt2" ;;
      *) touch "$folder/system.img" ;;
    esac
  fi
fi
exit 0
`;

function install(plans, api = '36', { buildTools = '37.0.0' } = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'emulator-install-'));
  const bin = path.join(root, 'bin');
  const state = path.join(root, 'state');
  const sdk = path.join(root, 'sdk');
  for (const directory of [bin, state, sdk]) fs.mkdirSync(directory);
  fs.writeFileSync(path.join(bin, 'sdkmanager'), FAKE_SDKMANAGER.replace(/\r\n/g, '\n'), { mode: 0o755 });
  fs.writeFileSync(path.join(state, 'emulator.plan'), plans.emulator);
  fs.writeFileSync(path.join(state, `system-images_android-${api}_google_apis_x86_64.plan`), plans.image);
  fs.writeFileSync(path.join(state, `platforms_android-${api}.plan`), plans.platform || 'good');
  fs.writeFileSync(path.join(state, `build-tools_${buildTools}.plan`), plans.buildTools || 'good');
  // The action as the runner unpacks it beside the workspace.
  const workspace = path.join(root, 'work', 'AlbumHaven');
  const action = path.join(root, 'work', '_actions', 'reactivecircus', 'android-emulator-runner', 'v2', 'lib');
  fs.mkdirSync(workspace, { recursive: true });
  if (buildTools) {
    fs.mkdirSync(action, { recursive: true });
    fs.writeFileSync(path.join(action, 'sdk-installer.js'), `const BUILD_TOOLS_VERSION = '${buildTools}';\n`);
  }
  const posix = (value) => value.replace(/\\/g, '/');
  const result = spawnSync('bash', [posix(script), api], {
    encoding: 'utf8',
    timeout: 60000,
    env: { ...process.env, ANDROID_HOME: posix(sdk), FAKE_STATE: posix(state), RUNNER_WORKSPACE: posix(workspace), PATH: `${bin}${path.delimiter}${process.env.PATH}` },
  });
  const calls = (name) => Number(fs.existsSync(path.join(state, `${name}.count`)) ? fs.readFileSync(path.join(state, `${name}.count`), 'utf8') : 0);
  const outcome = {
    status: result.status, output: `${result.stdout}${result.stderr}`,
    emulatorCalls: calls('emulator'), imageCalls: calls(`system-images_android-${api}_google_apis_x86_64`),
    platformCalls: calls(`platforms_android-${api}`), buildToolsCalls: calls(`build-tools_${buildTools}`),
  };
  fs.rmSync(root, { recursive: true, force: true });
  return outcome;
}

test('a good download is installed once and proved, with no warning', { skip: !hasBash && 'needs bash' }, () => {
  const result = install({ emulator: 'good', image: 'good' }, '29');
  assert.equal(result.status, 0, result.output);
  assert.deepEqual([result.emulatorCalls, result.imageCalls, result.platformCalls, result.buildToolsCalls], [1, 1, 1, 1]);
  assert.doesNotMatch(result.output, /::warning::|::error::/);
});

test('a corrupt download is removed and downloaded once more, and the first failure is logged', { skip: !hasBash && 'needs bash' }, () => {
  const result = install({ emulator: 'corrupt,good', image: 'good' });
  assert.equal(result.status, 0, result.output);
  assert.deepEqual([result.emulatorCalls, result.imageCalls], [2, 1]);
  assert.match(result.output, /::warning::corrupt Android SDK download: emulator \(first attempt\); downloading it once more/);
  assert.match(result.output, /Error reading Zip content from a SeekableByteChannel/, 'sdkmanager\'s own words are kept in the log');
  const image = install({ emulator: 'good', image: 'corrupt,good' });
  assert.equal(image.status, 0, image.output);
  assert.match(image.output, /::warning::corrupt Android SDK download: system-images;android-36;google_apis;x86_64 \(first attempt\)/);
});

test('a second corrupt download fails the step at once and names the package', { skip: !hasBash && 'needs bash' }, () => {
  const result = install({ emulator: 'corrupt,corrupt,good', image: 'good' });
  assert.equal(result.status, 1);
  assert.deepEqual([result.emulatorCalls, result.imageCalls], [2, 0], 'one more download, never a third, and nothing after the failure');
  assert.match(result.output, /::error::corrupt Android SDK download: emulator \(second attempt\)/);
  const image = install({ emulator: 'good', image: 'corrupt,corrupt' });
  assert.equal(image.status, 1);
  assert.match(image.output, /::error::corrupt Android SDK download: system-images;android-36;google_apis;x86_64 \(second attempt\)/);
});

// Run 52770059435: "SDK Platform 29" was corrupt, the action's own sdkmanager ended the job and no test ran.
test('a corrupt platform or build-tools download is removed and downloaded once more, then fails by name', { skip: !hasBash && 'needs bash' }, () => {
  const mended = install({ emulator: 'good', image: 'good', platform: 'corrupt,good', buildTools: 'corrupt,good' }, '29');
  assert.equal(mended.status, 0, mended.output);
  assert.deepEqual([mended.platformCalls, mended.buildToolsCalls], [2, 2]);
  assert.match(mended.output, /::warning::corrupt Android SDK download: platforms;android-29 \(first attempt\)/);
  assert.match(mended.output, /::warning::corrupt Android SDK download: build-tools;37\.0\.0 \(first attempt\)/);
  const failed = install({ emulator: 'good', image: 'good', platform: 'corrupt,corrupt' }, '29');
  assert.equal(failed.status, 1);
  assert.match(failed.output, /::error::corrupt Android SDK download: platforms;android-29 \(second attempt\)/);
});

test('an action whose build-tools version cannot be read is named and does not stop the job', { skip: !hasBash && 'needs bash' }, () => {
  const result = install({ emulator: 'good', image: 'good' }, '36', { buildTools: '' });
  assert.equal(result.status, 0, result.output);
  assert.match(result.output, /::warning::the build-tools version the emulator action asks for was not found/);
});

test('the instrumentation job installs and proves the emulator and the leg\'s image before every emulator use', () => {
  const job = workflow.slice(workflow.indexOf('\n  test_android_instrumentation:\n'), workflow.indexOf('\n  test_js:\n'));
  const step = job.indexOf('      - name: Install and prove the Android emulator and the leg\'s system image\n');
  assert.notEqual(step, -1);
  assert.ok(job.slice(step).startsWith('      - name: Install and prove the Android emulator and the leg\'s system image\n'
    + '        run: bash scripts/ci/install-android-emulator.sh "${{ matrix.leg.api }}"\n'), 'unconditional, for the leg\'s own API level');
  const uses = [...job.matchAll(/uses: reactivecircus\/android-emulator-runner@v2\n {8}with:\n {10}api-level: (\d+)\n {10}target: (\S+)\n {10}arch: (\S+)\n/g)];
  assert.equal(uses.length, 3);
  assert.equal([...job.matchAll(/android-emulator-runner@/g)].length, 3, 'every emulator use is one of the three checked');
  for (const use of uses) {
    assert.ok(step < use.index, 'the step comes first');
    // The step proves the image these uses start: the same target and architecture, at the leg's API level.
    assert.deepEqual([use[2], use[3]], ['google_apis', 'x86_64']);
    const condition = job.slice(0, use.index).split('\n').reverse().find((line) => line.startsWith('        if: '));
    if (use[1] === '29') assert.match(condition, /matrix\.leg\.api == 29/);
    else assert.match(condition, /matrix\.leg\.api == 36|REAL_SERVER_LEG == 'true'/);
  }
  assert.match(fs.readFileSync(script, 'utf8'), /system-images;android-\$\{api\};google_apis;x86_64/);
  // The real-server leg, whose use is conditioned on the leg's name alone, is an API 36 leg.
  const legs = JSON.parse(fs.readFileSync(path.join(repositoryRoot, 'tests/ci/android-connected-jobs.json'), 'utf8')).jobs;
  assert.equal(legs.find((leg) => leg.id === 'api36-real-server').api, 36);
  assert.deepEqual([...new Set(legs.map((leg) => leg.api))].sort(), [29, 36], 'every leg runs on an API level one of the uses starts');
});
