const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const root = path.resolve(__dirname, '..', '..');
const promotion = require('../../scripts/ci/android-promotion.cjs');

const COMMIT = 'b5f585f2'.padEnd(40, 'a');
const CERT = 'c'.repeat(64);
const REPOSITORY = 'owner/app';
const temporaryDirectories = [];
test.after(() => temporaryDirectories.forEach((directory) => fs.rmSync(directory, { recursive: true, force: true })));

function recipient() {
  const { publicKey, privateKey } = crypto.generateKeyPairSync('x25519');
  return { privateKey, publicBase64: publicKey.export({ format: 'der', type: 'spki' }).subarray(-32).toString('base64') };
}

function decrypt(blob, privateKey) {
  const magic = promotion.ENCRYPTION_MAGIC;
  assert.deepEqual(blob.subarray(0, magic.length), magic);
  const ephemeral = blob.subarray(magic.length, magic.length + 32);
  const nonce = blob.subarray(magic.length + 32, magic.length + 44);
  const header = blob.subarray(0, magic.length + 44);
  const ephemeralKey = crypto.createPublicKey({ key: Buffer.concat([Buffer.from('302a300506032b656e032100', 'hex'), ephemeral]), format: 'der', type: 'spki' });
  const recipientRaw = crypto.createPublicKey(privateKey).export({ format: 'der', type: 'spki' }).subarray(-32);
  const shared = crypto.diffieHellman({ privateKey, publicKey: ephemeralKey });
  const key = Buffer.from(crypto.hkdfSync('sha256', shared, Buffer.alloc(0), Buffer.concat([promotion.ENCRYPTION_INFO, ephemeral, recipientRaw]), 32));
  const decipher = crypto.createDecipheriv('aes-256-gcm', key, nonce);
  decipher.setAAD(header);
  decipher.setAuthTag(blob.subarray(blob.length - 16));
  return Buffer.concat([decipher.update(blob.subarray(header.length, blob.length - 16)), decipher.final()]);
}

function plan(overrides = {}) {
  return {
    repository: REPOSITORY, channel: 'sandbox', commit: COMMIT, versionCode: 7,
    versionName: '0.10.0-sandbox.b5f585f', certificate: CERT, bridgeProtocolMin: 1, bridgeProtocolMax: 1,
    releaseNotesUrl: `https://github.com/${REPOSITORY}/commit/${COMMIT}`, runId: 11, runAttempt: 1,
    ciGate: 'not-required', target: { sandbox: 2, branch: 'feature/gapless', label: '8 - Gapless Fix' }, ...overrides,
  };
}

function badging(overrides = {}) {
  return { packageName: 'org.albumhaven.app.sandbox', versionCode: 7, versionName: '0.10.0-sandbox.b5f585f', minSdk: 29, ...overrides };
}

function finalize(overrides = {}) {
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'android-promotion-'));
  temporaryDirectories.push(outDir);
  const keys = recipient();
  const apkBytes = Buffer.from('signed apk bytes');
  const result = promotion.finalizePromotion({
    plan: plan(), apkBytes, badging: badging(), signerDigest: CERT,
    recipientPublicKey: keys.publicBase64, outDir, now: new Date('2026-11-04T12:00:00.123Z'), ...overrides,
  });
  return { result, outDir, keys, apkBytes };
}

test('only stable APK sources under the Android project call for a new stable APK', () => {
  const sources = [
    'apps/android-shell/app/src/main/java/org/albumhaven/shell/ShellActivity.kt',
    'apps/android-shell/app/src/main/res/values/strings.xml',
    'apps/android-shell/app/src/main/AndroidManifest.xml',
    'apps/android-shell/app/build.gradle.kts',
    'apps/android-shell/gradle/libs.versions.toml',
    'apps/android-shell/playback-engine/src/main/java/org/albumhaven/playback/Engine.kt',
  ];
  const other = [
    'apps/android-shell/app/src/test/java/org/albumhaven/shell/ShellTest.kt',
    'apps/android-shell/app/src/androidTest/java/org/albumhaven/shell/ShellE2E.kt',
    'apps/android-shell/app/src/sandbox/res/values/strings.xml',
    'apps/android-shell/playback-engine/src/testFixtures/java/Fake.kt',
    'apps/android-shell/app/build/outputs/apk/stable/release/app.apk',
    'apps/android-shell/README.md',
    'music_app/static/js/runtime-bundle.js',
    'version.py',
    'CHANGELOG.md',
  ];
  assert.deepEqual(promotion.stableApkSources([...other, ...sources]), sources);
  assert.deepEqual(promotion.stableApkSources(other), []);
});

function gitRepository() {
  const cwd = fs.mkdtempSync(path.join(os.tmpdir(), 'android-promotion-git-'));
  temporaryDirectories.push(cwd);
  const git = (...args) => execFileSync('git', args, { cwd, encoding: 'utf8' }).trim();
  git('init', '-q', '-b', 'main');
  git('config', 'user.email', 'test@example.invalid');
  git('config', 'user.name', 'Test');
  const commit = (files, message) => {
    for (const [name, text] of Object.entries(files)) {
      fs.mkdirSync(path.dirname(path.join(cwd, name)), { recursive: true });
      fs.writeFileSync(path.join(cwd, name), text);
    }
    git('add', '-A');
    git('commit', '-q', '-m', message);
    return git('rev-parse', 'HEAD');
  };
  return { cwd, git, commit };
}

test('stable APK changes come from the clone: every changed path since the stable tag, with no cap', () => {
  const { cwd, git, commit } = gitRepository();
  commit({ 'apps/android-shell/app/src/main/java/Shell.kt': 'v1', 'apps/android-shell/app/src/main/java/Old.kt': 'old' }, 'stable');
  git('tag', '-a', 'android/stable/27', '-m', 'stable 27');
  // More changed paths than GitHub's compare API ever lists (300).
  commit(Object.fromEntries(Array.from({ length: 320 }, (_, index) => [`music_app/file_${index}.py`, 'x'])), 'web');
  const head = commit({ 'apps/android-shell/app/src/androidTest/java/ShellSmokeTest.kt': 'test' }, 'device test');

  const stable = promotion.commitOf('refs/tags/android/stable/27', { cwd });
  assert.equal(stable, git('rev-parse', 'android/stable/27^{commit}'), 'an annotated tag resolves to its commit');
  const changed = promotion.changedPaths(stable, head, { cwd });
  assert.equal(changed.length, 321);
  assert.deepEqual(promotion.stableApkSources(changed), []);

  git('mv', 'apps/android-shell/app/src/main/java/Old.kt', 'apps/android-shell/app/src/main/java/New.kt');
  git('commit', '-q', '-m', 'rename');
  const renamed = git('rev-parse', 'HEAD');
  assert.deepEqual(promotion.stableApkSources(promotion.changedPaths(stable, renamed, { cwd })), [
    'apps/android-shell/app/src/main/java/New.kt',
    'apps/android-shell/app/src/main/java/Old.kt',
  ], 'a rename names both its old and new path');
});

test('stable APK changes fail loudly when the clone cannot compare them', () => {
  const { cwd, commit } = gitRepository();
  const head = commit({ 'version.py': '1' }, 'only');
  assert.throws(() => promotion.commitOf('refs/tags/android/stable/27', { cwd }), /refs\/tags\/android\/stable\/27 is not a commit in this clone/);
  assert.throws(() => promotion.changedPaths(head, 'f'.repeat(40), { cwd }), /f{40} is not a commit in this clone/);
});

test('the latest version tag is the channel tag with the highest version code', () => {
  const tags = ['android/stable/9', 'android/stable/15', 'android/sandbox/40', 'android/stable/x'];
  assert.equal(promotion.latestVersionTag(tags, 'stable'), 'android/stable/15');
  assert.equal(promotion.latestVersionTag(tags, 'sandbox'), 'android/sandbox/40');
  assert.equal(promotion.latestVersionTag(['android/sandbox/1'], 'stable'), null);
});

