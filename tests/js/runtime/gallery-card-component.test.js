const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');

function loadGalleryCard() {
  const context = {
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'),
  };
  vm.createContext(context);
  for (const filename of ['alert-components.js', 'album-artbox.js', 'gallery-main-components.js', 'gallery-card-component.js']) {
    const sourcePath = path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', filename);
    if (!fs.existsSync(sourcePath)) continue;
    vm.runInContext(
      fs.readFileSync(sourcePath, 'utf8'),
      context,
    );
  }
  return context;
}

test('GalleryCard composes AlbumArtbox and preserves the stable gallery identity', () => {
  const context = loadGalleryCard();
  const html = context.buildGalleryCardHtml({
    identity: 'transatlantic:smpte:2000',
    renderKey: 'render-1',
    albumKey: 'album-1',
    albumVersionKey: 'version-1',
    albumFallback: '{}',
    title: 'SMPTe',
    artist: 'Transatlantic',
    year: '2000',
    ratingHtml: '<div class="rating-row">rating</div>',
    trackCount: 5,
    lengthDisplay: '1h 17m',
    artboxHtml: '<div class="album-artbox">cover</div>',
  });

  assert.match(html, /data-gallery-card-key="transatlantic:smpte:2000"/);
  assert.match(html, /data-gallery-card-render-key="render-1"/);
  assert.match(html, /class="album-card__artbox-trigger album-open-trigger cover"/);
  assert.match(html, /class="album-artbox"/);
  assert.match(html, /SMPTe/);
  assert.match(html, /Transatlantic/);
  assert.match(html, /5 tracks/);
});

test('GalleryCardInfo keeps artist and year together with ten-point rating, track count, and duration', () => {
  const context = loadGalleryCard();
  assert.equal(typeof context.buildGalleryCardInfoHtml, 'function', 'GalleryCardInfo must own the approved metadata contract');
  assert.equal(typeof context.buildGalleryRatingHtml, 'function', 'Rating must expose the approved ten-point renderer');

  const ratingHtml = context.buildGalleryRatingHtml({ value: 8, maximum: 10, label: 'Rated 8 out of 10' });
  assert.equal((ratingHtml.match(/<span class="star(?: filled)?">/g) || []).length, 10);
  assert.match(ratingHtml, /aria-label="Rated 8 out of 10"/);

  const infoHtml = context.buildGalleryCardInfoHtml({
    title: 'SMPTe', artist: 'Transatlantic', year: '2000', ratingHtml, trackCount: 5, lengthDisplay: '1h 17m',
  });
  assert.match(infoHtml, /SMPTe/);
  assert.match(infoHtml, /class="album-subtitle gallery-card__metadata"><span class="gallery-card__artist" data-hover-label><span data-gallery-metadata-text>Transatlantic<\/span><\/span><span class="gallery-card__year">· 2000<\/span><\/div>/);
  assert.doesNotMatch(infoHtml, /class="album-year"/);
  assert.match(infoHtml, /5 tracks/);
  assert.match(infoHtml, /1h 17m/);
  assert.equal((infoHtml.match(/<span class="star(?: filled)?">/g) || []).length, 10);
});

