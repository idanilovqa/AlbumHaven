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
  for (const filename of ['gallery-main-components.js', 'gallery-card-component.js', 'alert-components.js', 'compact-data-table.js', 'player-track-source.js', 'album-track-table.js', 'album-details-components.js']) {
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
  assert.match(css, /\.track-modal-dialog:has\(\.album-details-cover-stack\)[^}]*width:\s*min\(892px/s);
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

test('the web header shows the album genres beside its type on one line: every pill to be measured, then "…"', () => {
  const context = loadComponents();
  const genres = ['experimental', 'electronic', 'art pop', 'beatboxing', 'ambient', 'indie <rock>'];
  for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
    const header = context.buildAlbumDetailsHeaderHtml({ layout, artist: 'Sandy Alex G', album: 'Rocket', year: '2017', releaseType: 'Album', genres });
    assert.match(header, /album-details-header__release-type">Album<\/span><div class="ui-metadata-pill-list album-details-header__genres" data-metadata-pill-list data-metadata-pill-tone="gold"/, layout);
    assert.equal((header.match(/ui-metadata-pill--genre"/g) || []).length, 6, layout);
    assert.match(header, /aria-label="Show all 6 genres">…<\/button>/, layout);
    assert.match(header, /indie &lt;rock&gt;/, 'the popover values are escaped');
    assert.doesNotMatch(context.buildAlbumDetailsHeaderHtml({ layout, album: 'Rocket', releaseType: 'Album', genres: ['  '] }), /ui-metadata-pill/, layout);
  }
});

test('the web header names the album in full before its genres: its type, its edition, then the genres', () => {
  const context = loadComponents();
  for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
    const header = context.buildAlbumDetailsHeaderHtml({ layout, artist: 'Example Band', album: 'Quiet Harbour', year: '1994', releaseType: 'ALBUM', tags: ['Deluxe Edition', 'Missing'], genres: ['dream pop'] });
    const labels = header.slice(header.indexOf('</h3>'));
    const places = ['>ALBUM<', '>Deluxe Edition<', '>Missing<', '>dream pop<'].map((text) => labels.indexOf(text));
    assert.ok(places.every((place, index) => place > (places[index - 1] ?? 0)), `${layout}: ${places}`);
  }
  const css = fs.readFileSync(path.join(repoRoot, 'music_app/static/css/runtime/album-details-components.css'), 'utf8');
  assert.match(css, /:is\(\[data-album-details-layout="classic_bar"\], \[data-album-details-layout="stacked_bar"\]\):not\(\[data-album-details-variant="copy"\]\) \.album-details-header__identity \{ display: grid;/,
    'Large cover and Compact put every label on the second line');
});

test('the phone shows the genres under the cover, in Centered cover under its text, never in the page header', () => {
  const context = loadComponents();
  const html = context.buildAlbumDetailsGenresHtml({ musicbrainz_genres: ['experimental', 'electronic', 'art pop', 'idm', 'pop'] });
  assert.match(html, /^<div class="album-details-genres" data-album-details-genres><div class="ui-metadata-pill-list" data-metadata-pill-list data-metadata-pill-tone="gold"/);
  assert.equal((html.match(/ui-metadata-pill--genre"/g) || []).length, 5);
  assert.equal(context.buildAlbumDetailsGenresHtml({}), '');
  const source = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'album-details-components.js'), 'utf8');
  assert.match(source, /syncAlbumDetailsGenres\(album, \{ host: inline && layout === 'editorial_canvas' \? overview : cover, mobile \}\);/);
  assert.match(source, /fitMetadataPillLists\(overlay\);/);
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
  assert.match(html, /data-keep-missing-album="1"[^]*>Keep</);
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
  assert.match(deleted, /data-keep-missing-album="1"[^>]*>[\s\S]*?>Keep</);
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
  const retaggedAlbum = {
    album_artist: 'Stage Name',
    musicbrainz_artist: { canonical_name: 'Main Name', tag_differs: true },
  };

  assert.equal(context.albumDisplayArtist(retaggedAlbum), 'Main Name');
  // An identity that agrees with the tag, or none, keeps the tag.
  for (const album of [{ album_artist: 'Twin Name', musicbrainz_artist: { canonical_name: 'Twin Name', tag_differs: false } },
    { album_artist: 'Twin Name' }]) {
    assert.equal(context.albumDisplayArtist(album), 'Twin Name');
  }
});

// The Album Details header carries no artist notes, in any layout.
function renderReleaseHeader(layout, album) {
  const context = loadComponents();
  const source = fs.readFileSync(
    path.join(repoRoot, 'music_app/static/js/runtime/tag-editor-and-optimistic-updates.js'), 'utf8',
  ).replaceAll('\r\n', '\n');
  const start = source.indexOf('const renderedTrackModalHeaderHtml = new WeakMap();');
  const release = source.indexOf('function renderTrackModalRelease(album) {', start);
  const els = { overlay: {}, header: {}, cover: {}, list: {} };
  Object.assign(context, {
    document: { documentElement: { getAttribute: () => layout } },
    syncMobileAlbumComposition: () => {},
    state: { modalReleases: [], ui: {} },
    getTrackModalElements: () => els,
    getTrackModalAlbumRequestKey: () => 'album-key',
    buildAlbumCoverSourceMarkersHtml: () => '',
    buildAlbumArtboxHtml: () => '',
    albumHasDisplayCover: () => false,
    getAlbumDuplicateSources: () => [],
    getTrackModalDuplicateSourceIndex: () => 0,
    groupAlbumTracks: () => ({ groups: [] }),
    formatAlbumDuration: () => '',
    buildTrackListHtml: () => '',
    buildAlbumRatingHtml: () => '',
    renderTrackModalTabs: () => {},
    refreshTrackModalPlaybackState: () => {},
    // The album cover's stack shows its first cover.
    getTrackModalSelectedCoverIndex: () => 0,
  });
  vm.runInContext(source.slice(start, source.indexOf('\n}\n', release) + 3), context);
  context.renderTrackModalRelease(album);
  return els.header.innerHTML;
}

for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
  for (const [name, identity, tagged, shown] of [
    ['split', { canonical_name: 'Twin Name', disambiguation: 'northern band', split: true, tag_differs: false }, 'Twin Name', 'Twin Name'],
    ['retagged', { canonical_name: 'Main Name', tag_differs: true }, 'Stage Name', 'Main Name'],
  ]) {
    test(`a ${name} album's details show no artist note in the ${layout} layout`, () => {
      const html = renderReleaseHeader(layout, {
        album_artist: tagged, name: 'First Album', edition: 'Deluxe', year: '2005', musicbrainz_artist: identity,
      });

      assert.ok(html.includes(`data-album-details-layout="${layout}"`), html);
      assert.ok(html.includes(shown) && html.includes('First Album'), html);
      assert.deepEqual(
        [...html.matchAll(/<span class="album-details-header__tag[^"]*">([^<]*)</g)].map((match) => match[1]),
        ['Deluxe'],
      );
      assert.doesNotMatch(html, /MusicBrainz:|Tagged as/);
    });
  }
}

test('an artist matched under another name is titled with its MusicBrainz name, display only', () => {
  const context = loadComponents();
  const credited = { canonical_name: 'Main Name', credited_as: 'Stage Name' };

  assert.equal(context.galleryArtistDisplayName('Stage Name', credited), 'Main Name');
  assert.equal(context.galleryArtistDisplayName('Twin Name', { canonical_name: 'Twin Name' }), 'Twin Name');
  assert.equal(context.galleryArtistDisplayName('Twin Name', { identities: [] }), 'Twin Name');
  assert.match(context.buildGalleryBarHtml({ contextKind: 'artist', artist: 'Stage Name', albumCount: 1, artist_musicbrainz: credited }),
    /data-gallery-context-name>Main Name<\/span>.*data-artist="Stage Name"/s, 'the info trigger still names the tag');
});

test('a split artist\'s panel lists each MusicBrainz artist with its albums and link', () => {
  const context = loadComponents();
  context.document = { querySelector: () => null, getElementById: () => null, addEventListener() {} };
  vm.runInContext(
    fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'gallery-main-interactions.js'), 'utf8'),
    context,
  );
  const html = context.buildGalleryArtistIdentitiesHtml({ identities: [
    { artist_mbid: '00000000-0000-4000-8000-000000000a01', musicbrainz_url: 'https://musicbrainz.org/artist/00000000-0000-4000-8000-000000000a01', canonical_name: 'Twin Name',
      disambiguation: 'northern band', album_count: 4 },
    { artist_mbid: '00000000-0000-4000-8000-000000000a02', musicbrainz_url: 'https://musicbrainz.org/artist/00000000-0000-4000-8000-000000000a02', canonical_name: 'Twin Name',
      disambiguation: 'southern band', album_count: 1 },
  ] });

  assert.match(html, /Your albums belong to 2 MusicBrainz artists:/);
  assert.match(html, /Twin Name \(northern band\) · 4 albums.*href="https:\/\/musicbrainz\.org\/artist\/00000000-0000-4000-8000-000000000a01"/s);
  assert.match(html, /Twin Name \(southern band\) · 1 album<.*href="https:\/\/musicbrainz\.org\/artist\/00000000-0000-4000-8000-000000000a02"/s);
  assert.equal(context.buildGalleryArtistIdentitiesHtml({ canonical_name: 'Twin Name' }), '');

  // Owner 2026-11-14: a person and their same-named band are separate artists; nothing
  // lists a band "also on MusicBrainz" under the person any more.
  assert.equal(context.buildGalleryArtistIdentitiesHtml({ canonical_name: 'Alice Cooper', associated: [
    { artist_mbid: '4d7928cd-7ed2-4282-8c29-c0c9f966f1bd', canonical_name: 'Alice Cooper', album_count: 7 },
  ] }), '');
});

test('a collaboration\'s panel links each credited member, in credit order with its join phrase', () => {
  const context = loadComponents();
  context.document = { querySelector: () => null, getElementById: () => null, addEventListener() {} };
  vm.runInContext(
    fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'gallery-main-interactions.js'), 'utf8'),
    context,
  );
  const html = context.buildGalleryArtistIdentitiesHtml({ collaboration: [
    { name: 'Ada North', join_phrase: ' & ', musicbrainz_url: 'https://musicbrainz.org/artist/00000000-0000-4000-8000-0000000000b1' },
    { name: 'Ben South', join_phrase: '', musicbrainz_url: 'https://musicbrainz.org/artist/00000000-0000-4000-8000-0000000000b2' },
  ] });

  assert.match(html, /MusicBrainz credits this name as:/);
  assert.match(html, /Ada North &amp;<.*href="https:\/\/musicbrainz\.org\/artist\/00000000-0000-4000-8000-0000000000b1".*Ben South<.*href="https:\/\/musicbrainz\.org\/artist\/00000000-0000-4000-8000-0000000000b2"/s);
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

// Copies may carry different ratings. Each copy's tab shows its own (the album rating its files
// carry), and a second alert says the copies' ratings differ, beside the duplicates alert. No chooser.
test('copy tabs show each copy rating and differing ratings add their own alert', () => {
  const context = loadComponents();
  const copy = (folder, rating, format) => ({ folder_path: folder, copy_format: format,
    tracks: [{ path: `${folder}/1`, album_rating: 0 }, { path: `${folder}/2`, album_rating: rating }] });
  const differing = [copy('A', 9, 'FLAC'), copy('B', 7), copy('C', 0)];

  assert.deepEqual([...context.duplicateCopyRatings(differing)], [9, 7, null]);
  const tabs = context.buildDuplicateCopyTabsHtml(differing, { activeIndex: 0, albumKey: 'k' });
  assert.match(tabs, />Copy 1 · FLAC · 9\/10<\/button>/);
  assert.match(tabs, />Copy 2 · 7\/10<\/button>/);
  assert.match(tabs, />Copy 3<\/button>/);

  const alerts = context.buildDuplicateCopyAlertsHtml(differing);
  assert.match(alerts, /Duplicate album files/);
  assert.match(alerts, /Duplicate copies have different ratings/);
  assert.equal((alerts.match(/data-on-page-alert="warning"/g) || []).length, 2);

  // One rating (an unrated copy has none to differ from): the duplicates alert alone.
  const same = context.buildDuplicateCopyAlertsHtml([copy('A', 8), copy('B', 8), copy('C', 0)]);
  assert.match(same, /Duplicate album files/);
  assert.doesNotMatch(same, /different ratings/);
});

test('Album Details callers use presentation-only title and year values', () => {
  const runtimeRoot = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');
  const tagEditorSource = fs.readFileSync(
    path.join(runtimeRoot, 'tag-editor-and-optimistic-updates.js'),
    'utf8',
  );
  const mobileSource = fs.readFileSync(path.join(runtimeRoot, 'album-details-components.js'), 'utf8');

  // An applied MusicBrainz data correction (display_title) comes first (S4).
  assert.match(tagEditorSource, /album:\s*album\.display_title\s*\|\|\s*album\.display_name\s*\|\|\s*album\.name/);
  assert.match(tagEditorSource, /year:\s*albumShownYear\(album\)/);
  assert.match(mobileSource, /title:\s*album\.display_title\s*\|\|\s*album\.display_name\s*\|\|\s*album\.name/);
  assert.equal((mobileSource.match(/(?:\[artist, |: )albumShownYear\(album\)/g) || []).length, 2, 'both mobile header layouts');
  assert.doesNotMatch(mobileSource, /album\.display_year\s*\|\|\s*album\.year/, 'no caller bypasses the helper');
});

test('an album shows its remaster or remix year in parentheses after the original year', () => {
  const context = loadComponents();
  assert.equal(context.albumShownYear({ year: '1976', display_edition_year: '2001' }), '1976 (2001)');
  assert.equal(context.albumShownYear({ year: '2011', display_year: '1977', display_edition_year: '2011' }), '1977 (2011)');
  assert.equal(context.albumShownYear({ year: '1970' }), '1970');
  assert.equal(context.albumShownYear({ display_edition_year: '2001' }), '', 'no second year without a first');
  assert.equal(context.albumShownYear({}), '');
});

test('cards show the second year through the same helper', () => {
  const gridSource = fs.readFileSync(
    path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'virtual-artist-grid.js'), 'utf8');
  assert.match(gridSource, /const displayYear = albumShownYear\(album\);/);
  assert.match(gridSource, /String\(album\?\.display_edition_year \|\| ''\)/, 'the card re-renders when it changes');
});

test('the header type: the chosen type, MusicBrainz, the tag, the stored type, then the plain word', () => {
  const context = loadComponents();
  vm.runInContext(fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'gallery-album-types.js'), 'utf8'), context);
  const type = (album) => context.albumDetailsReleaseType(album);
  const musicbrainz = { musicbrainz_release: { type_label: 'EP • Live' } };
  // The user saved "Single" for an album no source has a type for: the server's untagged default is "ALBUM".
  assert.equal(type({ release_type: 'ALBUM', type_key: 'single', type_chosen: true }), 'Single');
  assert.equal(type({ ...musicbrainz, release_type: 'EP', type_key: 'single', type_chosen: true }), 'Single', 'a choice beats every source');
  assert.equal(type({ ...musicbrainz, release_type: 'EP', type_key: 'live' }), 'EP • Live', 'no choice: MusicBrainz keeps its combined label');
  assert.equal(type({ release_type: 'EP', type_key: 'live' }), 'EP', 'then the tag of the file');
  assert.equal(type({ release_type: 'ALBUM', type_key: 'live' }), 'Live', 'then the stored type, before the untagged default');
  assert.equal(type({ release_type: 'ALBUM', type_key: 'studio' }), 'Album');
  assert.equal(type({ type_key: 'studio', type_chosen: true }), 'Album');
  assert.equal(type({ release_type: 'ALBUM', type_key: 'unknown' }), 'ALBUM');
  assert.equal(type({ release_type: 'Album' }), 'Album');
  assert.equal(context.galleryAlbumTypeLabel({ type_key: 'dj_mix' }), 'DJ-mix');
  assert.deepEqual(['unknown', '', undefined].map((type_key) => context.galleryAlbumTypeLabel({ type_key })), ['', '', '']);
  assert.equal(context.galleryAlbumTypeLabel(null), '');
});

test('album details show the MusicBrainz release type, else the local tag', () => {
  const context = loadComponents();
  assert.equal(context.albumDetailsReleaseType({ release_type: 'ALBUM', musicbrainz_release: { type_label: 'Live' } }), 'Live');
  assert.equal(context.albumDetailsReleaseType({ release_type: 'EP', musicbrainz_release: { type_label: null } }), 'EP');
  assert.equal(context.albumDetailsReleaseType({ release_type: 'EP' }), 'EP');
  assert.equal(context.albumDetailsReleaseType({}), 'ALBUM');
  // Without the album type helpers (a page that never loads them) a stored type changes nothing.
  assert.equal(context.albumDetailsReleaseType({ type_key: 'single', type_chosen: true }), 'ALBUM');
  const tagEditorSource = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'tag-editor-and-optimistic-updates.js'), 'utf8');
  assert.match(tagEditorSource, /releaseType:\s*albumDetailsReleaseType\(album\)/);
});

