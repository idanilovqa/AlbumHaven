const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');

function loadComponents() {
  const context = {
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'),
  };
  context.window = context;
  vm.createContext(context);
  vm.runInContext(
    fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'button-component.js'), 'utf8'),
    context,
  );
  for (const filename of ['gallery-main-components.js', 'alert-components.js', 'player-track-source.js', 'album-track-table.js', 'album-details-components.js']) {
    vm.runInContext(
      fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', filename), 'utf8'),
      context,
    );
  }
  return context;
}

test('Loose Tracks header delegates every slot to the shared GalleryBar renderer', () => {
  const context = loadComponents();
  let received = null;
  context.buildGalleryBarContentsHtml = config => {
    received = config;
    return '<shared-gallery-bar>';
  };

  const html = context.buildLooseTracksPageHeaderHtml({
    title: 'Женя машина',
    subtitle: '85 tracks',
    leadingHtml: '<artbox>',
    actionsHtml: '<actions>',
  });

  assert.equal(html, '<shared-gallery-bar>');
  assert.deepEqual(JSON.parse(JSON.stringify(received)), {
    pageHeading: true,
    leadingHtml: '<artbox>',
    title: 'Женя машина',
    titleId: 'non-album-modal-title',
    summary: '85 tracks',
    summaryId: 'non-album-modal-subtitle',
    actionsHtml: '<actions>',
  });
});

test('Album Details consumes only authorized selected-cover presentation slots', () => {
  const context = loadComponents();
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.resolveAlbumDetailsCoverSlots({
      selected_covers_loaded: true,
      selected_covers: [
        { selection_id: 'front', image_url: '/cover?selection_id=front', path: 'C:/private/front.jpg' },
        { selection_id: 'back', unavailable: true, path: 'C:/private/back.jpg' },
      ],
    }))),
    [
      { selectionId: 'front', imageUrl: '/cover?selection_id=front', unavailable: false },
      { selectionId: 'back', imageUrl: '', unavailable: true },
    ],
  );
  assert.equal(context.resolveAlbumDetailsCoverSlots({ selected_covers: [] }).length, 0);
});

test('a saved cover selection never falls back to an older payload of the same album', () => {
  // Owner 2026-12-07: after a two-cover save Album Details showed both, then one cover, then both again: a view of
  // the album read before the save landed carried the older selection.
  const context = loadComponents();
  const saved = [
    { selection_id: 'front', image_url: '/cover?selection_id=front' },
    { selection_id: 'back', image_url: '/cover?selection_id=back' },
  ];
  context.rememberConfirmedAlbumCoverSelection(970, 5, saved);
  const ids = (album) => context.resolveAlbumDetailsCoverSlots(album).map((slot) => slot.selectionId);

  const older = {
    album_id: 970, selected_covers_album_id: 970, selected_covers_loaded: true, selected_covers_revision: 4,
    selected_covers: [{ selection_id: 'old', image_url: '/cover?selection_id=old' }],
  };
  assert.deepEqual(ids(older), ['front', 'back'], 'an older payload keeps the saved stack');
  assert.deepEqual(ids({ album_id: 970, selected_covers_loaded: false }), ['front', 'back'], 'so does one without a selection');
  assert.deepEqual(ids({ ...older, selected_covers_revision: 6 }), ['old'], 'a newer save, from anywhere, wins');
  assert.deepEqual(ids({ ...older, album_id: 971, selected_covers_album_id: 971 }), ['old'], 'other albums are untouched');
  context.rememberConfirmedAlbumCoverSelection(970, 3, [{ selection_id: 'stale' }]);
  assert.deepEqual(ids(older), ['front', 'back'], 'an older confirmation never replaces a newer one');
  context.forgetConfirmedAlbumCoverSelection(970);
  assert.deepEqual(ids(older), ['old'], 'a single-cover save hands the album its own copy again');
});

test('a downloaded cover slot carries its provider and album page for the source badge', () => {
  // Owner 2026-12-05: the badge links to the provider's page for the album; an older save has none.
  const context = loadComponents();
  assert.deepEqual(
    JSON.parse(JSON.stringify(context.resolveAlbumDetailsCoverSlots({
      selected_covers_loaded: true,
      selected_covers: [
        { selection_id: 'new', kind: 'local', source: 'apple', album_url: 'https://music.apple.com/us/album/x/1', image_url: '/cover?selection_id=new' },
        { selection_id: 'old', kind: 'local', source: 'apple', image_url: '/cover?selection_id=old' },
      ],
    }))),
    [
      { selectionId: 'new', kind: 'local', source: 'apple', albumUrl: 'https://music.apple.com/us/album/x/1', imageUrl: '/cover?selection_id=new', unavailable: false },
      { selectionId: 'old', kind: 'local', source: 'apple', imageUrl: '/cover?selection_id=old', unavailable: false },
    ],
  );
});

test('Album Details keeps a singleton on the existing artbox', () => {
  const context = loadComponents();
  const frontHtml = '<span class="album-artbox">Front</span>';
  const html = context.buildAlbumDetailsCoverStackHtml({
    frontHtml,
    albumName: 'Album',
    slots: [{ selection_id: 'front', image_url: '/cover?selection_id=front' }],
  });

  assert.equal(html, frontHtml);
});