test('an interactive rating is one keyboard stop that names its value', () => {
  const context = loadGalleryCard();
  const html = context.buildGalleryRatingHtml({
    value: 2,
    maximum: 5,
    label: 'Song rating',
    interactive: true,
    dataAttributes: { 'rating-track': 'C:/Music/a&b.flac' },
  });

  assert.match(html, /^<div class="rating-row is-interactive" [^>]*data-rating-track="C:\/Music\/a&amp;b\.flac"/);
  assert.match(html, /class="stars" role="slider" tabindex="0" aria-label="Song rating" aria-valuemin="0" aria-valuemax="5" aria-valuenow="2" aria-valuetext="2 out of 5"/);
  assert.equal((html.match(/data-rating-choice="/g) || []).length, 5);
  assert.equal((html.match(/class="star filled"/g) || []).length, 2);
  assert.equal((html.match(/<button/g) || []).length, 1, 'only the button that opens the large stars');
});

test('a rating the viewer cannot change stays a labelled picture', () => {
  const html = loadGalleryCard().buildGalleryRatingHtml({ value: 8, maximum: 10, label: 'Album rating 8/10' });

  assert.match(html, /class="stars" role="img" aria-label="Album rating 8\/10"/);
  assert.doesNotMatch(html, /data-rating-choice|<button|tabindex/);
});

test('GalleryCardInfo keeps release year outside the artist motion text', () => {
  const context = loadGalleryCard();
  for (const artist of ['Transatlantic', 'A very long collaborative artist credit with several performers']) {
    const html = context.buildGalleryCardInfoHtml({ title: 'SMPTe', artist, year: '2000' });
    const motionTexts = Array.from(html.matchAll(/<span data-gallery-metadata-text>(.*?)<\/span>/g), match => match[1]);
    assert.deepEqual(motionTexts, [artist], 'Only artist text may participate in subtitle motion');
    assert.match(html, /2000/, 'The stationary release year remains in the card');
  }
});

test('GalleryCardInfo never animates a year-only subtitle', () => {
  const html = loadGalleryCard().buildGalleryCardInfoHtml({ title: 'SMPTe', year: '2000' });
  assert.match(html, /2000/);
  assert.doesNotMatch(html, /data-gallery-metadata-text/);
});

test('GalleryCard keeps a complete accessible name while clamping long card titles', () => {
  const context = loadGalleryCard();
  const title = 'And the Glass Handed Kites: A Very Long Album Title';
  const html = context.buildGalleryCardInfoHtml({
    title,
    openAttributes: 'data-open-tracklist="1" data-album-key="mew"',
  });
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app/static/css/runtime/non-album-and-player.css'),
    'utf8',
  );

  assert.match(html, new RegExp(`aria-label="${title}"`));
  assert.match(
    css,
    /\.album-card\[data-gallery-display="cards"\] \.album-title-button\s*\{[^}]*-webkit-line-clamp:\s*2;/s,
  );
});

test('GalleryCardInfo omits the separator when either metadata value is missing', () => {
  const context = loadGalleryCard();
  for (const config of [{ artist: 'Transatlantic' }, { year: '2000' }, {}]) {
    assert.doesNotMatch(context.buildGalleryCardInfoHtml(config), / · /);
  }
});

test('No info GalleryCard renders cover plus a title revealed by hover or keyboard focus only', () => {
  const context = loadGalleryCard();
  const html = context.buildGalleryCardHtml({
    identity: 'broadcast:tender-buttons:2005',
    albumKey: 'album-2',
    albumVersionKey: 'version-2',
    title: 'Tender Buttons',
    artist: 'Broadcast',
    year: '2005',
    ratingValue: 9,
    trackCount: 14,
    lengthDisplay: '40m',
    artboxHtml: '<div class="album-artbox">cover</div>',
    displayMode: 'covers',
  });
  assert.match(html, /data-gallery-display="covers"/);
  assert.match(html, /class="[^"]*gallery-card__focus-title[^"]*"/);
  assert.match(html, />Tender Buttons</);
  assert.doesNotMatch(html, /Broadcast/);
  assert.match(html, /class="gallery-card__hover-year"[^>]*>2005<\/span>/);
  assert.doesNotMatch(html, /14 tracks/);
  assert.doesNotMatch(html, />40m</);
});

test('the live virtual gallery delegates complete card markup to GalleryCard', () => {
  const source = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'virtual-artist-grid.js'),
    'utf8',
  );
  assert.match(source, /buildGalleryCardHtml\(/);
  assert.match(source, /buildAlbumArtboxHtml\(/);
  assert.match(source, /buildSmallAlertHtml\(/);
  assert.match(source, /Files missing/);
  assert.doesNotMatch(source, /Album deleted/);
});

test('hover year omits unknown values and safely renders supplied release years', () => {
  const context = loadGalleryCard();
  for (const year of [undefined, null, '', '   ']) {
    assert.doesNotMatch(context.buildGalleryCardHtml({ year, displayMode: 'covers' }), /gallery-card__hover-year/);
  }
  for (const displayMode of ['covers']) {
    const html = context.buildGalleryCardHtml({ year: '2005', displayMode });
    assert.match(html, /class="gallery-card__hover-year"[^>]*>2005<\/span>/);
    assert.match(html, /data-gallery-release-year="2005"/);
    assert.doesNotMatch(html, /gallery-card__year-frame/);
  }
  assert.doesNotMatch(context.buildGalleryCardHtml({ year: '<img src=x>', displayMode: 'covers' }), /<img src=x>/);
  const cards = context.buildGalleryCardHtml({ year: '2005', displayMode: 'cards' });
  assert.doesNotMatch(cards, /gallery-card__hover-year|gallery-card__year-frame|data-gallery-release-year/);
  assert.match(cards, /<span class="gallery-card__year">2005<\/span><\/div>/);
});

// U17: the genres sit on the tracks line, between the track count and the length, so a card keeps its height.
// A card shows one pill, no "…": the first genre and the number of the others, a button that opens all of them
// except on a phone.
test('GalleryCardInfo shows the album\'s first genre and the number of the others on its tracks line (A2)', () => {
  const context = loadGalleryCard();
  const genres = ['folk', 'chamber pop', 'shoegaze', 'ambient', 'post-rock', 'drone', 'idm', 'leftfield', 'house', 'krautrock'];
  const html = context.buildGalleryCardInfoHtml({ title: 'Saltwater Lanterns', artist: 'Avlen', year: '2011', trackCount: 11, genres });
  assert.match(html,
    /<div class="album-meta-row"><div class="album-subtitle gallery-card__metadata"><span class="gallery-card__artist" data-hover-label><span data-gallery-metadata-text>Avlen<\/span><\/span><span class="gallery-card__year">· 2011<\/span><\/div><\/div>/,
    'artist and year keep their line');
  const line = html.slice(html.indexOf('<div class="gallery-card__genre">'));
  assert.match(html, /<div class="chip-row chip-row--genres"><span class="track-count">11 tracks<\/span><div class="gallery-card__genre">/, 'after the track count');
  // The layout for genres goes by a class: a ":has()" rule restyles every card whenever the page changes.
  assert.match(html, /<div class="album-body gallery-card-info gallery-card-info--genres">/);
  assert.doesNotMatch(context.buildGalleryCardInfoHtml({ title: 'X', artist: 'Y', genres: [] }), /--genres/);
  assert.match(line, /^<div class="gallery-card__genre"><div class="ui-metadata-pill-list" data-metadata-pill-list data-metadata-pill-tone="gold" data-metadata-pill-fit="count"[^>]*>/);
  const pill = (inner) => `<span class="ui-metadata-pill ui-metadata-pill--compact ui-metadata-pill--gold ui-metadata-pill--genre">${inner}</span>`;
  const counted = (name, rest) => pill(`<span class="ui-metadata-pill__name">${name}</span> <span class="ui-metadata-pill__count">+${rest}</span>`);
  const opener = (name, rest) => `<button type="button" data-metadata-pill-counted aria-expanded="false" aria-label="${name} +${rest}, show all ${rest + 1} genres" ${
    counted(name, rest).slice('<span '.length, -'</span>'.length)}</button>`;
  const pillsOf = (values) => context.buildGalleryCardInfoHtml({ title: 'X', artist: 'Y', genres: values })
    .match(/data-metadata-pill-fit="count"[^>]*>(.*?)<\/div>/)[1];
  assert.equal(pillsOf(genres), opener('folk', 9), 'the first genre and the nine others, in one label that opens them all');
  assert.equal(pillsOf(['art pop', ' ', 'idm']), opener('art pop', 1), 'a blank name is not counted');
  assert.equal(pillsOf(['art pop']), pill('art pop'), 'one genre has no number and opens nothing');
  context.usesMobilePageLayout = () => true;
  const phone = context.buildGalleryCardInfoHtml({ title: 'X', artist: 'Y', genres });
  assert.ok(phone.includes(counted('folk', 9)), 'a phone card\'s label is text: a tap opens the album');
  assert.doesNotMatch(phone, /data-metadata-pill-counted|data-metadata-pill-reveal/);
  delete context.usesMobilePageLayout;
  assert.match(line, /<\/button><\/div><\/div><span class="album-length"><\/span><\/div><\/div>$/);
  for (const card of [html, context.buildGalleryCardInfoHtml({ title: 'X', artist: 'Y', genres: ['art pop'] })]) {
    assert.doesNotMatch(card, /data-metadata-pill-more|…/, 'no "…"');
  }
  assert.match(context.buildGalleryCardInfoHtml({ title: 'X', artist: 'Y', genres: ['<b>'] }), /ui-metadata-pill--genre">&lt;b&gt;</);
  assert.match(context.buildGalleryCardInfoHtml({ title: 'X', artist: 'Y', genres: ['<b>', 'idm'] }), /pill__name">&lt;b&gt;</);
});

test('a pill list writes its genres in lower case, however they are spelled, in its labels and its stored names', () => {
  const context = loadGalleryCard();
  const names = JSON.stringify(['progressive rock', 'idm']).replaceAll('"', '&quot;');
  for (const options of [{ countRest: true, reveal: true }, { countRest: true }, { size: 'label' }, {}]) {
    const html = context.buildMetadataPillListHtml([' Progressive Rock', 'IDM'], options);
    assert.doesNotMatch(html, /Progressive|Rock|IDM/, JSON.stringify(options));
    assert.ok(html.includes(`data-metadata-pill-values="${names}"`), JSON.stringify(options));
    assert.match(html, />progressive rock</);
  }
});

// Album Details asks for its header labels' size: every pill of the list and its "…" carry it, and nothing compact.
test('a pill list of the label size draws its pills and its "…" in that size, a card\'s stay compact', () => {
  const context = loadGalleryCard();
  const genres = ['folk', 'chamber pop', 'shoegaze', 'ambient', 'post-rock'];
  const labels = context.buildMetadataPillListHtml(genres, { size: 'label' });
  assert.match(labels, /data-metadata-pill-size="label"/);
  assert.equal((labels.match(/ui-metadata-pill--label /g) || []).length, 6, 'every pill, and "…" until the fit');
  assert.doesNotMatch(labels, /ui-metadata-pill--compact/);
  assert.match(labels, /<button type="button" class="ui-metadata-pill ui-metadata-pill--label ui-metadata-pill--gold ui-metadata-pill--more" data-metadata-pill-more aria-expanded="false" aria-label="Show all 5 genres">…<\/button>/);
  const compact = context.buildMetadataPillListHtml(genres);
  assert.match(compact, /data-metadata-pill-size="compact"/);
  assert.doesNotMatch(compact, /ui-metadata-pill--label/);
  assert.doesNotMatch(context.buildMetadataPillListHtml(genres, { countRest: true, size: 'label' }), /ui-metadata-pill--label/, 'a card line is compact');
  assert.doesNotMatch(context.buildMetadataPillListHtml(genres, { size: 'huge' }), /ui-metadata-pill--huge/, 'only a known size');
});

// Sizes as measured once per name and number: a name is its letters' 10 px each, a number 20 px more, 3 px between pills.
test('a genre line holds the largest run of whole names whose last one carries the number of the rest', () => {
  const context = loadGalleryCard();
  const values = ['folk', 'idm', 'house', 'pop'];
  context.values = values;
  const shown = (width, lines = 1, shortens = true) => vm.runInContext(`
    galleryGenrePillSizes = { font: 'x', height: 17, gap: 3, names: new Map([...values, 'a'.repeat(30)].map((name) => [name, name.length * 10])),
      counts: new Map([1, 2, 3].map((rest) => [rest, 20])) };
    countGalleryGenrePills(values, ${width}, ${lines}, ${shortens})`, context);
  assert.equal(shown(160), 4, '40 + 3 + 30 + 3 + 50 + 3 + 30 = 159');
  assert.equal(shown(158), 3, 'the fourth is 1 px too wide: folk, idm, house +1');
  assert.equal(shown(145), 2, 'house has no room for its number: folk, idm +2');
  assert.equal(shown(61), 1, 'folk +3');
  assert.equal(shown(59), 0, 'the name without its number is no whole pill');
  assert.equal(shown(94, 2), 4, 'folk, idm; house, pop');
  context.values = ['a'.repeat(30), 'idm'];
  assert.equal(shown(100), 1, 'wider than the line: shortened, with its number');
  assert.equal(shown(100, 1, false), 0, 'a phone line shortens no name');
});

// A header list as drawn: pills as wide as given, 5 px between them, "…" 20 px. A list is as wide as its pills, up to
// the room its line gives it.
function drawnPillList(context, widths, room, counted = (items) => items) {
  const node = (width, more) => ({
    hidden: false,
    getBoundingClientRect() { return { width: this.hidden ? 0 : width }; },
    addEventListener: () => {},
    setAttribute: () => {},
    matches: () => more,
  });
  const children = [...widths.map((width) => node(width, false)), node(20, true)];
  const header = { clientWidth: room, querySelector: () => null };
  const list = {
    dataset: { metadataPillValues: JSON.stringify(widths.map((_width, index) => `genre ${index}`)) },
    children: counted(children),
    header,
    closest: (selector) => (selector === '.album-details-header' ? header : null),
    addEventListener: () => {},
    getClientRects: () => [{}],
    getBoundingClientRect: () => {
      const drawn = children.filter((child) => !child.hidden).map((child) => child.getBoundingClientRect().width);
      return { width: Math.min(header.clientWidth, drawn.reduce((sum, width) => sum + width + 5, -5)) };
    },
    shown: () => children.slice(0, -1).filter((child) => !child.hidden).length,
    more: () => !children.at(-1).hidden,
  };
  context.getComputedStyle = () => ({ columnGap: '5px' });
  return list;
}

test('a header line shows every genre it holds, however many, and "…" only where one is left out', () => {
  const fit = (widths, room) => {
    const context = loadGalleryCard();
    const list = drawnPillList(context, widths, room);
    context.fitMetadataPillLists({ querySelectorAll: (selector) => (selector.includes('gallery-card') ? [] : [list]) });
    return [list.shown(), list.more()];
  };
  const six = Array(6).fill(50);
  assert.deepEqual(fit(six, 1000), [6, false], 'six in a wide line');
  assert.deepEqual(fit(six, 325), [6, false], 'exactly wide enough without the "…"');
  assert.deepEqual(fit(six, 324), [5, true], 'five and "…" are 295');
  assert.deepEqual(fit(six, 294), [4, true], 'the "…" counts with its own 20 px');
  assert.deepEqual(fit([200], 100), [1, true], 'a lone name wider than its line ends in "…"');
  assert.deepEqual(fit(six, 40), [0, true]);
});

test('bounded interaction: a header whose width changes fits its own genre list again, whatever else the page holds', async () => {
  const { createInteractionCounter, countedCollection, measureScalePair } = require('../helpers/bounded-interaction-counter');
  await measureScalePair({
    id: 'js:runtime/gallery-main-components.js#watchMetadataPillLine',
    small: 10,
    large: 1000,
    run: async (otherLists) => {
      const counter = createInteractionCounter();
      const context = loadGalleryCard();
      const observers = [];
      context.ResizeObserver = class {
        constructor(callback) { counter.count('observers'); this.callback = callback; this.targets = []; observers.push(this); }

        observe(target) { this.targets.push(target); }
      };
      // The gallery's card lists behind Album Details: reading any of them is counted.
      const cards = countedCollection(Array.from({ length: otherLists }, () => ({})), counter);
      context.document = { querySelectorAll: () => cards };
      const list = drawnPillList(context, Array(6).fill(50), 1000, (items) => countedCollection(items, counter));
      context.fitMetadataPillLists({ querySelectorAll: (selector) => (selector.includes('gallery-card') ? [] : [list]) });
      const resize = (width) => { list.header.clientWidth = width; observers[0].callback([{ target: list.header }]); };
      assert.deepEqual([observers.length, list.shown(), list.more()], [1, 6, false]);
      const same = await counter.measure(() => resize(1000));
      assert.equal(same.itemsVisited, 0, 'the width it was fitted for: nothing is read');
      const measured = await counter.measure(() => resize(200));
      assert.deepEqual([list.shown(), list.more()], [3, true]);
      resize(1000);
      assert.deepEqual([list.shown(), list.more()], [6, false], 'widening brings them back');
      // An open rest stays until it closes.
      list.dataset.metadataPillOpen = 'pinned';
      resize(200);
      assert.equal(list.shown(), 6);
      list.querySelector = () => ({ remove() {} });
      context.closeMetadataPillPopover(list);
      assert.equal(list.shown(), 3);
      return measured;
    },
    budgets: { itemsVisited: 14, observers: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('album cards pass the payload genres and re-render when they change', () => {
  const source = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'virtual-artist-grid.js'), 'utf8');
  assert.match(source, /genres: album\?\.musicbrainz_genres,/);
  assert.match(source, /Array\.isArray\(album\?\.musicbrainz_genres\) \? album\.musicbrainz_genres : \[\],/);
  assert.doesNotMatch(source, /musicbrainz_genre\b/);
  assert.match(source, /fitMetadataPillLists\(rootEl\)/, 'a rendered window fits its new pill lists');
});

test('1D-3 and U1: a card of an original-script artist shows its Latin name in parentheses on phones and desktop alike', () => {
  const context = loadGalleryCard();
  const html = context.buildGalleryCardInfoHtml({ title: 'Hoshi no Uta', artist: '星門', year: '2002', trackCount: 12, artistRomanized: 'Seimon <b>' });
  // U1: no native tooltip; a cut-off artist shows the app's HoverLabel.
  assert.match(html, /<div class="album-subtitle gallery-card__metadata"><span class="gallery-card__artist" data-hover-label><span data-gallery-metadata-text>星門<span class="gallery-artist-romanized gallery-card__romanized"> \(Seimon &lt;b&gt;\)<\/span><\/span><\/span><span class="gallery-card__year">· 2002<\/span><\/div>/);
  // Rows keep their height: no second line under artist and year any more.
  assert.equal((html.match(/class="album-subtitle/g) || []).length, 1);
  const noYear = context.buildGalleryCardInfoHtml({ title: 'X', artist: '星門', trackCount: 1, artistRomanized: 'Seimon' });
  assert.match(noYear, /<span data-gallery-metadata-text>星門<span class="gallery-artist-romanized gallery-card__romanized"> \(Seimon\)<\/span><\/span><\/span><\/div>/);
  const plain = context.buildGalleryCardInfoHtml({ title: 'Amber Cry', artist: 'Avlen', year: '1993', trackCount: 10 });
  assert.doesNotMatch(plain, / title=|gallery-card__romanized/);
  assert.match(plain, /<span data-gallery-metadata-text>Avlen<\/span><\/span><span class="gallery-card__year">· 1993<\/span>/);
  assert.match(context.buildGalleryCardInfoHtml({ title: 'X', artist: 'A <b>', year: '1' }), /<span data-gallery-metadata-text>A &lt;b&gt;<\/span><\/span><span class="gallery-card__year">· 1<\/span>/);
  const css = (file) => fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', file), 'utf8');
  assert.doesNotMatch(css('gallery-main.css') + css('mobile-layout.css'), /\.gallery-card__romanized \{ display: (?:none|block)/, 'shown inline everywhere, never its own line');
});

test('1D-3: a phone album row shows the album title\'s Latin form under the title, rows no taller', () => {
  const context = loadGalleryCard();
  const html = context.buildGalleryCardInfoHtml({ title: '時速5キロメートル', titleLatin: 'Jisoku <5>', titleLatinLanguage: 'jpn', artist: '星門', year: '2007', trackCount: 11, artistRomanized: 'Seimon' });
  // Its language (D2 row 21) lets Settings "Exclude languages" hide it at once.
  assert.match(html, /<div class="album-meta-row"><div class="album-subtitle gallery-card__title-latin" data-latin-language="jpn"><span class="gallery-artist-romanized">\(Jisoku &lt;5&gt;\)<\/span><\/div><div class="album-subtitle gallery-card__metadata"><span class="gallery-card__artist" data-hover-label>/,
    'first in the meta row, right under the title, dimmed in parentheses');
  for (const titleLatin of [undefined, null, '', '  ']) {
    assert.doesNotMatch(context.buildGalleryCardInfoHtml({ title: 'Hoshi no Uta', titleLatin, artist: '星門', year: '2002' }), /gallery-card__title-latin|gallery-card-info--latin/);
  }
  assert.match(html, /<div class="album-body gallery-card-info gallery-card-info--latin">/);
  const css = (file) => fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', file), 'utf8');
  assert.match(css('gallery-main.css'), /\.gallery-card-info \.gallery-card__title-latin \{ display: none; \}/, 'desktop puts it in the title instead');
  const phone = css('mobile-layout.css');
  const phoneBlock = phone.slice(phone.indexOf('@media (max-width: 900px)'));
  assert.match(phoneBlock, /\.album-card\[data-gallery-display="list"\] \.gallery-card__title-latin \{ display: block; grid-column: 1 \/ -1; font-size: 11px; line-height: 1\.25; margin: 0 0 1px; \}/);
  assert.match(phoneBlock, /\.album-card:not\(\[data-gallery-display="list"\]\) \.gallery-card__title-latin \{ display: none; \}/, 'list rows only');
  // The row keeps its height: only rows with the line tighten their gaps.
  assert.match(phoneBlock, /\.gallery-card-info\.gallery-card-info--latin \{ row-gap: 2px; padding-block: 4px; \}/);
  assert.match(phoneBlock, /\.gallery-card-info\.gallery-card-info--latin \.album-title \{ margin: 0 0 1px; \}/);
  assert.match(phoneBlock, /\.gallery-card-info\.gallery-card-info--latin \.chip-row \{ margin-top: 2px; \}/);
  assert.match(phone, /\.album-card\[data-gallery-display="list"\] \{[^}]*min-height: 88px;/, 'the row height itself is unchanged');
});

test('U1: a desktop card title carries its Latin form in dimmed parentheses; a cut-off title shows the HoverLabel', () => {
  const context = loadGalleryCard();
  const html = context.buildGalleryCardInfoHtml({ title: '星の庭', titleLatin: 'Hoshi <no> niwa', titleLatinLanguage: 'jpn', artist: '月影', trackCount: 9,
    openAttributes: 'data-open-tracklist="1"' });
  assert.match(html, /<button class="album-open-trigger album-title-button" type="button" tabindex="-1" aria-label="星の庭" data-hover-label data-open-tracklist="1"><span data-gallery-metadata-text>星の庭<span class="gallery-artist-romanized gallery-card__title-latin-inline" data-latin-language="jpn"> \(Hoshi &lt;no&gt; niwa\)<\/span><\/span><\/button>/);
  assert.doesNotMatch(context.buildGalleryCardInfoHtml({ title: 'Kiss', artist: 'N', openAttributes: '' }), /gallery-card__title-latin-inline/);
  const css = (file) => fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', file), 'utf8');
  // Settings "Exclude languages" (D2 row 21) hides it like the phone line; a phone shows its own line instead.
  assert.match(css('gallery-main.css'), /:root\[data-excluded-latin-languages~="jpn"\] \.gallery-card-info :is\(\.gallery-card__title-latin, \.gallery-card__title-latin-inline\)\[data-latin-language="jpn"\]/);
  const phone = css('mobile-layout.css');
  assert.match(phone.slice(phone.indexOf('@media (max-width: 900px)')), /\.album-card \.gallery-card__title-latin-inline \{ display: none; \}/);
});

test('album cards pass the stored Latin title and re-render when it changes (0256)', () => {
  const source = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'virtual-artist-grid.js'), 'utf8');
  assert.match(source, /titleLatin: galleryLatinFormShown\(album\?\.title_latin_language\) \? album\?\.title_latin : '',/);
  assert.match(source, /String\(album\?\.title_latin \|\| ''\),/);
});

test('album cards pass the romanized form of the artist name they show and re-render when it arrives (J3)', () => {
  const source = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'virtual-artist-grid.js'), 'utf8');
  assert.match(source, /artistRomanized: galleryRomanizedArtistName\(album\.display_artist \|\| album\.album_artist\)/);
  assert.match(source, /galleryRomanizedArtistName\(album\?\.display_artist \|\| album\?\.album_artist\),/);
});

test('a card without a genre shows no genre pill and no placeholder text', () => {
  const context = loadGalleryCard();
  for (const genres of [undefined, null, [], ['', '  '], '']) {
    const html = context.buildGalleryCardInfoHtml({ title: 'X', artist: 'Y', year: '2000', trackCount: 1, genres });
    assert.doesNotMatch(html, /ui-metadata-pill|gallery-card__genre|unavailable/i);
  }
});

test('GalleryCard never highlights album or artist names (owner 2026-11-21: track names only)', () => {
  const context = loadGalleryCard();
  vm.runInContext(fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'markup-format-helpers.js'), 'utf8'), context);
  for (const displayMode of ['cards', 'covers']) {
    const html = context.buildGalleryCardHtml({
      title: 'Pinta Tu Aldea',
      artist: 'Alas',
      year: '1983',
      titleHighlightRanges: [[9, 14]],
      artistHighlightRanges: [[0, 4]],
      trackCount: 6,
      artboxHtml: '',
      displayMode,
    });
    assert.match(html, /Pinta Tu Aldea/);
    assert.doesNotMatch(html, /<mark/);
  }
});

// Mobile gallery cards observe each metadata row and its text. One resized row
// must refresh that row only, whatever the number of registered rows.
function loadMetadataMotion(rowCount) {
  const { createInteractionCounter } = require('../helpers/bounded-interaction-counter');
  const { createCountedDom } = require('../helpers/counted-dom');
  const counter = createInteractionCounter();
  const { CountedElement } = createCountedDom(counter);
  const frames = [];
  let observer = null;
  const texts = Array.from({ length: rowCount }, (_, index) => {
    const row = new CountedElement('div');
    const text = new CountedElement('span', { scrollWidth: index % 2 ? 260 : 80 });
    Object.defineProperty(row, 'clientWidth', { get() { counter.count('itemsVisited'); return 120; } });
    row.appendChild(text);
    return text;
  });
  const root = { querySelectorAll() { counter.count('domQueries'); return texts; } };
  const context = {
    usesMobilePageLayout: () => true,
    window: { matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) },
    document: {},
    requestAnimationFrame(callback) { counter.count('animationFrames'); frames.push(callback); return frames.length; },
    cancelAnimationFrame() {},
    ResizeObserver: class {
      constructor(callback) { counter.count('observers'); observer = { callback, observed: new Set() }; }
      observe(target) { observer.observed.add(target); }
      unobserve(target) { observer.observed.delete(target); }
      disconnect() { observer.observed.clear(); }
    },
  };
  vm.createContext(context);
  for (const filename of ['running-line.js', 'compact-player-helpers.js', 'gallery-card-component.js']) {
    const sourcePath = path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', filename);
    vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  }
  const flushFrames = () => { while (frames.length) frames.shift()(); };
  const resize = (...targets) => {
    observer.callback(targets.map(target => ({ target })));
    flushFrames();
  };
  context.syncGalleryCardMetadataMotion(root);
  flushFrames();
  return { CountedElement, context, counter, flushFrames, resize, root, texts, observed: () => observer.observed };
}

async function oneResizedMetadataRow(rowCount) {
  const { counter, resize, texts } = loadMetadataMotion(rowCount);
  const resizedText = texts[rowCount - 1];
  const row = resizedText.parentElement;
  resizedText.scrollWidth = 400;
  const counts = await counter.measure(() => resize(resizedText));
  assert.equal(row.classList.contains('is-card-text-overflowing'), true, 'the resized row starts its pan');
  assert.equal(row.style.getPropertyValue('--running-line-distance'), '280px');
  return counts;
}

test('BI gallery card metadata motion refreshes only the resized row at production scale', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const { small, large } = await measureScalePair({
    id: 'js:runtime/gallery-card-component.js#syncGalleryCardMetadataMotion',
    small: 12,
    large: 1200,
    run: oneResizedMetadataRow,
    budgets: { itemsVisited: 1, domMutations: 3, domQueries: 0, animationFrames: 1, observers: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small, 'a resize observation costs the same at every registered row count');
});

test('gallery card metadata motion re-renders, prunes, and replaces rows without a full refresh', () => {
  const { CountedElement, context, counter, flushFrames, resize, root, texts, observed } = loadMetadataMotion(6);
  const before = counter.snapshot().itemsVisited;
  context.syncGalleryCardMetadataMotion(root);
  flushFrames();
  assert.equal(counter.snapshot().itemsVisited, before, 'a re-render that keeps every row refreshes none');

  const removed = texts[2];
  const row = removed.parentElement;
  row.isConnected = false;
  resize(row);
  assert.equal(observed().has(removed), false, 'a removed row stops being observed');
  assert.equal(counter.snapshot().itemsVisited, before, 'a removed row is pruned without a measurement');

  const replacement = new CountedElement('span', { scrollWidth: 500 });
  row.isConnected = true;
  row.replaceChildren(replacement);
  texts[2] = replacement;
  context.syncGalleryCardMetadataMotion(root);
  flushFrames();
  assert.equal(counter.snapshot().itemsVisited, before + 1, 'only the newly registered row is measured');
  assert.equal(row.classList.contains('is-card-text-overflowing'), true);
});

// Owner 2026-12-07: the card a surface acts on (its context menu, Album Details or Edit Tags opened
// from it) keeps its hover frame until that surface closes, by album key, across re-renders.
test('a surface acting on an album card frames that card by key until it closes', () => {
  const context = loadGalleryCard();
  const card = (key) => {
    const attributes = new Map([['data-gallery-card-key', key]]);
    return {
      getAttribute: (name) => attributes.get(name) ?? null,
      setAttribute: (name, value) => attributes.set(name, value),
      removeAttribute: (name) => attributes.delete(name),
      hasAttribute: (name) => attributes.has(name),
    };
  };
  const cards = [card('first'), card('second'), card('third "quoted"')];
  const selectors = [];
  context.document = {
    querySelectorAll(selector) {
      selectors.push(selector);
      if (selector === '.album-card[data-album-surface-open]') return cards.filter((node) => node.hasAttribute('data-album-surface-open'));
      const match = /^\.album-card\[data-gallery-card-key="((?:[^"\\]|\\.)*)"\]$/.exec(selector);
      assert.ok(match, `looks one key up, not the grid: ${selector}`);
      const key = match[1].replace(/\\(.)/g, '$1');
      return cards.filter((node) => node.getAttribute('data-gallery-card-key') === key);
    },
  };
  const framed = () => cards.filter((node) => node.hasAttribute('data-album-surface-open')).map((node) => node.getAttribute('data-gallery-card-key'));

  context.setAlbumCardSurface('album-details', 'first');
  assert.deepEqual(framed(), ['first']);
  // A later surface moves the frame; closing it gives the frame back to the surface still open.
  context.setAlbumCardSurface('tag-editor', 'third "quoted"');
  assert.deepEqual(framed(), ['third "quoted"']);
  context.setAlbumCardSurface('tag-editor');
  assert.deepEqual(framed(), ['first']);
  // Re-marking the same card does no lookup; closing the last surface removes the frame.
  selectors.length = 0;
  context.setAlbumCardSurface('album-details', 'first');
  context.setAlbumCardSurface('context-menu');
  assert.deepEqual(selectors, []);
  context.setAlbumCardSurface('album-details');
  assert.deepEqual(framed(), []);

  // A card rendered while its surface is open (a save or live update re-renders the gallery) is framed.
  context.setAlbumCardSurface('album-details', 'second');
  assert.match(context.buildGalleryCardHtml({ identity: 'second' }), /<section class="album-card"[^>]* data-album-surface-open[\s>]/);
  assert.doesNotMatch(context.buildGalleryCardHtml({ identity: 'first' }), /data-album-surface-open/);
  context.setAlbumCardSurface('album-details');
  assert.doesNotMatch(context.buildGalleryCardHtml({ identity: 'second' }), /data-album-surface-open/);

  // One rule in the card's CSS draws the frame, the year and the brighter cover for an open surface.
  const css = (file) => fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', file), 'utf8');
  const playerCss = css('runtime/non-album-and-player.css');
  assert.match(playerCss, /\.album-card\[data-album-surface-open\]\s*\{\s*border-color: var\(--gallery-artbox-hover-frame/);
  assert.match(playerCss, /\.album-card\[data-album-surface-open\] \.cover\s*\{\s*filter: brightness/);
  assert.match(playerCss, /\.album-card\[data-album-surface-open\] \.cover::after\s*\{\s*border-color: var\(--gallery-artbox-hover-frame/);
  assert.match(css('gallery-main.css'), /\.album-card\[data-album-surface-open\] > \.gallery-card__hover-year/);
  for (const file of ['runtime/non-album-and-player.css', 'gallery-main.css']) assert.doesNotMatch(css(file), /data-context-menu-open/);
});

// A card credited to several artists links each one in the library to its gallery
// with the shared text link; joins and an artist not in the library are text. Phones show the credit as text:
// a tap anywhere on the card opens the album, and the links are in Album Details.
const CREDIT = [{ name: 'Ada North', join: ' & ', artist: 'Ada North' }, { name: 'Ben Sol', join: ' with ', artist: 'Ben Sol' },
  { name: 'Nobody Listed', join: '', artist: null }];

test('GalleryCardInfo links each credited artist on desktop and shows plain text on phones', () => {
  const context = loadGalleryCard();
  context.ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));
  context.usesMobilePageLayout = () => false;
  const desktop = context.buildGalleryCardInfoHtml({ title: 'Album', artist: 'Ada North & Ben Sol with Nobody Listed', artistCredit: CREDIT, year: '2001' });
  const text = desktop.replace(/<span class="ui-button__content">([^<]*)<\/span>/g, '$1');
  assert.match(text, /<button[^>]*class="[^"]*ui-text-link[^"]*"[^>]*data-open-artist="Ada North"[^>]*>Ada North<\/button> &amp; <button[^>]*data-open-artist="Ben Sol"[^>]*>Ben Sol<\/button> with <span title="Not in your library">Nobody Listed<\/span>/);
  assert.equal((desktop.match(/data-open-artist=/g) || []).length, 2, 'an artist not in the library is text, with a tooltip');
  assert.equal((desktop.match(/data-open-artist="[^"]*" tabindex="-1"/g) || []).length, 2, 'the artbox stays the card\'s only Tab stop');

  context.usesMobilePageLayout = () => true;
  const phone = context.buildGalleryCardInfoHtml({ title: 'Album', artist: 'Ada North & Ben Sol with Nobody Listed', artistCredit: CREDIT, year: '2001' });
  assert.doesNotMatch(phone, /data-open-artist|ui-text-link/);
  assert.match(phone, /Ada North &amp; Ben Sol with Nobody Listed/);
});