test('gallery artist headers show the romanized name in parentheses beside the name, outside it (J3)', () => {
  const context = loadComponents();
  context.romanizedArtistLabel = (name) => (name === '星門' ? '(Seimon)' : '');
  const bar = context.buildGalleryBarHtml({ contextKind: 'artist', artist: '星門', albumCount: 5 });
  assert.match(bar, /<span data-gallery-context-name>星門<\/span><span class="gallery-artist-romanized" data-gallery-context-romanized>\(Seimon\)<\/span><button class="gallery-info-button"/);
  assert.match(context.buildFamilyArtistHeaderHtml({ artist: '星門', albumCount: 5 }),
    /<h2 class="artist-name">星門 <span class="gallery-artist-romanized">\(Seimon\)<\/span><\/h2>/);
  assert.match(context.buildGalleryBarHtml({ contextKind: 'artist', artist: 'Avlen', albumCount: 16 }),
    /<span class="gallery-artist-romanized" data-gallery-context-romanized hidden><\/span>/);
  assert.doesNotMatch(context.buildFamilyArtistHeaderHtml({ artist: 'Avlen', albumCount: 16 }), /romanized/);
});

// Main's status-poll budget: neither an unchanged poll nor a changed one asks for artist names, which arrive
// with the rows that show them.
test('a changed artist status asks for no artist names', async () => {
  const context = loadComponents();
  const urls = [];
  let artists = [{ local_artist_name: 'Varnok', gallery_artist: 'Varnok', match_state: 'pending' }];
  context.state = { status: { allowed_actions: { 'catalogue.enrichment.request': true } } };
  context.fetch = async (url) => {
    urls.push(url);
    return { ok: true, headers: { get: () => '' }, json: async () => ({ artists }) };
  };
  await context.refreshGalleryArtistMusicBrainzStatus({ force: true });
  artists = [];
  await context.refreshGalleryArtistMusicBrainzStatus({ force: true });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(urls, ['/api/musicbrainz/artists/status', '/api/musicbrainz/artists/status']);
});