test('Album Details keeps an unavailable saved slot explicit when only the primary is available', () => {
  const context = loadComponents();
  const html = context.buildAlbumDetailsCoverStackHtml({
    frontHtml: '<span class="album-artbox">Front</span>',
    albumName: 'Album',
    slots: [
      { selection_id: 'front', image_url: '/cover?selection_id=front' },
      { selection_id: 'missing', unavailable: true },
    ],
  });

  assert.match(html, /album-details-cover-stack/);
  assert.match(html, /is-unavailable[^>]*role="img"/);
  assert.doesNotMatch(html, /data-album-details-cover-step/);
});

test('Album Details stacks authorized covers in saved order with shared buttons', () => {
  const context = loadComponents();
  const html = context.buildAlbumDetailsCoverStackHtml({
    frontHtml: '<span class="album-artbox">Front</span>',
    albumName: 'Album',
    activeIndex: 0,
    slots: [
      { selection_id: 'front', image_url: '/cover?selection_id=front' },
      { selection_id: 'back', image_url: '/cover?selection_id=back' },
      { selection_id: 'insert', unavailable: true },
    ],
  });

  assert.match(html, /album-details-cover-stack/);
  assert.match(html, /data-album-details-cover-index="1"[\s\S]*selection_id=back/);
  assert.match(html, /class="album-details-cover-stack__rear is-bottom is-unavailable"[^>]*data-album-details-cover-index="2"/);
  assert.match(html, /data-album-details-cover-step="-1"/);
  assert.match(html, /data-album-details-cover-step="1"/);
  assert.match(html, /action-button--bare/);
  assert.doesNotMatch(html, /[A-Z]:\\|data-cover-path|\/Music\//);
});

test('Album Details stack exposes bounded pointer-position variables', () => {
  const context = loadComponents();
  const listeners = {};
  const values = new Map();
  const stack = {
    dataset: {},
    style: {
      setProperty(name, value) { values.set(name, value); },
      removeProperty(name) { values.delete(name); },
    },
    addEventListener(type, listener) { listeners[type] = listener; },
    getBoundingClientRect: () => ({ left: 10, top: 20, width: 100, height: 200 }),
  };

  context.bindAlbumDetailsCoverStackPointer(stack);
  listeners.pointermove({ clientX: 110, clientY: 20 });
  assert.equal(values.get('--album-cover-pointer-x'), '2.000px');
  assert.equal(values.get('--album-cover-pointer-y'), '-2.000px');
  assert.equal(values.get('--album-cover-pointer-rotation'), '0.600deg');
  listeners.pointerup();
  assert.equal(values.size, 0);
  listeners.pointermove({ clientX: 110, clientY: 20 });
  listeners.pointerleave();
  assert.equal(values.size, 0);
});

test('a mouse press on the cover arrows or rear covers neither selects text nor takes focus', () => {
  const context = loadComponents();
  const listeners = {};
  const stack = { dataset: {}, style: { setProperty() {}, removeProperty() {} }, addEventListener(type, listener) { listeners[type] = listener; } };
  context.bindAlbumDetailsCoverStackPointer(stack);
  const press = (button, matches) => {
    let prevented = false;
    listeners.mousedown({ button, target: { closest: () => (matches ? {} : null) }, preventDefault() { prevented = true; } });
    return prevented;
  };
  assert.equal(press(0, true), true);
  assert.equal(press(0, false), false, 'the front cover keeps its normal press');
  assert.equal(press(2, true), false, 'a right press keeps its context menu');
});

test('Album Details stack reserves layout room and is static under reduced motion', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'track-modal-and-lightbox.css'),
    'utf8',
  );
  assert.match(css, /\.track-modal-dialog:has\(\.album-details-cover-stack\)[^}]*width:\s*min\(1232px/s);
  assert.match(css, /\.track-modal-body:has\(\.album-details-cover-stack\)[^}]*grid-template-columns:\s*minmax\(260px, 320px\)/s);
  assert.match(css, /\.album-details-cover-stack\s*\{[^}]*padding-block:\s*12px/s);
  assert.match(css, /\.album-details-cover-stack__rear\.is-top[^}]*--album-cover-pointer-x/s);
  assert.match(css, /\.album-details-cover-nav\s*\{[^}]*border:\s*0[^}]*background:\s*transparent/s);
  assert.match(css, /@media \(prefers-reduced-motion:\s*reduce\)[\s\S]*\.album-details-cover-stack__rear[^}]*transition:\s*none/s);
});

test('Album Details headers never render library source markers', () => {
  const context = loadComponents();
  const html = context.buildAlbumDetailsHeaderHtml({
    layout: 'classic_bar',
    artist: 'Artist',
    album: 'Album',
    sourceCategories: ['main_library', 'hoard', 'new_arrivals'],
    actionsHtml: '<button type="button">Close</button>',
  });

  assert.doesNotMatch(html, /album-details-source-markers|aria-label="Hoard"|aria-label="New Arrivals"/);
  assert.match(html, /album-details-header__actions/);
});

