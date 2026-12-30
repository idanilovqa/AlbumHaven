const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// The background check's word on a found cover stands on its card in Cover Look Up; choosing stays the user's.
const runtimeRoot = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');

function loadRuntime() {
  const context = vm.createContext({
    document: { getElementById: () => null },
    window: {},
    state: { modalReleases: [], modalReleaseIndex: 0, coverLookup: { modal: {} } },
    console,
    URLSearchParams,
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'),
    buildCoverUrl: (value) => value,
    buildRemoteCoverLookupDisplayUrl: (_item, url) => url,
    buildCoverSourceBadgeHtml: () => '',
    getRemoteCoverSourceLabel: (_source, label) => label || '',
    ButtonComponent: { renderActionButton: () => '' },
    setTimeout,
    clearTimeout,
  });
  for (const file of ['alert-components.js', 'cover-lookup-modal-and-drawer.js', 'album-artbox.js', 'album-additional-artbox.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtimeRoot, file), 'utf8'), context, { filename: file });
  }
  return context;
}

const cover = (check) => ({
  id: 'found-1', source: 'deezer', url: 'https://images.example/1.jpg', width: 1400, height: 1400, art_kind: 'cover', check,
});

for (const [verdict, label, variant] of [
  ['right', 'Checked', 'info'], ['wrong', 'Wrong cover', 'warning'], ['not_sure', 'Not sure', 'neutral'],
]) {
  test(`a found cover shows "${label}" and the whole reason, and can still be chosen`, () => {
    const context = loadRuntime();
    const reason = 'No text on it <b>, and nothing to compare it with. '.repeat(6).trim();
    const [kept] = context.sanitizeCoverLookupPossibleMatches([cover({ verdict, reason })]);

    const markup = context.buildCoverLookupCard(kept, 'remote');

    assert.ok(markup.includes(`ui-status-badge--${variant}`) && markup.includes(`>${label}</span>`));
    assert.ok(markup.includes(`>${context.escapeHtml(reason)}</span>`) && !markup.includes('<b>'));
    assert.match(markup, /data-select-remote-cover="found-1"/);
    assert.doesNotMatch(markup, /is-disabled/);
  });
}

test('a cover that was not checked, or a local one, shows nothing about a check', () => {
  const context = loadRuntime();
  for (const check of [undefined, null, { verdict: 'right', reason: '' }, { verdict: 'other', reason: 'x' }]) {
    assert.doesNotMatch(context.buildCoverLookupCard(cover(check), 'remote'), /cover-lookup-art-check-result/);
  }
  assert.doesNotMatch(context.buildCoverLookupCard(
    { candidate_cover_ref: 'cover.jpg', check: { verdict: 'right', reason: 'x' } }, 'local'), /cover-lookup-art-check-result/);
});

// --- The album's own state ---

test('the cover of another recording is told with both release pages as the shared MusicBrainz link, and a page elsewhere is no link', () => {
  const context = loadRuntime();
  // The real component: it owns the link's markup and its service badge, and refuses an address that is no page of the service.
  const buttons = require(path.join(runtimeRoot, '..', 'button-component.js'));
  context.ButtonComponent.renderExternalServiceLink = buttons.renderExternalServiceLink;
  const page = 'https://musicbrainz.org/release-group/00000000-0000-4000-8000-0000000000';
  const check = { state: 'not_sure', reason: 'This is the cover of “Amber Cedar” (1975), another recording.',
    other_recording: { title: 'Amber Cedar', year: 1975, url: `${page}b2`, own_url: `${page}b1` } };
  const markup = context.buildCoverCheckBlockHtml(check);
  assert.ok(markup.includes('Cover of another recording') && markup.includes(check.reason));
  assert.ok(markup.includes(`href="${page}b1"`) && markup.includes(`href="${page}b2"`));
  assert.equal((markup.match(/class="ui-external-link ui-external-link--musicbrainz"/g) || []).length, 2);
  assert.equal((markup.match(/<span class="ui-external-link__icon" aria-hidden="true"><\/span>/g) || []).length, 2);
  assert.ok(markup.includes('aria-label="Open this album on MusicBrainz"') && markup.includes('aria-label="Open the other recording on MusicBrainz"'));
  assert.ok(markup.indexOf('This album on MusicBrainz') < markup.indexOf('The other recording on MusicBrainz'));
  assert.doesNotMatch(markup, /ui-text-link/);
  for (const url of ['javascript:alert(1)', 'https://musicbrainz.org.example/release-group/x', `${page}b2/edit`]) {
    assert.doesNotMatch(context.buildCoverCheckBlockHtml({ ...check, other_recording: { url } }), /href=/);
  }
});

test('a cover put in for another one is told as replaced, with an Undo that says what it does', () => {
  const context = loadRuntime();
  context.ButtonComponent.renderButton = ({ label, attributes }) => `<button ${Object.entries(attributes).map(([name, value]) => `${name}="${value}"`).join(' ')}>${label}</button>`;
  const reason = "Replaced with this album's own cover from its folder.";
  const markup = context.buildCoverCheckBlockHtml({ state: 'confirmed', reason, put_in: true, candidate_cover_ref: 'old-cover' });
  assert.ok(markup.includes('Cover replaced') && markup.includes(context.escapeHtml(reason)) && !markup.includes('Cover checked'));
  assert.ok(markup.includes('<button data-undo-added-covers="1" title="Brings the old cover back and keeps it as your choice.">Undo</button>'));
  // Undone within a week: after that the notice tells what was done, and offers no Undo.
  const late = context.buildCoverCheckBlockHtml({ state: 'confirmed', reason, put_in: true, candidate_cover_ref: 'old-cover', can_undo: false, undo_until: '2026-01-08T00:00:00+00:00' });
  assert.ok(late.includes('Cover replaced') && late.includes(context.escapeHtml(reason)) && !late.includes('data-undo-added-covers'));
  const still = context.buildCoverCheckBlockHtml({ state: 'confirmed', reason, put_in: true, candidate_cover_ref: 'old-cover', can_undo: true, undo_until: '2026-01-08T00:00:00+00:00' });
  assert.ok(still.includes('data-undo-added-covers'));
  // A first cover the app put in replaced nothing: its Undo leaves the album without one.
  const first = context.buildCoverCheckBlockHtml({ state: 'confirmed', reason: 'It is the cover of this release.', put_in: true });
  assert.ok(first.includes('Cover checked') && first.includes('<button data-undo-added-covers="1">Undo</button>') && !first.includes('Cover replaced'));
  // One that was only found right says so, and one proven another recording's is no "not sure".
  assert.ok(context.buildCoverCheckBlockHtml({ state: 'confirmed', reason: 'It says so.', put_in: false, candidate_cover_ref: null }).includes('Cover checked'));
  context.ButtonComponent.renderExternalServiceLink = () => '';
  const anothers = context.buildCoverCheckBlockHtml({ state: 'not_sure', reason: 'x', other_recording: { url: '', own_url: '' } });
  assert.ok(anothers.includes('Cover of another recording') && !anothers.includes('Not sure about the cover'));
});

test('every notice of the cover check is the same compact alert, with every word of its reason', () => {
  const context = loadRuntime();
  context.ButtonComponent.renderButton = () => '<button>Undo</button>';
  context.ButtonComponent.renderExternalServiceLink = () => '';
  const processor = fs.readFileSync(path.join(runtimeRoot, '..', '..', '..', 'services', 'cover_judgment_processor.py'), 'utf8');
  const putIn = vm.runInContext('COVER_CHECK_PUT_IN_REASON', context);
  assert.ok(processor.includes(`= ${JSON.stringify(putIn)}`));
  const written = 'It names another artist, and the photograph is that of a later edition. '.repeat(8).trim();
  const compact = /^<section class="on-page-alert on-page-alert--info(?: on-page-alert--inline-actions)? on-page-alert--compact on-page-alert--wrapped"/;
  for (const [check, shown] of [
    [{ state: 'confirmed', reason: putIn, put_in: true }],
    [{ state: 'confirmed', reason: written, put_in: true, candidate_cover_ref: 'old' }],
    [{ state: 'confirmed', reason: written }],
    [{ state: 'not_found', checked_at: '2026-12-20T12:00:00+00:00' }, { candidates: 2 }],
    [{ state: 'not_found', checked_at: '2026-12-20T12:00:00+00:00' }],
    [{ looks_wrong: written }],
    [{ state: 'not_sure', reason: written, other_recording: {} }],
    [{ state: 'not_sure', reason: written }],
    [{ state: 'not_checked', reason: written }],
    [{ state: 'waiting', asked: true }],
  ]) {
    const notice = context.buildCoverCheckBlockHtml(check, shown);
    assert.match(notice, compact, JSON.stringify(check));
    if (check.looks_wrong || check.reason) assert.ok(notice.includes(check.looks_wrong || check.reason), JSON.stringify(check));
    // Undo stands in the alert's own action place, beside the text.
    assert.equal(notice.includes('<button>Undo</button>'), notice.includes('on-page-alert--inline-actions'));
  }
  const added = context.buildAddedCoversBlockHtml({ added_covers: 2, kept_selection_id: 'kept' });
  assert.match(added, compact);
  assert.match(added, /on-page-alert--inline-actions[\s\S]*<button>Undo<\/button>/);
});

test('no cover is said to be missing while a found one is listed in the window', () => {
  const context = loadRuntime();
  for (const state of ['not_found', 'released_without_cover']) {
    const check = { state, checked_at: '2026-12-20T12:00:00+00:00', page_url: 'https://www.blog.example/a' };
    const listed = context.buildCoverCheckBlockHtml(check, { candidates: 1 });
    assert.ok(listed.includes('Cover found, not yet used') && listed.includes('A possible cover is listed below.'));
    assert.doesNotMatch(listed, /Found no cover|Searched on|<a /);
    for (const shown of [undefined, {}, { candidates: 0 }]) {
      assert.match(context.buildCoverCheckBlockHtml(check, shown), /Found no cover for the album/);
    }
  }
});

test('a tile gives its name, its source and what the check said to the hover label, which shows what is cut off', () => {
  const context = loadRuntime();
  const reason = 'It is the cover of this release, as its own page shows it. '.repeat(4).trim();
  const markup = context.buildCoverLookupCard({ ...cover({ verdict: 'right', reason }), source: 'web', source_label: 'records.example' }, 'remote');
  assert.match(markup, /<span class="cover-lookup-art-name" data-hover-label>/);
  // A source that is no known service is named by its site, in full.
  assert.ok(markup.includes('<span class="cover-lookup-art-source" data-hover-label>records.example</span>'));
  assert.ok(markup.includes(`<span class="cover-lookup-art-check-reason" data-hover-label>${context.escapeHtml(reason)}</span>`));
  assert.doesNotMatch(markup, /cover-lookup-art-check-reason" title=/);
});

const found = { state: 'not_found', reason: 'Two shops were read.', places: ['Discogs', 'the web'], checked_at: '2026-12-20T12:00:00+00:00' };

test('a search without a cover says so with its date, whichever of the two results is stored', () => {
  const context = loadRuntime();
  const without = { ...found, state: 'released_without_cover', page_url: 'https://www.blog.example/a"b' };
  for (const check of [found, without]) {
    const markup = context.buildCoverCheckBlockHtml(check);
    assert.match(markup, /on-page-alert--info/);
    assert.match(markup, /Found no cover for the album/);
    assert.match(markup, /Searched on .*2026/);
    assert.doesNotMatch(markup, /Two shops|without a cover|exists/);
  }
  assert.doesNotMatch(context.buildCoverCheckBlockHtml(found), /<a /);
  assert.match(context.buildCoverCheckBlockHtml({ state: 'not_checked', reason: 'No folder of its own.' }), /Cover not checked[\s\S]*No folder of its own\./);
  assert.equal(context.buildCoverCheckBlockHtml({ state: 'not_checked' }), '');
  assert.match(context.buildCoverCheckBlockHtml(without),
    /href="https:\/\/www\.blog\.example\/a&quot;b" target="_blank" rel="noopener noreferrer">Source: blog\.example<\/a>/);
  assert.doesNotMatch(context.buildCoverCheckBlockHtml({ ...without, page_url: 'javascript:alert(1)' }), /<a /);
});

test('nothing is said about a cover that was not checked, was chosen, or only waits in the background', () => {
  const context = loadRuntime();
  for (const check of [null, undefined, { state: 'not_checked' }, { state: 'chosen' }, { state: 'waiting' }]) {
    assert.equal(context.buildCoverCheckBlockHtml(check), '');
  }
  assert.match(context.buildCoverCheckBlockHtml({ state: 'waiting', asked: true, can_check: true }), /Cover check waiting.*next in line/s);
  assert.match(context.buildCoverCheckBlockHtml({ state: 'waiting', asked: true, can_check: false }), /once cover checks are on again/);
});

function askingRuntime(response) {
  const context = loadRuntime();
  const sent = [];
  context.fetch = async (url, options) => { sent.push([url, JSON.parse(options.body)]); return response; };
  context.renderCoverLookupModal = () => {};
  const album = { album_id: 3, name: 'Amber Cedar' };
  context.state.coverLookup.modal = { album, coverCheck: { state: 'not_checked', can_check: true } };
  return { context, sent, modal: context.state.coverLookup.modal };
}

test('Check cover asks once for this album and then waits', async () => {
  const { context, sent, modal } = askingRuntime({ ok: true, json: async () => ({ ok: true }) });
  await Promise.all([context.requestCoverLookupCheck(), context.requestCoverLookupCheck()]);
  await context.requestCoverLookupCheck();
  assert.deepEqual(sent, [['/utilities/cover-lookup/check', { album: { album_id: 3, name: 'Amber Cedar' } }]]);
  assert.equal(modal.coverCheck.asked, true);
});

test('a refused check gives the button back with its reason, and a cover that cannot be checked is never asked about', async () => {
  const { context, sent, modal } = askingRuntime({ ok: false, json: async () => ({ ok: false, error: 'Cover checks are off.' }) });
  await context.requestCoverLookupCheck();
  assert.equal(modal.coverCheck.state, 'not_checked');
  assert.deepEqual([modal.statusText, modal.statusTone], ['Cover checks are off.', 'error']);
  modal.coverCheck = { state: 'chosen', can_check: false };
  await context.requestCoverLookupCheck();
  assert.equal(sent.length, 1);
});

// --- Covers of other editions that the app added ---

const added = { state: 'confirmed', added_covers: 2, kept_selection_id: 'own' };

test('added covers are told with an Undo, and nothing is told without them', () => {
  const context = loadRuntime();
  context.ButtonComponent.renderButton = ({ label, attributes }) => `<button ${Object.keys(attributes)[0]}>${label}</button>`;
  assert.match(context.buildAddedCoversBlockHtml(added), /2 covers of other editions were added\.[\s\S]*data-undo-added-covers>Undo</);
  assert.match(context.buildAddedCoversBlockHtml({ ...added, added_covers: 1 }), /A cover of another edition was added\./);
  for (const check of [null, { state: 'confirmed', added_covers: null }, { ...added, kept_selection_id: null }]) {
    assert.equal(context.buildAddedCoversBlockHtml(check), '');
  }
});

test('a cover the app put in is told with its reason and one Undo, and any other without', () => {
  const context = loadRuntime();
  context.ButtonComponent.renderButton = ({ label, attributes }) => `<button ${Object.keys(attributes)[0]}>${label}</button>`;
  const reason = 'It is the cover Cover Art Archive has for this release.';
  const undo = /data-undo-added-covers>Undo</;
  assert.match(context.buildCoverCheckBlockHtml({ state: 'confirmed', reason, put_in: true }), undo);
  for (const check of [{ put_in: false }, { ...added, put_in: true }]) {
    const markup = context.buildCoverCheckBlockHtml({ state: 'confirmed', reason, ...check });
    assert.ok(markup.includes(reason));
    assert.doesNotMatch(markup, undo);
  }
});

test('a cover put in by itself for an album that had none is told as found, in the compact notice', () => {
  const context = loadRuntime();
  context.ButtonComponent.renderButton = ({ label, attributes }) => `<button ${Object.keys(attributes)[0]}>${label}</button>`;
  const found = { state: 'confirmed', reason: "Put in this album's own cover.", put_in: true };
  const markup = context.buildCoverCheckBlockHtml(found);
  assert.match(markup, /Cover found/);
  assert.match(markup, /on-page-alert--compact/);
  assert.ok(markup.includes("Put in this album's own cover."));
  assert.doesNotMatch(markup, /Cover checked|Found no cover/);
  // A larger copy of it that took its place later: replaced, with the old one for Undo.
  const larger = context.buildCoverCheckBlockHtml({ ...found, reason: "Replaced with a larger copy of this album's cover.", candidate_cover_ref: 'ref' });
  assert.match(larger, /Cover replaced/);
  assert.match(larger, /on-page-alert--compact/);
  // Any other reason of a cover the app put in keeps its title.
  const other = context.buildCoverCheckBlockHtml({ ...found, reason: 'It names the album.' });
  assert.match(other, /Cover checked/);
});

test('Undo saves the album\'s own cover alone, and a failed save shows all of them again', async () => {
  const context = loadRuntime();
  const slots = ['new', 'own', 'other'].map((id) => ({ selection_id: id, kind: 'local' }));
  const before = slots.map((slot) => context.orderedCoverSelectionEntry(slot));
  const { modal } = context.state.coverLookup;
  Object.assign(modal, { album: { selected_covers: slots }, coverCheck: { ...added }, orderedCoverSelections: before, orderedCoverMutationId: 'old' });
  let ids = 0;
  let changing = false;
  context.crypto = { randomUUID: () => `undo-${ids += 1}` };
  context.isCoverLookupMutationBlockingControls = () => changing;
  const saved = [];
  let works = true;
  context.renderCoverLookupModal = () => {};
  context.saveOrderedCoverSelection = async () => {
    saved.push([modal.orderedCoverSelections.map((entry) => entry.reference.selection_id), modal.orderedCoverMutationId]);
    return works;
  };
  await context.undoAddedCovers();
  assert.deepEqual(JSON.parse(JSON.stringify(saved)), [[['own'], 'undo-1']]);

  works = false;
  modal.orderedCoverSelections = before;
  await context.undoAddedCovers();
  assert.equal(modal.orderedCoverSelections, before);

  assert.equal(modal.orderedCoverMutationId, '');

  // Tried again it is the same change, also when a deleted picture brought the album without its covers.
  modal.album = {};
  await context.undoAddedCovers();
  assert.deepEqual(JSON.parse(JSON.stringify(saved[2])), [['own'], 'undo-1']);

  changing = true;
  await context.undoAddedCovers();
  changing = false;
  modal.saving = true;
  await context.undoAddedCovers();
  assert.equal(saved.length, 3);
});

test('Undo of the cover the app put in sends the choice of no cover, and a failed save shows the cover again', async () => {
  const context = loadRuntime();
  const { modal } = context.state.coverLookup;
  // One cover the app put in is saved as no selection.
  Object.assign(modal, {
    album: { album_id: 7, selected_covers: [] }, coverCheck: { state: 'confirmed', put_in: true },
    orderedCoverSelections: [], orderedCoverBaseline: '[]', orderedSelectionLoaded: true, orderedCoversRevision: 0, savedCoverStackSize: 0,
  });
  context.crypto = { randomUUID: () => 'undo-1' };
  context.isCoverLookupMutationBlockingControls = () => false;
  context.syncCoverLookupSaveButton = () => {};
  let drawn = 0;
  context.renderCoverLookupModal = () => { drawn += 1; };
  context.console = { ...console, error: () => {} };
  const sent = [];
  context.fetch = async (url, options) => {
    sent.push([url, options.method, JSON.parse(options.body)]);
    return { ok: false, json: async () => ({ ok: false, error: 'Not now.' }) };
  };

  await context.undoAddedCovers();

  assert.deepEqual(sent, [['/albums/7/selected-covers', 'PUT', { expected_revision: 0, mutation_id: 'undo-1', references: [] }]]);
  assert.ok(drawn > 0);
  assert.equal(modal.noCoverChosen, false);
  assert.equal(modal.savedCoverStackSize, 0);
});

test('Undo of a cover put in for a wrong one saves the kept file of the old one', async () => {
  const context = loadRuntime();
  const { modal } = context.state.coverLookup;
  Object.assign(modal, {
    album: { album_id: 7, selected_covers: [] },
    coverCheck: { state: 'confirmed', put_in: true, candidate_cover_ref: 'kept-ref' },
    orderedCoverSelections: [], orderedCoverBaseline: '[]', orderedSelectionLoaded: true, orderedCoversRevision: 0, savedCoverStackSize: 0,
  });
  context.crypto = { randomUUID: () => 'undo-1' };
  context.isCoverLookupMutationBlockingControls = () => false;
  context.syncCoverLookupSaveButton = () => {};
  context.renderCoverLookupModal = () => {};
  context.console = { ...console, error: () => {} };
  const sent = [];
  context.fetch = async (url, options) => {
    sent.push(JSON.parse(options.body));
    return { ok: false, json: async () => ({ ok: false, error: 'Not now.' }) };
  };

  await context.undoAddedCovers();

  assert.deepEqual(sent, [{ expected_revision: 0, mutation_id: 'undo-1', references: [{ kind: 'local', candidate_cover_ref: 'kept-ref' }] }]);
  assert.equal(modal.noCoverChosen, false);
});

test('a cover that looks wrong is told with its reason and points at the suggested one, also where it was chosen', () => {
  const context = loadRuntime();
  for (const state of ['chosen', 'not_sure', 'waiting']) {
    const markup = context.buildCoverCheckBlockHtml({ state, reason: 'Kept.', looks_wrong: 'It names <b>another</b> artist.', suggested_id: 'found-1' });
    assert.match(markup, /on-page-alert--info[\s\S]*This cover looks wrong/);
    assert.ok(markup.includes('It names &lt;b>another&lt;/b> artist. The suggested cover is marked below.'));
  }
  assert.doesNotMatch(context.buildCoverCheckBlockHtml({ state: 'chosen', looks_wrong: null }), /looks wrong/);
  // The reason is told once: not in the bottom bar too.
  context.getCoverLookupStatusTone = () => 'neutral';
  context.applyCoverLookupTaskModalStatus({ id: 'a', status: 'completed', result_kind: 'wrong-cover', message: 'It names another artist.' });
  assert.equal(context.state.coverLookup.modal.statusText, '');
});

test('an album that comes back after a change keeps the ids its covers are saved under, and not its old covers', () => {
  const context = loadRuntime();
  const { coverLookup } = context.state;
  context.buildTrackPathSignature = () => 'same songs';
  context.persistCoverLookupNotificationTasks = () => {};
  coverLookup.modal.album = { selected_covers_album_id: 3, selected_covers_library_id: 1, selected_covers: [{ selection_id: 'own' }] };
  context.syncCoverLookupAlbumReferences([{ name: 'Amber Cedar' }]);
  assert.deepEqual(JSON.parse(JSON.stringify(coverLookup.modal.album)), { name: 'Amber Cedar', selected_covers_album_id: 3, selected_covers_library_id: 1 });
});