test('album details carry the romanized artist name as hover text on desktop and a line on phones (J3)', () => {
  const context = loadComponents();
  for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
    const html = context.buildAlbumDetailsHeaderHtml({ layout, artist: '星門', album: 'Hoshi no Uta', year: '2002', artistRomanized: 'Seimon' });
    assert.match(html, /<span title="Seimon">星門<\/span>/, layout);
    assert.equal((html.match(/class="album-details-header__romanized">\(Seimon\)</g) || []).length, 1, layout);
  }
  const copy = context.buildAlbumDetailsHeaderHtml({ variant: 'copy', title: 'Hoshi no Uta', eyebrow: '星門', eyebrowRomanized: 'Seimon' });
  assert.match(copy, /album-details-header__eyebrow">星門<\/div><div class="album-details-header__romanized">\(Seimon\)<\/div>/);
  const plain = context.buildAlbumDetailsHeaderHtml({ layout: 'classic_bar', artist: 'Avlen', album: 'Amber Cry' });
  assert.doesNotMatch(plain, /title=|album-details-header__romanized/);
  context.romanizedArtistName = (name) => (name === '星門' ? 'Seimon' : '');
  assert.equal(context.albumDetailsRomanizedArtist({ album_artist: '星門' }), 'Seimon');
  assert.equal(context.albumDetailsRomanizedArtist({ album_artist: 'Кипелов' }), '');
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-details-components.css'), 'utf8');
  assert.match(css, /\.album-details-header__romanized \{ display: none;/);
  const phone = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'mobile-layout.css'), 'utf8');
  assert.match(phone.slice(phone.indexOf('@media (max-width: 900px)')), /\.album-details-header__romanized \{ display: block;/);
  const callers = ['tag-editor-and-optimistic-updates.js', 'album-details-components.js'].map((file) => fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', file), 'utf8')).join('\n');
  assert.match(callers, /artistRomanized: albumDetailsRomanizedArtist\(album\)/);
  assert.match(callers, /eyebrowRomanized: albumDetailsRomanizedArtist\(album\)/);
});

// Regression: the page's Gallery Bar comes from the server template, which has no
// romanized slot, so "(Seimon)" never showed beside 星門 at the top of the artist's gallery.
test('the server-rendered Gallery Bar gains the romanized slot right after the name (J3)', () => {
  const context = loadComponents();
  const html = [];
  const made = { hidden: true, textContent: '' };
  const name = { insertAdjacentHTML(where, markup) { html.push([where, markup]); } };
  const bar = { querySelector(selector) {
    if (selector === '[data-gallery-context-name]') return name;
    if (selector === '[data-gallery-context-romanized]') return html.length ? made : null;
    return null;
  } };
  assert.equal(context.galleryContextRomanizedElement(bar), made);
  assert.deepEqual(html, [['afterend', '<span class="gallery-artist-romanized" data-gallery-context-romanized hidden></span>']]);
  assert.equal(context.galleryContextRomanizedElement(bar), made);
  assert.equal(html.length, 1, 'added once');
  assert.equal(context.galleryContextRomanizedElement({ querySelector: () => null }), null);
  const chrome = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'gallery-main-interactions.js'), 'utf8');
  assert.match(chrome, /const romanized = galleryContextRomanizedElement\(bar\);/);
});

