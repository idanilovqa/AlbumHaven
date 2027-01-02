const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');

const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/released-albums-notice.js'), 'utf8');
const settle = async () => { for (let turn = 0; turn < 5; turn += 1) await new Promise(resolve => setImmediate(resolve)); };

const YEARS = { ok: true, years: [], first: 2000, complete_from: 2025 };
const year = (number, read) => ({ year: number, sites: 8, sites_read: read, ready: read === 8 });

function load(count = 1, respond = null) {
  const timers = [], toasts = [], opened = [], listeners = {};
  let draws = 0;
  const albums = Array.from({ length: count }, (_unused, index) => ({ id: index + 1, artist: 'Northlight', title: `Low <Water> ${index + 1}`, date: '2026-12-29', image_url: '' }));
  const capture = createRequestCapture(respond || ((url, options) => jsonResponse(options?.method === 'DELETE' ? { ok: true }
    : String(url).startsWith('/home/review-years') ? { ...YEARS, years: Array.from({ length: Math.min(count, 3) }, (_unused, index) => year(2020 + index, 3)) }
      : { ok: true, albums })));
  const slot = { innerHTML: '', hidden: true, addEventListener: (type, listener) => { listeners[type] = listener; } };
  const context = vm.createContext({
    console: { warn() {} }, Date, Number, String,
    document: { getElementById: id => (id === 'released-albums-notice' ? slot : null) },
    escapeHtml: value => String(value ?? '').replaceAll('<', '&lt;').replaceAll('>', '&gt;'),
    fetchHomeJson: async (url, options) => {
      const response = await capture.fetch(url, options);
      const payload = await response.json();
      if (payload.ok === false) throw new Error('failed');
      return payload;
    },
    homeReleasesAllowed: () => true, homeReleaseDetailsAlbum: release => ({ key: `home-release:${release.id}`, name: release.title }),
    openTrackModal: album => opened.push(album.key), renderCoverLookupDrawer: () => { draws += 1; },
    buildAlbumArtboxHtml: ({ state, compact, className }) => `<span class="album-artbox-compact ${className}">${state}${compact}</span>`,
    ButtonComponent: { renderActionButton: ({ ariaLabel }) => `<button aria-label="${ariaLabel}"></button>` },
    setTimeout: (callback, delay) => { timers.push(delay); return timers.length; }, showToast: text => toasts.push(text),
    clearTimeout: () => {}, JSON, Math, Array,
    reviewYearsNotice: { years: [], first: 2000, completeFrom: 2025, timer: 0 },
    openHomeReviewsOfYear: number => opened.push(`reviews:${number}`), renderOlderReviewYear: () => {},
  });
  vm.runInContext(source, context);
  return { context, capture, slot, timers, toasts, opened, listeners, draws: () => draws };
}
const on = (attribute, id) => ({ target: { closest: selector => (selector === `[${attribute}]` ? { dataset: { dismissReleasedAlbum: String(id), releasedAlbum: String(id), reviewYear: String(id), dismissReviewYear: String(id) } } : null) } });

test('a wanted album that came out stands in the panel, counts as a notification and opens its page', async () => {
  const page = load();
  page.context.startReleasedAlbumsNotice();
  page.context.startReleasedAlbumsNotice();
  await settle();
  assert.deepEqual(page.capture.requests.map(request => request.url).sort(), ['/home/released-albums', '/home/review-years']);
  assert.equal(page.slot.hidden, false);
  assert.match(page.slot.innerHTML, /Low &lt;Water&gt; 1[\s\S]*Northlight[\s\S]*Album released/);
  assert.equal(page.context.getReleasedAlbumsCount(), 1);
  page.listeners.click(on('data-released-album', 1));
  assert.deepEqual(page.opened, ['home-release:1']);
});

test('a dismissed notice goes at once, and comes back with a message when that failed', async () => {
  let fails = false;
  const page = load(1, (_url, options) => jsonResponse(options?.method === 'DELETE' ? { ok: !fails } : { ok: true, albums: [{ id: 1, artist: 'A', title: 'B', date: '2026-12-29' }] }));
  page.context.startReleasedAlbumsNotice();
  await settle();
  fails = true;
  page.listeners.click(on('data-dismiss-released-album', 1));
  assert.equal(page.slot.hidden, true);
  await settle();
  assert.equal(page.slot.hidden, false);
  assert.equal(page.toasts.length, 1);
  fails = false;
  page.listeners.click(on('data-dismiss-released-album', 1));
  await settle();
  assert.equal(page.context.getReleasedAlbumsCount(), 0);
  assert.equal(page.capture.requests.at(-1).url, '/home/released-albums/1');
});

