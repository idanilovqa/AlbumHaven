import { expect, test } from '../support/baseFixtures.js';
import { emptyChangeLogAsAfterAQuietDay, logOneLibraryChange } from '../helpers/postgresProjectionFixture.js';
import { isSourceTotalsUrl } from '../helpers/productionViewObserver.js';

// FTC-GALLERY-QUIET-001: the log of library changes keeps a day. Once a library has been quiet for longer the log is
// empty, and every open page was then told that it had missed changes: on opening, and again at each keepalive of its
// change stream. It loaded its whole view each time. The case counts what the page asks for, never how long it takes.
const ARTIST = 'E2E Rarity Artist';
const ALBUM = 'Two Track Rarity Fixture';
const ARTIST_URL = `/?surface=albums&artist=${encodeURIComponent(ARTIST)}`;
const STREAM_PATH = '/api/live/library-events';

const pathOf = (item) => new URL(item.url()).pathname;
const isStatusAnswer = (response) => pathOf(response) === '/status' && response.ok();

function recordViewReads(page) {
  const reads = [];
  page.on('request', (request) => {
    if (['/view-data', '/home-data'].includes(pathOf(request)) && !isSourceTotalsUrl(request.url())) reads.push(request.url());
  });
  return reads;
}

// Opens the artist and returns once its album is on screen, its change stream is open and two status answers came
// after that: a view load that had to wait for the page to settle starts with one of them.
async function openArtist(page, galleryActions) {
  const stream = page.waitForResponse((response) => pathOf(response) === STREAM_PATH, { timeout: 60_000 });
  await galleryActions.goto(ARTIST_URL);
  await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM);
  expect((await stream).status()).toBe(200);
  await twoStatusAnswers(page);
}

async function twoStatusAnswers(page) {
  await page.waitForResponse(isStatusAnswer, { timeout: 30_000 });
  await page.waitForResponse(isStatusAnswer, { timeout: 30_000 });
}

// What a second reader of the change stream is sent, up to its first keepalive or event. The page opened its own
// stream before, so its keepalive came before this one.
async function readStreamToItsKeepalive(page, since) {
  const cookies = await page.context().cookies(page.url());
  const controller = new AbortController();
  const response = await fetch(new URL(`${STREAM_PATH}?since=${since}`, page.url()), {
    headers: { cookie: cookies.map(({ name, value }) => `${name}=${value}`).join('; ') },
    signal: controller.signal,
  });
  expect(response.status).toBe(200);
  const decoder = new TextDecoder();
  let text = '';
  try {
    for await (const chunk of response.body) {
      text += decoder.decode(chunk, { stream: true });
      if (text.includes(': keepalive') || /^event:/mu.test(text)) return text;
    }
  } finally {
    controller.abort();
  }
  return text;
}

test('FTC-GALLERY-QUIET-001 a page on a library without a change for a day asks for its view once and never again at rest', {
  tag: '@area:gallery-search',
}, async ({ page, galleryActions, stepLogger }) => {
  test.setTimeout(240_000);
  const reads = recordViewReads(page);
  let usual = [];
  let head = 0;

  await stepLogger.step('Open an artist while the log still holds the last change', async () => {
    head = await logOneLibraryChange();
    await expect.poll(async () => (await (await page.request.get('/status')).json()).live_events_head, {
      timeout: 30_000, message: 'Expected the server to know the logged change',
    }).toBe(head);
    await openArtist(page, galleryActions);
    usual = reads.splice(0);
    expect(usual.length, 'The page asks for the artist\'s view.').toBeGreaterThan(0);
  });

  await stepLogger.step('Open it again after the log has been emptied: it asks for nothing more', async () => {
    expect(await emptyChangeLogAsAfterAQuietDay()).toBe(head);
    await openArtist(page, galleryActions);
    const left = [...usual];
    const repeated = reads.filter((url) => {
      const index = left.indexOf(url);
      if (index >= 0) left.splice(index, 1);
      return index < 0;
    });
    expect(repeated, 'View loads beyond those of the usual opening.').toEqual([]);
  });

  await stepLogger.step('At rest over one keepalive of the change stream it asks for no view', async () => {
    const before = reads.length;
    const sent = await readStreamToItsKeepalive(page, head);
    expect(sent).toContain(': keepalive');
    await twoStatusAnswers(page);
    expect(reads.slice(before)).toEqual([]);
    await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM);
  });
});