test('UI-ARTQ: the poor-art warning leaves the header and sits on the album art', () => {
  const context = loadComponents();
  const header = context.buildAlbumDetailsHeaderHtml({ layout: 'classic_bar', artist: 'Sandy Alex G', album: 'Rocket', year: '2017', poorArtQuality: true });
  assert.doesNotMatch(header, /Poor art quality|quality-alert/, 'never in the header');

  const inserted = [];
  const shell = { insertAdjacentHTML: (_where, html) => inserted.push(['art', html]) };
  const body = { insertAdjacentHTML: (_where, html) => inserted.push(['body', html]) };
  const removed = [];
  const page = { classList: { contains: () => false }, querySelectorAll: () => [{ remove: () => removed.push(1) }] };
  const cover = { closest: (selector) => (selector === '#track-modal' ? page : body), querySelector: () => shell };
  context.renderAlbumArtQualityAlert(cover, { poor_art_quality: true });
  assert.equal(removed.length, 1, 'a re-render replaces the previous alert');
  assert.equal(inserted[0][0], 'art');
  assert.match(inserted[0][1], /small-alert small-alert--warning album-details-art-quality-alert" role="status" aria-label="Poor art quality"[^>]*tabindex="0"/);
  assert.match(inserted[0][1], /small-alert__text">Poor art quality</);

  context.usesMobilePageLayout = () => true;
  page.classList.contains = (name) => name === 'is-mobile-page';
  context.renderAlbumArtQualityAlert(cover, { poor_art_quality: true });
  assert.equal(inserted[1][0], 'body', 'mobile places it on the page body, not the header');

  context.renderAlbumArtQualityAlert(cover, { poor_art_quality: false });
  assert.equal(inserted.length, 2, 'albums without the classification show nothing');
});

test('Album Details renders library sources as focusable compact alerts in the source color', () => {
  const context = loadComponents();
  const html = context.buildAlbumCoverSourceMarkersHtml({
    root_provenance: { categories: ['main_library', 'hoard', 'new_arrivals'] },
  });

  assert.match(html, /album-details-cover-source-markers/);
  assert.match(html, /aria-label="Hoard"/);
  assert.match(html, /aria-label="New Arrivals"/);
  assert.match(html, /small-alert small-alert--info small-alert--tone-hoard album-details-source-marker album-details-source-marker--hoard"[^>]*tabindex="0"/);
  assert.match(html, /small-alert--tone-new_arrivals[^"]*album-details-source-marker--new_arrivals"[^>]*tabindex="0"/);
  assert.match(html, /small-alert__icon"><svg viewBox="0 0 48 48"/, 'the alert shows the source glyph, not a generic info icon');
  assert.match(html, /small-alert__text">Hoard</);
  assert.doesNotMatch(html, /<button|data-open-tracklist/);
  assert.equal(context.buildAlbumCoverSourceMarkersHtml({ source: 'main_library' }), '');
});

test('Album Details source markers reuse the gallery source glyphs and obey the icon preference', () => {
  const context = loadComponents();
  const hoardGlyph = context.buildLibrarySourceGlyphHtml('hoard');
  const arrivalsGlyph = context.buildLibrarySourceGlyphHtml('new_arrivals');
  assert.match(hoardGlyph, /viewBox="0 0 48 48"/);
  assert.match(arrivalsGlyph, /viewBox="0 0 48 48"/);

  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-details-components.css'),
    'utf8',
  );
  assert.match(css, /\.album-details-source-markers\s*\{[^}]*display:\s*inline-flex/s);
  assert.match(css, /:root\[data-library-source-icons="false"\][^}]*\.album-details-source-markers\s*\{[^}]*display:\s*none/s);
  const alertCss = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'alert-components.css'), 'utf8');
  assert.match(alertCss, /\.small-alert--tone-hoard\s*\{\s*--alert-edge:\s*var\(--library-source-hoard/);
  assert.match(alertCss, /\.small-alert--tone-new_arrivals\s*\{\s*--alert-edge:\s*var\(--library-source-arrivals/);
});

test('Album Details places source labels in the header and never under artwork', () => {
  const context = loadComponents();
  const labels = context.buildAlbumCoverSourceMarkersHtml({root_provenance: {categories: ['hoard', 'new_arrivals']}});
  for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
    const html = context.buildAlbumDetailsHeaderHtml({layout, album: 'G_d’s Pee AT STATE’S END!', releaseType: 'ALBUM', sourceMarkersHtml: labels});
    assert.match(html, /album-details-header__release-type[^>]*>ALBUM/);
    assert.match(html, /small-alert[^"]*album-details-source-marker/);
    assert.ok(html.includes('>Hoard</span>'));
    assert.ok(html.includes('>New Arrivals</span>'));
    assert.ok(html.indexOf('>ALBUM<') < html.indexOf('>Hoard<'));
  }
  const source = fs.readFileSync(path.join(repoRoot, 'music_app/static/js/runtime/tag-editor-and-optimistic-updates.js'), 'utf8');
  assert.match(source, /sourceMarkersHtml: buildAlbumCoverSourceMarkersHtml\(album\)/);
  assert.equal(source.includes('$' + '{coverSourceMarkersHtml}'), false);
});

test('AlbumDetailsHeader supports the three approved layouts and fat-dot identity separators', () => {
  const context = loadComponents();
  for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
    const html = context.buildAlbumDetailsHeaderHtml({
      layout,
      artist: 'Transatlantic',
      album: 'SMPTe',
      year: '2000',
      releaseType: 'ALBUM',
      tags: ['Missing'],
    });
    assert.match(html, new RegExp(`data-album-details-layout="${layout}"`));
    assert.match(html, /Transatlantic/);
    assert.match(html, /SMPTe/);
    assert.match(html, /2000/);
    assert.match(html, /ALBUM/);
  }
  const classic = context.buildAlbumDetailsHeaderHtml({
    layout: 'classic_bar', artist: 'Transatlantic', album: 'SMPTe', year: '2000', releaseType: 'ALBUM', tags: ['Missing'],
  });
  assert.match(classic, /Transatlantic <span aria-hidden="true">•<\/span> SMPTe <span aria-hidden="true">•<\/span> 2000/);
  assert.match(classic, /class="album-details-header__release-type">ALBUM<\/span>/);
  assert.doesNotMatch(classic, /class="album-details-header__tag">ALBUM<\/span>/);
  assert.match(classic, /class="album-details-header__tag album-details-header__tag--missing">Missing<\/span>/);
});

test('missing Album Details uses OnPageAlert and renders no track table', () => {
  const context = loadComponents();
  const html = context.buildMissingAlbumDetailsHtml({
    canRemove: true,
    albumKey: 'album-1',
  });
  assert.match(html, /Album details unavailable/);
  assert.match(html, /Remove from library/);
  assert.match(html, /Keep as missing/);
  assert.match(html, /data-rescan-missing-album="1"[^>]*>[\s\S]*?Re-scan/);
  // Remove from library is the right-most action (owner, 2026-11-25).
  const order = ['data-rescan-missing-album', 'data-keep-missing-album', 'data-remove-missing-album'].map((attr) => html.indexOf(attr));
  assert.ok(order.every((index) => index >= 0) && order[0] < order[1] && order[1] < order[2], `action order: ${order}`);
  assert.doesNotMatch(html, /small-alert/);
  assert.doesNotMatch(html, /album-track-table/);
});

// Review fix (release 0.12.0): a render during a Re-scan keeps its button disabled, so it cannot start twice.
test('a running Re-scan renders its button disabled and busy', () => {
  const context = loadComponents();
  const rescanButton = (config) => context.buildMissingAlbumDetailsHtml({ canRemove: true, albumKey: 'a', ...config })
    .match(/<button[^>]*data-rescan-missing-album="1"[^>]*>/)[0];
  assert.match(rescanButton({ rescanRunning: true }), / disabled aria-disabled="true"/);
  assert.match(rescanButton({ rescanRunning: true }), /aria-busy="true"/);
  assert.doesNotMatch(rescanButton({}), /disabled|aria-busy/);
});

// Owner (2026-11-24): a Re-scan's answer stays in the Album Details alert instead of a vanishing toast.
test('a Re-scan message replaces the stored reason in the missing alert; a found album gets a success alert', () => {
  const context = loadComponents();
  const notFound = 'Album must have been deleted or moved out of the library. '
    + 'Add it back to one of the library paths to see it in the app';
  const html = context.buildMissingAlbumDetailsHtml({ canRemove: true, albumKey: 'a', reason: 'deleted', rescanMessage: notFound });
  assert.match(html, /data-on-page-alert="error"/);
  assert.match(html, /class="on-page-alert on-page-alert--error missing-album-rescan-result"/);
  assert.match(html, new RegExp(`<p class="on-page-alert__message">${notFound}</p>`));
  assert.doesNotMatch(html, /deleted from disk|library entry is still saved/);
  assert.match(html, /data-rescan-missing-album="1"/);
  assert.doesNotMatch(context.buildMissingAlbumDetailsHtml({ canRemove: true, albumKey: 'a' }), /missing-album-rescan-result/);

  const found = context.buildMissingAlbumRescanFoundHtml('Album found and restored.');
  assert.match(found, /class="on-page-alert on-page-alert--success missing-album-rescan-result" role="status"/);
  assert.match(found, /<p class="on-page-alert__message">Album found and restored\.<\/p>/);
  assert.doesNotMatch(found, /data-rescan-missing-album|on-page-alert__title/);
});

test('missing Album Details states why the album is missing', () => {
  const context = loadComponents();
  const deleted = context.buildMissingAlbumDetailsHtml({ canRemove: true, albumKey: 'a', reason: 'deleted' });
  const unreachable = context.buildMissingAlbumDetailsHtml({ canRemove: true, albumKey: 'a', reason: 'unreachable' });
  const viewer = context.buildMissingAlbumDetailsHtml({ canRemove: false, albumKey: 'a', reason: 'unreachable' });
  assert.match(deleted, /The files of this album were deleted from disk\. Its library entry is still saved\./);
  assert.match(unreachable, /drive or network share holding this album cannot be reached/);
  assert.doesNotMatch(viewer, /Re-scan|Remove from library|data-keep-missing-album/);
  assert.match(viewer, /data-close-track-modal="1"[^>]*>[\s\S]*?Keep as missing/);
  assert.match(deleted, /data-keep-missing-album="1"[^>]*>[\s\S]*?Keep as missing/);
  assert.match(viewer, /Ask an owner or administrator to remove it\./);
});

test('Album Details delegates action geometry to ActionButton and aligns stacked actions to line one', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-details-components.css'),
    'utf8',
  );
  assert.doesNotMatch(css, /\.album-details-header__action\s*\{[^}]*width:\s*34px[^}]*height:\s*34px/s);
  assert.match(css, /\.album-details-header\s*\{[^}]*width:\s*100%[^}]*align-items:\s*center/s);
  assert.match(css, /\.album-details-header__actions\s*\{[^}]*margin-left:\s*auto/s);
  assert.match(
    css,
    /\.album-details-header__release-type,\s*\.album-details-header__tag\s*\{[^}]*--album-details-tag-accent:[^}]*padding:\s*2px 8px[^}]*border:\s*1px solid[^}]*color:\s*var\(--album-details-tag-accent\)[^}]*font-weight:\s*750/s,
  );
  assert.match(css, /\.album-details-header__tag--missing\s*\{[^}]*--album-details-tag-accent:\s*var\(--appearance-error/s);
  assert.match(css, /data-album-details-layout="stacked_bar"[^}]*align-items:\s*flex-start/s);
});

