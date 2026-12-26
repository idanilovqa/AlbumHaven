const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
function load(globals = {}, ...names) {
  const context = vm.createContext({
    console, Date, Math, setTimeout, clearTimeout,
    escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, character => `&#${character.charCodeAt(0)};`),
    ...globals,
  });
  for (const name of ['release-countdown.js', ...names]) vm.runInContext(fs.readFileSync(path.join(runtime, name), 'utf8'), context);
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
  const context = load({ window: { AlbumHavenCapabilities: { allows: action => allowed && action === 'library.releases.read' } } }, 'home-releases.js');
  assert.deepEqual(Array.from(context.homeSectionTabs(), tab => tab.key), ['recent']);
  assert.equal(context.buildHomeReleasePanelsHtml(), '');
  allowed = true;
  assert.deepEqual(Array.from(context.homeSectionTabs(), tab => tab.label), ['Recent', 'New releases', 'Upcoming releases', 'Shop editions']);
  assert.equal((context.buildHomeReleasePanelsHtml().match(/role="tabpanel"/g) || []).length, 3);
});

test('shop editions sort pre-orders first then newest, filter by format and availability, and group by shop', () => {
  const context = load({ window: {} }, 'home-releases.js');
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
