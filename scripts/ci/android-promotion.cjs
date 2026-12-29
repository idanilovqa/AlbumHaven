// Shared logic for .github/workflows/android-promote.yml: applies the channel's CI gate, verifies
// a stable release, allocates the channel's next version code, carries the unsigned APK to the
// signing job encrypted to the signing environment's key, and turns the signed APK into an Update
// Manifest v1 plus an APK encrypted to the deployment synchronizer's key.
const { execFileSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

// Stable needs the commit's complete pipeline; sandbox test builds may precede it and record no
// pipeline (owner decision, November 5, 2026).
const CHANNELS = Object.freeze({
  stable: Object.freeze({ applicationId: 'org.albumhaven.app', flavor: 'Stable', ciGate: 'complete-pipeline' }),
  sandbox: Object.freeze({ applicationId: 'org.albumhaven.app.sandbox', flavor: 'Sandbox', ciGate: 'not-required' }),
});
// The owner's deliberate exception for a stable release commit on main that was admin-merged
// without a complete pipeline (owner decision, December 2, 2026): it records why and which PR Gates
// run tested the same files on phones, and the promotion run itself runs the Android unit tests
// before the release build.
const FORCED_CI_GATE = 'forced-main-release';
const FORCE_REASON_MAX = 200;
const GATE_RECORD_KEYS = Object.freeze(['pipelineRunId', 'forceReason', 'smokeRunId', 'phoneTests']);
// The canonical artifact host. The synchronizer may bind apkUrl to the origin of the server it
// publishes into (a sandbox's own origin); every other manifest field is published unchanged.
const ARTIFACT_ORIGIN = 'https://albumhaven.org';
const PIPELINE_WORKFLOW = '.github/workflows/pr-gates.yml';
const PROMOTE_WORKFLOW = '.github/workflows/android-promote.yml';
// The gate passes when the classifier skipped the Android jobs, so each must also have succeeded.
const PIPELINE_REQUIRED_JOBS = Object.freeze(['Cloud Verification Gate']);
// The build job's legs (pr-gates.yml test_android): the sandbox flavor's unit tests run apart; before that, one job.
const BUILD_JOB_SETS = Object.freeze([
  Object.freeze(['Android Build, Lint and Stable Unit Tests', 'Android Sandbox Unit Tests']),
  Object.freeze(['Android Build, Lint and Unit Tests']),
]);
// The instrumentation job's legs (tests/ci/android-connected-jobs.json); before they were split, one job.
const INSTRUMENTATION_JOB_SETS = Object.freeze([
  Object.freeze([
    'Android Instrumentation (API 29 playback)', 'Android Instrumentation (API 29 network and downloads)',
    'Android Instrumentation (API 36 shell and update)', 'Android Instrumentation (API 36 battery)',
    'Android Instrumentation (API 36 real server)', 'Android Instrumentation (API 36 real server return)',
  ]),
  Object.freeze(['Android Instrumentation (API 29)']),
]);
const MIN_ANDROID_API = 29;
const MAX_VERSION_CODE = 2_100_000_000;
const MAX_APK_BYTES = 200 * 1024 * 1024;
const MANIFEST_KEYS = Object.freeze([
  'schemaVersion', 'channel', 'applicationId', 'versionCode', 'versionName', 'sourceCommit',
  'apkUrl', 'apkSize', 'sha256', 'signingCertificateSha256', 'minAndroidApi',
  'bridgeProtocolMin', 'bridgeProtocolMax', 'publishedAt', 'releaseNotesUrl',
]);
const SHA256_HEX = /^[0-9a-f]{64}$/;
const COMMIT = /^[0-9a-f]{40}$/;
const SEMVER = /^(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})$/;
const SANDBOX_VERSION = /^(?:0|[1-9]\d{0,4})\.(?:0|[1-9]\d{0,4})\.(?:0|[1-9]\d{0,4})-sandbox\.([0-9a-f]{7,12})$/;
const PUBLISHED_AT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z$/;
const APK_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.apk$/;
const BRANCH = /^[A-Za-z0-9][A-Za-z0-9._\/-]{0,199}$/;
const LABEL_MAX = 60;
// Encrypted APK: magic, ephemeral X25519 public key, AES-256-GCM nonce, ciphertext, tag.
const ENCRYPTION_MAGIC = Buffer.from('AHAPKv1\n', 'ascii');
const ENCRYPTION_INFO = Buffer.from('album-haven-android-apk-v1', 'ascii');
const X25519_SPKI_PREFIX = Buffer.from('302a300506032b656e032100', 'hex');
const X25519_PKCS8_PREFIX = Buffer.from('302e020100300506032b656e04220420', 'hex');

