const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
const galleryCss = fs.readFileSync(
  path.join(__dirname, '../../../music_app/static/css/gallery-main.css'),
  'utf8',
);
const mobileCss = fs.readFileSync(
    path.join(__dirname, '../../../music_app/static/css/mobile-layout.css'),
    'utf8',
);
function card(overrides = {}, { mobile = false } = {}) {
  const context = vm.createContext({
    escapeHtml: (value) => String(value).replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'),
    galleryMainPlural: (count, noun) => `${count} ${noun}${count === 1 ? '' : 's'}`,
    usesMobilePageLayout: () => mobile,
  });
  vm.runInContext(fs.readFileSync(path.join(runtime, 'alert-components.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'gallery-main-components.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(runtime, 'gallery-card-component.js'), 'utf8'), context);
  return context.buildGalleryCardHtml({
    albumKey: 'artist::album', title: 'Album', artboxHtml: '<span>Cover</span>', trackCount: 8, lengthDisplay: '43:12',
    sourceCategories: ['main', 'hoard', 'new_arrivals'], ...overrides,
  });
}

test('mixed-source cards retain Main, Hoard and New Arrivals categories for independent styling', () => {
  const html = card({ hasDuplicateFiles: true });
  assert.match(html, /data-library-sources="main hoard new_arrivals"/);
  assert.match(html, /aria-label="Hoard"/);
  assert.match(html, /aria-label="New Arrivals"/);
  assert.match(html, /<svg\b/);
  const sourceOverlay = html.match(/<div class="gallery-card__source-overlay"[^>]*>([\s\S]*?)<\/div>/)?.[1] || '';
  assert.doesNotMatch(sourceOverlay, /gallery-card__source-actions/);
  assert.ok(
    html.indexOf('gallery-card__source-actions') > html.indexOf('gallery-card__source-overlay'),
    'mobile source actions must be positioned independently from the artbox overlay',
  );
});

test('phone cards and rows show the source as a glyph on the cover, never in the card text (D2 rows 38 and 39)', () => {
  const html = card();
  assert.match(html, /gallery-card__source-actions--artwork[\s\S]*?album-body gallery-card-info/);
  assert.doesNotMatch(html, /gallery-card__source-actions--details/);
  assert.doesNotMatch(galleryCss, /gallery-card__source-actions--details/);
  assert.doesNotMatch(mobileCss, /gallery-card__source-actions--details|gallery-card__source-actions--artwork \{ display: none; \}/);
  assert.doesNotMatch(mobileCss, /gallery-card__status-group > \.gallery-card__source-actions/);
  assert.match(
    mobileCss,
    /@media \(max-width: 900px\)[\s\S]*?\[data-gallery-display="covers"\][\s\S]*?gallery-card__source-actions[\s\S]*?display: none/,
  );
  // A list row's cover is its first grid column: the markers take that grid area as their box.
  assert.match(mobileCss, /\.album-card\[data-gallery-display="list"\] :is\(\.gallery-card__source-overlay, \.gallery-card__source-actions\) \{[^}]*grid-area: 1 \/ 1;/);
  // Rows 38/39: on a phone and on the web the markers are the shared SmallAlert as a glyph; no page restyles them.
  const phone = card({ hasDuplicateFiles: true }, { mobile: true });
  assert.match(phone, /class="small-alert small-alert--info small-alert--tone-hoard small-alert--badge small-alert--glyph gallery-source-action gallery-source-action--hoard"/);
  assert.match(phone, /class="small-alert small-alert--warning small-alert--badge small-alert--glyph small-alert--hover-opens small-alert--opens-to-start gallery-source-action gallery-source-action--duplicate"/);
  // The web card's warning is the same glyph. It is anchored at the cover's end, so its name opens toward the start.
  assert.match(card({ hasDuplicateFiles: true }), /small-alert--badge small-alert--glyph small-alert--hover-opens small-alert--opens-to-start gallery-source-action gallery-source-action--duplicate"/);
  assert.doesNotMatch(card({ hasDuplicateFiles: true }), /small-alert--glyph gallery-source-action gallery-source-action--hoard|small-alert--badge gallery-source-action/, 'the web source badges stay as they were');
  assert.doesNotMatch(mobileCss, /\.gallery-source-action(?: svg| span)? \{[^}]*(?:min-height|width|border|background|padding)/);
  assert.doesNotMatch(mobileCss, /padding-bottom: 44px/);
  assert.doesNotMatch(html, /gallery-card__duration-group/);
});

test('desktop cover-only cards retain source actions outside the omitted information area', () => {
  const html = card({ displayMode: 'covers' });

  assert.match(html, /gallery-card__source-actions/);
  assert.match(html, /aria-label="Hoard"/);
  assert.doesNotMatch(html, /album-body gallery-card-info/);
});

test('duplicate warning opens album details as an independent accessible artbox action', () => {
  const html = card({ hasDuplicateFiles: true });
  assert.match(html, /<button[^>]*aria-label="Duplicate files"[^>]*>/);
  const warning = html.match(/<button[^>]*aria-label="Duplicate files"[^>]*>/)?.[0];
  assert.match(warning, /data-open-tracklist="1"/);
  assert.match(warning, /data-album-key="artist::album"/);
  assert.doesNotMatch(html, /duplicate issues exist/i);
  let depth = 0;
  for (const tag of html.matchAll(/<\/?button\b[^>]*>/g)) {
    depth += tag[0].startsWith('</') ? -1 : 1;
    assert.ok(depth <= 1, 'Hover actions must not nest inside the artbox button');
  }
  assert.equal(depth, 0);
});

test('normal albums do not receive a duplicate warning or unknown source markup', () => {
  const html = card({ sourceCategories: ['main', '<script>'], hasDuplicateFiles: false });
  assert.doesNotMatch(html, /aria-label="Duplicate files"/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /data-library-sources="main"/);
});