test('version codes continue from the channel tags, never reuse, and honor the floor', () => {
  const tags = ['android/sandbox/1', 'android/sandbox/4', 'android/stable/9', 'android/sandbox/x', 'android/sandbox/07', 'v0.10.0'];
  assert.equal(promotion.nextVersionCode(tags, 'sandbox'), 5);
  assert.equal(promotion.nextVersionCode(tags, 'stable'), 10);
  assert.equal(promotion.nextVersionCode([], 'stable'), 1);
  assert.equal(promotion.nextVersionCode(tags, 'sandbox', 3), 5);
  assert.equal(promotion.nextVersionCode(tags, 'sandbox', 20), 21);
  assert.throws(() => promotion.nextVersionCode(['android/stable/2100000000'], 'stable'), /exhausted/);
  assert.throws(() => promotion.nextVersionCode([], 'stable', -1), /floor/);
  assert.throws(() => promotion.nextVersionCode([], 'stable', Number.NaN), /floor/);
  assert.throws(() => promotion.nextVersionCode([], 'beta'), /stable or sandbox/);
});

test('version names follow Album Haven semver and the sandbox short-sha suffix', () => {
  assert.equal(promotion.readReleaseVersion('X = 1\nRELEASE_VERSION = "0.10.0"\n'), '0.10.0');
  assert.throws(() => promotion.readReleaseVersion('RELEASE_VERSION = "0.10"\n'), /RELEASE_VERSION/);
  assert.equal(promotion.versionNameFor('stable', '0.10.0', COMMIT), '0.10.0');
  assert.equal(promotion.versionNameFor('sandbox', '0.10.0', COMMIT), '0.10.0-sandbox.b5f585f');
  assert.throws(() => promotion.versionNameFor('sandbox', '0.10.0', 'B5F585F2'), /40 lowercase/);
  assert.equal(promotion.versionTag('sandbox', 7), 'android/sandbox/7');
  assert.equal(promotion.apkName('stable', 3), 'album-haven-stable-3.apk');
});

test('bridge range comes from the shell source', () => {
  const source = 'const val PROTOCOL_MIN = 1\n        const val PROTOCOL_MAX = 2\n';
  assert.deepEqual(promotion.readBridgeRange(source), { min: 1, max: 2 });
  assert.throws(() => promotion.readBridgeRange('const val PROTOCOL_MIN = 1'), /PROTOCOL_MAX/);
  assert.throws(() => promotion.readBridgeRange('const val PROTOCOL_MIN = 3\nconst val PROTOCOL_MAX = 2'), /invalid/);
  // The promotion tooling reaches main before the shell does.
  const shell = path.join(root, 'apps/android-shell/app/src/main/java/org/albumhaven/shell/BridgeController.kt');
  if (fs.existsSync(shell)) assert.ok(promotion.readBridgeRange(fs.readFileSync(shell, 'utf8')).min >= 1);
});

function pipelineRun(overrides = {}) {
  return {
    id: 100, run_attempt: 2, path: '.github/workflows/pr-gates.yml', head_sha: COMMIT, event: 'pull_request',
    status: 'completed', conclusion: 'success', html_url: 'https://example.test/run/100',
    repository: { full_name: REPOSITORY }, head_repository: { full_name: REPOSITORY }, ...overrides,
  };
}

const LEGS = [...promotion.INSTRUMENTATION_JOB_SETS[0]];
const BUILD_LEGS = [...promotion.BUILD_JOB_SETS[0]];
const PIPELINE_JOBS = ['Cloud Verification Gate', ...BUILD_LEGS, ...LEGS];

function pipelineJobs(conclusions = {}) {
  return PIPELINE_JOBS.map((name) => ({ name, conclusion: Object.hasOwn(conclusions, name) ? conclusions[name] : 'success' }));
}

async function findPipeline(runs, jobs = () => pipelineJobs()) {
  const asked = [];
  const found = await promotion.findCompletePipelineRun({
    repository: REPOSITORY, commit: COMMIT, listRuns: async () => runs,
    listJobs: async (run) => { asked.push([run.id, run.run_attempt]); return jobs(run); },
  });
  return { found, asked };
}

test('promotion requires a successful complete PR Gates pipeline for exactly that commit', async () => {
  assert.deepEqual((await findPipeline([pipelineRun()])).found, { runId: 100, runAttempt: 2, url: 'https://example.test/run/100' });
  for (const patch of [
    { head_sha: 'f'.repeat(40) }, { conclusion: 'failure' }, { status: 'in_progress' }, { event: 'workflow_dispatch' },
    { path: '.github/workflows/other.yml' }, { repository: { full_name: 'fork/app' } }, { head_repository: { full_name: 'fork/app' } },
  ]) {
    const { found, asked } = await findPipeline([pipelineRun(patch)]);
    assert.equal(found, null, JSON.stringify(patch));
    assert.deepEqual(asked, []);
  }
  const refused = [[], [...pipelineJobs(), { name: 'Cloud Verification Gate', conclusion: 'failure' }]];
  for (const name of PIPELINE_JOBS) {
    refused.push(pipelineJobs().filter((job) => job.name !== name));
    for (const conclusion of ['failure', 'skipped', 'cancelled', null]) refused.push(pipelineJobs({ [name]: conclusion }));
  }
  for (const jobs of refused) {
    assert.equal((await findPipeline([pipelineRun()], () => jobs)).found, null, JSON.stringify(jobs));
  }
  const { found, asked } = await findPipeline([pipelineRun({ id: 5 }), pipelineRun({ id: 9 })],
    (run) => pipelineJobs(run.id === 5 ? {} : { [LEGS[2]]: 'skipped' }));
  assert.equal(found.runId, 5);
  assert.deepEqual(asked, [[9, 2], [5, 2]], 'newest runs are checked first');
  // A run from before the legs were split had one instrumentation job; a mix of the two never counts.
  const before = pipelineJobs().filter((job) => !LEGS.includes(job.name)).concat({ name: 'Android Instrumentation (API 29)', conclusion: 'success' });
  assert.equal((await findPipeline([pipelineRun()], () => before)).found.runId, 100);
  const mixed = before.concat(pipelineJobs().filter((job) => LEGS.slice(1).includes(job.name)));
  assert.equal((await findPipeline([pipelineRun()], () => mixed.filter((job) => job.name !== 'Android Instrumentation (API 29)'))).found, null);
  // A run from before the sandbox unit tests ran apart had one build job; a mix of the two never counts.
  const oneBuild = pipelineJobs().filter((job) => !BUILD_LEGS.includes(job.name)).concat({ name: 'Android Build, Lint and Unit Tests', conclusion: 'success' });
  assert.equal((await findPipeline([pipelineRun()], () => oneBuild)).found.runId, 100);
  assert.equal((await findPipeline([pipelineRun()], () => oneBuild.concat({ name: BUILD_LEGS[1], conclusion: 'success' })
    .filter((job) => job.name !== 'Android Build, Lint and Unit Tests'))).found, null);
  await assert.rejects(promotion.findCompletePipelineRun({ repository: REPOSITORY, commit: 'abc', listRuns: async () => [], listJobs: async () => [] }), /40 lowercase/);
});

test('stable requires and records its complete pipeline; sandbox records none', () => {
  const pipeline = { runId: 100, runAttempt: 2, url: 'https://example.test/run/100' };
  assert.deepEqual(promotion.ciGateFor('stable', pipeline), { ciGate: 'complete-pipeline', pipelineRunId: 100 });
  assert.throws(() => promotion.ciGateFor('stable', null), /no successful complete PR Gates pipeline/);
  assert.deepEqual(promotion.ciGateFor('sandbox', null), { ciGate: 'not-required' });
  assert.throws(() => promotion.ciGateFor('beta', pipeline), /stable or sandbox/);
});

const TREE = 'd'.repeat(40);
const HEAD = 'e'.repeat(40);
const PHONE_TESTS = { runId: 100, commit: COMMIT, url: 'https://example.test/run/100' };
const NO_PHONE_TESTS = { missing: 'Android Instrumentation (API 36 battery) (failed in run 100)' };