test('the facts stand below the tracks in one order, Did you know last, whichever are missing', () => {
  const context = loadComponents();
  const item = (text) => ({ text });
  const all = {
    lineup: ['Lineup', [{ name: 'Ada Birk', roles: 'vocals', on: '' }]], guests: ['Guests', [{ name: 'Yusuf Arden', roles: 'cello', on: 'track 3' }]],
    credits: ['Credits', [{ label: 'Produced by', names: ['Lena Frost'] }]],
    release: ['Release', [{ label: 'Released', names: ['May 1997'] }, item('© 1997 Small Hours · SH 7')]],
    did_you_know: ['Did you know', [{ text: 'A <bell>.', provider: 'web', url: 'https://pages.example/a', name: 'pages.example' }]],
  };
  const keys = Object.keys(all);
  for (let mix = 0; mix < 2 ** keys.length; mix += 1) {
    const wanted = keys.filter((_key, index) => mix & (1 << index));
    // The order is the page's own, whatever order the answer names them in.
    const facts = Object.fromEntries([...wanted].reverse().map((key) => [key, all[key][1]]));
    for (const inline of [true, false]) {
      const html = context.buildAlbumDetailsFactsHtml({ facts }, { inline });
      assert.deepEqual([...html.matchAll(/data-album-details-fact="(\w+)"/g)].map((match) => match[1]), wanted);
      assert.doesNotMatch(html, /unknown/i);
      if (!wanted.length) assert.equal(html, '');
    }
  }
  assert.equal(context.buildAlbumDetailsFactsHtml(null), '');
  assert.equal(context.buildAlbumDetailsFactsHtml({ facts: { lineup: [] } }), '', 'an empty section is no section');
});

