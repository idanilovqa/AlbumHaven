const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// Owner report 2026-12-05: Cover Look Up for an album whose first artbox holds an ordered selection of three
// covers and whose second artbox holds one image. Each artbox lists every image it can select; the first artbox
// numbers its saved covers 1-3 and dims the rest only once three are selected; the second artbox dims only the
// images the first artbox uses. An image a migration left in both artboxes is the owner's exception: each
// artbox shows it as its own selection, and neither dims it. Owner 2026-12-11: both artboxes are the one Cover Look
// Up with the same rules; only the artbox's store (whose saved covers it reads and writes) differs.
const runtimeRoot = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');

function loadRuntime() {
  const context = vm.createContext({
    document: { getElementById: () => null },
    window: {},
    state: { modalReleases: [], modalReleaseIndex: 0, coverLookup: { modal: {} } },
    console,
    URLSearchParams,
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'),
    buildCoverUrl: (value) => `/cover?ref=${encodeURIComponent(value)}`,
    ButtonComponent: { renderActionButton: () => '', setDisabled: (button, disabled) => { button.disabled = Boolean(disabled); } },
    setTimeout,
    clearTimeout,
  });
  for (const file of ['cover-lookup-modal-and-drawer.js', 'album-artbox.js', 'album-additional-artbox.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtimeRoot, file), 'utf8'), context, { filename: file });
  }
  return context;
}

// Cards carry only the opaque references the server published; these are synthetic.
const REF = {
  cover: 'ref-cover.jpg',
  backup: 'ref-cover-existing-1.jpg',
  booklet2: 'ref-Covers/Booklet-2.jpg',
  front: 'ref-Covers/Front.jpg',
  cd: 'ref-Covers/CD.jpg',
  booklet3: 'ref-Covers/Booklet-3.jpg',
};
const SAVED = [REF.cover, REF.backup, REF.booklet2];

function album(secondArtboxRef) {
  return {
    key: 'synthetic-artist::synthetic-album',
    album_id: 7,
    cover_ref: REF.cover,
    selected_covers_loaded: true,
    selected_covers_revision: 1,
    selected_covers: SAVED.map((ref, index) => ({ selection_id: `s${index + 1}`, kind: 'local', candidate_cover_ref: ref })),
    additional_artworks: [{ slot: 1, source_kind: 'local', cover_ref: secondArtboxRef }],
  };
}

function openLookup(context, sourceAlbum, artboxSlot) {
  context.state.modalReleases = [sourceAlbum];
  context.state.coverLookup.modal = {
    album: sourceAlbum,
    artboxSlot,
    selectedRemoteId: '',
    pendingLocalRef: '',
    pendingPastedImageId: '',
    activeLocalSelectionRef: '',
    localCovers: [],
    otherArt: [],
    possibleMatches: [],
    localInventoryLoaded: true,
  };
  // Opening seeds the artbox's saved covers through its store, as openCoverLookupModal does.
  context.coverLookupArtboxStore().seed(sourceAlbum);
}

// What a card shows: its number or check, its label, and whether it is dimmed or blocked.
function cardState(context, ref) {
  const html = context.buildCoverLookupCard({ candidate_cover_ref: ref, filename: ref.replace(/^ref-/, ''), is_squareish: true }, 'local');
  return {
    check: (html.match(/cover-lookup-art-check">([^<]*)</) || [])[1] || '',
    label: (html.match(/cover-lookup-art-action-label">([^<]*)</) || [])[1] || '',
    active: /class="cover-lookup-art-card is-active/.test(html),
    limited: /is-selection-limited/.test(html),
    blocked: /is-disabled/.test(html),
    selectable: /data-select-local-cover=/.test(html),
  };
}

const SELECTABLE = { check: '', label: 'Select', active: false, limited: false, blocked: false, selectable: true };
const LIMITED = { ...SELECTABLE, limited: true };
const numbered = (n) => ({ check: String(n), label: `Selected ${n}`, active: true, limited: false, blocked: false, selectable: true });
const IN_FIRST = { check: '', label: 'In the first artbox', active: false, limited: false, blocked: true, selectable: false };
const IN_SECOND = { check: '', label: 'In the second artbox', active: false, limited: false, blocked: true, selectable: false };
// One saved cover is checkmarked in either artbox (owner 2026-12-11: the same rules).
const OWN_SECOND = { check: '&#10003;', label: 'Selected', active: true, limited: false, blocked: false, selectable: true };

test('first artbox: the saved three covers are numbered 1-3 in order and only the rest are dimmed by the limit', () => {
  const context = loadRuntime();
  openLookup(context, album(REF.front), 0);
  assert.deepEqual(cardState(context, REF.cover), numbered(1));
  assert.deepEqual(cardState(context, REF.backup), numbered(2));
  assert.deepEqual(cardState(context, REF.booklet2), numbered(3));
  assert.deepEqual(cardState(context, REF.front), IN_SECOND, 'the second artbox keeps its own image');
  assert.deepEqual(cardState(context, REF.cd), LIMITED);
  assert.deepEqual(cardState(context, REF.booklet3), LIMITED);
});

test('first artbox: below three selected covers nothing is dimmed, and a third pick dims the rest again', () => {
  const context = loadRuntime();
  openLookup(context, album(REF.front), 0);
  assert.equal(context.applyCoverLookupSelectionIntent({ key: `local:${REF.backup}`, reference: { kind: 'local', candidate_cover_ref: REF.backup } }), true);
  assert.deepEqual(cardState(context, REF.cover), numbered(1));
  assert.deepEqual(cardState(context, REF.booklet2), numbered(2), 'the remaining covers renumber in order');
  for (const ref of [REF.backup, REF.cd, REF.booklet3]) assert.deepEqual(cardState(context, ref), SELECTABLE, ref);

  assert.equal(context.applyCoverLookupSelectionIntent({ key: `local:${REF.cd}`, reference: { kind: 'local', candidate_cover_ref: REF.cd } }), true);
  assert.deepEqual(cardState(context, REF.cd), numbered(3));
  for (const ref of [REF.backup, REF.booklet3]) assert.deepEqual(cardState(context, ref), LIMITED, ref);
});

test('second artbox: only the first artbox covers are dimmed; its own image is selected and the rest stay selectable', () => {
  const context = loadRuntime();
  openLookup(context, album(REF.front), 1);
  assert.deepEqual(cardState(context, REF.cover), IN_FIRST);
  assert.deepEqual(cardState(context, REF.backup), IN_FIRST);
  assert.deepEqual(cardState(context, REF.booklet2), IN_FIRST);
  assert.deepEqual(cardState(context, REF.front), OWN_SECOND);
  assert.deepEqual(cardState(context, REF.cd), SELECTABLE, 'the first artbox limit never applies here');
  assert.deepEqual(cardState(context, REF.booklet3), SELECTABLE);
});

test('an image stored in both artboxes is each artbox own selection with its own number, never dimmed', () => {
  const context = loadRuntime();
  openLookup(context, album(REF.backup), 0);
  assert.deepEqual(cardState(context, REF.cover), numbered(1));
  assert.deepEqual(cardState(context, REF.backup), numbered(2), 'the shared image keeps the first artbox number');
  assert.deepEqual(cardState(context, REF.booklet2), numbered(3));
  for (const ref of [REF.front, REF.cd, REF.booklet3]) assert.deepEqual(cardState(context, ref), LIMITED, ref);

  openLookup(context, album(REF.backup), 1);
  assert.deepEqual(cardState(context, REF.backup), OWN_SECOND, 'the second artbox shows it as its own selection');
  assert.deepEqual(cardState(context, REF.cover), IN_FIRST);
  assert.deepEqual(cardState(context, REF.booklet2), IN_FIRST);
  for (const ref of [REF.front, REF.cd, REF.booklet3]) assert.deepEqual(cardState(context, ref), SELECTABLE, ref);
});

test('second artbox: choosing another image leaves the first artbox selection and limit out of it', () => {
  const context = loadRuntime();
  openLookup(context, album(REF.backup), 1);
  context.selectLocalCoverFromLookup(REF.cd);
  assert.deepEqual(cardState(context, REF.cd), { ...OWN_SECOND });
  assert.deepEqual(cardState(context, REF.backup), SELECTABLE, 'its previous image is free to pick again');
  assert.deepEqual(cardState(context, REF.front), SELECTABLE);
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.orderedCoverSelections, (entry) => entry.key),
    [`local:${REF.cd}`],
    'the second artbox selection holds only its own choice',
  );
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.album.selected_covers, (slot) => slot.candidate_cover_ref),
    SAVED,
    'the album cover selection is untouched',
  );
});

test('selection sync in the second artbox never applies the first artbox numbers or limit', () => {
  const context = loadRuntime();
  openLookup(context, album(REF.backup), 1);
  const card = (ref, active) => {
    const classes = new Set(active ? ['is-active'] : []);
    const attributes = active ? { 'data-cover-lookup-local-active': '1' } : {};
    return {
      classes,
      attributes,
      getAttribute: (name) => (name === 'data-select-local-cover' || name === 'data-cover-selection-key' ? (name === 'data-select-local-cover' ? ref : `local:${ref}`) : null),
      hasAttribute: (name) => name in attributes,
      setAttribute: (name, value) => { attributes[name] = value; },
      removeAttribute: (name) => { delete attributes[name]; },
      classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)) },
      querySelector: () => null,
    };
  };
  const own = card(REF.backup, true);
  const free = card(REF.front, false);
  context.document = {
    getElementById: (id) => (id === 'cover-lookup-modal' ? {
      hidden: false,
      querySelectorAll: (selector) => (selector === '[data-cover-selection-key]' || selector === '[data-select-local-cover]' ? [own, free] : []),
    } : null),
    createElement: () => ({ className: '', innerHTML: '', remove() {} }),
  };
  context.syncCoverLookupSelectionUi();
  assert.equal(own.classes.has('is-active'), true);
  assert.equal(free.classes.has('is-selection-limited'), false);
  assert.equal(free.attributes['aria-disabled'], undefined);
});