// The release commit with a base parent of another tree and the merged head, which holds the same tree unless told otherwise.
async function findPhoneTests({ runs = {}, jobs = () => pipelineJobs(), headTree = TREE }) {
  const trees = { [COMMIT]: TREE, [HEAD]: headTree, ['1'.repeat(40)]: '2'.repeat(40) };
  return promotion.findPhoneTestRun({
    repository: REPOSITORY, commit: COMMIT,
    readCommit: async (sha) => ({ tree: trees[sha], parents: sha === COMMIT ? ['1'.repeat(40), HEAD] : [] }),
    listRuns: async (sha) => runs[sha] || [],
    listJobs: async (run) => jobs(run),
  });
}

test('a forced promotion finds the run whose six phone jobs tested exactly the release commit\'s files', async () => {
  // Main's own run counts, and so does a run that failed elsewhere: only the phone jobs are asked for.
  const push = pipelineRun({ event: 'push', conclusion: 'failure' });
  assert.deepEqual(await findPhoneTests({ runs: { [COMMIT]: [push] } }), PHONE_TESTS);
  // The merged head's run counts when that commit's tree is the release commit's, and never otherwise.
  const head = pipelineRun({ id: 90, head_sha: HEAD, html_url: 'https://example.test/run/90' });
  assert.deepEqual(await findPhoneTests({ runs: { [HEAD]: [head] } }), { runId: 90, commit: HEAD, url: 'https://example.test/run/90' });
  assert.match((await findPhoneTests({ runs: { [HEAD]: [head] }, headTree: '3'.repeat(40) })).missing, /API 36 real server return\) \(no PR Gates run\)/);
  assert.match((await findPhoneTests({ runs: { [HEAD]: [head] }, headTree: '' })).missing, /no PR Gates run/);
  assert.match((await findPhoneTests({ runs: { ['1'.repeat(40)]: [pipelineRun({ head_sha: '1'.repeat(40) })] } })).missing, /no PR Gates run/);
  // Main may leave the phone jobs to the merged head's run: the release commit's own run then lacks them.
  const reused = await findPhoneTests({ runs: { [COMMIT]: [push], [HEAD]: [head] }, jobs: (run) => (run.id === 90 ? pipelineJobs() : []) });
  assert.equal(reused.runId, 90);
});

test('a forced promotion names every phone job without a success, the sixth included', async () => {
  assert.equal(LEGS.length, 6);
  const runs = { [COMMIT]: [pipelineRun({ event: 'push' })] };
  for (const name of LEGS) {
    for (const [conclusion, said] of [['failure', 'failed'], ['skipped', 'skipped'], ['cancelled', 'cancelled']]) {
      assert.deepEqual(await findPhoneTests({ runs, jobs: () => pipelineJobs({ [name]: conclusion }) }), { missing: `${name} (${said} in run 100)` });
    }
    assert.deepEqual(await findPhoneTests({ runs, jobs: () => pipelineJobs({ [name]: null }) }), { missing: `${name} (not finished in run 100)` });
    assert.deepEqual(await findPhoneTests({ runs, jobs: () => pipelineJobs().filter((job) => job.name !== name) }), { missing: `${name} (not in run 100)` });
  }
  for (const patch of [
    { head_sha: 'f'.repeat(40) }, { event: 'workflow_dispatch' }, { path: '.github/workflows/heavy-gates.yml' },
    { repository: { full_name: 'fork/app' } }, { head_repository: { full_name: 'fork/app' } },
  ]) assert.match((await findPhoneTests({ runs: { [COMMIT]: [pipelineRun(patch)] } })).missing, /no PR Gates run/, JSON.stringify(patch));
  // One run must hold all six: two runs that each lack another job prove nothing together.
  const two = { [COMMIT]: [pipelineRun({ id: 5 }), pipelineRun({ id: 9 })] };
  assert.ok((await findPhoneTests({ runs: two, jobs: (run) => pipelineJobs({ [LEGS[run.id === 5 ? 0 : 1]]: 'failure' }) })).missing);
  // Of a job that ran more than once, the latest attempt counts.
  const again = (first, second) => pipelineJobs().filter((job) => job.name !== LEGS[5])
    .concat({ name: LEGS[5], conclusion: second, run_attempt: 2 }, { name: LEGS[5], conclusion: first, run_attempt: 1 });
  assert.equal((await findPhoneTests({ runs, jobs: () => again('failure', 'success') })).runId, 100);
  assert.match((await findPhoneTests({ runs, jobs: () => again('success', 'failure') })).missing, /real server return\) \(failed in run 100\)/);
});

function forcedInput(overrides = {}) {
  return {
    phoneTests: PHONE_TESTS,
    reason: '  #180 admin-merged after flaky E2E  ', mainStatus: 'ahead', owner: 'owner', actor: 'owner',
    triggeringActor: 'owner', runId: 11, ...overrides,
  };
}

test('a forced stable gate needs the owner, a printable reason and a commit on main', () => {
  const gate = { ciGate: 'forced-main-release', forceReason: '#180 admin-merged after flaky E2E', smokeRunId: 11 };
  assert.deepEqual(promotion.forcedGateFor('stable', forcedInput()), { ...gate, phoneTests: { runId: 100, commit: COMMIT } });
  // The owner's own force goes on without phone tests, and the record says that none were found.
  assert.deepEqual(promotion.forcedGateFor('stable', forcedInput({ phoneTests: NO_PHONE_TESTS })), { ...gate, phoneTests: null });
  assert.throws(() => promotion.forcedGateFor('stable', forcedInput({ phoneTests: undefined })), /phone tests/, 'they must have been looked for');
  assert.equal(promotion.forcedGateFor('stable', forcedInput({ mainStatus: 'identical' })).ciGate, 'forced-main-release', 'the tip of main');
  assert.equal(promotion.forcedGateFor('stable', forcedInput({ reason: 'x'.repeat(200) })).forceReason.length, 200);
  for (const [patch, message] of [
    [{ mainStatus: 'behind' }, /not on main/],
    [{ mainStatus: 'diverged' }, /not on main/],
    [{ mainStatus: undefined }, /not on main/],
    [{ actor: 'collaborator' }, /repository owner/],
    [{ triggeringActor: 'collaborator' }, /repository owner/],
    [{ triggeringActor: undefined }, /repository owner/],
    [{ reason: '' }, /reason/],
    [{ reason: '   ' }, /reason/],
    [{ reason: undefined }, /reason/],
    [{ reason: 'x'.repeat(201) }, /reason/],
    [{ reason: 'two\nlines' }, /reason/],
    [{ reason: 'zero​width' }, /reason/],
    [{ runId: 0 }, /run/],
  ]) assert.throws(() => promotion.forcedGateFor('stable', forcedInput(patch)), message, JSON.stringify(patch));
  assert.throws(() => promotion.forcedGateFor('sandbox', forcedInput()), /only for stable/);
});

test('Android Auto Stable may force a release merged without a passed pipeline, and only with its own reason', () => {
  const bot = { actor: 'github-actions[bot]', triggeringActor: 'github-actions[bot]' };
  const reason = `${promotion.AUTO_STABLE_FORCE_PREFIX}v0.12.3: #252 merged without a passed PR Gates pipeline`;
  assert.deepEqual(promotion.forcedGateFor('stable', forcedInput({ ...bot, reason })),
    { ciGate: 'forced-main-release', forceReason: reason, smokeRunId: 11, phoneTests: { runId: 100, commit: COMMIT } });
  // It never publishes an app whose phone tests nobody saw pass. Its refusal says which test is missing and that a
  // repeat needs no new pull request.
  assert.throws(() => promotion.forcedGateFor('stable', forcedInput({ ...bot, reason, phoneTests: NO_PHONE_TESTS })), {
    message: 'The Android app of this release is not published yet. All six phone tests must first pass on the '
      + "release's files. Still missing: Android Instrumentation (API 36 battery) (failed in run 100). If a test failed "
      + 'by chance, repeat its job in that run, then start Android Auto Stable again with the release tag: no new pull '
      + 'request is needed. If the app is at fault, the fix needs a new pull request.',
  });
  for (const patch of [
    { ...bot, reason: '#252 admin-merged' },
    { actor: 'github-actions[bot]', triggeringActor: 'collaborator', reason },
    { actor: 'collaborator', triggeringActor: 'collaborator', reason },
  ]) assert.throws(() => promotion.forcedGateFor('stable', forcedInput(patch)), /owner or Android Auto Stable/, JSON.stringify(patch));
  assert.throws(() => promotion.forcedGateFor('stable', forcedInput({ ...bot, reason, mainStatus: 'diverged' })), /not on main/);
});