test('Album Details header actions use the approved outline icons instead of text or emoji glyphs', () => {
  const context = loadComponents();
  const html = context.buildAlbumDetailsHeaderActionsHtml({ missing: false });

  assert.match(html, /album-details-header__action-icon--edit/);
  assert.match(html, /album-details-header__action-icon--folder/);
  assert.match(html, /album-details-header__action-icon--close/);
  assert.match(html, /aria-hidden="true"/);
  assert.match(html, /ui-button--icon ui-button--medium action-button/);
  assert.doesNotMatch(html, /&#9998;|📁|✕/);
  assert.match(html, /data-open-track-modal-editor="1"/);
  assert.match(html, /data-open-track-modal-folder="1"/);
});

test('Album Details hides Open folder when the client cannot open server-local paths', () => {
  const context = loadComponents();
  context.AlbumHavenCapabilities = { allows: capability => capability !== 'library.files.open_location' };
  const html = context.buildAlbumDetailsHeaderActionsHtml({ missing: false });

  assert.match(html, /data-open-track-modal-editor="1"/);
  assert.match(html, /data-close-track-modal="1"/);
  assert.doesNotMatch(html, /track-modal-folder|data-open-track-modal-folder/);
});

test('Loose Tracks main-window header uses bare Edit Tags and a frameless clearable selection status', () => {
  const context = loadComponents();
  const html = context.buildAlbumDetailsHeaderHtml({
    variant: 'copy',
    title: 'Loose Tracks',
    subtitle: 'Non-album tracks found in Folkstone and family artist folders.',
    titleId: 'non-album-modal-title',
    subtitleId: 'non-album-modal-subtitle',
    actionsHtml: context.buildLooseTracksHeaderActionsHtml({ showClose: false }),
  });

  assert.match(html, /class="album-details-header"/);
  assert.match(html, /data-album-details-variant="copy"/);
  assert.match(html, /id="non-album-modal-title">Loose Tracks</);
  assert.match(html, /id="non-album-modal-subtitle">Non-album tracks found in Folkstone and family artist folders\.<\/div>/);
  assert.match(html, /id="non-album-modal-edit-tags"/);
  assert.match(html, /data-non-album-selection-status[^>]*hidden/);
  assert.match(html, /data-non-album-selection-count[^>]*role="status"[^>]*><\/span>/);
  assert.doesNotMatch(html, /0 selected/);
  assert.match(html, /data-open-non-album-tag-editor="1"/);
  assert.match(html, /album-details-header__action-icon--edit/);
  assert.match(html, /data-clear-non-album-track-selection="1"/);
  assert.match(html, /aria-label="Clear track selection"/);
  assert.equal((html.match(/action-button--bare/g) || []).length, 2);
  assert.doesNotMatch(html, /id="non-album-modal-close"|data-close-non-album-modal/);
  assert.equal((html.match(/ui-button--icon ui-button--medium action-button/g) || []).length, 2);
  assert.doesNotMatch(html, /album-details-header__action-icon--folder|&#9998;|✕/);
});

test('Loose Tracks disables Edit Tags when the capability bootstrap denies it', () => {
  const context = loadComponents();
  context.AlbumHavenCapabilities = { allows: () => false };

  const html = context.buildLooseTracksHeaderActionsHtml();
  const editButton = html.match(/<button[^>]*id="non-album-modal-edit-tags"[^>]*>/)?.[0] || '';

  assert.match(editButton, /\sdisabled(?:\s|>)/);
  assert.match(editButton, /aria-disabled="true"/);
  assert.doesNotMatch(editButton, /data-open-non-album-tag-editor/);
});

test('Loose Tracks page header uses GalleryBar geometry and keeps Back beside both text lines', () => {
  const context = loadComponents();
  const html = context.buildLooseTracksPageHeaderHtml({
    subtitle: '155 tracks · ДДТ and family',
    leadingHtml: '<button class="non-album-modal-back">Back</button>',
    actionsHtml: '<button>Edit</button>',
  });

  assert.match(html, /^<button class="non-album-modal-back">Back<\/button><div class="gallery-bar__context">/);
  assert.match(html, /<h1 class="gallery-bar__title" id="non-album-modal-title">Loose Tracks<\/h1>/);
  assert.match(html, /<p class="gallery-bar__summary" id="non-album-modal-subtitle">155 tracks · ДДТ and family<\/p>/);
  assert.match(html, /<div class="gallery-bar__actions"><button>Edit<\/button><\/div>$/);
});

test('Loose Tracks template delegates its header geometry to GalleryBar', () => {
  const template = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'templates', 'partials', 'primary-modals.html'),
    'utf8',
  );
  const modalStart = template.indexOf('<div class="non-album-modal"');
  const modalEnd = template.indexOf('</div>\n\n  <div', modalStart);
  const modal = template.slice(modalStart, modalEnd);

  assert.match(modal, /<div class="non-album-modal-header gallery-bar page-gallery-bar" id="non-album-modal-header" data-gallery-bar data-gallery-bar-instance="page"><\/div>/);
  assert.doesNotMatch(modal, /&#9998;|>✕<|class="icon-button/);
});

test('missing Album Details disables edit and folder actions while leaving Close active', () => {
  const context = loadComponents();
  const html = context.buildAlbumDetailsHeaderActionsHtml({ missing: true });
  const editButton = html.match(/<button[^>]*id="track-modal-edit-tags"[^>]*>/)?.[0] || '';
  const folderButton = html.match(/<button[^>]*id="track-modal-folder"[^>]*>/)?.[0] || '';
  const closeButton = html.match(/<button[^>]*id="track-modal-close"[^>]*>/)?.[0] || '';

  for (const unavailableButton of [editButton, folderButton]) {
    assert.match(unavailableButton, /\sdisabled(?:\s|>)/);
    assert.match(unavailableButton, /aria-disabled="true"/);
    assert.doesNotMatch(unavailableButton, /data-open-track-modal-(?:editor|folder)/);
  }
  assert.doesNotMatch(closeButton, /\sdisabled(?:\s|>)/);
  assert.match(closeButton, /data-close-track-modal="1"/);
});

test('Album Details owns icon masks but delegates disabled treatment to ActionButton', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-details-components.css'),
    'utf8',
  );

  assert.match(css, /\.album-details-header__action-icon\s*\{[^}]*width:\s*18px[^}]*height:\s*18px[^}]*background:\s*currentColor/s);
  assert.match(css, /album-details-header__action-icon--edit[^}]*tabler-tag\.svg/s);
  assert.match(css, /album-details-header__action-icon--folder[^}]*tabler-folder-open\.svg/s);
  assert.match(css, /album-details-header__action-icon--close[^}]*tabler-x\.svg/s);
  assert.doesNotMatch(css, /\.album-details-header__action:disabled/);
});