test('a section is pairs in two columns: a person and what they play, a line\'s name and its names one per line', () => {
  const context = loadComponents();
  const names = Array.from({ length: 11 }, (_value, index) => `Writer <${index + 1}>`);
  const html = context.buildAlbumDetailsFactsHtml({ facts: {
    lineup: [{ name: 'Ada <Birk>', roles: 'vocals, guitar', on: '' }, { name: 'Mick Gold', roles: 'uilleann pipes', on: 'track 6' }, { name: 'Kai Moss', roles: '', on: 'track 2' }],
    credits: [{ label: 'Music <by>', names }, { label: 'Produced by', names: ['Lena Frost'] }],
    release: [{ label: 'Released', names: ['1 January 2014'] }, { text: '© 2014 Harbour Music AB' }] } }, { inline: true });
  assert.match(html, /<span class="album-details-series__label album-details-facts__left album-details-facts__left--person">Ada &lt;Birk&gt;<\/span><span class="album-details-series__names album-details-facts__right"><span class="album-details-series__link">vocals, guitar<\/span><\/span>/);
  assert.match(html, />Mick Gold<\/span><span class="[^"]*album-details-facts__right"><span class="album-details-series__link">uilleann pipes \(track 6\)<\/span>/);
  assert.match(html, />Kai Moss<\/span><span class="[^"]*album-details-facts__right"><span class="album-details-series__link">track 2<\/span>/);
  assert.doesNotMatch(html, / – /, 'name and role never run together');
  assert.match(html, /<span class="album-details-series__label album-details-facts__left">Music &lt;by&gt;<\/span><span class="album-details-series__names album-details-facts__right"><span class="album-details-series__link">Writer &lt;1&gt;<\/span>/);
  assert.equal(html.match(/class="album-details-series__link">Writer /g).length, 11, 'every name is a line of its own');
  assert.match(html, />Released<\/span><span class="[^"]*album-details-facts__right"><span class="album-details-series__link">1 January 2014<\/span><\/span><span class="album-details-series__link album-details-facts__wide">© 2014 Harbour Music AB<\/span>/);
});