// Owner report 2026-12-11 (Dragonland - Holy War, second artbox with one cover): a long press did not turn its cover
// into a single checkmark, and in numbered mode a click replaced the "1" instead of adding up to three covers.
test('second artbox: a long press numbers its checkmarked cover 1 and a second long press makes it the checkmark again', () => {
  const context = loadRuntime();
  openLookup(context, album(REF.front), 1);
  const front = { key: `local:${REF.front}`, reference: { kind: 'local', candidate_cover_ref: REF.front } };
  assert.deepEqual(cardState(context, REF.front), OWN_SECOND);
  assert.equal(context.applyCoverLookupSelectionIntent(front, { held: true }), true);
  assert.deepEqual(cardState(context, REF.front), numbered(1));
  assert.equal(context.applyCoverLookupSelectionIntent(front, { held: true }), true);
  assert.deepEqual(cardState(context, REF.front), OWN_SECOND, 'numbered mode ends with the pressed cover checkmarked');
});

test('second artbox in numbered mode: clicks add covers as 2 and 3, then the rest wait for the limit', () => {
  const context = loadRuntime();
  openLookup(context, album(REF.front), 1);
  context.applyCoverLookupSelectionIntent(
    { key: `local:${REF.front}`, reference: { kind: 'local', candidate_cover_ref: REF.front } }, { held: true },
  );
  context.selectLocalCoverFromLookup(REF.cd);
  context.selectLocalCoverFromLookup(REF.booklet3);
  assert.deepEqual(cardState(context, REF.front), numbered(1));
  assert.deepEqual(cardState(context, REF.cd), numbered(2));
  assert.deepEqual(cardState(context, REF.booklet3), numbered(3));
  assert.deepEqual(cardState(context, REF.cover), IN_FIRST, 'the first artbox covers stay dimmed');
  context.selectLocalCoverFromLookup(REF.cd);
  assert.deepEqual(cardState(context, REF.booklet3), numbered(2), 'unticking renumbers, as in the album cover');
});