function release(overrides = {}) {
  return {
    tag_name: 'v0.10.0', draft: false, prerelease: false, author: { login: 'owner' }, body: '- Notes',
    html_url: 'https://github.com/owner/app/releases/tag/v0.10.0', ...overrides,
  };
}

test('stable promotion requires the authorized release whose tree and notes match', () => {
  const tree = 'd'.repeat(40);
  const good = { release: release(), releaseVersion: '0.10.0', owner: 'owner', sourceTree: tree, releaseTree: tree, changelog: '# Changelog\n\n## 0.10.0 - 2026-10-25\n\n- Notes\n' };
  assert.deepEqual(promotion.checkStableRelease(good), { errors: [], releaseNotesUrl: 'https://github.com/owner/app/releases/tag/v0.10.0' });
  for (const [patch, message] of [
    [{ release: null }, /No published/], [{ release: release({ tag_name: 'v0.9.50' }) }, /does not match/],
    [{ release: release({ draft: true }) }, /draft/], [{ release: release({ prerelease: true }) }, /prerelease/],
    [{ release: release({ author: { login: 'someone' } }) }, /repository owner/], [{ release: release({ body: '  ' }) }, /no release notes/],
    [{ release: release({ html_url: 'http://example.test/notes' }) }, /release-notes URL/], [{ releaseTree: 'e'.repeat(40) }, /tree differs/],
    [{ releaseTree: '' }, /tree differs/], [{ changelog: '## 0.9.50 - 2026-10-08\n' }, /CHANGELOG/],
  ]) {
    const result = promotion.checkStableRelease({ ...good, ...patch });
    assert.ok(result.errors.some((error) => message.test(error)), `${JSON.stringify(patch)}: ${result.errors}`);
    assert.equal(result.releaseNotesUrl, undefined);
  }
});

test('badging and signer output are parsed strictly', () => {
  const text = "package: name='org.albumhaven.app' versionCode='3' versionName='0.10.0' platformBuildVersionName='16'\nminSdkVersion:'29'\n";
  assert.deepEqual(promotion.parseBadging(text), { packageName: 'org.albumhaven.app', versionCode: 3, versionName: '0.10.0', minSdk: 29 });
  assert.throws(() => promotion.parseBadging("package: name='x'\n"), /badging/);
  const signer = `Signer #1 certificate DN: CN=Album Haven\nSigner #1 certificate SHA-256 digest: ${CERT}\nSigner #1 certificate SHA-1 digest: ${'a'.repeat(40)}\n`;
  assert.equal(promotion.parseSignerDigest(signer), CERT);
  assert.throws(() => promotion.parseSignerDigest(`${signer}Signer #2 certificate SHA-256 digest: ${'b'.repeat(64)}\n`), /more than one signer/);
  assert.throws(() => promotion.parseSignerDigest('DOES NOT VERIFY\n'), /single signer/);
});

test('a release APK must compile in the channel certificate as its update certificate', () => {
  const buildConfig = (value) => `public final class BuildConfig {\n  public static final String UPDATE_CERTIFICATE_SHA256 = "${value}";\n}\n`;
  assert.equal(promotion.checkCompiledCertificate(buildConfig(CERT), CERT), CERT);
  assert.throws(() => promotion.checkCompiledCertificate(buildConfig(''), CERT), /without an update certificate/);
  assert.throws(() => promotion.checkCompiledCertificate(buildConfig('b'.repeat(64)), CERT), /another update certificate/);
  assert.throws(() => promotion.checkCompiledCertificate('public final class BuildConfig {}\n', CERT), /no single update certificate/);
  assert.throws(() => promotion.checkCompiledCertificate(buildConfig(CERT) + buildConfig(CERT), CERT), /no single update certificate/);
  assert.throws(() => promotion.checkCompiledCertificate(buildConfig(''), ''), /not configured/);
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'compiled-certificate-'));
  const file = path.join(dir, 'BuildConfig.java');
  fs.writeFileSync(file, buildConfig(''));
  assert.throws(() => promotion.cli(['compiled-certificate', `--build-config=${file}`, `--certificate=${CERT}`]), /without an update certificate/);
  fs.writeFileSync(file, buildConfig(CERT));
  promotion.cli(['compiled-certificate', `--build-config=${file}`, `--certificate=${CERT}`]);
});

test('finalize writes an Update Manifest v1 and an APK only the synchronizer can decrypt', () => {
  const { result, outDir, keys, apkBytes } = finalize();
  const written = JSON.parse(fs.readFileSync(path.join(outDir, 'promotion.json'), 'utf8'));
  assert.deepEqual(written, result);
  assert.deepEqual(fs.readdirSync(outDir).sort(), ['album-haven-sandbox-7.apk.enc', 'promotion.json']);
  assert.deepEqual(Object.keys(result.manifest), promotion.MANIFEST_KEYS);
  assert.deepEqual(result.manifest, {
    schemaVersion: 1, channel: 'sandbox', applicationId: 'org.albumhaven.app.sandbox', versionCode: 7,
    versionName: '0.10.0-sandbox.b5f585f', sourceCommit: COMMIT,
    apkUrl: 'https://albumhaven.org/artifacts/android/sandbox/album-haven-sandbox-7.apk',
    apkSize: apkBytes.length, sha256: crypto.createHash('sha256').update(apkBytes).digest('hex'),
    signingCertificateSha256: CERT, minAndroidApi: 29, bridgeProtocolMin: 1, bridgeProtocolMax: 1,
    publishedAt: '2026-11-04T12:00:00Z', releaseNotesUrl: `https://github.com/${REPOSITORY}/commit/${COMMIT}`,
  });
  assert.deepEqual({ ...result, manifest: undefined }, {
    schemaVersion: 1, repository: REPOSITORY, workflow: '.github/workflows/android-promote.yml', runId: 11, runAttempt: 1,
    ciGate: 'not-required', versionTag: 'android/sandbox/7', encryptedApk: 'album-haven-sandbox-7.apk.enc',
    target: { sandbox: 2, branch: 'feature/gapless', label: '8 - Gapless Fix' }, manifest: undefined,
  });
  const blob = fs.readFileSync(path.join(outDir, 'album-haven-sandbox-7.apk.enc'));
  assert.equal(blob.includes(apkBytes), false, 'the APK is never uploaded in plaintext');
  assert.deepEqual(decrypt(blob, keys.privateKey), apkBytes);
  assert.throws(() => decrypt(blob, recipient().privateKey));
});

function rawPrivateKey(privateKey) {
  return privateKey.export({ format: 'der', type: 'pkcs8' }).subarray(-32).toString('base64');
}

test('the unsigned APK reaches the signing job readable only with the signing environment key', () => {
  const keys = recipient();
  const apkBytes = Buffer.from('unsigned apk bytes');
  const blob = promotion.encryptForRecipient(apkBytes, keys.publicBase64);
  assert.equal(blob.includes(apkBytes), false);
  assert.deepEqual(decrypt(blob, keys.privateKey), apkBytes, 'the format the synchronizer also reads');
  assert.deepEqual(promotion.decryptForRecipient(blob, rawPrivateKey(keys.privateKey)), apkBytes);

  assert.throws(() => promotion.decryptForRecipient(blob, rawPrivateKey(recipient().privateKey)), /not for this key or was altered/);
  const altered = Buffer.from(blob);
  altered[altered.length - 20] ^= 1;
  assert.throws(() => promotion.decryptForRecipient(altered, rawPrivateKey(keys.privateKey)), /not for this key or was altered/);
  assert.throws(() => promotion.decryptForRecipient(Buffer.from('plain apk'), rawPrivateKey(keys.privateKey)), /Not an encrypted/);
  assert.throws(() => promotion.decryptForRecipient(blob, ''), /Recipient private key must be 32 bytes of base64/);
  assert.throws(() => promotion.encryptForRecipient(apkBytes, undefined), /Recipient public key must be 32 bytes of base64/);
});