test('a long list shows eight, then "more"; its rest ends with "less"; both are the app\'s text link', () => {
  const context = loadComponents();
  const people = (count) => Array.from({ length: count }, (_value, index) => ({ name: `Player ${index + 1}`, roles: 'violin', on: '' }));
  assert.doesNotMatch(context.buildAlbumDetailsFactsHtml({ facts: { lineup: people(8) } }), /data-album-details-facts-toggle/);
  const html = context.buildAlbumDetailsFactsHtml({ facts: { lineup: people(11) } });
  const link = (label) => `<button[^>]*class="[^"]*\\bui-button [^"]*\\bui-text-link ui-text-link--accent album-details-facts__toggle"[^>]*data-album-details-facts-toggle="${label}"[^>]*><span class="ui-button__content">${label}</span></button>`;
  assert.match(html, new RegExp(`${link('more')}<span class="album-details-facts__rest" data-album-details-facts-rest hidden>`));
  assert.match(html, new RegExp(`${link('less')}</span></span></div>`), 'less ends the rest');
  assert.ok(html.indexOf('Player 8<') < html.indexOf('data-album-details-facts-toggle="more"') && html.indexOf('data-album-details-facts-toggle="more"') < html.indexOf('Player 9<'));
  assert.doesNotMatch(html, /<details|\d+ more|musicbrainz-info__more/);
  // The click: "more" goes and the rest shows; "less" brings both back.
  const focused = [];
  const rest = { hidden: true, querySelector: () => ({ focus: () => focused.push('less') }) };
  const more = { hidden: false, dataset: { albumDetailsFactsToggle: 'more' }, nextElementSibling: rest, focus: () => focused.push('more') };
  rest.previousElementSibling = more;
  context.toggleAlbumDetailsFactsList({ target: { closest: () => more } });
  assert.deepEqual([rest.hidden, more.hidden, focused], [false, true, ['less']]);
  context.toggleAlbumDetailsFactsList({ target: { closest: () => ({ dataset: { albumDetailsFactsToggle: 'less' }, parentElement: rest }) } });
  assert.deepEqual([rest.hidden, more.hidden, focused], [true, false, ['less', 'more']]);
  context.toggleAlbumDetailsFactsList({ target: { closest: () => null } });
});

test('Did you know is closed under the tables\' section header, escapes its text and links its page', () => {
  const context = loadComponents();
  context.URL = URL;
  const note = context.buildAlbumDetailsFactsHtml({ facts: { did_you_know: [{ text: 'A <bell>.', provider: 'web', url: 'https://pages.example/a', name: 'pages.example' }] } });
  assert.match(note, /^<details class="album-track-table__disc album-track-table__disc--collapsible" data-heading-edge="flush" data-album-details-fact="did_you_know"><summary class="album-track-table__disc-heading" aria-expanded="false"><span class="album-track-table__disc-title">Did you know<\/span><\/summary>/);
  assert.doesNotMatch(note, /musicbrainz-info__more|album-details-facts__fold/);
  assert.match(note, /A &lt;bell&gt;\./);
  assert.match(note, /href="https:\/\/pages\.example\/a"/);
});

