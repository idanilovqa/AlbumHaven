const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
function load(globals = {}, ...names) {
  const context = vm.createContext({
    console, Date, Math, setTimeout, clearTimeout, URLSearchParams,
    escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, character => `&#${character.charCodeAt(0)};`),
    ...globals,
  });
  // Home's header controls are ExtendedDropdowns.
  const scripts = names.includes('home-releases.js') ? ['extended-dropdown.js', ...names] : names;
  for (const name of ['release-countdown.js', ...scripts]) vm.runInContext(fs.readFileSync(path.join(runtime, name), 'utf8'), context);
  return context;
}
const MINUTE = 60000, HOUR = 60 * MINUTE, DAY = 24 * HOUR;

test('a release date starts at the local midnight of its day, month or year', () => {
  const context = load();
  assert.equal(context.releaseDateLocalMidnight('2027-03-09'), new Date(2027, 2, 9).getTime());
  assert.equal(context.releaseDateLocalMidnight('2027-03'), new Date(2027, 2, 1).getTime());
  assert.equal(context.releaseDateLocalMidnight('2027'), new Date(2027, 0, 1).getTime());
  for (const value of ['', 'soon', '2027-13-01', '2027-02-30', '09/03/2027']) {
    assert.ok(Number.isNaN(context.releaseDateLocalMidnight(value)), value);
  }
});

test('the countdown counts whole days, hours and minutes, never seconds, and ends at the release', () => {
  const context = load();
  const target = new Date(2027, 2, 9).getTime();
  const parts = (before) => ({ ...context.releaseCountdownParts(target, target - before) });
  assert.deepEqual(parts(12 * DAY + 7 * HOUR + 42 * MINUTE), { days: 12, hours: 7, min: 42, out: false });
  // A started minute still counts: one second before the release reads one minute.
  assert.deepEqual(parts(1000), { days: 0, hours: 0, min: 1, out: false });
  assert.deepEqual(parts(59 * MINUTE + 1), { days: 0, hours: 1, min: 0, out: false });
  assert.deepEqual(parts(150 * DAY), { days: 150, hours: 0, min: 0, out: false });
  assert.deepEqual(parts(0), { days: 0, hours: 0, min: 0, out: true });
  assert.deepEqual(parts(-5 * DAY), { days: 0, hours: 0, min: 0, out: true });
  assert.equal(context.releaseCountdownParts(Number.NaN, target).out, true);
});

test('a date header is month, day, a comma of its own and the year, with no weekday', () => {
  const context = load();
  const day = { ...context.releaseDateHeaderParts('2027-03-09', 'day') };
  assert.deepEqual(day, { month: 'March', day: '09', comma: true, year: '2027', label: 'March 9, 2027' });
  assert.deepEqual({ ...context.releaseDateHeaderParts('2027-03-09', 'month') },
    { month: 'March', day: '', comma: false, year: '2027', label: 'March 2027' });
  assert.deepEqual({ ...context.releaseDateHeaderParts('2027', 'year') },
    { month: '', day: '', comma: false, year: '2027', label: '2027' });
  assert.equal(context.releaseDateHeaderParts('not a date', 'day'), null);

  const html = context.buildReleaseDateHeaderHtml('r3', '2027-03-09', 'day');
  assert.match(html, /^<span class="release-countdown release-date rc-r3" data-release-date-style="r3"><span class="rc-sr">March 9, 2027<\/span>/);
  const blocks = [...html.matchAll(/<span class="rc-unit( [a-z-]+)?" data-rc-unit="days" data-rc-text="([^"]*)"/g)].map(match => [match[1]?.trim() || '', match[2]]);
  assert.deepEqual(blocks, [['rc-day', '09'], ['rc-comma', ','], ['', '2027']]);
  assert.ok(html.indexOf('release-date__month') < html.indexOf('rc-day'));
  assert.doesNotMatch(html, /Mon|Tue|Wed|Thu|Fri|Sat|Sun/);
  // Rings draws each block as a pill.
  assert.equal((context.buildReleaseDateHeaderHtml('f3', '2027-03-09', 'day').match(/class="rc-pill"/g) || []).length, 3);
  assert.equal(context.buildReleaseDateHeaderHtml('r3', 'not a date', 'day'), '');
});

