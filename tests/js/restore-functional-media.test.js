const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const repoRoot = path.resolve(__dirname, '..', '..');
const modulePath = path.join(repoRoot, 'scripts', 'ci', 'restore-functional-media.cjs');

function loadRestoreModule() {
  assert.ok(fs.existsSync(modulePath), 'functional media restore module is required');
  delete require.cache[require.resolve(modulePath)];
  return require(modulePath);
}

// Fixture files keep a whole-second modified time, which every platform's copy can keep exactly.
const FIXTURE_TIME = new Date(Date.UTC(2024, 0, 2, 3, 4, 5));

function write(root, relativePath, value, time = FIXTURE_TIME) {
  const destination = path.join(root, ...relativePath.split('/'));
  fs.mkdirSync(path.dirname(destination), { recursive: true });
  fs.writeFileSync(destination, value);
  fs.utimesSync(destination, time, time);
}

function modifiedNs(root, relativePath) {
  return fs.statSync(path.join(root, ...relativePath.split('/')), { bigint: true }).mtimeNs;
}

test('media restore repairs changed and missing files and removes only writable extras', () => {
  const restore = loadRestoreModule();
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-media-restore-'));
  const sourceRoot = path.join(tempRoot, 'downloaded', 'media');
  const writableRoot = path.join(tempRoot, 'fixture-work', 'shared', 'media');
  const outsidePath = path.join(tempRoot, 'owner-file.txt');
  try {
    write(sourceRoot, 'Artist/Album/01.mp3', 'baseline-one');
    write(sourceRoot, 'Artist/Album/02.mp3', 'baseline-two');
    fs.cpSync(sourceRoot, writableRoot, { recursive: true, preserveTimestamps: true });
    write(writableRoot, 'Artist/Album/01.mp3', 'mutated');
    fs.rmSync(path.join(writableRoot, 'Artist', 'Album', '02.mp3'));
    write(writableRoot, 'Artist/Album/generated.tmp', 'extra');
    fs.writeFileSync(outsidePath, 'owner', 'utf8');

    const result = restore.restoreMediaTree({ sourceMediaRoot: sourceRoot, writableMediaRoot: writableRoot });

    assert.deepEqual(result, {
      restored: 2,
      removed: 1,
      unchanged: 0,
      changed: ['Artist/Album/01.mp3', 'Artist/Album/02.mp3', 'Artist/Album/generated.tmp'],
    });
    assert.equal(fs.readFileSync(path.join(writableRoot, 'Artist', 'Album', '01.mp3'), 'utf8'), 'baseline-one');
    assert.equal(fs.readFileSync(path.join(writableRoot, 'Artist', 'Album', '02.mp3'), 'utf8'), 'baseline-two');
    assert.equal(fs.existsSync(path.join(writableRoot, 'Artist', 'Album', 'generated.tmp')), false);
    assert.equal(fs.readFileSync(outsidePath, 'utf8'), 'owner');
    assert.deepEqual(restore.verifyMediaTree(sourceRoot, writableRoot), { files: 2 });
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('media restore leaves identical files untouched', () => {
  const restore = loadRestoreModule();
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-media-clean-'));
  const sourceRoot = path.join(tempRoot, 'downloaded', 'media');
  const writableRoot = path.join(tempRoot, 'fixture-work', 'shared', 'media');
  try {
    write(sourceRoot, 'Artist/Album/01.mp3', 'same');
    fs.cpSync(sourceRoot, writableRoot, { recursive: true, preserveTimestamps: true });
    const before = fs.statSync(path.join(writableRoot, 'Artist', 'Album', '01.mp3')).mtimeMs;

    assert.deepEqual(
      restore.restoreMediaTree({ sourceMediaRoot: sourceRoot, writableMediaRoot: writableRoot }),
      { restored: 0, removed: 0, unchanged: 1, changed: [] },
    );
    assert.equal(fs.statSync(path.join(writableRoot, 'Artist', 'Album', '01.mp3')).mtimeMs, before);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('media restore rejects aliases, non-media roots, and links before mutation', () => {
  const restore = loadRestoreModule();
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-media-safety-'));
  const sourceRoot = path.join(tempRoot, 'downloaded', 'media');
  const writableRoot = path.join(tempRoot, 'fixture-work', 'shared', 'media');
  try {
    write(sourceRoot, 'Artist/Album/01.mp3', 'same');
    fs.cpSync(sourceRoot, writableRoot, { recursive: true, preserveTimestamps: true });
    assert.throws(
      () => restore.restoreMediaTree({ sourceMediaRoot: sourceRoot, writableMediaRoot: sourceRoot }),
      /distinct/,
    );
    assert.throws(
      () => restore.restoreMediaTree({ sourceMediaRoot: path.dirname(sourceRoot), writableMediaRoot: writableRoot }),
      /media roots/,
    );
    assert.throws(
      () => restore.restoreMediaTree({ sourceMediaRoot: sourceRoot, writableMediaRoot: path.dirname(writableRoot) }),
      /media roots/,
    );
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('media verification reports byte drift without repairing it', () => {
  const restore = loadRestoreModule();
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-media-verify-'));
  const sourceRoot = path.join(tempRoot, 'downloaded', 'media');
  const writableRoot = path.join(tempRoot, 'fixture-work', 'shared', 'media');
  try {
    write(sourceRoot, 'Artist/Album/01.mp3', 'baseline');
    fs.cpSync(sourceRoot, writableRoot, { recursive: true, preserveTimestamps: true });
    write(writableRoot, 'Artist/Album/01.mp3', 'changed');

    assert.throws(() => restore.verifyMediaTree(sourceRoot, writableRoot), /differs/);
    assert.equal(fs.readFileSync(path.join(writableRoot, 'Artist', 'Album', '01.mp3'), 'utf8'), 'changed');
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('media capture copies the settled writable media to a new source that later restores return to', () => {
  const restore = loadRestoreModule();
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-media-capture-'));
  const writableRoot = path.join(tempRoot, 'fixture-work', 'shared', 'media');
  const startedRoot = path.join(tempRoot, 'fixture-work', 'started-media', 'media');
  try {
    write(writableRoot, 'Artist/Album/01.mp3', 'baseline');
    write(writableRoot, 'Artist/Album/.album-haven/cover_variants/a.jpg', 'variant');
    assert.deepEqual(restore.captureMediaTree({ writableMediaRoot: writableRoot, targetMediaRoot: startedRoot }), { files: 2 });
    assert.throws(
      () => restore.captureMediaTree({ writableMediaRoot: writableRoot, targetMediaRoot: startedRoot }),
      /already exists/,
    );
    assert.throws(
      () => restore.captureMediaTree({ writableMediaRoot: writableRoot, targetMediaRoot: path.join(writableRoot, 'x', 'media') }),
      /inside the writable media/,
    );
    write(writableRoot, 'Artist/Album/01.mp3', 'mutated');
    fs.rmSync(path.join(writableRoot, 'Artist', 'Album', '.album-haven'), { recursive: true });
    const result = restore.restoreMediaTree({ sourceMediaRoot: startedRoot, writableMediaRoot: writableRoot });
    assert.equal(result.restored, 2);
    assert.equal(fs.readFileSync(path.join(writableRoot, 'Artist', 'Album', '.album-haven', 'cover_variants', 'a.jpg'), 'utf8'), 'variant');
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('media restore keeps every restored file at its source size and modified time', () => {
  // The prepared playback caches key a file by size and modified time: a restore that moved either would
  // leave them stale (P9-CI-033).
  const restore = loadRestoreModule();
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-media-mtime-'));
  const sourceRoot = path.join(tempRoot, 'downloaded', 'media');
  const writableRoot = path.join(tempRoot, 'fixture-work', 'shared', 'media');
  try {
    write(sourceRoot, 'Artist/Album/01.mp3', 'baseline-one');
    write(sourceRoot, 'Artist/Album/02.mp3', 'baseline-two');
    fs.cpSync(sourceRoot, writableRoot, { recursive: true, preserveTimestamps: true });
    write(writableRoot, 'Artist/Album/01.mp3', 'mutated', new Date(Date.UTC(2025, 0, 1)));
    // The same bytes with a new modified time still count as changed.
    write(writableRoot, 'Artist/Album/02.mp3', 'baseline-two', new Date(Date.UTC(2025, 0, 1)));

    assert.deepEqual(
      restore.restoreMediaTree({ sourceMediaRoot: sourceRoot, writableMediaRoot: writableRoot }).changed,
      ['Artist/Album/01.mp3', 'Artist/Album/02.mp3'],
    );
    for (const file of ['Artist/Album/01.mp3', 'Artist/Album/02.mp3']) {
      assert.equal(modifiedNs(writableRoot, file), modifiedNs(sourceRoot, file), file);
      assert.equal(fs.statSync(path.join(writableRoot, ...file.split('/'))).size,
        fs.statSync(path.join(sourceRoot, ...file.split('/'))).size, file);
    }
    write(writableRoot, 'Artist/Album/02.mp3', 'baseline-two', new Date(Date.UTC(2025, 0, 1)));
    assert.throws(() => restore.verifyMediaTree(sourceRoot, writableRoot), /differs: Artist\/Album\/02\.mp3/);

    const startedRoot = path.join(tempRoot, 'fixture-work', 'started-media', 'media');
    restore.restoreMediaTree({ sourceMediaRoot: sourceRoot, writableMediaRoot: writableRoot });
    restore.captureMediaTree({ writableMediaRoot: writableRoot, targetMediaRoot: startedRoot });
    assert.equal(modifiedNs(startedRoot, 'Artist/Album/01.mp3'), modifiedNs(sourceRoot, 'Artist/Album/01.mp3'));
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test('media restore reads each writable file once and the source tree only while its inventory is new', () => {
  // A restore runs after every invocation over thousands of files (P9-CI-033): it hashes the writable tree
  // once, reuses the immutable source's stored hashes while a file keeps its size and modified time, and
  // checks again only what it repaired.
  const restore = loadRestoreModule();
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-media-reads-'));
  const sourceRoot = path.join(tempRoot, 'downloaded', 'media');
  const writableRoot = path.join(tempRoot, 'fixture-work', 'shared', 'media');
  const sourceInventory = path.join(tempRoot, 'fixture-work', 'media-inventory', 'ready.json');
  const files = Array.from({ length: 20 }, (_, index) => `Artist/Album ${index}/01.mp3`);
  const reads = { source: 0, writable: 0 };
  const readFileSync = fs.readFileSync;
  fs.readFileSync = function countedRead(file, ...rest) {
    const resolved = typeof file === 'string' ? path.resolve(file) : '';
    if (resolved.startsWith(sourceRoot + path.sep)) reads.source += 1;
    if (resolved.startsWith(writableRoot + path.sep)) reads.writable += 1;
    return readFileSync.call(this, file, ...rest);
  };
  const restoreOnce = () => {
    reads.source = 0;
    reads.writable = 0;
    return restore.restoreMediaTree({ sourceMediaRoot: sourceRoot, writableMediaRoot: writableRoot, sourceInventory });
  };
  try {
    for (const file of files) write(sourceRoot, file, `baseline ${file}`);
    fs.cpSync(sourceRoot, writableRoot, { recursive: true, preserveTimestamps: true });

    assert.equal(restoreOnce().unchanged, 20);
    assert.deepEqual(reads, { source: 20, writable: 20 });

    write(writableRoot, files[3], 'mutated');
    write(writableRoot, 'Artist/Album 3/generated.tmp', 'extra');
    assert.deepEqual(restoreOnce().changed, [files[3], 'Artist/Album 3/generated.tmp']);
    // The writable tree once (its 21 files, the extra included), the repaired file once more to check it;
    // the source not at all.
    assert.deepEqual(reads, { source: 0, writable: 22 });
    assert.equal(readFileSync(path.join(writableRoot, ...files[3].split('/')), 'utf8'), `baseline ${files[3]}`);
    assert.deepEqual(restore.verifyMediaTree(sourceRoot, writableRoot), { files: 20 });

    // A source file whose size or modified time moved is read again rather than trusted.
    write(sourceRoot, files[5], `changed ${files[5]}`, new Date(Date.UTC(2025, 0, 1)));
    assert.deepEqual(restoreOnce().changed, [files[5]]);
    assert.deepEqual(reads, { source: 1, writable: 21 });
    assert.equal(readFileSync(path.join(writableRoot, ...files[5].split('/')), 'utf8'), `changed ${files[5]}`);
  } finally {
    fs.readFileSync = readFileSync;
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});
