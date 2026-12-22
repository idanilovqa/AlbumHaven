const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');

test('loop artwork shows the shared display preview and enlarges the shared full-size URL', () => {
  const context = loadAlbumArtbox();
  context.buildAlbumDisplayCoverUrl = (album) => `${album.cover_url}&size=480`;
  context.buildAlbumLightboxCoverUrl = (album) => album.cover_url;
  const html = context.buildUtilityAlbumArtbox({ id: 'owned-loop', cover_url: '/cover?loop_id=owned-loop' }, { interactive: true });
  assert.match(html, /<img[^>]+\ssrc="\/cover\?loop_id=owned-loop&amp;size=480"/);
  assert.match(html, /data-cover-src="\/cover\?loop_id=owned-loop"/);
});

test('utility album artbox can defer its preview to the shared gallery cover loader', () => {
  const context = loadAlbumArtbox();
  context.buildAlbumDisplayCoverUrl = () => '/cover/family-preview';
  context.buildAlbumLightboxCoverUrl = () => '/cover/family-full';

  const html = context.buildUtilityAlbumArtbox(
    { cover_ref: 'family-preview' },
    { label: 'Family artwork', deferPreview: true },
  );

  assert.match(html, /data-gallery-cover-src="\/cover\/family-preview"/);
  assert.match(html, /data-production-cover-src="\/cover\/family-preview"/);
  assert.doesNotMatch(html, /<img[^>]+\ssrc=/);
});

function loadAlbumArtbox() {
  const context = {
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'),
  };
  vm.createContext(context);
  for (const name of ['offline-notice.js', 'album-artbox.js']) {
    vm.runInContext(fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', name), 'utf8'), context);
  }
  return context;
}

test('AlbumArtbox renders a crossed-circle missing state and its bottom-right action slot', () => {
  const context = loadAlbumArtbox();
  const html = context.buildAlbumArtboxHtml({
    state: 'missing',
    label: 'SMPTe missing cover',
    actionHtml: '<span class="small-alert">Album not found</span>',
  });

  assert.match(html, /class="album-artbox album-artbox--missing"/);
  assert.match(html, /data-album-artbox-state="missing"/);
  assert.match(html, /album-artbox__missing-mark/);
  assert.match(html, /album-artbox__missing-disc/);
  assert.match(html, /album-artbox__missing-groove/);
  assert.match(html, /album-artbox__missing-hub/);
  assert.match(html, /album-artbox__missing-slash/);
  assert.doesNotMatch(html, /M38 32a6 6/);
  assert.match(html, /album-artbox__action/);
  assert.match(html, /Album not found/);
});

test('AlbumArtbox renders the same crossed-disc artwork for an ordinary empty cover state', () => {
  const context = loadAlbumArtbox();
  const html = context.buildAlbumArtboxHtml({
    state: 'empty',
    label: 'Album cover unavailable for an album that is still present',
  });

  assert.match(html, /class="album-artbox album-artbox--empty"/);
  assert.match(html, /data-album-artbox-state="empty"/);
  assert.match(html, /album-artbox__missing-mark/);
  assert.match(html, /album-artbox__missing-disc/);
  assert.match(html, /album-artbox__missing-groove/);
  assert.match(html, /album-artbox__missing-hub/);
  assert.match(html, /album-artbox__missing-slash/);
  assert.doesNotMatch(html, /No cover art/);
  assert.doesNotMatch(html, /album-artbox__action/);
});

test('a compact missing AlbumArtbox draws the same crossed disc from the stylesheet in one short element', () => {
  const context = loadAlbumArtbox();
  const html = context.buildAlbumArtboxHtml({ state: 'missing', compact: true, className: 'host-slot' });
  assert.equal(html, '<span class="album-artbox-compact host-slot"></span>');
  const css = fs.readFileSync(path.join(__dirname, '../../../music_app/static/css/runtime/album-artbox-and-gallery-card.css'), 'utf8');
  assert.match(css, /\.album-artbox-compact::before \{[^}]*mask:[^}]*M22 22 74 74/);
});

