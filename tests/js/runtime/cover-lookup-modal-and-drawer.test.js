const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'cover-lookup-modal-and-drawer.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');
const notificationHelperSource = fs.readFileSync(
  path.join(path.dirname(helperPath), 'cover-lookup-notification-helpers.js'),
  'utf8',
);

function loadHelper(overrides = {}) {
  const context = {
    document: { getElementById: () => null },
    window: {},
    ButtonComponent: require(path.join(__dirname, '../../../music_app/static/js/button-component.js')),
    state: {
      coverLookup: {
        modal: {
          pastedImages: [],
          localCovers: [],
          otherArt: [],
          album: null,
        },
      },
    },
    URLSearchParams,
    setTimeout,
    clearTimeout,
    console,
    markCoverLookupTaskActionTaken: () => {},
    ...overrides,
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'alert-components.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'album-artbox.js'), 'utf8'), context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

require('node:test')('manual controls reset native and accessible disabled state after extraction', () => {
  class Button {
    constructor() { this.disabled = true; this.attributes = { 'aria-disabled': 'true' }; }
    setAttribute(name, value) { this.attributes[name] = value; }
  }
  class TextArea { constructor() { this.disabled = false; } }
  const input = new TextArea();
  const extract = new Button();
  const findBetter = new Button();
  const save = new Button();
  const context = loadHelper({
    HTMLButtonElement: Button,
    HTMLTextAreaElement: TextArea,
    document: {
      getElementById: (id) => ({
        'cover-lookup-pasted-urls': input,
        'cover-lookup-find-better-button': findBetter,
        'cover-lookup-save-remote-button': save,
      }[id] || null),
      querySelector: () => extract,
    },
  });
  context.state.coverLookup.modal.manualUrlText = 'https://images.example/cover.jpg';
  for (const busy of [false, true, false]) {
    context.state.coverLookup.modal.manualBusy = busy;
    context.syncCoverLookupManualControlsUi();
    assert.equal(input.disabled, busy);
    for (const button of [extract, findBetter]) {
      assert.equal(button.disabled, busy);
      assert.equal(button.attributes['aria-disabled'], String(busy));
    }
  }
  context.state.coverLookup.modal.manualUrlText = '';
  context.syncCoverLookupManualControlsUi();
  assert.equal(extract.disabled, true);
  assert.equal(extract.attributes['aria-disabled'], 'true');
  assert.equal(findBetter.disabled, false);
  assert.equal(findBetter.attributes['aria-disabled'], 'false');
  context.state.coverLookup.modal.pendingPastedImageId = 'pasted-cover';
  for (const saving of [false, true, false]) {
    context.state.coverLookup.modal.saving = saving;
    context.syncCoverLookupSaveButton();
    assert.equal(save.disabled, saving);
    assert.equal(save.attributes['aria-disabled'], String(saving));
  }
});

require('node:test')('Cover Lookup subtitle makes only the album name interactive', () => {
  const context = loadHelper({ escapeHtml: value => String(value || '') });
  const markup = context.buildCoverLookupAlbumSubtitleHtml({
    album_artist: 'Artist',
    name: 'Album',
    year: 2026,
  });

  assert.match(markup, /cover-lookup-modal-subtitle-meta[^>]*>Artist<\/span>/);
  assert.match(markup, /cover-lookup-modal-album-link[^>]*data-open-cover-lookup-album-details="1"[^>]*>Album<\/button>/);
  assert.match(markup, /cover-lookup-modal-subtitle-meta[^>]*>2026<\/span>/);
  assert.equal((markup.match(/data-open-cover-lookup-album-details/g) || []).length, 1);
});

require('node:test')('mobile Cover Lookup sheet dismisses from body only when gallery is at top', () => {
  const eventTarget = (extra = {}) => {
    const listeners = {};
    return {
      ...extra,
      dataset: {},
      addEventListener(type, listener) { listeners[type] = listener; },
      dispatch(type, event = {}) { listeners[type]?.(event); },
    };
  };
  const header = eventTarget();
  const body = eventTarget({ scrollTop: 0 });
  const overlay = {
    classList: { contains: (name) => name === 'is-mobile-sheet' },
    style: { setProperty() {}, removeProperty() {} },
    querySelector(selector) {
      return selector === '.cover-lookup-modal-header' ? header : body;
    },
  };
  const context = loadHelper();
  let closeCount = 0;
  context.closeCoverLookupModal = () => { closeCount += 1; };

  context.bindCoverLookupMobileSheetSwipe(overlay);
  body.dispatch('touchstart', { touches: [{ clientX: 20, clientY: 20 }] });
  body.dispatch('touchmove', {
    touches: [{ clientX: 20, clientY: 100 }],
    preventDefault() {},
  });
  body.dispatch('touchend');
  assert.equal(closeCount, 1);

  body.scrollTop = 10;
  body.dispatch('touchstart', { touches: [{ clientX: 20, clientY: 20 }] });
  body.dispatch('touchmove', {
    touches: [{ clientX: 20, clientY: 100 }],
    preventDefault() {},
  });
  body.dispatch('touchend');
  assert.equal(closeCount, 1, 'normal body scrolling must not dismiss the sheet');
});

require('node:test')('desktop Cover Lookup album link keeps Notifications open and hydrates partial album details', () => {
  const album = { key: 'current::album', album_artist: 'Current Artist', name: 'Current Album', year: 2026 };
  const calls = [];
  const context = loadHelper({
    openTrackModal: (value) => calls.push(['open', value]),
    usesMobilePageLayout: () => false,
  });
  context.state.coverLookup.drawerOpen = true;
  context.state.coverLookup.modal.album = album;
  context.closeCoverLookupModal = () => calls.push(['close']);

  context.openCoverLookupAlbumDetails();

  assert.equal(context.state.coverLookup.drawerOpen, true);
  assert.equal(calls[0][0], 'close');
  assert.equal(calls[1][0], 'open');
  assert.equal(calls[1][1].key, album.key);
  assert.equal(calls[1][1].preview_only, true);
});

require('node:test')('mobile Cover Lookup album link closes Notifications and remembers its position', () => {
  const album = { key: 'current::album', album_artist: 'Current Artist', name: 'Current Album', tracks: [{ path: '01.flac' }] };
  const calls = [];
  const drawerBody = { scrollTop: 384 };
  const context = loadHelper({
    document: { getElementById: (id) => id === 'cover-lookup-drawer-body' ? drawerBody : null },
    openTrackModal: (value) => calls.push(['open', value]),
    renderCoverLookupDrawer: () => calls.push(['render']),
    usesMobilePageLayout: () => true,
  });
  context.state.coverLookup.drawerOpen = true;
  context.state.coverLookup.modal.album = album;
  context.renderCoverLookupDrawer = () => calls.push(['render']);
  context.closeCoverLookupModal = () => calls.push(['close']);

  context.openCoverLookupAlbumDetails();

  assert.equal(context.state.coverLookup.drawerOpen, false);
  assert.equal(context.state.coverLookup.drawerScrollTop, 384);
  assert.equal(context.state.coverLookup.returnToDrawerAfterAlbumDetails, true);
  assert.deepEqual(calls, [['render'], ['close'], ['open', album]]);
});

for (const [source, label] of [['apple', 'Apple Music'], ['cover_art_archive', 'Cover Art Archive'], ['spotify', 'SPOTIFY']]) {
  require('node:test')(`remote ${source} cover cards separate semantic labels from decorative badges`, () => {
    const context = loadHelper({ escapeHtml: value => String(value ?? '') });
    const markup = context.buildCoverLookupCard({ id: source, source, album: 'Provider fixture' }, 'remote');
    const labelMatch = markup.match(/<span class="cover-lookup-art-source" data-hover-label>([^]*?)<\/span>/);
    assert.ok(labelMatch);
    assert.equal(labelMatch[1], label);
    assert.match(markup, /<span class="cover-source-badge cover-source-badge--inline [^"]+" data-cover-source-badge="[^"]+">/);
    assert.doesNotMatch(labelMatch[1], /<|>/);
    const saved = context.buildCoverLookupCard({ id: source, source, album: 'Provider fixture' }, 'saved-remote');
    assert.equal(saved.match(/<span class="cover-lookup-art-source" data-hover-label>([^]*?)<\/span>/)[1], label);
    assert.match(saved, /data-cover-lookup-saved-remote="1"/);
    assert.match(saved, /data-cover-lookup-item-key="saved-remote:/);
  });
}

require('node:test')('local Cover Lookup cards retain their loaded preview as the full-size fallback', () => {
  const context = loadHelper({
    escapeHtml: value => String(value ?? ''),
    buildCoverUrl: (ref, options = {}) => `/cover/${ref}${options.size ? `?size=${options.size}` : ''}`,
  });
  const card = context.buildCoverLookupCard({
    candidate_cover_ref: 'N:/Music/Dissection/cover.jpg',
    filename: 'cover.jpg',
    cover_revision: 'dissection-cover',
  }, 'local');

  assert.match(card, /data-cover-preview-src="[^"]*size=480[^"]*"/);
});

for (const outcome of ['load', 'error']) {
  require('node:test')(`known cover preview stays in place and finishes loading on ${outcome}`, () => {
    const context = loadHelper({
      escapeHtml: value => String(value ?? ''),
      buildCoverUrl: () => '/cover?path=cover.jpg&size=480',
    });
    const card = context.buildCoverLookupCard({ candidate_cover_ref: 'cover.jpg' }, 'local');
    assert.match(card, /class="cover-lookup-art-preview is-loading" aria-busy="true"/);
    const classes = new Set(['is-loading']);
    const preview = {
      classList: { remove: name => classes.delete(name), add: name => classes.add(name) },
      setAttribute(name, value) { this[name] = value; },
    };
    const image = {
      parentElement: preview,
      closest: () => preview,
      style: {},
      removeAttribute() {},
    };
    const handler = card.match(new RegExp(`on${outcome}="([^"]+)"`));
    assert.ok(handler);
    new Function(handler[1]).call(image);
    assert.equal(classes.has('is-loading'), false);
    assert.equal(preview['aria-busy'], 'false');
    assert.equal(classes.has('has-load-error'), outcome === 'error');
    assert.equal(image.parentElement, preview);
  });
}

require('node:test')('the suggested cover keeps its frame after a different manual choice', () => {
  const context = loadHelper({ escapeHtml: value => String(value ?? '') });
  context.state.coverLookup.modal = {
    selectedRemoteId: 'suggested-cover',
    suggestedRemoteId: 'suggested-cover',
    remoteSelectionOverrideGeneration: '',
  };
  const suggested = context.buildCoverLookupCard({
    id: 'suggested-cover',
    source: 'discogs',
    url: 'https://images.example/suggested.jpg',
  }, 'remote');
  assert.match(suggested, /cover-lookup-art-card is-active is-suggested/);

  context.state.coverLookup.modal.remoteSelectionOverrideGeneration = 'manual-choice';
  context.state.coverLookup.modal.selectedRemoteId = 'other-cover';
  const manuallySelected = context.buildCoverLookupCard({
    id: 'suggested-cover',
    source: 'discogs',
    url: 'https://images.example/suggested.jpg',
  }, 'remote');
  assert.match(manuallySelected, /cover-lookup-art-card\s+is-suggested/);
  assert.doesNotMatch(manuallySelected, /is-active|cover-lookup-art-check/, 'the suggestion is framed, never checkmarked');
  assert.doesNotMatch(context.buildCoverLookupCard({ id: 'other-cover', source: 'discogs', url: 'https://images.example/other.jpg' }, 'remote'), /is-suggested/);
});

require('node:test')('Neural Code keeps its automatic local cover selected while marking the remote suggestion', () => {
  const { context } = createDrawerHarness();
  context.buildCoverUrl = (path) => `/cover?path=${encodeURIComponent(path)}`;
  const local = { candidate_cover_ref: 'C:/Fixture/Neural Code/cover.jpg', is_active: true };
  const remote = { id: 'neural-discogs', source: 'discogs', art_kind: 'cover', url: 'https://images.example/neural.jpg' };
  const task = { id: 'neural-task', status: 'completed', notification_action_taken: false };
  context.state.coverLookup.tasks = [task];
  Object.assign(context.state.coverLookup.modal, {
    taskId: task.id,
    album: { key: 'neural-code::neural-code', name: 'Neural Code', cover_ref: local.candidate_cover_ref, cover_selection_origin: 'automatic' },
    localCovers: [local], activeLocalSelectionRef: local.candidate_cover_ref,
    selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
  });
  const source = { generation: 'neural-search', status: 'completed', revision: 1, bestCandidateId: remote.id, candidates: [remote] };

  context.applyCoverLookupCandidateSource(source);

  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '');
  assert.equal(context.state.coverLookup.modal.activeLocalSelectionRef, local.candidate_cover_ref);
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, remote.id);
  const suggested = context.buildCoverLookupCard(remote, 'remote');
  assert.match(suggested, /\bis-suggested\b/);
  assert.doesNotMatch(suggested, /\bis-active\b/);
  assert.match(context.buildCoverLookupCard(local, 'local'), /\bis-active\b/);
  assert.equal(task.notification_action_taken, false);

  const classes = new Set();
  const remoteCard = {
    getAttribute: () => remote.id,
    querySelector: () => null,
    classList: { toggle: (name, enabled) => enabled ? classes.add(name) : classes.delete(name) },
  };
  const modalElement = {
    hidden: false,
    querySelectorAll: (selector) => selector === '[data-select-remote-cover]' ? [remoteCard] : [],
  };
  const getElementById = context.document.getElementById;
  context.document.getElementById = (id) => id === 'cover-lookup-modal' ? modalElement : getElementById(id);
  context.syncCoverLookupSelectionUi();
  assert.equal(classes.has('is-suggested'), true);
  assert.equal(classes.has('is-active'), false);

  context.state.coverLookup.modal.pendingPastedImageId = 'pending-image';
  context.syncCoverLookupSelectionUi();
  assert.equal(classes.has('is-suggested'), true, 'a different pending choice never removes the suggestion frame');
  assert.match(context.buildCoverLookupCard(remote, 'remote'), /\bis-suggested\b/);
  context.state.coverLookup.modal.pendingPastedImageId = '';
  task.notification_action_taken = true;
  context.applyCoverLookupCandidateSource(source);

  // INT-028 (owner): once the search has been acted on, nothing is suggested any more.
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, '');
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '');
  assert.doesNotMatch(context.buildCoverLookupCard(remote, 'remote'), /\bis-suggested\b|\bis-active\b|cover-lookup-art-check/);
  assert.equal(context.state.coverLookup.modal.activeLocalSelectionRef, local.candidate_cover_ref);
  context.syncCoverLookupSelectionUi();
  assert.equal(classes.has('is-suggested'), false);
  assert.equal(classes.has('is-active'), false);
});

require('node:test')('INT-028: a suggestion must be sharper than the current cover', () => {
  const { context } = createDrawerHarness();
  const task = { id: 'sharp-task', status: 'completed', notification_action_taken: false };
  context.state.coverLookup.tasks = [task];
  const local = { candidate_cover_ref: 'C:/Fixture/cover.jpg', is_active: true, width: 1000, height: 1000 };
  Object.assign(context.state.coverLookup.modal, {
    taskId: task.id, album: { key: 'a', cover_ref: local.candidate_cover_ref }, localCovers: [local],
    selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
  });
  const apply = (width) => context.applyCoverLookupCandidateSource({
    generation: `g-${width}`, status: 'completed', bestCandidateId: 'remote',
    candidates: [{ id: 'remote', art_kind: 'cover', url: 'https://images.example/r.jpg', width, height: width }],
  });
  apply(1000);
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, '', 'the same resolution is never suggested');
  apply(600);
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, '', 'a lower resolution is never suggested');
  apply(1400);
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, 'remote');
});

require('node:test')('the cover the check suggests in place of a doubted one is framed, whatever its size', () => {
  const { context } = createDrawerHarness();
  const local = { candidate_cover_ref: 'C:/Fixture/cover.jpg', is_active: true, width: 3000, height: 3000 };
  const own = { id: 'release:own', art_kind: 'cover', url: 'https://images.example/own.jpg', width: 600, height: 600 };
  const larger = { id: 'larger', art_kind: 'cover', url: 'https://images.example/larger.jpg', width: 4000, height: 4000 };
  const { modal } = context.state.coverLookup;
  Object.assign(modal, {
    album: { key: 'a', cover_ref: local.candidate_cover_ref }, localCovers: [local],
    selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
    coverCheck: { state: 'not_sure', suggested_id: own.id },
  });
  const apply = (candidates = [larger, own]) => {
    context.applyCoverLookupCandidateSource({ generation: 'g', status: 'completed', bestCandidateId: candidates[0].id, candidates });
    return modal.suggestedRemoteId;
  };
  assert.equal(apply(), own.id);
  assert.equal(modal.selectedRemoteId, '', 'the suggestion is never chosen for the user');
  assert.match(context.buildCoverLookupCard(own, 'remote'), /\bis-suggested\b/);
  assert.doesNotMatch(context.buildCoverLookupCard(larger, 'remote'), /\bis-suggested\b/);

  // Any other cover follows INT-028: here no search waits for the user.
  assert.equal(apply([larger]), '', 'a newer search no longer lists what the check suggested');
  for (const coverCheck of [null, { state: 'not_sure', suggested_id: null }, { state: 'confirmed' }]) {
    modal.coverCheck = coverCheck;
    assert.equal(apply(), '');
  }
});

require('node:test')('the cover of another edition is named with its year', () => {
  const { context } = createDrawerHarness();
  const cover = { id: 'edition:1', source: 'cover_art_archive', art_kind: 'cover', url: 'https://images.example/1.jpg', album: 'Amber Cedar', year: 2008 };
  const name = (item) => />([^<]*)<\/span>/.exec(context.buildCoverLookupCard(item, 'remote').split('cover-lookup-art-name"')[1])[1];
  assert.equal(name(cover), 'Amber Cedar (2008)');
  assert.equal(name({ ...cover, year: '' }), 'Amber Cedar');
  assert.equal(name({ ...cover, id: 'release:1' }), 'Amber Cedar');
});

require('node:test')('a user-owned local cover keeps its selection, and without a pending search nothing is suggested', () => {
  const { context } = createDrawerHarness();
  Object.assign(context.state.coverLookup.modal, {
    album: { cover_selection_origin: 'user' },
    localCovers: [{ candidate_cover_ref: 'C:/Fixture/user-cover.jpg', is_active: true }],
    selectedRemoteId: '',
  });
  context.applyCoverLookupCandidateSource({
    generation: 'later-search', status: 'completed', bestCandidateId: 'remote',
    candidates: [{ id: 'remote', url: 'https://images.example/remote.jpg' }],
  });
  // INT-028 (owner): opened from Album Details with no unactioned search, no cover is suggested.
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, '');
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '');
});

require('node:test')('a user-owned album whose chosen picture is absent still frames the suggested cover', () => {
  // Owner (2026-12-07): the chosen file is gone, so the album shows no picture and stays the user's; Cover Look Up
  // still finds and frames (green) the suggested best cover, and selects nothing for the user.
  const { context } = createDrawerHarness();
  const remote = { id: 'best', source: 'discogs', art_kind: 'cover', url: 'https://images.example/best.jpg', width: 1200, height: 1200 };
  Object.assign(context.state.coverLookup.modal, {
    album: { key: 'absent', cover_ref: '', cover_selection_origin: 'user', cover_selection_provenance: 'explicit' },
    localCovers: [{ candidate_cover_ref: 'C:/Fixture/Absent/cover.jpg', is_active: false, width: 600, height: 600 }],
    selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
  });
  context.applyCoverLookupCandidateSource({
    generation: 'absent-search', status: 'completed', bestCandidateId: remote.id, candidates: [remote],
  });
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, remote.id);
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '', 'the suggestion is never chosen for the user');
  const card = context.buildCoverLookupCard(remote, 'remote');
  assert.match(card, /\bis-suggested\b/);
  assert.doesNotMatch(card, /\bis-active\b|cover-lookup-art-check/);
});

require('node:test')('completed lookup counts every selectable artwork candidate', () => {
  const { context, bodyElement } = createDrawerHarness();
  const covers = [{ id: 'cover-default' }, ...['one', 'two', 'three'].map(id => ({ id, art_kind: 'cover' }))];
  const alternatives = ['booklet', 'back', 'disc'].map(id => ({ id, art_kind: 'other' }));
  const matches = [...covers, ...alternatives];
  const before = JSON.stringify(matches);
  context.state.coverLookup.tasks = [{
    id: 'mixed-artwork', status: 'completed', artist: 'Artist', album: 'Album', possible_matches: matches,
  }];
  context.renderCoverLookupDrawer();
  assert.match(bodyElement.innerHTML, />7 covers found</);
  assert.equal(JSON.stringify(matches), before);
  assert.strictEqual(context.state.coverLookup.tasks[0].possible_matches, matches);
  for (const alternative of alternatives) {
    assert.match(context.buildCoverLookupCard(alternative, 'remote'), /data-cover-lookup-other-remote-art="1"/);
  }
});

require('node:test')('notification thumbnails use the shared cover preview cache', () => {
  const loaded = [];
  const { context, bodyElement } = createDrawerHarness({
    buildAlbumDisplayCoverUrl: () => '/images/notification-cover.jpg',
    loadGalleryCoverPreviewImage: (_image, source) => loaded.push(source),
  });
  bodyElement.querySelectorAll = () => [{
    getAttribute: () => '/images/notification-cover.jpg',
  }];
  context.state.coverLookup.tasks = [{
    id: 'thumbnail-task', status: 'completed', artist: 'Artist', album: 'Album',
    current_user_cover_preview_url: '/images/notification-cover.jpg',
  }];

  context.renderCoverLookupDrawer();

  assert.match(
    bodyElement.innerHTML,
    /class="cover-lookup-task-cover"[^>]*data-gallery-cover-src="\/images\/notification-cover\.jpg"[^>]*decoding="async"/,
  );
  assert.doesNotMatch(bodyElement.innerHTML, /class="cover-lookup-task-cover"[^>]*\ssrc=/);
  assert.deepEqual(loaded, ['/images/notification-cover.jpg']);
});

require('node:test')('notification rerenders keep unchanged card nodes mounted', () => {
  const retained = {
    outerHTML: '<article data-open-cover-lookup-task="stable-task">Stable</article>',
    getAttribute: (name) => name === 'data-open-cover-lookup-task' ? 'stable-task' : '',
    querySelector: () => null,
  };
  const replacement = {
    outerHTML: retained.outerHTML,
    getAttribute: retained.getAttribute,
    querySelector: () => null,
    replaceWith(value) { this.replacedWith = value; },
  };
  let rendered = false;
  const body = {
    querySelectorAll: () => [rendered ? replacement : retained],
  };
  Object.defineProperty(body, 'innerHTML', {
    get: () => '',
    set: () => { rendered = true; },
  });
  const { context } = createDrawerHarness();

  context.replaceCoverLookupDrawerMarkup(body, '<article data-open-cover-lookup-task="stable-task">Stable</article>');

  assert.strictEqual(replacement.replacedWith, retained);
});

require('node:test')('targeted notification update inserts a visible card without rebuilding mounted siblings', () => {
  const incomingCard = { id: 'incoming-card' };
  const incomingTarget = {
    getAttribute: (name) => name === 'data-open-cover-lookup-task' ? 'prior-generation' : '',
    closest: () => incomingCard,
  };
  const detached = {
    innerHTML: '',
    querySelectorAll: () => [incomingTarget],
  };
  let renderedMarkup = '';
  let insertedCard = null;
  const body = {
    querySelectorAll: () => [],
    insertBefore: (card) => { insertedCard = card; },
  };
  Object.defineProperty(body, 'innerHTML', {
    get: () => renderedMarkup,
    set: (value) => { renderedMarkup = value; },
  });
  const context = loadHelper({
    document: {
      createElement: () => detached,
      getElementById: () => null,
    },
  });

  context.replaceCoverLookupDrawerMarkup(
    body,
    '<article data-open-cover-lookup-task="prior-generation">Art chosen</article>',
    ['prior-generation'],
  );

  assert.equal(renderedMarkup, '');
  assert.strictEqual(insertedCard, incomingCard);
});

require('node:test')('notification rerenders retain only each task\'s own unchanged image node', () => {
  const retainedFirst = {
    getAttribute: (name) => name === 'src' ? '/cover?album=shared&v=1' : '',
  };
  const retainedSecond = {
    getAttribute: (name) => name === 'src' ? '/cover?album=shared&v=1' : '',
  };
  const retainedFailed = {
    complete: true,
    naturalWidth: 0,
    getAttribute: (name) => name === 'src' ? '/cover?album=retry&v=1' : '',
  };
  const replacementFirst = {
    getAttribute: (name) => name === 'src' ? '/cover?album=shared&v=1' : '',
    replaceWith(value) { this.replacedWith = value; },
  };
  const replacementSecond = {
    getAttribute: (name) => name === 'src' ? '/cover?album=shared&v=2' : '',
    replaceWith(value) { this.replacedWith = value; },
  };
  const replacementFailed = {
    getAttribute: (name) => name === 'src' ? '/cover?album=retry&v=1' : '',
    replaceWith(value) { this.replacedWith = value; },
  };
  const taskNode = (taskId, image) => ({
    getAttribute: (name) => name === 'data-open-cover-lookup-task' ? taskId : '',
    querySelector: () => image,
  });
  let rendered = false;
  const body = {
    innerHTML: '',
    querySelectorAll() {
      return rendered
        ? [
          taskNode('first-task', replacementFirst),
          taskNode('second-task', replacementSecond),
          taskNode('failed-task', replacementFailed),
        ]
        : [
          taskNode('first-task', retainedFirst),
          taskNode('second-task', retainedSecond),
          taskNode('failed-task', retainedFailed),
        ];
    },
  };
  Object.defineProperty(body, 'innerHTML', {
    get() { return ''; },
    set() { rendered = true; },
  });
  const { context } = createDrawerHarness();

  context.replaceCoverLookupDrawerMarkup(body, '<div>updated cards</div>');

  assert.strictEqual(replacementFirst.replacedWith, retainedFirst);
  assert.equal(replacementSecond.replacedWith, undefined);
  assert.equal(replacementFailed.replacedWith, undefined);
});

require('node:test')('updating one notification does not rerender its sibling cards', () => {
  const retained = ['task-1', 'task-2', 'task-3'].map((taskId) => {
    const opener = fakeTaskOpener(taskId);
    Object.defineProperty(opener, 'innerHTML', { set: (value) => { opener.innerHTMLWrites.push(value); } });
    return fakeTaskCard({ opener, outerHTML: `<div>${taskId}-before</div>` });
  });
  const incoming = ['task-1', 'task-2', 'task-3'].map((taskId) => {
    const opener = fakeTaskOpener(taskId);
    opener.innerHTML = `${taskId}-after`;
    return fakeTaskCard({ opener, outerHTML: `<div>${taskId}-after</div>` });
  });
  const openers = retained.map((retainedCard) => retainedCard.children[0]);
  let fullRenders = 0;
  const body = { querySelectorAll: () => retained.map((retainedCard) => retainedCard.children[0]) };
  Object.defineProperty(body, 'innerHTML', {
    get: () => '',
    set: () => { fullRenders += 1; },
  });
  const detached = { innerHTML: '', querySelectorAll: () => incoming.map((incomingCard) => incomingCard.children[0]) };
  const context = loadHelper({ document: {
    getElementById: () => null,
    createElement: () => detached,
  } });

  context.replaceCoverLookupDrawerMarkup(body, '<div>updated cards</div>', ['task-2']);

  assert.equal(fullRenders, 0, 'the live notification list must not be rebuilt');
  assert.deepEqual(retained.map((retainedCard) => retainedCard.replaceChildrenCalls), [0, 1, 0]);
  assert.deepEqual(openers.map((opener) => opener.innerHTMLWrites), [[], ['task-2-after'], []]);
  assert.deepEqual(retained.map((retainedCard) => retainedCard.children[0]), openers, 'every card keeps its Open button');
});

require('node:test')('deleting one notification removes only that card without rebuilding siblings or moving scroll', () => {
  const cards = ['task-1', 'task-2', 'task-3'].map((taskId) => ({
    taskId,
    removed: false,
    remove() { this.removed = true; },
  }));
  const taskNodes = cards.map((card) => ({
    getAttribute: (name) => name === 'data-open-cover-lookup-task' ? card.taskId : '',
    closest: () => card,
  }));
  const incomingTaskNodes = [0, 2].map((index) => ({
    getAttribute: taskNodes[index].getAttribute,
    closest: () => ({ taskId: cards[index].taskId }),
  }));
  let fullRenders = 0;
  const body = {
    scrollTop: 420,
    querySelectorAll: () => taskNodes,
    querySelector: () => null,
  };
  Object.defineProperty(body, 'innerHTML', {
    get: () => '<div>mounted cards</div>',
    set: () => { fullRenders += 1; },
  });
  const detached = {
    innerHTML: '',
    querySelectorAll: (selector) => selector === '[data-open-cover-lookup-task]'
      ? incomingTaskNodes : [],
    querySelector: () => null,
  };
  const context = loadHelper({ document: {
    getElementById: () => null,
    createElement: () => detached,
  } });

  context.replaceCoverLookupDrawerMarkup(body, '<div>remaining cards</div>', ['task-2']);

  assert.equal(fullRenders, 0);
  assert.equal(cards[0].removed, false);
  assert.equal(cards[1].removed, true);
  assert.equal(cards[2].removed, false);
  assert.equal(body.scrollTop, 420);
});

require('node:test')('targeted deletion fills the vacated virtualized row without rebuilding retained cards', () => {
  const retainedCards = Array.from({ length: 60 }, (_, index) => ({
    taskId: `task-${index}`,
    removed: false,
    remove() { this.removed = true; },
    getAttributeNames: () => [],
    querySelector: () => null,
  }));
  let mountedCards = retainedCards.slice();
  const taskNode = (card) => ({
    getAttribute: (name) => name === 'data-open-cover-lookup-task' ? card.taskId : '',
    closest: () => card,
  });
  const incomingCards = [
    ...retainedCards.filter((card) => card.taskId !== 'task-20'),
    {
      taskId: 'task-60',
      getAttributeNames: () => [],
      querySelector: () => null,
    },
  ];
  const body = {
    querySelectorAll: (selector) => selector === '[data-open-cover-lookup-task]'
      ? mountedCards.filter((card) => !card.removed).map(taskNode)
      : [],
    querySelector: () => null,
    insertBefore(card) { mountedCards.push(card); },
  };
  Object.defineProperty(body, 'innerHTML', {
    get: () => '<div>mounted cards</div>',
    set: () => { throw new Error('targeted deletion must not rebuild the drawer'); },
  });
  const detached = {
    innerHTML: '',
    querySelectorAll: (selector) => selector === '[data-open-cover-lookup-task]'
      ? incomingCards.map(taskNode)
      : [],
    querySelector: () => null,
  };
  const context = loadHelper({ document: {
    getElementById: () => null,
    createElement: () => detached,
  } });

  context.replaceCoverLookupDrawerMarkup(body, '<div>next window</div>', ['task-20']);

  mountedCards = mountedCards.filter((card) => !card.removed);
  assert.equal(mountedCards.length, 60);
  assert.equal(mountedCards.at(-1).taskId, 'task-60');
  assert.strictEqual(mountedCards[0], retainedCards[0]);
  assert.strictEqual(mountedCards[20], retainedCards[21]);
});

// A notification card as the targeted drawer update sees it: its Open button, its cover, and the children it holds.
function fakeTaskOpener(taskId) {
  const attributes = { 'data-open-cover-lookup-task': taskId, role: 'button' };
  return {
    innerHTMLWrites: [],
    getAttribute: (name) => attributes[name] ?? null,
    getAttributeNames: () => Object.keys(attributes),
    hasAttribute: (name) => Object.hasOwn(attributes, name),
    setAttribute: (name, value) => { attributes[name] = value; },
    removeAttribute: (name) => { delete attributes[name]; },
  };
}

function fakeTaskCard({ opener, image = () => null, outerHTML = '' }) {
  const card = {
    outerHTML,
    children: [opener, { actions: true }],
    replaceChildrenCalls: 0,
    innerHTMLWrites: [],
    getAttributeNames: () => [],
    querySelector(selector) {
      if (selector === 'img.cover-lookup-task-cover') return image();
      return selector === '[data-open-cover-lookup-task]' ? card.children[0] : null;
    },
    replaceChildren(...nodes) { card.replaceChildrenCalls += 1; card.children = nodes; },
    // A copy's Open button carries the same content; its other children are kept by reference so a test can find them.
    cloneNode() {
      const openerCopy = fakeTaskOpener(card.children[0].getAttribute('data-open-cover-lookup-task'));
      openerCopy.innerHTML = card.children[0].innerHTML;
      const copy = fakeTaskCard({ opener: openerCopy, image, outerHTML: card.outerHTML });
      copy.children = [openerCopy, ...card.children.slice(1)];
      return copy;
    },
  };
  Object.defineProperty(card, 'childNodes', { get: () => [...card.children] });
  Object.defineProperty(card, 'innerHTML', { set: (value) => { card.innerHTMLWrites.push(value); } });
  opener.closest = (selector) => (selector === '.cover-lookup-task-card' ? card : null);
  opener.replaceWith = (node) => { card.children = card.children.map((child) => (child === opener ? node : child)); };
  return card;
}

function targetedDrawerUpdate(currentCard, incomingCard) {
  const body = { querySelectorAll: () => [currentCard.children[0]] };
  Object.defineProperty(body, 'innerHTML', { get: () => '<div>mounted</div>', set: () => { throw new Error('full render'); } });
  const detached = { innerHTML: '', querySelectorAll: () => [incomingCard.children[0]] };
  const context = loadHelper({ document: { getElementById: () => null, createElement: () => detached } });
  return () => context.replaceCoverLookupDrawerMarkup(body, '<div>updated</div>', ['stable-task']);
}

require('node:test')('a targeted update leaves a card alone when its markup has not changed', () => {
  const markup = '<div class="cover-lookup-task-card"><div data-open-cover-lookup-task="stable-task">Art chosen</div></div>';
  const opener = fakeTaskOpener('stable-task');
  Object.defineProperty(opener, 'innerHTML', { set: (value) => { opener.innerHTMLWrites.push(value); } });
  const currentCard = fakeTaskCard({ opener, outerHTML: markup });
  currentCard.__coverLookupRenderedMarkup = markup;
  const incomingCard = fakeTaskCard({ opener: fakeTaskOpener('stable-task'), outerHTML: markup });

  targetedDrawerUpdate(currentCard, incomingCard)();

  assert.strictEqual(currentCard.children[0], opener);
  assert.deepEqual(opener.innerHTMLWrites, []);
  assert.deepEqual(currentCard.innerHTMLWrites, []);
  assert.equal(currentCard.replaceChildrenCalls, 0);
});

require('node:test')('a targeted update patches a changed card around the same Open button, then skips the repeat', () => {
  const before = '<div class="cover-lookup-task-card"><div data-open-cover-lookup-task="stable-task">2 covers found</div></div>';
  const after = '<div class="cover-lookup-task-card"><div data-open-cover-lookup-task="stable-task">Art chosen</div></div>';
  const opener = fakeTaskOpener('stable-task');
  Object.defineProperty(opener, 'innerHTML', { set: (value) => { opener.innerHTMLWrites.push(value); } });
  const currentCard = fakeTaskCard({ opener, outerHTML: before });
  currentCard.__coverLookupRenderedMarkup = before;
  const incomingOpener = fakeTaskOpener('stable-task');
  incomingOpener.innerHTML = 'Art chosen';
  const incomingActions = { actions: 'delete' };
  const incomingCard = fakeTaskCard({ opener: incomingOpener, outerHTML: after });
  incomingCard.children[1] = incomingActions;
  const update = targetedDrawerUpdate(currentCard, incomingCard);

  update();

  assert.strictEqual(currentCard.children[0], opener, 'the Open button is the same node');
  assert.strictEqual(currentCard.children[1], incomingActions, 'the rest of the card is the new content');
  assert.deepEqual(opener.innerHTMLWrites, ['Art chosen']);
  assert.deepEqual(incomingCard.children, [incomingOpener, incomingActions],
    'the rendered window keeps its card whole, so the drawer still counts the task as shown');
  assert.equal(currentCard.__coverLookupRenderedMarkup, after);

  incomingCard.children = [fakeTaskOpener('stable-task'), { actions: 'delete' }];
  update();

  assert.deepEqual(opener.innerHTMLWrites, ['Art chosen'], 'an echo of the same markup changes nothing');
  assert.equal(currentCard.replaceChildrenCalls, 1);
});

require('node:test')('a full drawer render records the markup each card came from', () => {
  const markup = '<div class="cover-lookup-task-card"><div data-open-cover-lookup-task="stable-task">Art chosen</div></div>';
  const opener = fakeTaskOpener('stable-task');
  const card = fakeTaskCard({ opener, outerHTML: markup });
  const body = { querySelectorAll: () => [opener] };
  Object.defineProperty(body, 'innerHTML', { get: () => '', set: () => {} });
  const context = loadHelper();

  context.replaceCoverLookupDrawerMarkup(body, markup);

  assert.equal(card.__coverLookupRenderedMarkup, markup);
});

require('node:test')('targeted art update keeps the card and old pixels mounted until the new image decodes', async () => {
  let finishDecode;
  const listeners = {};
  const oldImage = {
    complete: true,
    naturalWidth: 320,
    getAttribute: (name) => name === 'src' ? '/cover?album=stable&v=1' : '',
    replaceWith(image) { this.replacedWith = image; },
  };
  const newImage = {
    complete: false,
    naturalWidth: 0,
    getAttribute: (name) => name === 'src' ? '/cover?album=stable&v=2' : '',
    addEventListener(type, handler) { listeners[type] = handler; },
    decode() { return new Promise((resolve) => { finishDecode = resolve; }); },
    replaceWith(image) { this.replacedWith = image; },
  };
  let currentImage = oldImage;
  const opener = fakeTaskOpener('stable-task');
  Object.defineProperty(opener, 'innerHTML', { set: () => { currentImage = newImage; } });
  const currentCard = fakeTaskCard({ opener, image: () => currentImage });
  const incomingCard = fakeTaskCard({
    opener: fakeTaskOpener('stable-task'),
    image: () => newImage,
    outerHTML: '<div class="cover-lookup-task-card"><img src="new"></div>',
  });
  const taskNode = (card) => ({
    getAttribute: (name) => name === 'data-open-cover-lookup-task' ? 'stable-task' : '',
    closest: () => card,
  });
  let fullRenders = 0;
  const body = { querySelectorAll: () => [taskNode(currentCard)] };
  Object.defineProperty(body, 'innerHTML', {
    get: () => '<div>mounted</div>',
    set: () => { fullRenders += 1; },
  });
  const detached = {
    innerHTML: '',
    querySelectorAll: () => [taskNode(incomingCard)],
  };
  const context = loadHelper({ document: {
    getElementById: () => null,
    createElement: () => detached,
  } });

  context.replaceCoverLookupDrawerMarkup(body, '<div>updated</div>', ['stable-task']);

  assert.equal(fullRenders, 0);
  assert.equal(currentCard.replacedWith, undefined);
  assert.strictEqual(currentCard.children[0], opener, 'the card keeps its Open button node');
  assert.strictEqual(newImage.replacedWith, oldImage);
  newImage.complete = true;
  newImage.naturalWidth = 320;
  listeners.load();
  assert.equal(oldImage.replacedWith, undefined);
  finishDecode();
  await new Promise((resolve) => setImmediate(resolve));
  assert.strictEqual(oldImage.replacedWith, newImage);
});

require('node:test')('notification insertion preserves the visible task pixel anchor', () => {
  let afterInsert = false;
  const anchoredTask = {
    getAttribute: (name) => name === 'data-open-cover-lookup-task' ? 'visible-task' : '',
    getBoundingClientRect: () => ({ top: afterInsert ? 220 : 120, bottom: afterInsert ? 300 : 200 }),
  };
  const body = {
    scrollTop: 500,
    getBoundingClientRect: () => ({ top: 100, bottom: 700 }),
    querySelectorAll: () => [anchoredTask],
  };
  const context = loadHelper();

  const anchor = context.captureCoverLookupDrawerScrollAnchor(body);
  afterInsert = true;
  assert.equal(context.restoreCoverLookupDrawerScrollAnchor(body, anchor), true);
  assert.equal(body.scrollTop, 600);
});

require('node:test')('notification render window follows the visible anchor when its task is reordered', () => {
  const { context } = createDrawerHarness();
  const tasks = Array.from({ length: 200 }, (_, index) => ({ id: `task-${index}` }));
  const body = { innerHTML: '<div>rendered</div>', scrollTop: 50 * 96 };

  const renderWindow = context.getCoverLookupTaskRenderWindow(
    tasks,
    body,
    { taskId: 'task-150', offset: 12 },
  );

  assert.ok(renderWindow.start <= 150);
  assert.ok(renderWindow.end > 150);
});

require('node:test')('notification URL transition keeps its decoded task image until the replacement loads', () => {
  const listeners = {};
  const retained = {
    complete: true,
    naturalWidth: 320,
    getAttribute: (name) => name === 'src' ? '/cover?album=angels&v=1' : '',
    replaceWith(image) { this.replacedWith = image; },
  };
  const replacement = {
    complete: false,
    naturalWidth: 0,
    getAttribute: (name) => name === 'src' ? '/cover?album=angels&v=2' : '',
    addEventListener(type, handler) { listeners[type] = handler; },
    replaceWith(image) { this.replacedWith = image; },
  };
  let rendered = false;
  const taskNode = (image) => ({
    getAttribute: (name) => name === 'data-open-cover-lookup-task' ? 'angels-task' : '',
    querySelector: () => image,
  });
  const body = {
    querySelectorAll: () => [taskNode(rendered ? replacement : retained)],
  };
  Object.defineProperty(body, 'innerHTML', {
    get() { return ''; },
    set() { rendered = true; },
  });
  const { context } = createDrawerHarness();

  context.replaceCoverLookupDrawerMarkup(body, '<div>updated card</div>');

  assert.strictEqual(replacement.replacedWith, retained);
  assert.equal(retained.replacedWith, undefined);
  replacement.complete = true;
  replacement.naturalWidth = 320;
  listeners.load();
  assert.strictEqual(retained.replacedWith, replacement);
});

require('node:test')('notification URL transition keeps its decoded task image until replacement pixels decode', async () => {
  let finishDecode;
  const retained = {
    complete: true,
    naturalWidth: 320,
    getAttribute: (name) => name === 'src' ? '/cover?album=angels&v=1' : '',
    replaceWith(image) { this.replacedWith = image; },
  };
  const listeners = {};
  const replacement = {
    complete: false,
    naturalWidth: 0,
    getAttribute: (name) => name === 'src' ? '/cover?album=angels&v=2' : '',
    addEventListener(type, handler) { listeners[type] = handler; },
    decode() {
      return new Promise((resolve) => { finishDecode = resolve; });
    },
    replaceWith(image) { this.replacedWith = image; },
  };
  let rendered = false;
  const taskNode = (image) => ({
    getAttribute: (name) => name === 'data-open-cover-lookup-task' ? 'angels-task' : '',
    querySelector: () => image,
  });
  const body = {
    querySelectorAll: () => [taskNode(rendered ? replacement : retained)],
  };
  Object.defineProperty(body, 'innerHTML', {
    get() { return ''; },
    set() { rendered = true; },
  });
  const { context } = createDrawerHarness();

  context.replaceCoverLookupDrawerMarkup(body, '<div>updated card</div>');
  replacement.complete = true;
  replacement.naturalWidth = 320;
  listeners.load();

  assert.equal(retained.replacedWith, undefined);
  finishDecode();
  await new Promise((resolve) => setImmediate(resolve));
  assert.strictEqual(retained.replacedWith, replacement);
});

require('node:test')('notification URL transition keeps its decoded task image when replacement decoding fails', async () => {
  const retained = {
    complete: true,
    naturalWidth: 320,
    getAttribute: (name) => name === 'src' ? '/cover?album=angels&v=1' : '',
    replaceWith(image) { this.replacedWith = image; },
  };
  const listeners = {};
  const replacement = {
    complete: true,
    naturalWidth: 320,
    getAttribute: (name) => name === 'src' ? '/cover?album=angels&v=2' : '',
    addEventListener(type, handler) { listeners[type] = handler; },
    decode: () => Promise.reject(new Error('decode failed')),
    replaceWith(image) { this.replacedWith = image; },
  };
  let rendered = false;
  const taskNode = (image) => ({
    getAttribute: (name) => name === 'data-open-cover-lookup-task' ? 'angels-task' : '',
    querySelector: () => image,
  });
  const body = {
    querySelectorAll: () => [taskNode(rendered ? replacement : retained)],
  };
  Object.defineProperty(body, 'innerHTML', {
    get() { return ''; },
    set() { rendered = true; },
  });
  const { context } = createDrawerHarness();

  context.replaceCoverLookupDrawerMarkup(body, '<div>updated card</div>');
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(retained.replacedWith, undefined);
  assert.equal(retained.__coverLookupReplacementSrc, undefined);
});

require('node:test')('notification URL transition rejects an older replacement after a newer URL wins', () => {
  const retained = {
    complete: true,
    naturalWidth: 320,
    getAttribute: (name) => name === 'src' ? '/cover?album=angels&v=1' : '',
    replaceWith(image) { this.replacedWith = image; },
  };
  const replacement = (src) => {
    const listeners = {};
    return {
      complete: false,
      naturalWidth: 0,
      listeners,
      getAttribute: (name) => name === 'src' ? src : '',
      addEventListener(type, handler) { listeners[type] = handler; },
      replaceWith(image) { this.replacedWith = image; },
    };
  };
  const first = replacement('/cover?album=angels&v=2');
  const second = replacement('/cover?album=angels&v=3');
  const render = (nextImage) => {
    let rendered = false;
    const taskNode = (image) => ({
      getAttribute: (name) => name === 'data-open-cover-lookup-task' ? 'angels-task' : '',
      querySelector: () => image,
    });
    const body = {
      querySelectorAll: () => [taskNode(rendered ? nextImage : retained)],
    };
    Object.defineProperty(body, 'innerHTML', {
      get() { return ''; },
      set() { rendered = true; },
    });
    return body;
  };
  const { context } = createDrawerHarness();

  context.replaceCoverLookupDrawerMarkup(render(first), '<div>v2 card</div>');
  context.replaceCoverLookupDrawerMarkup(render(second), '<div>v3 card</div>');
  first.complete = true;
  first.naturalWidth = 320;
  first.listeners.load();
  assert.equal(retained.replacedWith, undefined);
  second.complete = true;
  second.naturalWidth = 320;
  second.listeners.load();
  assert.strictEqual(retained.replacedWith, second);
});

require('node:test')('notification thumbnails prefer the current user cover over stale lookup artwork', () => {
  const { context, bodyElement } = createDrawerHarness({
    buildAlbumDisplayCoverUrl: () => '/images/stale-lookup-cover.jpg',
  });
  context.state.coverLookup.tasks = [{
    id: 'angels-task',
    status: 'completed',
    artist: 'Чёрный Обелиск',
    album: 'Ангелы',
    album_payload: { cover_preview_url: '/images/stale-lookup-cover.jpg' },
    current_user_cover_preview_url: '/cover?album=angels&v=user-selection',
    best_candidate: { id: 'angels-candidate', preview_url: 'https://images.example/angels-candidate.jpg' },
    notification_action_taken: true,
  }];

  context.renderCoverLookupDrawer();

  assert.match(bodyElement.innerHTML, /src="\/cover\?album=angels&v=user-selection"/);
  assert.doesNotMatch(bodyElement.innerHTML, /stale-lookup-cover|angels-candidate/);
});

require('node:test')('notification thumbnails show the best candidate when no user cover exists', () => {
  const { context, bodyElement } = createDrawerHarness({
    buildAlbumDisplayCoverUrl: () => '/images/automatic-or-stale-cover.jpg',
  });
  context.state.coverLookup.tasks = [{
    id: 'revelations-task',
    status: 'completed',
    artist: 'Susanne Sundfør',
    album: 'Revelations of Divine Love',
    album_payload: { cover_preview_url: '/images/automatic-or-stale-cover.jpg' },
    current_cover_preview_url: '/cover?album=revelations&v=current-art',
    best_candidate_id: 'revelations-best',
    best_candidate: { id: 'revelations-best', preview_url: 'https://images.example/revelations-best.jpg' },
  }];

  context.renderCoverLookupDrawer();

  assert.match(
    bodyElement.innerHTML,
    /src="\/utilities\/cover-lookup\/remote-image\?url=https%3A%2F%2Fimages.example%2Frevelations-best.jpg&key=revelations-best&size=480"/,
  );
  assert.doesNotMatch(bodyElement.innerHTML, /automatic-or-stale-cover|album-artbox-compact/);
  // The current art is only the fallback for a suggestion picture that cannot load.
  assert.doesNotMatch(bodyElement.innerHTML.replace(/data-cover-fallback-src="[^"]*"/g, ''), /current-art/);
});

require('node:test')('notification thumbnails fall back to current album art when lookup found nothing', () => {
  const { context, bodyElement } = createDrawerHarness();
  context.state.coverLookup.tasks = [{
    id: 'kuryokhin-task',
    status: 'completed',
    result_kind: 'no-results',
    artist: 'Аквариум',
    album: 'Сергей Курёхин в «Аквариуме»',
    current_cover_preview_url: '/cover?album=kuryokhin&v=current-art',
  }];

  context.renderCoverLookupDrawer();

  assert.match(bodyElement.innerHTML, /src="\/cover\?album=kuryokhin&v=current-art"/);
  assert.doesNotMatch(bodyElement.innerHTML, /album-artbox-compact/);
});

require('node:test')('cover updates preserve unrelated pathless notification artwork', () => {
  const selectedAlbum = {
    album_id: 41,
    id: 'shared-legacy-id',
    key: 'black-obelisk::angels::2005',
    album_artist: 'Чёрный Обелиск',
    name: 'Ангелы',
  };
  const unrelatedAlbum = {
    key: 'altin-gun::garip::2026',
    album_artist: 'Altın Gün',
    name: 'Garip',
    cover_ref: 'C:/music/Altin Gun/Garip/cover.jpg',
  };
  const secondUnrelatedAlbum = {
    key: 'susanne-sundfor::revelations::2026',
    album_artist: 'Susanne Sundfør',
    name: 'Revelations of Divine Love',
    cover_ref: 'C:/music/Susanne Sundfor/Revelations/cover.jpg',
  };
  const updatedSelectedAlbum = {
    ...selectedAlbum,
    cover_ref: 'C:/music/Black Obelisk/Angels/cover.jpg',
  };
  const conflictingLegacyIdAlbum = {
    album_id: 999,
    id: selectedAlbum.id,
    key: 'unrelated::album::2026',
    cover_ref: 'C:/music/Unrelated/cover.jpg',
  };
  const context = loadHelper({ persistCoverLookupNotificationTasks: () => {} });
  context.state.coverLookup.modal = { album: selectedAlbum };
  context.state.coverLookup.tasks = [
    { id: 'angels-task', album_payload: selectedAlbum },
    { id: 'garip-task', album_payload: unrelatedAlbum },
    { id: 'revelations-task', album_payload: secondUnrelatedAlbum },
  ];

  context.syncCoverLookupAlbumReferences([conflictingLegacyIdAlbum, updatedSelectedAlbum]);

  assert.strictEqual(context.state.coverLookup.modal.album, updatedSelectedAlbum);
  assert.strictEqual(context.state.coverLookup.tasks[0].album_payload, updatedSelectedAlbum);
  assert.strictEqual(
    context.state.coverLookup.tasks[1].album_payload,
    unrelatedAlbum,
    'an album without track paths must not match every other pathless notification',
  );
  assert.strictEqual(
    context.state.coverLookup.tasks[2].album_payload,
    secondUnrelatedAlbum,
    'each unrelated pathless notification must retain its own album and artwork',
  );
});

require('node:test')('cover lookup hover icon loads only when requested', () => {
  const hoverIcon = { dataset: { src: '/static/images/cover-lookup-notification-icon.png' }, src: '' };
  const listeners = {};
  const button = {
    addEventListener: (name, callback) => { listeners[name] = callback; },
    querySelector: () => hoverIcon,
  };
  loadHelper({ document: { getElementById: () => button } });

  assert.deepEqual(Object.keys(listeners).sort(), ['focus', 'mouseenter']);
  listeners.mouseenter();

  assert.equal(hoverIcon.src, '/static/images/cover-lookup-notification-icon.png');
  assert.equal('src' in hoverIcon.dataset, false);
});

require('node:test')('interrupted notification stops looking active and remains retryable', () => {
  const { context, bodyElement } = createDrawerHarness();
  context.state.coverLookup.tasks = [{
    id: 'interrupted-task',
    status: 'failed',
    result_kind: 'interrupted',
    artist: 'Perelandra',
    album: 'Eden',
    album_payload: { key: 'perelandra::eden' },
  }];

  context.renderCoverLookupDrawer();

  assert.match(bodyElement.innerHTML, />Lookup interrupted</);
  assert.match(bodyElement.innerHTML, /data-retry-cover-lookup-task="interrupted-task"/);
  assert.doesNotMatch(bodyElement.innerHTML, /data-cancel-cover-lookup-task=/);
});

require('node:test')('polling preserves a pressed task before selection exists and resumes after release', () => {
  const { context, bodyElement } = createDrawerHarness();
  const task = { id: 'pressed-task', status: 'running', artist: 'Artist', album: 'Album' };
  context.state.coverLookup.tasks = [task];
  context.renderCoverLookupDrawer();
  const before = bodyElement.innerHTML;
  const pressedTask = {};
  let pressed = true;
  bodyElement.contains = node => node === pressedTask;
  bodyElement.querySelector = selector => selector === '.cover-lookup-task-open:active' && pressed ? pressedTask : null;
  context.window.getSelection = () => ({ isCollapsed: true, rangeCount: 1 });
  task.status = 'completed';
  context.renderCoverLookupDrawer();
  assert.equal(bodyElement.innerHTML, before, 'Polling must not replace the pending text-selection anchor');
  pressed = false;
  context.renderCoverLookupDrawer();
  assert.match(bodyElement.innerHTML, />covers found</, 'Polling resumes when the press ends without a selection');

  pressed = true;
  context.state.coverLookup.tasks = [];
  context.renderCoverLookupDrawer({ preserveInteraction: false });
  assert.match(bodyElement.innerHTML, /not looking for anything at the moment/i,
    'Explicit user removal must not be blocked by interaction preservation');
});

require('node:test')('ordinary drawer close resets virtualization to the newest card', () => {
  const { context, bodyElement } = createDrawerHarness();
  const drawerElement = context.document.getElementById('cover-lookup-drawer');
  let drawerHidden = false;
  Object.defineProperty(drawerElement, 'hidden', {
    configurable: true,
    get: () => drawerHidden,
    set(value) {
      drawerHidden = value;
      if (value) bodyElement.scrollTop = 0;
    },
  });
  const task = { id: 'saved-task', status: 'running', artist: 'Artist', album: 'Album' };
  context.state.coverLookup.tasks = [task];
  context.renderCoverLookupDrawer();
  assert.match(bodyElement.innerHTML, />Searching</);

  context.state.coverLookup.drawerOpen = false;
  bodyElement.scrollTop = 222;
  context.hasActiveCoverLookupDrawerAction = () => true;
  task.status = 'completed';
  task.result_kind = 'cover-updated';
  task.notification_action_taken = true;
  context.renderCoverLookupDrawer();

  assert.equal(bodyElement.innerHTML, '');
  assert.equal(context.state.coverLookup.drawerScrollTop, 0);
  context.state.coverLookup.drawerOpen = true;
  context.renderCoverLookupDrawer();
  assert.equal(bodyElement.scrollTop, 0);
  assert.match(bodyElement.innerHTML, />Art chosen</);
});

require('node:test')('open drawer preserves its exact scroll position across task rerenders', () => {
  const { context, bodyElement } = createDrawerHarness();
  const task = { id: 'stable-task', status: 'running', artist: 'Artist', album: 'Album' };
  context.state.coverLookup.tasks = [task];
  context.renderCoverLookupDrawer();

  let markup = bodyElement.innerHTML;
  bodyElement.scrollTop = 71;
  Object.defineProperty(bodyElement, 'innerHTML', {
    configurable: true,
    get: () => markup,
    set(value) {
      markup = value;
      bodyElement.scrollTop = 15;
    },
  });

  task.status = 'completed';
  task.result_kind = 'matches-found';
  context.renderCoverLookupDrawer();

  assert.equal(bodyElement.scrollTop, 71);
});

require('node:test')('mobile notification scrolling defers virtual-window rerender until scrolling settles', async () => {
  const scheduled = [];
  const { context, bodyElement } = createDrawerHarness({
    window: {
      setTimeout(callback, delay) {
        scheduled.push({ callback, delay });
        return scheduled.length;
      },
      clearTimeout() {},
      setInterval() { return 1; },
      clearInterval() {},
    },
  });
  context.state.coverLookup.tasks = Array.from({ length: 120 }, (_, index) => ({
    id: `task-${index}`,
    status: 'completed',
  }));
  context.state.coverLookup.taskRenderWindowStart = 0;
  bodyElement.innerHTML = '<div>rendered cards</div>';
  bodyElement.scrollTop = 4000;
  bodyElement.scrollHeight = 12000;
  bodyElement.clientHeight = 600;
  bodyElement.getBoundingClientRect = () => ({ top: 0, bottom: 600 });
  bodyElement.querySelectorAll = () => [{
    getAttribute: () => 'task-40',
    getBoundingClientRect: () => ({ top: 100, bottom: 196 }),
  }];
  let renderCount = 0;
  context.renderCoverLookupDrawerScrollWindow = () => { renderCount += 1; };

  const anchor = context.captureCoverLookupDrawerScrollAnchor(bodyElement);
  assert.equal(anchor.taskId, 'task-40');
  assert.equal(anchor.offset, 100);

  await context.handleCoverLookupDrawerScroll({ currentTarget: bodyElement });

  assert.equal(renderCount, 0, 'active swipe must not replace the scrolling DOM');
  assert.equal(scheduled.length, 1);
  assert.equal(scheduled[0].delay, 120);
  scheduled[0].callback();
  assert.equal(renderCount, 1);
});

require('node:test')('mobile notification scrolling immediately replaces an uncovered virtual window', async () => {
  const scheduled = [];
  const { context, bodyElement } = createDrawerHarness({
    window: {
      setTimeout(callback, delay) {
        scheduled.push({ callback, delay });
        return scheduled.length;
      },
      clearTimeout() {},
      setInterval() { return 1; },
      clearInterval() {},
    },
  });
  context.state.coverLookup.tasks = Array.from({ length: 120 }, (_, index) => ({
    id: `task-${index}`,
    status: 'completed',
  }));
  context.state.coverLookup.taskRenderWindowStart = 0;
  bodyElement.innerHTML = '<div>rendered cards</div>';
  bodyElement.scrollTop = 4000;
  bodyElement.scrollHeight = 12000;
  bodyElement.clientHeight = 600;
  bodyElement.getBoundingClientRect = () => ({ top: 0, bottom: 600 });
  bodyElement.querySelectorAll = () => [{
    getAttribute: () => 'task-0',
    getBoundingClientRect: () => ({ top: -196, bottom: -100 }),
  }];
  let renderCount = 0;
  context.renderCoverLookupDrawerScrollWindow = () => { renderCount += 1; };

  await context.handleCoverLookupDrawerScroll({ currentTarget: bodyElement });

  assert.equal(renderCount, 1, 'a blank viewport must render its replacement window immediately');
  assert.equal(scheduled.length, 0);
});

require('node:test')('accepted remote save keeps its finished card in place without looking like another search', () => {
  const { context, bodyElement } = createDrawerHarness();
  const before = [
    { id: 'newer-finished', status: 'completed', artist: 'Artist', album: 'Newer' },
    { id: 'garip', status: 'completed', artist: 'Altın Gün', album: 'Garip', result_kind: 'matches-found' },
    { id: 'older-finished', status: 'completed', artist: 'Artist', album: 'Older' },
  ];
  context.state.coverLookup.tasks = before;

  const merged = context.mergeCoverLookupTaskSummaries([{
    ...before[1],
    status: 'running',
    progress: 92,
    progress_label: 'Saving selected cover art...',
    job_contract: { job_kind: 'save_remote_selection' },
  }], 'active');
  context.state.coverLookup.tasks = merged;
  context.state.coverLookup.notificationCounts = {
    total_count: 3,
    active_count: 0,
    finished_count: 3,
  };
  context.renderCoverLookupDrawer();

  assert.deepEqual(Array.from(merged, (task) => task.id), before.map((task) => task.id));
  assert.match(bodyElement.innerHTML, /Garip[\s\S]*>Downloading</);
  assert.doesNotMatch(bodyElement.innerHTML, /Garip[\s\S]*>Searching</);
  assert.doesNotMatch(bodyElement.innerHTML, /data-cancel-cover-lookup-task="garip"/);
  assert.equal(context.document.getElementById('cover-lookup-drawer-summary').textContent, '3 finished');
});

require('node:test')('poll refreshes mounted terminal notification metadata without reordering the drawer', async () => {
  const requestedUrls = [];
  const mountedTerminal = {
    id: 'mounted-terminal',
    status: 'completed',
    artist: 'Mastodon',
    album: 'Crack The Skye',
    notification_action_taken: false,
  };
  const untouchedTerminal = {
    id: 'untouched-terminal',
    status: 'completed',
    artist: 'Artist',
    album: 'Older',
    notification_action_taken: false,
  };
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      const requestedUrl = String(url);
      requestedUrls.push(requestedUrl);
      const trackedTaskIds = new URL(
        requestedUrl,
        'http://album-haven.test',
      ).searchParams.get('task_ids')?.split(',') || [];
      return {
        ok: true,
        json: async () => ({
          ok: true,
          tasks: trackedTaskIds.includes('mounted-terminal')
            ? [{ ...mountedTerminal, notification_action_taken: true }]
            : [],
          next_cursor: null,
          total_count: 2,
          active_count: 0,
          finished_count: 2,
        }),
      };
    },
  });
  context.state.coverLookup.tasks = [mountedTerminal, untouchedTerminal];
  context.state.coverLookup.taskRenderWindowStart = 0;
  context.state.coverLookup.drawerOpen = true;

  await context.loadCoverLookupTasksForPolling({ toast: false });

  assert.deepEqual(requestedUrls, [
    '/utilities/cover-lookup/tasks?limit=50&active_only=true&task_ids=mounted-terminal%2Cuntouched-terminal',
  ]);
  assert.deepEqual(
    Array.from(context.state.coverLookup.tasks, (task) => task.id),
    ['mounted-terminal', 'untouched-terminal'],
  );
  assert.equal(context.state.coverLookup.tasks[0].notification_action_taken, true);
  assert.strictEqual(
    context.state.coverLookup.tasks[1],
    untouchedTerminal,
    'an unaffected notification must keep its existing object and image-node owner',
  );
});

for (const interaction of ['focus', 'hover']) {
  const { context, bodyElement } = createDrawerHarness();
  const task = { id: 'cancel-transition', status: 'running', artist: 'Artist', album: 'Album' };
  context.state.coverLookup.tasks = [task];
  context.renderCoverLookupDrawer();
  const cancelButton = {
    closest: (selector) => selector === '.cover-lookup-task-actions' ? {} : cancelButton,
    getAttribute: () => task.id,
  };
  bodyElement.contains = (element) => element === cancelButton;
  bodyElement.querySelector = selector => selector === '.cover-lookup-task-actions :hover' && interaction === 'hover' ? cancelButton : null;
  context.document.activeElement = interaction === 'focus' ? cancelButton : null;
  const runningMarkup = bodyElement.innerHTML;
  task.cancel_requested = true;
  context.renderCoverLookupDrawer();
  assert.equal(bodyElement.innerHTML, runningMarkup, `${interaction}: preserve a still-running Cancel action`);

  task.status = 'canceled';
  context.renderCoverLookupDrawer();
  assert.match(bodyElement.innerHTML, />Canceled</, `${interaction}: terminal poll must retire the stale Cancel action`);
  assert.doesNotMatch(bodyElement.innerHTML, /data-cancel-cover-lookup-task=/);
}

require('node:test')('a hovered running task does not hide another task terminal publication', () => {
  const { context, bodyElement } = createDrawerHarness();
  const savedTask = {
    id: 'saved-task', status: 'running', artist: 'Saved Artist', album: 'Saved Album',
  };
  const activeTask = {
    id: 'active-task', status: 'running', artist: 'Active Artist', album: 'Active Album',
  };
  context.state.coverLookup.tasks = [savedTask, activeTask];
  context.renderCoverLookupDrawer();

  const activeCancelButton = {
    closest: (selector) => selector === '.cover-lookup-task-actions' ? {} : activeCancelButton,
    getAttribute: () => activeTask.id,
  };
  bodyElement.contains = (element) => element === activeCancelButton;
  bodyElement.querySelector = selector => (
    selector === '.cover-lookup-task-actions :hover' ? activeCancelButton : null
  );

  savedTask.status = 'completed';
  savedTask.result_kind = 'cover-updated';
  savedTask.notification_action_taken = true;
  context.renderCoverLookupDrawer();

  assert.match(
    bodyElement.innerHTML,
    /Saved Album[\s\S]*>Art chosen</,
    'an unrelated running Cancel action must not freeze a completed save notification',
  );
});

{
  const { context, bodyElement } = createDrawerHarness();
  const task = { id: 'selected-transition', status: 'running', artist: 'Artist', album: 'Album' };
  context.state.coverLookup.tasks = [task];
  context.renderCoverLookupDrawer();
  const selectedMarkup = bodyElement.innerHTML;
  const selectedNode = {};
  bodyElement.contains = (node) => node === selectedNode;
  context.window.getSelection = () => ({ isCollapsed: false, rangeCount: 1, anchorNode: selectedNode, focusNode: selectedNode });
  task.status = 'canceled';
  context.renderCoverLookupDrawer();
  assert.equal(bodyElement.innerHTML, selectedMarkup, 'terminal polling must preserve an independent text selection');
  context.window.getSelection = () => ({ isCollapsed: true, rangeCount: 0 });
  context.renderCoverLookupDrawer();
  assert.match(bodyElement.innerHTML, />Canceled</);
}

{
  const staleCancel = {
    closest: (selector) => selector === '.cover-lookup-task-actions' ? {} : staleCancel,
    getAttribute: () => 'finished-task',
  };
  const context = loadHelper({ document: { activeElement: staleCancel } });
  context.state.coverLookup.tasks = [{ id: 'finished-task', status: 'canceled' }];
  for (const actionAttribute of ['data-retry-cover-lookup-task', 'data-clear-cover-lookup-task']) {
    const hoveredAction = { closest: (selector) => selector === `[${actionAttribute}]` ? hoveredAction : null };
    const body = { contains: () => true, querySelector: selector => selector === '.cover-lookup-task-actions :hover' ? hoveredAction : null };
    assert.equal(context.hasActiveCoverLookupDrawerAction(body), true,
      `a stale focused Cancel must not override hovered ${actionAttribute}`);
  }
}

{
  const hoveredAction = {};
  const focusedAction = { closest: (selector) => selector === '.cover-lookup-task-actions' ? {} : null };
  const context = loadHelper({ document: { activeElement: null } });
  const body = {
    contains: () => false,
    querySelector: (selector) => (
      selector === '.cover-lookup-task-actions :hover' ? hoveredAction : null
    ),
  };

  assert.equal(context.hasActiveCoverLookupDrawerAction(body), true);

  context.document.activeElement = focusedAction;
  body.contains = (element) => element === focusedAction;
  body.querySelector = () => null;
  assert.equal(context.hasActiveCoverLookupDrawerAction(body), true);
}

function createDrawerHarness(overrides = {}) {
  const drawerClasses = new Set();
  const drawerElement = {
    hidden: false,
    classList: { contains: name => drawerClasses.has(name),
      toggle: (name, enabled) => enabled ? drawerClasses.add(name) : drawerClasses.delete(name) },
  };
  const bodyClasses = new Set();
  const bodyElement = {
    innerHTML: '',
    attributes: {},
    classList: {
      contains: (name) => bodyClasses.has(name),
      toggle: (name, enabled) => enabled ? bodyClasses.add(name) : bodyClasses.delete(name),
    },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
    },
  };
  const badgeElement = { hidden: false, textContent: '' };
  const summaryElement = { textContent: '' };
  const buttonClasses = new Set();
  const buttonElement = {
    classList: {
      toggle: (name, enabled) => enabled ? buttonClasses.add(name) : buttonClasses.delete(name),
      contains: (name) => buttonClasses.has(name),
    },
  };
  const clearElement = {
    hidden: false,
    disabled: false,
    attributes: {},
    setAttribute(name, value) {
      this.attributes[name] = String(value);
    },
  };
  const modalElement = { hidden: true };
  const intervalCalls = [];
  const clearedIntervals = [];
  const context = loadHelper({
    escapeHtml: (value) => String(value || ''),
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
    formatCoverLookupTaskElapsedLabel: () => 'Elapsed 1s',
    window: {
      setInterval(callback, delay) {
        intervalCalls.push({ callback, delay });
        return intervalCalls.length;
      },
      clearInterval(timerId) {
        clearedIntervals.push(timerId);
      },
    },
    document: {
      getElementById: (id) => ({
        'cover-lookup-drawer': drawerElement,
        'cover-lookup-drawer-body': bodyElement,
        'cover-lookup-drawer-badge': badgeElement,
        'cover-lookup-drawer-summary': summaryElement,
        'cover-lookup-drawer-button': buttonElement,
        'cover-lookup-drawer-clear': clearElement,
        'cover-lookup-modal': modalElement,
      }[id] || null),
      querySelectorAll: () => [],
    },
    ...overrides,
  });
  context.state.coverLookup.drawerOpen = true;
  context.state.coverLookup.modal = { taskId: '' };
  context.state.coverLookup.tasksHydrated = true;
  context.state.coverLookup.tasksLoadFailed = false;
  context.state.coverLookup.pollingTimer = 0;
  context.state.coverLookup.elapsedTimer = 0;
  return {
    context,
    bodyElement,
    badgeElement,
    clearElement,
    intervalCalls,
    clearedIntervals,
  };
}

;(async () => {
  const task = {
    id: 'stable-task',
    status: 'running',
    artist: 'Artist',
    album: 'Album',
    progress: 25,
    possible_matches: [{ id: 'candidate-1', art_kind: 'cover' }],
  };
  const { context } = createDrawerHarness({
    fetch: async () => ({ ok: true, json: async () => ({ ok: true, tasks: [task] }) }),
  });
  let drawerRenderCount = 0;
  context.renderCoverLookupDrawer = () => {
    drawerRenderCount += 1;
  };

  await context.loadCoverLookupTasks({ toast: false });
  await context.loadCoverLookupTasks({ toast: false });

  assert.equal(drawerRenderCount, 1, 'an unchanged poll must not rebuild the notification drawer');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

require('node:test')('pasted cover never updates its notification before the server accepts the save', async () => {
  const album = {
    key: 'various artists::aladdin',
    album_artist: 'Various Artists',
    name: 'Aladdin',
    tracks: [{ path: 'C:/Music/Aladdin/01.mp3' }],
  };
  const markCalls = [];
  const lifecycleCalls = [];
  const drawerRenderCalls = [];
  let resolveRequest;
  const context = loadHelper({
    buildTrackPathSignature: value => (value?.tracks || []).map(track => track.path).sort().join('\n'),
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    getAlbumPathSignature: (value) => (value?.tracks || []).map((track) => track.path).join('::'),
    showToast: () => {},
  });
  vm.runInContext(notificationHelperSource, context, { filename: 'cover-lookup-notification-helpers.js' });
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.tasks = [{
    id: 'aladdin-task',
    status: 'completed',
    notification_action_taken: false,
  }];
  context.state.coverLookup.modal = {
    album,
    taskId: 'aladdin-task',
    pastedImages: [{
      id: 'third-cover',
      data_url: 'data:image/jpeg;base64,third-cover',
      mime_type: 'image/jpeg',
      filename: 'third-cover.jpg',
    }],
  };
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.clearOptimisticAlbumCovers = () => {};
  context.closeCoverLookupModal = () => lifecycleCalls.push('close');
  context.renderCoverLookupDrawer = (options) => {
    drawerRenderCalls.push(options || {});
    lifecycleCalls.push('render');
  };
  context.markCoverLookupTaskActionTaken = (taskId, selectedAlbum, options) => {
    markCalls.push({ taskId, selectedAlbum, options });
    const task = context.state.coverLookup.tasks.find((item) => item.id === taskId);
    if (task) task.notification_action_taken = true;
  };
  context.fetch = () => new Promise((resolve) => {
    resolveRequest = resolve;
  });

  const savePromise = context.savePastedCoverFromLookup('third-cover');
  await Promise.resolve();

  // Owner rule: "Saved" shows when the server accepts; only the picture is optimistic.
  assert.equal(markCalls.length, 0);
  assert.equal(context.state.coverLookup.tasks[0].notification_action_taken, false);
  assert.deepEqual(lifecycleCalls, ['close']);
  assert.equal(drawerRenderCalls.length, 0);

  resolveRequest({
    ok: false,
    json: async () => ({ ok: false, error: 'save failed' }),
  });
  await savePromise;
  assert.equal(context.state.coverLookup.tasks[0].notification_action_taken, false);
  assert.equal(markCalls.length, 0);
  assert.deepEqual(lifecycleCalls, ['close', 'render']);
  assert.equal(drawerRenderCalls[0].preserveInteraction, false);
  assert.deepEqual(Array.from(drawerRenderCalls[0].taskIds), ['aladdin-task']);
});

require('node:test')('pasted cover applies server-actioned notification when opened from album details', async () => {
  const album = {
    name: 'Aladdin',
    tracks: [{ path: 'C:/Music/Aladdin/01.mp3' }],
  };
  const markCalls = [];
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    getAlbumPathSignature: (value) => (value?.tracks || []).map((track) => track.path).join('::'),
    showToast: () => {},
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        updated_album: album,
        notification_action_taken_task_ids: ['aladdin-task'],
      }),
    }),
  });
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = {
    album,
    taskId: '',
    pastedImages: [{
      id: 'new-cover',
      data_url: 'data:image/jpeg;base64,new-cover',
      mime_type: 'image/jpeg',
      filename: 'new-cover.jpg',
    }],
  };
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.clearOptimisticAlbumCovers = () => {};
  context.closeCoverLookupModal = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.markCoverLookupTaskActionTaken = (taskId, selectedAlbum, options) => {
    markCalls.push({ taskId, selectedAlbum, options });
  };

  await context.savePastedCoverFromLookup('new-cover');

  assert.equal(markCalls.length, 1);
  assert.equal(markCalls[0].taskId, 'aladdin-task');
  assert.equal(markCalls[0].selectedAlbum.name, 'Aladdin');
  assert.equal(markCalls[0].options.persist, false);
});

// A save rewrites cover.jpg under the reference it had, so the offline copy drops its pictures of it: by the
// reference the server names, and only once it has confirmed the save.
function coverSaveContext(answer) {
  const dropped = [];
  const album = { key: 'saved', name: 'Saved', cover_ref: 'before', tracks: [{ path: 'C:/Music/Saved/01.mp3' }] };
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    getAlbumPathSignature: () => 'saved',
    getAlbumRequestKey: (value) => String(value?.key || ''),
    buildCoverUrl: (reference) => `/cover/${reference}`,
    readCoverUrlReference: (url) => String(url || '').split(/[/?]/)[2] || '',
    showToast: () => {},
    fetch: async () => ({ ok: answer.ok, json: async () => answer }),
  });
  context.window.AlbumHavenAppCopy = { forgetCovers: (references) => dropped.push([...references]) };
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.tasks = [{ id: 'save', status: 'completed' }];
  context.state.coverLookup.modal = {
    album, taskId: 'save', selectedRemoteId: 'online',
    pastedImages: [{ id: 'new', data_url: 'data:image/png;base64,x', mime_type: 'image/png' }],
    possibleMatches: [{ id: 'online', url: 'https://images.example/online.jpg', display_only: false }],
  };
  for (const name of ['markAlbumCoverRefsFresh', 'syncCoverLookupAlbumReferences', 'refreshCoverLookupAlbumArtwork',
    'clearOptimisticAlbumCovers', 'closeCoverLookupModal', 'renderCoverLookupDrawer', 'renderCoverLookupModal',
    'ensureCoverLookupPolling']) context[name] = () => {};
  return { context, album, dropped };
}

for (const accepted of [true, false]) {
  require('node:test')(`the offline copy drops a cover saved from a pasted picture or a file (accepted=${accepted})`, async () => {
    for (const save of ['savePastedCoverFromLookup', 'saveLocalCoverFromLookup']) {
      const { context, dropped } = coverSaveContext({
        ok: accepted, error: 'refused', selected_cover_ref: 'cover-jpg', updated_album: { key: 'saved', cover_ref: 'cover-jpg' },
      });
      await context[save](save.startsWith('savePasted') ? 'new' : 'cover-jpg');
      assert.deepEqual(dropped, accepted ? [['cover-jpg']] : [], save);
    }
  });
}

for (const status of ['completed', 'failed']) {
  require('node:test')(`the offline copy drops a cover saved from the internet when its task has ended well (${status})`, async () => {
    const { context, dropped } = coverSaveContext({
      ok: true, optimistic_cover_ref: 'cover-jpg', task: { id: 'save', status: 'running', save_generation: 'one' },
    });
    await context.saveRemoteCoverFromLookup();
    assert.deepEqual(dropped, [], 'the file is not written yet');

    // As the task list answers: it never carries the updated albums, but shows the album's cover. The server
    // may have rewritten another file of the album that holds the same picture.
    context.applyCoverLookupTaskUpdates({
      id: 'save', status, save_generation: 'one', matched_cover_ref: 'matched-jpg',
      current_cover_preview_url: '/cover/front-jpg?size=480&v=new',
    });
    assert.deepEqual(dropped, status === 'completed' ? [['cover-jpg', 'matched-jpg', 'front-jpg']] : []);
  });
}

require('node:test')('successful pasted save restores same-album notifications the server did not action', async () => {
  const album = {
    key: 'last-trial',
    name: 'Последнее испытание',
    tracks: [{ path: 'N:/Last Trial/01.flac' }],
  };
  const updatedAlbum = { ...album, cover_ref: 'N:/Last Trial/cover.jpg' };
  const context = loadHelper({
    buildAlbumDisplayCoverUrl: () => '/cover/current.jpg',
    buildTrackPathSignature: value => (value?.tracks || []).map(track => track.path).sort().join('\n'),
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    getAlbumPathSignature: value => String(value?.key || ''),
    showToast: () => {},
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        updated_album: updatedAlbum,
        notification_action_taken_task_ids: ['last-trial-a'],
      }),
    }),
  });
  vm.runInContext(notificationHelperSource, context, { filename: 'cover-lookup-notification-helpers.js' });
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.tasks = [
    { id: 'last-trial-a', status: 'completed', album_payload: album, notification_action_taken: false },
    { id: 'last-trial-b', status: 'completed', album_payload: album, notification_action_taken: false },
  ];
  context.state.coverLookup.modal = {
    album,
    taskId: 'last-trial-a',
    pastedImages: [{
      id: 'new-cover',
      data_url: 'data:image/jpeg;base64,new-cover',
      mime_type: 'image/jpeg',
      filename: 'new-cover.jpg',
    }],
  };
  context.closeCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.clearOptimisticAlbumCovers = () => {};
  context.renderCoverLookupDrawer = () => {};

  await context.savePastedCoverFromLookup('new-cover');

  assert.equal(context.state.coverLookup.tasks[0].notification_action_taken, true);
  assert.equal(context.state.coverLookup.tasks[1].notification_action_taken, false);
});

require('node:test')('notification startup loads authoritative counts without loading history', async () => {
  const requestedUrls = [];
  const { context, badgeElement } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({
          ok: true,
          total_count: 528,
          active_count: 2,
          finished_count: 526,
        }),
      };
    },
  });
  context.state.coverLookup.drawerOpen = false;

  await context.loadCoverLookupNotificationCounts({ toast: false });

  assert.deepEqual(requestedUrls, ['/utilities/cover-lookup/tasks/counts']);
  assert.equal(context.state.coverLookup.notificationCounts.total_count, 528);
  assert.equal(badgeElement.textContent, '528');
  assert.deepEqual(context.state.coverLookup.tasks || [], []);
});

require('node:test')('targeted count hydration preserves the notification card update scope', async () => {
  const { context } = createDrawerHarness({
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        total_count: 3,
        active_count: 0,
        finished_count: 3,
      }),
    }),
  });
  const renderCalls = [];
  context.renderCoverLookupDrawer = (options) => renderCalls.push(options || {});

  await context.loadCoverLookupNotificationCounts({
    toast: false,
    taskIds: ['changed-task'],
  });

  assert.equal(renderCalls.length, 1);
  assert.deepEqual(Array.from(renderCalls[0].taskIds), ['changed-task']);
});

require('node:test')('open drawer shows a loading card until the first history response succeeds', async () => {
  let resolveRequest;
  const { context, bodyElement } = createDrawerHarness({
    fetch: () => new Promise((resolve) => {
      resolveRequest = () => resolve({
        ok: true,
        json: async () => ({ ok: true, tasks: [], total_count: 0, active_count: 0, finished_count: 0 }),
      });
    }),
  });
  context.state.coverLookup.tasksHydrated = false;

  const request = context.loadCoverLookupTasks({ toast: false });

  assert.match(bodyElement.innerHTML, /cover-lookup-task-card is-loading/);
  assert.match(bodyElement.innerHTML, /Loading notifications/);
  assert.doesNotMatch(bodyElement.innerHTML, /not looking for anything/i);

  resolveRequest();
  await request;

  assert.equal(context.state.coverLookup.tasksHydrated, true);
  assert.equal(context.state.coverLookup.tasksLoadFailed, false);
  assert.match(bodyElement.innerHTML, /not looking for anything/i);
});

require('node:test')('first history response clears loading after an unchanged active poll wins the race', async () => {
  let resolveActiveRequest;
  let resolveHistoryRequest;
  const response = () => ({
    ok: true,
    json: async () => ({ ok: true, tasks: [], total_count: 0, active_count: 0, finished_count: 0 }),
  });
  const { context, bodyElement } = createDrawerHarness({
    fetch: (url) => new Promise((resolve) => {
      if (String(url).includes('active_only=true')) resolveActiveRequest = () => resolve(response());
      else resolveHistoryRequest = () => resolve(response());
    }),
  });
  context.state.coverLookup.tasksHydrated = false;

  const historyRequest = context.loadCoverLookupTasks({ toast: false, mergeFirstPage: true });
  const activeRequest = context.loadCoverLookupTasks({ toast: false, activeOnly: true });
  resolveActiveRequest();
  await activeRequest;
  resolveHistoryRequest();
  await historyRequest;

  assert.equal(context.state.coverLookup.tasksHydrated, true);
  assert.doesNotMatch(bodyElement.innerHTML, /Loading notifications/);
  assert.match(bodyElement.innerHTML, /not looking for anything/i);
});

require('node:test')('failed first history request replaces loading card with a readable error', async () => {
  const { context, bodyElement } = createDrawerHarness({
    fetch: async () => { throw new Error('network unavailable'); },
  });
  context.state.coverLookup.tasksHydrated = false;

  await context.loadCoverLookupTasks({ toast: false });

  assert.equal(context.state.coverLookup.tasksHydrated, false);
  assert.equal(context.state.coverLookup.tasksLoadFailed, true);
  assert.match(bodyElement.innerHTML, /Could not load notifications/);
  assert.doesNotMatch(bodyElement.innerHTML, /not looking for anything/i);
});

require('node:test')('stale notification counts cannot hide a locally accepted lookup', () => {
  const { context, badgeElement } = createDrawerHarness();
  const buttonElement = context.document.getElementById('cover-lookup-drawer-button');
  context.state.coverLookup.notificationCounts = {
    total_count: 0,
    active_count: 0,
    finished_count: 0,
  };
  context.state.coverLookup.tasks = [{ id: 'accepted-task', status: 'pending' }];

  context.renderCoverLookupDrawer();

  assert.equal(badgeElement.textContent, '1');
  assert.equal(badgeElement.hidden, false);
  assert.equal(buttonElement.classList.contains('has-active-lookups'), true);
});

require('node:test')('drawer page loads 50 summaries and retains its next cursor', async () => {
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({
          ok: true,
          tasks: [{ id: 'newest', status: 'completed' }],
          next_cursor: 'page-two',
          total_count: 528,
          active_count: 0,
          finished_count: 528,
        }),
      };
    },
  });

  await context.loadCoverLookupTasks({ toast: false });

  assert.equal(requestedUrls[0], '/utilities/cover-lookup/tasks?limit=50');
  assert.equal(context.state.coverLookup.tasks[0].id, 'newest');
  assert.equal(context.state.coverLookup.tasksNextCursor, 'page-two');
});

require('node:test')('first-page refresh retains its next cursor for drawer pagination', async () => {
  const { context } = createDrawerHarness({
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        tasks: [{ id: 'newest', status: 'completed' }],
        next_cursor: 'page-two',
        total_count: 528,
        active_count: 0,
        finished_count: 528,
      }),
    }),
  });

  await context.loadCoverLookupTasks({ toast: false, mergeFirstPage: true });

  assert.equal(context.state.coverLookup.tasksNextCursor, 'page-two');
});

require('node:test')('active-only polling appends new tasks without moving loaded history', async () => {
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({
          ok: true,
          tasks: [{ id: 'active', status: 'running', progress: 25 }],
          next_cursor: null,
          total_count: 2,
          active_count: 1,
          finished_count: 1,
        }),
      };
    },
  });
  context.state.coverLookup.tasks = [{ id: 'history', status: 'completed' }];

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.equal(
    requestedUrls[0],
    '/utilities/cover-lookup/tasks?limit=50&active_only=true&task_ids=history',
  );
  assert.deepEqual(
    Array.from(context.state.coverLookup.tasks, task => task.id),
    ['history', 'active'],
  );
});

require('node:test')('active-only polling drops completed cards cleared by another client', async () => {
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({
          ok: true,
          tasks: [],
          next_cursor: null,
          total_count: 0,
          active_count: 0,
          finished_count: 0,
        }),
      };
    },
  });
  context.state.coverLookup.tasks = [{
    id: 'cleared-in-another-client',
    status: 'completed',
    notification_action_taken: true,
  }];
  context.state.coverLookup.notificationCounts = {
    total_count: 1,
    active_count: 0,
    finished_count: 1,
  };

  await context.loadCoverLookupTasksForPolling({ toast: false });

  assert.deepEqual(requestedUrls, [
    '/utilities/cover-lookup/tasks?limit=50&active_only=true&task_ids=cleared-in-another-client',
    '/utilities/cover-lookup/tasks?limit=50',
  ]);
  assert.deepEqual(Array.from(context.state.coverLookup.tasks), []);
});

require('node:test')('authoritative refresh drops a completed cross-tab deletion while an active task finishes', async () => {
  const responses = [
    {
      tasks: [],
      next_cursor: null,
      total_count: 2,
      active_count: 0,
      finished_count: 2,
    },
    {
      tasks: [
        { id: 'active-to-complete', status: 'completed' },
        { id: 'retained', status: 'completed' },
      ],
      next_cursor: null,
      total_count: 2,
      active_count: 0,
      finished_count: 2,
    },
  ];
  const { context } = createDrawerHarness({
    fetch: async () => ({
      ok: true,
      json: async () => ({ ok: true, ...responses.shift() }),
    }),
  });
  context.state.coverLookup.tasks = [
    { id: 'active-to-complete', status: 'running' },
    { id: 'deleted-in-another-client', status: 'completed' },
    { id: 'retained', status: 'completed' },
  ];
  context.state.coverLookup.notificationCounts = {
    total_count: 3,
    active_count: 1,
    finished_count: 2,
  };

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.deepEqual(
    Array.from(context.state.coverLookup.tasks, (task) => task.id),
    ['active-to-complete', 'retained'],
  );
});

require('node:test')('authoritative refresh reconciles a cross-tab deletion from a loaded later page', async () => {
  const firstPage = Array.from({ length: 50 }, (_, index) => ({
    id: `first-page-${index}`,
    status: 'completed',
  }));
  const requestedUrls = [];
  const responses = [
    { tasks: [], next_cursor: null, total_count: 51, active_count: 0, finished_count: 51 },
    { tasks: firstPage, next_cursor: 'page-two', total_count: 51, active_count: 0, finished_count: 51 },
    {
      tasks: [{ id: 'retained-page-two', status: 'completed' }],
      next_cursor: null,
      total_count: 51,
      active_count: 0,
      finished_count: 51,
    },
  ];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({ ok: true, ...responses.shift() }),
      };
    },
  });
  context.state.coverLookup.tasks = [
    { id: 'deleted-active-task', status: 'running' },
    ...firstPage,
    { id: 'deleted-page-two', status: 'completed' },
    { id: 'retained-page-two', status: 'completed' },
  ];
  context.state.coverLookup.notificationCounts = {
    total_count: 53,
    active_count: 1,
    finished_count: 52,
  };

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.equal(requestedUrls.length, 3);
  assert.match(requestedUrls[2], /cursor=page-two/);
  assert.equal(context.state.coverLookup.tasks.length, 51);
  assert.equal(context.state.coverLookup.tasks.at(-1).id, 'retained-page-two');
  assert.equal(
    context.state.coverLookup.tasks.some((task) => task.id === 'deleted-page-two'),
    false,
  );
});

require('node:test')('authoritative reconciliation retries after a later-page request fails', async () => {
  const firstPage = Array.from({ length: 50 }, (_, index) => ({
    id: `retry-first-page-${index}`,
    status: 'completed',
  }));
  const responses = [
    { data: { ok: true, tasks: [], total_count: 51, active_count: 0, finished_count: 51 } },
    { data: { ok: true, tasks: firstPage, next_cursor: 'retry-page-two', total_count: 51 } },
    { ok: false, data: { ok: false, error: 'temporary page failure' } },
    { data: { ok: true, tasks: [], total_count: 51, active_count: 0, finished_count: 51 } },
    { data: { ok: true, tasks: firstPage, next_cursor: 'retry-page-two', total_count: 51 } },
    {
      data: {
        ok: true,
        tasks: [{ id: 'retry-retained-page-two', status: 'completed' }],
        total_count: 51,
      },
    },
  ];
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      const response = responses.shift();
      return {
        ok: response.ok !== false,
        json: async () => response.data,
      };
    },
  });
  context.state.coverLookup.tasks = [
    ...firstPage,
    { id: 'retry-deleted-page-two', status: 'completed' },
    { id: 'retry-retained-page-two', status: 'completed' },
  ];
  context.state.coverLookup.notificationCounts = {
    total_count: 52,
    active_count: 0,
    finished_count: 52,
  };

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });
  assert.equal(
    context.state.coverLookup.tasks.some((task) => task.id === 'retry-deleted-page-two'),
    true,
  );

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.equal(requestedUrls.length, 6);
  assert.equal(
    context.state.coverLookup.tasks.some((task) => task.id === 'retry-deleted-page-two'),
    false,
  );
});

require('node:test')('authoritative reconciliation accumulates deletions while its retry is pending', async () => {
  const firstPage = Array.from({ length: 50 }, (_, index) => ({
    id: `pending-first-page-${index}`,
    status: 'completed',
  }));
  const responses = [
    { ok: true, data: { ok: true, tasks: [], total_count: 52, active_count: 0, finished_count: 52 } },
    { ok: false, data: { ok: false, error: 'temporary first-page failure' } },
    { ok: true, data: { ok: true, tasks: [], total_count: 51, active_count: 0, finished_count: 51 } },
    {
      ok: true,
      data: { ok: true, tasks: firstPage, next_cursor: 'pending-page-two', total_count: 51 },
    },
    {
      ok: true,
      data: {
        ok: true,
        tasks: [{ id: 'pending-retained-page-two', status: 'completed' }],
        total_count: 51,
      },
    },
  ];
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      const response = responses.shift();
      return { ok: response.ok, json: async () => response.data };
    },
  });
  context.state.coverLookup.tasks = [
    { id: 'pending-deleted-active', status: 'running' },
    ...firstPage,
    { id: 'pending-deleted-page-two', status: 'completed' },
    { id: 'pending-retained-page-two', status: 'completed' },
  ];
  context.state.coverLookup.notificationCounts = {
    total_count: 53,
    active_count: 1,
    finished_count: 52,
  };

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });
  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.equal(requestedUrls.length, 5);
  assert.equal(
    context.state.coverLookup.tasks.some((task) => task.id === 'pending-deleted-page-two'),
    false,
  );
});

require('node:test')('authoritative reconciliation includes deletions during its first-page request', async () => {
  const firstPage = Array.from({ length: 50 }, (_, index) => ({
    id: `mid-request-first-page-${index}`,
    status: 'completed',
  }));
  const responses = [
    { tasks: [], total_count: 52, active_count: 0, finished_count: 52 },
    { tasks: firstPage, next_cursor: 'mid-request-page-two', total_count: 51 },
    {
      tasks: [{ id: 'mid-request-retained-page-two', status: 'completed' }],
      total_count: 51,
    },
  ];
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return { ok: true, json: async () => ({ ok: true, ...responses.shift() }) };
    },
  });
  context.state.coverLookup.tasks = [
    { id: 'mid-request-deleted-active', status: 'running' },
    ...firstPage,
    { id: 'mid-request-deleted-page-two', status: 'completed' },
    { id: 'mid-request-retained-page-two', status: 'completed' },
  ];
  context.state.coverLookup.notificationCounts = {
    total_count: 53,
    active_count: 1,
    finished_count: 52,
  };

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.equal(requestedUrls.length, 3);
  assert.equal(
    context.state.coverLookup.tasks.some((task) => task.id === 'mid-request-deleted-page-two'),
    false,
  );
});

require('node:test')('authoritative reconciliation catches equal-count notification replacement', async () => {
  const firstPage = Array.from({ length: 50 }, (_, index) => ({
    id: `replacement-first-page-${index}`,
    status: 'completed',
  }));
  const newActive = { id: 'replacement-new-active', status: 'running' };
  const responses = [
    { tasks: [newActive], total_count: 52, active_count: 1, finished_count: 51 },
    {
      tasks: [newActive, ...firstPage.slice(0, 49)],
      next_cursor: 'replacement-page-two',
      total_count: 52,
    },
    {
      tasks: [firstPage[49], { id: 'replacement-retained-page-two', status: 'completed' }],
      total_count: 52,
    },
  ];
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return { ok: true, json: async () => ({ ok: true, ...responses.shift() }) };
    },
  });
  context.state.coverLookup.tasks = [
    ...firstPage,
    { id: 'replacement-deleted-page-two', status: 'completed' },
    { id: 'replacement-retained-page-two', status: 'completed' },
  ];
  context.state.coverLookup.notificationCounts = {
    total_count: 52,
    active_count: 0,
    finished_count: 52,
  };

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.equal(requestedUrls.length, 3);
  assert.equal(context.state.coverLookup.tasks.length, 52);
  assert.equal(
    context.state.coverLookup.tasks.some((task) => task.id === 'replacement-deleted-page-two'),
    false,
  );
});

require('node:test')('membership revision reconciles an equal-count completed notification replacement', async () => {
  const responses = [
    {
      tasks: [],
      next_cursor: null,
      total_count: 2,
      active_count: 0,
      finished_count: 2,
      membership_revision: 'membership-new',
    },
    {
      tasks: [
        { id: 'new-completed', status: 'completed' },
        { id: 'retained-completed', status: 'completed' },
      ],
      next_cursor: null,
      total_count: 2,
      active_count: 0,
      finished_count: 2,
      membership_revision: 'membership-new',
    },
  ];
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({ ok: true, ...responses.shift() }),
      };
    },
  });
  context.state.coverLookup.tasks = [
    { id: 'deleted-completed', status: 'completed' },
    { id: 'retained-completed', status: 'completed' },
  ];
  context.state.coverLookup.tasksMembershipRevision = 'membership-old';
  context.state.coverLookup.notificationCounts = {
    total_count: 2,
    active_count: 0,
    finished_count: 2,
  };

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.deepEqual(requestedUrls, [
    '/utilities/cover-lookup/tasks?limit=50&active_only=true&task_ids=deleted-completed%2Cretained-completed',
    '/utilities/cover-lookup/tasks?limit=50',
  ]);
  assert.deepEqual(
    Array.from(context.state.coverLookup.tasks, (task) => task.id),
    ['new-completed', 'retained-completed'],
  );
  assert.equal(context.state.coverLookup.tasksMembershipRevision, 'membership-new');
});

require('node:test')('count hydration preserves the membership baseline for a completed replacement', async () => {
  const responses = [
    {
      total_count: 2,
      active_count: 0,
      finished_count: 2,
      membership_revision: 'membership-old',
    },
    {
      tasks: [],
      total_count: 2,
      active_count: 0,
      finished_count: 2,
      membership_revision: 'membership-new',
    },
    {
      tasks: [
        { id: 'new-completed', status: 'completed' },
        { id: 'retained-completed', status: 'completed' },
      ],
      total_count: 2,
      active_count: 0,
      finished_count: 2,
      membership_revision: 'membership-new',
    },
  ];
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({ ok: true, ...responses.shift() }),
      };
    },
  });
  context.state.coverLookup.tasks = [
    { id: 'deleted-completed', status: 'completed' },
    { id: 'retained-completed', status: 'completed' },
  ];

  await context.loadCoverLookupNotificationCounts({ toast: false });
  await context.loadCoverLookupTasksForPolling({ toast: false });

  assert.deepEqual(requestedUrls, [
    '/utilities/cover-lookup/tasks/counts',
    '/utilities/cover-lookup/tasks?limit=50&active_only=true&task_ids=deleted-completed%2Cretained-completed',
    '/utilities/cover-lookup/tasks?limit=50',
  ]);
  assert.deepEqual(
    Array.from(context.state.coverLookup.tasks, (task) => task.id),
    ['new-completed', 'retained-completed'],
  );
});

require('node:test')('positive-net notification additions cannot conceal a deletion', async () => {
  const responses = [
    {
      total_count: 2,
      active_count: 0,
      finished_count: 2,
      membership_revision: 'membership-old',
    },
    {
      tasks: [{ id: 'new-active', status: 'running' }],
      total_count: 3,
      active_count: 1,
      finished_count: 2,
      membership_revision: 'membership-new',
    },
    {
      tasks: [
        { id: 'new-active', status: 'running' },
        { id: 'new-completed', status: 'completed' },
        { id: 'retained-completed', status: 'completed' },
      ],
      total_count: 3,
      active_count: 1,
      finished_count: 2,
      membership_revision: 'membership-new',
    },
  ];
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({ ok: true, ...responses.shift() }),
      };
    },
  });
  context.state.coverLookup.tasks = [
    { id: 'deleted-completed', status: 'completed' },
    { id: 'retained-completed', status: 'completed' },
  ];

  await context.loadCoverLookupNotificationCounts({ toast: false });
  await context.loadCoverLookupTasksForPolling({ toast: false });

  assert.deepEqual(requestedUrls, [
    '/utilities/cover-lookup/tasks/counts',
    '/utilities/cover-lookup/tasks?limit=50&active_only=true&task_ids=deleted-completed%2Cretained-completed',
    '/utilities/cover-lookup/tasks?limit=50',
  ]);
  assert.deepEqual(
    Array.from(context.state.coverLookup.tasks, (task) => task.id),
    ['new-active', 'new-completed', 'retained-completed'],
  );
});

require('node:test')('membership revision reconciles a completed replacement from a loaded later page', async () => {
  const firstPage = Array.from({ length: 50 }, (_, index) => ({
    id: `terminal-first-page-${index}`,
    status: 'completed',
  }));
  const responses = [
    {
      tasks: [],
      next_cursor: null,
      total_count: 52,
      active_count: 0,
      finished_count: 52,
      membership_revision: 'membership-new',
    },
    {
      tasks: [
        { id: 'new-completed', status: 'completed' },
        ...firstPage.slice(0, 49),
      ],
      next_cursor: 'terminal-page-two',
      total_count: 52,
      membership_revision: 'membership-new',
    },
    {
      tasks: [
        firstPage[49],
        { id: 'retained-page-two', status: 'completed' },
      ],
      next_cursor: null,
      total_count: 52,
      membership_revision: 'membership-new',
    },
  ];
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({ ok: true, ...responses.shift() }),
      };
    },
  });
  context.state.coverLookup.tasks = [
    ...firstPage,
    { id: 'deleted-page-two', status: 'completed' },
    { id: 'retained-page-two', status: 'completed' },
  ];
  context.state.coverLookup.tasksMembershipRevision = 'membership-old';
  context.state.coverLookup.notificationCounts = {
    total_count: 52,
    active_count: 0,
    finished_count: 52,
  };

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.equal(requestedUrls.length, 3);
  assert.match(requestedUrls[2], /cursor=terminal-page-two/);
  assert.equal(context.state.coverLookup.tasks.length, 52);
  assert.equal(
    context.state.coverLookup.tasks.some((task) => task.id === 'deleted-page-two'),
    false,
  );
});

require('node:test')('later-page loading cannot hide an equal-count completed replacement', async () => {
  const responses = [
    {
      tasks: [{ id: 'older-completed', status: 'completed' }],
      next_cursor: null,
      total_count: 3,
      active_count: 0,
      finished_count: 3,
      membership_revision: 'membership-new',
    },
    {
      tasks: [
        { id: 'new-completed', status: 'completed' },
        { id: 'retained-completed', status: 'completed' },
        { id: 'older-completed', status: 'completed' },
      ],
      next_cursor: null,
      total_count: 3,
      active_count: 0,
      finished_count: 3,
      membership_revision: 'membership-new',
    },
  ];
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        json: async () => ({ ok: true, ...responses.shift() }),
      };
    },
  });
  context.state.coverLookup.tasks = [
    { id: 'deleted-completed', status: 'completed' },
    { id: 'retained-completed', status: 'completed' },
  ];
  context.state.coverLookup.tasksNextCursor = 'page-two';
  context.state.coverLookup.tasksMembershipRevision = 'membership-old';
  context.state.coverLookup.notificationCounts = {
    total_count: 3,
    active_count: 0,
    finished_count: 3,
  };

  await context.loadCoverLookupTasks({ toast: false, append: true });

  assert.deepEqual(requestedUrls, [
    '/utilities/cover-lookup/tasks?limit=50&cursor=page-two',
    '/utilities/cover-lookup/tasks?limit=50',
  ]);
  assert.deepEqual(
    Array.from(context.state.coverLookup.tasks, (task) => task.id),
    ['new-completed', 'retained-completed', 'older-completed'],
  );
});

require('node:test')('count-only polling preserves loaded history after a known card was removed', async () => {
  const history = Array.from({ length: 528 }, (_, index) => ({
    id: `history-${String(index + 1).padStart(4, '0')}`,
    status: 'completed',
  }));
  const requestedUrls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      if (String(url).includes('active_only=true')) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            tasks: [],
            next_cursor: null,
            total_count: 528,
            active_count: 0,
            finished_count: 528,
          }),
        };
      }
      return {
        ok: true,
        json: async () => ({
          ok: true,
          tasks: history.slice(0, 50),
          next_cursor: 'page-two',
          total_count: 528,
          active_count: 0,
          finished_count: 528,
        }),
      };
    },
  });
  context.state.coverLookup.tasks = [...history];
  context.state.coverLookup.notificationCounts = {
    total_count: 529,
    active_count: 0,
    finished_count: 528,
  };

  await context.loadCoverLookupTasksForPolling({ toast: false });

  assert.deepEqual(requestedUrls, [
    `/utilities/cover-lookup/tasks?limit=50&active_only=true&task_ids=${encodeURIComponent(
      history.slice(0, 60).map((task) => task.id).join(','),
    )}`,
    '/utilities/cover-lookup/tasks?limit=50',
  ]);
  assert.equal(context.state.coverLookup.tasks.length, 528);
  assert.equal(context.state.coverLookup.tasks[259].id, 'history-0260');
  assert.equal(context.state.coverLookup.tasksNextCursor, 'page-two');
});

require('node:test')('active polling never removes a card before its terminal first-page refresh', async () => {
  const history = Array.from({ length: 60 }, (_, index) => ({
    id: `history-${String(index + 1).padStart(2, '0')}`,
    status: 'completed',
  }));
  const transitioningTask = { id: 'transitioning-task', status: 'running' };
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      if (String(url).includes('active_only=true')) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            tasks: [],
            next_cursor: null,
            total_count: 61,
            active_count: 0,
            finished_count: 61,
          }),
        };
      }
      return {
        ok: true,
        json: async () => ({
          ok: true,
          tasks: [{ ...transitioningTask, status: 'completed' }, ...history.slice(0, 49)],
          next_cursor: 'page-two',
          total_count: 61,
          active_count: 0,
          finished_count: 61,
        }),
      };
    },
  });
  context.state.coverLookup.tasks = [...history, transitioningTask];
  context.state.coverLookup.notificationCounts = {
    total_count: 61,
    active_count: 1,
    finished_count: 60,
  };
  const renderedTaskStates = [];
  context.renderCoverLookupDrawer = () => {
    renderedTaskStates.push(context.state.coverLookup.tasks.map((task) => ({
      id: task.id,
      status: task.status,
    })));
  };

  await context.loadCoverLookupTasksForPolling({ toast: false });

  assert.ok(renderedTaskStates.length >= 1);
  assert.equal(
    renderedTaskStates.every((tasks) => tasks.some((task) => task.id === transitioningTask.id)),
    true,
    'a card must remain mounted while polling learns its terminal state',
  );
  assert.equal(
    context.state.coverLookup.tasks.find((task) => task.id === transitioningTask.id)?.status,
    'completed',
  );
});

require('node:test')('active-only polling refreshes the modal when partial candidates advance', async () => {
  let galleryRefreshes = 0;
  let pollCount = 0;
  const { context } = createDrawerHarness({
    fetch: async () => {
      pollCount += 1;
      return {
        ok: true,
        json: async () => ({
          ok: true,
          tasks: [{
            id: 'active',
            status: 'running',
            progress: 62,
            possible_match_count: 1,
            candidate_updated_at: pollCount === 1
              ? '2026-10-23T13:07:20.000Z'
              : '2026-10-23T13:07:23.563Z',
          }],
          next_cursor: null,
          total_count: 1,
          active_count: 1,
          finished_count: 0,
        }),
      };
    },
  });
  context.state.coverLookup.modal.taskId = 'active';
  context.state.coverLookup.modal.candidateSnapshot = {
    search_generation: 'active',
    updated_at: '2026-10-23T13:07:20.000Z',
    candidates: [{ id: 'existing', art_kind: 'cover' }],
  };
  context.refreshCoverLookupGallery = async () => { galleryRefreshes += 1; };

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });
  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.equal(galleryRefreshes, 1);
});

require('node:test')('active-only polling preserves full task fields omitted by compact summaries', async () => {
  const { context } = createDrawerHarness({
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        tasks: [{ id: 'active', status: 'running', progress: 62 }],
        next_cursor: null,
        total_count: 1,
        active_count: 1,
        finished_count: 0,
      }),
    }),
  });
  context.state.coverLookup.tasks = [{
    id: 'active',
    status: 'running',
    progress: 50,
    manual_urls: ['https://covers.example/manual-front.jpg'],
  }];

  await context.loadCoverLookupTasks({ toast: false, activeOnly: true });

  assert.deepEqual(
    context.state.coverLookup.tasks[0].manual_urls,
    ['https://covers.example/manual-front.jpg'],
  );
  assert.equal(context.state.coverLookup.tasks[0].progress, 62);
});

require('node:test')('gallery lookup reuses its notification when manual URLs are cleared', async () => {
  class TestButton {
    setAttribute(name, value) { this[name] = String(value); }
    constructor() {
      this.hidden = false;
      this.disabled = false;
    }
  }
  const album = {
    album_artist: 'Synthetic Cover Artist',
    name: 'Manual Lookup Album',
    tracks: [{ path: 'C:/music/manual/01.flac' }],
  };
  const manualUrlInput = { value: 'https://covers.example/manual-front.jpg' };
  const requestBodies = [];
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
    fetch: async (_url, options = {}) => {
      requestBodies.push(JSON.parse(options.body));
      return {
        ok: true,
        json: async () => ({
          ok: true,
          task: { id: requestBodies.at(-1).task_id || 'fresh-generation', status: 'pending' },
        }),
      };
    },
    document: {
      body: { classList: { add: () => {} } },
      getElementById: (id) => ({
        'cover-lookup-modal': { hidden: false },
        'cover-lookup-save-remote-button': new TestButton(),
        'cover-lookup-pasted-urls': manualUrlInput,
      }[id] || null),
    },
  });
  context.state.coverLookup.tasks = [{
    id: 'completed-manual-generation',
    status: 'completed',
    manual_urls: ['https://covers.example/manual-front.jpg'],
  }];
  context.state.coverLookup.modal.album = album;
  context.state.coverLookup.modal.taskId = 'completed-manual-generation';
  context.renderCoverLookupModal = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.ensureCoverLookupPolling = () => {};

  await context.startCoverLookupForAlbum(album);
  manualUrlInput.value = '';
  context.state.coverLookup.modal.manualUrlText = '';
  context.state.coverLookup.modal.taskId = 'completed-manual-generation';
  context.state.coverLookup.tasks = [{
    id: 'completed-manual-generation',
    status: 'completed',
    manual_urls: ['https://covers.example/manual-front.jpg'],
  }];
  await context.startCoverLookupForAlbum(album);

  assert.equal(requestBodies[0].task_id, 'completed-manual-generation');
  assert.equal(requestBodies[1].task_id, 'completed-manual-generation');
});

require('node:test')('repeated explicit manual lookup finds the matching terminal album task after another album opens', async () => {
  class TestButton {
    setAttribute(name, value) { this[name] = String(value); }
    constructor() {
      this.hidden = false;
      this.disabled = false;
    }
  }
  const album = {
    album_artist: 'Synthetic Cover Artist',
    name: 'Manual Lookup Album',
    year: 2026,
    tracks: [{ path: 'C:/music/manual/01.flac' }],
  };
  const manualUrls = ['https://covers.example/manual-front.jpg'];
  let requestBody;
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
    fetch: async (_url, options = {}) => {
      requestBody = JSON.parse(options.body);
      return {
        ok: true,
        json: async () => ({ ok: true, task: { id: requestBody.task_id, status: 'pending' } }),
      };
    },
    document: {
      body: { classList: { add: () => {} } },
      getElementById: (id) => ({
        'cover-lookup-modal': { hidden: false },
        'cover-lookup-save-remote-button': new TestButton(),
        'cover-lookup-pasted-urls': { value: manualUrls[0] },
      }[id] || null),
    },
  });
  context.state.coverLookup.tasks = [
    {
      id: 'matching-terminal-generation',
      status: 'completed',
      manual_urls: manualUrls,
      album_payload: album,
    },
    {
      id: 'other-album-generation',
      status: 'completed',
      manual_urls: manualUrls,
      album_payload: {
        album_artist: 'Other Artist',
        name: 'Other Album',
        tracks: [{ path: 'C:/music/other/01.flac' }],
      },
    },
  ];
  context.state.coverLookup.modal.album = album;
  context.state.coverLookup.modal.taskId = 'other-album-generation';
  context.renderCoverLookupModal = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.ensureCoverLookupPolling = () => {};

  await context.startCoverLookupForAlbum(album);

  assert.equal(requestBody.task_id, 'matching-terminal-generation');
  assert.deepEqual(Array.from(context.state.coverLookup.tasks, task => task.id), [
    'matching-terminal-generation',
    'other-album-generation',
  ]);
});

require('node:test')('a new search card is listed first, where the server lists it, so it shows at once', async () => {
  const album = { album_artist: 'Artist', name: 'New Album', tracks: [{ path: 'C:/music/new/01.flac' }] };
  const context = loadHelper({
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
    fetch: async () => ({ ok: true, json: async () => ({ ok: true, task: { id: 'brand-new', status: 'pending' } }) }),
  });
  context.state.coverLookup.tasks = Array.from({ length: 25 }, (_, index) => ({
    id: `older-${index}`, status: 'completed', album_payload: { name: `Older ${index}`, tracks: [{ path: `C:/music/o${index}.flac` }] },
  }));
  context.renderCoverLookupModal = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.loadCoverLookupTasks = async () => {};

  await context.startCoverLookupForAlbum(album, { backgroundOnly: true });

  assert.equal(context.state.coverLookup.tasks[0].id, 'brand-new');
  assert.equal(context.state.coverLookup.tasks.length, 26);
});

require('node:test')('gallery notification reuse follows album ownership rather than manual URLs or internal jobs', () => {
  const context = loadHelper();
  const album = { album_artist: 'Artist', name: 'Album', tracks: [{ path: 'C:/music/album/01.flac' }] };
  context.state.coverLookup.tasks = [
    { id: 'internal-save', internal: true, status: 'completed', album_payload: album },
    { id: 'other-album', status: 'completed', album_payload: { ...album, tracks: [{ path: 'C:/music/other/01.flac' }] } },
    { id: 'album-notification', status: 'completed', album_payload: album, manual_urls: ['https://example.com/old.jpg'] },
  ];
  context.state.coverLookup.modal.taskId = 'other-album';
  assert.equal(context.reusableCoverLookupTaskId(album), 'album-notification');
  context.state.coverLookup.tasks.pop();
  assert.equal(context.reusableCoverLookupTaskId(album), '');
});

require('node:test')('active-only polling refreshes the first page when a running task disappears', async () => {
  const requestedUrls = [];
  let statusAtGalleryRefresh = '';
  const { context } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      if (String(url).includes('active_only=true')) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            tasks: [],
            next_cursor: null,
            total_count: 1,
            active_count: 0,
            finished_count: 1,
          }),
        };
      }
      return {
        ok: true,
        json: async () => ({
          ok: true,
          tasks: [{
            id: 'finished',
            status: 'completed',
            possible_match_count: 4,
          }],
          next_cursor: null,
          total_count: 1,
          active_count: 0,
          finished_count: 1,
        }),
      };
    },
  });
  context.state.coverLookup.tasks = [
    { id: 'finished', status: 'running', progress_label: 'Searching...' },
    { id: 'history', status: 'completed' },
  ];
  context.state.coverLookup.modal.taskId = 'finished';
  context.state.coverLookup.modal.statusText = 'Searching...';
  context.refreshCoverLookupGallery = async () => {
    statusAtGalleryRefresh = context.state.coverLookup.modal.statusText;
  };

  await context.loadCoverLookupTasksForPolling({ toast: false });

  assert.deepEqual(requestedUrls, [
    '/utilities/cover-lookup/tasks?limit=50&active_only=true&task_ids=history',
    '/utilities/cover-lookup/tasks?limit=50',
  ]);
  assert.equal(context.state.coverLookup.tasks[0].status, 'completed');
  assert.deepEqual(Array.from(context.state.coverLookup.tasks, task => task.id), ['finished', 'history']);
  assert.equal(
    statusAtGalleryRefresh,
    'Searching...',
    'terminal summary must not publish completion before its counted candidates hydrate',
  );
});

require('node:test')('authoritative refresh removes a deleted active task without dropping loaded history', async () => {
  const requestedUrls = [];
  const firstPageSurvivor = { id: 'first-page-survivor', status: 'completed' };
  const loadedHistory = Array.from({ length: 527 }, (_, index) => ({
    id: `loaded-history-${index}`,
    status: 'completed',
  }));
  const { context, badgeElement } = createDrawerHarness({
    fetch: async (url) => {
      requestedUrls.push(String(url));
      if (String(url).includes('active_only=true')) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            tasks: [],
            next_cursor: null,
            total_count: 528,
            active_count: 0,
            finished_count: 528,
          }),
        };
      }
      return {
        ok: true,
        json: async () => ({
          ok: true,
          tasks: [firstPageSurvivor],
          next_cursor: 'page-two',
          total_count: 528,
          active_count: 0,
          finished_count: 528,
        }),
      };
    },
  });
  context.state.coverLookup.tasks = [
    { id: 'deleted-active', status: 'running' },
    firstPageSurvivor,
    ...loadedHistory,
  ];
  context.state.coverLookup.notificationCounts = {
    total_count: 529,
    active_count: 1,
    finished_count: 528,
  };

  await context.loadCoverLookupTasksForPolling({ toast: false });

  assert.deepEqual(requestedUrls, [
    `/utilities/cover-lookup/tasks?limit=50&active_only=true&task_ids=${encodeURIComponent([
      firstPageSurvivor.id,
      ...loadedHistory.slice(0, 58).map((task) => task.id),
    ].join(','))}`,
    '/utilities/cover-lookup/tasks?limit=50',
  ]);
  assert.deepEqual(
    Array.from(context.state.coverLookup.tasks.slice(0, 3), task => task.id),
    ['first-page-survivor', 'loaded-history-0', 'loaded-history-1'],
  );
  assert.equal(context.state.coverLookup.tasks.length, 528);
  assert.equal(context.state.coverLookup.tasks[1], loadedHistory[0]);
  assert.equal(context.state.coverLookup.tasks.at(-1), loadedHistory.at(-1));
  assert.equal(context.state.coverLookup.tasksNextCursor, 'page-two');
  assert.equal(badgeElement.textContent, '528');
});

require('node:test')('terminal gallery payload waits for its counted candidates before publishing completion', () => {
  const context = loadHelper();
  context.renderCoverLookupModal = () => {};
  context.state.coverLookup.modal = {
    album: { tracks: [{ path: 'C:/music/terminal/01.flac' }] },
    taskId: 'terminal-generation',
    statusText: 'Searching...',
    statusTone: 'neutral',
    possibleMatches: [],
    selectedRemoteId: '',
  };

  context.applyCoverLookupGalleryPayload({
    local_covers: [],
    other_art: [],
    task: {
      id: 'terminal-generation',
      status: 'completed',
      progress_label: 'Completed',
      possible_match_count: 2,
      possible_matches: [],
    },
    candidate_snapshot: {
      search_generation: 'terminal-generation',
      status: 'completed',
      candidates: [],
    },
  });

  assert.equal(context.state.coverLookup.modal.statusText, 'Searching...');

  context.applyCoverLookupGalleryPayload({
    local_covers: [],
    other_art: [],
    task: {
      id: 'terminal-generation',
      status: 'completed',
      progress_label: 'Completed',
      possible_match_count: 2,
      possible_matches: [
        { id: 'accepted-a', art_kind: 'cover', url: 'https://images.example/a.jpg' },
        { id: 'accepted-b', art_kind: 'cover', url: 'https://images.example/b.jpg' },
      ],
    },
    candidate_snapshot: {
      search_generation: 'terminal-generation',
      status: 'completed',
      candidates: [
        { id: 'accepted-a', art_kind: 'cover', url: 'https://images.example/a.jpg' },
        { id: 'accepted-b', art_kind: 'cover', url: 'https://images.example/b.jpg' },
      ],
    },
  });

  assert.equal(context.state.coverLookup.modal.statusText, 'Completed');
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, ({ id }) => id),
    ['accepted-a', 'accepted-b'],
  );
});

require('node:test')('terminal gallery payload completes after its candidate revision hydrates even when filtering reduces the visible count', () => {
  const context = loadHelper();
  context.renderCoverLookupModal = () => {};
  context.window.AlbumHavenCapabilities = {
    allowsCoverCandidate: candidate => candidate.source !== 'blocked-provider',
  };
  context.state.coverLookup.modal = {
    album: { tracks: [{ path: 'C:/music/terminal/01.flac' }] },
    taskId: 'filtered-terminal-generation',
    statusText: 'Searching...',
    statusTone: 'neutral',
    possibleMatches: [],
    selectedRemoteId: '',
  };

  context.applyCoverLookupGalleryPayload({
    local_covers: [],
    other_art: [],
    task: {
      id: 'filtered-terminal-generation',
      status: 'completed',
      progress_label: 'Completed',
      possible_match_count: 3,
      possible_matches: [],
    },
    candidate_snapshot: {
      search_generation: 'filtered-terminal-generation',
      status: 'completed',
      revision: 4,
      candidates: [
        { id: 'accepted', source: 'discogs', art_kind: 'cover', url: 'https://images.example/accepted.jpg' },
        { id: 'duplicate', source: 'discogs', art_kind: 'cover', url: 'https://images.example/accepted.jpg' },
        { id: 'blocked', source: 'blocked-provider', art_kind: 'cover', url: 'https://images.example/blocked.jpg' },
      ],
    },
  });

  assert.equal(context.state.coverLookup.modal.statusText, 'Completed');
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, ({ id }) => id),
    ['accepted'],
  );
});

require('node:test')('notification history prefetches within two visible drawer heights', async () => {
  let fetchCount = 0;
  const { context, bodyElement } = createDrawerHarness({
    fetch: async () => {
      fetchCount += 1;
      return {
        ok: true,
        json: async () => ({ ok: true, tasks: [], next_cursor: null }),
      };
    },
  });
  Object.assign(bodyElement, { scrollTop: 800, clientHeight: 500, scrollHeight: 2_000 });
  Object.assign(context.state.coverLookup, {
    tasks: [{ id: 'newest', status: 'completed' }],
    tasksNextCursor: 'page-two',
  });

  await context.handleCoverLookupDrawerScroll({ currentTarget: bodyElement });

  assert.equal(fetchCount, 1);
});

require('node:test')('notification history mounts no more than 60 cards with two spacers', () => {
  const { context, bodyElement } = createDrawerHarness();
  bodyElement.scrollTop = 0;
  bodyElement.clientHeight = 600;
  context.state.coverLookup.tasks = Array.from({ length: 528 }, (_, index) => ({
    id: `task-${index}`,
    status: 'completed',
    artist: `Artist ${index}`,
    album: `Album ${index}`,
  }));

  for (const scrollTop of [0, 12_000, 38_000]) {
    bodyElement.scrollTop = scrollTop;
    context.renderCoverLookupDrawer({ preserveInteraction: false });
    assert.equal((bodyElement.innerHTML.match(/class="cover-lookup-task-card /g) || []).length, 60);
    assert.equal((bodyElement.innerHTML.match(/class="cover-lookup-task-spacer"/g) || []).length, 2);
  }
});

require('node:test')('notification virtualization keeps one fixed row geometry while swiping', () => {
  const { context, bodyElement } = createDrawerHarness();
  const drawerCss = fs.readFileSync(path.join(
    __dirname,
    '../../../music_app/static/css/runtime/cover-lookup-drawer-and-related.css',
  ), 'utf8');
  context.state.coverLookup.tasks = Array.from({ length: 120 }, (_, index) => ({
    id: `task-${index}`,
    status: 'completed',
    artist: 'Artist',
    album: `Album ${index}`,
  }));
  context.state.coverLookup.taskEstimatedHeight = 140;
  bodyElement.innerHTML = '<div>previous cards</div>';
  bodyElement.scrollTop = 4000;

  context.renderCoverLookupDrawer({ preserveInteraction: false });

  assert.match(bodyElement.innerHTML, /cover-lookup-task-spacer[^>]+height:2976px/);
  const drawerBodyGaps = Array.from(
    drawerCss.matchAll(/\.cover-lookup-drawer-body\s*\{([^}]*)\}/gs),
    match => match[1].match(/gap:\s*([^;]+);/)?.[1]?.trim(),
  ).filter(Boolean);
  assert.equal(drawerBodyGaps.at(-1), '0', 'the final drawer-body rule must not add virtualized spacing');
  assert.match(drawerCss, /\.cover-lookup-task-card\s*\{[^}]*margin-bottom:\s*10px;/s);
  assert.match(drawerCss, /\.cover-lookup-task-card\s*\{[^}]*height:\s*86px;/s);
  assert.equal(context.state.coverLookup.taskEstimatedHeight, 140);
});

require('node:test')('closing the notification drawer unmounts cards while retaining task summaries', () => {
  const { context, bodyElement } = createDrawerHarness();
  Object.assign(context.state.coverLookup, {
    drawerOpen: true,
    tasks: [{ id: 'completed-task', status: 'completed', artist: 'Artist', album: 'Album' }],
  });
  context.renderCoverLookupDrawer({ preserveInteraction: false });
  assert.match(bodyElement.innerHTML, /class="cover-lookup-task-card /);

  context.state.coverLookup.drawerOpen = false;
  context.renderCoverLookupDrawer({ preserveInteraction: false });

  assert.equal(bodyElement.innerHTML, '');
  assert.equal(context.state.coverLookup.tasks.length, 1);
});

require('node:test')('approaching drawer end serializes the next page request', async () => {
  let resolveRequest;
  let fetchCount = 0;
  const response = {
    ok: true,
    json: async () => ({
      ok: true,
      tasks: [{ id: 'older', status: 'completed' }],
      next_cursor: null,
      total_count: 51,
      active_count: 0,
      finished_count: 51,
    }),
  };
  const { context, bodyElement } = createDrawerHarness({
    fetch: () => {
      fetchCount += 1;
      return new Promise((resolve) => {
        resolveRequest = () => resolve(response);
      });
    },
  });
  Object.assign(bodyElement, { scrollTop: 500, clientHeight: 500, scrollHeight: 1_100 });
  Object.assign(context.state.coverLookup, {
    tasks: [{ id: 'newest', status: 'completed' }],
    tasksNextCursor: 'page-two',
  });

  const first = context.handleCoverLookupDrawerScroll({ currentTarget: bodyElement });
  const overlapping = context.handleCoverLookupDrawerScroll({ currentTarget: bodyElement });
  assert.equal(fetchCount, 1);
  resolveRequest();
  await Promise.all([first, overlapping]);
  assert.deepEqual(Array.from(context.state.coverLookup.tasks, task => task.id), ['newest', 'older']);
});

;(async () => {
  let resolveFirstRequest;
  let fetchCount = 0;
  const response = { ok: true, json: async () => ({ ok: true, tasks: [] }) };
  const { context } = createDrawerHarness({
    fetch: () => {
      fetchCount += 1;
      if (fetchCount === 1) {
        return new Promise((resolve) => {
          resolveFirstRequest = resolve;
        });
      }
      return Promise.resolve(response);
    },
  });

  const firstLoad = context.loadCoverLookupTasksForPolling({ toast: false });
  const overlappingLoad = context.loadCoverLookupTasksForPolling({ toast: false });
  assert.equal(fetchCount, 1, 'polling must not start a second task-list request while one is in flight');
  resolveFirstRequest(response);
  await Promise.all([firstLoad, overlappingLoad]);

  await context.loadCoverLookupTasksForPolling({ toast: false });
  assert.equal(fetchCount, 2, 'polling resumes after the prior request settles');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

require('node:test')('closing cover lookup releases hidden candidate images and polling state', () => {
  class TestButton { setAttribute(name, value) { this[name] = String(value); } }
  const overlay = { hidden: false };
  const modalBody = { innerHTML: '<img src="https://images.example/large-cover.jpg">' };
  const drawerBody = { scrollTop: 0 };
  const saveButton = new TestButton();
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    window: { requestAnimationFrame: (callback) => callback() },
    document: {
      body: { classList: { remove() {} } },
      getElementById: (id) => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-modal-body': modalBody,
        'cover-lookup-save-remote-button': saveButton,
        'cover-lookup-drawer-body': drawerBody,
        'track-modal': { hidden: true },
        'utility-modal': { hidden: true },
      }[id] || null),
    },
  });
  Object.assign(context.state.coverLookup.modal, {
    album: { name: 'Large album' },
    taskId: 'completed-task',
    localCovers: [{ candidate_cover_ref: 'C:/Music/cover.jpg' }],
    otherArt: [{ candidate_cover_ref: 'C:/Music/booklet.jpg' }],
    possibleMatches: [{ id: 'remote-cover', url: 'https://images.example/large-cover.jpg' }],
    candidateSnapshot: { search_generation: 'completed-task', candidates: [{ id: 'remote-cover' }] },
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.drawerOpen = true;
  context.state.coverLookup.drawerScrollTop = 71;

  context.closeCoverLookupModal();

  assert.equal(overlay.hidden, true);
  assert.equal(modalBody.innerHTML, '');
  assert.equal(context.state.coverLookup.modal.album, null);
  assert.equal(context.state.coverLookup.modal.taskId, '');
  assert.equal(context.state.coverLookup.modal.localCovers.length, 0);
  assert.equal(context.state.coverLookup.modal.otherArt.length, 0);
  assert.equal(context.state.coverLookup.modal.possibleMatches.length, 0);
  assert.equal(context.state.coverLookup.modal.candidateSnapshot, null);
  assert.equal(drawerBody.scrollTop, 71);
});

(async () => {
  for (const clearAll of [false, true]) {
    let resolveFetch;
    const { context, bodyElement } = createDrawerHarness({
      fetch: () => new Promise((resolve) => { resolveFetch = resolve; }),
      console: { error: () => {} },
    });
    context.state.coverLookup.tasks = [{
      id: 'rollback-task', status: 'completed', artist: 'Artist', album: 'Restored Album',
      notification_action_taken: true,
    }];
    context.renderCoverLookupDrawer();
    context.hasActiveCoverLookupDrawerAction = () => true;
    context.hasActiveCoverLookupDrawerTextSelection = () => true;
    const pending = clearAll
      ? context.clearCompletedCoverLookupTasks()
      : context.clearCoverLookupTaskNotification('rollback-task');
    assert.match(
      bodyElement.innerHTML,
      clearAll ? /Restored Album/ : /not looking for anything at the moment/i,
    );
    resolveFetch({ ok: false, json: async () => ({ ok: false, error: 'Delete failed' }) });
    await pending;
    assert.equal(context.state.coverLookup.tasks[0].id, 'rollback-task');
    assert.match(bodyElement.innerHTML, /Restored Album/);
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

{
  const image = { removeCalled: 0, remove() { this.removeCalled += 1; } };
  const placeholder = { className: '', setAttribute() {} };
  const visual = {
    classList: { add() {} },
    querySelector(selector) {
      if (selector === 'img') return image;
      if (selector === '.cover-placeholder') return null;
      return null;
    },
    appendChild(node) { this.appended = node; },
    setAttribute(name, value) { this[name] = value; },
  };
  const trackModal = { hidden: false };
  const context = loadHelper({
    document: {
      getElementById: (id) => (id === 'track-modal' ? trackModal : null),
      querySelector: (selector) => (
        selector === '#track-modal-cover .track-modal-cover-visual' ? visual : null
      ),
      createElement: () => placeholder,
    },
    getAlbumTrackPaths: (album) => album?.tracks?.map((track) => track.path) || [],
  });
  context.state.modalReleases = [{ tracks: [{ path: 'C:/music/Kaipa/01.mp3' }] }];
  context.state.modalReleaseIndex = 0;

  assert.equal(context.markTrackModalCoverTransitionPending({
    tracks: [{ path: 'C:/music/Kaipa/01.mp3' }],
  }), true);
  assert.equal(image.removeCalled, 0);
  assert.equal(visual.appended, undefined);
  assert.equal(visual['aria-busy'], 'true');
  assert.equal(placeholder.className, '');
  assert.equal(context.markTrackModalCoverTransitionPending({
    tracks: [{ path: 'C:/music/Other/01.mp3' }],
  }), false);

  // UI-2 (owner, 11-10): with the chosen picture's preview at hand, Album Details shows it at once instead of an
  // empty box until the save finishes.
  const shown = {
    removeCalled: 0, remove() { this.removeCalled += 1; }, src: '/cover?path=old.jpg',
    attributes: { 'data-production-cover-src': '/cover?path=old.jpg' }, setAttribute(name, value) { this.attributes[name] = value; },
  };
  image.removeCalled = 0;
  visual.querySelector = (selector) => (selector === 'img' ? shown : null);
  const poorArtAlert = { removeCalled: 0, remove() { this.removeCalled += 1; } };
  trackModal.querySelectorAll = (selector) => (selector === '.album-details-art-quality-alert' ? [poorArtAlert] : []);
  assert.equal(context.markTrackModalCoverTransitionPending(
    { tracks: [{ path: 'C:/music/Kaipa/01.mp3' }] },
    '/cover?path=new.jpg&size=480',
  ), true);
  assert.equal(shown.src, '/cover?path=new.jpg&size=480');
  // FTC-COVERS-063: the image names the picture it shows, never the replaced cover.
  assert.equal(shown.attributes['data-production-cover-src'], '/cover?path=new.jpg&size=480');
  assert.equal(shown.removeCalled, 0);
  // FTC-COVERS-032: the poor-art alert goes with the replaced cover; the saved album's render shows it again
  // only when the chosen picture is poor too.
  assert.equal(poorArtAlert.removeCalled, 1);
}

{
  const {
    context,
    bodyElement,
  } = createDrawerHarness();
  const anchorNode = {};
  const focusNode = {};
  let currentHtml = '<div class="cover-lookup-task-title">Selected notification</div>';
  let bodyWriteCount = 0;
  Object.defineProperty(bodyElement, 'innerHTML', {
    configurable: true,
    get: () => currentHtml,
    set: (value) => {
      bodyWriteCount += 1;
      currentHtml = value;
    },
  });
  bodyElement.contains = (node) => node === anchorNode || node === focusNode;
  const selection = {
    anchorNode,
    focusNode,
    isCollapsed: false,
    rangeCount: 1,
  };
  context.window.getSelection = () => selection;
  context.state.coverLookup.tasks = [{
    id: 'completed-task',
    status: 'completed',
    artist: 'Mastodon',
    album: 'Crack The Skye',
    year: 2009,
  }];

  assert.equal(
    context.hasActiveCoverLookupDrawerTextSelection(bodyElement),
    true,
  );
  context.renderCoverLookupDrawer();
  assert.equal(
    bodyWriteCount,
    0,
    'poll-driven drawer rendering must not replace text while the user is selecting it',
  );
  assert.match(currentHtml, /Selected notification/);

  selection.isCollapsed = true;
  context.renderCoverLookupDrawer();
  assert.equal(bodyWriteCount, 1);
  assert.match(currentHtml, /Crack The Skye/);
}

{
  const taskOpen = {};
  const anchorParent = {
    closest: (selector) => (selector === '.cover-lookup-task-open' ? taskOpen : null),
  };
  const focusParent = {
    closest: (selector) => (selector === '.cover-lookup-task-open' ? taskOpen : null),
  };
  const selection = {
    anchorNode: { parentElement: anchorParent },
    focusNode: { parentElement: focusParent },
    isCollapsed: false,
    rangeCount: 1,
    toString: () => 'COVER ART LOOK UP\nMetallica - Kill Em All - 1983\nCompleted\nElapsed 1s',
  };
  let prevented = 0;
  const clipboardWrites = [];
  const context = loadHelper({
    window: {
      getSelection: () => selection,
    },
  });

  const handled = context.handleCoverLookupTaskOpenCopy({
    clipboardData: {
      setData(type, value) {
        clipboardWrites.push({ type, value });
      },
    },
    preventDefault() {
      prevented += 1;
    },
  });

  assert.equal(handled, true);
  assert.equal(prevented, 1);
  assert.deepEqual(clipboardWrites, [{
    type: 'text/plain',
    value: 'COVER ART LOOK UP\nMetallica - Kill Em All - 1983\nCompleted\nElapsed 1s',
  }]);
}

{
  const context = loadHelper({
    window: {
      getSelection: () => ({
        anchorNode: { parentElement: { closest: () => null } },
        focusNode: { parentElement: { closest: () => null } },
        isCollapsed: false,
        rangeCount: 1,
        toString: () => 'Unrelated selection',
      }),
    },
  });
  let prevented = 0;
  let wroteClipboard = false;

  const handled = context.handleCoverLookupTaskOpenCopy({
    clipboardData: {
      setData() {
        wroteClipboard = true;
      },
    },
    preventDefault() {
      prevented += 1;
    },
  });

  assert.equal(handled, false);
  assert.equal(prevented, 0);
  assert.equal(wroteClipboard, false);
}

{
  const {
    context,
    bodyElement,
  } = createDrawerHarness();
  context.state.coverLookup.tasks = [{
    id: 'completed-task',
    status: 'completed',
    artist: 'Metallica',
    album: 'Kill Em All',
    year: 1983,
  }];

  context.renderCoverLookupDrawer();

  assert.match(
    bodyElement.innerHTML,
    /<div class="cover-lookup-task-open" role="button" tabindex="0" aria-label="Open Cover Look Up: Kill Em All — Metallica · 1983" data-open-cover-lookup-task="completed-task">/,
    'the clickable card text should use a default-selectable surface',
  );
  assert.doesNotMatch(
    bodyElement.innerHTML,
    /<button class="cover-lookup-task-open"/,
    'a native button makes text selection depend on a browser override',
  );
}

{
  const context = loadHelper();
  assert.equal(
    context.buildCoverLookupSearchQuery({
      album_artist: 'The Artist',
      name: 'The Album',
      year: 1999,
    }),
    'The Artist The Album 1999 album cover',
  );
}

{
  const context = loadHelper();
  assert.equal(
    context.buildCoverLookupImageSearchUrl('google', {
      album_artist: 'Машина времени',
      name: 'Часы и Знаки',
      year: 1999,
    }),
    'https://www.google.com/search?tbm=isch&q=%D0%9C%D0%B0%D1%88%D0%B8%D0%BD%D0%B0%20%D0%B2%D1%80%D0%B5%D0%BC%D0%B5%D0%BD%D0%B8%20%D0%A7%D0%B0%D1%81%D1%8B%20%D0%B8%20%D0%97%D0%BD%D0%B0%D0%BA%D0%B8%201999%20album%20cover',
  );
  assert.equal(
    context.buildCoverLookupImageSearchUrl('yandex', {
      album_artist: 'Аквариум',
      name: 'Лошадь Белая',
      year: null,
    }),
    'https://yandex.com/images/search?text=%D0%90%D0%BA%D0%B2%D0%B0%D1%80%D0%B8%D1%83%D0%BC%20%D0%9B%D0%BE%D1%88%D0%B0%D0%B4%D1%8C%20%D0%91%D0%B5%D0%BB%D0%B0%D1%8F%20album%20cover',
  );
}

{
  const context = loadHelper();
  assert.equal(
    context.buildCoverLookupImageSearchUrl('google', {
      album_artist: 'The Artist',
      name: 'The Album',
      year: 1999,
    }),
    'https://www.google.com/search?tbm=isch&q=The%20Artist%20The%20Album%201999%20album%20cover',
  );
  assert.equal(
    context.buildCoverLookupImageSearchUrl('yandex', {
      album_artist: 'The Artist',
      name: 'The Album',
      year: 1999,
    }),
    'https://yandex.com/images/search?text=The%20Artist%20The%20Album%201999%20album%20cover',
  );
}

{
  const context = loadHelper();
  assert.equal(
    context.buildRemoteCoverLookupDisplayUrl(
      { source: 'direct_url' },
      'https://images.example/cover.jpg',
      'abc',
    ),
    '/utilities/cover-lookup/remote-image?url=https%3A%2F%2Fimages.example%2Fcover.jpg&key=abc',
  );
  assert.equal(
    context.buildRemoteCoverLookupDisplayUrl(
      { source: 'spotify' },
      'https://images.example/cover.jpg',
      'abc',
    ),
    '/utilities/cover-lookup/remote-image?url=https%3A%2F%2Fimages.example%2Fcover.jpg&key=abc',
  );
}

{
  const context = loadHelper();
  context.state.coverLookup.modal.selectedRemoteId = '';

  const matches = [{
    id: 'metallica-deluxe',
    source: 'apple',
    art_kind: 'cover',
    display_only: false,
  }, {
    id: 'metallica-base-caa',
    source: 'cover_art_archive',
    art_kind: 'cover',
    display_only: false,
  }];

  context.reconcileCoverLookupRemoteSelection(matches);
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '', 'nothing is pre-selected');
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId || '', '', 'without a pending decision nothing is suggested');

  // An album with no cover awaiting its search result: the first cover is suggested, still not selected.
  context.reconcileCoverLookupRemoteSelection(matches, { suggestFirst: true });
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '');
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, 'metallica-deluxe');

  context.state.coverLookup.modal.selectedRemoteId = 'manual-choice';
  context.reconcileCoverLookupRemoteSelection([
    ...matches,
    {
      id: 'manual-choice',
      source: 'direct_url',
      art_kind: 'cover',
      display_only: false,
    },
  ]);
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, 'manual-choice');
}

{
  const activeCoverRef = 'C:/music/Mastodon/Crack The Skye/cover.jpg';
  const alternateCoverRef = 'C:/music/Mastodon/Crack The Skye/Art/Front.jpg';
  const context = loadHelper({
    document: {
      getElementById: () => ({ hidden: true }),
    },
  });
  context.state.coverLookup.modal = {
    activeLocalSelectionRef: activeCoverRef,
    pendingLocalRef: '',
    pendingPastedImageId: '',
    selectedRemoteId: '',
  };

  context.selectLocalCoverFromLookup(alternateCoverRef);

  assert.equal(context.state.coverLookup.modal.activeLocalSelectionRef, activeCoverRef);
  assert.equal(context.state.coverLookup.modal.pendingLocalRef, alternateCoverRef);
}

// Owner 2026-12-09 (replaces the earlier "clicking an automatic cover confirms it" rule): a cover shown ticked when
// Cover Look Up opens unticks on its first click whatever its origin, automatic included.
require('node:test')('clicking the current cover ticked when Cover Look Up opens unticks it, whatever its origin', () => {
  const coverRef = 'C:/music/Mastodon/Crack The Skye/cover.jpg';
  for (const origin of ['automatic', 'user']) {
    const context = loadHelper({ document: { getElementById: () => ({ hidden: true }) } });
    context.state.coverLookup.modal = {
      album: { cover_ref: coverRef, cover_selection_origin: origin },
      activeLocalSelectionRef: coverRef,
      pendingLocalRef: '',
      pendingPastedImageId: '',
      selectedRemoteId: '',
    };
    context.selectLocalCoverFromLookup(coverRef);
    assert.equal(context.hasPendingLocalCoverSelection(), false, origin);
    assert.equal(context.state.coverLookup.modal.noCoverChosen, true, origin);
  }
});

require('node:test')('remote optimistic selection reuses the selected preview until save completion', () => {
  const album = {
    key: 'artist::album::2001',
    cover_ref: 'C:/music/Remote/original.jpg',
    tracks: [{ path: 'C:/music/Remote/01.flac', cover_ref: 'C:/music/Remote/original.jpg' }],
  };
  const selectedMatch = {
    id: 'apple-candidate',
    url: 'https://images.example/full.jpg',
    thumbnail_url: 'https://images.example/preview.jpg',
    source: 'apple',
  };
  const refreshedAlbums = [];
  const context = loadHelper({
    getAlbumPathSignature: (value) => (value?.tracks || [])
      .map((track) => String(track?.path || ''))
      .filter(Boolean)
      .sort()
      .join('|'),
  });
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.tasks = [];
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = (_originalAlbum, updatedAlbums) => {
    refreshedAlbums.push(...updatedAlbums);
  };

  const updatedAlbum = context.applyOptimisticRemoteCoverSelection(
    album,
    selectedMatch,
    'C:/music/Remote/cover.jpg',
  );

  // The URL of the card the user selected: the cached 480 px preview, already on screen (FTC-COVERS-013).
  const expectedPreview = context.buildRemoteCoverLookupDisplayUrl(
    selectedMatch,
    selectedMatch.thumbnail_url,
    selectedMatch.id,
    { preview: true },
  );
  assert.match(expectedPreview, /[?&]size=480$/);
  assert.equal(updatedAlbum.cover_ref, null);
  assert.equal(updatedAlbum.remote_cover_url, selectedMatch.url);
  assert.equal(refreshedAlbums[0].cover_ref, null);
  assert.equal(
    context.state.coverLookup.optimisticAlbumCovers['C:/music/Remote/01.flac'].src,
    expectedPreview,
  );
});

require('node:test')('remote save publishes the selected preview before server acceptance', async () => {
  const album = {
    key: 'artist::album::2001',
    tracks: [{ path: 'C:/music/Remote/01.flac' }],
  };
  let resolveResponse;
  let optimisticCalls = 0;
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    showToast: () => {},
  });
  context.state.coverLookup.modal = {
    album,
    taskId: 'remote-save-optimistic',
    selectedRemoteId: 'candidate-1',
    possibleMatches: [{
      id: 'candidate-1',
      url: 'https://images.example/remote-cover.jpg',
      thumbnail_url: 'https://images.example/remote-cover-preview.jpg',
      display_only: false,
    }],
  };
  context.applyOptimisticRemoteCoverSelection = () => {
    optimisticCalls += 1;
    return album;
  };
  context.closeCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.fetch = () => new Promise((resolve) => { resolveResponse = resolve; });
  context.loadCoverLookupTasks = async () => {};
  context.ensureCoverLookupPolling = () => {};
  context.renderCoverLookupDrawer = () => {};

  const pending = context.saveRemoteCoverFromLookup();
  await Promise.resolve();

  assert.equal(optimisticCalls, 1);

  resolveResponse({
    ok: true,
    json: async () => ({
      ok: true,
      queued: true,
      task: { id: 'remote-save-optimistic' },
    }),
  });
  await pending;
});

require('node:test')('rejected remote save restores the cover replaced before server acceptance', async () => {
  const album = {
    key: 'artist::album::2001',
    tracks: [{ path: 'C:/music/Remote/01.flac' }],
  };
  const previousCover = { src: 'https://images.example/previous.jpg' };
  let restoredAlbum = null;
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    showToast: () => {},
  });
  context.state.coverLookup.modal = {
    album,
    taskId: 'remote-save-rejected',
    selectedRemoteId: 'candidate-1',
    possibleMatches: [{
      id: 'candidate-1',
      url: 'https://images.example/remote-cover.jpg',
      display_only: false,
    }],
  };
  context.state.coverLookup.optimisticAlbumCovers = { album: previousCover };
  context.applyOptimisticRemoteCoverSelection = () => {
    context.state.coverLookup.optimisticAlbumCovers.album = {
      src: 'https://images.example/remote-cover.jpg',
    };
    return album;
  };
  context.syncCoverLookupAlbumReferences = ([candidate]) => { restoredAlbum = candidate; };
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.fetch = async () => ({
    ok: false,
    json: async () => ({ ok: false, error: 'Save was rejected.' }),
  });

  await context.saveRemoteCoverFromLookup();

  assert.strictEqual(context.state.coverLookup.optimisticAlbumCovers.album, previousCover);
  assert.deepEqual(restoredAlbum, album);
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, 'candidate-1');
});

require('node:test')('remote save sends the running search task id, not its candidate generation (FTC-COVERS-013)', async () => {
  const album = { key: 'artist::album::2001', tracks: [{ path: 'C:/music/Remote/01.flac' }] };
  const generation = '0f8d2a1e-3b4c-4d5e-8f90-a1b2c3d4e5f6';
  let requestBody = null;
  const context = loadHelper({ deepCloneJson: (value) => JSON.parse(JSON.stringify(value)), showToast: () => {} });
  context.state.coverLookup.tasks = [{ id: 'running-search-task', status: 'running', search_generation: generation }];
  context.state.coverLookup.modal = {
    album,
    taskId: '',
    selectedRemoteId: 'candidate-1',
    remoteSelectionOverrideGeneration: generation,
    possibleMatches: [{ id: 'candidate-1', url: 'https://images.example/remote-cover.jpg', display_only: false }],
  };
  context.applyOptimisticRemoteCoverSelection = () => album;
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.fetch = async (url, options) => {
    requestBody = JSON.parse(options.body);
    return { ok: false, json: async () => ({ ok: false, error: 'stop here' }) };
  };

  await context.saveRemoteCoverFromLookup();

  assert.equal(requestBody.task_id, 'running-search-task');
  assert.equal(requestBody.snapshot_generation, generation);
});

require('node:test')('a prior-generation choice saves on the reused task after a newer run starts (FTC-COVERS-031)', async () => {
  const album = { key: 'artist::album::2001', tracks: [{ path: 'C:/music/Remote/01.flac' }] };
  const generationA = '0f8d2a1e-3b4c-4d5e-8f90-a1b2c3d4e5f6';
  const generationB = '1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d';
  let requestBody = null;
  const context = loadHelper({ deepCloneJson: (value) => JSON.parse(JSON.stringify(value)), showToast: () => {} });
  // The repeated search reused the album's task; it now runs generation B.
  context.state.coverLookup.tasks = [{ id: 'album-task', status: 'running', search_generation: generationB }];
  context.state.coverLookup.modal = {
    album,
    taskId: 'album-task',
    selectedRemoteId: 'candidate-a',
    remoteSelectionOverrideGeneration: generationA,
    possibleMatches: [{ id: 'candidate-a', url: 'https://images.example/a.jpg', display_only: false }],
  };
  context.applyOptimisticRemoteCoverSelection = () => album;
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.fetch = async (url, options) => {
    requestBody = JSON.parse(options.body);
    return { ok: false, json: async () => ({ ok: false, error: 'stop here' }) };
  };

  await context.saveRemoteCoverFromLookup();

  assert.equal(requestBody.task_id, 'album-task', 'the save names the reused task, not the earlier generation');
  assert.equal(requestBody.candidate_id, 'candidate-a');
  assert.equal(requestBody.snapshot_generation, generationA);
});

require('node:test')('remote save closes on click, runs once in the background, and alerts a readable failure', async () => {
  // Owner decision 2026-11-04: Save closes the modal immediately; the save
  // finishes in the background and a failure shows a readable error alert.
  const album = {
    key: 'artist::album::2001',
    tracks: [{ path: 'C:/music/Remote/01.flac' }],
  };
  let resolveResponse;
  let closeCount = 0;
  let fetchCount = 0;
  const toasts = [];
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    showToast: (...args) => toasts.push(args),
  });
  const advanceModalSession = context.closeCoverLookupModal;
  context.state.coverLookup.modal = {
    album,
    taskId: 'remote-save-acceptance',
    selectedRemoteId: 'candidate-1',
    possibleMatches: [{
      id: 'candidate-1',
      url: 'https://images.example/remote-cover.jpg',
      display_only: false,
    }],
  };
  context.applyOptimisticRemoteCoverSelection = () => {};
  context.closeCoverLookupModal = () => { closeCount += 1; };
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.fetch = () => {
    fetchCount += 1;
    return new Promise((resolve) => { resolveResponse = resolve; });
  };
  context.loadCoverLookupTasks = async () => {};
  context.ensureCoverLookupPolling = () => {};
  context.renderCoverLookupDrawer = () => {};

  const pending = context.saveRemoteCoverFromLookup();
  await Promise.resolve();
  assert.equal(closeCount, 1, 'Save closes before the server answers');
  const duplicate = context.saveRemoteCoverFromLookup();
  await Promise.resolve();
  assert.equal(fetchCount, 1, 'a pending save is never sent twice');
  await duplicate;

  resolveResponse({
    ok: false,
    json: async () => ({ ok: false, error: 'Save was rejected.' }),
  });
  await pending;
  assert.equal(closeCount, 1);
  assert.deepEqual(toasts.map(([message, tone]) => [message, tone]), [['Save was rejected.', 'error']]);

  const accepted = context.saveRemoteCoverFromLookup();
  await Promise.resolve();
  resolveResponse({
    ok: true,
    json: async () => ({ ok: true, queued: true, task: { id: 'remote-save-acceptance' } }),
  });
  await accepted;
  assert.equal(closeCount, 2, 'an accepted save closes once, on click');

  const replacementAlbum = {
    key: 'replacement::album::2002',
    tracks: [{ path: 'C:/music/Replacement/01.flac' }],
  };
  context.state.coverLookup.modal = {
    album,
    taskId: 'remote-save-stale-modal',
    selectedRemoteId: 'candidate-1',
    possibleMatches: [{
      id: 'candidate-1',
      url: 'https://images.example/remote-cover.jpg',
      display_only: false,
    }],
    saving: false,
  };
  const staleModalSave = context.saveRemoteCoverFromLookup();
  await Promise.resolve();
  advanceModalSession();
  context.state.coverLookup.modal = {
    album: replacementAlbum,
    selectedRemoteId: 'replacement-candidate',
    saving: false,
  };
  resolveResponse({
    ok: true,
    json: async () => ({ ok: true, queued: true, task: { id: 'remote-save-stale-modal' } }),
  });
  await staleModalSave;

  assert.strictEqual(context.state.coverLookup.modal.album, replacementAlbum);
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, 'replacement-candidate');
  assert.equal(closeCount, 3);
});

require('node:test')('failed or canceled accepted remote save restores owned artwork state', async () => {
  const album = {
    key: 'artist::album::2001',
    cover_ref: 'C:/music/Remote/original.jpg',
    tracks: [{ path: 'C:/music/Remote/01.flac', cover_ref: 'C:/music/Remote/original.jpg' }],
  };
  const albumSignature = 'C:/music/Remote/01.flac';
  const previousOptimisticCover = {
    src: '/cover/original.jpg?size=480&revision=stable-prior-revision',
  };
  let terminalStatus = 'failed';
  const toastCalls = [];
  const restoredAlbums = [];
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    showToast: (...args) => toastCalls.push(args),
  });
  context.state.coverLookup.modal = {
    album,
    taskId: 'remote-save-failure',
    selectedRemoteId: 'candidate-1',
    possibleMatches: [{
      id: 'candidate-1',
      url: 'https://images.example/remote-cover.jpg',
      display_only: false,
    }],
  };
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.appliedTaskUpdateSignatures = {};
  context.state.coverLookup.optimisticAlbumCovers = {
    [albumSignature]: previousOptimisticCover,
  };
  context.applyOptimisticRemoteCoverSelection = (_selectedAlbum, selectedMatch) => {
    context.state.coverLookup.optimisticAlbumCovers[albumSignature] = { src: selectedMatch.url };
  };
  context.closeCoverLookupModal = () => {};
  context.clearOptimisticAlbumCovers = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = (_album, updatedAlbums) => {
    restoredAlbums.push(updatedAlbums);
  };
  context.fetch = async (url) => {
    if (url === '/utilities/cover-lookup/save-remote') {
      return {
        ok: true,
        json: async () => ({ ok: true, queued: true, task: { id: 'remote-save-failure' } }),
      };
    }
    return {
      ok: true,
      json: async () => ({
        ok: true,
        tasks: [{
          id: 'remote-save-failure',
          status: terminalStatus,
          progress: 100,
          progress_label: terminalStatus === 'failed' ? 'Save failed' : 'Canceled',
          message: terminalStatus === 'failed' ? 'Remote image could not be saved.' : 'Cover save canceled.',
          notification_action_taken: false,
          job_contract: { job_kind: 'save_remote_selection' },
          album_payload: album,
        }],
      }),
    };
  };
  context.mergeCoverLookupTasksWithNotifications = (tasks) => tasks;
  context.renderCoverLookupDrawer = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.stopCoverLookupPollingIfIdle = () => {};

  await context.saveRemoteCoverFromLookup();
  await context.loadCoverLookupTasks({ activeOnly: true, toast: false });

  assert.equal(context.state.coverLookup.tasks[0].notification_action_taken, false);
  assert.equal(
    context.state.coverLookup.optimisticAlbumCovers[albumSignature]?.src,
    previousOptimisticCover.src,
  );
  assert.deepEqual(JSON.parse(JSON.stringify(restoredAlbums)), [[album]]);
  assert.deepEqual(toastCalls, [['Remote image could not be saved.', 'error', 5000]]);

  terminalStatus = 'canceled';
  context.state.coverLookup.modal.selectedRemoteId = 'candidate-1';
  context.state.coverLookup.modal.possibleMatches = [{
    id: 'candidate-1',
    url: 'https://images.example/remote-cover.jpg',
    display_only: false,
  }];
  await context.saveRemoteCoverFromLookup();
  await context.loadCoverLookupTasks({ activeOnly: true, toast: false });

  assert.equal(restoredAlbums.length, 2);
  assert.equal(
    context.state.coverLookup.optimisticAlbumCovers[albumSignature]?.src,
    previousOptimisticCover.src,
  );
  assert.deepEqual(JSON.parse(JSON.stringify(restoredAlbums.at(-1))), [album]);
  assert.deepEqual(toastCalls, [['Remote image could not be saved.', 'error', 5000]]);
});

;(async () => {
  class TestButton {
    setAttribute(name, value) { this[name] = String(value); }
    constructor() {
      this.hidden = false;
      this.disabled = false;
    }
  }
  const firstAlbum = {
    album_artist: 'Mastodon',
    name: 'Leviathan',
    year: 2004,
  };
  const secondAlbum = {
    album_artist: 'Flaming Row',
    name: 'The Pure Shine',
    year: 2019,
  };
  const overlay = { hidden: true };
  const saveButton = new TestButton();
  const fetchCalls = [];
  const toastMessages = [];
  let taskReloads = 0;
  let galleryReloads = 0;
  let appliedGallery = null;
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: (message) => toastMessages.push(message),
    fetch: async (url, options = {}) => {
      fetchCalls.push({ url, options });
      return {
        ok: true,
        json: async () => ({
          ok: true,
          task: {
            id: 'flaming-row-lookup',
            progress_label: 'Searching...',
          },
        }),
      };
    },
    document: {
      body: {
        classList: { add: () => {} },
      },
      getElementById: (id) => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-save-remote-button': saveButton,
      }[id] || null),
    },
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.modal = {
    album: firstAlbum,
    taskId: 'mastodon-lookup',
    pastedImages: [],
    manualUrlText: [
      'https://covers.example/mastodon-front.jpg',
      'https://covers.example/mastodon-back.jpg',
    ].join('\n'),
  };
  context.renderCoverLookupModal = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.loadCoverLookupTasks = async () => { taskReloads += 1; };
  context.refreshCoverLookupGallery = async () => { galleryReloads += 1; };
  context.applyCoverLookupGalleryPayload = (gallery) => { appliedGallery = gallery; };

  await context.openCoverLookupModal(secondAlbum, { taskId: 'flaming-row-lookup' });
  assert.equal(taskReloads, 0, 'opening the modal must not load notification history');
  assert.equal(galleryReloads, 1, 'opening the modal must load its gallery');
  taskReloads = 0;
  galleryReloads = 0;
  await context.startCoverLookupForAlbum(secondAlbum);

  assert.equal(fetchCalls.length, 1);
  assert.deepEqual(toastMessages, ['Cover search started.']);
  assert.equal(taskReloads, 0, 'start response already contains the queued task');
  assert.equal(galleryReloads, 0, 'starting a lookup must retain the gallery already loaded by the open modal');
  assert.equal(appliedGallery, null);
  assert.deepEqual(JSON.parse(fetchCalls[0].options.body), {
    album: secondAlbum,
    manual_urls: [],
    task_id: '',
  });
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

{
  const buildCoverUrlCalls = [];
  const context = loadHelper({
    buildCoverUrl: (coverRef, options) => {
      const revision = options?.revision;
      const size = options?.size;
      buildCoverUrlCalls.push({ coverRef, revision, size });
      return `/cover/${encodeURIComponent(coverRef)}?${size ? `size=${size}&` : ''}v=${revision || 'session-fallback'}`;
    },
    escapeHtml: (value) => String(value || ''),
    getCoverLookupActiveLocalRef: () => '',
  });
  const localCover = {
    candidate_cover_ref: 'C:/music/Kaipa/cover.jpg',
    filename: 'cover.jpg',
    cover_revision: 'authoritative-cover-revision',
  };

  context.buildCoverLookupCard(localCover, 'local');

  assert.deepEqual(buildCoverUrlCalls, [
    {
      coverRef: localCover.candidate_cover_ref,
      revision: localCover.cover_revision,
      size: 480,
    },
    {
      coverRef: localCover.candidate_cover_ref,
      revision: localCover.cover_revision,
      size: undefined,
    },
  ]);

  buildCoverUrlCalls.length = 0;
  const fallbackHtml = context.buildCoverLookupCard(
    { candidate_cover_ref: 'C:/music/Kaipa/alternate.jpg', filename: 'alternate.jpg' },
    'local',
  );
  assert.deepEqual(buildCoverUrlCalls, [
    { coverRef: 'C:/music/Kaipa/alternate.jpg', revision: undefined, size: 480 },
    { coverRef: 'C:/music/Kaipa/alternate.jpg', revision: undefined, size: undefined },
  ]);
  assert.match(fallbackHtml, /size=480/);
  assert.match(fallbackHtml, /v=session-fallback/);
}

;(async () => {
  const drawerElement = {
    hidden: false,
    classList: { toggle: () => {} },
  };
  const bodyElement = {
    innerHTML: '',
  };
  const badgeElement = {
    hidden: false,
    textContent: '',
  };
  const buttonElement = {
    classList: { toggle: () => {} },
  };
  const clearElement = {
    hidden: false,
  };
  const context = loadHelper({
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        tasks: [{ id: 'task-1', status: 'completed', result_kind: 'cover-updated' }],
      }),
    }),
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks.map((task) => ({ ...task, notification_action_taken: true })),
    escapeHtml: (value) => String(value || ''),
    applyCoverLookupTaskUpdates: () => {},
    stopCoverLookupPollingIfIdle: () => {},
    document: {
      getElementById: (id) => ({
        'cover-lookup-drawer': drawerElement,
        'cover-lookup-drawer-body': bodyElement,
        'cover-lookup-drawer-badge': badgeElement,
        'cover-lookup-drawer-button': buttonElement,
        'cover-lookup-drawer-clear': clearElement,
      }[id] || { hidden: true }),
    },
  });
  context.state.coverLookup.drawerOpen = false;
  context.state.coverLookup.modal = { taskId: '' };

  await context.loadCoverLookupTasks({ toast: false });

  assert.equal(context.state.coverLookup.tasks[0].notification_action_taken, true);
  assert.equal(bodyElement.innerHTML, '');
  context.state.coverLookup.drawerOpen = true;
  context.renderCoverLookupDrawer({ preserveInteraction: false });
  assert.match(bodyElement.innerHTML, /data-open-cover-lookup-task="task-1"/);
  assert.match(bodyElement.innerHTML, />Art chosen<\/span>/);
  assert.equal(badgeElement.hidden, false);
  assert.equal(badgeElement.textContent, '1');
  assert.equal(clearElement.disabled, false);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const oldSnapshot = {
    search_generation: 'old-generation',
    search_kind: 'automatic',
    status: 'completed',
    revision: 5,
    best_candidate_id: 'old-best',
    candidates: [{ id: 'old-best', url: 'https://images.example/old.jpg' }],
  };
  const taskStates = [
    { id: 'new-generation', status: 'running', candidate_revision: 0, possible_matches: [] },
    { id: 'new-generation', status: 'failed', candidate_revision: 0, possible_matches: [] },
    {
      id: 'new-generation',
      status: 'running',
      candidate_revision: 1,
      best_candidate_id: 'new-best',
      possible_matches: [{ id: 'new-best', url: 'https://images.example/new.jpg' }],
    },
  ];
  let responseIndex = 0;
  const context = loadHelper({
    fetch: async (url) => {
      if (url === '/utilities/cover-lookup/gallery/mark-seen') {
        return { ok: true, json: async () => ({ ok: true }) };
      }
      return {
        ok: true,
        json: async () => ({
          ok: true,
          local_covers: [],
          other_art: [],
          candidate_snapshot: oldSnapshot,
          task: taskStates[responseIndex++],
        }),
      };
    },
    showToast: () => {},
  });
  context.renderCoverLookupModal = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.state.coverLookup.modal = {
    album: { album_id: 41, tracks: [{ path: 'C:/music/old.flac' }] },
    taskId: 'new-generation',
    possibleMatches: [],
    selectedRemoteId: '',
  };
  context.state.coverLookup.tasks = [];

  await context.refreshCoverLookupGallery(false);
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, (candidate) => candidate.id),
    ['old-best'],
    'a new task without valid candidates must retain the prior persisted snapshot',
  );

  await context.refreshCoverLookupGallery(false);
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, (candidate) => candidate.id),
    ['old-best'],
    'a zero-result failed task must keep the prior persisted snapshot visible',
  );

  await context.refreshCoverLookupGallery(false);
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, (candidate) => candidate.id),
    ['new-best'],
    'the new generation replaces the prior snapshot after its first valid candidate',
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const requests = [];
  const context = loadHelper({
    fetch: async (...args) => {
      requests.push(args);
      throw new Error('A missing candidate snapshot must not call mark-seen.');
    },
  });
  context.state.coverLookup.modal.album = { id: 41 };

  await context.markCoverLookupAutomaticImprovementSeen(null);

  assert.deepEqual(requests, []);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const album = {
    id: 41,
    key: 'saved-snapshot-album',
    album_artist: 'Candidate Artist',
    name: 'Candidate Album',
    tracks: [{ path: 'C:/music/Candidate Artist/Candidate Album/01.flac' }],
  };
  const requests = [];
  const context = loadHelper({
    fetch: async (url, options = {}) => {
      requests.push({ url, options });
      if (url === '/utilities/cover-lookup/gallery/mark-seen') {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            candidate_snapshot: {
              search_generation: 'saved-generation',
              search_kind: 'automatic',
              status: 'completed',
              revision: 3,
              best_candidate_id: 'saved-best',
              automatic_improvement_revision: 2,
              seen_automatic_improvement_revision: 2,
              has_unseen_automatic_improvement: false,
              candidates: [{ id: 'saved-best', url: 'https://images.example/saved.jpg' }],
            },
          }),
        };
      }
      assert.equal(url, '/utilities/cover-lookup/gallery');
      return {
        ok: true,
        json: async () => ({
          ok: true,
          local_covers: [],
          other_art: [],
          remote_cover: null,
          task: null,
          candidate_snapshot: {
            search_generation: 'saved-generation',
            search_kind: 'manual',
            status: 'completed',
            revision: 3,
            best_candidate_id: 'saved-best',
            automatic_improvement_revision: 2,
            seen_automatic_improvement_revision: 1,
            has_unseen_automatic_improvement: true,
            candidates: [{ id: 'saved-best', url: 'https://images.example/saved.jpg' }],
          },
        }),
      };
    },
    showToast: () => {},
  });
  context.renderCoverLookupModal = () => {};
  context.state.coverLookup.modal = {
    album,
    taskId: '',
    possibleMatches: [],
    selectedRemoteId: '',
  };
  context.state.coverLookup.tasks = [{
    id: 'manual-notification',
    status: 'completed',
    notification_action_taken: false,
  }];

  await context.refreshCoverLookupGallery(false);

  assert.deepEqual(
    context.state.coverLookup.modal.possibleMatches.map((candidate) => candidate.id),
    ['saved-best'],
    'a durable album snapshot must populate the gallery without a lookup task',
  );
  // Owner (11-08): an automatic pick is suggested, never pre-selected.
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, 'saved-best');
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '');
  assert.equal(context.state.coverLookup.modal.candidateSnapshot.revision, 3);
  assert.equal(
    context.state.coverLookup.tasks[0].notification_action_taken,
    false,
    'opening a saved snapshot must not consume the existing manual-search notification',
  );
  assert.equal(requests.filter((request) => request.url === '/utilities/cover-lookup/gallery/mark-seen').length, 1);
  const markSeenBody = JSON.parse(
    requests.find((request) => request.url === '/utilities/cover-lookup/gallery/mark-seen').options.body,
  );
  assert.equal(markSeenBody.album.id, 41);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

require('node:test')('resolved gallery identity updates the shared album header without replacing its notification', () => {
  const context = loadHelper({ escapeHtml: value => String(value) });
  const album = { id: 1, key: 'old-key', album_ref: 'old-key', name: 'Old Album', album_artist: 'Old Artist', year: 2000 };
  context.state.coverLookup.modal.album = album;
  context.state.coverLookup.modal.taskId = 'stable-notification';
  context.applyCoverLookupGalleryPayload({ album: {
    id: 2, key: 'current-key', name: 'Current Album', album_artist: 'Current Artist', year: 2026, preview_only: true,
  } });
  assert.equal(context.state.coverLookup.modal.album, album);
  assert.equal(context.state.coverLookup.modal.taskId, 'stable-notification');
  assert.equal(album.preview_only, true);
  assert.equal(album.album_ref, 'current-key');
  const header = context.buildCoverLookupAlbumSubtitleHtml(album);
  assert.match(header, /Current Album/);
  assert.match(header, /Current Artist/);
  assert.match(header, /2026/);
  assert.doesNotMatch(header, /Old Album|Old Artist|2000/);
});

require('node:test')('stable notification IDs use the current execution generation for candidate snapshots', () => {
  const context = loadHelper();
  const source = context.getCoverLookupCandidateSource({
    id: 'stable-notification', search_generation: 'second-execution', status: 'running',
    possible_matches: [],
  }, {
    search_generation: 'second-execution', status: 'running',
    candidates: [{ id: 'current', url: 'https://images.example/current.jpg' }],
  });
  assert.deepEqual(Array.from(source.candidates, candidate => candidate.id), ['current']);
  assert.equal(source.generation, 'second-execution');
  const legacySource = context.getCoverLookupCandidateSource({
    id: '550e8400e29b41d4a716446655440000', status: 'running', possible_matches: [],
  }, {
    search_generation: '550e8400-e29b-41d4-a716-446655440000', status: 'running',
    candidates: [{ id: 'legacy', url: 'https://images.example/legacy.jpg' }],
  });
  assert.deepEqual(Array.from(legacySource.candidates, candidate => candidate.id), ['legacy']);
});

for (const status of ['pending', 'running']) {
  require('node:test')(`reopened ${status} retry keeps its complete retained candidate prefix`, () => {
    const retryContext = loadHelper();
    const retained = Array.from({ length: 80 }, (_, index) => ({
      id: `retained-${index}`,
      url: `https://images.example/retained-${index}.jpg`,
    }));
    const source = retryContext.getCoverLookupCandidateSource({
      id: 'reused-generation', status, retained_candidate_count: 80,
      possible_matches: retained,
    }, {
      search_generation: 'reused-generation', status: 'completed',
      updated_at: '2026-11-02T12:00:00.000Z',
      candidates: [...retained.slice(0, 24), { id: 'new', url: 'https://images.example/new.jpg' }],
    });
    assert.deepEqual(Array.from(source.candidates, candidate => candidate.id), [
      ...retained.map(candidate => candidate.id), 'new',
    ], 'a freshly reopened retry retains its entire ordered prefix before any worker publication');
    assert.equal(source.status, status, 'the prior completed snapshot must not end the current retry');
  });
}

;(async () => {
  const responses = [
    {
      task: {
        id: 'manual-generation',
        status: 'running',
        candidate_updated_at: '2026-08-03T12:00:02.000Z',
        possible_matches: [{ id: 'task-newer', url: 'https://images.example/task.jpg' }],
      },
      candidate_snapshot: {
        search_generation: 'manual-generation',
        search_kind: 'manual',
        status: 'running',
        revision: 700,
        updated_at: '2026-08-03T12:00:01.000Z',
        best_candidate_id: 'snapshot-older',
        candidates: [{ id: 'snapshot-older', url: 'https://images.example/old.jpg' }],
      },
    },
    {
      task: {
        id: 'manual-generation',
        status: 'running',
        candidate_updated_at: '2026-08-03T12:00:03.000Z',
        possible_matches: [{ id: 'task-older', url: 'https://images.example/task-old.jpg' }],
      },
      candidate_snapshot: {
        search_generation: 'manual-generation',
        search_kind: 'manual',
        status: 'running',
        revision: 1,
        updated_at: '2026-08-03T12:00:04.000Z',
        best_candidate_id: 'snapshot-newer',
        candidates: [{ id: 'snapshot-newer', url: 'https://images.example/new.jpg' }],
      },
    },
  ];
  let responseIndex = 0;
  const context = loadHelper({
    fetch: async (url) => {
      if (url === '/utilities/cover-lookup/gallery/mark-seen') {
        return { ok: true, json: async () => ({ ok: true }) };
      }
      return {
        ok: true,
        json: async () => ({ ok: true, local_covers: [], other_art: [], ...responses[responseIndex++] }),
      };
    },
    showToast: () => {},
  });
  context.renderCoverLookupModal = () => {};
  context.state.coverLookup.modal = {
    album: { id: 42, tracks: [{ path: 'C:/music/revision.flac' }] },
    taskId: 'manual-generation',
    possibleMatches: [],
    selectedRemoteId: '',
  };
  context.state.coverLookup.tasks = [];

  await context.refreshCoverLookupGallery(false);
  assert.deepEqual(
    context.state.coverLookup.modal.possibleMatches.map((candidate) => candidate.id),
    ['task-newer'],
    'the live task wins when its candidate publication is newer',
  );

  await context.refreshCoverLookupGallery(false);
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, (candidate) => candidate.id),
    ['task-newer', 'snapshot-newer'],
    'a newer durable snapshot appends without removing an already displayed task candidate',
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const snapshots = [
    {
      search_generation: 'progressive-generation',
      search_kind: 'manual',
      status: 'running',
      revision: 1,
      best_candidate_id: 'candidate-a',
      candidates: [
        { id: 'candidate-a', score: 0.8, url: 'https://images.example/a.jpg' },
        { id: 'candidate-b', score: 0.7, url: 'https://images.example/b.jpg' },
      ],
    },
    {
      search_generation: 'progressive-generation',
      search_kind: 'manual',
      status: 'running',
      revision: 2,
      best_candidate_id: 'candidate-b',
      candidates: [
        { id: 'candidate-b', score: 0.95, url: 'https://images.example/b.jpg' },
        { id: 'candidate-a', score: 0.8, url: 'https://images.example/a.jpg' },
      ],
    },
    {
      search_generation: 'progressive-generation',
      search_kind: 'manual',
      status: 'running',
      revision: 3,
      best_candidate_id: 'candidate-c',
      candidates: [
        { id: 'candidate-c', score: 0.99, url: 'https://images.example/c.jpg' },
        { id: 'persisted-candidate-a', score: 0.8, url: 'https://images.example/a.jpg' },
        { id: 'candidate-b', score: 0.7, url: 'https://images.example/b.jpg' },
      ],
    },
    {
      search_generation: 'progressive-generation',
      search_kind: 'manual',
      status: 'running',
      revision: 4,
      best_candidate_id: 'candidate-c',
      candidates: [
        { id: 'candidate-c', score: 0.99, url: 'https://images.example/c.jpg' },
        { id: 'candidate-b', score: 0.7, url: 'https://images.example/b.jpg' },
      ],
    },
    {
      search_generation: 'progressive-generation',
      search_kind: 'manual',
      status: 'completed',
      revision: 5,
      best_candidate_id: 'candidate-c',
      candidates: [
        { id: 'candidate-c', score: 0.99, url: 'https://images.example/c.jpg' },
        { id: 'candidate-a', score: 0.8, url: 'https://images.example/a.jpg' },
        { id: 'candidate-b', score: 0.7, url: 'https://images.example/b.jpg' },
      ],
    },
    {
      search_generation: 'next-generation',
      search_kind: 'manual',
      status: 'running',
      revision: 1,
      best_candidate_id: 'candidate-d',
      candidates: [{ id: 'candidate-d', score: 1, url: 'https://images.example/d.jpg' }],
    },
  ];
  let snapshotIndex = 0;
  const context = loadHelper({
    fetch: async (url) => {
      if (url === '/utilities/cover-lookup/gallery/mark-seen') {
        return { ok: true, json: async () => ({ ok: true }) };
      }
      return {
        ok: true,
        json: async () => ({
          ok: true,
          task: null,
          local_covers: [],
          other_art: [],
          candidate_snapshot: snapshots[snapshotIndex++],
        }),
      };
    },
    showToast: () => {},
  });
  context.renderCoverLookupModal = () => {};
  context.syncCoverLookupSelectionUi = () => {};
  context.state.coverLookup.modal = {
    album: { id: 43, tracks: [{ path: 'C:/music/progressive.flac' }] },
    taskId: '',
    possibleMatches: [],
    selectedRemoteId: '',
  };
  context.state.coverLookup.tasks = [];

  await context.refreshCoverLookupGallery(false);
  // Owner (11-08): an automatic pick is suggested, never pre-selected.
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, 'candidate-a');
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '');

  await context.refreshCoverLookupGallery(false);
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, (candidate) => candidate.id),
    ['candidate-a', 'candidate-b'],
    'progressive ranking must append without reordering an already displayed card',
  );
  assert.equal(
    context.state.coverLookup.modal.suggestedRemoteId,
    'candidate-b',
    'the improving best candidate stays suggested before an explicit override',
  );
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '');

  context.selectRemoteCoverFromLookup('candidate-a');
  await context.refreshCoverLookupGallery(false);
  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    'persisted-candidate-a',
    'the override must remap by normalized URL when the persisted snapshot uses a different candidate ID',
  );

  await context.refreshCoverLookupGallery(false);
  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    'persisted-candidate-a',
    'an explicit selection must remain mounted when an intermediate snapshot omits its card',
  );

  await context.refreshCoverLookupGallery(false);
  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    'candidate-a',
    'a same-generation override must remap again when its normalized URL returns under the live candidate ID',
  );

  await context.refreshCoverLookupGallery(false);
  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    'candidate-a',
    'a new generation preserves the explicit prior-generation choice instead of auto-selecting its best candidate',
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const intervalCalls = [];
  const requestUrls = [];
  let resolveTaskPoll;
  const context = loadHelper({
    window: {
      setInterval(callback, delay) {
        intervalCalls.push({ callback, delay });
        return intervalCalls.length;
      },
      clearInterval() {},
    },
    document: {
      getElementById: (id) => (id === 'cover-lookup-modal' ? { hidden: false } : null),
    },
    fetch: async (url) => {
      requestUrls.push(url);
      if (url.startsWith('/utilities/cover-lookup/tasks?')) {
        return new Promise((resolve) => { resolveTaskPoll = resolve; });
      }
      if (url === '/utilities/cover-lookup/gallery/mark-seen') {
        return { ok: true, json: async () => ({ ok: true }) };
      }
      return {
        ok: true,
        json: async () => ({
          ok: true,
          task: null,
          local_covers: [],
          other_art: [],
          candidate_snapshot: {
            search_generation: 'automatic-running',
            search_kind: 'automatic',
            status: 'running',
            revision: 2,
            best_candidate_id: 'automatic-candidate',
            candidates: [{ id: 'automatic-candidate', url: 'https://images.example/auto.jpg' }],
          },
        }),
      };
    },
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
  });
  context.renderCoverLookupModal = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.applyCoverLookupTaskUpdates = () => {};
  context.stopCoverLookupPollingIfIdle = () => {};
  context.state.coverLookup.modal = {
    album: { id: 44, tracks: [{ path: 'C:/music/automatic.flac' }] },
    taskId: '',
    possibleMatches: [],
    selectedRemoteId: '',
  };
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.tasksSnapshot = '';

  await context.refreshCoverLookupGallery(false);
  context.ensureCoverLookupPolling();
  assert.equal(intervalCalls.length, 1);
  assert.equal(intervalCalls[0].delay, 100);
  // A running snapshot without a running task polls at the drawer cadence: its 25th tick polls.
  for (let tick = 0; tick < 24; tick += 1) await intervalCalls[0].callback();
  assert.equal(requestUrls.filter((url) => url.startsWith('/utilities/cover-lookup/tasks?')).length, 0);
  const firstTick = intervalCalls[0].callback();
  const overlappingTick = intervalCalls[0].callback();
  resolveTaskPoll({ ok: true, json: async () => ({ ok: true, tasks: [] }) });
  await Promise.all([firstTick, overlappingTick]);

  assert.equal(
    requestUrls.filter((url) => url === '/utilities/cover-lookup/gallery').length,
    2,
    'overlapping timer callbacks must share one running-snapshot gallery refresh',
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const album = {
    album_id: 41,
    key: 'saved-candidate-album',
    tracks: [{ path: 'C:/music/Saved/01.flac' }],
  };
  const fetchCalls = [];
  const toastCalls = [];
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    showToast: (...args) => toastCalls.push(args),
  });
  context.state.coverLookup.modal = {
    album,
    taskId: '',
    selectedRemoteId: 'saved-candidate',
    candidateSnapshot: { search_generation: 'saved-generation' },
    possibleMatches: [{
      id: 'saved-candidate',
      url: 'https://images.example/saved.jpg',
      display_only: false,
    }],
  };
  context.applyOptimisticRemoteCoverSelection = () => {};
  context.closeCoverLookupModal = () => {};
  context.fetch = async (url, options) => {
    fetchCalls.push({ url, options });
    return { ok: true, json: async () => ({ ok: true, queued: true }) };
  };
  context.loadCoverLookupTasks = async () => {};
  context.ensureCoverLookupPolling = () => {};
  context.renderCoverLookupDrawer = () => {};

  await context.saveRemoteCoverFromLookup();

  assert.equal(fetchCalls.length, 1);
  assert.deepEqual(JSON.parse(fetchCalls[0].options.body), {
    album,
    task_id: '',
    candidate_id: 'saved-candidate',
    snapshot_generation: 'saved-generation',
  });
  assert.deepEqual(toastCalls, []);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const sourcePath = 'C:/music/Kaipa/Art/Front.jpg';
  const album = {
    key: 'kaipa::kaipa::1975',
    album_artist: 'Kaipa',
    name: 'Kaipa',
    year: 1975,
    cover_ref: 'C:/music/Kaipa/cover.jpg',
    cover_revision: 'original-revision',
    tracks: [{ path: 'C:/music/Kaipa/01.mp3', cover_ref: 'C:/music/Kaipa/cover.jpg' }],
  };
  const refreshedAlbums = [];
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    showToast: () => {},
    buildTrackPathSignature: (value) => (value?.tracks || [])
      .map((track) => String(track?.path || ''))
      .filter(Boolean)
      .sort()
      .join('|'),
    getAlbumPathSignature: (value) => (value?.tracks || [])
      .map((track) => String(track?.path || ''))
      .filter(Boolean)
      .sort()
      .join('|'),
    persistCoverLookupNotificationTasks: () => {},
    buildCoverUrl: () => '/cover?selected-source',
  });
  context.state.coverLookup = {
    modal: {
      album,
      taskId: '',
      pendingLocalRef: sourcePath,
      selectedRemoteId: '',
      localCovers: [{ candidate_cover_ref: sourcePath }],
    },
    tasks: [],
    optimisticAlbumCovers: {},
  };
  context.closeCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = (_originalAlbum, updatedAlbums) => {
    refreshedAlbums.push(updatedAlbums);
  };
  const previousGallery = {
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: album.cover_ref,
    local_covers: [{ candidate_cover_ref: sourcePath, is_active: false }, { candidate_cover_ref: album.cover_ref, is_active: true }],
    other_art: [],
  };
  context.cacheCoverLookupGalleryPayload(album, previousGallery);
  context.fetch = async () => ({
    ok: false,
    json: async () => ({ ok: false, error: 'selection failed' }),
  });

  await context.saveLocalCoverFromLookup(sourcePath);

  assert.equal(
    context.state.coverLookup.optimisticAlbumCovers['C:/music/Kaipa/01.mp3'],
    undefined,
  );
  assert.equal(JSON.stringify(refreshedAlbums.at(-1)), JSON.stringify([album]));
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.cachedCoverLookupGalleryPayload(album))),
    previousGallery,
  );
  context.invalidateCoverLookupGalleryCache(album);

  await context.saveLocalCoverFromLookup(sourcePath);

  assert.equal(context.cachedCoverLookupGalleryPayload(album), null);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const renderCalls = [];
  let pollIndex = 0;
  const matchingCandidateSnapshots = [
    [
      { id: 'candidate-a', url: 'https://images.example/a.jpg' },
      { id: 'candidate-b', url: 'https://images.example/b.jpg' },
      { id: 'candidate-b', url: 'https://images.example/b.jpg' },
    ],
    [
      { id: 'candidate-a', url: 'https://images.example/a.jpg' },
      { id: 'candidate-d', url: 'https://images.example/d.jpg' },
      { id: 'candidate-d', url: 'https://images.example/d.jpg' },
    ],
  ];
  const context = loadHelper({
    fetch: async () => {
      const possibleMatches = matchingCandidateSnapshots[Math.min(pollIndex, 1)];
      pollIndex += 1;
      return {
        ok: true,
        json: async () => ({
          ok: true,
          tasks: [
            {
              id: 'matching-running-task',
              status: 'running',
              progress: 40,
              progress_label: 'Searching providers...',
              possible_matches: possibleMatches,
            },
            {
              id: 'unrelated-running-task',
              status: 'running',
              progress: 60,
              possible_matches: [
                { id: 'candidate-c', url: 'https://images.example/c.jpg' },
              ],
            },
          ],
        }),
      };
    },
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
  });
  context.applyCoverLookupTaskUpdates = () => {};
  context.logCoverLookupTaskDebug = () => {};
  context.getCoverLookupStatusTone = () => 'info';
  context.stopCoverLookupPollingIfIdle = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => renderCalls.push('modal');
  context.state.coverLookup.modal = {
    taskId: 'matching-running-task',
    selectedRemoteId: 'candidate-a',
    possibleMatches: [
      { id: 'candidate-a', url: 'https://images.example/a.jpg' },
    ],
  };
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.tasksSnapshot = '';

  await context.loadCoverLookupTasks({ toast: false });

  assert.deepEqual(
    context.state.coverLookup.modal.possibleMatches.map((candidate) => candidate.id),
    ['candidate-a', 'candidate-b'],
  );
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, 'candidate-a');
  assert.equal(
    context.state.coverLookup.modal.possibleMatches.some((candidate) => candidate.id === 'candidate-c'),
    false,
  );
  assert.deepEqual(renderCalls, ['modal']);

  await context.loadCoverLookupTasks({ toast: false });

  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, (candidate) => candidate.id),
    ['candidate-a', 'candidate-b', 'candidate-d'],
  );
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, 'candidate-a');
  assert.deepEqual(renderCalls, ['modal', 'modal']);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const context = loadHelper({
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        tasks: [{
          id: 'metallica-matching-task',
          status: 'running',
          progress: 70,
          possible_matches: [{
            id: 'metallica-deluxe',
            source: 'apple',
            art_kind: 'cover',
            display_only: false,
          }],
        }],
      }),
    }),
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
  });
  context.applyCoverLookupTaskUpdates = () => {};
  context.logCoverLookupTaskDebug = () => {};
  context.getCoverLookupStatusTone = () => 'neutral';
  context.stopCoverLookupPollingIfIdle = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  context.state.coverLookup.modal = {
    taskId: 'metallica-matching-task',
    selectedRemoteId: '',
    possibleMatches: [],
  };
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.tasksSnapshot = '';

  await context.loadCoverLookupTasks({ toast: false });

  // Owner (11-08): an automatic pick is suggested, never pre-selected.
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, 'metallica-deluxe');
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, '');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

{
  const context = loadHelper({
    getCoverLookupStatusTone: () => 'neutral',
    logCoverLookupTaskDebug: () => {},
  });
  context.state.coverLookup.modal = {
    selectedRemoteId: '',
    pendingLocalRef: '',
    pendingPastedImageId: '',
    possibleMatches: [],
  };

  context.applyCoverLookupGalleryPayload({
    remote_cover: null,
    local_covers: [{
      candidate_cover_ref: 'C:/music/Artist/Album/cover.jpg',
      is_active: true,
    }],
    other_art: [],
    task: {
      id: 'completed-apple-save',
      status: 'completed',
      notification_action_taken: true,
      selected_candidate_id: 'apple-downloaded',
      possible_matches: [{
        id: 'apple-downloaded',
        source: 'apple',
        art_kind: 'cover',
        display_only: false,
      }],
    },
  });

  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    '',
    'a downloaded candidate must reopen with canonical local cover active',
  );
  assert.equal(context.getCoverLookupActiveLocalRef(), 'C:/music/Artist/Album/cover.jpg');
}

{
  // UI-14 (owner, 11-09): the second artbox's Cover Look Up opened with the album cover selected. Only the second
  // artbox's own saved art starts selected: its store seeds the one Cover Look Up (owner 2026-12-11).
  const second = { slot: 1, position: 1, source_kind: 'local', cover_ref: 'C:/music/Artist/Album/Covers/Back.jpg' };
  const context = loadHelper();
  const artboxPath = path.join(path.dirname(helperPath), 'album-additional-artbox.js');
  vm.runInContext(fs.readFileSync(artboxPath, 'utf8'), context, { filename: artboxPath });
  const album = { key: 'a', cover_ref: 'C:/music/Artist/Album/cover.jpg', additional_artworks: [] };
  context.state.modalReleases = [];
  context.state.coverLookup.modal = {
    artboxSlot: 1,
    album,
    localCovers: [{ candidate_cover_ref: 'C:/music/Artist/Album/cover.jpg', is_active: true }],
    possibleMatches: [],
  };
  context.coverLookupArtboxStore().seed(album);
  assert.equal(context.getCoverLookupActiveLocalRef(), '', 'nothing selected in a new second artbox');
  album.additional_artworks = [second];
  context.coverLookupArtboxStore().seed(album);
  assert.equal(context.getCoverLookupActiveLocalRef(), second.cover_ref);
  assert.equal(
    context.coverLookupLocalPathMatches(second.cover_ref, second.cover_ref)
      && !context.coverLookupLocalPathMatches(second.cover_ref.toLowerCase(), second.cover_ref),
    true,
    'cards are matched by their exact reference',
  );
  // Clicking its ticked cover is the "no cover" choice, as in the album cover: Save then empties the artbox.
  context.selectLocalCoverFromLookup(second.cover_ref);
  assert.equal(context.isNoCoverLookupChoice(), true);
  assert.equal(context.clearsSavedCovers(), true);
}

{
  const context = loadHelper({
    getCoverLookupStatusTone: () => 'neutral',
    logCoverLookupTaskDebug: () => {},
  });
  context.state.coverLookup.modal = {
    statusText: '',
    statusTone: 'neutral',
    selectedRemoteId: '',
    pendingLocalRef: '',
    pendingPastedImageId: '',
    possibleMatches: [],
  };

  context.applyCoverLookupGalleryPayload({
    remote_cover: null,
    local_covers: [],
    other_art: [],
    task: null,
    candidate_snapshot: {
      search_kind: '',
      status: 'failed',
      diagnostic: 'candidate_snapshot_read_failed',
      candidates: [],
    },
  });

  assert.equal(
    context.state.coverLookup.modal.candidateSnapshot.diagnostic,
    'candidate_snapshot_read_failed',
  );
  assert.equal(context.state.coverLookup.modal.statusText, 'candidate_snapshot_read_failed');
  assert.equal(context.state.coverLookup.modal.statusTone, 'error');
}

{
  const context = loadHelper({
    getCoverLookupStatusTone: () => 'neutral',
    logCoverLookupTaskDebug: () => {},
  });
  context.state.coverLookup.modal = {
    selectedRemoteId: '',
    pendingLocalRef: '',
    pendingPastedImageId: '',
    possibleMatches: [],
  };

  context.applyCoverLookupGalleryPayload({
    remote_cover: {
      id: 'saved-spotify',
      url: 'https://i.scdn.co/image/saved-cover',
      source: 'spotify',
      source_label: 'Spotify',
    },
    local_covers: [],
    other_art: [],
    candidate_snapshot: {
      search_generation: 'spotify-gallery-generation',
      search_kind: 'manual',
      status: 'completed',
      best_candidate_id: 'apple-best',
      candidates: [{
        id: 'apple-best',
        url: 'https://images.example/apple-best.jpg',
        source: 'apple',
        art_kind: 'cover',
        display_only: false,
      }],
    },
  });

  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    '',
    'an active linked remote cover must stay selected when retained candidates load',
  );
  assert.equal(context.state.coverLookup.modal.remoteCover.source, 'spotify');
}

{
  const context = loadHelper({
    getCoverLookupStatusTone: () => 'neutral',
    logCoverLookupTaskDebug: () => {},
  });
  context.state.coverLookup.modal = {
    selectedRemoteId: '',
    pendingLocalRef: '',
    pendingPastedImageId: '',
    possibleMatches: [],
  };

  context.applyCoverLookupGalleryPayload({
    remote_cover: null,
    local_covers: [{
      candidate_cover_ref: 'C:/music/Flaming Row/The Pure Shine/cover.jpg',
      width: 4518,
      height: 4518,
      is_active: true,
    }],
    other_art: [],
    candidate_snapshot: {
      search_generation: 'bandcamp-progressive-generation',
      search_kind: 'manual',
      status: 'running',
      best_candidate_id: 'bandcamp-1200',
      candidates: [{
        id: 'bandcamp-1200',
        url: 'https://flamingrow.bandcamp.com/the-pure-shine.jpg',
        source: 'bandcamp',
        width: 1200,
        height: 1200,
        art_kind: 'cover',
        display_only: false,
      }],
    },
  });

  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    '',
    'a progressive provider candidate must not replace the active local cover selection',
  );
  assert.equal(
    context.getCoverLookupActiveLocalRef(),
    'C:/music/Flaming Row/The Pure Shine/cover.jpg',
  );

  context.state.coverLookup.modal.localCovers[0].is_active = false;
  context.state.coverLookup.modal.remoteCover = {
    id: 'linked-existing-cover',
    url: 'https://images.example/linked-existing-cover.jpg',
  };
  context.state.coverLookup.modal.taskId = 'bandcamp-manual-task';
  context.applyCoverLookupCandidateSource({
    generation: 'bandcamp-progressive-generation',
    status: 'running',
    revision: 2,
    bestCandidateId: 'bandcamp-1200',
    candidates: [{
      id: 'bandcamp-1200',
      url: 'https://flamingrow.bandcamp.com/the-pure-shine.jpg',
      source: 'bandcamp',
      width: 1200,
      height: 1200,
      art_kind: 'cover',
      display_only: false,
    }],
  });

  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    '',
    'the starting local choice must survive refreshed linked metadata for its search generation',
  );
  assert.equal(
    context.getCoverLookupActiveLocalRef(),
    'C:/music/Flaming Row/The Pure Shine/cover.jpg',
    'the starting local card must remain visibly active for its search generation',
  );
}

{
  const activeLocalPath = 'C:/music/Neal Morse/One/CD 1/cover.jpg';
  const context = loadHelper({
    getCoverLookupStatusTone: () => 'neutral',
    logCoverLookupTaskDebug: () => {},
  });
  context.state.coverLookup.modal = {
    album: {
      album_artist: 'Neal Morse',
      name: 'One',
      year: 2004,
      cover_ref: activeLocalPath,
    },
    selectedRemoteId: '',
    pendingLocalRef: '',
    pendingPastedImageId: '',
    activeLocalSelectionRef: '',
    possibleMatches: [],
  };

  context.applyCoverLookupGalleryPayload({
    remote_cover: null,
    local_covers: [{
      candidate_cover_ref: activeLocalPath,
      width: 2400,
      height: 2400,
      is_active: false,
    }],
    other_art: [],
    candidate_snapshot: {
      search_generation: 'apple-progressive-generation',
      search_kind: 'manual',
      status: 'running',
      best_candidate_id: 'apple-2400',
      candidates: [{
        id: 'apple-2400',
        url: 'https://images.example/neal-morse-one-apple.jpg',
        source: 'apple',
        width: 2400,
        height: 2400,
        art_kind: 'cover',
        display_only: false,
      }],
    },
  });

  assert.equal(
    context.getCoverLookupActiveLocalRef(),
    activeLocalPath,
    'the album path identifies the active local cover when gallery metadata does not',
  );
  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    '',
    'an equal-size progressive candidate must not replace an album-path local selection',
  );
}

{
  const album = {
    key: 'kaipa::kaipa::1975',
    album_artist: 'Kaipa',
    name: 'Kaipa',
    year: 1975,
    tracks: [{ path: 'C:/music/Kaipa/01.mp3' }],
  };
  const selectedMatch = {
    id: 'kaipa-candidate',
    url: 'https://images.example/kaipa-full.jpg',
    thumbnail_url: 'https://images.example/kaipa-thumbnail.jpg',
    source: 'apple',
  };
  const context = loadHelper({
    getAlbumPathSignature: (value) => (value?.tracks || [])
      .map((track) => String(track?.path || ''))
      .filter(Boolean)
      .sort()
      .join('|'),
    markAlbumCoverRefsFresh: () => {},
    persistCoverLookupNotificationTasks: () => {},
  });
  context.state.coverLookup = {
    modal: { album },
    tasks: [],
    optimisticAlbumCovers: {},
  };
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};

  context.applyOptimisticRemoteCoverSelection(album, selectedMatch, '');

  assert.equal(
    context.state.coverLookup.optimisticAlbumCovers['C:/music/Kaipa/01.mp3'].src,
    '/utilities/cover-lookup/remote-image?url=https%3A%2F%2Fimages.example%2Fkaipa-thumbnail.jpg&key=kaipa-candidate&size=480',
    'remote selection should reuse the already-rendered candidate preview instead of refetching a new full image',
  );
}

;(async () => {
  const modalElement = {
    hidden: false,
  };
  const bodyElement = {
    innerHTML: '',
  };
  const subtitleElement = {
    textContent: '',
  };
  const statusElement = {
    textContent: '',
    classList: { toggle: () => {} },
  };
  const context = loadHelper({
    escapeHtml: (value) => String(value || ''),
    document: {
      getElementById: (id) => ({
        'cover-lookup-modal': modalElement,
        'cover-lookup-modal-body': bodyElement,
        'cover-lookup-modal-subtitle': subtitleElement,
        'cover-lookup-modal-status': statusElement,
      }[id] || null),
    },
  });
  context.state.coverLookup.modal = {
    album: {
      album_artist: 'Partial Artist',
      name: 'Partial Album',
      year: 2001,
    },
    taskId: 'running-partial-task',
    possibleMatches: [{
      id: 'partial-candidate',
      url: 'https://images.example/partial.jpg',
      source: 'direct_url',
      source_label: 'Direct link',
      lookup_group: 'services',
      art_kind: 'cover',
      filename: 'Partial candidate',
    }],
  };
  context.state.coverLookup.tasks = [{
    id: 'running-partial-task',
    status: 'running',
    progress: 40,
    progress_label: 'Searching providers...',
  }];

  context.renderCoverLookupModal();

  assert.match(
    bodyElement.innerHTML,
    /class="cover-lookup-search-progress"/,
    'running lookup should keep its progress indicator visible',
  );
  assert.match(
    bodyElement.innerHTML,
    /data-select-remote-cover="partial-candidate"/,
    'running lookup should render its selectable partial candidates',
  );
  context.state.coverLookup.tasks[0].status = 'failed';
  context.state.coverLookup.modal.statusTone = 'error';
  context.state.coverLookup.modal.statusText = 'Lookup unavailable';
  context.renderCoverLookupModal();
  assert.match(statusElement.innerHTML, /data-small-alert="error"/);
  assert.doesNotMatch(statusElement.innerHTML, /data-on-page-alert/);
  assert.match(statusElement.innerHTML, /Lookup unavailable/);
  context.state.coverLookup.modal.statusTone = 'neutral';
  context.state.coverLookup.modal.statusText = 'Clipboard image added.';
  context.renderCoverLookupModal();
  assert.equal(statusElement.textContent, 'Clipboard image added.');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const deferredResponses = [];
  const context = loadHelper({
    fetch: () => new Promise((resolve) => {
      deferredResponses.push(resolve);
    }),
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
  });
  context.applyCoverLookupTaskUpdates = () => {};
  context.logCoverLookupTaskDebug = () => {};
  context.getCoverLookupStatusTone = () => 'info';
  context.stopCoverLookupPollingIfIdle = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  context.state.coverLookup.modal = {
    taskId: 'overlapping-running-task',
    selectedRemoteId: 'candidate-b',
    possibleMatches: [],
  };
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.tasksSnapshot = '';

  const olderPoll = context.loadCoverLookupTasks({ toast: false });
  const newerPoll = context.loadCoverLookupTasks({ toast: false });

  deferredResponses[1]({
    ok: true,
    json: async () => ({
      ok: true,
      tasks: [{
        id: 'overlapping-running-task',
        status: 'running',
        progress: 60,
        progress_label: 'Newer provider result B',
        possible_matches: [{
          id: 'candidate-b',
          url: 'https://images.example/b.jpg',
        }],
      }],
    }),
  });
  await newerPoll;

  assert.equal(context.state.coverLookup.tasks[0].progress_label, 'Newer provider result B');
  assert.deepEqual(
    context.state.coverLookup.modal.possibleMatches.map((candidate) => candidate.id),
    ['candidate-b'],
  );
  assert.equal(context.state.coverLookup.modal.selectedRemoteId, 'candidate-b');

  deferredResponses[0]({
    ok: true,
    json: async () => ({
      ok: true,
      tasks: [{
        id: 'overlapping-running-task',
        status: 'running',
        progress: 30,
        progress_label: 'Older provider result A',
        possible_matches: [{
          id: 'candidate-a',
          url: 'https://images.example/a.jpg',
        }],
      }],
    }),
  });
  await olderPoll;

  assert.equal(
    context.state.coverLookup.tasks[0].progress_label,
    'Newer provider result B',
    'a stale poll must not replace the newer task snapshot',
  );
  assert.deepEqual(
    context.state.coverLookup.modal.possibleMatches.map((candidate) => candidate.id),
    ['candidate-b'],
    'a stale poll must not replace the newer partial candidates',
  );
  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    'candidate-b',
    'a stale poll must preserve the still-valid selection from the newer snapshot',
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  await Promise.resolve();
  const { context, clearElement } = createDrawerHarness();
  context.state.coverLookup.tasks = [
    {
      id: 'unactioned-completed-task',
      status: 'completed',
      notification_action_taken: false,
    },
    {
      id: 'unactioned-failed-task',
      status: 'failed',
      notification_action_taken: false,
    },
    {
      id: 'unactioned-canceled-task',
      status: 'canceled',
      notification_action_taken: false,
    },
  ];

  context.renderCoverLookupDrawer();

  assert.equal(clearElement.hidden, false);
  assert.equal(clearElement.disabled, true);
  assert.equal(clearElement.attributes['aria-disabled'], 'true');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  await Promise.resolve();
  const toastCalls = [];
  const { context, clearElement } = createDrawerHarness({
    showToast: (...args) => toastCalls.push(args),
  });

  context.state.coverLookup.tasks = [];
  context.renderCoverLookupDrawer();

  assert.equal(clearElement.hidden, false);
  assert.equal(clearElement.disabled, true);
  assert.equal(clearElement.attributes['aria-disabled'], 'true');
  await context.clearCompletedCoverLookupTasks();
  assert.deepEqual(toastCalls, []);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  await Promise.resolve();
  const toastCalls = [];
  const { context } = createDrawerHarness({
    fetch: async () => ({
      ok: true,
      json: async () => ({ ok: true, removed_count: 0, tasks: [] }),
    }),
    showToast: (...args) => toastCalls.push(args),
  });
  context.state.coverLookup.tasks = [{
    id: 'completed-task',
    status: 'completed',
    notification_action_taken: true,
  }];

  await context.clearCompletedCoverLookupTasks();

  assert.deepEqual(context.state.coverLookup.tasks, []);
  assert.deepEqual(toastCalls, []);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  let resolveFetch;
  const fetchCalls = [];
  const { context, bodyElement, clearElement } = createDrawerHarness({
    fetch: (url, options = {}) => {
      fetchCalls.push({ url, options });
      return new Promise((resolve) => {
        resolveFetch = resolve;
      });
    },
  });
  context.state.coverLookup.tasks = [
    {
      id: 'completed-no-result-task',
      status: 'completed',
      result_kind: 'no-results',
      artist: 'No Result Artist',
      album: 'No Result Album',
      notification_action_taken: false,
    },
    {
      id: 'selected-cover-task',
      status: 'completed',
      result_kind: 'cover-updated',
      job_kind: 'save_remote_selection',
      artist: 'Selected Artist',
      album: 'Selected Album',
      notification_action_taken: true,
    },
    {
      id: 'canceled-task',
      status: 'canceled',
      artist: 'Canceled Artist',
      album: 'Canceled Album',
      notification_action_taken: false,
    },
    {
      id: 'active-provider-task',
      status: 'running',
      artist: 'Active Artist',
      album: 'Still Searching',
      progress: 30,
    },
    {
      id: 'pending-provider-task',
      status: 'pending',
      artist: 'Pending Artist',
      album: 'Waiting To Search',
      progress: 0,
    },
  ];

  context.renderCoverLookupDrawer();
  assert.equal(clearElement.hidden, false);
  const pending = context.clearCompletedCoverLookupTasks();

  assert.equal(fetchCalls.length, 1);
  assert.equal(clearElement.disabled, true);
  assert.equal(clearElement.attributes['aria-busy'], 'true');
  assert.equal(bodyElement.attributes['aria-busy'], 'true');
  assert.equal(bodyElement.classList.contains('is-clearing'), true);
  assert.equal(bodyElement.inert, true);
  await context.clearCompletedCoverLookupTasks();
  assert.equal(fetchCalls.length, 1, 'a second clear tap must not start another request');
  assert.equal(fetchCalls[0].url, '/utilities/cover-lookup/tasks/clear-completed');
  assert.deepEqual(JSON.parse(fetchCalls[0].options.body), {});
  assert.deepEqual(
    context.state.coverLookup.tasks.map((task) => task.id),
    ['completed-no-result-task', 'selected-cover-task', 'canceled-task', 'active-provider-task', 'pending-provider-task'],
  );
  assert.match(bodyElement.innerHTML, /Selected Album/);
  assert.match(bodyElement.innerHTML, /No Result Album/);
  assert.match(bodyElement.innerHTML, /Canceled Album/);
  assert.match(bodyElement.innerHTML, /Still Searching/);
  assert.match(bodyElement.innerHTML, /Waiting To Search/);

  resolveFetch({
    ok: true,
    json: async () => ({
      ok: true,
      removed_count: 1,
      tasks: context.state.coverLookup.tasks,
    }),
  });
  await pending;
  assert.deepEqual(
    context.state.coverLookup.tasks.map((task) => task.id),
    ['completed-no-result-task', 'canceled-task', 'active-provider-task', 'pending-provider-task'],
  );
  assert.doesNotMatch(bodyElement.innerHTML, /Selected Album/);
  assert.equal(clearElement.attributes['aria-busy'], 'false');
  assert.equal(bodyElement.attributes['aria-busy'], 'false');
  assert.equal(bodyElement.classList.contains('is-clearing'), false);
  assert.equal(bodyElement.inert, false);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

{
  const bodyElement = { innerHTML: '' };
  const context = loadHelper({
    escapeHtml: (value) => String(value || ''),
    document: {
      getElementById: (id) => ({
        'cover-lookup-modal': { hidden: false },
        'cover-lookup-modal-body': bodyElement,
        'cover-lookup-modal-subtitle': { textContent: '' },
        'cover-lookup-modal-status': { textContent: '', classList: { toggle: () => {} } },
      }[id] || null),
    },
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.modal = {
    album: { album_artist: 'Neal Morse', name: 'Sola Scriptura', year: 2007 },
    loading: false,
    localCovers: [],
    pastedImages: [],
    otherArt: [],
    possibleMatches: [
      {
        id: 'discogs-front',
        source: 'discogs',
        source_label: 'Discogs',
        lookup_group: 'services',
        art_kind: 'cover',
        art_label: 'Front cover',
        url: 'https://images.example/discogs-front.jpg',
      },
      {
        id: 'discogs-booklet',
        source: 'discogs',
        source_label: 'Discogs',
        lookup_group: 'services',
        art_kind: 'other',
        art_label: 'Booklet image 2',
        display_only: true,
        url: 'https://images.example/discogs-booklet.jpg',
      },
      {
        id: 'caa-front',
        source: 'cover_art_archive',
        source_label: 'Cover Art Archive',
        lookup_group: 'cover_art_archive',
        art_kind: 'cover',
        art_label: 'Front cover',
        url: 'https://images.example/caa-front.jpg',
      },
      {
        id: 'caa-booklet',
        source: 'cover_art_archive',
        source_label: 'Cover Art Archive',
        lookup_group: 'cover_art_archive',
        art_kind: 'other',
        art_label: 'Booklet',
        url: 'https://images.example/caa-booklet.jpg',
      },
    ],
    remoteCover: null,
    statusText: '',
    statusTone: 'neutral',
    manualUrlText: '',
    manualBusy: false,
  };

  context.renderCoverLookupModal();

  const discogsHeading = bodyElement.innerHTML.indexOf('>Discogs<');
  const discogsFront = bodyElement.innerHTML.indexOf('data-select-remote-cover="discogs-front"');
  const discogsBooklet = bodyElement.innerHTML.indexOf('data-select-remote-cover="discogs-booklet"');
  const caaHeading = bodyElement.innerHTML.indexOf('>Cover Art Archive<');
  const caaFront = bodyElement.innerHTML.indexOf('data-select-remote-cover="caa-front"');
  const caaBooklet = bodyElement.innerHTML.indexOf('data-select-remote-cover="caa-booklet"');
  assert.ok(discogsHeading >= 0, 'Discogs should have its own provider heading');
  assert.ok(discogsHeading < discogsFront && discogsFront < discogsBooklet && discogsBooklet < caaHeading);
  assert.ok(caaHeading < caaFront && caaFront < caaBooklet);
  assert.match(bodyElement.innerHTML, /data-cover-lookup-provider-group="discogs"/);
  assert.match(bodyElement.innerHTML, /data-cover-lookup-provider-group="cover_art_archive"/);
  assert.doesNotMatch(bodyElement.innerHTML, /is-preview-only[^>]*data-select-remote-cover="discogs-booklet"/);
  assert.doesNotMatch(bodyElement.innerHTML, /is-preview-only[^>]*data-select-remote-cover="caa-booklet"/);
  assert.equal(
    (bodyElement.innerHTML.match(/data-cover-lookup-other-remote-art="1"/g) || []).length,
    2,
    'selectable secondary art should retain its semantic artwork marker',
  );
  assert.equal(
    (bodyElement.innerHTML.match(/class="cover-lookup-art-preview-image"[^>]*loading="lazy"/g) || []).length,
    3,
    'provider candidate previews must not eagerly decode every full-resolution result',
  );
  const eagerPreviews = bodyElement.innerHTML.match(
    /class="cover-lookup-art-preview-image"[^>]*loading="eager"/g,
  ) || [];
  assert.equal(eagerPreviews.length, 1, 'only the leading provider preview loads eagerly');
  assert.match(eagerPreviews[0], /discogs-front\.jpg/);
  assert.doesNotMatch(bodyElement.innerHTML, />OTHER COVER ART</);
}

{
  let anchorContentTop = 340;
  const bodyElement = {
    scrollTop: 0,
    _innerHTML: '',
    get innerHTML() {
      return this._innerHTML;
    },
    set innerHTML(value) {
      this._innerHTML = value;
      anchorContentTop = value.includes('data-select-remote-cover="new-result"') ? 540 : 340;
      this.scrollTop = 0;
    },
    getBoundingClientRect: () => ({ top: 0, bottom: 500 }),
    querySelectorAll: () => (bodyElement._innerHTML.includes('data-select-remote-cover="stable-result"')
      ? [{
        getAttribute: (name) => (name === 'data-cover-lookup-item-key' ? 'remote:stable-result' : ''),
        getBoundingClientRect: () => ({
          top: anchorContentTop - bodyElement.scrollTop,
          bottom: anchorContentTop - bodyElement.scrollTop + 180,
        }),
      }]
      : []),
  };
  const context = loadHelper({
    escapeHtml: (value) => String(value || ''),
    document: {
      getElementById: (id) => ({
        'cover-lookup-modal': { hidden: false },
        'cover-lookup-modal-body': bodyElement,
        'cover-lookup-modal-subtitle': { textContent: '' },
        'cover-lookup-modal-status': { textContent: '', classList: { toggle: () => {} } },
      }[id] || null),
    },
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.modal = {
    album: { album_artist: 'Neal Morse', name: 'Sola Scriptura', year: 2007 },
    loading: false,
    localCovers: [],
    pastedImages: [],
    otherArt: [],
    possibleMatches: [{
      id: 'stable-result',
      source: 'discogs',
      source_label: 'Discogs',
      lookup_group: 'services',
      art_kind: 'cover',
      area: 100,
      url: 'https://images.example/stable.jpg',
    }],
    remoteCover: null,
    statusText: '',
    statusTone: 'neutral',
    manualUrlText: '',
    manualBusy: false,
  };

  context.renderCoverLookupModal();
  bodyElement.scrollTop = 240;
  context.state.coverLookup.modal.possibleMatches.unshift({
    id: 'new-result',
    source: 'discogs',
    source_label: 'Discogs',
    lookup_group: 'services',
    art_kind: 'cover',
    area: 200,
    url: 'https://images.example/new.jpg',
  });
  context.renderCoverLookupModal();

  assert.equal(
    bodyElement.scrollTop,
    440,
    'a progressive result inserted above the visible card must retain that card at the same viewport offset',
  );
}

;(async () => {
  const warnings = [];
  const context = loadHelper({
    document: { getElementById: () => ({ hidden: true }) },
    console: { ...console, warn: (...args) => warnings.push(args) },
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        tasks: [{
          id: 'progressive-generation',
          status: 'running',
          progress: 80,
          candidate_revision: 6,
          best_candidate_id: 'unrelated-best',
          possible_matches: [
            { id: 'unrelated-best', url: 'https://images.example/unrelated.jpg' },
            { id: 'persisted-override-id', url: 'https://images.example/a.jpg' },
          ],
        }],
      }),
    }),
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
  });
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  context.applyCoverLookupTaskUpdates = () => {};
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.tasksSnapshot = '';
  context.state.coverLookup.modal = {
    taskId: 'progressive-generation',
    candidateGeneration: 'progressive-generation',
    remoteSelectionOverrideGeneration: 'progressive-generation',
    remoteSelectionOverrideCandidateId: 'live-override-id',
    remoteSelectionOverrideUrl: 'https://images.example/a.jpg',
    selectedRemoteId: 'live-override-id',
    possibleMatches: [{ id: 'live-override-id', url: 'https://images.example/a.jpg' }],
    candidateSnapshot: null,
  };

  await context.loadCoverLookupTasks({ toast: false });

  assert.deepEqual(warnings, [], 'successful task polling must reach idle cleanup without a caught error');
  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    'persisted-override-id',
    'running-task polling must rebind the semantic override instead of selecting an unrelated first candidate',
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  let resolveGalleryResponse;
  let markGalleryRequested;
  const galleryRequested = new Promise((resolve) => {
    markGalleryRequested = resolve;
  });
  const completedTask = {
    id: 'terminal-publication-generation',
    status: 'completed',
    progress: 100,
    candidate_revision: 7,
    best_candidate_id: 'discogs-primary',
    possible_matches: [
      {
        id: 'discogs-primary',
        source: 'discogs',
        url: 'https://images.example/discogs-primary.jpg',
      },
      {
        id: 'caa-primary',
        source: 'cover_art_archive',
        url: 'https://images.example/caa-primary.jpg',
      },
      {
        id: 'persisted-user-override',
        source: 'direct_url',
        url: 'https://images.example/user-override.jpg',
      },
    ],
  };
  const context = loadHelper({
    fetch: async (url) => {
      if (url === '/utilities/cover-lookup/tasks?limit=50') {
        return {
          ok: true,
          json: async () => ({ ok: true, tasks: [completedTask] }),
        };
      }
      if (url === '/utilities/cover-lookup/gallery') {
        markGalleryRequested();
        return new Promise((resolve) => {
          resolveGalleryResponse = resolve;
        });
      }
      throw new Error(`Unexpected cover lookup request: ${url}`);
    },
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
  });
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  context.applyCoverLookupTaskUpdates = () => {};
  context.logCoverLookupTaskDebug = () => {};
  context.stopCoverLookupPollingIfIdle = () => {};
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.tasksSnapshot = '';
  context.state.coverLookup.modal = {
    album: { album_artist: 'Terminal Artist', name: 'Terminal Album', year: 2026 },
    taskId: 'terminal-publication-generation',
    candidateGeneration: 'terminal-publication-generation',
    remoteSelectionOverrideGeneration: 'terminal-publication-generation',
    remoteSelectionOverrideCandidateId: 'persisted-user-override',
    remoteSelectionOverrideUrl: 'https://images.example/user-override.jpg',
    selectedRemoteId: 'persisted-user-override',
    possibleMatches: [{
      id: 'persisted-user-override',
      source: 'direct_url',
      url: 'https://images.example/user-override.jpg',
    }],
    candidateSnapshot: null,
  };

  const taskPoll = context.loadCoverLookupTasks({ toast: false });
  await galleryRequested;

  let publicationError = null;
  try {
    assert.deepEqual(
      Array.from(context.state.coverLookup.modal.possibleMatches, (candidate) => candidate.source),
      ['direct_url', 'discogs', 'cover_art_archive'],
      'a completed task must append its final provider candidates without moving the existing card',
    );
    assert.equal(
      context.state.coverLookup.modal.selectedRemoteId,
      'persisted-user-override',
      'publishing terminal candidates must preserve the user override for the same generation',
    );
  } catch (error) {
    publicationError = error;
  }

  resolveGalleryResponse({
    ok: true,
    json: async () => ({ ok: true, task: completedTask, local_covers: [], other_art: [] }),
  });
  await taskPoll;
  if (publicationError) throw publicationError;
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  let resolveFetch;
  const { context } = createDrawerHarness({
    fetch: () => new Promise((resolve) => {
      resolveFetch = resolve;
    }),
  });
  const originalTasks = [
    {
      id: 'completed-no-result-task',
      status: 'completed',
      result_kind: 'no-results',
      artist: 'No Result Artist',
      album: 'No Result Album',
      notification_action_taken: true,
    },
    {
      id: 'failed-task',
      status: 'failed',
      artist: 'Failed Artist',
      album: 'Failed Album',
      notification_action_taken: true,
    },
    {
      id: 'canceled-task',
      status: 'canceled',
      artist: 'Canceled Artist',
      album: 'Canceled Album',
      notification_action_taken: true,
    },
    {
      id: 'active-provider-task',
      status: 'running',
      artist: 'Active Artist',
      album: 'Still Searching',
    },
    {
      id: 'pending-provider-task',
      status: 'pending',
      artist: 'Pending Artist',
      album: 'Waiting To Search',
    },
  ];
  context.state.coverLookup.tasks = originalTasks.map((task) => ({ ...task }));

  const pending = context.clearCompletedCoverLookupTasks();

  assert.deepEqual(
    context.state.coverLookup.tasks.map((task) => task.id),
    originalTasks.map((task) => task.id),
  );

  resolveFetch({
    ok: false,
    json: async () => ({ ok: false, error: 'permission denied for table cover_lookup_tasks' }),
  });
  await pending;

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.state.coverLookup.tasks)),
    originalTasks,
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  await Promise.resolve();
  const { context } = createDrawerHarness();
  assert.notEqual(
    context.getCoverLookupStatusTone({
      status: 'completed',
      result_kind: 'no-results',
    }),
    'error',
  );
  assert.equal(context.getCoverLookupStatusTone({ status: 'failed' }), 'error');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  await Promise.resolve();
  const { context, bodyElement } = createDrawerHarness();
  context.state.coverLookup.tasks = [
    {
      id: 'completed-no-result-task',
      status: 'completed',
      result_kind: 'no-results',
      artist: 'No Result Artist',
      album: 'No Result Album',
      progress: 100,
    },
  ];

  context.renderCoverLookupDrawer();

  assert.match(bodyElement.innerHTML, /No covers found/);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

{
  const { context, bodyElement } = createDrawerHarness();
  for (const notificationActionTaken of [false, true]) {
    context.state.coverLookup.tasks = [{
      id: 'canceled-task',
      status: 'canceled',
      album: 'Canceled Album',
      artist: 'Canceled Artist',
      notification_action_taken: notificationActionTaken,
    }];

    context.renderCoverLookupDrawer();

    assert.match(
      bodyElement.innerHTML,
      notificationActionTaken
        ? /cover-lookup-task-status-label[^>]*>Art chosen<\/span>/
        : /cover-lookup-task-status-label[^>]*>Canceled<\/span>/,
    );
    assert.match(bodyElement.innerHTML, /data-clear-cover-lookup-task="canceled-task"/);
    assert.doesNotMatch(bodyElement.innerHTML, /data-cancel-cover-lookup-task=/);
    assert.match(bodyElement.innerHTML, /aria-label="Open Cover Look Up: Canceled Album — Canceled Artist"/);
  }
}

{
  const context = loadHelper({
    escapeHtml: (value) => String(value || ''),
    getCoverLookupActiveLocalRef: () => '',
  });
  const savedCover = { id: 'saved-cover', url: 'https://covers.example/saved.jpg' };
  const stagedCover = { id: 'staged-cover', filename: 'staged.png', object_url: 'blob:staged-cover' };
  context.state.coverLookup.modal.localInventoryLoaded = true; // UI-3: nothing is selected before LOCAL loads
  assert.match(context.buildCoverLookupCard(savedCover, 'saved-remote'), /cover-lookup-art-card is-active/);

  context.state.coverLookup.modal.pendingPastedImageId = stagedCover.id;
  assert.match(context.buildCoverLookupCard(stagedCover, 'pasted'), /cover-lookup-art-card is-active/);
  assert.doesNotMatch(context.buildCoverLookupCard(savedCover, 'saved-remote'), /cover-lookup-art-card is-active/);

  context.state.coverLookup.modal.pendingPastedImageId = '';
  assert.match(context.buildCoverLookupCard(savedCover, 'saved-remote'), /cover-lookup-art-card is-active/);
}

;(async () => {
  await Promise.resolve();
  const { context, bodyElement } = createDrawerHarness();
  context.state.coverLookup.tasks = [
    {
      id: 'running-task',
      status: 'running',
      artist: 'Active Artist',
      album: 'Still Searching',
      progress: 40,
    },
    {
      id: 'completed-no-result-task',
      status: 'completed',
      result_kind: 'no-results',
      artist: 'No Result Artist',
      album: 'No Result Album',
      progress: 100,
    },
    {
      id: 'failed-task',
      status: 'failed',
      artist: 'Failed Artist',
      album: 'Failed Album',
      progress: 100,
      album_payload: { key: 'failed-album' },
    },
  ];

  context.renderCoverLookupDrawer();

  assert.match(
    bodyElement.innerHTML,
    /cover-lookup-task-elapsed[^"]*\bis-active\b[^"]*"[^>]*data-cover-lookup-task-elapsed="running-task"/,
  );
  assert.match(
    bodyElement.innerHTML,
    /cover-lookup-task-elapsed[^"]*\bis-completed\b[^"]*"[^>]*data-cover-lookup-task-elapsed="completed-no-result-task"/,
  );
  assert.match(
    bodyElement.innerHTML,
    /cover-lookup-task-elapsed[^"]*\bis-failed\b[^"]*"[^>]*data-cover-lookup-task-elapsed="failed-task"/,
  );
  assert.match(bodyElement.innerHTML, /data-retry-cover-lookup-task="failed-task"[^>]*aria-label="Retry lookup"[^]*?<svg/);
  assert.match(bodyElement.innerHTML, /data-clear-cover-lookup-task="failed-task"/);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

;(async () => {
  const { context, intervalCalls, clearedIntervals } = createDrawerHarness();
  context.state.coverLookup.tasks = [
    {
      id: 'active-one',
      status: 'running',
      artist: 'Active Artist',
      album: 'First Search',
      created_at: '2026-07-20T12:00:00.000Z',
    },
    {
      id: 'active-two',
      status: 'pending',
      artist: 'Active Artist',
      album: 'Second Search',
      created_at: '2026-07-20T12:00:01.000Z',
    },
  ];

  context.renderCoverLookupDrawer();
  context.renderCoverLookupDrawer();

  assert.equal(intervalCalls.length, 1);
  assert.equal(intervalCalls[0].delay, 1000);
  assert.equal(context.state.coverLookup.elapsedTimer, 1);

  context.state.coverLookup.drawerOpen = false;
  context.renderCoverLookupDrawer();

  assert.deepEqual(clearedIntervals, [1]);
  assert.equal(context.state.coverLookup.elapsedTimer, 0);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

{
  const drawerElement = {
    hidden: false,
    classList: { toggle: () => {} },
  };
  const bodyElement = {
    innerHTML: '',
  };
  const badgeElement = {
    hidden: false,
    textContent: '',
  };
  const buttonElement = {
    classList: { toggle: () => {} },
  };
  const clearElement = {
    hidden: false,
  };
  const context = loadHelper({
    escapeHtml: (value) => String(value || ''),
    document: {
      getElementById: (id) => ({
        'cover-lookup-drawer': drawerElement,
        'cover-lookup-drawer-body': bodyElement,
        'cover-lookup-drawer-badge': badgeElement,
        'cover-lookup-drawer-button': buttonElement,
        'cover-lookup-drawer-clear': clearElement,
      }[id] || { hidden: true }),
    },
  });
  context.state.coverLookup.drawerOpen = true;
  context.state.coverLookup.tasks = [
    {
      id: 'completed-task',
      status: 'completed',
      artist: 'Artist',
      album: 'Album',
      year: 2001,
      progress: 100,
    },
  ];

  context.renderCoverLookupDrawer();

  assert.match(bodyElement.innerHTML, /data-clear-cover-lookup-task="completed-task"/);

  context.state.coverLookup.tasks = [
    {
      id: 'running-task',
      status: 'running',
      artist: 'Artist',
      album: 'Album',
      year: 2001,
      progress: 50,
    },
  ];

  context.renderCoverLookupDrawer();

  assert.match(bodyElement.innerHTML, /data-cancel-cover-lookup-task="running-task"/);
  assert.match(
    bodyElement.innerHTML,
    /class="ui-icon action-button__icon ui-icon--close"/,
    'the running-task stop action must use the shared stroked close icon',
  );
}

{
  const drawerElement = {
    hidden: false,
    classList: { toggle: () => {} },
  };
  const bodyElement = {
    innerHTML: '',
  };
  const badgeElement = {
    hidden: false,
    textContent: '',
  };
  const buttonToggleCalls = [];
  const buttonElement = {
    classList: {
      toggle: (className, enabled) => {
        buttonToggleCalls.push([className, enabled]);
      },
    },
  };
  const clearElement = {
    hidden: false,
  };
  const context = loadHelper({
    escapeHtml: (value) => String(value || ''),
    document: {
      getElementById: (id) => ({
        'cover-lookup-drawer': drawerElement,
        'cover-lookup-drawer-body': bodyElement,
        'cover-lookup-drawer-badge': badgeElement,
        'cover-lookup-drawer-button': buttonElement,
        'cover-lookup-drawer-clear': clearElement,
      }[id] || { hidden: true }),
    },
  });
  context.state.coverLookup.drawerOpen = true;
  context.state.coverLookup.tasks = [
    {
      id: 'running-task',
      status: 'running',
      artist: 'Artist',
      album: 'Album',
      progress: 30,
    },
    {
      id: 'needs-attention',
      status: 'failed',
      artist: 'Artist',
      album: 'Album',
      progress: 100,
      notification_action_taken: false,
    },
    {
      id: 'actioned-task',
      status: 'completed',
      artist: 'Artist',
      album: 'Album',
      progress: 100,
      notification_action_taken: true,
    },
  ];

  context.renderCoverLookupDrawer();

  assert.equal(badgeElement.hidden, false);
  assert.equal(badgeElement.textContent, '3');
  assert.deepEqual(buttonToggleCalls.at(-1), ['has-active-lookups', true]);

  context.state.coverLookup.tasks = [
    {
      id: 'actioned-task',
      status: 'completed',
      artist: 'Artist',
      album: 'Album',
      progress: 100,
      notification_action_taken: true,
    },
  ];

  context.renderCoverLookupDrawer();

  assert.equal(badgeElement.hidden, false);
  assert.equal(badgeElement.textContent, '1');
  assert.deepEqual(buttonToggleCalls.at(-1), ['has-active-lookups', true]);
}

;(async () => {
  let resolveFetch;
  const drawerElement = {
    hidden: false,
    classList: { toggle: () => {} },
  };
  const bodyElement = {
    innerHTML: '',
  };
  const badgeElement = {
    hidden: false,
    textContent: '',
  };
  const buttonElement = {
    classList: { toggle: () => {} },
  };
  const clearElement = {
    hidden: false,
  };
  const context = loadHelper({
    escapeHtml: (value) => String(value || ''),
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
    stopCoverLookupPollingIfIdle: () => {},
    fetch: () => new Promise((resolve) => {
      resolveFetch = resolve;
    }),
    document: {
      getElementById: (id) => ({
        'cover-lookup-drawer': drawerElement,
        'cover-lookup-drawer-body': bodyElement,
        'cover-lookup-drawer-badge': badgeElement,
        'cover-lookup-drawer-button': buttonElement,
        'cover-lookup-drawer-clear': clearElement,
      }[id] || { hidden: true }),
    },
  });
  context.state.coverLookup.drawerOpen = true;
  context.state.coverLookup.modal = { taskId: 'completed-task' };
  context.state.coverLookup.tasksHydrated = true;
  context.state.coverLookup.tasks = [
    {
      id: 'completed-task',
      status: 'completed',
      artist: 'Artist',
      album: 'Album',
      year: 2001,
      progress: 100,
    },
  ];

  context.renderCoverLookupDrawer();
  context.hasActiveCoverLookupDrawerAction = () => true;
  const pending = context.clearCoverLookupTaskNotification('completed-task');

  assert.equal(context.state.coverLookup.tasks.length, 0);
  assert.match(bodyElement.innerHTML, /not looking for anything at the moment/i);

  resolveFetch({
    ok: true,
    json: async () => ({ ok: true, tasks: [] }),
  });
  await pending;
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

require('node:test')('successfully clearing one notification is silent', async () => {
  const toastCalls = [];
  const { context } = createDrawerHarness({
    fetch: async (url) => ({
      ok: true,
      json: async () => String(url).endsWith('/counts')
        ? { ok: true, total_count: 0, active_count: 0, finished_count: 0 }
        : { ok: true, tasks: [] },
    }),
    showToast: (...args) => toastCalls.push(args),
  });
  context.state.coverLookup.tasks = [{ id: 'cleared-task', status: 'completed' }];

  await context.clearCoverLookupTaskNotification('cleared-task');

  assert.deepEqual(toastCalls, []);
});

require('node:test')('failed single notification clear performs a full rollback render', async () => {
  const { context } = createDrawerHarness({
    fetch: async () => ({
      ok: false,
      json: async () => ({ ok: false, error: 'Delete failed' }),
    }),
    console: { error: () => {} },
    showToast: () => {},
  });
  context.state.coverLookup.tasks = [{ id: 'rollback-task', status: 'completed' }];
  const originalRender = context.renderCoverLookupDrawer;
  const renderCalls = [];
  context.renderCoverLookupDrawer = (options) => {
    renderCalls.push(options || {});
    return originalRender(options);
  };

  await context.clearCoverLookupTaskNotification('rollback-task');

  assert.equal(context.state.coverLookup.tasks[0].id, 'rollback-task');
  assert.deepEqual(Array.from(renderCalls.at(-1).taskIds || []), []);
});

require('node:test')('initial cover gallery load finishes before task polling starts', async () => {
  class TestButton { setAttribute(name, value) { this[name] = String(value); } }
  const overlay = { hidden: true, classList: { toggle() {} } };
  const saveButton = new TestButton();
  const order = [];
  let finishGallery;
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    document: {
      body: { classList: { add() {} } },
      getElementById: (id) => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-save-remote-button': saveButton,
      }[id] || null),
    },
    showToast: () => {},
  });
  context.renderCoverLookupModal = () => {};
  context.refreshCoverLookupGallery = () => new Promise((resolve) => {
    order.push('gallery');
    finishGallery = resolve;
  });
  context.ensureCoverLookupPolling = () => order.push('poll');

  const opening = context.openCoverLookupModal({ tracks: [{ path: 'C:/music/01.flac' }] });
  await Promise.resolve();
  assert.deepEqual(order, ['gallery']);
  finishGallery();
  await opening;
  assert.deepEqual(order, ['gallery', 'poll']);

  order.length = 0;
  const closedBeforeReady = context.openCoverLookupModal({ tracks: [{ path: 'C:/music/02.flac' }] });
  await Promise.resolve();
  overlay.hidden = true;
  finishGallery();
  await closedBeforeReady;
  assert.deepEqual(order, ['gallery']);
});

require('node:test')('optimistic cover changes keep cached LOCAL cards for immediate notification reopen', () => {
  const album = { key: 'fleet-foxes', tracks: [{ path: 'N:/Fleet Foxes/01.flac' }] };
  const context = loadHelper({
    getAlbumPathSignature: () => 'fleet-foxes',
    buildCoverUrl: () => '/cover/local',
  });
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal.localCovers = [{ candidate_cover_ref: 'N:/Fleet Foxes/front.jpg' }];
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    local_covers: context.state.coverLookup.modal.localCovers,
    other_art: [{ candidate_cover_ref: 'N:/Fleet Foxes/back.jpg' }],
  });

  context.applyOptimisticLocalCoverSelection(album, 'N:/Fleet Foxes/front.jpg');

  const cached = context.cachedCoverLookupGalleryPayload(album);
  assert.equal(cached.local_covers.length, 1);
  assert.equal(cached.other_art.length, 1);

  for (const functionName of ['applyOptimisticRemoteCoverSelection', 'applyOptimisticPastedCoverSelection']) {
    const start = helperSource.indexOf(`function ${functionName}`);
    const body = helperSource.slice(start, helperSource.indexOf('\nfunction ', start + 1));
    assert.doesNotMatch(body, /invalidateCoverLookupGalleryCache/);
  }
});

require('node:test')('local cover selection updates the cached active card before immediate reopen', () => {
  const album = { key: 'fleet-foxes', tracks: [{ path: 'N:/Fleet Foxes/01.flac' }] };
  const context = loadHelper({
    getAlbumPathSignature: () => 'fleet-foxes',
    getAlbumRequestKey: value => String(value?.key || ''),
    buildCoverUrl: path => `/cover/${path.split('/').pop()}`,
  });
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal.localCovers = [
    { candidate_cover_ref: 'N:/Fleet Foxes/old.jpg', is_active: true },
    { candidate_cover_ref: 'N:/Fleet Foxes/new.jpg', is_active: false },
  ];
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: 'N:/Fleet Foxes/old.jpg',
    remote_cover: { url: 'https://images.example/old-remote.jpg' },
    local_covers: context.state.coverLookup.modal.localCovers,
    other_art: [],
  });

  context.applyOptimisticLocalCoverSelection(album, 'N:/Fleet Foxes/new.jpg');

  const cached = context.cachedCoverLookupGalleryPayload(album);
  assert.equal(cached.selected_source_cover_ref, 'N:/Fleet Foxes/new.jpg');
  assert.equal(cached.remote_cover, null);
  assert.deepEqual(Array.from(cached.local_covers, item => [item.candidate_cover_ref, item.is_active]), [
    ['N:/Fleet Foxes/new.jpg', true],
    ['N:/Fleet Foxes/old.jpg', false],
  ]);
  // FTC-COVERS-048 case 4: the reopened card asks for the picture it already showed, not a new address.
  assert.equal(cached.local_covers[0].preview_url, undefined);
});

require('node:test')('local cover selection shows the listed card decoded address in Album Details', () => {
  // FTC-COVERS-011: Cover Look Up names a listed card by its content hash (buildCoverLookupCard), so the
  // optimistic Album Details image must ask for that same address, already decoded, not a new token address.
  const album = { key: 'mastodon', tracks: [{ path: 'N:/Mastodon/01.flac' }] };
  const calls = [];
  const context = loadHelper({
    getAlbumPathSignature: () => 'mastodon',
    getAlbumRequestKey: value => String(value?.key || ''),
    buildCoverUrl: (ref, options) => {
      calls.push({ ref, ...options });
      return `/cover/${ref.split('/').pop()}?v=${options?.revision || 'token'}`;
    },
  });
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal.localCovers = [
    { candidate_cover_ref: 'N:/Mastodon/cover.jpg', is_active: true, sha256: 'a'.repeat(64) },
    { candidate_cover_ref: 'N:/Mastodon/Art/Front.jpg', is_active: false, sha256: 'b'.repeat(64) },
  ];

  const shownDirectly = [];
  context.galleryCoverPreviewCache = { showDecodedAddress: url => shownDirectly.push(url) };

  const src = context.applyOptimisticLocalCoverSelection(album, 'N:/Mastodon/Art/Front.jpg');

  assert.equal(src, `/cover/Front.jpg?v=${'b'.repeat(64)}`);
  // FTC-COVERS-048: the gallery and Album Details show that decoded address directly instead of fetching it.
  assert.deepEqual(shownDirectly, [src]);
  assert.equal(context.state.coverLookup.optimisticAlbumCovers.mastodon.src, src);
  const optimisticCall = calls.find(call => call.ref === 'N:/Mastodon/Art/Front.jpg');
  assert.deepEqual(
    { size: optimisticCall.size, revision: optimisticCall.revision, preferRevision: optimisticCall.preferRevision },
    { size: 480, revision: 'b'.repeat(64), preferRevision: true },
  );

  // A non-square image is chosen from the other-art section; its card's address is used the same way.
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal.otherArt = [
    { candidate_cover_ref: 'N:/Mastodon/Art/Front-Larger.jpg', is_active: false, sha256: 'c'.repeat(64) },
  ];
  const otherArtSrc = context.applyOptimisticLocalCoverSelection(album, 'N:/Mastodon/Art/Front-Larger.jpg');
  assert.equal(otherArtSrc, `/cover/Front-Larger.jpg?v=${'c'.repeat(64)}`);
  assert.equal(context.state.coverLookup.optimisticAlbumCovers.mastodon.src, otherArtSrc);
});

require('node:test')('successful pasted cover seeds the cached LOCAL card before notification reopen', async () => {
  const album = {
    key: 'fleet-foxes',
    name: 'Fleet Foxes',
    tracks: [{ path: 'N:/Fleet Foxes/01.flac' }],
  };
  const pasted = {
    id: 'new-cover',
    data_url: 'data:image/jpeg;base64,new-cover',
    mime_type: 'image/jpeg',
    filename: 'new-cover.jpg',
    width: 600,
    height: 543,
  };
  const updatedAlbum = { ...album, cover_ref: 'N:/Fleet Foxes/cover.jpg', cover_revision: 'new-revision' };
  const context = loadHelper({
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    getAlbumPathSignature: () => 'fleet-foxes',
    getAlbumRequestKey: value => String(value?.key || ''),
    showToast: () => {},
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        selected_cover_ref: updatedAlbum.cover_ref,
        cover_revision: updatedAlbum.cover_revision,
        updated_album: updatedAlbum,
      }),
    }),
  });
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = { album, taskId: '', pastedImages: [pasted] };
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: 'N:/Fleet Foxes/old.jpg',
    local_covers: [{ candidate_cover_ref: 'N:/Fleet Foxes/old.jpg', is_active: true }],
    other_art: [],
  });
  context.closeCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.clearOptimisticAlbumCovers = () => {};
  context.renderCoverLookupDrawer = () => {};

  await context.savePastedCoverFromLookup(pasted.id);

  const cached = context.cachedCoverLookupGalleryPayload(album);
  assert.equal(cached.selected_source_cover_ref, updatedAlbum.cover_ref);
  assert.deepEqual(
    [cached.local_covers[0].candidate_cover_ref, cached.local_covers[0].preview_url, cached.local_covers[0].resolution],
    [updatedAlbum.cover_ref, pasted.data_url, '600x543'],
  );
  assert.equal(cached.local_covers[0].is_active, true);
  assert.equal(cached.local_covers[1].is_active, false);
  assert.equal(
    cached.local_covers[0].filename,
    'cover.jpg',
    'the optimistic card must adopt the filename the server actually persisted',
  );

  context.applyCoverLookupGalleryPayload({
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: 'N:/Fleet Foxes/old.jpg',
    local_covers: [{ candidate_cover_ref: 'N:/Fleet Foxes/old.jpg', is_active: true }],
    other_art: [],
  });

  assert.equal(
    context.state.coverLookup.modal.localCovers[0].candidate_cover_ref,
    updatedAlbum.cover_ref,
    'the first lagging inventory read after reopen must retain the newly saved image',
  );
  assert.equal(context.state.coverLookup.modal.localCovers[0].is_active, true);

  context.applyCoverLookupGalleryPayload({
    ok: true,
    local_inventory_complete: false,
    local_inventory_available: true,
    active_cover_ref: updatedAlbum.cover_ref,
    selected_source_cover_ref: updatedAlbum.cover_ref,
    local_covers: [{
      candidate_cover_ref: updatedAlbum.cover_ref,
      filename: 'cover.jpg',
      resolution: 'Unknown',
      width: 0,
      height: 0,
      is_active: true,
    }],
    other_art: [],
  });

  const delayed = context.state.coverLookup.modal.localCovers.filter(
    cover => cover.candidate_cover_ref === updatedAlbum.cover_ref,
  );
  assert.equal(delayed.length, 1, 'the inventory echo must reconcile into the optimistic card');
  assert.equal(delayed[0].filename, 'cover.jpg');
  assert.equal(delayed[0].resolution, '600x543', 'known pasted dimensions must never regress to Unknown');
});

require('node:test')('reopening during a pasted save keeps local selection and delete controls usable', async () => {
  class TestButton {
    constructor() { this.disabled = false; this.attributes = {}; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    removeAttribute(name) { delete this.attributes[name]; }
  }
  const album = {
    key: 'fleet-foxes-reopen-during-paste',
    tracks: [{ path: 'N:/Fleet Foxes/01.flac' }],
  };
  const pasted = {
    id: 'new-cover',
    data_url: 'data:image/jpeg;base64,new-cover',
    mime_type: 'image/jpeg',
    filename: 'new-cover.jpg',
  };
  const activePath = 'N:/Fleet Foxes/cover.jpg';
  const alternatePath = 'N:/Fleet Foxes/alternate.jpg';
  const saveButton = new TestButton();
  const deleteButtons = [new TestButton(), new TestButton()];
  const overlay = {
    hidden: false,
    classList: { contains: () => false, remove() {} },
    style: { removeProperty() {} },
    querySelectorAll: selector => selector === '[data-delete-local-cover]' ? deleteButtons : [],
  };
  let resolveSave;
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    getAlbumPathSignature: () => 'fleet-foxes-reopen-during-paste',
    getAlbumRequestKey: value => String(value?.key || ''),
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById: id => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-save-remote-button': saveButton,
      }[id] || null),
    },
    fetch: url => String(url).includes('/pasted-image-save')
      ? new Promise(resolve => { resolveSave = resolve; })
      : Promise.resolve({
        ok: true,
        json: async () => ({
          ok: true,
          local_inventory_complete: true,
          local_covers: [
            { candidate_cover_ref: activePath, is_active: true },
            { candidate_cover_ref: alternatePath, is_active: false },
          ],
          other_art: [],
        }),
      }),
    showToast: () => {},
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = { album, taskId: '', pastedImages: [pasted] };
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: activePath,
    local_covers: [
      { candidate_cover_ref: activePath, is_active: true },
      { candidate_cover_ref: alternatePath, is_active: false },
    ],
    other_art: [],
  });
  context.renderCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.clearOptimisticAlbumCovers = () => {};
  context.renderCoverLookupDrawer = () => {};

  const saving = context.savePastedCoverFromLookup(pasted.id);
  await Promise.resolve();
  assert.equal(typeof resolveSave, 'function');

  // Reopen the same album before the first save response completes.
  overlay.hidden = false;
  context.state.coverLookup.modal = {
    album,
    localCovers: [
      { candidate_cover_ref: activePath, is_active: true },
      { candidate_cover_ref: alternatePath, is_active: false },
    ],
    activeLocalSelectionRef: activePath,
    pendingLocalRef: '',
    pendingPastedImageId: '',
    selectedRemoteId: '',
  };
  context.selectLocalCoverFromLookup(alternatePath);
  context.syncCoverLookupSaveButton();

  assert.equal(saveButton.disabled, false, 'a different local cover remains saveable');
  assert.deepEqual(deleteButtons.map(button => button.disabled), [false, false]);

  resolveSave({
    ok: true,
    json: async () => ({
      ok: true,
      selected_cover_ref: activePath,
      updated_album: { ...album, cover_ref: activePath },
    }),
  });
  await saving;
});

require('node:test')('pasted save renames the replaced cover card to its backup before reopen', async () => {
  const album = { key: 'pasted-backup-order', tracks: [{ path: 'N:/Band/Album/01.flac' }] };
  const root = 'N:/Band/Album';
  const pasted = {
    id: 'pasted', data_url: 'data:image/png;base64,new', mime_type: 'image/png',
    filename: 'pasted.png', width: 300, height: 300,
  };
  const png = {
    candidate_cover_ref: `${root}/cover.png`, filename: 'cover.png', relative_path: 'cover.png',
    sort_relative_path: 'cover.png', width: 1000, height: 1000, area: 1000000, depth: 1,
    is_squareish: true, is_active: false, sha256: 'png',
  };
  const previousCover = {
    candidate_cover_ref: `${root}/cover.jpg`, filename: 'cover.jpg', relative_path: 'cover.jpg',
    sort_relative_path: 'cover.jpg', width: 600, height: 600, area: 360000, depth: 1,
    is_squareish: true, is_active: true, sha256: 'old', cover_revision: 'old',
  };
  const context = loadHelper({
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    getAlbumRequestKey: value => String(value?.key || ''),
    getAlbumPathSignature: () => 'pasted-backup-order',
    document: { body: { classList: { add() {}, remove() {} } }, getElementById: () => null },
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        selected_cover_ref: previousCover.candidate_cover_ref,
        cover_revision: 'new',
        replaced_cover_backup: {
          candidate_cover_ref: `${root}/cover-existing-1.jpg`, filename: 'cover-existing-1.jpg',
          relative_path: 'cover-existing-1.jpg', sort_relative_path: 'cover-existing-1.jpg',
        },
        updated_album: { ...album, cover_ref: previousCover.candidate_cover_ref, cover_revision: 'new' },
      }),
    }),
    showToast: () => {},
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = { album, taskId: '', pastedImages: [pasted] };
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true, local_inventory_complete: true, selected_source_cover_ref: previousCover.candidate_cover_ref,
    active_cover_ref: previousCover.candidate_cover_ref, local_covers: [png, previousCover], other_art: [],
  });
  context.renderCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.clearOptimisticAlbumCovers = () => {};
  context.renderCoverLookupDrawer = () => {};

  await context.savePastedCoverFromLookup(pasted.id);

  const reopened = context.cachedCoverLookupGalleryPayload(album).local_covers;
  const expectedPaths = [png.candidate_cover_ref, `${root}/cover-existing-1.jpg`, previousCover.candidate_cover_ref];
  assert.deepEqual(Array.from(reopened, cover => cover.candidate_cover_ref), expectedPaths);
  assert.deepEqual(Array.from(reopened, cover => cover.is_active), [false, false, true]);
  const backupCard = reopened[1];
  assert.equal(backupCard.filename, 'cover-existing-1.jpg');
  assert.equal(backupCard.resolution ?? '600x600', '600x600');
  assert.equal(backupCard.cover_revision, undefined, 'the backup must not reuse cover.jpg URLs');
  assert.equal(backupCard.preview_url, undefined);

  const authoritative = context.reconcileCoverLookupLocalInventory(album, {
    ok: true, local_inventory_complete: true, selected_source_cover_ref: previousCover.candidate_cover_ref,
    active_cover_ref: previousCover.candidate_cover_ref,
    local_covers: [
      png,
      { ...previousCover, candidate_cover_ref: `${root}/cover-existing-1.jpg`, filename: 'cover-existing-1.jpg',
        relative_path: 'cover-existing-1.jpg', sort_relative_path: 'cover-existing-1.jpg',
        is_active: false, cover_revision: undefined },
      { ...previousCover, width: 300, height: 300, area: 90000, sha256: 'new', cover_revision: 'new' },
    ],
    other_art: [],
  }, true);
  assert.deepEqual(Array.from(authoritative.local_covers, cover => cover.candidate_cover_ref), expectedPaths,
    'authoritative inventory must not move or insert any card');
  assert.equal(authoritative.local_covers[2].preview_url, '',
    'once confirmed, the saved card shows the server-served revision, not the pasted data URL');
  assert.equal(authoritative.local_covers[2].cover_revision, 'new');
});

require('node:test')('a pending pasted save already shows the final file names and keeps them when it lands', async () => {
  const album = { key: 'pending-paste-names', tracks: [{ path: 'N:/Band/Album/01.flac' }] };
  const root = 'N:/Band/Album';
  const pasted = { id: 'p1', data_url: 'data:image/png;base64,new', mime_type: 'image/png', filename: 'image.png', width: 547, height: 365 };
  const png = { candidate_cover_ref: `${root}/cover.png`, filename: 'cover.png', sort_relative_path: 'cover.png', width: 1000, height: 1000, area: 1000000, depth: 1, is_squareish: true, is_active: false, sha256: 'png' };
  const oldCover = { candidate_cover_ref: `${root}/cover.jpg`, filename: 'cover.jpg', sort_relative_path: 'cover.jpg', width: 600, height: 600, area: 360000, depth: 1, is_squareish: true, is_active: true, sha256: 'old' };
  let respond;
  const context = loadHelper({
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    getAlbumRequestKey: value => String(value?.key || ''),
    getAlbumPathSignature: () => 'pending-paste-names',
    document: { body: { classList: { add() {}, remove() {} } }, getElementById: () => null },
    fetch: () => new Promise(resolve => { respond = resolve; }),
    showToast: () => {},
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = { album, taskId: '', pastedImages: [pasted] };
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true, local_inventory_complete: true, cover_jpg_ref: `${root}/cover.jpg`, cover_backup_name: 'cover-existing-1.jpg', cover_backup_ref: `${root}/cover-existing-1.jpg`,
    selected_source_cover_ref: oldCover.candidate_cover_ref, active_cover_ref: oldCover.candidate_cover_ref, local_covers: [png, oldCover], other_art: [],
  });
  Object.assign(context, { renderCoverLookupModal() {}, markAlbumCoverRefsFresh() {}, syncCoverLookupAlbumReferences() {},
    refreshCoverLookupAlbumArtwork() {}, clearOptimisticAlbumCovers() {}, renderCoverLookupDrawer() {}, closeCoverLookupModal() {} });

  const saving = context.savePastedCoverFromLookup(pasted.id);
  await Promise.resolve();
  const snapshot = () => Array.from(context.cachedCoverLookupGalleryPayload(album).local_covers,
    cover => [cover.filename, cover.candidate_cover_ref, Boolean(cover.is_active)]);
  const expected = [
    ['cover.png', `${root}/cover.png`, false],
    ['cover-existing-1.jpg', `${root}/cover-existing-1.jpg`, false],
    ['cover.jpg', `${root}/cover.jpg`, true],
  ];
  assert.deepEqual(snapshot(), expected, 'before the save answers, every card already has its final name and place');
  respond({ ok: true, json: async () => ({
    ok: true, selected_cover_ref: `${root}/cover.jpg`, cover_revision: 'new',
    replaced_cover_backup: { candidate_cover_ref: `${root}/cover-existing-1.jpg`, filename: 'cover-existing-1.jpg', relative_path: 'cover-existing-1.jpg', sort_relative_path: 'cover-existing-1.jpg' },
    updated_album: { ...album, cover_ref: `${root}/cover.jpg`, cover_revision: 'new' },
  }) });
  await saving;
  assert.deepEqual(snapshot(), expected, 'the landed save changes nothing visible');
});

require('node:test')('a stale inventory after a pasted save never hides, moves or doubles a card', async () => {
  const album = { key: 'replay', tracks: [{ path: 'N:/A/01.flac' }] };
  const root = 'N:/A';
  const card = (name, w, h, sha, extra = {}) => ({ candidate_cover_ref: `${root}/${name}`, filename: name, relative_path: name, sort_relative_path: name, width: w, height: h, area: w * h, depth: 1, is_squareish: Math.abs(w - h) / Math.max(w, h) <= 0.18, resolution: `${w}x${h}`, sha256: sha, ...extra });
  const pasted = { id: 'p', data_url: 'data:image/png;base64,x', mime_type: 'image/png', filename: 'image.png', width: 547, height: 365 };
  let respond;
  const context = loadHelper({
    deepCloneJson: v => JSON.parse(JSON.stringify(v)), getAlbumRequestKey: v => String(v?.key || ''), getAlbumPathSignature: () => 'replay',
    document: { body: { classList: { add() {}, remove() {} } }, getElementById: () => null },
    fetch: () => new Promise(r => { respond = r; }), showToast: () => {},
  });
  context.state.coverLookup.tasks = []; context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = { album, taskId: '', pastedImages: [pasted] };
  context.cacheCoverLookupGalleryPayload(album, { ok: true, local_inventory_complete: true, cover_jpg_ref: `${root}/cover.jpg`, cover_backup_name: null,
    selected_source_cover_ref: `${root}/cover-existing-2.jpg`, active_cover_ref: `${root}/cover.jpg`,
    local_covers: [card('cover.png', 1200, 1200, 'png'), card('cover-existing-1.jpg', 640, 640, 'e1'), card('cover-existing-2.jpg', 245, 230, 'c2', { is_active: true })], other_art: [] });
  Object.assign(context, { renderCoverLookupModal() {}, markAlbumCoverRefsFresh() {}, syncCoverLookupAlbumReferences() {}, refreshCoverLookupAlbumArtwork() {}, clearOptimisticAlbumCovers() {}, renderCoverLookupDrawer() {}, closeCoverLookupModal() {} });
  const saving = context.savePastedCoverFromLookup('p');
  await Promise.resolve();
  const expected = [['cover.png', ''], ['cover-existing-1.jpg', ''], ['cover-existing-2.jpg', ''], ['cover.jpg', 'ACT']];
  const show = (label) => assert.deepEqual(
    Array.from(context.state.coverLookup.modal.localCovers || [], c => [c.candidate_cover_ref.split('/').pop(), c.is_active ? 'ACT' : '']),
    expected,
    label,
  );
  respond({ ok: true, json: async () => ({ ok: true, selected_cover_ref: `${root}/cover.jpg`, cover_revision: 'new', replaced_cover_backup: null, updated_album: { ...album, cover_ref: `${root}/cover.jpg` } }) });
  await saving;
  context.applyCoverLookupGalleryPayload(context.cachedCoverLookupGalleryPayload(album), { confirmLocalInventory: false }); show('open from cache');
  context.applyCoverLookupGalleryPayload({ ok: true, local_inventory_complete: false, local_inventory_available: true, cover_jpg_ref: `${root}/cover.jpg`, selected_source_cover_ref: `${root}/cover.jpg`, active_cover_ref: `${root}/cover.jpg`,
    local_covers: [card('cover.png', 1200, 1200, 'png'), card('cover-existing-1.jpg', 640, 640, 'e1'), card('cover-existing-2.jpg', 245, 230, 'c2'), card('cover.jpg', 245, 230, 'c2', { is_active: true })], other_art: [] }); show('stale incomplete');
  context.applyCoverLookupGalleryPayload({ ok: true, local_inventory_complete: true, cover_jpg_ref: `${root}/cover.jpg`, cover_backup_name: 'cover-existing-3.jpg', cover_backup_ref: `${root}/cover-existing-3.jpg`, selected_source_cover_ref: `${root}/cover.jpg`, active_cover_ref: `${root}/cover.jpg`,
    local_covers: [card('cover.png', 1200, 1200, 'png'), card('cover-existing-1.jpg', 640, 640, 'e1'), card('cover-existing-2.jpg', 245, 230, 'c2'), card('cover.jpg', 547, 365, 'new', { is_active: true })], other_art: [] }); show('complete');
});

require('node:test')('a reply still describing the replaced cover.jpg never swaps the pasted card for the old picture', async () => {
  const album = { key: 'no-old-swap', tracks: [{ path: 'N:/A/01.flac' }] };
  const root = 'N:/A';
  const card = (name, w, h, sha, extra = {}) => ({ candidate_cover_ref: `${root}/${name}`, filename: name, relative_path: name, sort_relative_path: name, width: w, height: h, area: w * h, depth: 1, is_squareish: true, resolution: `${w}x${h}`, sha256: sha, ...extra });
  const pasted = { id: 'p', data_url: 'data:image/png;base64,new', mime_type: 'image/png', filename: 'image.png', width: 500, height: 500 };
  let respond;
  const context = loadHelper({
    deepCloneJson: v => JSON.parse(JSON.stringify(v)), getAlbumRequestKey: v => String(v?.key || ''), getAlbumPathSignature: () => 'no-old-swap',
    document: { body: { classList: { add() {}, remove() {} } }, getElementById: () => null },
    fetch: () => new Promise(r => { respond = r; }), showToast: () => {},
  });
  context.state.coverLookup.tasks = []; context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = { album, taskId: '', pastedImages: [pasted] };
  const before = { ok: true, local_inventory_complete: true, cover_jpg_ref: `${root}/cover.jpg`, cover_backup_name: 'cover-existing-1.jpg', cover_backup_ref: `${root}/cover-existing-1.jpg`,
    selected_source_cover_ref: `${root}/cover.jpg`, active_cover_ref: `${root}/cover.jpg`,
    local_covers: [card('cover.png', 1200, 1200, 'png'), card('cover.jpg', 600, 600, 'old', { is_active: true })], other_art: [] };
  context.cacheCoverLookupGalleryPayload(album, before);
  Object.assign(context, { renderCoverLookupModal() {}, markAlbumCoverRefsFresh() {}, syncCoverLookupAlbumReferences() {}, refreshCoverLookupAlbumArtwork() {}, clearOptimisticAlbumCovers() {}, renderCoverLookupDrawer() {}, closeCoverLookupModal() {} });
  const saving = context.savePastedCoverFromLookup('p');
  await Promise.resolve();
  const pastedCard = () => Array.from(context.state.coverLookup.modal.localCovers).find(c => c.candidate_cover_ref === `${root}/cover.jpg`);
  context.applyCoverLookupGalleryPayload(before);
  assert.equal(pastedCard().preview_url, pasted.data_url, 'pending: the old cover.jpg on disk never replaces the pasted card');
  respond({ ok: true, json: async () => ({ ok: true, selected_cover_ref: `${root}/cover.jpg`, cover_revision: 'new',
    replaced_cover_backup: { candidate_cover_ref: `${root}/cover-existing-1.jpg`, filename: 'cover-existing-1.jpg', relative_path: 'cover-existing-1.jpg', sort_relative_path: 'cover-existing-1.jpg' },
    updated_album: { ...album, cover_ref: `${root}/cover.jpg`, cover_revision: 'new' } }) });
  await saving;
  context.applyCoverLookupGalleryPayload(before);
  assert.equal(pastedCard().preview_url, pasted.data_url, 'saved but not yet indexed: still the pasted picture');
  context.applyCoverLookupGalleryPayload({ ...before, local_covers: [card('cover.png', 1200, 1200, 'png'), card('cover-existing-1.jpg', 600, 600, 'old'), card('cover.jpg', 500, 500, 'new', { is_active: true, cover_revision: 'new' })] });
  assert.equal(pastedCard().preview_url, '', 'indexed with the new revision: the stored file replaces the temporary card in place');
});

require('node:test')('a local card keeps its image address when it becomes the selected cover', () => {
  const context = loadHelper({
    getAlbumRequestKey: value => String(value?.key || ''),
    buildCoverUrl: (coverRef, options = {}) => `/cover?path=${encodeURIComponent(coverRef)}&v=${options.revision}`,
    escapeHtml: value => String(value ?? ''),
  });
  context.state.coverLookup.modal = { album: { key: 'a' }, localCovers: [], otherArt: [], pastedImages: [] };
  const card = { candidate_cover_ref: 'N:/A/cover-existing-2.jpg', filename: 'cover-existing-2.jpg', sha256: 'abc', width: 1024, height: 1024 };
  const imageSource = markup => markup.match(/data-cover-preview-src="([^"]+)"/)?.[1];
  const before = imageSource(context.buildCoverLookupCard(card, 'local'));
  const selected = imageSource(context.buildCoverLookupCard({ ...card, is_active: true, cover_revision: 'abc' }, 'local'));
  assert.ok(before);
  assert.equal(selected, before, 'becoming the selection must not reload the card image');
});

require('node:test')('a detached card image finishing its load never throws', () => {
  const context = loadHelper({
    getAlbumRequestKey: value => String(value?.key || ''),
    buildCoverUrl: coverRef => `/cover?path=${encodeURIComponent(coverRef)}`,
    escapeHtml: value => String(value ?? ''),
  });
  context.state.coverLookup.modal = { album: { key: 'a' }, localCovers: [], otherArt: [], pastedImages: [] };
  const markup = context.buildCoverLookupCard({ candidate_cover_ref: 'N:/A/cover.jpg', filename: 'cover.jpg' }, 'local');
  const onload = markup.match(/<img class="cover-lookup-art-preview-image"[^>]*onload="([^"]+)"/)?.[1];
  assert.ok(onload);
  assert.doesNotThrow(() => new Function(onload).call({ parentElement: null }),
    'a retained image replaces the incoming one, which may still finish loading while detached');
});

require('node:test')('optimistic pasted LOCAL cover gets its final server ranking before inventory refresh', () => {
  const album = {
    key: 'fleet-foxes-pasted',
    tracks: [{ path: 'N:/Fleet Foxes/01.flac' }],
  };
  const context = loadHelper({
    getAlbumRequestKey: value => String(value?.key || ''),
  });
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    local_covers: [
      { candidate_cover_ref: 'N:/Fleet Foxes/Art/Back.jpg', relative_path: 'Art/Back.jpg', is_squareish: true, area: 1600000, depth: 2 },
      { candidate_cover_ref: 'N:/Fleet Foxes/00-wide.jpg', relative_path: '00-wide.jpg', is_squareish: false, area: 4000000, depth: 1 },
    ],
    other_art: [],
  });

  context.cacheOptimisticLocalCoverGallery(album, {
    candidate_cover_ref: 'N:/Fleet Foxes/cover.jpg',
    filename: 'cover.jpg',
    preview_url: 'data:image/jpeg;base64,cover',
    width: 800,
    height: 800,
  });

  const cached = context.cachedCoverLookupGalleryPayload(album);
  assert.deepEqual(
    Array.from(cached.local_covers, cover => cover.candidate_cover_ref),
    [
      'N:/Fleet Foxes/Art/Back.jpg',
      'N:/Fleet Foxes/cover.jpg',
    ],
  );
  // Owner 2026-12-07: a non-square picture that is not the selection is Other art, as the server lists it.
  assert.deepEqual(Array.from(cached.other_art, cover => cover.candidate_cover_ref), ['N:/Fleet Foxes/00-wide.jpg']);
});

require('node:test')('optimistic LOCAL covers preserve server square-size-depth-path order', () => {
  const album = {
    key: 'fleet-foxes',
    tracks: [{ path: 'N:/Fleet Foxes/01.flac' }],
  };
  const context = loadHelper({
    getAlbumRequestKey: value => String(value?.key || ''),
  });
  assert.deepEqual(
    Array.from(context.sortCoverLookupLocalCovers([
      { candidate_cover_ref: 'N:/Fleet Foxes/cover.jpg', relative_path: 'cover.jpg', is_squareish: true, area: 640000, depth: 1 },
      { candidate_cover_ref: 'N:/Fleet Foxes/Art/Back.jpg', relative_path: 'Art/Back.jpg', is_squareish: true, area: 1600000, depth: 2 },
      { candidate_cover_ref: 'N:/Fleet Foxes/00-wide.jpg', relative_path: '00-wide.jpg', is_squareish: false, area: 4000000, depth: 1 },
    ]), cover => cover.candidate_cover_ref),
    [
      'N:/Fleet Foxes/Art/Back.jpg',
      'N:/Fleet Foxes/cover.jpg',
      'N:/Fleet Foxes/00-wide.jpg',
    ],
    'client ordering must match the server inventory comparator',
  );
  assert.deepEqual(
    Array.from(context.sortCoverLookupLocalCovers([
      {
        candidate_cover_ref: 'N:/Fleet Foxes/z.jpg', relative_path: 'z.jpg', sort_relative_path: 'z.jpg',
        is_squareish: true, area: 640000, depth: 1,
      },
      {
        candidate_cover_ref: 'N:/Fleet Foxes/ß.jpg', relative_path: 'ß.jpg', sort_relative_path: 'ss.jpg',
        is_squareish: true, area: 640000, depth: 1,
      },
    ]), cover => cover.candidate_cover_ref),
    ['N:/Fleet Foxes/ß.jpg', 'N:/Fleet Foxes/z.jpg'],
    'server casefold keys keep Unicode filename ties in authoritative order',
  );
  context.state.coverLookup.modal.album = album;
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    local_covers: [
      { candidate_cover_ref: 'N:/Fleet Foxes/zebra.jpg', filename: 'zebra.jpg' },
      { candidate_cover_ref: 'N:/Fleet Foxes/alpha.jpg', filename: 'alpha.jpg' },
    ],
    other_art: [],
  });

  context.cacheOptimisticLocalCoverGallery(album, {
    candidate_cover_ref: 'N:/Fleet Foxes/cover.jpg',
    filename: 'cover.jpg',
    preview_url: 'data:image/jpeg;base64,cover',
  });

  const expectedOrder = [
    'N:/Fleet Foxes/alpha.jpg',
    'N:/Fleet Foxes/cover.jpg',
    'N:/Fleet Foxes/zebra.jpg',
  ];
  assert.deepEqual(
    Array.from(context.cachedCoverLookupGalleryPayload(album).local_covers, cover => cover.candidate_cover_ref),
    expectedOrder,
    'the immediate cached gallery must place the new filename in its final slot',
  );

  context.applyCoverLookupGalleryPayload({
    ok: true,
    local_inventory_complete: false,
    local_inventory_available: true,
    selected_source_cover_ref: 'N:/Fleet Foxes/cover.jpg',
    local_covers: [
      { candidate_cover_ref: 'N:/Fleet Foxes/zebra.jpg', filename: 'zebra.jpg' },
      { candidate_cover_ref: 'N:/Fleet Foxes/alpha.jpg', filename: 'alpha.jpg' },
    ],
    other_art: [],
  }, { confirmLocalInventory: false });
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.localCovers, cover => cover.candidate_cover_ref),
    expectedOrder,
    'a lagging refresh must retain the same slot',
  );

  context.applyCoverLookupGalleryPayload({
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: 'N:/Fleet Foxes/cover.jpg',
    local_covers: [
      { candidate_cover_ref: 'N:/Fleet Foxes/zebra.jpg', filename: 'zebra.jpg' },
      { candidate_cover_ref: 'N:/Fleet Foxes/cover.jpg', filename: 'cover.jpg' },
      { candidate_cover_ref: 'N:/Fleet Foxes/alpha.jpg', filename: 'alpha.jpg' },
    ],
    other_art: [],
  });
  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.localCovers, cover => cover.candidate_cover_ref),
    expectedOrder,
    'the confirmed inventory and later reopen must keep the same order',
  );
});

require('node:test')('an incomplete LOCAL inventory cannot replace or reorder the known cached cards', () => {
  const album = { key: 'fleet-foxes', tracks: [{ path: 'N:/Fleet Foxes/01.flac' }] };
  const context = loadHelper({ getAlbumRequestKey: value => String(value?.key || '') });
  const knownCovers = [
    { candidate_cover_ref: 'N:/Fleet Foxes/alpha.jpg', filename: 'alpha.jpg', is_squareish: true, area: 900, depth: 1 },
    { candidate_cover_ref: 'N:/Fleet Foxes/cover.jpg', filename: 'cover.jpg', is_squareish: true, area: 400, depth: 1, is_active: true },
    { candidate_cover_ref: 'N:/Fleet Foxes/zebra.jpg', filename: 'zebra.jpg', is_squareish: true, area: 100, depth: 1 },
  ];
  context.state.coverLookup.modal.album = album;
  context.applyCoverLookupGalleryPayload({
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: 'N:/Fleet Foxes/cover.jpg',
    local_covers: knownCovers,
    other_art: [],
  });

  context.applyCoverLookupGalleryPayload({
    ok: true,
    local_inventory_complete: false,
    local_inventory_available: true,
    local_inventory_pending: true,
    selected_source_cover_ref: 'N:/Fleet Foxes/cover.jpg',
    local_covers: [knownCovers[1]],
    other_art: [],
  });

  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.localCovers, cover => cover.candidate_cover_ref),
    knownCovers.map(cover => cover.candidate_cover_ref),
  );
});

// Owner 2026-11-16: every real file is a choice, byte-identical copies included; an app backup is never hidden.
require('node:test')('cached LOCAL inventory lists every generated backup, byte-identical copies included', () => {
  const album = { key: 'synthetic-artist::synthetic-album', tracks: [{ path: 'N:/Synthetic Album/01.flac' }] };
  const context = loadHelper({ getAlbumRequestKey: value => String(value?.key || '') });
  context.cacheCoverLookupGalleryPayload(album, {
    selected_source_cover_ref: 'N:/Synthetic Album/cover.jpg',
    local_covers: [
      { candidate_cover_ref: 'N:/Synthetic Album/cover.png', filename: 'cover.png', sha256: 'original' },
      { candidate_cover_ref: 'N:/Synthetic Album/cover-existing-1.jpg', filename: 'cover-existing-1.jpg', sha256: 'original' },
      { candidate_cover_ref: 'N:/Synthetic Album/cover.jpg', filename: 'cover.jpg', sha256: 'selected', is_active: true },
      { candidate_cover_ref: 'N:/Synthetic Album/cover-existing-2.jpg', filename: 'cover-existing-2.jpg', sha256: 'unique' },
    ],
  });

  assert.deepEqual(
    Array.from(context.cachedCoverLookupGalleryPayload(album).local_covers, cover => cover.candidate_cover_ref).sort(),
    [
      'N:/Synthetic Album/cover-existing-1.jpg',
      'N:/Synthetic Album/cover-existing-2.jpg',
      'N:/Synthetic Album/cover.jpg',
      'N:/Synthetic Album/cover.png',
    ],
  );
});

require('node:test')('deleting the selected LOCAL cover selects the first remainder and enables Save', async () => {
  class TestButton {
    constructor() { this.disabled = true; this.attributes = {}; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
  }
  const saveButton = new TestButton();
  const modalOverlay = { hidden: false, querySelectorAll: () => [] };
  const deleteOverlay = { hidden: false, style: {} };
  const album = {
    key: 'fleet-foxes',
    cover_ref: 'N:/Fleet Foxes/cover.jpg',
    tracks: [{ path: 'N:/Fleet Foxes/01.flac' }],
  };
  const deletedPath = 'N:/Fleet Foxes/alpha.jpg';
  const fallbackPath = 'N:/Fleet Foxes/Back.jpg';
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    getAlbumRequestKey: value => String(value?.key || ''),
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById: id => ({
        'cover-lookup-modal': modalOverlay,
        'cover-lookup-delete-confirm-modal': deleteOverlay,
        'cover-lookup-save-remote-button': saveButton,
      }[id] || null),
    },
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        updated_albums: [],
        updated_album: null,
        gallery: {
          ok: true,
          local_inventory_complete: true,
          active_cover_ref: album.cover_ref,
          selected_source_cover_ref: fallbackPath,
          local_covers: [{ candidate_cover_ref: fallbackPath, filename: 'Back.jpg', is_active: false }],
          other_art: [{ candidate_cover_ref: deletedPath, filename: 'alpha.jpg' }],
        },
      }),
    }),
    showToast: () => {},
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.modal = {
    album,
    localCovers: [
      { candidate_cover_ref: deletedPath, filename: 'alpha.jpg', is_active: true },
      { candidate_cover_ref: fallbackPath, filename: 'cover.jpg', is_active: false },
    ],
    otherArt: [],
    activeLocalSelectionRef: deletedPath,
    pendingLocalRef: '',
    pendingPastedImageId: '',
    selectedRemoteId: '',
  };
  context.renderCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};

  await context.deleteLocalCoverFromLookup(deletedPath);

  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.localCovers, cover => cover.candidate_cover_ref),
    [fallbackPath],
  );
  assert.equal(context.state.coverLookup.modal.pendingLocalRef, fallbackPath);
  assert.equal(context.state.coverLookup.modal.activeLocalSelectionRef, fallbackPath);
  assert.equal(saveButton.disabled, false, 'the automatically applied fallback remains confirmable');
  assert.equal(context.state.coverLookup.modal.otherArt.some(cover => cover.candidate_cover_ref === deletedPath), false);
});

require('node:test')('deleting a pending LOCAL selection selects the first remainder and enables Save', async () => {
  class TestButton {
    constructor() { this.disabled = true; this.attributes = {}; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
  }
  const saveButton = new TestButton();
  const modalOverlay = { hidden: false, querySelectorAll: () => [] };
  const deleteOverlay = { hidden: false, style: {} };
  const activePath = 'N:/Fleet Foxes/cover.jpg';
  const deletedPath = 'N:/Fleet Foxes/selected.jpg';
  const fallbackPath = 'N:/Fleet Foxes/Back.jpg';
  const album = {
    key: 'fleet-foxes-pending-selection',
    cover_ref: activePath,
    tracks: [{ path: 'N:/Fleet Foxes/01.flac' }],
  };
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    getAlbumRequestKey: value => String(value?.key || ''),
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById: id => ({
        'cover-lookup-modal': modalOverlay,
        'cover-lookup-delete-confirm-modal': deleteOverlay,
        'cover-lookup-save-remote-button': saveButton,
      }[id] || null),
    },
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        updated_albums: [],
        updated_album: null,
        gallery: {
          ok: true,
          local_inventory_complete: true,
          active_cover_ref: activePath,
          selected_source_cover_ref: activePath,
          local_covers: [
            { candidate_cover_ref: fallbackPath, filename: 'Back.jpg', is_active: false },
            { candidate_cover_ref: activePath, filename: 'cover.jpg', is_active: true },
          ],
          other_art: [],
        },
      }),
    }),
    showToast: () => {},
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.modal = {
    album,
    localCovers: [
      { candidate_cover_ref: deletedPath, filename: 'selected.jpg', is_active: false },
      { candidate_cover_ref: fallbackPath, filename: 'Back.jpg', is_active: false },
      { candidate_cover_ref: activePath, filename: 'cover.jpg', is_active: true },
    ],
    otherArt: [],
    activeLocalSelectionRef: activePath,
    pendingLocalRef: deletedPath,
    pendingPastedImageId: '',
    selectedRemoteId: '',
  };
  context.renderCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};

  await context.deleteLocalCoverFromLookup(deletedPath);

  assert.equal(context.state.coverLookup.modal.pendingLocalRef, fallbackPath);
  assert.equal(context.state.coverLookup.modal.activeLocalSelectionRef, activePath);
  assert.equal(saveButton.disabled, false);
});

require('node:test')('deleting the selected LOCAL cover enables Save before persistence finishes', async () => {
  class TestButton {
    constructor() { this.disabled = true; this.attributes = {}; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
  }
  const saveButton = new TestButton();
  const modalOverlay = { hidden: false, querySelectorAll: () => [] };
  const deleteOverlay = { hidden: false, style: {} };
  const deletedPath = 'N:/Fleet Foxes/selected.jpg';
  const fallbackPath = 'N:/Fleet Foxes/fallback.jpg';
  const album = {
    key: 'fleet-foxes-immediate-fallback',
    cover_ref: deletedPath,
    tracks: [{ path: 'N:/Fleet Foxes/01.flac' }],
  };
  let resolveDelete;
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    getAlbumRequestKey: value => String(value?.key || ''),
    document: {
      body: { classList: { add() {}, remove() {} } },
      getElementById: id => ({
        'cover-lookup-modal': modalOverlay,
        'cover-lookup-delete-confirm-modal': deleteOverlay,
        'cover-lookup-save-remote-button': saveButton,
      }[id] || null),
    },
    fetch: () => new Promise((resolve) => { resolveDelete = resolve; }),
    showToast: () => {},
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.modal = {
    album,
    localCovers: [
      { candidate_cover_ref: deletedPath, filename: 'selected.jpg', is_active: true },
      { candidate_cover_ref: fallbackPath, filename: 'fallback.jpg', is_active: false },
    ],
    otherArt: [],
    activeLocalSelectionRef: deletedPath,
    pendingLocalRef: '',
    pendingPastedImageId: '',
    selectedRemoteId: '',
  };
  context.renderCoverLookupModal = () => context.syncCoverLookupSaveButton();
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};

  const deletion = context.deleteLocalCoverFromLookup(deletedPath);
  await Promise.resolve();

  assert.equal(context.state.coverLookup.modal.pendingLocalRef, fallbackPath);
  assert.equal(context.isCoverLookupMutationPending(album), true);
  assert.equal(saveButton.disabled, false, 'the already-applied fallback must be clickable immediately');

  resolveDelete({
    ok: true,
    json: async () => ({
      ok: true,
      updated_albums: [],
      updated_album: null,
      gallery: {
        ok: true,
        local_inventory_complete: true,
        active_cover_ref: fallbackPath,
        selected_source_cover_ref: fallbackPath,
        local_covers: [{ candidate_cover_ref: fallbackPath, filename: 'fallback.jpg', is_active: true }],
        other_art: [],
      },
    }),
  });
  await deletion;
});

require('node:test')('pasted cover is selected under LOCAL when reopened before save settles and rolls back on failure', async () => {
  const album = {
    key: 'last-trial',
    name: 'Последнее испытание',
    tracks: [{ path: 'N:/Last Trial/01.flac' }],
  };
  const pasted = {
    id: 'owner-pasted-cover',
    data_url: 'data:image/jpeg;base64,owner-pasted-cover',
    mime_type: 'image/jpeg',
    filename: 'owner-pasted-cover.jpg',
    width: 600,
    height: 543,
  };
  let resolveRequest;
  const context = loadHelper({
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    buildTrackPathSignature: value => (value?.tracks || []).map(track => track.path).sort().join('\n'),
    buildAlbumDisplayCoverUrl: () => '/cover/optimistic.jpg',
    getAlbumPathSignature: () => 'last-trial',
    getAlbumRequestKey: value => String(value?.key || ''),
    showToast: () => {},
    fetch: () => new Promise(resolve => { resolveRequest = resolve; }),
  });
  vm.runInContext(notificationHelperSource, context, { filename: 'cover-lookup-notification-helpers.js' });
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = { album, taskId: 'last-trial-a', pastedImages: [pasted] };
  const previousTasks = [
    { id: 'last-trial-a', status: 'completed', album_payload: album, notification_action_taken: false },
    { id: 'last-trial-b', status: 'completed', album_payload: album, notification_action_taken: false },
  ];
  context.state.coverLookup.tasks = JSON.parse(JSON.stringify(previousTasks));
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: 'N:/Last Trial/old.jpg',
    active_cover_ref: 'N:/Last Trial/old.jpg',
    local_covers: [{ candidate_cover_ref: 'N:/Last Trial/old.jpg', is_active: true }],
    other_art: [],
  });
  context.closeCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.clearOptimisticAlbumCovers = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.syncCoverLookupSaveButton = () => {};

  const savePromise = context.savePastedCoverFromLookup(pasted.id);
  await Promise.resolve();

  assert.equal(context.isCoverLookupMutationPending(album), true);
  const reopened = context.cachedCoverLookupGalleryPayload(album);
  assert.equal(reopened.local_covers[0].preview_url, pasted.data_url);
  assert.equal(reopened.local_covers[0].is_active, true);
  assert.equal(reopened.selected_source_cover_ref, reopened.local_covers[0].candidate_cover_ref);
  assert.equal(reopened.other_art.length, 0);
  assert.equal(context.state.coverLookup.tasks.some(task => task.notification_action_taken), false,
    'the picture is optimistic, "Art chosen" waits for the server');

  resolveRequest({
    ok: false,
    json: async () => ({ ok: false, error: 'save failed' }),
  });
  await savePromise;

  assert.equal(context.isCoverLookupMutationPending(album), false);
  const rolledBack = context.cachedCoverLookupGalleryPayload(album);
  assert.deepEqual(Array.from(rolledBack.local_covers, cover => cover.candidate_cover_ref), ['N:/Last Trial/old.jpg']);
  assert.equal(rolledBack.selected_source_cover_ref, 'N:/Last Trial/old.jpg');
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.coverLookup.tasks)), previousTasks);
});

require('node:test')('accepted remote save seeds and selects its new LOCAL card on immediate notification reopen', async () => {
  class TestButton { setAttribute(name, value) { this[name] = String(value); } }
  const overlay = {
    hidden: true,
    classList: { toggle() {} },
    toggleAttribute() {},
    removeAttribute() {},
  };
  const album = {
    key: 'fleet-foxes',
    tracks: [{ path: 'N:/Music/Fleet Foxes/01.flac' }],
  };
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    buildCoverUrl: () => '/cover/local',
    escapeHtml: value => String(value ?? ''),
    getAlbumPathSignature: () => 'fleet-foxes',
    getAlbumRequestKey: value => String(value?.key || ''),
    document: {
      body: { classList: { add() {} } },
      getElementById: id => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-save-remote-button': new TestButton(),
      }[id] || null),
    },
    showToast: () => {},
  });
  const originalPath = 'N:/Music/Fleet Foxes/original.jpg';
  const downloadedPath = 'N:/Music/Fleet Foxes/cover.jpg';
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    active_cover_ref: originalPath,
    selected_source_cover_ref: originalPath,
    local_covers: [{ candidate_cover_ref: originalPath, is_active: true }],
    other_art: [],
  });
  context.state.coverLookup.tasks = [{ id: 'fleet-save', status: 'completed' }];
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = {
    album,
    taskId: 'fleet-save',
    selectedRemoteId: 'candidate-1',
    possibleMatches: [{
      id: 'candidate-1',
      url: 'https://images.example/fleet-foxes.jpg',
      thumbnail_url: 'https://images.example/fleet-foxes-small.jpg',
      resolution: '599x543',
      width: 600,
      height: 543,
      display_only: false,
    }],
  };
  context.closeCoverLookupModal = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.renderCoverLookupModal = () => {};
  context.fetch = async () => ({
    ok: true,
    json: async () => ({
      ok: true,
      optimistic_cover_ref: downloadedPath,
      task: {
        id: 'fleet-save',
        status: 'running',
        save_generation: 'fleet-save-generation',
        job_contract: { job_kind: 'save_remote_selection' },
      },
    }),
  });

  await context.saveRemoteCoverFromLookup();

  const cached = context.cachedCoverLookupGalleryPayload(album);
  assert.equal(cached.selected_source_cover_ref, downloadedPath);
  assert.deepEqual(Array.from(cached.local_covers, item => [item.candidate_cover_ref, item.is_active]), [
    [downloadedPath, true],
    [originalPath, false],
  ]);
  // The new LOCAL card shows the remote card's own proxied preview; the page never requests the provider's host.
  const proxiedPreview = '/utilities/cover-lookup/remote-image?url=https%3A%2F%2Fimages.example%2Ffleet-foxes-small.jpg&key=candidate-1&size=480';
  assert.equal(cached.local_covers[0].preview_url, proxiedPreview);
  assert.equal(cached.local_covers[0].resolution, '599x543');
  assert.match(
    context.buildCoverLookupCard(cached.local_covers[0], 'local'),
    /src="\/utilities\/cover-lookup\/remote-image\?url=https%3A%2F%2Fimages\.example%2Ffleet-foxes-small\.jpg/,
  );
  assert.doesNotMatch(context.buildCoverLookupCard(cached.local_covers[0], 'local'), /src="https?:\/\/images\.example/);
  assert.match(
    context.buildCoverLookupCard(cached.local_covers[0], 'local'),
    /599x543/,
  );

  context.refreshCoverLookupGallery = async () => {
    assert.equal(context.state.coverLookup.modal.localCovers[0].candidate_cover_ref, downloadedPath);
    assert.equal(context.state.coverLookup.modal.localCovers[0].resolution, '599x543');
    assert.equal(context.state.coverLookup.modal.activeLocalSelectionRef, downloadedPath);
    assert.equal(context.state.coverLookup.modal.selectedRemoteId, '');
  };
  await context.openCoverLookupModal(album, { taskId: 'fleet-save' });
});

require('node:test')('failed accepted remote save restores the previously cached LOCAL selection', async () => {
  const album = { key: 'fleet-foxes', tracks: [{ path: 'N:/Music/Fleet Foxes/01.flac' }] };
  const originalGallery = {
    ok: true,
    local_inventory_complete: true,
    active_cover_ref: 'N:/Music/Fleet Foxes/original.jpg',
    selected_source_cover_ref: 'N:/Music/Fleet Foxes/original.jpg',
    local_covers: [{ candidate_cover_ref: 'N:/Music/Fleet Foxes/original.jpg', is_active: true }],
    other_art: [],
  };
  const context = loadHelper({
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    getAlbumPathSignature: () => 'fleet-foxes',
    getAlbumRequestKey: value => String(value?.key || ''),
    showToast: () => {},
  });
  context.cacheCoverLookupGalleryPayload(album, originalGallery);
  context.state.coverLookup.tasks = [{ id: 'fleet-save', status: 'completed' }];
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = {
    album,
    taskId: 'fleet-save',
    selectedRemoteId: 'candidate-1',
    possibleMatches: [{ id: 'candidate-1', url: 'https://images.example/fleet.jpg', display_only: false }],
  };
  context.closeCoverLookupModal = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.fetch = async () => ({
    ok: true,
    json: async () => ({
      ok: true,
      optimistic_cover_ref: 'N:/Music/Fleet Foxes/cover.jpg',
      task: { id: 'fleet-save', status: 'running', save_generation: 'new-save' },
    }),
  });

  await context.saveRemoteCoverFromLookup();
  context.applyCoverLookupTaskUpdates({
    id: 'fleet-save', status: 'failed', save_generation: 'new-save', message: 'Download failed.',
  });

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.cachedCoverLookupGalleryPayload(album))),
    originalGallery,
  );
});

require('node:test')('a linked-only remote save reopens with its REMOTE card selected and no LOCAL file selected', async () => {
  const album = { key: 'fleet-foxes', tracks: [{ path: 'N:/Music/Fleet Foxes/01.flac' }] };
  const remoteCover = {
    id: 'saved-remote:abc',
    url: 'https://images.example/spotify.jpg',
    thumbnail_url: 'https://images.example/spotify-thumb.jpg',
    source: 'spotify',
    width: 640,
    height: 640,
    resolution: '640x640',
  };
  const context = loadHelper({
    deepCloneJson: value => JSON.parse(JSON.stringify(value)),
    getAlbumPathSignature: () => 'fleet-foxes',
    getAlbumRequestKey: value => String(value?.key || ''),
    showToast: () => {},
  });
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    active_cover_ref: 'N:/Music/Fleet Foxes/cover.jpg',
    selected_source_cover_ref: 'N:/Music/Fleet Foxes/cover.jpg',
    local_covers: [{ candidate_cover_ref: 'N:/Music/Fleet Foxes/cover.jpg', is_active: true }],
    other_art: [],
  });
  context.state.coverLookup.tasks = [{ id: 'fleet-save', status: 'completed' }];
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal = {
    album,
    taskId: 'fleet-save',
    selectedRemoteId: 'spotify-1',
    possibleMatches: [{ id: 'spotify-1', url: remoteCover.url, source: 'spotify', display_only: true }],
  };
  context.closeCoverLookupModal = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.fetch = async () => ({
    ok: true,
    json: async () => ({
      ok: true,
      optimistic_cover_ref: '',
      optimistic_remote_cover: remoteCover,
      task: { id: 'fleet-save', status: 'running', save_generation: 'linked-save' },
    }),
  });

  await context.saveRemoteCoverFromLookup();

  const cached = JSON.parse(JSON.stringify(context.cachedCoverLookupGalleryPayload(album)));
  assert.deepEqual(cached.remote_cover, remoteCover);
  assert.equal(cached.selected_source_cover_ref, '');
  assert.deepEqual(cached.local_covers.map(cover => cover.is_active), [false]);

  // A LOCAL selection read from an earlier listing never outlives the saved linked remote cover.
  context.state.coverLookup.modal = { album, activeLocalSelectionRef: 'N:/Music/Fleet Foxes/cover.jpg', localCovers: [] };
  context.applyCoverLookupGalleryPayload({ ...cached, local_covers: [{ ...cached.local_covers[0] }] });
  assert.equal(context.state.coverLookup.modal.activeLocalSelectionRef, '');
});

require('node:test')('an unowned remote save cannot mutate the cached LOCAL gallery', () => {
  const album = { key: 'fleet-foxes' };
  const originalGallery = {
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: 'N:/Music/Fleet Foxes/original.jpg',
    local_covers: [{ candidate_cover_ref: 'N:/Music/Fleet Foxes/original.jpg', is_active: true }],
    other_art: [],
  };
  const context = loadHelper({ getAlbumRequestKey: value => String(value?.key || '') });
  context.cacheCoverLookupGalleryPayload(album, originalGallery);

  const previous = context.cacheOptimisticRemoteCoverGallery(
    album,
    { url: 'https://images.example/unowned.jpg' },
    'N:/Music/Fleet Foxes/cover.jpg',
    '',
  );

  assert.equal(previous, null);
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.cachedCoverLookupGalleryPayload(album))),
    originalGallery,
  );
});

require('node:test')('failed older save cannot roll back a newer optimistic cached LOCAL selection', () => {
  const album = { key: 'fleet-foxes' };
  const context = loadHelper({ getAlbumRequestKey: value => String(value?.key || '') });
  context.state.coverLookup.modal.album = null;
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: 'N:/Music/Fleet Foxes/original.jpg',
    local_covers: [{ candidate_cover_ref: 'N:/Music/Fleet Foxes/original.jpg', is_active: true }],
    other_art: [],
  });
  const beforeOlderSave = context.cacheOptimisticRemoteCoverGallery(
    album,
    { url: 'https://images.example/older.jpg' },
    'N:/Music/Fleet Foxes/older.jpg',
    'older-save',
  );
  context.cacheOptimisticRemoteCoverGallery(
    album,
    { url: 'https://images.example/newer.jpg' },
    'N:/Music/Fleet Foxes/newer.jpg',
    'newer-save',
  );

  context.restoreCoverLookupGalleryAfterRemoteSaveFailure(
    album,
    { previousGallery: beforeOlderSave },
    'older-save',
  );

  const cached = context.cachedCoverLookupGalleryPayload(album);
  assert.equal(cached.selected_source_cover_ref, 'N:/Music/Fleet Foxes/newer.jpg');
  assert.equal(
    cached.local_covers.find(cover => cover.candidate_cover_ref === cached.selected_source_cover_ref)?.pending_remote_save_task_id,
    'newer-save',
  );
});

require('node:test')('reopening Cover Lookup renders its cached gallery before refreshing', async () => {
  class TestButton { setAttribute(name, value) { this[name] = String(value); } }
  const overlay = { hidden: true, classList: { toggle() {} } };
  const saveButton = new TestButton();
  const album = { tracks: [{ path: 'N:/Music/Dissection/01.flac' }] };
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    document: {
      body: { classList: { add() {} } },
      getElementById: (id) => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-save-remote-button': saveButton,
      }[id] || null),
    },
    showToast: () => {},
  });
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_covers: [{ candidate_cover_ref: 'N:/Music/Dissection/cover.jpg' }, { candidate_cover_ref: 'N:/Music/Dissection/cover-existing-1.jpg' }],
    other_art: [],
  });
  context.renderCoverLookupModal = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.refreshCoverLookupGallery = async (showLoading) => {
    assert.equal(showLoading, false);
    assert.equal(context.state.coverLookup.modal.loading, false);
    assert.equal(context.state.coverLookup.modal.localCovers.length, 2);
  };

  await context.openCoverLookupModal(album);
});

require('node:test')('reopening Cover Lookup from a compact notification reuses the cached gallery', async () => {
  class TestButton { setAttribute(name, value) { this[name] = String(value); } }
  const overlay = { hidden: true, classList: { toggle() {} } };
  const fullAlbum = {
    key: 'mastodon::crack the skye',
    tracks: [{ path: 'N:/Music/Mastodon/Crack the Skye/01.flac' }],
  };
  const compactAlbum = { key: fullAlbum.key };
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    getAlbumRequestKey: (album) => String(album?.album_ref || album?.key || ''),
    document: {
      body: { classList: { add() {} } },
      getElementById: (id) => ({
        'cover-lookup-modal': overlay,
        'cover-lookup-save-remote-button': new TestButton(),
      }[id] || null),
    },
    showToast: () => {},
  });
  context.cacheCoverLookupGalleryPayload(fullAlbum, {
    ok: true,
    local_covers: [{ candidate_cover_ref: 'N:/Music/Mastodon/Crack the Skye/cover.jpg' }],
    other_art: [],
  });
  context.renderCoverLookupModal = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.refreshCoverLookupGallery = async (showLoading) => {
    assert.equal(showLoading, false);
    assert.equal(context.state.coverLookup.modal.loading, false);
    assert.equal(context.state.coverLookup.modal.localCovers.length, 1);
  };

  await context.openCoverLookupModal(compactAlbum);
});

require('node:test')('actioned terminal notifications render source-neutral Art chosen status', () => {
  const { context, bodyElement } = createDrawerHarness();
  context.state.coverLookup.tasks = [
    {
      id: 'pasted-zero', status: 'completed', result_kind: 'no-results',
      notification_action_taken: true, artist: 'Artist', album: 'Pasted cover',
    },
    {
      id: 'local-after-failure', status: 'failed',
      notification_action_taken: true, artist: 'Artist', album: 'Local after failure',
    },
    {
      id: 'local-after-cancel', status: 'canceled',
      notification_action_taken: true, artist: 'Artist', album: 'Local after cancel',
    },
    {
      id: 'unresolved-zero', status: 'completed', result_kind: 'no-results',
      notification_action_taken: false, artist: 'Artist', album: 'Unresolved',
    },
    {
      id: 'early-provider-choice', status: 'completed', result_kind: 'cover-updated',
      notification_action_taken: false, artist: 'Artist', album: 'Early choice',
    },
    {
      id: 'early-provider-save', status: 'running', job_contract: { job_kind: 'save_remote_selection' },
      notification_action_taken: false, artist: 'Artist', album: 'Early save',
    },
  ];

  context.renderCoverLookupDrawer();

  assert.equal((bodyElement.innerHTML.match(/Art chosen/g) || []).length, 3);
  assert.equal((bodyElement.innerHTML.match(/No covers found/g) || []).length, 1);
  assert.match(bodyElement.innerHTML, /Early choice/);
  assert.match(bodyElement.innerHTML, /Downloading/);
  assert.doesNotMatch(bodyElement.innerHTML, /Lookup failed|Canceled/);
});


{
  const { install } = require('../../../music_app/static/js/capability-ui.js');
  const policy = install({ getElementById: () => ({ textContent: JSON.stringify({
    allowed_actions: {}, client_surface: 'tv', denied_selectors: [],
    cover_provider_groups: ['services', 'cover_art_archive'],
  }) }) });
  const context = loadHelper({ window: { AlbumHavenCapabilities: policy } });
  const candidates = [
    { id: 'provider', url: 'https://example.test/provider.jpg', lookup_group: 'services' },
    { id: 'manual', url: 'https://example.test/manual.jpg', lookup_group: 'manual_links', source: 'spotify' },
    { id: 'unknown', url: 'https://example.test/unknown.jpg' },
  ];
  assert.deepEqual(Array.from(context.sanitizeCoverLookupPossibleMatches(candidates), item => item.id), ['provider']);
  const modal = context.state.coverLookup.modal;
  modal.possibleMatches = candidates;
  modal.selectedRemoteId = 'provider';
  modal.pendingLocalRef = '';
  context.selectRemoteCoverFromLookup('manual');
  assert.equal(modal.selectedRemoteId, 'provider', 'TV must reject programmatic manual candidate selection');
  context.selectLocalCoverFromLookup('private-cover.jpg');
  assert.equal(modal.pendingLocalRef, '', 'TV must reject programmatic local selection');
}


function savedSourceRevisionContext({ albumRevision = 'saved-revision', saving = false, sourceToken = 1790000000000 } = {}) {
  const context = loadHelper();
  vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'modal-and-overlay-helpers.js'), 'utf8'), context);
  context.state.coverRefreshTokens = { '/owned/Art/Front.jpg': sourceToken };
  context.state.coverLookup.modal.album = { cover_ref: '/owned/cover.jpg', cover_revision: albumRevision };
  context.state.coverLookup.modal.saving = saving;
  return context;
}

require('node:test')('every real local file is a choice on phone and desktop, byte-identical copies included', () => {
  // Owner 2026-11-16: "You show duplicate byte-for-byte covers if they exist as seaprate files."
  const body = { innerHTML: '' };
  let compact = true;
  const context = loadHelper({
    escapeHtml: value => String(value || ''),
    usesMobilePageLayout: () => compact,
    document: { getElementById: id => ({
      'cover-lookup-modal': { hidden: false },
      'cover-lookup-modal-body': body,
      'cover-lookup-modal-subtitle': { textContent: '' },
      'cover-lookup-modal-status': { textContent: '', classList: { toggle() {} } },
    }[id] || null) },
  });
  context.state.coverLookup.tasks = [];
  const modal = context.state.coverLookup.modal;
  modal.album = { name: 'Owned album' };
  const covers = [
    { candidate_cover_ref: '/owned/cover.jpg', is_active: true, cover_revision: 'saved' },
    { candidate_cover_ref: '/owned/Art/Front.jpg', cover_revision: 'saved' },
    { candidate_cover_ref: '/owned/alternate.jpg' },
  ];
  // The listing arrives in main's LOCAL order; every file of it is shown on every layout.
  const orderedPaths = Array.from(context.sortCoverLookupLocalCovers(covers), item => item.candidate_cover_ref);
  context.applyCoverLookupGalleryPayload({ active_cover_ref: '/owned/cover.jpg',
    selected_source_cover_ref: '/owned/Art/Front.jpg', local_covers: covers });
  const observed = [];
  context.buildCoverLookupCard = item => { observed.push(item.candidate_cover_ref); return item.candidate_cover_ref; };
  function render() { observed.length = 0; context.renderCoverLookupModal(); return [...observed]; }
  assert.deepEqual(render(), orderedPaths);
  assert.match(body.innerHTML, /LOCAL · 3 images/);
  compact = false;
  assert.deepEqual(render(), orderedPaths);
  assert.match(body.innerHTML, /LOCAL · 3 images/);
});
function savedSourceGallery(revision = 'saved-revision') {
  return { active_cover_ref: '/owned/cover.jpg', selected_source_cover_ref: '/owned/Art/Front.jpg',
    local_covers: [
      { candidate_cover_ref: '/owned/cover.jpg', is_active: true, cover_revision: revision },
      { candidate_cover_ref: '/owned/Art/Front.jpg', is_active: false, cover_revision: revision },
    ] };
}

require('node:test')('confirmed saved source revision replaces its older optimistic URL token', () => {
  const context = savedSourceRevisionContext();
  context.applyCoverLookupGalleryPayload(savedSourceGallery());
  assert.equal(context.state.coverRefreshTokens['/owned/Art/Front.jpg'], 'saved-revision');
  assert.equal(new URL(context.buildCoverUrl('/owned/Art/Front.jpg', { size: 480, revision: 'saved-revision' }),
    'http://localhost').searchParams.get('v'), 'saved-revision');
});

for (const [label, values] of [
  ['new save in progress', { albumRevision: 'saved-revision', saving: true, sourceToken: 1790000000001 }],
  ['new unconfirmed selection', { albumRevision: null, saving: false, sourceToken: 1790000000001 }],
  ['new committed selection', { albumRevision: 'new-revision', sourceToken: 'new-revision' }],
]) {
  require('node:test')(`an older source gallery cannot replace the token of a ${label}`, () => {
    const context = savedSourceRevisionContext(values);
    context.applyCoverLookupGalleryPayload(savedSourceGallery());
    assert.equal(context.state.coverRefreshTokens['/owned/Art/Front.jpg'], values.sourceToken);
    assert.equal(context.state.coverLookup.modal.album.cover_revision, values.albumRevision);
  });
}

require('node:test')('publishing album artwork advances the cover mutation revision', () => {
  const original = { key: 'artist::album', tracks: [{ path: '/album/01.flac' }] };
  const updated = { ...original, cover_ref: '/album/cover.jpg' };
  const context = loadHelper({
    state: {
      ui: {},
      coverLookup: { modal: { album: original, pastedImages: [], localCovers: [], otherArt: [] } },
    },
    getAlbumTrackPaths: (album) => (album?.tracks || []).map((track) => track.path),
    getUpdatedAlbumForTrackPaths: (albums) => albums[0],
    patchVisibleAlbumsByTrackPath() {},
    refreshRenderedAlbumCoverOnly() {},
    updateTrackModalIfStillShowingAlbum() {},
  });

  context.refreshCoverLookupAlbumArtwork(original, [updated]);

  assert.equal(context.state.ui.albumCoverMutationRevision, 1);
});

require('node:test')('a cover change drops only that album\'s prefetched details, before the views are patched', () => {
  const original = { key: 'artist::album', tracks: [{ path: '/album/01.flac' }] };
  const updated = { ...original, cover_ref: '/album/cover.jpg' };
  const events = [];
  const context = loadHelper({
    state: {
      ui: {},
      coverLookup: { modal: { album: original, pastedImages: [], localCovers: [], otherArt: [] } },
    },
    getAlbumTrackPaths: (album) => (album?.tracks || []).map((track) => track.path),
    getUpdatedAlbumForTrackPaths: (albums) => albums[0],
    invalidateHydratedTrackModalAlbumDetails(albums) { events.push(['invalidate', albums]); },
    patchVisibleAlbumsByTrackPath() { events.push(['patch']); },
    refreshRenderedAlbumCoverOnly() {},
    updateTrackModalIfStillShowingAlbum() {},
  });

  context.refreshCoverLookupAlbumArtwork(original, [updated]);

  assert.deepEqual(events.map(([name]) => name), ['invalidate', 'patch'],
    'a prefetched Album Details copy must not reopen with the old cover');
  assert.equal(events[0][1][0], original);
  assert.equal(events[0][1][1], updated);
});

require('node:test')('visible service cover previews receive eager browser priority', () => {
  const context = loadHelper({ escapeHtml: value => String(value ?? '') });
  const candidate = {
    id: 'service-candidate',
    source: 'spotify',
    album: 'Provider fixture',
    thumbnail_url: 'https://images.example/thumbnail.jpg',
  };

  const visible = context.buildCoverLookupCard(candidate, 'remote', true);
  const deferred = context.buildCoverLookupCard(candidate, 'remote', false);

  assert.match(visible, /loading="eager" fetchpriority="high"/);
  assert.match(deferred, /loading="lazy" fetchpriority="low"/);
  const deferredImage = deferred.match(/<img class="cover-lookup-art-preview-image"[^>]*>/)?.[0] || '';
  assert.match(deferredImage, /data-cover-lookup-deferred-src="\/utilities\/cover-lookup\/remote-image\?url=https%3A%2F%2Fimages\.example%2Fthumbnail\.jpg/);
  assert.doesNotMatch(deferredImage, /\ssrc=/);
});

require('node:test')('Cover Lookup opens at the top on web and mobile, even with a selected cover further down, then follows the user', () => {
  for (const mobile of [true, false]) {
    const selectedCard = { offsetTop: 820, offsetHeight: 180, closest: () => null, getBoundingClientRect: () => ({ top: 900 }) };
    const bodyElement = {
      innerHTML: '',
      scrollTop: 400, // a stale position from an earlier open
      clientHeight: 500,
      getBoundingClientRect: () => ({ top: 80 }),
      querySelector: (selector) => selector === '.cover-lookup-art-card.is-active' ? selectedCard : null,
    };
    const context = loadHelper({
      escapeHtml: (value) => String(value || ''),
      usesMobilePageLayout: () => mobile,
      document: {
        activeElement: null,
        getElementById: (id) => ({
          'cover-lookup-modal': { hidden: false },
          'cover-lookup-modal-body': bodyElement,
          'cover-lookup-modal-subtitle': { innerHTML: '' },
          'cover-lookup-modal-status': { textContent: '', classList: { toggle() {} } },
        }[id] || null),
      },
    });
    context.captureCoverLookupModalScrollAnchor = () => null;
    context.restoreCoverLookupModalScrollAnchor = () => {};
    context.state.coverLookup.modal = {
      album: { album_artist: 'Artist', name: 'Selected Album' },
      loading: false,
      initialScrollPending: true,
      initialScrollTop: null,
      selectedRemoteId: 'selected-cover',
      localCovers: [],
      pastedImages: [],
      otherArt: [],
      possibleMatches: [{
        id: 'selected-cover', source: 'discogs', source_label: 'Discogs', lookup_group: 'services',
        art_kind: 'cover', url: 'https://images.example/selected.jpg',
      }],
    };

    context.renderCoverLookupModal();

    assert.equal(bodyElement.scrollTop, 0, `${mobile ? 'mobile' : 'web'}: the gallery opens at the top, not at the selected cover`);
    assert.equal(context.state.coverLookup.modal.initialScrollPending, false);
    bodyElement.scrollTop = 120;
    context.renderCoverLookupModal();
    assert.equal(bodyElement.scrollTop, 120, 'later renders preserve the user position');
  }
});

require('node:test')('Cover Lookup shows the suggested cover once in an opening, and only while the user has not scrolled', () => {
  const openedLookup = () => {
    const shown = { suggested: false, scrolls: 0 };
    const bodyElement = {
      innerHTML: '', scrollTop: 400, clientHeight: 500,
      getBoundingClientRect: () => ({ top: 80 }),
      querySelector: (selector) => (shown.suggested && selector.includes('.is-suggested')
        ? { scrollIntoView: () => { shown.scrolls += 1; bodyElement.scrollTop = 640; } } : null),
    };
    const context = loadHelper({
      escapeHtml: (value) => String(value || ''),
      usesMobilePageLayout: () => false,
      document: {
        activeElement: null,
        getElementById: (id) => ({
          'cover-lookup-modal': { hidden: false },
          'cover-lookup-modal-body': bodyElement,
          'cover-lookup-modal-subtitle': { innerHTML: '' },
          'cover-lookup-modal-status': { textContent: '', classList: { toggle() {} } },
        }[id] || null),
      },
    });
    context.captureCoverLookupModalScrollAnchor = () => ({ scrollTop: bodyElement.scrollTop, itemKey: '', offsetTop: 0 });
    context.restoreCoverLookupModalScrollAnchor = () => {};
    context.state.coverLookup.modal = {
      album: { album_artist: 'Artist', name: 'Album' }, loading: false,
      initialScrollPending: true, suggestionScrollPending: true, initialScrollTop: null,
      localCovers: [], pastedImages: [], otherArt: [], possibleMatches: [],
    };
    return { shown, bodyElement, render: () => context.renderCoverLookupModal(), modal: context.state.coverLookup.modal };
  };

  const known = openedLookup();
  known.shown.suggested = true;
  known.render();
  assert.equal(known.bodyElement.scrollTop, 640, 'a suggestion known at the opening is where it opens');
  known.render();
  assert.equal(known.shown.scrolls, 1, 'a later render does not go there again');

  // LOCAL still being read: its cards push the suggestion down, so the opening settles on it again.
  const settling = openedLookup();
  settling.shown.suggested = true;
  settling.modal.localInventoryPending = true;
  settling.render();
  settling.modal.localInventoryPending = false;
  settling.render();
  settling.render();
  assert.equal(settling.shown.scrolls, 2);

  const late = openedLookup();
  late.render();
  assert.equal(late.bodyElement.scrollTop, 0, 'without a suggestion it opens at the top');
  late.shown.suggested = true;
  late.render();
  assert.equal(late.bodyElement.scrollTop, 640, 'one that arrives later is shown');
  late.bodyElement.scrollTop = 0;
  late.render();
  assert.equal(late.bodyElement.scrollTop, 0, 'once in an opening');

  const scrolled = openedLookup();
  scrolled.render();
  scrolled.bodyElement.scrollTop = 120;
  scrolled.shown.suggested = true;
  scrolled.render();
  assert.equal(scrolled.bodyElement.scrollTop, 120, 'a user who has scrolled keeps the place');
  scrolled.bodyElement.scrollTop = 0;
  scrolled.render();
  assert.equal(scrolled.shown.scrolls, 0);
});

require('node:test')('staged extracted images retain decoded resolution on their cover card', async () => {
  let bitmapClosed = false;
  class TestBlob {
    constructor() {
      this.name = 'front.jpg';
      this.type = 'image/jpeg';
      this.size = 1234;
    }
  }
  class TestFileReader {
    readAsDataURL() {
      this.result = 'data:image/jpeg;base64,AAAA';
      this.onload();
    }
  }
  const context = loadHelper({
    Blob: TestBlob,
    escapeHtml: (value) => String(value || ''),
    FileReader: TestFileReader,
    createImageBitmap: async () => ({
      width: 1200,
      height: 800,
      close() { bitmapClosed = true; },
    }),
    URL: {
      createObjectURL: () => 'blob:staged-cover',
      revokeObjectURL() {},
    },
  });
  context.renderCoverLookupModal = () => {};
  context.state.coverLookup.modal.pastedImages = [];
  context.state.coverLookup.modal.manualImageAttachments = [];

  await context.addPastedImageToCoverLookup(new TestBlob());

  const [image] = context.state.coverLookup.modal.manualImageAttachments;
  assert.equal(image.width, 1200);
  assert.equal(image.height, 800);
  assert.equal(bitmapClosed, true);
  assert.match(context.buildCoverLookupCard(image, 'pasted'), /1200x800/);
});

require('node:test')('adding files renders a pending image card before file decoding finishes', async () => {
  let pendingReader = null;
  class TestBlob {
    constructor() {
      this.name = 'slow-front.jpg';
      this.type = 'image/jpeg';
      this.size = 1234;
    }
  }
  class TestFileReader {
    constructor() {
      pendingReader = this;
    }

    readAsDataURL() {}
  }
  const renderStates = [];
  const context = loadHelper({
    Blob: TestBlob,
    FileReader: TestFileReader,
    createImageBitmap: async () => ({ width: 1200, height: 800, close() {} }),
    URL: { createObjectURL: () => 'blob:slow-cover', revokeObjectURL() {} },
  });
  context.renderCoverLookupModal = () => {
    renderStates.push(context.state.coverLookup.modal.manualPendingCount || 0);
  };
  context.state.coverLookup.modal.pastedImages = [];
  context.state.coverLookup.modal.manualImageAttachments = [];

  const addPromise = context.addCoverLookupFiles([new TestBlob()]);
  await Promise.resolve();

  assert.equal(renderStates[0], 1);
  assert.equal(context.state.coverLookup.modal.manualImageAttachments.length, 0);

  pendingReader.result = 'data:image/jpeg;base64,AAAA';
  pendingReader.onload();
  await addPromise;

  assert.equal(renderStates.at(-1), 0);
  assert.equal(context.state.coverLookup.modal.manualImageAttachments.length, 1);
});

require('node:test')('extracting a staged image leaves art unchosen until Save', () => {
  const album = {
    album_artist: 'Extractor Artist',
    name: 'Extractor Album',
    tracks: [{ path: 'C:/Music/Extractor/01.flac' }],
  };
  for (const status of ['completed', 'running']) {
    const calls = [];
    const context = loadHelper();
    context.state.coverLookup.tasks = [{
      id: `extractor-${status}`,
      status,
      notification_action_taken: false,
      album_payload: album,
    }];
    context.state.coverLookup.modal = {
      album,
      taskId: `extractor-${status}`,
      pastedImages: [],
      manualImageAttachments: [{
        id: `staged-${status}`,
        data_url: 'data:image/jpeg;base64,AAAA',
      }],
    };
    context.markCoverLookupTaskActionTaken = (taskId, selectedAlbum) => {
      calls.push({ taskId, selectedAlbum });
    };
    context.renderCoverLookupDrawer = () => {};

    assert.equal(context.extractCoverLookupPendingAttachments(), '', 'no local card matched');
    assert.equal(calls.length, 0);
    assert.equal(context.state.coverLookup.tasks[0].notification_action_taken, false);
    assert.equal(context.state.coverLookup.modal.pastedImages[0].id, `staged-${status}`);
    assert.equal(context.state.coverLookup.modal.manualImageAttachments.length, 0);
  }
});

require('node:test')('a new running lookup keeps cached candidates until replacement results settle', () => {
  const { context } = createDrawerHarness();
  Object.assign(context.state.coverLookup.modal, {
    candidateGeneration: 'previous-lookup',
    possibleMatches: [{
      id: 'cached-discogs',
      url: 'https://images.example/cached-discogs.jpg',
      source: 'discogs',
      art_kind: 'cover',
    }],
    selectedRemoteId: '',
    remoteSelectionOverrideGeneration: '',
    remoteSelectionOverrideCandidateId: '',
    remoteSelectionOverrideUrl: '',
  });

  context.applyCoverLookupCandidateSource({
    generation: 'replacement-lookup',
    status: 'running',
    revision: 1,
    bestCandidateId: '',
    candidates: [],
  });

  assert.equal(context.state.coverLookup.modal.possibleMatches.length, 1);
  assert.equal(context.state.coverLookup.modal.possibleMatches[0].id, 'cached-discogs');
  assert.equal(
    context.state.coverLookup.modal.selectedRemoteId,
    '',
    'a retained card must not become the new lookup generation selection without a click',
  );
});

require('node:test')('progressive candidates only append within the same search generation', () => {
  const { context } = createDrawerHarness();
  Object.assign(context.state.coverLookup.modal, {
    candidateGeneration: 'progressive-lookup',
    candidateRevision: 2,
    possibleMatches: [
      { id: 'discogs-first', url: 'https://images.example/discogs-first.jpg' },
      { id: 'apple-second', url: 'https://images.example/apple-second.jpg' },
    ],
    selectedRemoteId: '',
    remoteSelectionOverrideGeneration: '',
    remoteSelectionOverrideCandidateId: '',
    remoteSelectionOverrideUrl: '',
  });

  context.applyCoverLookupCandidateSource({
    generation: 'progressive-lookup',
    status: 'running',
    revision: 3,
    bestCandidateId: '',
    candidates: [
      { id: 'discogs-first', url: 'https://images.example/discogs-first.jpg' },
      { id: 'caa-third', url: 'https://images.example/caa-third.jpg' },
    ],
  });

  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, (candidate) => candidate.id),
    ['discogs-first', 'apple-second', 'caa-third'],
    'an intermediate provider publication must not remove or reorder visible cards',
  );
  assert.equal(context.state.coverLookup.modal.candidateRevision, 3);

  context.applyCoverLookupCandidateSource({
    generation: 'progressive-lookup',
    status: 'running',
    revision: 0,
    bestCandidateId: '',
    candidates: [{ id: 'spotify-fourth', url: 'https://images.example/spotify-fourth.jpg' }],
  });

  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, (candidate) => candidate.id),
    ['discogs-first', 'apple-second', 'caa-third', 'spotify-fourth'],
    'a revisionless live task publication is not proof that its new candidate is stale',
  );
  assert.equal(context.state.coverLookup.modal.candidateRevision, 3);

  context.applyCoverLookupCandidateSource({
    generation: 'progressive-lookup',
    status: 'running',
    revision: 2,
    bestCandidateId: '',
    candidates: [{ id: 'discogs-first', url: 'https://images.example/discogs-first.jpg' }],
  });

  assert.deepEqual(
    Array.from(context.state.coverLookup.modal.possibleMatches, (candidate) => candidate.id),
    ['discogs-first', 'apple-second', 'caa-third', 'spotify-fourth'],
    'a stale poll response must not collapse a progressively populated section',
  );
  assert.equal(context.state.coverLookup.modal.candidateRevision, 3);
});

require('node:test')('UUID generation formatting retains a progressive remote override', () => {
  const context = loadHelper();
  const generation = '699803380ccd46e0b1fe89fc61de666a';
  context.state.coverLookup.modal = {
    candidateGeneration: generation,
    remoteSelectionOverrideGeneration: generation,
    remoteSelectionOverrideCandidateId: 'user-choice',
    remoteSelectionOverrideUrl: 'https://images.example/user-choice.jpg',
    selectedRemoteId: 'user-choice',
    pendingLocalRef: '',
    pendingPastedImageId: '',
    activeLocalSelectionRef: '',
    localCovers: [],
  };

  context.applyCoverLookupCandidateSource({
    generation: '69980338-0ccd-46e0-b1fe-89fc61de666a',
    bestCandidateId: 'later-best',
    candidates: [
      { id: 'later-best', url: 'https://images.example/later-best.jpg', art_kind: 'cover' },
      { id: 'user-choice', url: 'https://images.example/user-choice.jpg', art_kind: 'cover' },
    ],
  });

  assert.equal(context.state.coverLookup.modal.selectedRemoteId, 'user-choice');
});

require('node:test')('deferred previews start after the prioritized preview loads and paints', () => {
  const context = loadHelper();
  const callbacks = [];
  const listeners = {};
  const priorityImage = {
    complete: false,
    addEventListener: (name, callback) => { listeners[name] = callback; },
  };
  const attributes = { 'data-cover-lookup-deferred-src': '/covers/deferred.jpg' };
  const deferredImage = {
    src: '',
    getAttribute: name => attributes[name] || '',
    removeAttribute: name => { delete attributes[name]; },
  };
  const root = {
    querySelector: () => priorityImage,
    querySelectorAll: () => [deferredImage],
  };
  context.window.requestAnimationFrame = callback => { callbacks.push(callback); };

  context.scheduleDeferredCoverLookupPreviews(root);
  assert.equal(deferredImage.src, '');
  listeners.load();
  callbacks.shift()();
  assert.equal(deferredImage.src, '');
  callbacks.shift()();
  assert.equal(deferredImage.src, '/covers/deferred.jpg');
  assert.equal(attributes['data-cover-lookup-deferred-src'], undefined);
});

require('node:test')('deferred previews have a bounded fallback when the prioritized preview stalls', () => {
  const context = loadHelper();
  const frames = [];
  const timeouts = [];
  const priorityImage = {
    complete: false,
    addEventListener() {},
  };
  const attributes = { 'data-cover-lookup-deferred-src': '/covers/deferred.jpg' };
  const deferredImage = {
    src: '',
    getAttribute: name => attributes[name] || '',
    removeAttribute: name => { delete attributes[name]; },
  };
  const root = {
    querySelector: () => priorityImage,
    querySelectorAll: () => [deferredImage],
  };
  context.window.requestAnimationFrame = callback => { frames.push(callback); };
  context.window.setTimeout = (callback, delay) => {
    timeouts.push({ callback, delay });
    return timeouts.length;
  };

  context.scheduleDeferredCoverLookupPreviews(root);
  assert.equal(timeouts.length, 1);
  assert.equal(timeouts[0].delay, 500);
  timeouts[0].callback();
  frames.shift()();
  frames.shift()();

  assert.equal(deferredImage.src, '/covers/deferred.jpg');
});

require('node:test')('only the first service cover preview receives eager browser priority', () => {
  const bodyElement = { innerHTML: '', scrollTop: 0 };
  const context = loadHelper({ escapeHtml: value => String(value ?? '') });
  context.getCoverLookupModalElements = () => ({
    overlay: {},
    body: bodyElement,
    subtitle: { textContent: '' },
    status: null,
    saveRemote: null,
  });
  context.captureCoverLookupModalScrollAnchor = () => null;
  context.restoreCoverLookupModalScrollAnchor = () => {};
  context.state.coverLookup.modal = {
    album: { album_artist: 'Artist', name: 'Album' },
    loading: false,
    localCovers: [],
    pastedImages: [],
    otherArt: [],
    possibleMatches: Array.from({ length: 4 }, (_value, index) => ({
      id: `service-${index + 1}`,
      source: 'spotify',
      album: 'Provider fixture',
      thumbnail_url: `https://images.example/service-${index + 1}.jpg`,
    })),
  };

  context.renderCoverLookupModal();

  assert.equal((bodyElement.innerHTML.match(/loading="eager" fetchpriority="high"/g) || []).length, 1);
  assert.equal((bodyElement.innerHTML.match(/loading="lazy" fetchpriority="low"/g) || []).length, 3);
});

require('node:test')('the leading remote card loads its preview first when another provider renders before services', () => {
  const context = loadHelper({ escapeHtml: value => String(value ?? '') });
  const markup = context.buildCoverLookupPossibleMatchesMarkup([
    {
      id: 'caa-front',
      source: 'cover_art_archive',
      lookup_group: 'cover_art_archive',
      thumbnail_url: 'https://images.example/caa-front.jpg',
    },
    {
      id: 'apple-cover',
      source: 'apple',
      thumbnail_url: 'https://images.example/apple-cover.jpg',
    },
  ]);
  const images = markup.match(/<img class="cover-lookup-art-preview-image"[^>]*>/g) || [];

  assert.equal(images.length, 2);
  assert.match(images[0], /\ssrc="\/utilities\/cover-lookup\/remote-image\?url=https%3A%2F%2Fimages\.example%2Fcaa-front\.jpg/);
  assert.match(images[0], /loading="eager" fetchpriority="high"/);
  assert.doesNotMatch(images[0], /data-cover-lookup-deferred-src/);
  assert.match(images[1], /data-cover-lookup-deferred-src=/);
  assert.doesNotMatch(images[1], /\ssrc=/);
});

require('node:test')('progressive provider rendering appends without moving existing cards', () => {
  const bodyElement = { innerHTML: '', scrollTop: 0 };
  const context = loadHelper({ escapeHtml: value => String(value ?? '') });
  context.getCoverLookupModalElements = () => ({
    overlay: {},
    body: bodyElement,
    subtitle: { textContent: '' },
    status: null,
    saveRemote: null,
  });
  context.captureCoverLookupModalScrollAnchor = () => null;
  context.restoreCoverLookupModalScrollAnchor = () => {};
  context.state.coverLookup.modal = {
    album: { album_artist: 'Artist', name: 'Album' },
    loading: false,
    localCovers: [],
    pastedImages: [],
    otherArt: [],
    possibleMatches: [],
    selectedRemoteId: '',
    remoteSelectionOverrideGeneration: '',
    remoteSelectionOverrideCandidateId: '',
    remoteSelectionOverrideUrl: '',
  };
  const initialCandidates = [
    {
      id: 'apple-first',
      source: 'apple',
      art_kind: 'cover',
      url: 'https://images.example/apple.jpg',
    },
    {
      id: 'manual-front-second',
      source: 'direct_url',
      lookup_group: 'manual_links',
      art_kind: 'cover',
      url: 'https://images.example/manual-front.jpg',
    },
    {
      id: 'manual-other-third',
      source: 'direct_url',
      lookup_group: 'manual_links',
      art_kind: 'other',
      url: 'https://images.example/manual-other.jpg',
    },
  ];

  context.applyCoverLookupCandidateSource({
    generation: 'progressive-render-order',
    status: 'running',
    revision: 1,
    candidates: initialCandidates,
  });
  context.renderCoverLookupModal();
  const initialOrder = Array.from(
    bodyElement.innerHTML.matchAll(/data-cover-lookup-item-key="remote:([^"]+)"/g),
    match => match[1],
  );
  assert.deepEqual(initialOrder, initialCandidates.map(candidate => candidate.id));

  const laterCandidates = [
    ...initialCandidates,
    {
      id: 'discogs-front-fourth',
      source: 'discogs',
      art_kind: 'cover',
      url: 'https://images.example/discogs-front.jpg',
    },
    {
      id: 'discogs-other-fifth',
      source: 'discogs',
      art_kind: 'other',
      url: 'https://images.example/discogs-other.jpg',
    },
    {
      id: 'caa-front-sixth',
      source: 'cover_art_archive',
      lookup_group: 'cover_art_archive',
      art_kind: 'cover',
      url: 'https://images.example/caa-front.jpg',
    },
  ];
  context.applyCoverLookupCandidateSource({
    generation: 'progressive-render-order',
    status: 'running',
    revision: 2,
    candidates: laterCandidates,
  });
  context.renderCoverLookupModal();
  const progressiveOrder = Array.from(
    bodyElement.innerHTML.matchAll(/data-cover-lookup-item-key="remote:([^"]+)"/g),
    match => match[1],
  );

  assert.deepEqual(
    progressiveOrder,
    laterCandidates.map(candidate => candidate.id),
    'new provider cards append after every card already visible in the modal',
  );
});

require('node:test')('loading Cover Lookup shows each cached candidate once, in its final POSSIBLE MATCHES place', () => {
  const bodyElement = { innerHTML: '', scrollTop: 0 };
  const context = loadHelper({ escapeHtml: (value) => String(value ?? '') });
  context.getCoverLookupModalElements = () => ({
    overlay: {},
    body: bodyElement,
    subtitle: { textContent: '' },
    status: null,
    saveRemote: null,
  });
  const candidates = ['first', 'second', 'third'].map((id) => ({
    id,
    source: 'apple',
    art_kind: 'cover',
    url: `https://images.example/${id}.jpg`,
    thumbnail_url: `https://images.example/${id}-thumb.jpg`,
  }));
  context.state.coverLookup.modal = {
    album: { album_artist: 'Artist', name: 'Album' },
    loading: true,
    expectedRemoteCount: 3,
    localCovers: [],
    pastedImages: [],
    otherArt: [],
    possibleMatches: candidates,
  };

  context.renderCoverLookupModal();

  for (const { id } of candidates) {
    assert.equal(
      (bodyElement.innerHTML.match(new RegExp(`data-select-remote-cover="${id}"`, 'g')) || []).length,
      1,
      `${id} renders once while LOCAL loads`,
    );
  }
  assert.doesNotMatch(bodyElement.innerHTML, />REMOTE ·/);
  assert.match(bodyElement.innerHTML, />POSSIBLE MATCHES · 3 images</);
  assert.doesNotMatch(bodyElement.innerHTML, /data-cover-lookup-loading-section/, 'every counted candidate is already a card');
});

require('node:test')('loading Cover Lookup from a notification shows the album cover at once and one placeholder per unknown candidate', () => {
  const bodyElement = { innerHTML: '', scrollTop: 0 };
  const context = loadHelper({ escapeHtml: (value) => String(value ?? '') });
  context.getCoverLookupModalElements = () => ({ overlay: {}, body: bodyElement, subtitle: { textContent: '' }, status: null, saveRemote: null });
  context.state.coverLookup.modal = {
    album: { album_artist: 'Muse', name: 'Drones', cover_preview_url: '/cover/ref?size=480&v=1' },
    loading: true,
    expectedRemoteCount: 3,
    localCovers: [],
    pastedImages: [],
    otherArt: [],
    possibleMatches: [{ id: 'known', source: 'apple', art_kind: 'cover', url: 'https://images.example/known.jpg' }],
  };

  context.renderCoverLookupModal();

  const markup = bodyElement.innerHTML;
  assert.match(markup, />LOCAL · 1 image</);
  assert.match(markup, /data-cover-lookup-loading-section="local"[\s\S]*src="\/cover\/ref\?size=480&v=1"/, 'the album cover shows at once');
  assert.doesNotMatch(markup, />REMOTE ·/);
  assert.match(markup, />POSSIBLE MATCHES · 3 images</);
  assert.equal((markup.match(/data-select-remote-cover="known"/g) || []).length, 1);
  assert.equal((markup.match(/data-cover-lookup-loading-section="possible-matches"/g) || []).length, 2);
});

require('node:test')('loading Cover Lookup renders only known gallery card placeholders', () => {
  const bodyElement = { innerHTML: '', scrollTop: 0 };
  const context = loadHelper({ escapeHtml: (value) => String(value ?? '') });
  context.getCoverLookupModalElements = () => ({
    overlay: {},
    body: bodyElement,
    subtitle: { textContent: '' },
    status: null,
    saveRemote: null,
  });
  context.state.coverLookup.modal = {
    album: { album_artist: 'Artist', name: 'Album' },
    loading: true,
    expectedRemoteCount: 4,
    localCovers: [],
    pastedImages: [],
    otherArt: [],
    possibleMatches: [],
  };

  context.renderCoverLookupModal();

  assert.match(bodyElement.innerHTML, /cover-lookup-gallery-loading/);
  assert.match(bodyElement.innerHTML, /cover-lookup-task-loading-line/);
  // LOCAL is a still heading with no count and no placeholder until its listing answers.
  assert.match(bodyElement.innerHTML, />LOCAL</);
  assert.doesNotMatch(bodyElement.innerHTML, /LOCAL ·/);
  assert.doesNotMatch(bodyElement.innerHTML, /data-cover-lookup-loading-section="local"/);
  assert.doesNotMatch(bodyElement.innerHTML, />OTHER ART</);
  // COVER-LOOKUP-INSTANT-01: the counted candidates wait in POSSIBLE MATCHES, where their cards land, one each;
  // REMOTE (the saved remote cover) shows nothing for them.
  assert.doesNotMatch(bodyElement.innerHTML, />REMOTE ·/);
  assert.doesNotMatch(bodyElement.innerHTML, /data-cover-lookup-loading-section="remote"/);
  assert.match(bodyElement.innerHTML, />POSSIBLE MATCHES · 4 images</);
  assert.match(bodyElement.innerHTML, />MANUAL SEARCH</);
  assert.equal(
    (bodyElement.innerHTML.match(/data-cover-lookup-loading-section="possible-matches"/g) || []).length,
    4,
  );
  assert.ok(
    bodyElement.innerHTML.indexOf('POSSIBLE MATCHES · 4 images') < bodyElement.innerHTML.indexOf('data-cover-lookup-loading-section="possible-matches"'),
    'the placeholders sit under the POSSIBLE MATCHES heading',
  );
  assert.doesNotMatch(bodyElement.innerHTML, /No images in album folder/);
});

require('node:test')('notification polling rerenders when the selected user cover preview changes', async () => {
  let previewUrl = '/cover?album=temple&v=before';
  const renderOptions = [];
  const context = loadHelper({
    fetch: async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        tasks: [{
          id: 'temple-task',
          status: 'completed',
          artist: 'Тампль',
          album: 'Премьера на Зиланте 2000',
          notification_action_taken: true,
          current_user_cover_preview_url: previewUrl,
        }],
      }),
    }),
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    updateCoverLookupNotificationCounts: () => {},
    applyCoverLookupTaskUpdates: () => {},
    stopCoverLookupPollingIfIdle: () => {},
  });
  context.state.coverLookup.tasks = [];
  context.state.coverLookup.modal = { taskId: '' };
  context.renderCoverLookupDrawer = (options) => { renderOptions.push(options || {}); };

  await context.loadCoverLookupTasks({ toast: false });
  const initialRenderCount = renderOptions.length;
  assert.ok(initialRenderCount > 0);

  previewUrl = '/cover?album=temple&v=selected';
  await context.loadCoverLookupTasks({ toast: false });

  assert.equal(context.state.coverLookup.tasks[0].current_user_cover_preview_url, previewUrl);
  assert.equal(renderOptions.length, initialRenderCount + 1);
  assert.deepEqual(Array.from(renderOptions.at(-1).taskIds), ['temple-task']);
});

require('node:test')('poll acknowledgement does not rerender an already-updated notification list', async () => {
  const task = {
    id: 'saved-task',
    status: 'completed',
    notification_action_taken: true,
    current_user_cover_preview_url: '/cover?saved=1',
  };
  const context = loadHelper({
    fetch: async () => ({
      ok: true,
      json: async () => ({ ok: true, tasks: [{ ...task }] }),
    }),
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    updateCoverLookupNotificationCounts: () => {},
    applyCoverLookupTaskUpdates: () => {},
    stopCoverLookupPollingIfIdle: () => {},
  });
  context.state.coverLookup.tasks = [{ ...task }];
  context.state.coverLookup.tasksHydrated = true;
  context.state.coverLookup.tasksSnapshot = 'stale-before-optimistic-update';
  let renderCount = 0;
  context.renderCoverLookupDrawer = () => { renderCount += 1; };

  await context.loadCoverLookupTasks({ toast: false });

  assert.equal(renderCount, 0);
});

require('node:test')('changed notification card keeps its keyed outer node mounted', () => {
  const attributes = new Map([
    ['data-open-cover-lookup-task', 'stable-task'],
    ['class', 'cover-lookup-task-card is-failed'],
  ]);
  const retained = {
    outerHTML: '<article data-open-cover-lookup-task="stable-task" class="cover-lookup-task-card is-failed">Failed</article>',
    innerHTML: 'Failed',
    getAttribute: (name) => attributes.get(name) || '',
    getAttributeNames: () => Array.from(attributes.keys()),
    hasAttribute: (name) => attributes.has(name),
    removeAttribute: (name) => attributes.delete(name),
    setAttribute: (name, value) => attributes.set(name, value),
    querySelector: () => null,
  };
  const replacementAttributes = new Map([
    ['data-open-cover-lookup-task', 'stable-task'],
    ['class', 'cover-lookup-task-card is-completed'],
  ]);
  const replacement = {
    outerHTML: '<article data-open-cover-lookup-task="stable-task" class="cover-lookup-task-card is-completed">Art chosen</article>',
    innerHTML: 'Art chosen',
    getAttribute: (name) => replacementAttributes.get(name) || '',
    getAttributeNames: () => Array.from(replacementAttributes.keys()),
    hasAttribute: (name) => replacementAttributes.has(name),
    querySelector: () => null,
    replaceWith(value) { this.replacedWith = value; },
  };
  let rendered = false;
  const body = {
    querySelectorAll: () => [rendered ? replacement : retained],
  };
  Object.defineProperty(body, 'innerHTML', {
    get: () => '',
    set: () => { rendered = true; },
  });
  const { context } = createDrawerHarness();

  context.replaceCoverLookupDrawerMarkup(body, replacement.outerHTML);

  assert.strictEqual(replacement.replacedWith, retained);
  assert.equal(retained.innerHTML, 'Art chosen');
  assert.equal(attributes.get('class'), 'cover-lookup-task-card is-completed');
});

require('node:test')('retry immediately resets the existing card label tone and progress', async () => {
  const album = { album_artist: 'Eden', name: 'Eden', year: 2020 };
  let resolveFetch;
  const context = loadHelper({
    fetch: () => new Promise((resolve) => { resolveFetch = resolve; }),
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
  });
  context.state.coverLookup.tasks = [{
    id: 'eden-task',
    status: 'failed',
    progress: 100,
    progress_label: 'Lookup failed',
    message: 'Lookup failed',
    album_payload: album,
  }];
  const renderOptions = [];
  context.renderCoverLookupDrawer = (options) => renderOptions.push(options);
  context.loadCoverLookupTasks = async () => {};

  const retryRequest = context.startCoverLookupForAlbum(album, {
    backgroundOnly: true,
    taskId: 'eden-task',
  });
  await Promise.resolve();

  assert.equal(context.state.coverLookup.tasks.length, 1);
  assert.equal(context.state.coverLookup.tasks[0].status, 'running');
  assert.equal(context.state.coverLookup.tasks[0].progress, 0);
  assert.equal(context.state.coverLookup.tasks[0].progress_label, 'Searching...');
  assert.equal(context.state.coverLookup.tasks[0].message, '');
  assert.equal(renderOptions[0]?.preserveInteraction, false);
  const { context: drawerContext, bodyElement } = createDrawerHarness();
  drawerContext.state.coverLookup.tasks = [
    JSON.parse(JSON.stringify(context.state.coverLookup.tasks[0])),
  ];
  drawerContext.renderCoverLookupDrawer({ preserveInteraction: false });
  assert.match(bodyElement.innerHTML, /is-running[^>]*>Searching</);
  assert.match(bodyElement.innerHTML, /width:\s*0%/);
  assert.doesNotMatch(bodyElement.innerHTML, /is-failed/);
  resolveFetch({
    ok: true,
    json: async () => ({
      ok: true,
      task: {
        id: 'eden-task',
        status: 'pending',
        progress: 0,
        progress_label: 'Queued',
        message: '',
      },
    }),
  });
  await retryRequest;
});

require('node:test')('cover application from Album Details immediately publishes only matching notification artwork', () => {
  const renders = [];
  const album = { key: 'hunchback', cover_selection_origin: 'user', cover_preview_url: '/old.jpg' };
  const unrelated = { id: 'other', album_payload: { key: 'other' }, current_user_cover_preview_url: '/other.jpg' };
  const context = loadHelper({
    persistCoverLookupNotificationTasks: () => {},
    buildAlbumDisplayCoverUrl: album => album.cover_preview_url,
  });
  context.renderCoverLookupDrawer = options => renders.push(options);
  context.state.coverLookup.modal = { album, taskId: '', open: true };
  context.state.coverLookup.tasks = [
    { id: 'hunchback-task', album_payload: album, current_user_cover_preview_url: '/old.jpg' }, unrelated,
  ];
  context.syncCoverLookupAlbumReferences([{ ...album, cover_preview_url: '/new.jpg' }]);
  assert.equal(context.state.coverLookup.tasks[0].current_user_cover_preview_url, '/new.jpg');
  assert.strictEqual(context.state.coverLookup.tasks[1], unrelated);
  assert.equal(context.state.coverLookup.modal.open, true);
  assert.deepEqual(JSON.parse(JSON.stringify(renders)), [{ taskIds: ['hunchback-task'], preserveInteraction: false }]);
});

require('node:test')('optimistic notification art updates without marking a running lookup as chosen and rollback restores its suggestion', () => {
  const context = loadHelper({
    persistCoverLookupNotificationTasks: () => {},
    buildAlbumDisplayCoverUrl: () => '/applied.jpg',
  });
  context.renderCoverLookupDrawer = () => {};
  const album = { key: 'hunchback', name: 'Hunchback', album_artist: 'Cast' };
  context.state.coverLookup.optimisticAlbumCovers = { 'hunchback::Hunchback::Cast': { src: '/applied.jpg' } };
  context.state.coverLookup.tasks = [{ id: 'task', status: 'running', album_payload: album, best_candidate: { id: 'suggested', preview_url: '/suggested.jpg' } }];
  context.syncCoverLookupAlbumReferences([album]);
  assert.equal(context.state.coverLookup.tasks[0].current_user_cover_preview_url, '/applied.jpg');
  assert.equal(context.state.coverLookup.tasks[0].notification_action_taken, undefined);
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.syncCoverLookupAlbumReferences([album]);
  assert.equal(context.state.coverLookup.tasks[0].current_user_cover_preview_url, '');
  assert.equal(context.state.coverLookup.tasks[0].best_candidate.preview_url, '/suggested.jpg');
});

require('node:test')('failed gallery loading shows an error instead of a false empty gallery', async () => {
  const body = { innerHTML: '', scrollTop: 0 };
  const context = loadHelper({
    escapeHtml: value => String(value ?? ''),
    fetch: async () => ({ ok: false, json: async () => ({ error: 'Library unavailable' }) }),
    showToast: () => {}, console: { error() {}, log() {} },
  });
  context.getCoverLookupModalElements = () => ({ overlay: {}, body });
  context.state.coverLookup.modal = { album: { key: 'test' }, loading: true };
  await context.refreshCoverLookupGallery(false);
  assert.match(body.innerHTML, /Library unavailable/);
  assert.doesNotMatch(body.innerHTML, /No local cover art found|LOCAL.*0 images/);
});

require('node:test')('opening from Album Details immediately uses its saved candidate snapshot', async () => {
  class TestButton { setAttribute(name, value) { this[name] = String(value); } }
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    document: { body: { classList: { add() {} } }, getElementById: id => id === 'cover-lookup-modal' ? overlay : null },
  });
  context.renderCoverLookupModal = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.refreshCoverLookupGallery = async () => {
    assert.equal(context.state.coverLookup.modal.expectedRemoteCount, 2);
    assert.deepEqual(Array.from(context.state.coverLookup.modal.possibleMatches, item => item.id), ['one', 'two']);
  };
  await context.openCoverLookupModal({
    tracks: [{ path: 'N:/Album/01.flac' }],
    cover_candidate_snapshot: { search_generation: 'saved', revision: 1, status: 'completed', candidates: [
      { id: 'one', url: 'https://example.com/one.jpg' },
      { id: 'two', url: 'https://example.com/two.jpg' },
    ] },
  });
});

require('node:test')('unknown indexed local inventory stays pending instead of rendering an empty result', async () => {
  const body = { innerHTML: '', scrollTop: 0 };
  const timers = [];
  const context = loadHelper({
    escapeHtml: value => String(value ?? ''),
    fetch: async () => ({ ok: true, json: async () => ({ ok: true, local_inventory_complete: false, local_inventory_pending: true }) }),
    setTimeout(callback, delay) { timers.push({ callback, delay }); return 1; },
    clearTimeout() {},
    showToast: () => assert.fail('Pending inventory is not a failed user action'),
    console: { error() {}, log() {} },
  });
  context.getCoverLookupModalElements = () => ({ overlay: {}, body });
  context.state.coverLookup.modal = { album: { key: 'test' }, loading: true };

  await context.refreshCoverLookupGallery(false);

  assert.equal(context.state.coverLookup.modal.localInventoryPending, true);
  assert.doesNotMatch(body.innerHTML, /No local cover art found|LOCAL.*0 images/);
  assert.equal(timers.length, 1);
  assert.equal(timers[0].delay, 1000);
});

require('node:test')('known stale inventory keeps exact cards while remote-only progress cannot clear its pending state', () => {
  const context = loadHelper({ getAlbumTrackPaths: () => [], markAlbumCoverRefsFresh() {} });
  context.state.coverLookup.modal.album = { tracks: [{ path: 'N:/Album/01.flac' }] };
  context.applyCoverLookupGalleryPayload({
    local_inventory_complete: false, local_inventory_available: true, local_inventory_pending: true,
    local_covers: [{ candidate_cover_ref: 'N:/Album/front.jpg' }, { candidate_cover_ref: 'N:/Album/alternate.jpg' }],
    other_art: [{ candidate_cover_ref: 'N:/Album/back.jpg' }],
  });
  context.applyCoverLookupGalleryPayload({ local_inventory_complete: false, task: null });

  assert.equal(context.state.coverLookup.modal.localCovers.length, 2);
  assert.equal(context.state.coverLookup.modal.otherArt.length, 1);
  assert.equal(context.state.coverLookup.modal.localInventoryLoaded, false);
  assert.equal(context.state.coverLookup.modal.localInventoryPending, true);
});

require('node:test')('remote-only progress preserves local cards and the complete reopen cache', () => {
  const context = loadHelper({ getAlbumTrackPaths: () => [], markAlbumCoverRefsFresh() {} });
  const album = { tracks: [{ path: 'N:/Album/01.flac' }] };
  context.state.coverLookup.modal.album = album;
  context.applyCoverLookupGalleryPayload({ local_covers: [{ candidate_cover_ref: 'N:/Album/front.jpg' }], other_art: [{ candidate_cover_ref: 'N:/Album/back.jpg' }] });
  const local = context.state.coverLookup.modal.localCovers;
  const other = context.state.coverLookup.modal.otherArt;
  context.applyCoverLookupGalleryPayload({ local_inventory_complete: false, task: null, candidate_snapshot: null });
  assert.strictEqual(context.state.coverLookup.modal.localCovers, local);
  assert.strictEqual(context.state.coverLookup.modal.otherArt, other);
  const cached = context.cachedCoverLookupGalleryPayload(album);
  assert.equal(cached.local_covers.length, 1);
  assert.equal(cached.other_art.length, 1);
});

require('node:test')('reopening a cached empty gallery waits for fresh inventory before declaring empty', async () => {
  class TestButton { setAttribute(name, value) { this[name] = String(value); } }
  const overlay = { hidden: true, classList: { toggle() {} } };
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    document: { body: { classList: { add() {} } }, getElementById: id => id === 'cover-lookup-modal' ? overlay : null },
  });
  const album = { tracks: [{ path: 'N:/Album/01.flac' }] };
  context.cacheCoverLookupGalleryPayload(album, { ok: true, local_covers: [], other_art: [] });
  context.renderCoverLookupModal = () => {};
  context.ensureCoverLookupPolling = () => {};
  context.refreshCoverLookupGallery = async () => assert.equal(context.state.coverLookup.modal.loading, true);
  await context.openCoverLookupModal(album);
});

require('node:test')('reopening while the folder re-indexes after a delete shows the remaining cards at once', async () => {
  class TestButton { setAttribute(name, value) { this[name] = String(value); } }
  const overlay = { hidden: true, classList: { toggle() {} }, removeAttribute() {}, toggleAttribute() {} };
  const context = loadHelper({
    HTMLButtonElement: TestButton,
    markAlbumCoverRefsFresh() {},
    document: { body: { classList: { add() {} } }, getElementById: id => id === 'cover-lookup-modal' ? overlay : null },
  });
  const album = { key: 'reindexing', tracks: [{ path: 'N:/Album/01.flac' }] };
  context.state.coverLookup.modal.album = album;
  vm.runInContext('coverLookupLocalInventoryMutations', context).set(context.buildCoverLookupGalleryCacheKey(album), {
    addedCovers: new Map(), deletedPaths: new Set(['N:/Album/deleted.jpg']), selectedPath: '',
  });
  // The stale index still lists the deleted file; this page's own delete is laid over it.
  context.applyCoverLookupGalleryPayload({
    ok: true, local_inventory_complete: false, local_inventory_available: true, local_inventory_pending: true,
    local_covers: [{ candidate_cover_ref: 'N:/Album/front.jpg', is_active: true }, { candidate_cover_ref: 'N:/Album/deleted.jpg' }],
    other_art: [],
  });
  context.renderCoverLookupModal = () => {};
  context.ensureCoverLookupPolling = () => {};
  let openedWith = null;
  context.refreshCoverLookupGallery = async () => {
    openedWith = {
      loading: context.state.coverLookup.modal.loading,
      paths: context.state.coverLookup.modal.localCovers.map(cover => cover.candidate_cover_ref),
    };
  };

  await context.openCoverLookupModal({ ...album });

  assert.equal(JSON.stringify(openedWith), JSON.stringify({ loading: false, paths: ['N:/Album/front.jpg'] }));
});

require('node:test')('a remote card shows the 480 px preview while its lightbox keeps the original', () => {
  const context = loadHelper({ escapeHtml: value => String(value ?? '') });
  const card = context.buildCoverLookupCard({
    id: 'apple-1', source: 'apple', url: 'https://images.example/3000x3000bb.jpg',
  }, 'remote', true);
  const preview = card.match(/<img class="cover-lookup-art-preview-image" src="([^"]+)"/)[1];
  const full = card.match(/data-cover-src="([^"]+)"/)[1];

  assert.match(preview, /size=480/);
  assert.doesNotMatch(full, /size=/);
});

require('node:test')('the Extract action stages attachments without choosing art or sending a save', async () => {
  const calls = [];
  const context = loadHelper({ fetch: async (...args) => { calls.push(args); throw Error('Extracting attachments must not send a save request'); } });
  const album = { key: 'extractor', tracks: [{ path: 'N:/Extractor/01.flac' }] };
  const task = { id: 'extractor', status: 'completed', notification_action_taken: false, album_payload: album };
  context.state.coverLookup.tasks = [task];
  context.state.coverLookup.modal = { album, taskId: task.id, pastedImages: [], manualImageAttachments: [{ id: 'image', data_url: 'data:image/png;base64,AAAA' }] };
  context.collectManualCoverLookupUrls = () => [];
  context.renderCoverLookupModal = () => {};
  context.markCoverLookupTaskActionTaken = () => { throw Error('Extract must not choose art'); };
  await context.addRemoteCoverLinksFromLookup();
  assert.equal(context.state.coverLookup.modal.pastedImages.length, 1);
  assert.equal(task.notification_action_taken, false);
  assert.equal(calls.length, 0);
});

for (const [kind, accepted] of [['local', false], ['remote', false], ['local', true], ['remote', true]]) {
  require('node:test')(`mobile ${kind} Save closes before response (accepted=${accepted}) and preserves a newer view`, async () => {
    const album = { key: 'mobile-save', tracks: [{ path: 'N:/Mobile/01.flac' }] };
    let respond;
    let closed = 0;
    let requests = 0;
    const errors = [];
    const restored = [];
    const context = loadHelper({
      usesMobilePageLayout: () => true,
      getAlbumPathSignature: album => album?.key || '',
      deepCloneJson: value => JSON.parse(JSON.stringify(value)),
      showToast: message => errors.push(message),
      fetch: () => { requests += 1; return new Promise(resolve => { respond = resolve; }); },
      console: { error() {} },
    });
    context.state.coverLookup.optimisticAlbumCovers = {};
    const close = context.closeCoverLookupModal;
    context.closeCoverLookupModal = () => { closed += 1; close(); };
    context.syncCoverLookupSaveButton = () => {};
    context.ensureCoverLookupPolling = () => {};
    context.renderCoverLookupDrawer = () => {};
    context.preloadCoverLookupAlbumImageWithTimeout = async () => true;
    context.buildOptimisticCoverUpdatedAlbum = () => ({ ...album, cover_ref: 'N:/Mobile/new.jpg' });
    context.applyOptimisticLocalCoverSelection = () => {};
    context.applyOptimisticRemoteCoverSelection = () => {
      const cover = { src: '/new.jpg' };
      context.state.coverLookup.optimisticAlbumCovers = { mobile: cover };
      return album;
    };
    context.markAlbumCoverRefsFresh = () => {};
    context.syncCoverLookupAlbumReferences = updated => restored.push(updated);
    context.refreshCoverLookupAlbumArtwork = () => {};
    context.state.coverLookup.modal = {
      album, taskId: 'task', selectedRemoteId: 'candidate',
      possibleMatches: [{ id: 'candidate', url: 'https://example.com/cover.jpg' }],
    };
    const pending = kind === 'local'
      ? context.saveLocalCoverFromLookup('N:/Mobile/new.jpg') : context.saveRemoteCoverFromLookup();
    await Promise.resolve();
    assert.equal(closed, 1, 'mobile sheet must close before server acknowledgement');
    context.state.coverLookup.modal.saving = false;
    const repeated = kind === 'local'
      ? context.saveLocalCoverFromLookup('N:/Mobile/new.jpg') : context.saveRemoteCoverFromLookup();
    // Assert before awaiting: a duplicate submit never resolves here, and hanging cancels the rest of the file.
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(requests, 1, 'reopening the same album must not submit the pending save twice');
    await repeated;
    const newer = { album: { key: 'another', tracks: [{ path: 'N:/Other/01.flac' }] } };
    context.state.coverLookup.modal = newer;
    respond({ ok: accepted, json: async () => accepted
      ? { ok: true, updated_albums: [album], task: { id: 'task' } } : { error: 'Save rejected' } });
    await pending;
    assert.strictEqual(context.state.coverLookup.modal, newer);
    assert.equal(closed, 1);
    assert.deepEqual(errors, accepted ? [] : ['Save rejected']);
    if (!accepted) assert.equal(restored.at(-1)[0].key, album.key);
  });
}

require('node:test')('an unchanged Cover Lookup render leaves the gallery DOM untouched', () => {
  const context = loadHelper();
  let writes = 0;
  const body = {
    firstElementChild: null,
    querySelectorAll: () => [],
    set innerHTML(value) { writes += 1; this.firstElementChild = { markup: value }; },
  };
  context.replaceCoverLookupModalMarkup(body, '<section>LOCAL · 2 images</section>');
  context.replaceCoverLookupModalMarkup(body, '<section>LOCAL · 2 images</section>');
  assert.equal(writes, 1, 'polling with unchanged content must not rebuild hovered cards');
  context.replaceCoverLookupModalMarkup(body, '<section>LOCAL · 3 images</section>');
  assert.equal(writes, 2);
  body.firstElementChild = { replacedElsewhere: true };
  context.replaceCoverLookupModalMarkup(body, '<section>LOCAL · 3 images</section>');
  assert.equal(writes, 3, 'markup replaced by another owner is rendered again');
});

require('node:test')('a background gallery refresh keeps an existing error steady until it settles', async () => {
  const rendered = [];
  const context = loadHelper({
    fetch: async () => ({ ok: false, json: async () => ({ ok: false, error: 'Album root could not be resolved' }) }),
    showToast: () => {},
  });
  Object.assign(context.state.coverLookup.modal, {
    album: { key: 'последнее-испытание' },
    taskId: 'task-1',
    galleryError: 'Album root could not be resolved',
    localInventoryLoaded: true,
  });
  context.renderCoverLookupModal = () => rendered.push(context.state.coverLookup.modal.galleryError);
  await context.refreshCoverLookupGallery(false);
  assert.deepEqual(rendered, ['Album root could not be resolved'], 'the alert never disappears and reappears');
});

require('node:test')('NEW-003: a local artwork problem is a compact alert right after the LOCAL heading and the section keeps its shape', async () => {
  const body = { innerHTML: '', scrollTop: 0 };
  const context = loadHelper({
    escapeHtml: value => String(value ?? ''),
    fetch: async () => ({ ok: true, json: async () => ({
      ok: true, local_inventory_complete: false, local_inventory_pending: false,
      local_inventory_error: "Can't read local art right now. Retrying.",
      local_covers: [{ candidate_cover_ref: 'N:/Album/front.jpg', width: 600, height: 600 }],
    }) }),
    setTimeout() { return 1; }, clearTimeout() {},
    showToast() {}, console: { error() {}, log() {} },
    getAlbumTrackPaths: () => [], markAlbumCoverRefsFresh() {},
  });
  context.getCoverLookupModalElements = () => ({ overlay: {}, body });
  context.state.coverLookup.modal = { album: { key: 'test', tracks: [{ path: 'N:/Album/01.flac' }] }, loading: true };

  await context.refreshCoverLookupGallery(false);

  const html = body.innerHTML.replace(/\s+/g, ' ');
  const section = html.indexOf('<section class="cover-lookup-section">');
  const alert = html.indexOf('read local art right now');
  assert.ok(section >= 0 && alert > section, 'the alert is never above the LOCAL section');
  assert.match(html, /<div class="cover-lookup-section-heading"> <h4 class="cover-lookup-section-title">LOCAL[^<]*<\/h4> <span class="small-alert small-alert--warning cover-lookup-local-alert"[^>]*tabindex="0">.*?read local art right now/, 'a compact, expandable alert right after the heading');
  assert.match(html, /<\/div> <div class="cover-lookup-gallery">/, 'the LOCAL gallery keeps its place under the heading');
});

require('node:test')('UI-3: a linked remote cover reads Selected only after LOCAL loaded without an active local file', () => {
  const context = loadHelper({ escapeHtml: value => String(value ?? '') });
  Object.assign(context.state.coverLookup.modal, {
    selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '', activeLocalSelectionRef: '',
    album: { key: 'a', cover_ref: 'C:/Music/A/cover.jpg' }, localInventoryLoaded: false,
  });
  const card = () => context.buildCoverLookupCard({ id: 'r', source: 'apple', album: 'A' }, 'saved-remote');
  assert.doesNotMatch(card(), /\bis-active\b/, 'before LOCAL loads, nothing is selected');
  context.state.coverLookup.modal.localInventoryLoaded = true;
  assert.match(card(), /\bis-active\b/, 'with no active local file, the linked remote cover is selected');
  context.state.coverLookup.modal.activeLocalSelectionRef = 'C:/Music/A/cover.jpg';
  assert.doesNotMatch(card(), /\bis-active\b/, 'an active local file keeps the selection');
});

require('node:test')('UI-14: art held by the second artbox is dimmed with the hover text that says how to free it', () => {
  const context = loadHelper({
    escapeHtml: value => String(value ?? ''),
    buildCoverUrl: () => '/cover?path=back.jpg&size=480',
    isCoverLookupItemInFirstArtbox: () => false,
    isCoverLookupItemInSecondArtbox: (item) => item.candidate_cover_ref === 'back.jpg',
  });
  const held = context.buildCoverLookupCard({ candidate_cover_ref: 'back.jpg' }, 'local');
  assert.match(held, /class="cover-lookup-art-card[^"]*is-disabled[^"]*"[^>]*title="Deselect cover in the second artbox first"/);
  assert.doesNotMatch(held, /data-select-local-cover=/, 'it cannot be selected');
  const free = context.buildCoverLookupCard({ candidate_cover_ref: 'cover.jpg' }, 'local');
  assert.doesNotMatch(free, /second artbox first/);
});



;(async () => {
  // Owner (11-16): an open Cover Look Up with nothing running must not poll the task list back to back; the poll
  // slowed every gallery answer. Idle, it keeps the background cadence; a running lookup still polls at once.
  const intervalCalls = [];
  const requestUrls = [];
  const context = loadHelper({
    window: {
      setInterval(callback, delay) {
        intervalCalls.push({ callback, delay });
        return intervalCalls.length;
      },
      clearInterval() {},
    },
    document: {
      getElementById: (id) => (id === 'cover-lookup-modal' ? { hidden: false } : null),
    },
    fetch: async (url) => {
      requestUrls.push(url);
      return { ok: true, json: async () => ({ ok: true, tasks: [], total_count: 3, active_count: 0, finished_count: 3 }) };
    },
    mergeCoverLookupTasksWithNotifications: (tasks) => tasks,
    showToast: () => {},
  });
  context.renderCoverLookupModal = () => {};
  context.renderCoverLookupDrawer = () => {};
  context.applyCoverLookupTaskUpdates = () => {};
  context.stopCoverLookupPollingIfIdle = () => {};
  context.state.coverLookup.modal = {
    album: { id: 45, tracks: [{ path: 'C:/music/idle.flac' }] },
    taskId: 'finished-task',
    candidateSnapshot: { status: 'completed', search_generation: 'finished-task' },
    possibleMatches: [],
    selectedRemoteId: '',
  };
  context.state.coverLookup.tasks = [{ id: 'finished-task', status: 'completed' }];
  const taskPolls = () => requestUrls.filter((url) => url.startsWith('/utilities/cover-lookup/tasks?') && url.includes('active_only=true')).length;

  context.ensureCoverLookupPolling();
  for (let tick = 0; tick < 24; tick += 1) await intervalCalls[0].callback();
  assert.equal(taskPolls(), 0, 'an idle open lookup waits for the background cadence');
  await intervalCalls[0].callback();
  assert.equal(taskPolls(), 1, 'the background cadence still notices new notifications');

  context.state.coverLookup.tasks = [{ id: 'finished-task', status: 'running' }];
  await intervalCalls[0].callback();
  assert.equal(taskPolls(), 2, 'a running lookup polls on the next tick');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

require('node:test')('a remote card shows the 480 px preview while its lightbox keeps the original', () => {
  const context = loadHelper({ escapeHtml: value => String(value ?? '') });
  const card = context.buildCoverLookupCard({
    id: 'apple-1', source: 'apple', url: 'https://images.example/3000x3000bb.jpg',
  }, 'remote', true);
  const preview = card.match(/<img class="cover-lookup-art-preview-image" src="([^"]+)"/)[1];
  const full = card.match(/data-cover-src="([^"]+)"/)[1];

  assert.match(preview, /size=480/);
  assert.doesNotMatch(full, /size=/);
});

require('node:test')('bounded interaction: Cover Lookup sheet touchmove stays constant with 1,000 candidates', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const run = async (cardinality) => {
    const counter = createInteractionCounter();
    const eventTarget = (extra = {}) => {
      const listeners = {};
      return {
        ...extra,
        dataset: {},
        addEventListener(type, listener) { counter.count('listeners'); listeners[type] = listener; },
        dispatch(type, event = {}) { listeners[type]?.(event); },
      };
    };
    const candidates = countedCollection(Array.from({ length: cardinality }, (_value, index) => ({
      key: `candidate-${index}`,
      url: `https://covers.example.test/${index}.jpg`,
    })), counter);
    const header = eventTarget();
    const body = eventTarget({ scrollTop: 0, children: candidates });
    const overlay = {
      classList: { contains: (name) => name === 'is-mobile-sheet' },
      style: {
        setProperty() { counter.count('domMutations'); },
        removeProperty() { counter.count('domMutations'); },
      },
      querySelector(selector) {
        counter.count('domQueries');
        return selector === '.cover-lookup-modal-header' ? header : body;
      },
    };
    const context = loadHelper();
    context.state.coverLookup.modal.otherArt = candidates;
    context.closeCoverLookupModal = () => assert.fail('a drag that has not ended must not close the sheet');
    context.bindCoverLookupMobileSheetSwipe(overlay);
    body.dispatch('touchstart', { touches: [{ clientX: 20, clientY: 20 }] });
    let prevented = 0;
    const work = await counter.measure(() => {
      for (let step = 1; step <= 10; step += 1) {
        body.dispatch('touchmove', { touches: [{ clientX: 20, clientY: 20 + step * 8 }], preventDefault() { prevented += 1; } });
      }
      body.dispatch('touchmove', { touches: [{ clientX: 200, clientY: 30 }], preventDefault() { prevented += 1; } });
    });
    assert.equal(prevented, 10, 'vertical sheet drags own the gesture; a sideways move releases it');
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/cover-lookup-modal-and-drawer.js#bindTarget',
    small: 20,
    large: 1000,
    run,
    budgets: { itemsVisited: 0, domQueries: 0, domMutations: 11, listeners: 0 },
    growth: { metric: 'domMutations', largeMinusSmallMax: 0 },
  });
});

require('node:test')('bounded interaction: notification drawer scroll renders one task window among 1,000 loaded notifications', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const run = async (cardinality) => {
    const counter = createInteractionCounter();
    const { context, bodyElement } = createDrawerHarness();
    let markup = '';
    Object.defineProperty(bodyElement, 'innerHTML', {
      get: () => markup,
      set(value) {
        counter.count('renderCommits');
        counter.count('markupBytes', String(value).length);
        markup = String(value);
      },
    });
    Object.assign(bodyElement, { scrollTop: 0, scrollHeight: cardinality * 96, clientHeight: 600 });
    bodyElement.getBoundingClientRect = () => ({ top: 0, bottom: 600 });
    bodyElement.querySelectorAll = () => { counter.count('domQueries'); return []; };
    context.state.coverLookup.tasks = countedCollection(Array.from({ length: cardinality }, (_value, index) => ({
      id: `task-${index}`, status: 'completed', album: `Album ${index % 10}`, artist: 'Artist',
    })), counter);
    context.state.coverLookup.tasksNextCursor = null;
    context.renderCoverLookupDrawer();
    const work = await counter.measure(async () => {
      for (const scrollTop of [960, 1920]) {
        bodyElement.scrollTop = scrollTop;
        await context.handleCoverLookupDrawerScroll({ currentTarget: bodyElement });
      }
    });
    assert.equal(context.state.coverLookup.taskRenderWindowStart, 10);
    assert.equal((markup.match(/data-open-cover-lookup-task=/g) || []).length, Math.min(60, cardinality - 10));
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/bootstrap-init.js#<top-level>',
    small: 80,
    large: 1000,
    run,
    budgets: { itemsVisited: 60, renderCommits: 1, markupBytes: 91400, domQueries: 4 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

// One running lookup among `cardinality` loaded notifications, the drawer open over its first
// task window and the Cover Lookup modal open, so every 100 ms interval tick polls. Every request's URL
// and method land in `requests`; the gallery answers as the server did for a release the task did not own.
function createCountedCoverLookupPolling(counter, cardinality, { requests = [] } = {}) {
  const { countedCollection } = require('../helpers/bounded-interaction-counter.js');
  const running = { id: 'task-0', status: 'running', progress: 40, album: 'Album 0', artist: 'Artist', created_at: '2026-11-15T10:00:00Z' };
  const harness = createDrawerHarness({
    fetch: async (url, options = {}) => {
      counter.count('requests');
      requests.push({ url: String(url), method: options.method || 'GET' });
      if (String(url).startsWith('/utilities/cover-lookup/gallery')) {
        return { ok: false, status: 409, json: async () => ({ ok: false, error: 'Lookup task does not belong to this album' }) };
      }
      return { ok: true, json: async () => ({
        ok: true, tasks: [{ ...running }], next_cursor: null, total_count: cardinality,
        active_count: 1, finished_count: cardinality - 1, membership_revision: 'revision-1',
      }) };
    },
  });
  const { context } = harness;
  const getElementById = context.document.getElementById;
  context.document.getElementById = id => (id === 'cover-lookup-modal' ? { hidden: false } : getElementById(id));
  for (const name of ['renderCoverLookupDrawer', 'renderCoverLookupModal']) {
    const render = context[name];
    context[name] = (...args) => { counter.count('renderCommits'); return render(...args); };
  }
  // Every task list the poller stores is counted, not only the first one.
  let tasks = [];
  Object.defineProperty(context.state.coverLookup, 'tasks', {
    configurable: true,
    enumerable: true,
    get: () => tasks,
    set: (value) => { tasks = Array.isArray(value) ? countedCollection(value, counter) : value; },
  });
  context.state.coverLookup.tasks = ([running, ...Array.from({ length: cardinality - 1 }, (_value, index) => ({
    id: `task-${index + 1}`, status: 'completed', album: `Album ${index + 1}`, artist: 'Artist',
    created_at: '2026-11-15T09:00:00Z', finished_at: '2026-11-15T09:01:00Z',
  }))]);
  context.state.coverLookup.taskRenderWindowStart = 0;
  return harness;
}

// Polls `ticks` 100 ms interval ticks under the counter; returns the requests they sent and the work.
async function measureCoverLookupPollTicks({ counter, requests, poll }, ticks) {
  const start = requests.length;
  const metrics = await counter.measure(async () => {
    for (let tick = 0; tick < ticks; tick += 1) await poll();
  });
  return { requests: requests.slice(start), metrics };
}

function startCountedCoverLookupPolling(cardinality) {
  const { createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
  const counter = createInteractionCounter();
  const requests = [];
  const { context, intervalCalls } = createCountedCoverLookupPolling(counter, cardinality, { requests });
  context.ensureCoverLookupPolling();
  const poll = intervalCalls.find(({ delay }) => delay === 100).callback;
  return { context, counter, requests, poll, cardinality };
}

require('node:test')('bounded interaction: Cover Lookup polling repeats nothing per loaded notification while one lookup runs among 1,000', async () => {
  const { measureInteractionContract } = require('../helpers/request-capture.js');
  await measureInteractionContract('js:runtime/cover-lookup-modal-and-drawer.js#ensureCoverLookupPolling', {
    async setup(cardinality) {
      const polling = startCountedCoverLookupPolling(cardinality);
      await polling.poll();
      return polling;
    },
    async act(polling) {
      const work = await measureCoverLookupPollTicks(polling, 10);
      assert.equal(polling.context.state.coverLookup.tasks[0].status, 'running');
      assert.equal(polling.context.state.coverLookup.tasks.length, polling.cardinality);
      assert.equal(work.requests.length, 10, 'a running lookup with its gallery shown keeps the fast poll');
      return work;
    },
  });
});

require('node:test')('bounded interaction: Cover Lookup polling backs off while the open lookup cannot load its release, among 1,000 notifications', async () => {
  // Owner (2026-12-11): choosing a split release answered 409, and the open lookup then polled the
  // active task list every 100 ms for 18 s while its search ran. A failed gallery read polls at the
  // background cadence (one task read per 2.5 s) until a read succeeds or the lookup closes.
  const { measureInteractionContract } = require('../helpers/request-capture.js');
  await measureInteractionContract('js:runtime/cover-lookup-modal-and-drawer.js#ensureCoverLookupPolling', {
    async setup(cardinality) {
      const polling = startCountedCoverLookupPolling(cardinality);
      Object.assign(polling.context.state.coverLookup.modal, {
        taskId: 'task-0',
        album: { album_id: 42, key: 'ддт::ремиксы2', name: 'Ремиксы2', identity_resolution: 'album_split_choice' },
      });
      await polling.context.refreshCoverLookupGallery(false);
      assert.equal(polling.context.state.coverLookup.modal.galleryError, 'Lookup task does not belong to this album');
      await measureCoverLookupPollTicks(polling, 25);
      return polling;
    },
    async act(polling) {
      const work = await measureCoverLookupPollTicks(polling, 25);
      assert.deepEqual(work.requests.map(({ url, method }) => `${method} ${url.split('&task_ids=')[0]}`), [
        'GET /utilities/cover-lookup/tasks?limit=50&active_only=true',
      ]);
      return work;
    },
  });
});

require('node:test')('bounded interaction: Cover Lookup elapsed ticks relabel only the mounted task window among 1,000 notifications', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const { createCountedDom } = require('../helpers/counted-dom.js');
  const run = async (cardinality) => {
    const counter = createInteractionCounter();
    const { CountedElement } = createCountedDom(counter);
    const { context, bodyElement, intervalCalls } = createCountedCoverLookupPolling(counter, cardinality);
    const labels = Array.from({ length: 60 }, (_value, index) => {
      const label = new CountedElement('SPAN');
      label.attributes['data-cover-lookup-task-elapsed'] = `task-${index}`;
      return label;
    });
    bodyElement.querySelectorAll = (selector) => {
      counter.count('domQueries');
      return selector === '[data-cover-lookup-task-elapsed]' ? labels : [];
    };
    context.syncCoverLookupElapsedTimer();
    const tick = intervalCalls.find(({ delay }) => delay === 1000).callback;
    tick();
    const work = await counter.measure(() => {
      for (let second = 0; second < 10; second += 1) tick();
    });
    assert.equal(labels[0].textContent, 'Elapsed 1s');
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/cover-lookup-modal-and-drawer.js#syncCoverLookupElapsedTimer',
    small: 80,
    large: 1000,
    run,
    budgets: { itemsVisited: 0, domQueries: 10, domMutations: 600 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

require('node:test')('a keyboard-focused notification card shows no clipped focus line beside its delete button (owner, 2026-11-25)', () => {
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/cover-lookup-drawer-and-related.css'), 'utf8');
  assert.match(css, /:root \.cover-lookup-task-open:focus-visible[\s\S]*?\{[^}]*outline:\s*none !important/);
});

require('node:test')('the lookup highlights the candidate the notification card shows, though the task names no best candidate', () => {
  // Completed lookups stored before the task carried its snapshot's best candidate name none: the card then
  // shows the first cover, and the lookup must mark that same candidate (Drones-like duplicate providers).
  const { context, bodyElement } = createDrawerHarness();
  context.buildCoverUrl = (path) => `/cover?path=${encodeURIComponent(path)}`;
  const matches = [
    { id: 'deezer-1800', source: 'deezer', art_kind: 'cover', url: 'https://images.example/drones-deezer.jpg', width: 1800, height: 1800 },
    { id: 'ytm-2400', source: 'youtube_music', art_kind: 'cover', url: 'https://images.example/drones-ytm.jpg', width: 2400, height: 2400 },
    { id: 'apple-2400', source: 'apple_music', art_kind: 'cover', url: 'https://images.example/drones-apple.jpg', width: 2400, height: 2400 },
    { id: 'booklet', source: 'discogs', art_kind: 'other', url: 'https://images.example/drones-booklet.jpg', width: 600, height: 285 },
  ];
  const task = {
    id: 'drones-task', status: 'completed', artist: 'Muse', album: 'Drones', year: 2015,
    notification_action_taken: false, best_candidate_id: '', possible_matches: matches,
    search_generation: 'drones-search', candidate_updated_at: '2026-11-18T21:12:47.628306+00:00',
  };
  context.state.coverLookup.tasks = [task];
  context.renderCoverLookupDrawer();
  const cardKey = new URLSearchParams(
    bodyElement.innerHTML.match(/class="cover-lookup-task-cover"[^>]*data-gallery-cover-src="[^"?]*\?([^"]+)"/)[1]
      .replaceAll('&amp;', '&'),
  ).get('key');
  assert.equal(cardKey, 'deezer-1800');

  const local = { candidate_cover_ref: 'C:/Fixture/Drones/cover.jpg', is_active: true, width: 1000, height: 1000 };
  Object.assign(context.state.coverLookup.modal, {
    taskId: task.id,
    album: { key: 'muse::drones', name: 'Drones', cover_ref: local.candidate_cover_ref, cover_selection_origin: 'automatic' },
    localCovers: [local], activeLocalSelectionRef: local.candidate_cover_ref,
    selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
  });
  context.applyCoverLookupCandidateSource(context.getCoverLookupCandidateSource(task, {
    search_generation: 'drones-search', status: 'completed', updated_at: '2026-11-18T21:12:47.039810+00:00',
    best_candidate_id: 'apple-2400', candidates: matches,
  }));

  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, cardKey);
  assert.match(context.buildCoverLookupCard(matches[0], 'remote'), /\bis-suggested\b/);
  assert.doesNotMatch(context.buildCoverLookupCard(matches[2], 'remote'), /\bis-suggested\b/);
  assert.match(context.buildCoverLookupCard(local, 'local'), /\bis-active\b/, 'the local cover stays selected');
});

require('node:test')('the notification card and the lookup agree on a named best candidate among duplicate providers', () => {
  const { context, bodyElement } = createDrawerHarness();
  const matches = [
    { id: 'deezer-1800', source: 'deezer', art_kind: 'cover', url: 'https://images.example/drones-deezer.jpg', width: 1800, height: 1800 },
    { id: 'apple-2400', source: 'apple_music', art_kind: 'cover', url: 'https://images.example/drones-apple.jpg', width: 2400, height: 2400 },
  ];
  const task = {
    id: 'drones-task', status: 'completed', artist: 'Muse', album: 'Drones',
    notification_action_taken: false, best_candidate_id: 'apple-2400', possible_matches: matches,
  };
  context.state.coverLookup.tasks = [task];
  context.renderCoverLookupDrawer();
  assert.match(bodyElement.innerHTML, /data-gallery-cover-src="[^"]*key=apple-2400/);
  Object.assign(context.state.coverLookup.modal, {
    taskId: task.id, album: { key: 'muse::drones' }, localCovers: [],
    selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
  });
  context.applyCoverLookupCandidateSource(context.getCoverLookupCandidateSource(task, null));
  assert.equal(context.state.coverLookup.modal.suggestedRemoteId, 'apple-2400');
});

require('node:test')('a notification card shows the top match only when Cover Look Up marks it as the suggestion (owner, 11-25)', () => {
  const currentCover = '/cover?path=current.jpg&size=480';
  const render = (task) => {
    const { context, bodyElement } = createDrawerHarness();
    context.state.coverLookup.tasks = [{
      id: 'card-rule', status: 'completed', artist: 'Artist', album: 'Album',
      current_cover_preview_url: currentCover, ...task,
    }];
    context.renderCoverLookupDrawer();
    const src = bodyElement.innerHTML.match(/class="cover-lookup-task-cover"[^>]*data-gallery-cover-src="([^"]+)"/)?.[1] || '';
    return src.replaceAll('&amp;', '&');
  };
  const best = (edge) => ({ id: `match-${edge}`, preview_url: `https://images.example/m${edge}.jpg`, width: edge, height: edge });

  // Summary payloads name the shown candidate with its size and the current cover's size.
  assert.equal(render({ best_candidate: best(2400), current_cover_width: 3000, current_cover_height: 3000 }), currentCover,
    'a match no sharper than the current cover is not suggested, so the card shows the current cover');
  assert.match(render({ best_candidate: best(3600), current_cover_width: 3000, current_cover_height: 3000 }), /key=match-3600/);
  assert.equal(render({ best_candidate: best(3600), notification_action_taken: true, current_cover_width: 3000, current_cover_height: 3000 }),
    currentCover, 'an acted-on lookup suggests nothing');
  assert.match(render({ best_candidate: best(600), current_cover_preview_url: '', notification_action_taken: true }), /key=match-600/,
    'an album without a cover is always offered the match');
  assert.equal(render({ best_candidate: { ...best(3600), display_only: true }, current_cover_width: 3000, current_cover_height: 3000 }), currentCover);
  assert.equal(
    render({ best_candidate: best(2400), current_user_cover_preview_url: '/cover?path=user.jpg', current_cover_width: 3000, current_cover_height: 3000 }),
    '/cover?path=user.jpg',
  );
  // A full task applies the same rule to its candidates.
  assert.equal(render({
    possible_matches: [{ id: 'small', art_kind: 'cover', url: 'https://images.example/s.jpg', width: 1000, height: 1000 }],
    current_cover_width: 3000, current_cover_height: 3000,
  }), currentCover);
});

require('node:test')('a notification card whose picture cannot load falls back to the album cover, then the empty artbox, never a blank square', () => {
  const { context, bodyElement } = createDrawerHarness();
  const currentCover = '/cover?path=current.jpg&size=480';
  context.state.coverLookup.tasks = [{
    id: 'broken-suggestion', status: 'completed', artist: 'Artist', album: 'Album',
    current_cover_preview_url: currentCover, current_cover_width: 300, current_cover_height: 300,
    best_candidate: { id: 'caa-1', preview_url: 'https://images.example/unreachable.jpg', width: 1200, height: 1200 },
  }];
  context.renderCoverLookupDrawer();
  const markup = bodyElement.innerHTML;
  assert.match(markup, /class="cover-lookup-task-cover"[^>]*data-gallery-cover-src="[^"]*key=caa-1/);
  assert.match(markup, /data-cover-fallback-src="\/cover\?path=current\.jpg&(amp;)?size=480"/);
  assert.match(markup, /onerror="handleCoverLookupTaskCoverError\(this\)"/);
  // FTC-COVERS-063: a loaded thumbnail is marked ready like every album display cover; the preview loader marks it
  // pending, and nothing else ever cleared that.
  assert.match(markup, /class="cover-lookup-task-cover"[^>]*onload="handleAlbumDisplayCoverImageLoad\(this\)"/);

  const attributes = { 'data-cover-fallback-src': currentCover, 'data-gallery-cover-src': 'remote' };
  const loads = [];
  let replacedWith = '';
  let removed = false;
  const image = {
    getAttribute: (name) => attributes[name] ?? null,
    setAttribute: (name, value) => { attributes[name] = value; },
    removeAttribute: (name) => { delete attributes[name]; },
    insertAdjacentHTML: (_where, html) => { replacedWith = html; },
    remove: () => { removed = true; },
  };
  context.loadGalleryCoverPreviewImage = (target, url) => { loads.push(url); return Promise.resolve(null); };
  context.handleCoverLookupTaskCoverError(image);
  assert.deepEqual(loads, [currentCover], 'the album cover replaces the unreachable suggestion');
  assert.equal(removed, false);
  context.handleCoverLookupTaskCoverError(image);
  assert.equal(removed, true, 'a second failure shows the empty artbox instead of a blank image');
  assert.match(replacedWith, /album-artbox-compact cover-lookup-task-cover/, 'the empty artbox is the shared Album Artbox missing disc, as on its Gallery card');
});

require('node:test')('Cover Look Up and its notification card read one suggestion rule', () => {
  const { context } = createDrawerHarness();
  const local = { candidate_cover_ref: 'C:/Fixture/cover.jpg', is_active: true, width: 3000, height: 3000 };
  const task = { id: 'rule-task', status: 'completed', notification_action_taken: false };
  context.state.coverLookup.tasks = [task];
  Object.assign(context.state.coverLookup.modal, {
    taskId: task.id, album: { key: 'a', cover_ref: local.candidate_cover_ref }, localCovers: [local],
    selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '',
  });
  for (const edge of [2400, 3600]) {
    const match = { id: `m-${edge}`, art_kind: 'cover', url: `https://images.example/${edge}.jpg`, width: edge, height: edge };
    context.applyCoverLookupCandidateSource({ generation: `g-${edge}`, status: 'completed', bestCandidateId: match.id, candidates: [match] });
    const suggestion = context.getCoverLookupSuggestion([match], match.id, { awaitsDecision: true, currentCoverEdge: 3000 });
    assert.equal(context.state.coverLookup.modal.suggestedRemoteId, suggestion?.id || '');
  }
});

require('node:test')('the first render of an opening measures nothing: it opens at the top (owner, 11-29)', () => {
  // A traced hosted run showed this render, inside the opening click, measuring the previous opening's cards
  // (captureCoverLookupModalScrollAnchor) and so forcing a page layout there.
  const bodyElement = {
    innerHTML: '',
    scrollTop: 400,
    clientHeight: 500,
    getBoundingClientRect: () => ({ top: 80 }),
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  const context = loadHelper({
    escapeHtml: (value) => String(value || ''),
    usesMobilePageLayout: () => false,
    document: {
      activeElement: null,
      getElementById: (id) => ({
        'cover-lookup-modal': { hidden: false },
        'cover-lookup-modal-body': bodyElement,
        'cover-lookup-modal-subtitle': { innerHTML: '' },
        'cover-lookup-modal-status': { textContent: '', classList: { toggle() {} } },
      }[id] || null),
    },
  });
  let anchorCaptures = 0;
  context.captureCoverLookupModalScrollAnchor = () => { anchorCaptures += 1; return null; };
  context.restoreCoverLookupModalScrollAnchor = () => {};
  context.state.coverLookup.modal = {
    album: { album_artist: 'Artist', name: 'Album' },
    loading: false, initialScrollPending: true, initialScrollTop: null,
    localCovers: [], pastedImages: [], otherArt: [], possibleMatches: [],
  };

  context.renderCoverLookupModal();
  assert.equal(anchorCaptures, 0);
  assert.equal(bodyElement.scrollTop, 0);

  // Once the opening has rendered, later renders keep the user's place as before.
  bodyElement.scrollTop = 120;
  context.renderCoverLookupModal();
  assert.equal(anchorCaptures, 1);
});

// Review fixes (release 0.12.0): pasted images kept for later openings.
const flushCoverLookupWork = () => new Promise((resolve) => setImmediate(resolve));

require('node:test')('kept pasted images join the cards as they are after the pictures load, not as they were', async () => {
  const context = loadHelper({
    fetch: async () => ({ ok: true, json: async () => ({ ok: true, items: [{ id: 's1', filename: 'kept.jpg' }] }) }),
  });
  context.renderCoverLookupModal = () => {};
  let showPicture = null;
  context.loadCoverLookupKeptPicture = () => new Promise((resolve) => { showPicture = () => resolve({}); });
  context.findCoverLookupLocalCardShowingPicture = async () => '';
  const album = { album_id: 7 };
  context.state.coverLookup.modal.album = album;
  context.state.coverLookup.modal.pastedImages = [{ id: 'kept-old', stored_id: 'old' }];

  const loading = context.loadCoverLookupPastedImages(album, vm.runInContext('coverLookupModalSession', context));
  while (!showPicture) await flushCoverLookupWork();
  // While the kept picture loads, the user removes the old card and pastes a new image.
  context.state.coverLookup.modal.pastedImages = [{ id: 'new-paste' }];
  showPicture();
  await loading;

  assert.deepEqual([...context.state.coverLookup.modal.pastedImages].map((item) => item.id), ['new-paste', 'kept-s1']);
});

require('node:test')('a pasted image removed before the server kept it is forgotten once the server answers', async () => {
  const requests = [];
  let answerKeep = null;
  const context = loadHelper({
    fetch: (url, options) => {
      requests.push([url, JSON.parse(options.body)]);
      if (url === '/utilities/cover-lookup/pasted-images') return new Promise((resolve) => { answerKeep = resolve; });
      return Promise.resolve({ ok: true, json: async () => ({ ok: true }) });
    },
  });
  context.renderCoverLookupModal = () => {};
  const album = { album_id: 7 };
  const pasted = { id: 'p1', data_url: 'data:image/png;base64,AA', filename: 'p1.png', width: 1, height: 1 };
  context.state.coverLookup.modal.album = album;
  context.state.coverLookup.modal.pastedImages = [pasted];

  const keeping = context.keepCoverLookupPastedImages(album, [pasted]);
  assert.equal(context.removePastedImageFromCoverLookup('p1'), true);
  answerKeep({ ok: true, json: async () => ({ ok: true, item: { id: 's9' } }) });
  await keeping;
  await flushCoverLookupWork();

  assert.deepEqual(
    requests.filter(([url]) => url === '/utilities/cover-lookup/pasted-images/delete').map(([, body]) => body),
    [{ album_id: 7, image_id: 's9' }],
    'the removed card does not come back on the next opening',
  );
  assert.equal(context.state.coverLookup.modal.pastedImages.length, 0);
});

require('node:test')('LOCAL cover delete buttons use the shared Button disabled state', () => {
  const button = () => ({ disabled: false, attributes: {}, setAttribute(name, value) { this.attributes[name] = value; } });
  const deleteButtons = [button(), button()];
  const save = button();
  const overlay = { querySelectorAll: (selector) => (selector.includes('[data-delete-local-cover]') ? deleteButtons : []) };
  const context = loadHelper({
    document: {
      getElementById: (id) => ({ 'cover-lookup-modal': overlay, 'cover-lookup-save-remote-button': save }[id] || null),
    },
  });
  context.syncCoverLookupSaveButton();
  assert.deepEqual(deleteButtons.map((item) => [item.disabled, item.attributes['aria-disabled']]), [[false, 'false'], [false, 'false']]);
});

require('node:test')('FTC-COVERS-061: an Other art picture saved as the cover reopens in LOCAL under its own name', async () => {
  const sourcePath = 'C:/music/Mastodon/Art/Front-Larger.jpg';
  const album = {
    key: 'mastodon::crack-the-skye::2009',
    cover_ref: 'C:/music/Mastodon/cover.jpg',
    tracks: [{ path: 'C:/music/Mastodon/01.flac' }],
  };
  const signature = (value) => (value?.tracks || []).map((track) => String(track?.path || '')).join('|');
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    showToast: () => {},
    buildTrackPathSignature: signature,
    getAlbumPathSignature: signature,
    persistCoverLookupNotificationTasks: () => {},
    buildCoverUrl: () => '/cover?chosen',
    fetch: () => new Promise(() => {}),
  });
  const otherArt = { candidate_cover_ref: sourcePath, filename: 'Front-Larger.jpg', relative_path: 'Art\Front-Larger.jpg' };
  context.state.coverLookup = {
    modal: {
      album,
      taskId: '',
      pendingLocalRef: sourcePath,
      selectedRemoteId: '',
      localCovers: [{ candidate_cover_ref: album.cover_ref, relative_path: 'cover.jpg', is_active: true }],
      otherArt: [otherArt],
    },
    tasks: [],
    optimisticAlbumCovers: {},
  };
  context.closeCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: album.cover_ref,
    local_covers: context.state.coverLookup.modal.localCovers,
    other_art: [otherArt],
  });

  context.saveLocalCoverFromLookup(sourcePath);
  await new Promise((resolve) => setImmediate(resolve));

  const active = context.cachedCoverLookupGalleryPayload(album).local_covers.find((cover) => cover.is_active);
  assert.equal(active.candidate_cover_ref, sourcePath);
  assert.equal(active.relative_path, 'Art\Front-Larger.jpg', 'the reopened card is never an unnamed "Cover art" card');
});

// Owner 2026-12-06: "when I select already existing local cover NOTHING should get rewritten - that cover is just
// selected ... none of the card gets duplicated, and all of the present local arts are shown as cards." An OTHER ART
// choice reopens as that card, selected, beside an unchanged cover.jpg; a later online save reopens at once with the
// new cover.jpg selected and the replaced picture as its announced backup card.
require('node:test')('an OTHER ART choice is selected in place and a later online save reopens selected at once', async () => {
  const folder = 'C:/music/Synthetic Artist/Synthetic Album';
  const coverJpg = `${folder}/cover.jpg`;
  const backup = `${folder}/cover-existing-1.jpg`;
  const chosen = `${folder}/Art/Front.jpg`;
  const album = { key: 'synthetic-artist::synthetic-album::2009', cover_ref: coverJpg, tracks: [{ path: `${folder}/01.flac` }] };
  const signature = (value) => (value?.tracks || []).map((track) => String(track?.path || '')).join('|');
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    showToast: () => {},
    buildTrackPathSignature: signature,
    getAlbumPathSignature: signature,
    persistCoverLookupNotificationTasks: () => {},
    buildCoverUrl: () => '/cover?chosen',
    fetch: () => new Promise(() => {}),
  });
  const coverCard = { candidate_cover_ref: coverJpg, filename: 'cover.jpg', relative_path: 'cover.jpg', sha256: 'old', is_squareish: true, is_active: true };
  const chosenCard = { candidate_cover_ref: chosen, filename: 'Front.jpg', relative_path: 'Art/Front.jpg', sha256: 'front', is_squareish: false };
  context.state.coverLookup = {
    modal: { album, taskId: '', pendingLocalRef: chosen, selectedRemoteId: '', localCovers: [coverCard], otherArt: [chosenCard] },
    tasks: [],
    optimisticAlbumCovers: {},
  };
  context.closeCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  const gallery = {
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: coverJpg,
    active_cover_ref: coverJpg,
    cover_jpg_ref: coverJpg,
    cover_backup_name: 'cover-existing-1.jpg',
    cover_backup_ref: backup,
    local_covers: [coverCard],
    other_art: [chosenCard],
  };
  context.cacheCoverLookupGalleryPayload(album, gallery);
  const shown = () => {
    const reopened = context.cachedCoverLookupGalleryPayload(album);
    return Array.from([...reopened.local_covers, ...reopened.other_art],
      (cover) => `${cover.candidate_cover_ref.slice(folder.length + 1)}${cover.is_active ? ':ACT' : ''}`).sort();
  };

  context.saveLocalCoverFromLookup(chosen);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(shown(), ['Art/Front.jpg:ACT', 'cover.jpg'], 'nothing is renamed or duplicated; only the chosen card is selected');

  // The listing after the save: every file, the chosen one selected by reference.
  context.applyCoverLookupGalleryPayload({
    ...gallery,
    selected_source_cover_ref: chosen,
    active_cover_ref: chosen,
    local_covers: [{ ...coverCard, is_active: false }, { ...chosenCard, is_active: true }],
    other_art: [],
  });

  const match = { id: 'manual-1', url: 'https://example.test/front.jpg', width: 3000, height: 3000 };
  context.cacheOptimisticRemoteCoverGallery(album, match, coverJpg, 'task-1');
  assert.deepEqual(shown(), ['Art/Front.jpg', 'cover-existing-1.jpg', 'cover.jpg:ACT'],
    'the download is the one selection at once, and the replaced cover.jpg is its own backup card');
  context.applyCoverLookupGalleryPayload(context.cachedCoverLookupGalleryPayload(album), { confirmLocalInventory: false });
  const selected = context.state.coverLookup.modal.localCovers.filter((cover) => cover.is_active);
  assert.deepEqual(Array.from(selected, (cover) => [cover.candidate_cover_ref, cover.pending_remote_save_task_id]), [[coverJpg, 'task-1']]);
});

function focusableTaskOpener(document, label) {
  const card = {};
  const attributes = { 'data-open-cover-lookup-task': 'task-7', role: 'button' };
  const opener = {
    label,
    outerHTML: `<div data-open-cover-lookup-task="task-7">${label}</div>`,
    innerHTML: label,
    focusCalls: 0,
    getAttribute: (name) => attributes[name] ?? null,
    getAttributeNames: () => Object.keys(attributes),
    hasAttribute: (name) => Object.hasOwn(attributes, name),
    setAttribute: () => {},
    removeAttribute: () => {},
    closest: (selector) => (selector === '.cover-lookup-task-card' ? card : null),
    querySelector: () => null,
    focus() { this.focusCalls += 1; document.activeElement = this; },
  };
  card.querySelector = (selector) => (selector === '[data-open-cover-lookup-task]' ? opener : null);
  return opener;
}

require('node:test')('a drawer re-render gives keyboard focus back to the task card it took it from', () => {
  const document = { body: {}, activeElement: null, getElementById: () => null };
  const focused = focusableTaskOpener(document, 'Studio recordings, searching');
  const incoming = focusableTaskOpener(document, 'Studio recordings, matches found');
  let mounted = focused;
  incoming.replaceWith = (element) => { mounted = element; };
  const body = { contains: (element) => element === mounted, querySelectorAll: () => [mounted] };
  Object.defineProperty(body, 'innerHTML', {
    get: () => 'cards',
    // Rebuilding the list detaches the focused card, and the page gets focus.
    set: () => { mounted = incoming; document.activeElement = document.body; },
  });
  document.activeElement = focused;
  const context = loadHelper({ document });

  context.replaceCoverLookupDrawerMarkup(body, incoming.outerHTML);

  assert.strictEqual(mounted, focused);
  assert.strictEqual(document.activeElement, focused);
  assert.equal(focused.focusCalls, 1);
});

require('node:test')('a drawer re-render leaves focus alone when the render did not take it', () => {
  const document = { body: {}, activeElement: null, getElementById: () => null };
  const focused = focusableTaskOpener(document, 'Studio recordings');
  const body = { contains: () => true, querySelectorAll: () => [focused] };
  Object.defineProperty(body, 'innerHTML', { get: () => 'cards', set: () => {} });
  focused.replaceWith = () => {};
  document.activeElement = focused;
  const context = loadHelper({ document });

  context.replaceCoverLookupDrawerMarkup(body, focused.outerHTML);

  assert.equal(focused.focusCalls, 0);
});

// FTC-ALBUM-DETAILS-031 (CI 47661614163 trace): after a pasted save over a disc-part album's cover.jpg and a reload,
// Cover Look Up first gets the re-indexing listing (cover.jpg still described by the replaced 1000x1000 picture),
// then the complete one. The page ends with every file its own card: the saved 245x230 cover.jpg, selected, and the
// old picture kept as cover-existing-4.jpg.
require('node:test')('a reopen after a pasted save lists the saved cover.jpg selected beside its kept backup', () => {
  const context = loadHelper();
  context.renderCoverLookupModal = () => {};
  context.state.coverLookup.modal = {
    album: { key: 'disc part folder artist::disc part folder album', tracks: [{ path: 'C:/music/part/1/01.flac' }] },
    possibleMatches: [],
    selectedRemoteId: '',
  };
  const card = (filename, ref, side, sha256, extra = {}) => ({
    filename, candidate_cover_ref: ref, width: side[0], height: side[1], sha256, is_active: false, ...extra,
  });
  const older = [
    card('cover-existing-3.jpg', 'ref-3', [1300, 1300], 'sha-3'),
    card('cover-existing-2.jpg', 'ref-2', [1200, 1200], 'sha-2'),
    card('cover-existing-1.jpg', 'ref-1', [1100, 1100], 'sha-1'),
  ];
  const listing = (complete, covers) => ({
    ok: true, local_inventory_complete: complete, local_inventory_available: true, local_inventory_pending: !complete,
    active_cover_ref: 'ref-cover', selected_source_cover_ref: 'ref-cover', remote_cover: null,
    local_covers: covers, other_art: [],
  });
  const names = () => Array.from(context.state.coverLookup.modal.localCovers, (cover) => cover.filename);

  context.applyCoverLookupGalleryPayload(listing(false, [
    ...older, card('cover.jpg', 'ref-cover', [1000, 1000], 'sha-old', { is_active: true, cover_revision: 'sha-new' }),
  ]));
  context.applyCoverLookupGalleryPayload(listing(true, [
    ...older,
    card('cover-existing-4.jpg', 'ref-backup', [1000, 1000], 'sha-old'),
    card('cover.jpg', 'ref-cover', [245, 230], 'sha-new', { is_active: true, cover_revision: 'sha-new' }),
  ]));

  assert.deepEqual(names(), [
    'cover-existing-3.jpg', 'cover-existing-2.jpg', 'cover-existing-1.jpg', 'cover-existing-4.jpg', 'cover.jpg',
  ]);
  assert.equal(context.state.coverLookup.modal.activeLocalSelectionRef, 'ref-cover');
  assert.equal(context.state.coverLookup.modal.localInventoryLoaded, true);
});

// Owner 2026-12-06: "if user is trying to save card that already exist we can scroll to existing cover and highlight
// it in green. If cover is bigger in size - override". A save the server matched to an album file shows that card
// selected, with no new cover.jpg or backup card, and the next render scrolls to it and highlights it once.
function matchedSaveContext(fetchImpl) {
  const folder = 'C:/music/Synthetic Artist/Synthetic Album';
  const album = { key: 'synthetic-artist::matched::2009', cover_ref: `${folder}/cover.jpg`, tracks: [{ path: `${folder}/01.flac` }] };
  const signature = (value) => (value?.tracks || []).map((track) => String(track?.path || '')).join('|');
  const context = loadHelper({
    deepCloneJson: (value) => JSON.parse(JSON.stringify(value)),
    showToast: () => {},
    buildTrackPathSignature: signature,
    getAlbumPathSignature: signature,
    persistCoverLookupNotificationTasks: () => {},
    buildCoverUrl: () => '/cover?x',
    fetch: fetchImpl,
  });
  const cards = {
    cover: { candidate_cover_ref: `${folder}/cover.jpg`, filename: 'cover.jpg', sha256: 'old', is_squareish: true, is_active: true },
    front: { candidate_cover_ref: `${folder}/Art/Front.jpg`, filename: 'Front.jpg', sha256: 'front', is_squareish: true },
  };
  const gallery = {
    ok: true, local_inventory_complete: true,
    selected_source_cover_ref: cards.cover.candidate_cover_ref, active_cover_ref: cards.cover.candidate_cover_ref,
    cover_jpg_ref: cards.cover.candidate_cover_ref, cover_backup_name: 'cover-existing-1.jpg',
    cover_backup_ref: `${folder}/cover-existing-1.jpg`,
    local_covers: [cards.cover, cards.front], other_art: [],
  };
  context.state.coverLookup = {
    modal: { album, taskId: '', localCovers: [cards.cover, cards.front], otherArt: [], pastedImages: [] },
    tasks: [], optimisticAlbumCovers: {}, appliedTaskUpdateSignatures: {},
  };
  context.closeCoverLookupModal = () => {};
  context.markAlbumCoverRefsFresh = () => {};
  context.syncCoverLookupAlbumReferences = () => {};
  context.refreshCoverLookupAlbumArtwork = () => {};
  context.clearOptimisticAlbumCovers = () => {};
  context.renderCoverLookupModal = () => {};
  context.cacheCoverLookupGalleryPayload(album, gallery);
  const shown = () => {
    const cached = context.cachedCoverLookupGalleryPayload(album);
    return Array.from([...cached.local_covers, ...cached.other_art],
      (cover) => `${cover.candidate_cover_ref.slice(folder.length + 1)}${cover.is_active ? ':ACT' : ''}`).sort();
  };
  return { context, album, folder, cards, gallery, shown };
}

// FTC-COVERS-028: a reopen before a slow paste lands shows the backup the save will write, and that backup file does
// not exist yet: its card shows the replaced picture by the address the cover.jpg card already showed.
require('node:test')('a pending paste shows the replaced cover.jpg picture on its predicted backup card', async () => {
  const { context, album, folder } = matchedSaveContext(() => new Promise(() => {}));
  context.buildCoverUrl = (ref, options) => `/cover/${ref}?v=${options.revision}`;
  context.escapeHtml = (value) => String(value ?? '');
  context.state.coverLookup.modal.pastedImages = [{ id: 'paste-1', data_url: 'data:image/jpeg;base64,AAAA', width: 547, height: 365 }];
  context.savePastedCoverFromLookup('paste-1');
  await new Promise((resolve) => setImmediate(resolve));

  const cached = context.cachedCoverLookupGalleryPayload(album);
  const backup = [...cached.local_covers, ...cached.other_art]
    .find((cover) => cover.candidate_cover_ref === `${folder}/cover-existing-1.jpg`);
  assert.equal(backup?.preview_url, undefined, 'the backup keeps no URL of its own');
  const markup = context.buildCoverLookupCard(backup, 'local');
  assert.match(markup, new RegExp(`data-cover-preview-src="/cover/${folder}/cover.jpg\\?v=old"`));
  assert.match(markup, new RegExp(`data-select-local-cover="${folder}/cover-existing-1.jpg"`));

  // Once the listing names the written backup, its card shows the backup file itself.
  const confirmed = context.reconcileCoverLookupLocalInventory(album, {
    ...cached, local_covers: [...cached.local_covers.filter(c => c.candidate_cover_ref !== backup.candidate_cover_ref),
      { candidate_cover_ref: backup.candidate_cover_ref, filename: 'cover-existing-1.jpg', sha256: 'old', is_squareish: true }],
  }, true).local_covers.find((cover) => cover.candidate_cover_ref === backup.candidate_cover_ref);
  assert.equal(confirmed.display_cover_ref, undefined);
});

require('node:test')('a pasted image the album already has selects that card, adds none and highlights it', async () => {
  let resolveSave;
  const { context, album, folder, shown } = matchedSaveContext(() => new Promise((resolve) => { resolveSave = resolve; }));
  const pasted = { id: 'paste-1', data_url: 'data:image/jpeg;base64,AAAA', width: 100, height: 100 };
  context.state.coverLookup.modal.pastedImages = [pasted];
  context.savePastedCoverFromLookup('paste-1');
  await new Promise((resolve) => setImmediate(resolve));
  resolveSave({
    ok: true,
    json: async () => ({
      ok: true,
      selected_cover_ref: `${folder}/Art/Front.jpg`,
      matched_cover_ref: `${folder}/Art/Front.jpg`,
      replaced_cover_backup: null,
      updated_albums: [{ ...album, cover_ref: `${folder}/Art/Front.jpg` }],
      notification_action_taken_task_ids: [],
    }),
  });
  for (let index = 0; index < 5; index += 1) await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(shown(), ['Art/Front.jpg:ACT', 'cover.jpg'], 'no new card, no backup, only the matched card selected');

  const classes = new Set();
  const card = {
    getAttribute: () => `${folder}/Art/Front.jpg`,
    classList: { add: (name) => classes.add(name), remove: (name) => classes.delete(name) },
    scrolled: 0,
    scrollIntoView() { this.scrolled += 1; },
  };
  context.revealMatchedCoverLookupCard({ querySelectorAll: () => [card] });
  assert.equal(card.scrolled, 1);
  assert.ok(classes.has('is-matched-existing'));
  context.revealMatchedCoverLookupCard({ querySelectorAll: () => [card] });
  assert.equal(card.scrolled, 1, 'the highlight shows once');
});

require('node:test')('an online cover the album already has reopens with that card selected and nothing added', () => {
  const { context, album, folder, shown } = matchedSaveContext(() => new Promise(() => {}));
  const match = { id: 'manual-1', url: 'https://example.test/front.jpg', width: 300, height: 300 };
  const previousGallery = context.cacheOptimisticRemoteCoverGallery(album, match, `${folder}/cover.jpg`, 'task-1');
  assert.deepEqual(shown(), ['Art/Front.jpg', 'cover-existing-1.jpg', 'cover.jpg:ACT'], 'the optimistic download');
  context.pendingSave = { mutation: null, previousAlbum: album, previousGallery, signature: '' };
  vm.runInContext("coverLookupPendingRemoteSaves.set('task-1', pendingSave)", context);

  context.applyCoverLookupTaskCoverUpdates({
    id: 'task-1', status: 'completed',
    matched_cover_ref: `${folder}/Art/Front.jpg`,
    updated_albums: [{ ...album, cover_ref: `${folder}/Art/Front.jpg` }],
  });

  assert.deepEqual(shown(), ['Art/Front.jpg:ACT', 'cover.jpg']);
});

// Owner 2026-12-07: after another cover is chosen, a previous cover that is Other art by shape reopens straight
// under Other art, unselected; the first paint never shows it in the LOCAL main section first.
require('node:test')('a replaced non-square cover reopens under Other art on the first paint', () => {
  const album = { key: 'portrait-cover', tracks: [{ path: 'N:/Portrait/01.flac' }] };
  const context = loadHelper({
    getAlbumRequestKey: value => String(value?.key || ''),
    getAlbumPathSignature: () => 'portrait-cover',
    buildCoverUrl: () => '/cover/local',
  });
  context.state.coverLookup.optimisticAlbumCovers = {};
  context.state.coverLookup.modal.album = album;
  context.cacheCoverLookupGalleryPayload(album, {
    ok: true,
    local_inventory_complete: true,
    selected_source_cover_ref: 'N:/Portrait/cover.jpg',
    active_cover_ref: 'N:/Portrait/cover.jpg',
    local_covers: [
      { candidate_cover_ref: 'N:/Portrait/Art/CD.jpg', relative_path: 'Art/CD.jpg', is_squareish: true, area: 640000, depth: 2 },
      { candidate_cover_ref: 'N:/Portrait/cover.jpg', relative_path: 'cover.jpg', is_squareish: false, is_active: true, area: 480000, depth: 1 },
    ],
    other_art: [
      { candidate_cover_ref: 'N:/Portrait/Art/Front.jpg', relative_path: 'Art/Front.jpg', is_squareish: false, area: 900000, depth: 2 },
    ],
  });
  context.applyCoverLookupGalleryPayload(context.cachedCoverLookupGalleryPayload(album), { confirmLocalInventory: false });

  context.applyOptimisticLocalCoverSelection(album, 'N:/Portrait/Art/Front.jpg');
  context.applyCoverLookupGalleryPayload(context.cachedCoverLookupGalleryPayload(album), { confirmLocalInventory: false });

  const modal = context.state.coverLookup.modal;
  assert.deepEqual(Array.from(modal.localCovers, cover => cover.candidate_cover_ref).sort(),
    ['N:/Portrait/Art/CD.jpg', 'N:/Portrait/Art/Front.jpg']);
  assert.deepEqual(Array.from(modal.otherArt, cover => [cover.candidate_cover_ref, Boolean(cover.is_active)]),
    [['N:/Portrait/cover.jpg', false]]);
  assert.equal(modal.activeLocalSelectionRef, 'N:/Portrait/Art/Front.jpg');
});

// FTC-COVERS-032: a cover save hands the open Album Details only its cover fields; the poor-art flag the server
// computed for the saved art is one of them, or the replaced cover's alert comes back over the new cover.
require('node:test')('a saved cover hands the open album the saved art quality with its cover fields', () => {
  const context = loadHelper();
  const fields = context.savedAlbumCoverFields({
    cover_ref: 'new', cover_revision: 'r2', local_cover_width: 1200, local_cover_height: 1200,
    poor_art_quality: false, title: 'Kept', tracks: [],
  });
  assert.deepEqual(JSON.parse(JSON.stringify(fields)), {
    cover_ref: 'new', cover_revision: 'r2', local_cover_width: 1200, local_cover_height: 1200, poor_art_quality: false,
  });
  assert.equal(JSON.parse(JSON.stringify(context.savedAlbumCoverFields({ cover_ref: 'x', poor_art_quality: true })))
    .poor_art_quality, true);
  assert.equal('poor_art_quality' in context.savedAlbumCoverFields({ cover_ref: 'x' }), false);
});

// FTC-COVERS-067: after an ordered save the gallery card shows the picture the chosen card already decoded. The
// gallery's cover cache shows that address as it is, like a single-cover save's, instead of fetching it again.
require('node:test')('an ordered save hands the gallery cache the decoded front picture it shows', () => {
  const shown = [];
  const context = loadHelper({
    galleryCoverPreviewCache: { showDecodedAddress: (url) => shown.push(url) },
    getAlbumPathSignature: () => '/Shuffle/01.flac',
    resolveAlbumDetailsCoverSlots: (album) => album.selected_covers.map((slot) => ({
      imageUrl: slot.image_url, ...(slot.preview_url ? { previewUrl: slot.preview_url } : {}),
    })),
    albumDetailsCoverPreviewUrl: (slot) => slot.previewUrl || `${slot.imageUrl}&size=480`,
  });
  context.state.coverLookup.optimisticAlbumCovers = {};
  const album = { key: 'shuffle' };
  const decoded = '/cover/card-a?size=480&v=hash-a';
  context.rememberSavedOrderedFrontCover(album, [
    { selection_id: 'a', image_url: '/cover?selection_id=a', preview_url: decoded },
    { selection_id: 'b', image_url: '/cover?selection_id=b', preview_url: '/cover/card-b?size=480&v=hash-b' },
  ]);
  assert.equal(context.state.coverLookup.optimisticAlbumCovers['/Shuffle/01.flac'].src, decoded);
  assert.deepEqual(shown, [decoded]);
  // A saved cover no card decoded is not on the page: the cache loads it as usual.
  context.rememberSavedOrderedFrontCover(album, [{ selection_id: 'c', image_url: '/cover?selection_id=c' }]);
  assert.deepEqual(shown, [decoded]);
});

require('node:test')('a saved cover read back is on every copy of its album the page holds, and draws nothing that shows it already', () => {
  const { context } = coverSaveContext({ ok: true });
  const copy = (extra) => ({ key: 'saved', cover_ref: 'before', remote_cover_url: 'https://images.example/old.jpg', ...extra });
  const other = { key: 'other', cover_ref: 'other' };
  const held = Object.fromEntries(['card', 'base', 'root', 'artist', 'family', 'unmounted', 'open', 'secondTab']
    .map((name) => [name, copy({ name })]));
  const groupOf = (...albums) => [{ artist: 'One', albums }];
  context.state.view = { artist_groups: groupOf(held.card, other), related_filter_base_primary_groups: groupOf(held.base) };
  context.state.gallery = {
    reusableRootBrowseView: { artist_groups: groupOf(held.root) },
    reusableSelectedArtistBrowseViews: { one: { primary_artist_groups: groupOf(held.artist) } },
    relatedFilterDefaultFamilyGroups: groupOf(held.family),
  };
  context.state.modalReleases = [held.open, held.secondTab];
  context.state.modalReleaseIndex = 0;
  const drawn = [];
  const modal = [];
  Object.assign(context, {
    virtualGrid: { sections: [{ kind: 'label' }, { kind: 'artist', group: groupOf(held.unmounted)[0] }] },
    preserveDocumentScrollPosition: (callback) => callback(),
    getTrackModalElements: () => ({ overlay: { hidden: false } }),
    albumDetailsShowsCovers: () => false,
    refreshRenderedAlbumCoverOnly: (album) => drawn.push(album.cover_ref),
    renderTrackModalRelease: (album) => modal.push(album),
  });
  const helpers = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/response-state-helpers.js'), 'utf8');
  for (const name of ['getRelatedFilterCacheState', 'listHeldAlbums']) {
    const start = helpers.indexOf(`function ${name}(`);
    vm.runInContext(helpers.slice(start, helpers.indexOf('\n}', start) + 2), context);
  }
  const saved = { key: 'saved', cover_ref: 'after', cover_revision: 'r2', tracks: [{ path: 'one' }] };

  context.showSavedAlbumCovers(new Map([['saved', saved], ['not held', { cover_ref: 'x' }]]));

  for (const [name, album] of Object.entries(held)) {
    assert.deepEqual({ ...album }, { key: 'saved', name, cover_ref: 'after', cover_revision: 'r2', remote_cover_url: null }, name);
  }
  assert.deepEqual(other, { key: 'other', cover_ref: 'other' });
  assert.deepEqual(drawn, ['after']);
  assert.deepEqual(modal, [held.open]);

  context.showSavedAlbumCovers(new Map([['saved', saved], ['not held', { cover_ref: 'x' }]]));
  assert.deepEqual([drawn.length, modal.length], [1, 1], 'the same cover again draws nothing');
});