test('the countdown style and position come from the device layout preference, with the owner defaults', () => {
  let saved = null;
  const context = load({ window: { AlbumHavenDevicePreferences: { read: (field, fallback) => (field === 'releaseCountdown' && saved) || fallback } } });
  assert.deepEqual({ ...context.readReleaseCountdownPreference() }, { style: 'r3', position: 'over' });
  saved = { style: 'f3', position: 'bottom' };
  assert.deepEqual({ ...context.readReleaseCountdownPreference() }, { style: 'f3', position: 'bottom' });
  saved = { style: 'nope', position: 'sideways' };
  assert.deepEqual({ ...context.readReleaseCountdownPreference() }, { style: 'r3', position: 'over' });
  assert.match(context.buildReleaseCountdownHtml('o1', 1234), /^<span class="release-countdown rc-bar rc-o1" data-release-countdown="o1" data-release-countdown-target="1234">/);
});

test('Home offers the release sections only to an account that may read releases', () => {
  let allowed = false;
  const context = load({ window: { AlbumHavenCapabilities: { allows: action => allowed && action === 'library.releases.read' } } }, 'home-releases.js', 'home-reviews.js');
  assert.deepEqual(Array.from(context.homeSectionTabs(), tab => tab.key), ['recent']);
  assert.equal(context.buildHomeReleasePanelsHtml(), '');
  allowed = true;
  assert.deepEqual(Array.from(context.homeSectionTabs(), tab => tab.label), ['Recent', 'New releases', 'Upcoming releases', 'Reviews', 'Shop editions']);
  assert.equal((context.buildHomeReleasePanelsHtml().match(/role="tabpanel"/g) || []).length, 4);
});

test('shop editions sort pre-orders first then newest, filter by format and availability, and group by shop', () => {
  const context = load({ window: {} }, 'home-releases.js', 'home-reviews.js');
  const edition = (format, ...shops) => ({ format, name: `${format} edition`, shops: shops.map(shop => ({ shop, url: `https://${shop}.example/` })) });
  const albums = [
    { artist: 'The Zephyrs', title: 'Out long ago', date: '2026-01-10', editions: [edition('CD', 'burning')] },
    { artist: 'Árstíðir', title: 'Later pre-order', date: '2027-05-01', editions: [edition('2LP', 'burning', 'insideout')] },
    { artist: 'Marillion', title: 'Soon pre-order', date: '2027-01-15', editions: [edition('Blu-ray', 'insideout'), edition('CD', 'burning')] },
    { artist: 'Big Big Train', title: 'Out recently', date: '2026-12-01', editions: [edition('CD', 'burning')] },
  ];
  const titles = (options) => Array.from(context.selectHomeShopAlbums(albums, { sort: 'date', format: 'all', availability: 'all', ...options }, '2026-12-26'), album => album.title);
  assert.deepEqual(titles({}), ['Soon pre-order', 'Later pre-order', 'Out recently', 'Out long ago']);
  assert.deepEqual(titles({ sort: 'artist' }), ['Later pre-order', 'Out recently', 'Soon pre-order', 'Out long ago']);
  assert.deepEqual(titles({ availability: 'preorder' }), ['Soon pre-order', 'Later pre-order']);
  assert.deepEqual(titles({ availability: 'out' }), ['Out recently', 'Out long ago']);
  assert.deepEqual(titles({ format: 'vinyl' }), ['Later pre-order']);
  assert.deepEqual(titles({ format: 'video' }), ['Soon pre-order']);
  const cdOnly = context.selectHomeShopAlbums(albums, { sort: 'date', format: 'cd', availability: 'all' }, '2026-12-26');
  assert.deepEqual(Array.from(cdOnly[0].editions, item => item.format), ['CD']);

  const groups = context.groupHomeShopAlbums(context.selectHomeShopAlbums(albums, { sort: 'date', format: 'all', availability: 'all' }, '2026-12-26'));
  assert.deepEqual(Array.from(groups, group => [group.shop, Array.from(group.albums, album => album.title)]), [
    ['burning', ['Soon pre-order', 'Later pre-order', 'Out recently', 'Out long ago']],
    ['insideout', ['Soon pre-order', 'Later pre-order']],
  ]);
  // Under a shop, an edition names that shop alone.
  assert.deepEqual(Array.from(groups[1].albums[1].editions[0].shops, shop => shop.shop), ['insideout']);
});