test('AlbumArtbox preserves supplied cover markup for present albums', () => {
  const context = loadAlbumArtbox();
  const html = context.buildAlbumArtboxHtml({
    state: 'ready',
    label: 'Album cover for SMPTe',
    coverHtml: '<img src="/cover/smpte" alt="Album cover for SMPTe">',
  });
  assert.match(html, /album-artbox--ready/);
  assert.match(html, /<img src="\/cover\/smpte"/);
  assert.doesNotMatch(html, /album-artbox__missing-mark/);
});

test('AlbumArtbox owns an independent interactive overlay slot', () => {
  const context = loadAlbumArtbox();
  const html = context.buildAlbumArtboxHtml({
    state: 'ready',
    label: 'Album cover for SMPTe',
    coverHtml: '<img src="/cover/smpte" alt="SMPTe">',
    overlayHtml: '<button type="button" data-cover-action>Search</button>',
    actionHtml: '<span class="small-alert">Album found</span>',
  });

  assert.match(html, /<span class="album-artbox__overlay"><button[^>]*data-cover-action>Search<\/button><\/span>/);
  assert.match(html, /<span class="album-artbox__action"><span class="small-alert">Album found<\/span><\/span>/);
});

test('AlbumArtbox CSS makes every state square', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-artbox-and-gallery-card.css'),
    'utf8',
  );
  assert.match(css, /\.album-artbox\s*\{[^}]*aspect-ratio:\s*1\s*\/\s*1/s);
  // Owner 2026-11-18: a flex row (a long CUE path beside Edit Tags artwork) never squeezes an artbox.
  assert.match(css, /\.album-artbox\s*\{[^}]*flex-shrink:\s*0/s);
  const utilitiesCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'utilities.css'),
    'utf8',
  );
  const tagEditorArtwork = utilitiesCss.match(/\.tag-editor-artwork img,\s*\.tag-editor-artwork-placeholder\s*\{([^}]*)\}/)?.[1] || '';
  assert.match(tagEditorArtwork, /flex:\s*0 0 52px;/);
  assert.match(tagEditorArtwork, /aspect-ratio:\s*1\s*\/\s*1/);
});

test('album artwork stretches into every fixed display box without cropping or bars', () => {
  const componentCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-artbox-and-gallery-card.css'),
    'utf8',
  );
  const galleryCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'non-album-and-player.css'),
    'utf8',
  );
  const albumDetailsCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'track-modal-and-lightbox.css'),
    'utf8',
  );
  const mobileCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'mobile-layout.css'),
    'utf8',
  );
  const lookupCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'cover-lookup-modal.css'),
    'utf8',
  );
  const drawerCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'cover-lookup-drawer-and-related.css'),
    'utf8',
  );
  const playerCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'non-album-and-player.css'),
    'utf8',
  );
  const appearanceCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'appearance-backgrounds.css'),
    'utf8',
  );
  const utilitiesCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'utilities.css'),
    'utf8',
  );

  assert.match(componentCss, /:root\s*\{[^}]*--album-art-fit:\s*fill/s);
  assert.match(componentCss, /\.album-artbox img\s*\{[^}]*object-fit:\s*var\(--album-art-fit\)/s);
  assert.match(mobileCss, /\.mobile-page-cover\s*\{[^}]*object-fit:\s*var\(--album-art-fit\)/s);
  assert.match(lookupCss, /\.cover-lookup-manual-attachment img\s*\{[^}]*object-fit:\s*var\(--album-art-fit\)/s);
  assert.match(lookupCss, /\.cover-lookup-art-preview-image\s*\{[^}]*object-fit:\s*var\(--album-art-fit\)/s);
  assert.match(lookupCss, /\.cover-lookup-art-preview-fallback img\s*\{[^}]*object-fit:\s*var\(--album-art-fit\)/s);
  assert.match(drawerCss, /\.cover-lookup-task-cover\s*\{[^}]*object-fit:\s*var\(--album-art-fit\)/s);
  assert.match(playerCss, /\.player-cover-button\s*\{[^}]*background-size:\s*100% 100%/s);
  assert.match(playerCss, /\.compact-player-cover\s*\{[^}]*background:\s*#07110e center\/100% 100% no-repeat/s);
  assert.match(appearanceCss, /\.player-preview-cover\s*\{[^}]*background:[^;}]*center\/100% 100%/s);
  assert.match(utilitiesCss, /\.utility-detail-cover-image\s*\{[^}]*object-fit:\s*var\(--album-art-fit\)/s);
  assert.match(utilitiesCss, /\.tag-editor-artwork img,[^}]*object-fit:\s*var\(--album-art-fit\)/s);
  assert.doesNotMatch(galleryCss, /\.cover img\s*\{[^}]*object-fit:/s);
  assert.doesNotMatch(albumDetailsCss, /\.track-modal-cover(?:-button)? img\s*\{[^}]*object-fit:/s);
});