test('facts of one page stand together where its first one stood and name the page once, after the last', () => {
  const context = loadComponents();
  context.URL = URL;
  const told = (text, page, name) => ({ text, provider: 'web', url: `https://${page}`, name });
  const html = context.buildAlbumDetailsFactsHtml({ facts: { did_you_know: [
    told('First.', 'en.wikipedia.org/wiki/A', 'Wikipedia'), told('Second.', 'pages.example/a', 'pages.example'),
    told('Third.', 'en.wikipedia.org/wiki/A', 'Wikipedia'), told('Fourth.', 'en.wikipedia.org/wiki/B', 'Wikipedia'), { text: 'Fifth.' }, { text: 'Sixth.' }] } });
  const groups = html.split('<div class="album-details-facts__told">').slice(1).map((group) => [
    [...group.matchAll(/__trivia-text">([^<]*)/g)].map((match) => match[1]), [...group.matchAll(/href="([^"]*)"/g)].map((match) => match[1])]);
  assert.deepEqual(groups, [[['First.', 'Third.'], ['https://en.wikipedia.org/wiki/A']], [['Second.'], ['https://pages.example/a']],
    [['Fourth.'], ['https://en.wikipedia.org/wiki/B']], [['Fifth.'], []], [['Sixth.'], []]]);
  assert.ok(html.indexOf('Third.') < html.indexOf('href='), 'the page is named after its last fact');
});

for (const mobile of [false, true]) {
  test(`Album Details has no way into Contribute ${mobile ? 'on a phone' : 'on a PC'}, also for a user who may contribute`, () => {
    const context = loadComponents();
    const placed = [];
    context.document = { querySelectorAll: () => [] };
    context.buildContributionButtonHtml = () => '<button data-contribute="album_key">Add to or fix in MusicBrainz</button>';
    const place = { insertAdjacentHTML: (_where, html) => placed.push(html) };
    context.syncAlbumDetailsSeries({ key: 'k', musicbrainz_series: [{ mbid: '520f6fcd-251d-46cd-83a9-0bc725d42333', name: 'Harbour Lists' }] },
      { cover: place, list: place, mobile });
    assert.equal(placed.length, 1);
    assert.match(placed[0], /Harbour Lists/);
    assert.doesNotMatch(placed[0], /data-contribute|MusicBrainz/);
  });
}

test('the Discogs label has no line of its own under the cover', () => {
  const context = loadComponents();
  const placed = [];
  context.document = { querySelectorAll: () => [] };
  context.syncAlbumDetailsSeries({ discogs_labels: [{ id: 31, name: 'Quiet Label' }], facts: { release: [{ text: 'Quiet Label' }] } },
    { cover: { insertAdjacentHTML: (_where, html) => placed.push(html) }, mobile: false });
  assert.deepEqual(placed, []);
});

for (const mobile of [false, true]) {
  test(`Album Details has no way into Contribute ${mobile ? 'on a phone' : 'on a PC'}, also for a user who may contribute`, () => {
    const context = loadComponents();
    const placed = [];
    context.document = { querySelectorAll: () => [] };
    context.buildContributionButtonHtml = () => '<button data-contribute="album_key">Add to or fix in MusicBrainz</button>';
    const place = { insertAdjacentHTML: (_where, html) => placed.push(html) };
    context.syncAlbumDetailsSeries({ key: 'k', musicbrainz_series: [{ mbid: '520f6fcd-251d-46cd-83a9-0bc725d42333', name: 'Harbour Lists' }] },
      { cover: place, list: place, mobile });
    assert.equal(placed.length, 1);
    assert.match(placed[0], /Harbour Lists/);
    assert.doesNotMatch(placed[0], /data-contribute|MusicBrainz/);
  });
}

// Regression: on a phone the Series block sat under the cover. Album details render
// before the album page is presented (is-mobile-page), so placement decided at render time saw
// a desktop modal. Placement now follows the mobile composition, which runs after presentation
// and on every breakpoint change.
test('phone album details place Series after the track table once the page is presented (4A)', () => {
  const context = loadComponents();
  const placed = [];
  const element = (name) => ({
    name, classList: { contains: (token) => token === 'is-mobile-page' && mobilePage, add() {}, remove() {} },
    dataset: {}, closest: () => body, querySelector: () => null, appendChild() {},
    insertAdjacentHTML: (where, html) => placed.push([name, where, html.match(/data-album-details-series="(\w+)"/)[1]]),
  });
  let mobilePage = false;
  const body = { querySelector: () => null };
  const overlay = element('overlay');
  const cover = element('cover');
  const list = element('list');
  context.usesMobilePageLayout = () => true;
  context.document = {
    documentElement: { getAttribute: () => 'classic_bar' },
    getElementById: (id) => ({ 'track-modal': overlay, 'track-modal-cover': cover, 'track-modal-list': list }[id] || null),
    querySelectorAll: () => [],
  };
  context.mobilePageState = { pages: [] };
  context.syncMobilePageShell = () => {};
  const album = { name: 'Open The Iron Gate', musicbrainz_series: [{ mbid: 's', name: 'Example Weekly: 10/10', kind: 'series' }] };

  context.syncMobileAlbumComposition(album);
  assert.deepEqual(placed.at(-1), ['cover', 'beforeend', 'series'], 'a desktop modal: under the cover');
  mobilePage = true;
  context.syncMobileAlbumComposition(album);
  assert.deepEqual(placed.at(-1), ['list', 'afterend', 'series'], 'the presented phone page: after the track table');
  const tagEditor = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'tag-editor-and-optimistic-updates.js'), 'utf8');
  assert.doesNotMatch(tagEditor, /syncAlbumDetailsSeries\(/, 'render time no longer decides the placement');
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

// Album Details links each credited artist on every layout, phones included.
test('Album Details names each credited artist as a link to its gallery, on desktop and in the phone identity', () => {
  const context = loadComponents();
  context.ButtonComponent = context.window.ButtonComponent || context.ButtonComponent;
  context.usesMobilePageLayout = () => true;
  const credit = [{ name: 'Harbor Lights', join: ' & ', artist: 'Harbor Lights' }, { name: 'Quay Choir', join: '', artist: null }];
  const strip = (html) => html.replace(/<span class="ui-button__content">([^<]*)<\/span>/g, '$1');
  for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
    const html = strip(context.buildAlbumDetailsHeaderHtml({ layout, artist: 'Harbor Lights & Quay Choir', artistCredit: credit, album: 'Night', year: '2001' }));
    assert.match(html, /<button[^>]*ui-text-link[^>]*data-open-artist="Harbor Lights"[^>]*>Harbor Lights<\/button> &amp; <span title="Not in your library">Quay Choir<\/span>/, layout);
  }
  const phone = strip(context.buildAlbumDetailsHeaderHtml({ variant: 'copy', title: 'Night', eyebrow: 'Harbor Lights & Quay Choir • 2001',
    artist: 'Harbor Lights & Quay Choir', artistCredit: credit }));
  assert.match(phone, /album-details-header__eyebrow"><button[^>]*data-open-artist="Harbor Lights"[^>]*>Harbor Lights<\/button> &amp; <span title="Not in your library">Quay Choir<\/span> • 2001</);
});

test('A bonus disc of another album shows one line naming the main album, as a link to it, and its disc', () => {
  const context = loadComponents();
  const album = {
    musicbrainz_release: {
      bonus_disc_of: { album_key: 'lanternfish orchard::ten floors below', title: 'Ten Floors Below <Deluxe>',
                       disc_position: 2, disc_title: 'Nine Nights After' },
    },
  };
  const link = '<button type="button" class="ui-text-link album-details-series__link" title="Open this album" data-open-album-key="lanternfish orchard::ten floors below" data-open-album-title="Ten Floors Below &lt;Deluxe&gt;">Ten Floors Below &lt;Deluxe&gt;</button>';
  const inline = context.buildAlbumDetailsBonusDiscHtml(album, { inline: true });
  assert.equal(inline, `<div class="album-details-series album-details-series--inline" data-album-details-bonus-disc><span class="album-details-series__label">Bonus disc of</span> <span class="album-details-series__names">${link}, CD 2 • Nine Nights After</span></div>`);
  const stacked = context.buildAlbumDetailsBonusDiscHtml(album, { inline: false });
  assert.equal(stacked, `<div class="album-details-series" data-album-details-bonus-disc><div class="section-split-label">Bonus disc of</div><span class="album-details-series__names">${link}, CD 2 • Nine Nights After</span></div>`);
  // No medium title: the disc number alone.
  const untitled = { musicbrainz_release: { bonus_disc_of: { album_key: 'k', title: 'Ten Floors Below', disc_position: 3 } } };
  assert.match(context.buildAlbumDetailsBonusDiscHtml(untitled, { inline: true }), /<\/button>, CD 3<\/span>/);
  assert.equal(context.buildAlbumDetailsBonusDiscHtml({ musicbrainz_release: {} }, { inline: true }), '');
  assert.equal(context.buildAlbumDetailsBonusDiscHtml({}, { inline: true }), '');
});

test('The bonus disc link opens the main album through the gallery click owner', () => {
  const source = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'gallery-main-interactions.js'), 'utf8');
  const context = loadComponents();
  const opened = [];
  context.openTrackModal = (album, options) => opened.push([album, options]);
  context.document = { querySelector: () => null, addEventListener() {} };
  vm.runInContext(source, context, { filename: 'gallery-main-interactions.js' });
  const button = { dataset: { openAlbumKey: 'lanternfish orchard::ten floors below', openAlbumTitle: 'Ten Floors Below' } };
  let prevented = false;
  const event = { preventDefault: () => { prevented = true; },
                  target: { closest: (selector) => (selector === '[data-open-album-key]' ? button : null) } };
  assert.equal(context.handleGalleryMainClick(event), true);
  assert.equal(prevented, true);
  assert.equal(opened.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(opened[0][0])), {
    album_key: 'lanternfish orchard::ten floors below', key: 'lanternfish orchard::ten floors below',
    title: 'Ten Floors Below', preview_only: true, tracks: [] });
});