test('a Recent card opens the gallery card menu with the full album, and a later press drops a late answer', async () => {
  const listeners = {};
  const menus = [];
  const loads = [];
  const context = load({
    window: { AlbumHavenCapabilities: { allows: () => true }, addEventListener: (type, listener) => { listeners[type] = listener; } },
    document: { getElementById: () => null }, showToast() {},
    trackModalAlbumDetailsAtOnce: () => null,
    loadTrackModalAlbumDetails: key => new Promise((resolve) => { loads.push({ key, resolve }); }),
    showAlbumCardContextMenu: (x, y, album) => menus.push([x, y, album.key]),
  }, 'home-releases.js', 'home-reviews.js');
  vm.runInContext('homeReleasesState.shown = true; bindHomeReleases();', context);
  const card = { isConnected: true, querySelector: () => ({ getAttribute: () => 'album-1' }) };
  let stopped = 0;
  const rightClick = () => listeners.contextmenu({
    clientX: 5, clientY: 6, preventDefault() {}, stopImmediatePropagation() { stopped += 1; },
    target: { closest: selector => (selector.startsWith('[data-home-recent-grid] .album-card') ? card : null) },
  });
  const settle = () => new Promise(resolve => setImmediate(resolve));
  rightClick();
  assert.deepEqual([loads[0].key, stopped, menus.length], ['album-1', 1, 0]);
  loads[0].resolve({ key: 'album-1' });
  await settle();
  assert.deepEqual(menus, [[5, 6, 'album-1']]);
  rightClick();
  listeners.pointerdown({ target: { closest: () => null }, pointerType: 'mouse' });
  loads[1].resolve({ key: 'album-1' });
  await settle();
  assert.equal(menus.length, 1);
});

const REVIEW_PAGE = { ok: true, more: true, sites: [{ key: 'feed:NME', name: 'NME' }], years: [2026, 2025], reviews: [
  { id: 3, site: 'A <Blog>', url: 'https://blog.example/low-water', artist: 'Northlight', title: 'Low Water', verdict: '4.0 / 5', score: 80, score_by: 'site', date: '2026-12-27', image_url: '/home/releases/9/cover?size=thumb', release_id: 9, album_key: '', release_date: '2126-02-01', added: false },
  { id: 4, site: 'Voyager', url: 'https://voyager.example/x', artist: 'Mira Vale', title: 'Lanterns', verdict: '', score: null, date: '2026-12-20', image_url: '', release_id: 10, album_key: 'local-10', release_date: '' },
] };
function reviewsPage(changes = {}) {
  const requests = [], opened = [], panel = { innerHTML: '', querySelector: () => null };
  const listeners = {};
  const context = load({
    window: { AlbumHavenCapabilities: { allows: () => true }, addEventListener: (type, listener) => { (listeners[type] ||= []).push(listener); } },
    document: { getElementById: () => null, querySelector: () => null }, URLSearchParams,
    fetch: async (url) => { requests.push(url); return { ok: true, json: async () => REVIEW_PAGE }; },
    buildAlbumArtboxHtml: ({ state, coverHtml }) => `<figure data-state="${state}">${coverHtml}</figure>`,
    buildGalleryCardHtml: ({ title, artist, artboxHtml }) => `<section class="album-card"><div class="album-cover-frame">${artboxHtml}</div><div class="album-body"><h3>${title}</h3><p>${artist}</p><span class="track-count">0 tracks</span></div></section>`,
    ButtonComponent: { renderIconSvg: () => '<svg></svg>', renderButton: ({ label }) => `<button>${label}</button>` },
    trackModalAlbumDetailsAtOnce: () => null, openTrackModal: album => opened.push(album.key), formatAlbumDuration: String,
    setTimeout: () => 1, clearTimeout() {}, ...changes,
  }, 'home-releases.js', 'home-reviews.js');
  const host = { querySelector: selector => (selector === '[data-home-section="reviews"]' ? panel : null), querySelectorAll: () => [], contains: () => true };
  context.syncHomeReleases(host, true);
  return { context, requests, opened, panel, fire: (type, event) => { for (const listener of listeners[type] || []) listener(event); } };
}
const settleTurns = async () => { for (let turn = 0; turn < 5; turn += 1) await new Promise(resolve => setImmediate(resolve)); };
const reviewRequests = requests => requests.filter(url => url.startsWith('/home/reviews'));