function fail(message) {
  throw new Error(message);
}

function requireChannel(channel) {
  if (!Object.hasOwn(CHANNELS, channel)) fail(`Channel must be stable or sandbox, got: ${JSON.stringify(channel)}`);
  return channel;
}

function requireCommit(commit) {
  if (typeof commit !== 'string' || !COMMIT.test(commit)) fail('Commit must be exactly 40 lowercase hexadecimal characters');
  return commit;
}

/**
 * Where a sandbox promotion is published: the sandbox slot (1-99) its chat deployed to, the branch
 * holding the commit, and an optional short label such as the chat title. Stable has no target.
 */
function sandboxTarget({ sandbox, branch, label }) {
  const digits = String(sandbox ?? '').trim();
  const slot = typeof sandbox === 'number' ? sandbox : /^[1-9]\d?$/.test(digits) ? Number(digits) : Number.NaN;
  if (!Number.isInteger(slot) || slot < 1 || slot > 99) {
    fail('A sandbox promotion needs the sandbox it is for: a number from 1 to 99');
  }
  if (typeof branch !== 'string' || !BRANCH.test(branch) || branch.includes('..') || branch.endsWith('/') || branch.endsWith('.lock')) {
    fail('A sandbox promotion needs the branch that contains its commit');
  }
  const text = typeof label === 'string' ? label.trim() : '';
  if (text.length > LABEL_MAX || /[\p{Cc}\p{Cf}]/u.test(text)) fail(`The label must be at most ${LABEL_MAX} printable characters`);
  return { sandbox: slot, branch, label: text || null };
}

function versionTag(channel, versionCode) {
  return `android/${requireChannel(channel)}/${versionCode}`;
}

// Changes under the Android project that never reach the stable APK: unit, device and fixture
// sources, the sandbox flavor, local build output and documentation.
const ANDROID_PROJECT = 'apps/android-shell/';
const OUTSIDE_STABLE_APK = /^apps\/android-shell\/(?:(?:app|playback-engine)\/src\/(?:test|androidTest|testFixtures|sandbox)\/|(?:[^/]+\/)*build\/|(?:[^/]+\/)*[^/]+\.md$)/;

/** The changed paths that are stable APK sources; none means the current stable APK is still current. */
function stableApkSources(changedPaths) {
  return changedPaths.filter((name) => name.startsWith(ANDROID_PROJECT) && !OUTSIDE_STABLE_APK.test(name));
}

function gitIn(cwd, args) {
  return execFileSync('git', args, { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
}

/** The commit `ref` names in the clone at `cwd`; throws when the clone does not have it. */
function commitOf(ref, { cwd = process.cwd() } = {}) {
  try {
    return gitIn(cwd, ['rev-parse', '--verify', '--quiet', `${ref}^{commit}`]).trim();
  } catch {
    return fail(`Cannot compare for the stable APK: ${ref} is not a commit in this clone`);
  }
}

/**
 * Every path changed on `head` since its merge base with `base`, read from the clone: unlike
 * GitHub's compare API, which lists files on its first page only and at most 300 of them, it has
 * no cap. A rename names both paths. Throws when either commit is missing.
 */
function changedPaths(base, head, { cwd = process.cwd() } = {}) {
  const from = commitOf(base, { cwd });
  const to = commitOf(head, { cwd });
  return gitIn(cwd, ['diff', '--no-renames', '--name-only', '-z', `${from}...${to}`]).split('\0').filter(Boolean);
}

/** The channel promotion tag with the highest version code, or null when the channel has none. */
function latestVersionTag(tagNames, channel) {
  const highest = nextVersionCode(tagNames, channel) - 1;
  return highest ? versionTag(channel, highest) : null;
}

function apkName(channel, versionCode) {
  return `album-haven-${requireChannel(channel)}-${versionCode}.apk`;
}

/** The highest version code recorded by a channel's promotion tags, plus one. */
function nextVersionCode(tagNames, channel, floor = 0) {
  requireChannel(channel);
  if (!Number.isSafeInteger(floor) || floor < 0) fail('Version code floor must be a non-negative integer');
  const pattern = new RegExp(`^android/${channel}/([1-9]\\d{0,9})$`);
  const highest = tagNames.reduce((max, name) => {
    const match = pattern.exec(name);
    return match ? Math.max(max, Number(match[1])) : max;
  }, 0);
  const next = Math.max(highest, floor) + 1;
  if (next > MAX_VERSION_CODE) fail('Version code space is exhausted');
  return next;
}

function readReleaseVersion(versionPy) {
  const match = /^RELEASE_VERSION = "([^"]+)"[ \t]*\r?$/m.exec(versionPy);
  if (!match || !SEMVER.test(match[1])) fail('version.py has no major.minor.patch RELEASE_VERSION');
  return match[1];
}