test('Album Details loading shell uses the same outline icon treatment', () => {
  const template = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'templates', 'partials', 'primary-modals.html'),
    'utf8',
  );
  const headerStart = template.indexOf('<div class="track-modal-header">');
  const headerEnd = template.indexOf('<div class="track-modal-tabs"', headerStart);
  const header = template.slice(headerStart, headerEnd);

  assert.match(header, /album-details-header__action-icon--edit/);
  assert.match(header, /album-details-header__action-icon--folder/);
  assert.match(header, /album-details-header__action-icon--close/);
  assert.match(header, /action_button/);
  assert.doesNotMatch(header, /&#9998;|📁|✕/);
});

test('Editorial Album Details aligns the track table with its title and metadata', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'track-modal-and-lightbox.css'),
    'utf8',
  );
  assert.match(
    css,
    /\.track-modal-dialog:has\(> \.track-modal-header > \.album-details-header\[data-album-details-layout="editorial_canvas"\]\) \.track-modal-list\s*\{[^}]*padding-left:\s*0/s,
  );
});

test('Editorial mobile stacking wins the same-selector cascade after desktop layout rules', () => {
  const css = fs.readFileSync(path.join(repoRoot, 'music_app/static/css/runtime/track-modal-and-lightbox.css'), 'utf8');
  const dialog = '.track-modal-dialog:has(> .track-modal-header > .album-details-header[data-album-details-layout="editorial_canvas"])';
  for (const [selector, display] of [[dialog, 'flex'], [`${dialog} > .track-modal-body`, 'grid']]) {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const rules = [...css.matchAll(new RegExp(`${escaped}\\s*\\{([^}]*)\\}`, 'g'))];
    assert.ok(rules.length >= 2);
    assert.match(rules.at(-1)[1], new RegExp(`display:\\s*${display}\\s*;`), 'the mobile declaration must not be overridden by a later unconditional desktop declaration');
    assert.ok(css.lastIndexOf('@media (max-width: 720px)', rules.at(-1).index) > rules[0].index);
  }
});

