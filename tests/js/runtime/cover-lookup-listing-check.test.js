// Q72 (owner): an open Cover Look Up shows a picture added to or removed from its album's folder by itself. It asks
// every 3 seconds whether the folder's listing changed, and reads the gallery again only when it did.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
const GALLERY = '/utilities/cover-lookup/gallery';
const CHECK = '/utilities/cover-lookup/gallery/listing-version';
const settled = async () => { for (let turn = 0; turn < 6; turn += 1) await new Promise(resolve => setImmediate(resolve)); };
const album = (name, tracks = 1) => ({
  name, key: `artist::${name}`, cover_ref: `${name}-cover`,
  tracks: Array.from({ length: tracks }, (_value, index) => ({ path: `${name}-track-${index}`, title: `Title ${index}` })),
});

function harness() {
  class Button { setAttribute() {} }
  const overlay = { hidden: true, querySelectorAll: () => [] };
  const listeners = {};
  const sent = [];
  let now = 0;
  let timers = [];
  const server = { version: 'v1', covers: ['front', 'other'], listed: true, answerCheck: null, galleryFails: false };
  const context = vm.createContext({
    setTimeout: (callback, delay) => { const timer = { callback, at: now + delay }; timers.push(timer); return timer; },
    clearTimeout: (timer) => { timers = timers.filter(item => item !== timer); },
    ButtonComponent: require(path.join(runtime, '../button-component.js')),
    state: { coverRefreshTokens: {}, coverLookup: { modal: { pastedImages: [] }, tasks: [], optimisticAlbumCovers: {} } },
    window: {}, HTMLButtonElement: Button, URL, URLSearchParams, console: { log() {}, error() {}, warn() {} },
    deepCloneJson: value => JSON.parse(JSON.stringify(value)), persistCoverLookupNotificationTasks() {},
    getAlbumPathSignature: value => value?.tracks?.map(track => track.path).join('::') || '',
    buildCoverUrl: value => value, showToast() {},
    document: {
      visibilityState: 'visible',
      addEventListener: (type, listener) => { (listeners[type] ||= []).push(listener); },
      body: { classList: { add() {}, remove() {} } },
      getElementById: id => (id === 'cover-lookup-modal' ? overlay : null),
    },
    fetch: (url, options) => {
      const body = JSON.parse(options.body);
      sent.push({ url, body, method: options.method });
      if (url === CHECK) {
        return server.answerCheck ? server.answerCheck() : Promise.resolve({ ok: true, json: async () => ({ version: server.version }) });
      }
      if (url === GALLERY) {
        if (server.galleryFails) return Promise.resolve({ ok: false, json: async () => ({ error: 'Library unavailable' }) });
        return Promise.resolve({ ok: true, json: async () => ({
          ok: true, local_inventory_complete: server.listed, local_inventory_available: server.listed,
          local_inventory_pending: !server.listed, local_listing_version: server.listed ? server.version : null,
          active_cover_ref: 'front', selected_source_cover_ref: 'front',
          ...(server.listed ? { other_art: [], local_covers: server.covers.map(name => (
            { candidate_cover_ref: name, is_active: name === 'front', is_squareish: true })) } : {}),
        }) });
      }
      return Promise.resolve({ ok: true, json: async () => ({ ok: true, items: [] }) });
    },
  });
  for (const file of ['modal-and-overlay-helpers.js', 'cover-lookup-modal-and-drawer.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context, { filename: path.join(runtime, file) });
  }
  let renders = 0;
  context.renderCoverLookupModal = () => { renders += 1; };
  for (const name of ['ensureCoverLookupPolling', 'stopCoverLookupPollingIfIdle', 'syncCoverLookupSelectionUi']) context[name] = () => {};
  context.loadCoverLookupTasks = context.markCoverLookupAutomaticImprovementSeen = async () => {};
  // Runs every timer that comes due, in order, letting each one's requests settle.
  const advance = async (ms) => {
    const end = now + ms;
    for (;;) {
      const due = timers.filter(timer => timer.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      now = due.at;
      timers = timers.filter(timer => timer !== due);
      due.callback();
      await settled();
    }
    now = end;
  };
  const count = url => sent.filter(request => request.url === url).length;
  const setVisible = async (visible) => {
    context.document.visibilityState = visible ? 'visible' : 'hidden';
    (listeners.visibilitychange || []).forEach(listener => listener());
    await settled();
  };
  const open = async (value) => { await context.openCoverLookupModal(value); await settled(); };
  return { context, server, sent, count, advance, setVisible, open, overlay, renders: () => renders,
    modal: context.state.coverLookup.modal, timers: () => timers.length };
}

test('an unchanged folder is asked about every 3 seconds and nothing else happens', async () => {
  const h = harness();
  await h.open(album('A'));
  const [reads, renders] = [h.count(GALLERY), h.renders()];
  await h.advance(2999);
  assert.equal(h.count(CHECK), 0);
  await h.advance(9001);
  assert.equal(h.count(CHECK), 4);
  assert.equal(h.count(GALLERY), reads, 'no gallery read');
  assert.equal(h.renders(), renders, 'no render');
  assert.deepEqual(h.sent.at(-1).body, { album: { tracks: [{ path: 'A-track-0' }] } }, 'the check names only the tracks');
});

test('a changed folder is read once, without a loading state, and an unsaved choice stays', async () => {
  const h = harness();
  await h.open(album('A'));
  const reads = h.count(GALLERY);
  h.modal.pendingLocalRef = 'other';
  h.server.version = 'v2';
  h.server.covers = ['front', 'other', 'added'];
  const loading = [];
  h.context.renderCoverLookupModal = () => loading.push(h.modal.loading);
  await h.advance(3000);
  assert.equal(h.count(GALLERY), reads + 1);
  const shown = () => Array.from(h.modal.localCovers, cover => cover.candidate_cover_ref).sort();
  assert.deepEqual(shown(), ['added', 'front', 'other']);
  assert.deepEqual(Array.from(h.modal.localCovers).filter(cover => cover.is_active).map(cover => cover.candidate_cover_ref),
    ['front'], 'the saved cover stays marked');
  assert.equal(h.modal.pendingLocalRef, 'other', 'the unsaved choice stays highlighted');
  assert.ok(loading.length && loading.every(value => value === false), 'no loading flash');

  h.server.version = 'v3';
  h.server.covers = ['front', 'other'];
  await h.advance(3000);
  assert.deepEqual(shown(), ['front', 'other'], 'a removed picture leaves');
  await h.advance(30000);
  assert.equal(h.count(GALLERY), reads + 2, 'one read per change');
});

test('closed, hidden or saving sends nothing; coming back to the page checks at once', async () => {
  const h = harness();
  await h.open(album('A'));
  await h.setVisible(false);
  await h.advance(60000);
  assert.equal(h.count(CHECK), 0, 'hidden');
  assert.equal(h.timers(), 0, 'nothing even waits');
  await h.setVisible(true);
  assert.equal(h.count(CHECK), 1, 'one check on return, without waiting');
  await h.advance(3000);
  assert.equal(h.count(CHECK), 2, 'then every 3 seconds again');

  h.modal.saving = true;
  h.server.version = 'v2';
  const reads = h.count(GALLERY);
  await h.advance(9000);
  await h.setVisible(true);
  assert.equal(h.count(CHECK), 2, 'saving');
  assert.equal(h.count(GALLERY), reads);
  h.modal.saving = false;
  let answer;
  h.server.answerCheck = () => new Promise((resolve) => { answer = resolve; });
  await h.advance(3000);
  h.modal.saving = true;
  answer({ ok: true, json: async () => ({ version: 'v2' }) });
  await settled();
  assert.equal(h.count(GALLERY), reads, 'a save that started during the check');
  h.modal.saving = false;
  h.server.answerCheck = null;
  await h.advance(3000);
  assert.equal(h.count(CHECK), 4);
  assert.equal(h.count(GALLERY), reads + 1);

  h.context.closeCoverLookupModal();
  await h.advance(60000);
  await h.setVisible(false);
  await h.setVisible(true);
  assert.equal(h.count(CHECK), 4, 'closed');
  assert.equal(h.timers(), 0);
});

test('a slow or failing check never piles up and the next one starts only after it ended', async () => {
  const h = harness();
  await h.open(album('A'));
  let answer;
  h.server.answerCheck = () => new Promise((resolve, reject) => { answer = { resolve, reject }; });
  await h.advance(3000);
  assert.equal(h.count(CHECK), 1);
  await h.advance(60000);
  await h.setVisible(false);
  await h.setVisible(true);
  assert.equal(h.count(CHECK), 1, 'one at a time, the return to the page included');
  answer.reject(new Error('offline'));
  await settled();
  await h.advance(2999);
  assert.equal(h.count(CHECK), 1);
  h.server.answerCheck = () => Promise.resolve({ ok: false, json: async () => ({ error: 'busy' }) });
  await h.advance(1);
  assert.equal(h.count(CHECK), 2, 'a failed check is followed by the next one');
  h.server.answerCheck = null;
  h.server.version = 'v2';
  const reads = h.count(GALLERY);
  await h.advance(3000);
  assert.equal(h.count(GALLERY), reads + 1);
});

test('an answer for the album shown before never reads the one shown now', async () => {
  const h = harness();
  await h.open(album('A'));
  let answer;
  h.server.answerCheck = () => new Promise((resolve) => { answer = resolve; });
  await h.advance(3000);
  h.context.closeCoverLookupModal();
  h.server.answerCheck = null;
  await h.open(album('B'));
  const reads = h.count(GALLERY);
  answer({ ok: true, json: async () => ({ version: 'v9' }) });
  await settled();
  assert.equal(h.count(GALLERY), reads);
  await h.advance(3000);
  assert.deepEqual(h.sent.at(-1).body, { album: { tracks: [{ path: 'B-track-0' }] } });
});

test('a folder not listed yet gets its pictures from the one-second read, then the check takes over', async () => {
  const h = harness();
  h.server.listed = false;
  await h.open(album('A'));
  await h.advance(2000);
  assert.equal(h.count(GALLERY), 3);
  assert.equal(h.count(CHECK), 0);
  h.server.listed = true;
  await h.advance(1000);
  assert.equal(h.modal.localCovers.length, 2, 'its first listing shows without any announcement');
  const reads = h.count(GALLERY);
  await h.advance(6000);
  assert.equal(h.count(GALLERY), reads);
  assert.equal(h.count(CHECK), 2);
});

test('a version the gallery never reaches is read for once, and a failed read is tried again', async () => {
  const h = harness();
  await h.open(album('A'));
  const reads = h.count(GALLERY);
  h.server.galleryFails = true;
  h.server.version = 'v2';
  await h.advance(3000);
  assert.equal(h.count(GALLERY), reads + 1);
  h.server.galleryFails = false;
  await h.advance(3000);
  assert.equal(h.count(GALLERY), reads + 2, 'the change is not lost with the failed read');

  h.server.answerCheck = () => Promise.resolve({ ok: true, json: async () => ({ version: 'elsewhere' }) });
  await h.advance(30000);
  assert.equal(h.count(GALLERY), reads + 3);
  h.server.answerCheck = () => Promise.resolve({ ok: true, json: async () => ({ version: null }) });
  await h.advance(9000);
  assert.equal(h.count(GALLERY), reads + 3, 'no known listing: nothing to read');
});

const openBeside = async (notifications) => {
  const h = harness();
  h.context.state.coverLookup.tasks = Array.from({ length: notifications }, (_value, index) => ({
    id: `task-${index}`, status: 'completed', album_payload: album(`Other ${index}`),
  }));
  await h.open(album('A'));
  return h;
};
const nextCheck = async (h) => {
  const [sent, renders] = [h.sent.length, h.renders()];
  await h.advance(3000);
  return { requests: h.sent.slice(sent), metrics: { renderCommits: h.renders() - renders } };
};

test("bounded interaction: an open lookup's folder check sends one small request beside any number of notifications", async () => {
  const { measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:runtime/cover-lookup-modal-and-drawer.js#checkCoverLookupListing', {
    setup: openBeside, act: nextCheck,
  });
});

test('bounded interaction: a changed folder costs its open lookup one check, one gallery read and one render', async () => {
  const { measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:runtime/cover-lookup-modal-and-drawer.js#scheduleCoverLookupListingCheck', {
    setup: openBeside,
    act: async (h, pass) => {
      h.server.version = `changed-${pass}`;
      return nextCheck(h);
    },
  });
});