test('the workflow CLI encrypts, decrypts and generates recipient keys without printing private keys', (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'android-promotion-cli-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = (name) => path.join(dir, name);
  const printed = [];
  t.mock.method(process.stdout, 'write', (text) => { printed.push(String(text)); return true; });

  promotion.cli(['keygen', `--private-key=${file('signer.key')}`], {});
  t.mock.restoreAll();
  const publicKey = printed.join('').trim();
  const privateKey = fs.readFileSync(file('signer.key'), 'utf8').trim();
  assert.match(publicKey, /^[A-Za-z0-9+/]{43}=$/);
  assert.equal(printed.join('').includes(privateKey), false);
  assert.throws(() => promotion.cli(['keygen', `--private-key=${file('signer.key')}`], {}), /EEXIST/, 'never overwrites a key');

  fs.writeFileSync(file('app.apk'), 'unsigned apk bytes');
  promotion.cli(['encrypt', `--in=${file('app.apk')}`, `--out=${file('app.apk.enc')}`], { ANDROID_SIGNER_RECIPIENT_PUBLIC_KEY: publicKey });
  promotion.cli(['decrypt', `--in=${file('app.apk.enc')}`, `--out=${file('out.apk')}`], { ANDROID_SIGNER_RECIPIENT_PRIVATE_KEY: privateKey });
  assert.equal(fs.readFileSync(file('out.apk'), 'utf8'), 'unsigned apk bytes');
  assert.throws(() => promotion.cli(['encrypt', `--in=${file('app.apk')}`, `--out=${file('x')}`], {}), /Recipient public key/);
  assert.throws(() => promotion.cli(['sign'], {}), /Usage/);
});

function stable() {
  return {
    plan: plan({ channel: 'stable', versionName: '0.10.0', ciGate: 'complete-pipeline', pipelineRunId: 10, target: undefined }),
    badging: badging({ packageName: 'org.albumhaven.app', versionName: '0.10.0' }),
  };
}

function forced(overrides = {}) {
  const { pipelineRunId, ...base } = stable().plan;
  assert.equal(pipelineRunId, 10);
  return {
    ...stable(),
    plan: plan({ ...base, ciGate: 'forced-main-release', forceReason: '#180 admin-merged after flaky E2E', smokeRunId: 11, phoneTests: { runId: 100, commit: COMMIT }, ...overrides }),
  };
}

test('a forced stable promotion records its reason and smoke-check run instead of a pipeline', () => {
  const { result, outDir } = finalize(forced());
  assert.deepEqual([result.ciGate, result.forceReason, result.smokeRunId, result.runId],
    ['forced-main-release', '#180 admin-merged after flaky E2E', 11, 11]);
  assert.equal(Object.hasOwn(result, 'pipelineRunId'), false, 'a forced promotion claims no pipeline');
  assert.deepEqual(result.phoneTests, { runId: 100, commit: COMMIT }, 'the run that tested these files on phones');
  assert.equal(finalize(forced({ phoneTests: null })).result.phoneTests, null, 'none found is recorded, not left out');
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(outDir, 'promotion.json'), 'utf8')), result);
});

test('a stable promotion records its complete pipeline', () => {
  const { result } = finalize(stable());
  assert.deepEqual([result.ciGate, result.pipelineRunId, result.versionTag], ['complete-pipeline', 10, 'android/stable/7']);
  assert.equal(Object.hasOwn(result, 'target'), false, 'stable has no sandbox target');
});

test('a sandbox promotion names its sandbox, branch and an optional printable label', () => {
  assert.deepEqual(promotion.sandboxTarget({ sandbox: '12', branch: 'a/b-c.d', label: '  Chat  ' }), { sandbox: 12, branch: 'a/b-c.d', label: 'Chat' });
  assert.deepEqual(promotion.sandboxTarget({ sandbox: 5, branch: 'main', label: '' }), { sandbox: 5, branch: 'main', label: null });
  assert.deepEqual(promotion.sandboxTarget({ sandbox: '1', branch: 'main' }), { sandbox: 1, branch: 'main', label: null });
  for (const sandbox of ['', '0', '100', '01', '2a', ' ', undefined, 0, 100, 1.5]) {
    assert.throws(() => promotion.sandboxTarget({ sandbox, branch: 'main' }), /1 to 99/, String(sandbox));
  }
  for (const branch of ['', '-x', '/x', 'x/', 'a..b', 'x.lock', 'a b', 'a~b', undefined]) {
    assert.throws(() => promotion.sandboxTarget({ sandbox: 2, branch }), /branch/, String(branch));
  }
  for (const label of ['x'.repeat(61), 'bad\nline', 'zero\u200bwidth']) {
    assert.throws(() => promotion.sandboxTarget({ sandbox: 2, branch: 'main', label }), /label/, label);
  }
  assert.equal(promotion.sandboxTarget({ sandbox: 2, branch: 'main', label: '\u00e9'.repeat(60) }).label.length, 60);
});

test('finalize refuses an APK that does not match the plan, channel or certificate', () => {
  for (const [overrides, message] of [
    [{ signerDigest: 'd'.repeat(64) }, /not signed by the channel certificate/],
    [{ plan: plan({ certificate: '' }) }, /not configured/],
    [{ badging: badging({ packageName: 'org.albumhaven.app' }) }, /package/],
    [{ badging: badging({ versionCode: 6 }) }, /allocated version/],
    [{ badging: badging({ versionName: '0.10.0' }) }, /allocated version/],
    [{ badging: badging({ minSdk: 26 }) }, /minimum SDK/],
    [{ apkBytes: Buffer.alloc(0) }, /size/],
    [{ recipientPublicKey: 'not-a-key' }, /Recipient public key/],
    [{ plan: plan({ releaseNotesUrl: 'http://insecure.test/' }) }, /releaseNotesUrl/],
    [{ plan: plan({ versionName: '0.10.0-sandbox.1234567' }) }, /allocated version|versionName/],
    [{ plan: plan({ ciGate: 'complete-pipeline' }) }, /CI gate/],
    [{ ...stable(), plan: plan({ ...stable().plan, pipelineRunId: undefined }) }, /CI gate/],
    [{ ...stable(), plan: plan({ ...stable().plan, pipelineRunId: 0 }) }, /CI gate/],
    [{ ...stable(), plan: plan({ ...stable().plan, pipelineRunId: '10' }) }, /CI gate/],
    [{ ...stable(), plan: plan({ ...stable().plan, ciGate: 'not-required' }) }, /CI gate/],
    [{ plan: plan({ ciGate: undefined }) }, /CI gate/],
    [{ plan: plan({ pipelineRunId: 10 }) }, /CI gate/],
    [{ plan: plan({ pipelineRunId: null }) }, /CI gate/],
    [{ plan: plan({ ciGate: 'forced-main-release', forceReason: 'x', smokeRunId: 11 }) }, /CI gate/],
    [forced({ pipelineRunId: 10 }), /CI gate/],
    [forced({ forceReason: undefined }), /CI gate/],
    [forced({ forceReason: '' }), /CI gate/],
    [forced({ forceReason: ' padded ' }), /CI gate/],
    [forced({ forceReason: 'x'.repeat(201) }), /CI gate/],
    [forced({ forceReason: 'two\nlines' }), /CI gate/],
    [forced({ smokeRunId: undefined }), /CI gate/],
    [forced({ phoneTests: undefined }), /CI gate/],
    [forced({ phoneTests: { runId: 0, commit: COMMIT } }), /CI gate/],
    [forced({ phoneTests: { runId: 100, commit: 'main' } }), /CI gate/],
    [forced({ phoneTests: { runId: 100, commit: COMMIT, note: 'x' } }), /CI gate/],
    [forced({ smokeRunId: 12 }), /CI gate/],
    [forced({ smokeRunId: '11' }), /CI gate/],
    [{ ...stable(), plan: plan({ ...stable().plan, forceReason: 'x' }) }, /CI gate/],
    [{ ...stable(), plan: plan({ ...stable().plan, smokeRunId: 11 }) }, /CI gate/],
    [{ plan: plan({ target: undefined }) }, /sandbox it is for/],
    [{ plan: plan({ target: { sandbox: 2 } }) }, /branch/],
    [{ ...stable(), plan: plan({ ...stable().plan, target: { sandbox: 2, branch: 'main' } }) }, /stable promotion has no sandbox target/],
  ]) assert.throws(() => finalize(overrides), message, JSON.stringify(Object.keys(overrides)));
});