test('a review card shows the album, the verdict as the site wrote it, and a link to the review; Reviews asks once', async () => {
  const { context, requests, panel } = reviewsPage();
  context.showHomeSection('reviews');
  context.showHomeSection('reviews');
  await settleTurns();
  assert.deepEqual(reviewRequests(requests), ['/home/reviews?sort=newest&offset=0']);
  const [first, second] = panel.innerHTML.split('</section>');
  assert.match(first, /home-review-card" data-home-album-card data-home-release-id="9"/);
  assert.match(first, /<img[^>]+src="\/home\/releases\/9\/cover\?size=thumb"[\s\S]*Low Water[\s\S]*Northlight/);
  assert.match(first, /<span>4\.0 \/ 5<\/span><\/p>/);
  assert.doesNotMatch(first, />80</, 'the common scale only sorts (owner, 2026-12-30)');
  assert.match(first, /class="home-review-link" href="https:\/\/blog\.example\/low-water" target="_blank" rel="noopener noreferrer"[^>]*>A &#60;Blog&#62;/);
  assert.match(first, /release-countdown/, 'an album reviewed before it is out counts down');
  assert.doesNotMatch(first, /0 tracks/);
  assert.match(second, /data-home-local-album="local-10"/);
  assert.match(second, /data-state="empty"[\s\S]*Lanterns/);
  assert.doesNotMatch(second, /home-review-verdict|release-countdown/);
  // A site switched off or added: the section is asked again when it is next shown.
  context.refreshHomeAfterSiteChange();
  await settleTurns();
  assert.equal(reviewRequests(requests).length, 2);
});

test('a review card opens its album, the library\'s own or the release; the site\'s name is left to its link', async () => {
  const { context, opened, fire } = reviewsPage();
  context.showHomeSection('reviews');
  await settleTurns();
  const click = (dataset, link) => {
    const card = { dataset, matches: () => false };
    let kept = true;
    fire('click', { detail: 1, preventDefault() { kept = false; }, stopImmediatePropagation() {}, target: {
      closest: selector => (selector === '[data-home-album-card]' ? card : selector === 'a[href]' && link ? {} : null) } });
    return kept;
  };
  assert.equal(click({ homeReleaseId: '9' }), false);
  assert.equal(click({ homeReleaseId: '10', homeLocalAlbum: 'local-10' }), false);
  assert.deepEqual(opened, ['home-release:9', 'local-10']);
  assert.equal(click({ homeReleaseId: '9' }, true), true, 'the link opens the review');
  assert.equal(opened.length, 2);
});

test('request capture: filters, sorting and more reviews each ask for one page', async () => {
  const { measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:runtime/home-reviews.js#loadHomeReviews', {
    setup: () => reviewsPage(),
    async act({ context, requests }) {
      const before = requests.length;
      await context.loadHomeReviews();
      return { requests: requests.slice(before).map(url => ({ url, method: 'GET' })) };
    },
  });
  const { context, requests } = reviewsPage();
  context.showHomeSection('reviews');
  await settleTurns();
  await context.loadHomeReviews({ more: true });
  assert.equal(reviewRequests(requests)[1], '/home/reviews?sort=newest&offset=2');
});

test('the quick search asks once the typing rests, and the release lists filter what they hold', async () => {
  const timers = [];
  const { context, requests, fire } = reviewsPage({ setTimeout: (callback) => timers.push(callback), clearTimeout: (id) => { if (id) timers[id - 1] = null; } });
  context.showHomeSection('reviews');
  await settleTurns();
  for (const value of ['n', 'no', 'north']) {
    const input = { value, dataset: { homeSearch: 'reviews' } };
    fire('input', { target: { closest: () => input } });
  }
  timers.filter(Boolean).forEach(callback => callback());
  await settleTurns();
  assert.deepEqual(reviewRequests(requests).slice(1), ['/home/reviews?sort=newest&offset=0&q=north']);
  assert.equal(context.homeNameMatches({ artist: 'Björk', title: 'Homogenic' }, 'homo bjork'), true);
  assert.equal(context.homeNameMatches({ artist: 'Björk', title: 'Homogenic' }, 'post'), false);
});

test('request capture: Album Details asks for the reviews of an album once, however often it is drawn', async () => {
  const { measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:runtime/home-reviews.js#loadAlbumDetailsReviews', {
    setup: () => reviewsPage(),
    async act({ context, requests }, pass) {
      const before = requests.length;
      for (let draw = 0; draw < 3; draw += 1) context.syncAlbumDetailsReviews({ album_artist: 'Northlight', name: 'Low Water' });
      await settleTurns();
      const asked = requests.slice(before).filter(url => url.startsWith('/home/album-reviews'));
      assert.deepEqual(asked, pass === 1 ? ['/home/album-reviews?artist=Northlight&title=Low+Water'] : []);
      return { requests: asked.map(url => ({ url, method: 'GET' })) };
    },
  });
});