test('missing Album Details host does not draw a second alert surface', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'track-modal-and-lightbox.css'),
    'utf8',
  );
  assert.match(css, /\.track-modal-missing-warning\s*\{[^}]*padding:\s*0\s*;/s);
  assert.match(css, /\.track-modal-missing-warning\s*\{[^}]*border:\s*0\s*;/s);
  assert.match(css, /\.track-modal-missing-warning\s*\{[^}]*background:\s*transparent\s*;/s);
});

test('an album whose tag names another artist shows its MusicBrainz artist, display only', () => {
  const context = loadComponents();
  const greyAlbum = {
    album_artist: 'Jay-Z',
    musicbrainz_artist: { canonical_name: 'Danger Mouse', tag_differs: true },
  };

  assert.equal(context.albumDisplayArtist(greyAlbum), 'Danger Mouse');
  assert.equal(context.albumTaggedArtistNote(greyAlbum), 'Tagged as Jay-Z');
  // An identity that agrees with the tag, or none, keeps the tag and adds no note.
  // A split artist's album names its own MusicBrainz artist.
  assert.equal(context.albumTaggedArtistNote({ album_artist: 'Amarok', musicbrainz_artist: {
    canonical_name: 'Amarok', disambiguation: 'Spanish fusion band', tag_differs: false, split: true } }),
  'MusicBrainz: Amarok (Spanish fusion band)');
  for (const album of [{ album_artist: 'Amarok', musicbrainz_artist: { canonical_name: 'Amarok', tag_differs: false } },
    { album_artist: 'Amarok' }]) {
    assert.equal(context.albumDisplayArtist(album), 'Amarok');
    assert.equal(context.albumTaggedArtistNote(album), '');
  }
});