test('second artbox: three saved covers open numbered 1-3 in their saved order', () => {
  const context = loadRuntime();
  const saved = {
    ...album(REF.front),
    additional_artworks: [REF.booklet3, REF.front, REF.cd].map((ref, index) => ({
      slot: 1, position: index + 1, source_kind: 'local', cover_ref: ref,
    })).reverse(),
  };
  openLookup(context, saved, 1);
  assert.deepEqual(cardState(context, REF.booklet3), numbered(1));
  assert.deepEqual(cardState(context, REF.front), numbered(2));
  assert.deepEqual(cardState(context, REF.cd), numbered(3));
  assert.equal(context.state.coverLookup.modal.savedCoverStackSize, 3);
});

// Owner 2026-12-11: "They cannot be different Cover Look Up components". Both artboxes run the same functions; the
// artbox identity only picks the store that reads and writes its saved covers, and both stores offer the same parts.
test('both artboxes share one Cover Look Up: the artbox identity only chooses the store', () => {
  const context = loadRuntime();
  context.state.coverLookup.modal = { artboxSlot: 0 };
  const first = context.coverLookupArtboxStore();
  context.state.coverLookup.modal = { artboxSlot: 1 };
  const second = context.coverLookupArtboxStore();
  assert.notEqual(first, second);
  assert.deepEqual(Object.keys(second).sort(), Object.keys(first).sort(), 'the same store parts for both artboxes');
  const passedThrough = new Set([
    'const slot = Number(state.coverLookup.modal.artboxSlot) || 0;',
    'state.coverLookup.modal.artboxSlot = Number(options.artboxSlot) || 0;',
    'state.coverLookup.modal.artboxSlot = 0;',
    'artboxSlot: 0,',
    'if (album) void openCoverLookupModal(album, { artboxSlot: ALBUM_ADDITIONAL_ARTBOX_SLOT });',
    'await openCoverLookupModal(album, { artboxSlot: ALBUM_ADDITIONAL_ARTBOX_SLOT });',
    'if (state.coverLookup?.modal?.artboxSlot === ALBUM_ADDITIONAL_ARTBOX_SLOT) startCoverLookupForAlbum(state.coverLookup.modal.album);',
  ]);
  for (const file of ['cover-lookup-modal-and-drawer.js', 'album-additional-artbox.js']) {
    const code = fs.readFileSync(path.join(runtimeRoot, file), 'utf8').split('\n')
      .map((line) => line.trim()).filter((line) => !line.startsWith('//'));
    const branches = code.filter((line) => /artboxSlot|artboxCleared|isSecondArtbox|saveAdditionalArtworkFromLookup/.test(line)
      && !passedThrough.has(line));
    assert.deepEqual(branches, [], `${file} branches on the artbox only through its store`);
  }
});