// Bounded-interaction contracts (tests/ci/bounded-interactions.json).
test('request capture: Home asks once for each section, release and library change, whatever the releases listed', async () => {
  const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');
  const settle = async () => { for (let turn = 0; turn < 5; turn += 1) await new Promise(resolve => setImmediate(resolve)); };
  await measureInteractionContract('js:runtime/home-releases.js#fetchHomeJson', {
    setup(listed) {
      const releases = Array.from({ length: listed }, (_unused, index) => ({ id: index + 1, artist: 'Artist', title: `Album ${index + 1}`, date: '2027-03-09', date_precision: 'day' }));
      const capture = createRequestCapture((url, options) => jsonResponse(
        url.endsWith('/library') ? { ok: true, added: options.method === 'POST', can_remove: true }
          : url.startsWith('/home/releases?') ? { ok: true, genres: ['Prog'], releases }
            : url.startsWith('/home/releases/') ? { ok: true, release: { id: 7, tracks: [] } }
              : { ok: true, albums: releases },
      ));
      const context = load({
        window: { AlbumHavenCapabilities: { allows: () => true }, addEventListener() {} },
        document: { getElementById: () => null },
        fetch: (url, options) => capture.fetch(url, options),
        setTimeout: () => 1, clearTimeout() {}, openTrackModal() {}, showToast() {}, formatAlbumDuration: String,
      }, 'home-releases.js', 'home-reviews.js');
      // A host with no panels: the sections load and keep their answers, and nothing is drawn.
      return { context, capture, host: { querySelector: () => null, querySelectorAll: () => [], contains: () => false } };
    },
    async act({ context, capture, host }, pass) {
      const before = capture.requests.length;
      context.syncHomeReleases(host, true);
      for (const section of ['new', 'upcoming', 'shops', 'recent']) context.showHomeSection(section);
      await settle();
      // Album Details' own loader keeps a release it read (track-modal-lightbox-helpers.test.js).
      if (pass === 1) await context.loadHomeReleaseDetails(7);
      await context.setHomeReleaseInLibrary(7, true);
      context.syncHomeReleases(host, false);
      const requests = capture.requests.slice(before).map(({ url, options }) => ({ url, method: options.method }));
      assert.deepEqual(requests.map(({ url }) => url), pass === 1 ? [
        '/home/recent-albums?period=week&order=plays', '/home/recent-albums/lastfm', '/home/releases?tab=new&genres=mine', '/home/releases?tab=upcoming&genres=mine',
        '/home/shop-editions', '/home/releases/7', '/home/releases/7/library',
      ] : ['/home/recent-albums/lastfm', '/home/releases/7/library']);
      return { requests };
    },
  });
});