test('an artist matched under another name is titled with its MusicBrainz name, display only', () => {
  const context = loadComponents();
  const credited = { canonical_name: 'Danger Mouse', credited_as: 'Jay-Z' };

  assert.equal(context.galleryArtistDisplayName('Jay-Z', credited), 'Danger Mouse');
  assert.equal(context.galleryArtistDisplayName('Amarok', { canonical_name: 'Amarok' }), 'Amarok');
  assert.equal(context.galleryArtistDisplayName('Amarok', { identities: [] }), 'Amarok');
  assert.match(context.buildGalleryBarHtml({ contextKind: 'artist', artist: 'Jay-Z', albumCount: 1, artist_musicbrainz: credited }),
    /data-gallery-context-name>Danger Mouse<\/span>.*data-artist="Jay-Z"/s, 'the info trigger still names the tag');
});

test('a split artist\'s panel lists each MusicBrainz artist with its albums and link', () => {
  const context = loadComponents();
  context.document = { querySelector: () => null, getElementById: () => null, addEventListener() {} };
  vm.runInContext(
    fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'gallery-main-interactions.js'), 'utf8'),
    context,
  );
  const html = context.buildGalleryArtistIdentitiesHtml({ identities: [
    { artist_mbid: '75d43a2e-ba60-427c-b2c7-bb666053d2f1', musicbrainz_url: 'https://musicbrainz.org/artist/75d43a2e-ba60-427c-b2c7-bb666053d2f1', canonical_name: 'Amarok',
      disambiguation: 'Polish progressive rock band', album_count: 4 },
    { artist_mbid: 'b42d111d-5932-4c00-8562-8bbf7203f850', musicbrainz_url: 'https://musicbrainz.org/artist/b42d111d-5932-4c00-8562-8bbf7203f850', canonical_name: 'Amarok',
      disambiguation: 'Spanish fusion band', album_count: 1 },
  ] });

  assert.match(html, /Your albums belong to 2 MusicBrainz artists:/);
  assert.match(html, /Amarok \(Polish progressive rock band\) · 4 albums.*href="https:\/\/musicbrainz\.org\/artist\/75d43a2e-ba60-427c-b2c7-bb666053d2f1"/s);
  assert.match(html, /Amarok \(Spanish fusion band\) · 1 album<.*href="https:\/\/musicbrainz\.org\/artist\/b42d111d-5932-4c00-8562-8bbf7203f850"/s);
  assert.equal(context.buildGalleryArtistIdentitiesHtml({ canonical_name: 'Amarok' }), '');

  // Owner 2026-11-14: a person and their same-named band are separate artists; nothing
  // lists a band "also on MusicBrainz" under the person any more.
  assert.equal(context.buildGalleryArtistIdentitiesHtml({ canonical_name: 'Alice Cooper', associated: [
    { artist_mbid: '4d7928cd-7ed2-4282-8c29-c0c9f966f1bd', canonical_name: 'Alice Cooper', album_count: 7 },
  ] }), '');
});

test('Editorial Album Details wraps long titles without covering header actions', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app/static/css/runtime/album-details-components.css'),
    'utf8',
  );

  assert.match(
    css,
    /data-album-details-layout="editorial_canvas"\] \.album-details-header__primary\s*\{[^}]*white-space:\s*normal;[^}]*overflow-wrap:\s*anywhere;/s,
  );
  assert.match(
    css,
    /data-album-details-layout="editorial_canvas"\] \.album-details-header__actions\s*\{[^}]*grid-column:\s*2;/s,
  );
});

