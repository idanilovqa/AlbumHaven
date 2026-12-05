const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const {
  assertNoStructuredStoreFiles,
  findStructuredStoreFiles,
} = require('../../scripts/playwright-data-dir-check.cjs');

function withTempDataDir(run) {
  const owner = fs.mkdtempSync(path.join(os.tmpdir(), 'playwright-data-dir-check-'));
  try {
    const dataDir = path.join(owner, 'app-data');
    fs.mkdirSync(dataDir);
    run(dataDir, owner);
  } finally {
    fs.rmSync(owner, { recursive: true, force: true });
  }
}

test('a planted JSON file and SQLite store fail the check, and the failure names both', () => {
  withTempDataDir((dataDir) => {
    fs.writeFileSync(path.join(dataDir, 'x.json'), '{}');
    fs.mkdirSync(path.join(dataDir, 'nested'));
    fs.writeFileSync(path.join(dataDir, 'nested', 'y.sqlite'), '');

    assert.throws(
      () => assertNoStructuredStoreFiles(dataDir),
      (error) => error.message.includes('x.json')
        && error.message.includes(path.join('nested', 'y.sqlite')),
    );
  });
});

test('every structured store extension is found, in any case', () => {
  withTempDataDir((dataDir) => {
    for (const name of ['a.json', 'b.DB', 'c.sqlite', 'd.pickle', 'e.Csv']) {
      fs.writeFileSync(path.join(dataDir, name), '');
    }
    assert.deepEqual(
      findStructuredStoreFiles(dataDir),
      ['a.json', 'b.DB', 'c.sqlite', 'd.pickle', 'e.Csv'],
    );
  });
});

test('media, logs and certificate files pass the check', () => {
  withTempDataDir((dataDir) => {
    fs.mkdirSync(path.join(dataDir, 'display-cover-cache'));
    fs.writeFileSync(path.join(dataDir, 'display-cover-cache', 'cover.jpg'), '');
    fs.mkdirSync(path.join(dataDir, 'loops'));
    fs.writeFileSync(path.join(dataDir, 'loops', 'loop.mp3'), '');
    fs.writeFileSync(path.join(dataDir, 'app.log'), '');
    fs.mkdirSync(path.join(dataDir, 'tls'));
    fs.writeFileSync(path.join(dataDir, 'tls', 'cert.pem'), '');
    fs.mkdirSync(path.join(dataDir, 'folder.json'));

    assert.doesNotThrow(() => assertNoStructuredStoreFiles(dataDir));
    assert.deepEqual(findStructuredStoreFiles(dataDir), []);
  });
});

test('the listing stays inside the data folder', () => {
  withTempDataDir((dataDir, owner) => {
    fs.writeFileSync(path.join(owner, 'harness.json'), '{}');
    const outside = path.join(owner, 'outside');
    fs.mkdirSync(outside);
    fs.writeFileSync(path.join(outside, 'outside.json'), '{}');
    fs.symlinkSync(outside, path.join(dataDir, 'linked'), 'junction');

    assert.deepEqual(findStructuredStoreFiles(dataDir), []);
  });
});

test('a data folder the app never created holds nothing', () => {
  withTempDataDir((dataDir) => {
    assert.deepEqual(findStructuredStoreFiles(path.join(dataDir, 'missing')), []);
  });
});
