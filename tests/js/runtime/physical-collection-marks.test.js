const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'physical-collection-marks.js'), 'utf8');

// Loads the module with a fake timer, fetch and document. `answer(albums)` gives each request's response.
function loadMarks(answer) {
  const timers = [];
  const requests = [];
  const context = {
    document: { querySelectorAll: () => [] },
    setTimeout: (callback) => { timers.push(callback); return timers.length; },
    fetch: async (url, options) => {
      const albums = JSON.parse(options.body).albums;
      requests.push({ url, albums });
      return answer(albums);
    },
  };
  vm.runInNewContext(`${source}\nthis.api = { physicalAlbumIsOwned, physicalCollectionBadgeHtml, refreshPhysicalAlbumMarks, physicalMarks };`, context);
  const runTimers = async () => { while (timers.length) await timers.shift()(); };
  return { ...context.api, requests, runTimers, timers };
}

const ok = (owned) => ({ ok: true, status: 200, json: async () => ({ owned_album_keys: owned }) });

test('albums drawn together are asked about in one request, and the answer is kept', async () => {
  const marks = loadMarks(() => ok(['a']));
  assert.equal(marks.physicalCollectionBadgeHtml({ albumKey: 'a', artist: 'Sample Band', title: 'First' }), '');
  assert.equal(marks.physicalAlbumIsOwned('b', 'Sample Band', 'Second'), false);
  assert.equal(marks.physicalAlbumIsOwned('a', 'Sample Band', 'First'), false);
  assert.equal(marks.timers.length, 1);
  await marks.runTimers();
  assert.equal(marks.requests.length, 1);
  assert.equal(marks.requests[0].url, '/api/physical-collection/owned-albums');
  assert.deepEqual(JSON.parse(JSON.stringify(marks.requests[0].albums)), [
    { key: 'a', artist: 'Sample Band', title: 'First' }, { key: 'b', artist: 'Sample Band', title: 'Second' },
  ]);
  assert.match(marks.physicalCollectionBadgeHtml({ albumKey: 'a', artist: 'Sample Band', title: 'First' }), /class="physical-badge"/);
  assert.equal(marks.physicalCollectionBadgeHtml({ albumKey: 'b', artist: 'Sample Band', title: 'Second' }), '');
  assert.equal(marks.timers.length, 0, 'a known album is not asked about again');
});

test('a request carries at most 100 albums; the rest follow in the next one', async () => {
  const marks = loadMarks(() => ok([]));
  for (let index = 0; index < 130; index += 1) marks.physicalAlbumIsOwned(`k${index}`, 'Sample Band', `Title ${index}`);
  await marks.runTimers();
  assert.deepEqual(marks.requests.map((request) => request.albums.length), [100, 30]);
});

test('an album with no key or title is never asked about', async () => {
  const marks = loadMarks(() => ok([]));
  assert.equal(marks.physicalAlbumIsOwned('', 'Sample Band', 'First'), false);
  assert.equal(marks.physicalAlbumIsOwned('a', 'Sample Band', ''), false);
  assert.equal(marks.timers.length, 0);
});

test('a signed-out or older server stops the questions', async () => {
  const marks = loadMarks(() => ({ ok: false, status: 401 }));
  marks.physicalAlbumIsOwned('a', 'Sample Band', 'First');
  await marks.runTimers();
  marks.physicalAlbumIsOwned('b', 'Sample Band', 'Second');
  assert.equal(marks.timers.length, 0);
  assert.equal(marks.requests.length, 1);
});

test('a failed request leaves the album unknown, to be asked about when next drawn', async () => {
  let fail = true;
  const marks = loadMarks(() => (fail ? { ok: false, status: 503 } : ok(['a'])));
  marks.physicalAlbumIsOwned('a', 'Sample Band', 'First');
  await marks.runTimers();
  fail = false;
  assert.equal(marks.physicalAlbumIsOwned('a', 'Sample Band', 'First'), false);
  await marks.runTimers();
  assert.equal(marks.physicalAlbumIsOwned('a', 'Sample Band', 'First'), true);
  assert.equal(marks.requests.length, 2);
});