// Owner (2026-12-07): each duplicate copy's tab carries its own small folder icon and the Problematic Files "!",
// all inside one chip; the alert above keeps no folder buttons.
test('duplicate copy tabs carry their folder and Problematic Files icons as sibling buttons in one chip', () => {
  const context = loadComponents();
  const sources = [
    { folder_path: 'C:/Music/Band/Album', copy_format: 'FLAC', tracks: [{ path: 'ref-1a' }, { path: 'ref-1b' }] },
    { folder_path: 'D:/Mirror/Singer/Album', tracks: [{ path: 'ref-2a' }] },
  ];
  const html = context.buildDuplicateCopyTabsHtml(sources, { activeIndex: 1, albumKey: 'band-card', canOpenFolders: true });
  const chips = [...html.matchAll(/<span class="track-modal-duplicate-copy( is-active)?">([\s\S]*?)<\/span>(?=<span class="track-modal-duplicate-copy|$)/g)];
  assert.equal(chips.length, 2);
  assert.deepEqual(chips.map((chip) => Boolean(chip[1])), [false, true]);
  for (const [index, chip] of chips.entries()) {
    const body = chip[2];
    // The tab, then its folder, then its "!": three sibling buttons, never one inside another.
    const buttons = [...body.matchAll(/<button\b([^>]*)>/g)].map((match) => match[1]);
    assert.equal(buttons.length, 3);
    assert.match(buttons[0], new RegExp(`^ class="track-modal-duplicate-tab${index === 1 ? ' is-active' : ''}" type="button" data-track-duplicate-source-index="${index}" title="${sources[index].folder_path}"$`));
    assert.match(buttons[1], /action-button--small action-button--bare track-modal-duplicate-folder"/);
    assert.match(buttons[1], new RegExp(`aria-label="Open Copy ${index + 1} folder" title="${sources[index].folder_path}"`));
    assert.match(buttons[1], new RegExp(`data-open-track-modal-duplicate-folder="1" data-album-key="band-card" data-duplicate-source-index="${index}"`));
    assert.doesNotMatch(body, /action-button__badge/);
    assert.match(buttons[2], /class="track-problem-link track-problem-link--compact" type="button" data-open-track-problematic="1"/);
    assert.match(buttons[2], new RegExp(`data-track-path="${sources[index].tracks[0].path}"`));
    assert.match(buttons[2], new RegExp(`aria-label="Open Copy ${index + 1} in Problematic Files"`));
    assert.match(buttons[2], /title="Duplicate files. Open this copy in Problematic Files"/);
    assert.doesNotMatch(body, /<button\b[^>]*>[^<]*<button/);
  }
  assert.match(chips[0][2], />Copy 1 · FLAC<\/button>/);
  assert.match(chips[1][2], />Copy 2<\/button>/);

  const denied = context.buildDuplicateCopyTabsHtml(sources, { activeIndex: 0, albumKey: 'band-card', canOpenFolders: false });
  assert.doesNotMatch(denied, /data-open-track-modal-duplicate-folder/);
  assert.match(denied, /aria-label="Copy 1 folder" title="C:\/Music\/Band\/Album \(folders open only on the computer running Album Haven\)" disabled aria-disabled="true"/);
  assert.match(denied, /data-open-track-problematic="1"/);
});

test('Album Details callers use presentation-only title and year values', () => {
  const runtimeRoot = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');
  const tagEditorSource = fs.readFileSync(
    path.join(runtimeRoot, 'tag-editor-and-optimistic-updates.js'),
    'utf8',
  );
  const mobileSource = fs.readFileSync(path.join(runtimeRoot, 'album-details-components.js'), 'utf8');

  assert.match(tagEditorSource, /album:\s*album\.display_name\s*\|\|\s*album\.name/);
  assert.match(tagEditorSource, /year:\s*album\.display_year\s*\|\|\s*album\.year/);
  assert.match(mobileSource, /title:\s*album\.display_name\s*\|\|\s*album\.name/);
  assert.match(mobileSource, /album\.display_year\s*\|\|\s*album\.year/);
});

test('cover arrows never flash a ring when the cursor leaves them', () => {
  // Owner 2026-11-16: "after I click if I move the mouse away from the arrow the white circle around arrow
  // flashes". The hover-only `outline: none` reset the outline colour to white, which faded out on leave.
  const css = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'track-modal-and-lightbox.css'), 'utf8');
  // One block covers the arrows at rest and on hover/press, so hover never resets the outline on its own
  // and out-ranks the shared bare-button hover fill (owner 2026-11-17: no hover circle).
  const rule = css.match(/\.album-details-cover-stack \.album-details-cover-nav\.action-button--bare,\s*[^{]*\.album-details-cover-nav\.action-button--bare:is\(:hover, :active\):not\(:disabled\):not\(\[aria-disabled='true'\]\) \{([^}]*)\}/)?.[1] || '';
  assert.match(rule, /background: transparent !important;/);
  assert.match(rule, /outline: none !important;/);
  assert.match(rule, /outline-color: transparent !important;/);
  assert.match(rule, /transition: none;/);
});