test('manifest validation mirrors the Android updater rules', () => {
  const { manifest } = finalize().result;
  assert.deepEqual(promotion.validateManifest(manifest, 'sandbox'), []);
  assert.ok(promotion.validateManifest(manifest, 'stable').length > 0);
  for (const patch of [
    { extra: 1 }, { schemaVersion: 2 }, { versionCode: 0 }, { versionCode: '7' }, { sourceCommit: 'abc' },
    { versionName: '0.10.0' }, { apkUrl: 'https://evil.test/artifacts/android/sandbox/a.apk' },
    { apkUrl: 'https://albumhaven.org/artifacts/android/stable/a.apk' }, { apkUrl: 'https://albumhaven.org/artifacts/android/sandbox/a.apk?x=1' },
    { apkUrl: 'https://albumhaven.org/artifacts/android/sandbox/../a.apk' }, { apkSize: 200 * 1024 * 1024 + 1 },
    { sha256: 'A'.repeat(64) }, { minAndroidApi: 28 }, { bridgeProtocolMax: 0 }, { publishedAt: '2026-11-04 12:00:00' },
  ]) assert.ok(promotion.validateManifest({ ...manifest, ...patch }, 'sandbox').length > 0, JSON.stringify(patch));
  const { apkUrl, ...missing } = manifest;
  assert.ok(apkUrl && promotion.validateManifest(missing, 'sandbox').length > 0);
});

function jobBlock(workflow, name) {
  const start = workflow.indexOf(`\n  ${name}:\n`);
  assert.ok(start >= 0, `${name} job exists`);
  const next = workflow.slice(start + 3).search(/^ {2}[a-z_]+:\r?$/m);
  return workflow.slice(start, next < 0 ? undefined : start + 3 + next);
}