test('New releases open with the genres the member is interested in, and All shows everything', async () => {
  const requests = [];
  const context = load({
    window: { AlbumHavenCapabilities: { allows: () => true }, addEventListener() {} }, document: { getElementById: () => null },
    fetch: async (url) => {
      requests.push(url);
      return { ok: true, json: async () => ({ ok: true, genres: ['Prog', 'Metal', 'Jazz'], selected: url.endsWith('mine') ? ['Prog', 'Jazz'] : [], releases: [] }) };
    },
    buildFilterPillHtml: ({ label, selected }) => `${label}:${selected} `,
  }, 'home-releases.js');
  const section = expression => vm.runInContext(`homeReleasesState.new.${expression}`, context);
  await context.loadHomeReleases('new');
  assert.match(vm.runInContext('buildHomeGenrePillsHtml(homeReleasesState.new)', context), />All:false Prog:true Metal:false Jazz:true </);
  section('selected = []');
  await context.loadHomeReleases('new');
  assert.match(vm.runInContext('buildHomeGenrePillsHtml(homeReleasesState.new)', context), />All:true Prog:false Metal:false Jazz:false </);
  // Changed in Settings: the next opening asks for the member's genres again.
  context.refreshHomeAfterGenreChange();
  await context.loadHomeReleases('new');
  assert.deepEqual(requests, ['/home/releases?tab=new&genres=mine', '/home/releases?tab=new', '/home/releases?tab=new&genres=mine']);
});

test('request capture: a right-click on a Recent card asks for that one album, whatever the albums listed', async () => {
  const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:runtime/home-releases.js#bindHomeReleases', {
    setup(listed) {
      const capture = createRequestCapture(() => jsonResponse({ ok: true, album: { key: 'album-1' } }));
      const listeners = {}, menus = [], loaded = new Map();
      const context = load({
        window: { AlbumHavenCapabilities: { allows: () => true }, addEventListener: (type, listener) => { listeners[type] = listener; } },
        document: { getElementById: () => null }, showToast() {},
        trackModalAlbumDetailsAtOnce: key => loaded.get(key) || null,
        loadTrackModalAlbumDetails: async (key) => {
          const { album } = await (await capture.fetch(`/album-details?album_key=${key}`)).json();
          loaded.set(key, album);
          return album;
        },
        showAlbumCardContextMenu: (_x, _y, album) => menus.push(album.key),
      }, 'home-releases.js', 'home-reviews.js');
      vm.runInContext(`homeReleasesState.shown = true; homeReleasesState.recent.albums = Array.from({ length: ${listed} }, (_unused, index) => ({ key: 'album-' + index })); bindHomeReleases();`, context);
      return { capture, listeners, menus };
    },
    async act({ capture, listeners, menus }, pass) {
      const before = capture.requests.length;
      const card = { isConnected: true, querySelector: () => ({ getAttribute: () => 'album-1' }) };
      listeners.contextmenu({
        clientX: 5, clientY: 6, preventDefault() {}, stopImmediatePropagation() {},
        target: { closest: selector => (selector.startsWith('[data-home-recent-grid] .album-card') ? card : null) },
      });
      for (let turn = 0; turn < 5; turn += 1) await new Promise(resolve => setImmediate(resolve));
      assert.equal(menus.length, pass);
      const requests = capture.requests.slice(before).map(({ url, options }) => ({ url, method: options?.method }));
      assert.equal(requests.length, pass === 1 ? 1 : 0);
      return { requests };
    },
  });
});