test('the phone title names the edition once, dimmed in parentheses after it', () => {
  const context = loadComponents();
  const titled = (album) => context.albumTitleEdition(album);
  assert.equal(titled({ name: 'Quiet Harbour', edition: 'Deluxe Edition' }), 'Deluxe Edition', 'the edition tag');
  assert.equal(titled({ name: 'Quiet Harbour (Deluxe Edition)', display_title: 'Quiet Harbour', display_edition: 'Deluxe Edition' }),
    'Deluxe Edition', 'the edition a corrected title lost');
  assert.equal(titled({ name: 'Quiet Harbour', edition: 'Remastered', display_edition: 'Remastered, Deluxe Edition' }),
    'Remastered, Deluxe Edition', 'the corrected edition comes before the tag');
  assert.equal(titled({ name: 'Quiet Harbour (Deluxe Edition)', edition: 'deluxe edition' }), '', 'the title still names it');
  assert.equal(titled({ name: 'Alive', edition: 'Live' }), 'Live', 'a word that only ends alike is no edition');
  assert.equal(titled({ name: 'Quiet Harbour' }), '');
  const html = context.buildAlbumDetailsHeaderHtml({ variant: 'copy', title: 'Quiet Harbour', titleEdition: 'Deluxe <Edition>' });
  assert.equal(titled({ name: 'Quiet Harbour', edition: 'Deluxe Edition', edition_on_tracks: true }), '', 'the heading over its songs names it');
  assert.match(html, /<span class="album-details-header__name">Quiet Harbour<\/span> <span class="album-details-header__edition">\(Deluxe &lt;Edition&gt;\)<\/span><\/h3>/);
  assert.doesNotMatch(context.buildAlbumDetailsHeaderHtml({ variant: 'copy', title: 'Quiet Harbour' }), /__edition/);
});