test('a year of reviews asked for has a card while it is read and once it is there; the card opens Reviews on it', async () => {
  let read = 3;
  const page = load(0, (url, options) => jsonResponse(String(url).startsWith('/home/review-years')
    ? (options?.method ? { ok: true } : { ...YEARS, complete_from: read === 8 ? 2020 : 2025, years: [year(2020, read)] }) : { ok: true, albums: [] }));
  page.context.startReleasedAlbumsNotice();
  await settle();
  assert.equal(page.slot.hidden, false);
  assert.match(page.slot.innerHTML, /is-running[\s\S]*Reviews of 2020[\s\S]*Reading: 3 of 8 sites/);
  assert.equal(page.context.getReviewYearsCount(), 1);
  // Asked again a minute later for as long as a year is being read; not once all are there.
  assert.deepEqual(page.timers.filter(delay => delay === 60000), [60000]);
  read = 8;
  await page.context.refreshReviewYearsNotice();
  assert.match(page.slot.innerHTML, /is-completed[\s\S]*Reviews found/);
  assert.equal(page.context.reviewYearsNotice.completeFrom, 2020);
  assert.deepEqual(page.timers.filter(delay => delay === 60000), [60000]);
  page.listeners.click(on('data-review-year', 2020));
  assert.deepEqual(page.opened, ['reviews:2020']);
  page.listeners.click(on('data-dismiss-review-year', 2020));
  assert.equal(page.slot.hidden, true);
  await settle();
  assert.deepEqual([page.capture.requests.at(-1).url, page.capture.requests.at(-1).options.method], ['/home/review-years/2020', 'DELETE']);
});

test('asking for a year sends it once and reads the years again; a refusal says so', async () => {
  let fails = false;
  const page = load(0, (url, options) => jsonResponse(options?.method === 'POST' ? { ok: !fails } : String(url).startsWith('/home/review-years') ? { ...YEARS, years: [year(2019, 0)] } : { ok: true, albums: [] }));
  await page.context.askForReviewYear(2019);
  assert.deepEqual(page.capture.requests.map(({ url, options }) => [url, options?.method, options?.body]), [['/home/review-years', 'POST', '{"year":2019}'], ['/home/review-years', undefined, undefined]]);
  assert.match(page.slot.innerHTML, /Reviews of 2019[\s\S]*Reading: 0 of 8 sites/);
  fails = true;
  await page.context.askForReviewYear(2018);
  assert.deepEqual(page.toasts, ['The reviews of 2018 could not be asked for.']);
});

test('the panel asks again just after the next midnight', () => {
  const { context } = load();
  assert.equal(context.millisecondsToNextDay(new Date(2026, 11, 29, 23, 0, 0)), 3660000);
});

test('request capture: the daily read of released albums sends one request, draws once and arms one timer', async () => {
  await measureInteractionContract('js:runtime/released-albums-notice.js#refreshReleasedAlbumsNotice', {
    setup: count => load(count),
    async act(page) {
      const before = page.capture.requests.length, timers = page.timers.length, draws = page.draws();
      await page.context.refreshReleasedAlbumsNotice();
      return {
        requests: page.capture.requests.slice(before).map(({ url, options }) => ({ url, method: options?.method })),
        metrics: { timers: page.timers.length - timers, renderCommits: page.draws() - draws },
      };
    },
  });
});

test('request capture: the read of the asked review years sends one request, draws once and arms at most one timer', async () => {
  await measureInteractionContract('js:runtime/released-albums-notice.js#refreshReviewYearsNotice', {
    setup: count => load(count),
    async act(page) {
      const before = page.capture.requests.length, timers = page.timers.length, draws = page.draws();
      await page.context.refreshReviewYearsNotice();
      return {
        requests: page.capture.requests.slice(before).map(({ url, options }) => ({ url, method: options?.method })),
        metrics: { timers: page.timers.length - timers, renderCommits: page.draws() - draws },
      };
    },
  });
});