test('bounded interaction: a minute tick redraws the countdowns on the page on one timer, and an unchanged one draws nothing', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const { createCountedDom } = require('../helpers/counted-dom');
  const start = 1_800_000_000_000;
  const run = async (countdownCount) => {
    const counter = createInteractionCounter();
    const { CountedElement } = createCountedDom(counter);
    // A digit cell keeps one current face; a new face replaces it and the old one is removed later.
    class Cell extends CountedElement {
      querySelector(selector) { counter.count('domQueries'); return selector === '.rc-face:not(.is-old)' ? this.face || null : null; }
      insertAdjacentHTML() { counter.count('domMutations'); counter.count('nodesCreated'); this.face = new CountedElement('SPAN'); }
    }
    class Digits extends CountedElement {
      insertAdjacentHTML() { counter.count('domMutations'); counter.count('nodesCreated'); this.children.unshift(new Cell('DIV')); }
    }
    const readers = [];
    const countdowns = Array.from({ length: countdownCount }, () => {
      const reader = new CountedElement('SPAN');
      readers.push(reader);
      const units = ['days', 'hours', 'min'].map((name) => {
        const unit = new CountedElement('SPAN', { selectors: { '.rc-digits': new Digits('SPAN') } });
        unit.dataset.rcUnit = name;
        return unit;
      });
      const countdown = new CountedElement('SPAN', { selectors: { '.rc-sr': reader, 'all:.rc-unit': units } });
      countdown.dataset.releaseCountdown = 'r3';
      countdown.dataset.releaseCountdownTarget = String(start + 10 * DAY);
      return countdown;
    });
    const root = new CountedElement('DIV', { selectors: { 'all:.release-countdown[data-release-countdown]': countdowns } });
    let now = start;
    const timers = [];
    const context = load({
      Date: class extends Date { static now() { return now; } },
      setTimeout: (callback, delay) => { counter.count('timers'); timers.push({ callback, delay }); return timers.length; },
      clearTimeout() {},
      fetch: () => { counter.count('requests'); },
    });
    context.startReleaseCountdownTimer(root);
    const minuteTick = () => timers.findLast(({ delay }) => delay > MINUTE - 1).callback;
    assert.equal(readers.at(-1).textContent, '10 days, 0 hours, 0 minutes');
    // The minute in which every digit of every countdown changes: 10 days to 9 days, 23 hours, 59 minutes.
    now += MINUTE;
    const work = await counter.measure(() => minuteTick()());
    assert.equal(readers.at(-1).textContent, '9 days, 23 hours, 59 minutes');
    // A tick that finds the same minute writes no digit and only re-arms itself.
    const unchanged = await counter.measure(() => minuteTick()());
    assert.deepEqual([unchanged.nodesCreated, unchanged.timers], [0, 1]);
    return work;
  };
  const results = await measureScalePair({
    id: 'js:runtime/release-countdown.js#tick',
    small: 3,
    large: 600,
    run,
    budgets: { timers: 3601, domQueries: 6601, domMutations: 12600, nodesCreated: 3600, requests: 0 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 6567 },
  });
  // One re-armed timer and one page query, then eleven queries and six changed digits for each countdown.
  assert.deepEqual([results.small.timers, results.small.domQueries, results.small.domMutations, results.small.nodesCreated], [19, 34, 63, 18]);
  assert.deepEqual([results.large.timers, results.large.domQueries, results.large.domMutations, results.large.nodesCreated], [3601, 6601, 12600, 3600]);
});

test('Recent is read again only when Last.fm had new plays, and keeps its list when Last.fm fails', async () => {
  for (const [answer, reads] of [[{ new_plays: 2 }, 1], [{ new_plays: 0 }, 0], [null, 0]]) {
    const asked = [];
    const context = load({
      window: { addEventListener() {} }, document: { getElementById: () => null }, console: { warn() {} },
      fetch: async (url, options) => {
        asked.push(`${options.method || 'GET'} ${url}`);
        const found = url.endsWith('/lastfm') ? answer : { albums: [] };
        return { ok: Boolean(found), status: found ? 200 : 502, json: async () => found };
      },
    }, 'home-releases.js', 'home-reviews.js');
    await context.refreshHomeRecentFromLastfm();
    assert.equal(asked[0], 'POST /home/recent-albums/lastfm');
    assert.equal(asked.length - 1, reads);
  }
});