function versionNameFor(channel, releaseVersion, commit) {
  requireChannel(channel);
  if (!SEMVER.test(releaseVersion)) fail('Release version must be major.minor.patch');
  return channel === 'stable' ? releaseVersion : `${releaseVersion}-sandbox.${requireCommit(commit).slice(0, 7)}`;
}

/** Stable is Album Haven semver; sandbox appends `-sandbox.<short-sha>` of its own commit. */
function versionNameMatches(name, channel, commit) {
  if (channel === 'stable') return SEMVER.test(name);
  const match = SANDBOX_VERSION.exec(name);
  return Boolean(match) && commit.startsWith(match[1]);
}

function readBridgeRange(bridgeControllerKt) {
  const read = (name) => {
    const match = new RegExp(`const val ${name} = (\\d+)\\b`).exec(bridgeControllerKt);
    return match ? Number(match[1]) : fail(`BridgeController.kt has no ${name}`);
  };
  const min = read('PROTOCOL_MIN');
  const max = read('PROTOCOL_MAX');
  if (min < 1 || max < min || max > 1000) fail('Bridge protocol range is invalid');
  return { min, max };
}

function hasChangelogSection(changelog, releaseVersion) {
  const escaped = releaseVersion.replaceAll('.', '\\.');
  return new RegExp(`^##\\s+${escaped}\\s+-\\s+\\d{4}-\\d{2}-\\d{2}\\s*$`, 'm').test(changelog);
}

/**
 * Stable promotion needs the published Album Haven release for the commit's own version: tag
 * `v<version>`, not a draft or prerelease, published by the repository owner, with release
 * notes, whose tagged tree is exactly the promoted commit's tree.
 */