test('AlbumArtbox action rail preserves expansion room without making the artbox a hover target', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-artbox-and-gallery-card.css'),
    'utf8',
  );
  assert.match(css, /\.album-artbox__action\s*\{[^}]*width:\s*calc\(100% - 20px\)[^}]*pointer-events:\s*none/s);
  assert.match(css, /\.album-artbox__action \.small-alert\s*\{[^}]*pointer-events:\s*auto/s);
});

test('AlbumArtbox CSS owns overlay placement and reveal behavior', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-artbox-and-gallery-card.css'),
    'utf8',
  );

  assert.match(css, /\.album-artbox__overlay\s*\{[^}]*position:\s*absolute[^}]*right:\s*12px[^}]*bottom:\s*12px[^}]*opacity:\s*0[^}]*pointer-events:\s*none/s);
  assert.match(css, /\.album-artbox:hover \.album-artbox__overlay,[\s\S]*\.album-artbox:focus-within \.album-artbox__overlay\s*\{[^}]*opacity:\s*1[^}]*pointer-events:\s*auto/s);
  assert.match(css, /@media\s*\(hover:\s*none\)[\s\S]*\.album-artbox__overlay\s*\{[^}]*opacity:\s*1[^}]*pointer-events:\s*auto/s);
});

test('gallery card text and descendants do not gain separate hover colors', () => {
  const runtimeBaseCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'base-layout.css'),
    'utf8',
  );
  const legacyBaseCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'base.css'),
    'utf8',
  );
  const appearanceCss = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'appearance-backgrounds.css'),
    'utf8',
  );

  assert.doesNotMatch(runtimeBaseCss, /\.album-title-button:hover/);
  assert.doesNotMatch(legacyBaseCss, /\.album-title-button:hover/);
  assert.match(
    appearanceCss,
    /:not\(\.album-card \*\)[^{]*:hover:not\(:disabled\):not\(\[aria-disabled='true'\]\)\s*\{[^}]*background:/s,
  );
});

test('AlbumArtbox offline state draws the OfflineNotice cloud for art the server could not be reached for', () => {
  const { buildAlbumArtboxHtml, buildOfflineCloudHtml } = loadAlbumArtbox();
  const html = buildAlbumArtboxHtml({ state: 'offline', label: 'Cover art unavailable' });

  assert.match(html, /class="album-artbox album-artbox--offline" data-album-artbox-state="offline" aria-label="Cover art unavailable"/);
  assert.ok(html.includes(`<span class="album-artbox__offline-mark">${buildOfflineCloudHtml()}</span>`));
  assert.doesNotMatch(html, /album-artbox__missing-mark|Loading cover art/);
});