test('android-promote is a dispatch-only, per-channel locked workflow with isolated signing', () => {
  const workflow = fs.readFileSync(path.join(root, '.github/workflows/android-promote.yml'), 'utf8').replaceAll('\r\n', '\n');
  assert.match(workflow, /^on:\n {2}workflow_dispatch:\n/m);
  assert.doesNotMatch(workflow, /^ {2}(?:push|pull_request|pull_request_target|schedule|workflow_run):/m);
  assert.match(workflow, /^concurrency:\n {2}group: android-promote-\$\{\{ inputs\.channel \}\}\n {2}cancel-in-progress: false$/m);
  assert.match(workflow, /^permissions:\n {2}contents: read$/m);
  assert.match(workflow, /options:\n {10}- sandbox\n {10}- stable\n/);
  // A sandbox promotion names its sandbox, branch and label; the run name lets a sandbox see its rebuild running.
  for (const input of ['sandbox', 'branch', 'label']) {
    assert.match(workflow, new RegExp(`\\n {6}${input}:\\n {8}description: '[^\\n]+'\\n {8}required: false\\n {8}type: string\\n`), input);
  }
  assert.ok(workflow.includes("run-name: Android ${{ inputs.channel }} promotion of ${{ inputs.commit }}${{ inputs.sandbox && format(' for sandbox{0}', inputs.sandbox) || '' }}${{ inputs.force_reason && ' (forced)' || '' }}\n"));
  // The forced stable path is an explicit, reasoned input, never a default.
  assert.match(workflow, /\n {6}force_reason:\n {8}description: '[^\n]+'\n {8}required: false\n {8}type: string\n/);

  const verify = jobBlock(workflow, 'verify');
  assert.match(verify, /test "\$GITHUB_REF" = refs\/heads\/main/);
  assert.match(verify, /findCompletePipelineRun/);
  assert.match(verify, /const pipeline = forceReason \|\| promotion\.CHANNELS\[channel\]\.ciGate === 'not-required' \? null : await promotion\.findCompletePipelineRun\(\{/);
  // Forced: no pipeline, but the owner dispatched it, main contains the commit and the run's own
  // smoke checks stand in for the pipeline; the release check below still applies.
  assert.ok(verify.includes('FORCE_REASON: ${{ inputs.force_reason }}'));
  assert.ok(verify.includes('TRIGGERING_ACTOR: ${{ github.triggering_actor }}'));
  assert.match(verify, /const gate = forceReason\n {14}\? promotion\.forcedGateFor\(channel, \{/);
  assert.ok(verify.includes('basehead: `${commit}...main`'));
  assert.ok(verify.includes('actor: context.actor, triggeringActor: process.env.TRIGGERING_ACTOR, runId: Number(process.env.GITHUB_RUN_ID)'));
  assert.match(verify, /: promotion\.ciGateFor\(channel, pipeline\);/);
  // Forced: the phone jobs' run is looked for, and a promotion without one says so before everything else.
  assert.match(verify, /const phoneTests = forceReason \? await promotion\.findPhoneTestRun\(\{/);
  assert.ok(verify.includes("filter: 'all'"), 'every attempt of the phone jobs');
  assert.match(verify, /\n {16}reason: forceReason,\n {16}phoneTests,\n/);
  assert.ok(verify.includes('if (phoneTests?.missing) {'));
  assert.ok(verify.indexOf('if (phoneTests?.missing) {') < verify.indexOf('addHeading(`Android ${channel} promotion plan`)'));
  assert.ok(verify.indexOf('forcedGateFor') < verify.indexOf('checkStableRelease'), 'a forced promotion still needs its release');
  assert.match(verify, /\.\.\.gate,\n/);
  // A sandbox commit needs no pipeline but must be on a branch here: a fork's pull request head is
  // fetchable from this repository too, so the check reads only branch history and never fetches
  // the commit on demand.
  const branch = verify.slice(verify.indexOf('- name: Require a branch of this repository to contain a sandbox commit'));
  assert.match(branch, /^ {8}if: \$\{\{ inputs\.channel == 'sandbox' \}\}\n/m);
  assert.match(branch, /fetch --quiet --no-tags --filter=tree:0 origin '\+refs\/heads\/\*:refs\/heads\/\*'\n {10}# [^\n]+\n {10}git -C "\$branches" remote remove origin\n {10}git -C "\$branches" config --unset extensions\.partialClone \|\| test \$\? -eq 5\n/);
  assert.match(branch, /for-each-ref --contains "\$COMMIT" --count=1 --format='%\(refname:short\)' refs\/heads\)"\n {12}test -n "\$branch" \|\| refuse\n/);
  // A named branch must itself contain the commit; the branch used is what the target records.
  assert.ok(branch.includes('merge-base --is-ancestor "$COMMIT" "refs/heads/$BRANCH"'));
  assert.ok(branch.includes(`printf 'name=%s\\n' "$branch" >> "$GITHUB_OUTPUT"`));
  assert.ok(verify.includes('BRANCH: ${{ steps.branch.outputs.name }}'));
  assert.ok(verify.includes('promotion.sandboxTarget({ sandbox: process.env.SANDBOX, branch: process.env.BRANCH, label: process.env.LABEL })'));
  assert.ok(verify.includes('...(target && { target }),\n'));
  assert.match(branch, /cat-file -e "\$COMMIT\^\{commit\}" 2>\/dev\/null \|\| refuse\n/);
  assert.ok(verify.indexOf('Require a branch') < verify.indexOf('ciGateFor'), 'the branch check runs before allocation');
  assert.match(verify, /checkStableRelease/);
  assert.match(verify, /listMatchingRefs/);
  assert.doesNotMatch(verify, /secrets\.|environment:/);

  const build = jobBlock(workflow, 'build');
  // No actions/checkout of the source: its post-job step would run git where the container wrote.
  assert.match(build, /git -C source fetch --quiet --no-tags --depth=1 "\$GITHUB_SERVER_URL\/\$GITHUB_REPOSITORY" "\$COMMIT"\n/);
  assert.match(build, /test "\$\(git -C source rev-parse HEAD\)" = "\$COMMIT"/);
  assert.doesNotMatch(build, /ref: \$\{\{ inputs\.commit \}\}/);
  assert.equal((build.match(/git -C source/g) || []).length, 3, 'git touches the source only before the container runs');
  assert.ok(build.indexOf('git -C source rev-parse') < build.indexOf('docker run'));
  // The untrusted source runs only in a pinned, unprivileged container that sees just its checkout,
  // and the job neither restores nor saves any Actions cache.
  const dockers = build.match(/^ {10}docker run [\s\S]*?(?=\n\n)/gm);
  assert.equal(dockers.length, 2, 'the forced smoke checks and the release build');
  for (const docker of dockers) {
    assert.match(docker, /^ {10}docker run --rm --user "\$\(id -u\):\$\(id -g\)" --cap-drop=ALL --security-opt=no-new-privileges\n/);
    assert.match(docker, /\n {10}--env HOME=\/tmp --env GRADLE_USER_HOME=\/tmp\/gradle\n/);
    assert.match(docker, /\n {10}--volume "\$GITHUB_WORKSPACE\/source:\/source" --workdir \/source\/apps\/android-shell\n/);
    assert.match(docker, /\n {10}ghcr\.io\/cirruslabs\/android-sdk@sha256:[0-9a-f]{64}\n {10}\.\/gradlew /);
    assert.equal((docker.match(/--volume|--mount|-v /g) || []).length, 1, 'only the checkout is mounted');
    assert.equal((docker.match(/--env /g) || []).length, 2, 'no runner environment enters the container');
    assert.doesNotMatch(docker, /--privileged|--env-file|docker\.sock|--network=host|--cap-add|ACTIONS_|GITHUB_TOKEN/);
  }
  assert.equal(new Set(dockers.map((docker) => docker.match(/android-sdk@sha256:[0-9a-f]{64}/)[0])).size, 1, 'one pinned image');
  assert.equal((build.match(/gradlew/g) || []).length, 2, 'Gradle runs only in the container');
  // A forced promotion runs the Android unit tests before the release build, so neither a failing
  // test nor a failing build reaches signing; the synchronizer checks this step's conclusion.
  const smoke = build.slice(build.indexOf('- name: Run the Android unit tests in an isolated container'));
  assert.match(smoke, /^- name: Run the Android unit tests in an isolated container\n {8}if: \$\{\{ inputs\.force_reason != '' \}\}\n/);
  assert.match(dockers[0], /\.\/gradlew --no-daemon --console=plain testStableDebugUnitTest :playback-engine:testDebugUnitTest$/);
  assert.ok(build.indexOf('Run the Android unit tests') < build.indexOf('Assemble the release APK'));
  assert.doesNotMatch(build, /setup-java|setup-android|setup-gradle|sdkmanager|actions\/cache|cache:/);
  assert.match(build, /test "\$\(realpath -e "\$apk"\)" = "\$apk" && test -f "\$apk"/);
  // The release build's compiled update certificate is the channel's, checked by tooling from main
  // before the APK leaves the job.
  assert.match(build, /android-promotion\.cjs compiled-certificate "--build-config=\$config" "--certificate=\$CERTIFICATE"\n/);
  assert.match(build, /test "\$\(realpath -e "\$config"\)" = "\$config" && test -f "\$config"/);
  assert.ok(build.indexOf('Assemble the release APK') < build.indexOf('compiled-certificate')
    && build.indexOf('Checkout promotion tooling') < build.indexOf('compiled-certificate')
    && build.indexOf('compiled-certificate') < build.indexOf('android-promotion.cjs encrypt'));
  assert.doesNotMatch(build, /secrets\.|environment:|contents: write/);
  assert.match(build, /retention-days: 1\n/);
  // The public repository's artifacts are downloadable by any signed-in user: the unsigned APK
  // leaves the build only encrypted to the signing environment, and is deleted from disk first.
  assert.match(build, /ANDROID_SIGNER_RECIPIENT_PUBLIC_KEY: \$\{\{ vars\.ANDROID_SIGNER_RECIPIENT_PUBLIC_KEY \}\}/);
  assert.match(build, /android-promotion\.cjs encrypt "--in=\$apk" "--out=\$RUNNER_TEMP\/unsigned\/unsigned\.apk\.enc"\n {10}rm -f "\$apk"/);
  assert.match(build, /path: \$\{\{ runner\.temp \}\}\/unsigned\/unsigned\.apk\.enc\n/);
  for (const path of workflow.match(/^ {10}path: [^\n]+/gm)) assert.doesNotMatch(path, /\.apk$/, path);

  const sign = jobBlock(workflow, 'sign');
  assert.match(sign, /environment: android-\$\{\{ inputs\.channel \}\}/);
  assert.match(sign, /permissions:\n {6}contents: read\n {4}steps:/);
  assert.doesNotMatch(sign, /ref: \$\{\{ inputs\.commit \}\}|gradlew/, 'signing never runs the promoted source');
  assert.doesNotMatch(sign, /setup-android|sdkmanager|setup-node|github-script|createRef/,
    'signing installs no SDK, runs no third-party action and writes nothing to the repository');
  assert.match(sign, /ANDROID_SIGNER_RECIPIENT_PRIVATE_KEY: \$\{\{ secrets\.ANDROID_SIGNER_RECIPIENT_PRIVATE_KEY \}\}/);
  assert.match(sign, /android-promotion\.cjs decrypt/);
  assert.match(sign, /tools="\$ANDROID_HOME\/build-tools\/36\.0\.0"/);
  assert.match(sign, /^ {4}runs-on: ubuntu-24\.04$/m, 'the preinstalled build-tools come from a pinned image');
  assert.match(sign, /--ks-pass env:ANDROID_KEYSTORE_PASSWORD --key-pass env:ANDROID_KEYSTORE_PASSWORD/);
  assert.match(sign, /trap 'rm -f "\$keystore"' EXIT/);
  // The keystore exists only while apksigner signs: decoded after zipalign, removed before the
  // signed APK is parsed.
  const steps = ['zipalign" -P 16', 'base64 --decode > "$keystore"', 'apksigner" sign', 'rm -f "$keystore"\n', 'apksigner" verify', 'aapt2" dump badging'];
  const positions = steps.map((step) => sign.indexOf(step));
  assert.ok(positions.every((position) => position >= 0), JSON.stringify(positions));
  assert.deepEqual([...positions].sort((left, right) => left - right), positions);
  assert.match(sign, /rm -f "\$RUNNER_TEMP\/unsigned\.apk"/);
  assert.match(sign, /rm -f "\$RUNNER_TEMP\/signed\.apk"/);
  assert.match(sign, /name: android-signed-\$\{\{ inputs\.channel \}\}-\$\{\{ needs\.verify\.outputs\.version_code \}\}/);

  const record = jobBlock(workflow, 'record');
  assert.match(record, /permissions:\n {6}contents: write\n {4}steps:/);
  assert.doesNotMatch(record, /secrets\.|environment:|checkout/);
  assert.ok(record.indexOf('createRef') < record.indexOf('name: Upload the promotion artifact'), 'tag before the artifact');
  assert.match(record, /refs\/tags\/android\/\$\{plan\.channel\}\/\$\{plan\.versionCode\}/);
  assert.match(record, /name: android-promotion-\$\{\{ inputs\.channel \}\}-\$\{\{ needs\.verify\.outputs\.version_code \}\}/);
  assert.match(record, /retention-days: 90/);

  const cleanup = jobBlock(workflow, 'cleanup');
  assert.match(cleanup, /if: \$\{\{ always\(\) \}\}/);
  assert.match(cleanup, /permissions:\n {6}actions: write\n {4}steps:/);
  assert.match(cleanup, /"android-unsigned-\$\{\{ inputs\.channel \}\}-\$\{\{ needs\.verify\.outputs\.version_code \}\}"/);
  assert.match(cleanup, /"android-signed-\$\{\{ inputs\.channel \}\}-\$\{\{ needs\.verify\.outputs\.version_code \}\}"/);
  assert.match(cleanup, /deleteArtifact/);
  assert.doesNotMatch(cleanup, /secrets\.|checkout/);

  assert.equal((workflow.match(/contents: write/g) || []).length, 1, 'only the record job writes');
  assert.deepEqual(workflow.match(/secrets\.[A-Z0-9_]+/g).sort(), ['secrets.ANDROID_KEYSTORE_BASE64',
    'secrets.ANDROID_KEYSTORE_PASSWORD', 'secrets.ANDROID_SIGNER_RECIPIENT_PRIVATE_KEY'], 'only the signing job reads secrets');
  assert.doesNotMatch(workflow, /echo[^\n]*(?:KEYSTORE|PASSWORD|PRIVATE_KEY)/);
  // A moved tag cannot change what runs next to the signing key: every action is a full commit.
  for (const uses of workflow.match(/uses: [^\n]+/g)) assert.match(uses, /^uses: [\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$/, uses);
});

test('the test_build label only asks main to promote a same-repository pull request head to sandbox', () => {
  const workflow = fs.readFileSync(path.join(root, '.github/workflows/android-test-build.yml'), 'utf8').replaceAll('\r\n', '\n');
  // pull_request, never pull_request_target: forks get no write token, and this run cannot reach
  // the signing environment, whose deployment branch is main only.
  assert.match(workflow, /^on:\n {2}pull_request:\n {4}types:\n {6}- labeled\n {6}- synchronize\n {6}- reopened\n\n/m);
  assert.doesNotMatch(workflow, /pull_request_target|workflow_run|workflow_call|unlabeled/);
  assert.match(workflow, /^permissions: \{\}$/m);
  // Job-level, so a run whose job is skipped never joins the group and cancels a pending request.
  assert.doesNotMatch(workflow, /^concurrency:/m);
  const dispatch = jobBlock(workflow, 'dispatch');
  assert.match(dispatch, /\n {4}concurrency:\n {6}group: android-test-build-\$\{\{ github\.event\.pull_request\.number \}\}\n {6}cancel-in-progress: true\n/);
  assert.match(dispatch, /github\.event\.pull_request\.head\.repo\.full_name == github\.repository\n/);
  assert.match(dispatch, /&& github\.event\.sender\.login == github\.repository_owner\n/);
  assert.match(dispatch, /&& github\.event\.pull_request\.state == 'open'\n/);
  assert.match(dispatch, /github\.event\.action == 'labeled' && github\.event\.label\.name == 'test_build'\n/);
  assert.match(dispatch, /github\.event\.action != 'labeled' && contains\(github\.event\.pull_request\.labels\.\*\.name, 'test_build'\)\)\n/);
  assert.match(dispatch, /permissions:\n {6}actions: write\n {4}steps:/);
  assert.match(dispatch, /COMMIT: \$\{\{ github\.event\.pull_request\.head\.sha \}\}\n/);
  assert.ok(dispatch.includes("workflow_id: 'android-promote.yml',\n              ref: 'main',\n              inputs: { commit, channel: 'sandbox', sandbox, branch: process.env.BRANCH, label },"));
  // Exactly one sandbox<N> label names the sandbox; the title (untrusted text) arrives only through env.
  assert.ok(dispatch.includes('/^sandbox([1-9]\\d?)$/'));
  assert.ok(dispatch.includes('if (slots.length !== 1) throw new Error'));
  assert.ok(dispatch.includes('TITLE: ${{ github.event.pull_request.title }}\n'));
  assert.doesNotMatch(dispatch.slice(dispatch.indexOf('script: |')), /\$\{\{/, 'no expression is interpolated into the script');
  assert.doesNotMatch(workflow, /secrets\.|environment:|checkout|contents: write|stable/);
  const uses = workflow.match(/uses: [^\n]+/g);
  assert.deepEqual(uses, ['uses: actions/github-script@f28e40c7f34bde8b3046d885e986cb6290c5673b # v7.1.0']);
});

test('a published release asks main for a stable promotion only when its APK sources changed', () => {
  const workflow = fs.readFileSync(path.join(root, '.github/workflows/android-auto-stable.yml'), 'utf8').replaceAll('\r\n', '\n');
  assert.match(workflow, /^on:\n {2}release:\n {4}types:\n {6}- published\n {2}workflow_dispatch:\n/m);
  assert.doesNotMatch(workflow, /pull_request_target|workflow_run|workflow_call|push:/);
  assert.match(workflow, /^permissions: \{\}$/m);
  const decide = jobBlock(workflow, 'decide');
  assert.match(decide, /\n {4}concurrency:\n {6}group: android-auto-stable\n {6}cancel-in-progress: false\n/);
  assert.match(decide, /permissions:\n {6}actions: write\n {6}contents: read\n {6}pull-requests: read\n {4}steps:/);
  // It decides from the merged pull request's head and the last stable promotion. A head with a
  // passed pipeline is promoted as is; without one, the release commit is promoted forced, with
  // the automatic reason only Android Auto Stable may give (owner, December 5, 2026).
  assert.ok(decide.includes('candidate.merged_at && candidate.merge_commit_sha === commit'));
  assert.ok(decide.includes('promotion.latestVersionTag('));
  // The stable tag and the head are compared in a full clone: GitHub's compare API lists changed
  // files on its first page only, which broke every check past 100 commits (December 19, 2026).
  assert.match(decide, /\n {10}fetch-depth: 0\n/);
  assert.ok(decide.includes("promotion.commitOf(`refs/tags/${latest}`)")
    && decide.includes('promotion.stableApkSources(promotion.changedPaths(stableCommit, head))'));
  assert.doesNotMatch(decide, /compareCommits/);
  assert.ok(decide.includes("workflow_id: 'pr-gates.yml', head_sha: head, event: 'pull_request', status: 'success'"));
  assert.ok(decide.includes("workflow_id: 'android-promote.yml', ref: 'main', inputs: { commit: head, channel: 'stable' }"));
  assert.ok(decide.includes('commit, channel: \'stable\',\n')
    && decide.includes('force_reason: `${promotion.AUTO_STABLE_FORCE_PREFIX}${tag}:'));
  assert.doesNotMatch(decide.slice(decide.indexOf('script: |')), /\$\{\{/, 'no expression is interpolated into the script');
  assert.doesNotMatch(workflow, /secrets\.|environment:|contents: write|sandbox/);
  for (const uses of workflow.match(/uses: [^\n]+/g)) assert.match(uses, /^uses: [\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$/, uses);
});

test('PR Gates ignores the test_build label', () => {
  const { applyPipelineSkips, classifyPipelineLabels } = require('../../scripts/ci/classify-pr-review-scope.cjs');
  const trusted = { repository: REPOSITORY, headRepository: REPOSITORY };
  for (const labels of [[], ['skip_tests'], ['run_reviews'], ['skip_reviews', 'skip_tests']]) {
    const withLabel = [...labels, 'test_build'];
    assert.deepEqual(classifyPipelineLabels(withLabel, undefined, 'labeled', COMMIT), classifyPipelineLabels(labels, undefined, 'labeled', COMMIT));
    assert.deepEqual(applyPipelineSkips({ mode: 'full' }, { ...trusted, labels: withLabel }), applyPipelineSkips({ mode: 'full' }, { ...trusted, labels }));
  }
});