function checkStableRelease({ release, releaseVersion, owner, sourceTree, releaseTree, changelog }) {
  const errors = [];
  if (!release) return { errors: [`No published Album Haven release v${releaseVersion}`] };
  if (release.tag_name !== `v${releaseVersion}`) errors.push(`Release tag ${release.tag_name} does not match v${releaseVersion}`);
  if (release.draft) errors.push('Release is a draft');
  if (release.prerelease) errors.push('Release is a prerelease');
  if (release.author?.login !== owner) errors.push('Release was not published by the repository owner');
  if (!String(release.body || '').trim()) errors.push('Release has no release notes');
  if (!/^https:\/\/github\.com\/[^/]+\/[^/]+\/releases\/tag\/[^/?#]+$/.test(String(release.html_url || ''))) {
    errors.push('Release has no release-notes URL');
  }
  if (!COMMIT.test(String(sourceTree)) || sourceTree !== releaseTree) {
    errors.push('Promoted commit tree differs from the release tag tree');
  }
  if (!hasChangelogSection(changelog, releaseVersion)) errors.push(`CHANGELOG.md has no ${releaseVersion} section`);
  return { errors, releaseNotesUrl: errors.length ? undefined : release.html_url };
}

/**
 * A commit's complete pipeline: a successful PR Gates run for exactly that head in this
 * repository whose Cloud Verification Gate, Android build job and every instrumentation leg succeeded. The gate fails in
 * focused, skipped-test, draft and fork runs, so a green gate is the authoritative full-pipeline
 * conclusion; the Android jobs prove that run built and tested the sources promotion builds.
 */
async function findCompletePipelineRun({ listRuns, listJobs, repository, commit }) {
  requireCommit(commit);
  const runs = (await listRuns()).filter((run) => run.path === PIPELINE_WORKFLOW
    && run.head_sha === commit
    && run.event === 'pull_request'
    && run.status === 'completed'
    && run.conclusion === 'success'
    && run.repository?.full_name === repository
    && run.head_repository?.full_name === repository);
  runs.sort((left, right) => right.id - left.id);
  for (const run of runs) {
    const jobs = await listJobs(run);
    const succeeded = (name) => {
      const named = jobs.filter((job) => job.name === name);
      return named.length === 1 && named[0].conclusion === 'success';
    };
    if (PIPELINE_REQUIRED_JOBS.every(succeeded) && BUILD_JOB_SETS.some((names) => names.every(succeeded))
      && INSTRUMENTATION_JOB_SETS.some((names) => names.every(succeeded))) {
      return { runId: run.id, runAttempt: run.run_attempt, url: run.html_url };
    }
  }
  return null;
}

/** The provenance of the channel's CI gate: a complete pipeline's run for stable, nothing for sandbox. */
function ciGateFor(channel, pipeline) {
  const { ciGate } = CHANNELS[requireChannel(channel)];
  if (ciGate === 'not-required') return { ciGate };
  if (!pipeline) fail('Commit has no successful complete PR Gates pipeline that ran the Android jobs');
  return { ciGate, pipelineRunId: pipeline.runId };
}

/** What a run says about one phone job: null for a success, otherwise why it is none. The latest attempt counts. */
function phoneJobFault(jobs, name, run) {
  const named = jobs.filter((job) => job.name === name).sort((left, right) => (right.run_attempt || 1) - (left.run_attempt || 1));
  if (!named.length) return `${name} (not in run ${run.id})`;
  if (named[0].conclusion === 'success') return null;
  const { conclusion } = named[0];
  return `${name} (${conclusion === 'failure' ? 'failed' : conclusion || 'not finished'} in run ${run.id})`;
}

/**
 * The PR Gates run in which every phone job tested the release commit's files: a run on the commit
 * itself, or on a parent of it whose git tree is the same (the merged pull request's head, whose run
 * main reuses). The run's other jobs may have failed; that is what a forced promotion is for.
 * Without such a run, `missing` names each phone job and what the best run says about it.
 */
async function findPhoneTestRun({ readCommit, listRuns, listJobs, repository, commit }) {
  const phoneJobs = INSTRUMENTATION_JOB_SETS[0];
  const release = await readCommit(requireCommit(commit));
  if (!COMMIT.test(String(release.tree))) fail('The release commit has no readable tree');
  const commits = [commit];
  for (const parent of release.parents) {
    if ((await readCommit(parent)).tree === release.tree) commits.push(parent);
  }
  let faults = phoneJobs.map((name) => `${name} (no PR Gates run)`);
  let known = false;
  for (const tested of commits) {
    const runs = (await listRuns(tested)).filter((run) => run.path === PIPELINE_WORKFLOW
      && run.head_sha === tested
      && (run.event === 'pull_request' || run.event === 'push')
      && run.repository?.full_name === repository
      && run.head_repository?.full_name === repository);
    runs.sort((left, right) => right.id - left.id);
    for (const run of runs) {
      const jobs = await listJobs(run);
      const found = phoneJobs.map((name) => phoneJobFault(jobs, name, run)).filter(Boolean);
      if (!found.length) return { runId: run.id, commit: tested, url: run.html_url };
      if (!known || found.length < faults.length) faults = found;
      known = true;
    }
  }
  return { missing: faults.join(', ') };
}

function isForceReason(reason) {
  return typeof reason === 'string' && reason.length >= 1 && reason.length <= FORCE_REASON_MAX
    && reason === reason.trim() && !/[\p{Cc}\p{Cf}]/u.test(reason);
}

/** Android Auto Stable dispatches with the workflow token, so its runs act as this bot. */
const AUTO_STABLE_ACTOR = 'github-actions[bot]';
/** How Android Auto Stable's reasons begin; no other dispatch by the bot may force. */
const AUTO_STABLE_FORCE_PREFIX = 'Automatic after release ';

/**
 * The forced stable gate in place of a complete pipeline, for a commit main contains
 * (`mainStatus` is GitHub's comparison of the commit to main: `ahead` when main descends from it,
 * `identical` at its tip), with a printable reason. The repository owner may dispatch it, and so
 * may Android Auto Stable for a release merged without a passed pipeline, once its phone jobs have
 * passed on the same files. The stable release check still
 * applies, and this run's own smoke checks are recorded as its evidence, with the run that tested
 * the same files on phones (`phoneTests`, from findPhoneTestRun). Android Auto Stable is refused
 * without that run; the owner's own force goes on and records that there is none.
 */
function forcedGateFor(channel, { reason, phoneTests, mainStatus, owner, actor, triggeringActor, runId }) {
  if (requireChannel(channel) !== 'stable') fail('A forced promotion is only for stable');
  const text = typeof reason === 'string' ? reason.trim() : '';
  if (!isForceReason(text)) fail(`A forced promotion needs a reason of at most ${FORCE_REASON_MAX} printable characters`);
  const byOwner = Boolean(owner) && actor === owner && triggeringActor === owner;
  const byAutoStable = actor === AUTO_STABLE_ACTOR && triggeringActor === AUTO_STABLE_ACTOR
    && text.startsWith(AUTO_STABLE_FORCE_PREFIX);
  if (!byOwner && !byAutoStable) fail('Only the repository owner or Android Auto Stable may force a stable promotion');
  if (mainStatus !== 'ahead' && mainStatus !== 'identical') fail('A forced promotion commit is not on main');
  if (!Number.isSafeInteger(runId) || runId < 1) fail('A forced promotion needs its own run id');
  if (!phoneTests) fail('A forced promotion must look for its phone tests');
  const needsPhoneTests = byAutoStable;
  if (phoneTests.missing && needsPhoneTests) {
    fail('The Android app of this release is not published yet. All six phone tests must first pass on the '
      + `release's files. Still missing: ${phoneTests.missing}. If a test failed by chance, repeat its job in that run, `
      + 'then start Android Auto Stable again with the release tag: no new pull request is needed. If the app is at '
      + 'fault, the fix needs a new pull request.');
  }
  return {
    ciGate: FORCED_CI_GATE,
    forceReason: text,
    smokeRunId: runId,
    phoneTests: phoneTests.missing ? null : { runId: phoneTests.runId, commit: phoneTests.commit },
  };
}

/** The recorded phone tests: null for none found, or exactly the run and the commit it ran on. */
function isPhoneTestRecord(record) {
  return record === null || (typeof record === 'object' && Object.keys(record).sort().join() === 'commit,runId'
    && Number.isSafeInteger(record.runId) && record.runId >= 1 && COMMIT.test(String(record.commit)));
}

/** The plan's CI gate provenance as promotion.json records it, or null when the channel does not allow it. */
function gateRecord(channel, plan) {
  const only = (...keys) => GATE_RECORD_KEYS.every((key) => keys.includes(key) || plan[key] === undefined);
  const { ciGate } = CHANNELS[channel];
  if (plan.ciGate === ciGate && ciGate === 'not-required') return only() ? { ciGate } : null;
  if (plan.ciGate === ciGate) {
    return only('pipelineRunId') && Number.isSafeInteger(plan.pipelineRunId) && plan.pipelineRunId >= 1
      ? { ciGate, pipelineRunId: plan.pipelineRunId } : null;
  }
  if (channel === 'stable' && plan.ciGate === FORCED_CI_GATE) {
    return only('forceReason', 'smokeRunId', 'phoneTests') && isForceReason(plan.forceReason)
      && Number.isSafeInteger(plan.smokeRunId) && plan.smokeRunId === plan.runId && isPhoneTestRecord(plan.phoneTests)
      ? { ciGate: FORCED_CI_GATE, forceReason: plan.forceReason, smokeRunId: plan.smokeRunId, phoneTests: plan.phoneTests } : null;
  }
  return null;
}

/** `aapt2 dump badging` facts the manifest and the version allocation must agree with. */
function parseBadging(text) {
  const pkg = /^package: name='([^']+)' versionCode='(\d+)' versionName='([^']*)'/m.exec(text);
  const minSdk = /^(?:minSdkVersion|sdkVersion):'(\d+)'/m.exec(text);
  if (!pkg || !minSdk) fail('APK badging lacks package, version or minimum SDK');
  return { packageName: pkg[1], versionCode: Number(pkg[2]), versionName: pkg[3], minSdk: Number(minSdk[1]) };
}

/** The single signer's certificate digest from `apksigner verify --print-certs`. */
function parseSignerDigest(text) {
  if (/^Signer #2\b/m.test(text)) fail('APK has more than one signer');
  const digests = [...text.matchAll(/^Signer #1 certificate SHA-256 digest: ([0-9a-f]{64})\s*$/gm)];
  if (digests.length !== 1) fail('APK has no single signer certificate digest');
  return digests[0][1];
}

/**
 * The update certificate a release build compiled in, from its generated BuildConfig.java, which
 * must be the channel's: an empty or misnamed Gradle property builds an app that never offers an update.
 */
function checkCompiledCertificate(buildConfig, expected) {
  if (!SHA256_HEX.test(String(expected))) fail('Expected signing certificate is not configured');
  const values = [...buildConfig.matchAll(/\bUPDATE_CERTIFICATE_SHA256 = "([^"]*)";/g)];
  if (values.length !== 1) fail('BuildConfig has no single update certificate');
  const compiled = values[0][1];
  if (compiled === '') fail('The release APK was built without an update certificate, so it would never offer an update');
  if (compiled !== expected) fail('The release APK trusts another update certificate than the channel signing certificate');
  return compiled;
}

function isHttpsUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && Boolean(url.hostname) && !url.username && !url.password;
  } catch {
    return false;
  }
}

/** Every rule the Android updater (UpdateManifest.kt) applies, so CI never emits what it refuses. */
function validateManifest(manifest, channel) {
  const errors = [];
  const keys = Object.keys(manifest || {});
  if (keys.length !== MANIFEST_KEYS.length || !MANIFEST_KEYS.every((key) => keys.includes(key))) {
    return ['Manifest keys differ from Update Manifest v1'];
  }
  const integer = (key, min, max) => Number.isInteger(manifest[key]) && manifest[key] >= min && manifest[key] <= max;
  const text = (key) => typeof manifest[key] === 'string';
  const { applicationId } = CHANNELS[requireChannel(channel)];
  if (manifest.schemaVersion !== 1) errors.push('schemaVersion must be 1');
  if (manifest.channel !== channel) errors.push('wrong channel');
  if (manifest.applicationId !== applicationId) errors.push('wrong applicationId');
  if (!integer('versionCode', 1, MAX_VERSION_CODE)) errors.push('invalid versionCode');
  if (!text('sourceCommit') || !COMMIT.test(manifest.sourceCommit)) errors.push('invalid sourceCommit');
  if (!text('versionName') || !versionNameMatches(manifest.versionName, channel, String(manifest.sourceCommit))) {
    errors.push('versionName does not match channel rules');
  }
  const expectedPath = `/artifacts/android/${channel}/`;
  let url = null;
  try {
    url = new URL(manifest.apkUrl);
  } catch { /* reported below */ }
  const name = url ? url.pathname.slice(expectedPath.length) : '';
  if (!url || url.origin !== ARTIFACT_ORIGIN || url.search || url.hash || url.username
    || !url.pathname.startsWith(expectedPath) || !APK_NAME.test(name) || manifest.apkUrl !== `${ARTIFACT_ORIGIN}${expectedPath}${name}`) {
    errors.push('apkUrl must be an APK in this channel on the artifact origin');
  }
  if (!integer('apkSize', 1, MAX_APK_BYTES)) errors.push('invalid apkSize');
  if (!text('sha256') || !SHA256_HEX.test(manifest.sha256)) errors.push('invalid sha256');
  if (!text('signingCertificateSha256') || !SHA256_HEX.test(manifest.signingCertificateSha256)) {
    errors.push('invalid signingCertificateSha256');
  }
  if (!integer('minAndroidApi', MIN_ANDROID_API, 1000)) errors.push('invalid minAndroidApi');
  if (!integer('bridgeProtocolMin', 1, 1000) || !integer('bridgeProtocolMax', manifest.bridgeProtocolMin, 1000)) {
    errors.push('invalid bridge protocol range');
  }
  if (!text('publishedAt') || !PUBLISHED_AT.test(manifest.publishedAt) || Number.isNaN(Date.parse(manifest.publishedAt))) {
    errors.push('invalid publishedAt');
  }
  if (!text('releaseNotesUrl') || !isHttpsUrl(manifest.releaseNotesUrl)) errors.push('invalid releaseNotesUrl');
  return errors;
}

function sha256Hex(bytes) {
  return crypto.createHash('sha256').update(bytes).digest('hex');
}

/** 32 raw key bytes from their canonical base64, as repository variables and secrets hold them. */
function rawX25519Key(base64, role) {
  const text = String(base64 || '').trim();
  const raw = Buffer.from(text, 'base64');
  if (raw.length !== 32 || raw.toString('base64') !== text) fail(`Recipient ${role} key must be 32 bytes of base64`);
  return raw;
}

function x25519PublicKey(raw) {
  return crypto.createPublicKey({ key: Buffer.concat([X25519_SPKI_PREFIX, raw]), format: 'der', type: 'spki' });
}

function rawPublicKey(keyObject) {
  return keyObject.export({ format: 'der', type: 'spki' }).subarray(-32);
}

function apkKey(privateKey, publicKey, ephemeralRaw, recipientRaw) {
  const shared = crypto.diffieHellman({ privateKey, publicKey });
  return Buffer.from(crypto.hkdfSync('sha256', shared, Buffer.alloc(0),
    Buffer.concat([ENCRYPTION_INFO, ephemeralRaw, recipientRaw]), 32));
}

/**
 * Encrypts to an X25519 recipient key; only its private key can recover the APK. The build job
 * encrypts the unsigned APK to the signing environment's key, the sign job the signed APK to the
 * deployment synchronizer's.
 */
function encryptForRecipient(plaintext, recipientPublicKeyBase64) {
  const recipientRaw = rawX25519Key(recipientPublicKeyBase64, 'public');
  const ephemeral = crypto.generateKeyPairSync('x25519');
  const ephemeralRaw = rawPublicKey(ephemeral.publicKey);
  const key = apkKey(ephemeral.privateKey, x25519PublicKey(recipientRaw), ephemeralRaw, recipientRaw);
  const nonce = crypto.randomBytes(12);
  const header = Buffer.concat([ENCRYPTION_MAGIC, ephemeralRaw, nonce]);
  const cipher = crypto.createCipheriv('aes-256-gcm', key, nonce);
  cipher.setAAD(header);
  const ciphertext = Buffer.concat([cipher.update(plaintext), cipher.final()]);
  return Buffer.concat([header, ciphertext, cipher.getAuthTag()]);
}

/** Recovers what [encryptForRecipient] encrypted to this private key; anything else fails. */
function decryptForRecipient(blob, recipientPrivateKeyBase64) {
  const privateKey = crypto.createPrivateKey({
    key: Buffer.concat([X25519_PKCS8_PREFIX, rawX25519Key(recipientPrivateKeyBase64, 'private')]), format: 'der', type: 'pkcs8',
  });
  const headerLength = ENCRYPTION_MAGIC.length + 32 + 12;
  if (blob.length < headerLength + 16 || !blob.subarray(0, ENCRYPTION_MAGIC.length).equals(ENCRYPTION_MAGIC)) {
    fail('Not an encrypted Album Haven APK');
  }
  const ephemeralRaw = blob.subarray(ENCRYPTION_MAGIC.length, ENCRYPTION_MAGIC.length + 32);
  const header = blob.subarray(0, headerLength);
  const key = apkKey(privateKey, x25519PublicKey(ephemeralRaw), ephemeralRaw, rawPublicKey(crypto.createPublicKey(privateKey)));
  const decipher = crypto.createDecipheriv('aes-256-gcm', key, header.subarray(-12));
  decipher.setAAD(header);
  decipher.setAuthTag(blob.subarray(blob.length - 16));
  try {
    return Buffer.concat([decipher.update(blob.subarray(headerLength, blob.length - 16)), decipher.final()]);
  } catch {
    throw new Error('Encrypted APK is not for this key or was altered');
  }
}

/** A new recipient key pair: the private key goes to [privateKeyPath] only, never to the output. */
function generateRecipientKey(privateKeyPath) {
  const { publicKey, privateKey } = crypto.generateKeyPairSync('x25519');
  const raw = privateKey.export({ format: 'der', type: 'pkcs8' }).subarray(-32);
  fs.writeFileSync(privateKeyPath, `${raw.toString('base64')}\n`, { flag: 'wx', mode: 0o600 });
  return rawPublicKey(publicKey).toString('base64');
}

/**
 * Checks the signed APK against the allocated plan and writes the promotion artifact:
 * promotion.json (provenance plus the manifest, plaintext data) and the encrypted APK.
 */
function finalizePromotion({ plan, apkBytes, badging, signerDigest, recipientPublicKey, outDir, now = new Date() }) {
  const channel = requireChannel(plan.channel);
  const errors = [];
  if (!SHA256_HEX.test(String(plan.certificate))) errors.push('Expected signing certificate is not configured');
  if (signerDigest !== plan.certificate) errors.push('APK is not signed by the channel certificate');
  const gate = gateRecord(channel, plan);
  if (!gate) errors.push('CI gate does not match the channel');
  let target = null;
  if (channel === 'sandbox') {
    try {
      target = sandboxTarget(plan.target || {});
    } catch (error) {
      errors.push(error.message);
    }
  } else if (plan.target != null) {
    errors.push('A stable promotion has no sandbox target');
  }
  if (badging.packageName !== CHANNELS[channel].applicationId) errors.push('APK package does not match the channel');
  if (badging.versionCode !== plan.versionCode || badging.versionName !== plan.versionName) {
    errors.push('APK version does not match the allocated version');
  }
  if (badging.minSdk !== MIN_ANDROID_API) errors.push(`APK minimum SDK must be ${MIN_ANDROID_API}`);
  if (apkBytes.length < 1 || apkBytes.length > MAX_APK_BYTES) errors.push('APK size is out of bounds');
  if (errors.length) fail(errors.join('\n'));

  const name = apkName(channel, plan.versionCode);
  const manifest = {
    schemaVersion: 1,
    channel,
    applicationId: CHANNELS[channel].applicationId,
    versionCode: plan.versionCode,
    versionName: plan.versionName,
    sourceCommit: plan.commit,
    apkUrl: `${ARTIFACT_ORIGIN}/artifacts/android/${channel}/${name}`,
    apkSize: apkBytes.length,
    sha256: sha256Hex(apkBytes),
    signingCertificateSha256: signerDigest,
    minAndroidApi: badging.minSdk,
    bridgeProtocolMin: plan.bridgeProtocolMin,
    bridgeProtocolMax: plan.bridgeProtocolMax,
    publishedAt: now.toISOString().replace(/\.\d{3}Z$/, 'Z'),
    releaseNotesUrl: plan.releaseNotesUrl,
  };
  const manifestErrors = validateManifest(manifest, channel);
  if (manifestErrors.length) fail(manifestErrors.join('\n'));
  const promotion = {
    schemaVersion: 1,
    repository: plan.repository,
    workflow: PROMOTE_WORKFLOW,
    runId: plan.runId,
    runAttempt: plan.runAttempt,
    ...gate,
    versionTag: versionTag(channel, plan.versionCode),
    encryptedApk: `${name}.enc`,
    ...(target && { target }),
    manifest,
  };
  fs.mkdirSync(outDir, { recursive: true });
  fs.writeFileSync(path.join(outDir, promotion.encryptedApk), encryptForRecipient(apkBytes, recipientPublicKey));
  fs.writeFileSync(path.join(outDir, 'promotion.json'), `${JSON.stringify(promotion, null, 2)}\n`);
  return promotion;
}

function cli(argv = process.argv.slice(2), env = process.env) {
  const [command, ...rest] = argv;
  const options = Object.fromEntries(rest.map((arg) => {
    const match = /^--([a-z-]+)=(.*)$/.exec(arg);
    return match ? [match[1], match[2]] : fail(`Unexpected argument: ${arg}`);
  }));
  if (command === 'encrypt') {
    fs.writeFileSync(options.out, encryptForRecipient(fs.readFileSync(options.in), env.ANDROID_SIGNER_RECIPIENT_PUBLIC_KEY));
    return;
  }
  if (command === 'decrypt') {
    fs.writeFileSync(options.out, decryptForRecipient(fs.readFileSync(options.in), env.ANDROID_SIGNER_RECIPIENT_PRIVATE_KEY),
      { mode: 0o600 });
    return;
  }
  if (command === 'compiled-certificate') {
    checkCompiledCertificate(fs.readFileSync(options['build-config'], 'utf8'), options.certificate);
    return;
  }
  if (command === 'keygen') {
    process.stdout.write(`${generateRecipientKey(options['private-key'])}\n`);
    return;
  }
  if (command !== 'finalize') {
    fail('Usage: android-promotion.cjs finalize --plan=FILE --apk=FILE --badging=FILE --certs=FILE --out=DIR'
      + ' | encrypt --in=FILE --out=FILE | decrypt --in=FILE --out=FILE | keygen --private-key=FILE'
      + ' | compiled-certificate --build-config=FILE --certificate=SHA256');
  }
  const promotion = finalizePromotion({
    plan: JSON.parse(fs.readFileSync(options.plan, 'utf8')),
    apkBytes: fs.readFileSync(options.apk),
    badging: parseBadging(fs.readFileSync(options.badging, 'utf8')),
    signerDigest: parseSignerDigest(fs.readFileSync(options.certs, 'utf8')),
    recipientPublicKey: env.ANDROID_ARTIFACT_RECIPIENT_PUBLIC_KEY,
    outDir: options.out,
  });
  process.stdout.write(`${JSON.stringify({ versionTag: promotion.versionTag, manifest: promotion.manifest }, null, 2)}\n`);
}

if (require.main === module) cli();

module.exports = {
  CHANNELS,
  ENCRYPTION_INFO,
  ENCRYPTION_MAGIC,
  BUILD_JOB_SETS,
  INSTRUMENTATION_JOB_SETS,
  MANIFEST_KEYS,
  apkName,
  checkCompiledCertificate,
  checkStableRelease,
  changedPaths,
  ciGateFor,
  commitOf,
  cli,
  decryptForRecipient,
  encryptForRecipient,
  finalizePromotion,
  findCompletePipelineRun,
  findPhoneTestRun,
  forcedGateFor,
  AUTO_STABLE_FORCE_PREFIX,
  latestVersionTag,
  nextVersionCode,
  parseBadging,
  parseSignerDigest,
  readBridgeRange,
  readReleaseVersion,
  requireChannel,
  requireCommit,
  sandboxTarget,
  stableApkSources,
  validateManifest,
  versionNameFor,
  versionTag,
};