test('an added album opens as its catalogue release, without the library address its gallery card carries', () => {
  const opened = [];
  const added = { key: 'added-release::988', album_ref: 'added-release::988', name: 'The Deep End', album_artist: 'Pain of Salvation', year: 2027, inventory_status: 'added', allowed_actions: { 'library.files.edit_tags': true } };
  const context = load({
    window: { addEventListener() {} }, document: { getElementById: () => null },
    getIndexedAlbum: () => added, openTrackModal: album => opened.push(album),
  }, 'home-releases.js', 'home-reviews.js');
  context.openHomeReleaseDetails(988, { card: { dataset: { galleryCardKey: added.key } } });
  assert.equal(opened[0].key, 'home-release:988');
  assert.equal(opened[0].album_ref, undefined);
  assert.equal(opened[0].remote_release, true);
  assert.deepEqual({ ...opened[0].allowed_actions }, {});
  assert.equal(opened[0].name, 'The Deep End');
});

test('bounded interaction: a resized Home header fits its own few controls, whatever the page lists', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const { createCountedDom } = require('../helpers/counted-dom');
  const run = async (listed) => {
    const counter = createInteractionCounter();
    const { CountedElement } = createCountedDom(counter);
    const dropdowns = ['home-shop-order', 'home-shop-format', 'home-shop-availability'].map((name) => {
      const dropdown = new CountedElement('DIV');
      dropdown.dataset.extendedDropdown = name;
      return dropdown;
    });
    // Each dropdown that gives up its words frees 40px beside the tabs.
    const tab = new CountedElement('BUTTON', { offsetLeft: 0 });
    Object.defineProperty(tab, 'offsetWidth', { get: () => 500 - 40 * dropdowns.filter(dropdown => dropdown.classes.has('is-compact')).length });
    const tabs = new CountedElement('DIV', { offsetLeft: 0, clientWidth: 420 });
    tabs.children.push(tab);
    const controls = new CountedElement('DIV', {
      scrollWidth: 300, clientWidth: 300,
      selectors: { 'all:.extended-dropdown': dropdowns, '.home-section-search': new CountedElement('LABEL', { offsetWidth: 210 }) },
    });
    const bar = new CountedElement('DIV', { selectors: {
      '.gallery-bar__home-tabs > .in-page-tabs': tabs, '.home-section-controls:not([hidden])': controls,
    } });
    const host = new CountedElement('DIV', { selectors: { '[data-gallery-bar-instance="gallery"]': bar } });
    for (let index = 0; index < listed; index += 1) host.children.push(new CountedElement('ARTICLE'));
    let resized = null;
    const context = load({
      window: { innerWidth: 1200, AlbumHavenCapabilities: { allows: () => true }, addEventListener() {} },
      document: { getElementById: () => null }, usesMobilePageLayout: () => false,
      ResizeObserver: class { constructor(callback) { resized = callback; } observe() { counter.count('observers'); } },
    }, 'home-releases.js');
    context.defineExtendedDropdown('home-shop-order', { orders: true });
    vm.runInContext('homeReleasesState.section = "shops"; homeReleasesState', context).host = host;
    context.keepHomeSearchInView();
    const work = await counter.measure(() => { for (let step = 0; step < 10; step += 1) resized(); });
    assert.deepEqual(dropdowns.map(dropdown => dropdown.classes.has('is-compact')), [true, false, true], 'the order first, then from the right');
    assert.equal(controls.classes.has('takes-row'), false);
    return work;
  };
  // Ten resizes: each asks ten things of the header and sets thirteen classes, none of the page's cards.
  await measureScalePair({
    id: 'js:runtime/home-releases.js#keepHomeSearchInView',
    small: 20,
    large: 600,
    run,
    budgets: { itemsVisited: 0, domQueries: 100, domMutations: 130, renderCommits: 0, nodesCreated: 0, listeners: 0, observers: 0 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
  });
});
