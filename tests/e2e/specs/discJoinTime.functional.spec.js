import { expect, test } from '../support/baseFixtures.js';
import { BEHIND, TWO_DISCS, holdJoinDecision, queueJobsBehindTheHeldJoin, watchJoin } from '../helpers/discJoinFixture.js';
import { createTaggedAlbums, removeTaggedAlbums } from '../helpers/taggedAlbumsFixture.js';
import { GalleryStructureFrames } from '../poms/galleryStructureFrames.js';

// How long a join the matcher makes takes to reach an open gallery page, and what the page shows meanwhile. The app's
// own matcher finds the release at the fixture MusicBrainz. Its answer is held until the page is open and watched, and
// until the jobs of four more artists wait behind it, as in a library that is being matched.
const { albums, artist, release, title } = TWO_DISCS;
const APART = JSON.stringify(albums.map(({ album, songs }) => [album, songs.length]));
const JOINED = JSON.stringify([[title, albums.flatMap(({ songs }) => songs).length]]);
const JOINED_WITHIN = 150000;
let fixtures = [];
let decision = null;

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  await decision?.dispose();
  decision = null;
  if (!fixtures.length) return;
  try {
    await managedAppLifecycle.stop();
    for (const fixture of fixtures) await removeTaggedAlbums(fixture);
  } finally {
    fixtures = [];
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

// The page's cards with their numbers of songs, by name.
const cardsOf = ({ sections }) => JSON.stringify(sections.flatMap(({ blocks }) => blocks.flatMap((block) => block.albums))
  .sort(([left], [right]) => left.localeCompare(right)));

// What a read of the page's traffic gave, or as `unread` why it failed: a page that is left takes its answers along.
async function readOrReason(read, fields) {
  try {
    return fields(await read);
  } catch (error) {
    return { unread: error.message };
  }
}

test('FTC-MBID-078 two folders the matcher finds to be the two discs of one release become one card on the open gallery page, with no half-joined frame between', { tag: '@area:album-details' }, async ({
  page, appBarActions, galleryActions, managedAppLifecycle, stepLogger,
}) => {
  test.setTimeout(600000);
  await managedAppLifecycle.stop();
  try {
    // The other artists in a folder of their own: artists that share one are a family, which the page shows as well.
    fixtures.push(await createTaggedAlbums('disc-join-time', albums));
    fixtures.push(await createTaggedAlbums('disc-join-time-behind', BEHIND));
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait({ onScanBusy: async () => { decision = await holdJoinDecision(page); } });
  await appBarActions.waitForScanAndCoverRefreshIdle();

  // What the page asked for its gallery, and what it was answered.
  const answers = [];
  // What following the changes costs the page and the app: every answer it reads for them, with its time and size.
  const reads = [];
  page.on('requestfinished', async (request) => {
    const [, path] = /(\/view-data|\/status|\/library\/artist-tree)(?:\?|$)/u.exec(request.url()) || [];
    if (!path) return;
    const at = Date.now();
    reads.push({ at, path, ms: Math.round(request.timing().responseEnd),
      ...await readOrReason(request.sizes(), (sizes) => ({ bytes: sizes.responseBodySize })) });
  });
  page.on('response', async (response) => {
    if (!/\/view-data\?/u.test(response.url())) return;
    const at = Date.now();
    answers.push({ at, status: response.status(), query: response.url().split('?')[1],
      ...await readOrReason(response.json(), (view) => ({ albums: view.album_count,
        groups: ['primary_artist_groups', 'family_artist_groups', 'artist_groups'].map((name) => (view[name] || [])
          .flatMap((group) => (group.albums || []).map((album) => album.name || album.title || album.album))) })) });
  });
  const frames = new GalleryStructureFrames(page);
  await stepLogger.step('The open gallery page of the artist shows the two folders as two cards', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
    await galleryActions.waitForGalleryReady();
    await expect(galleryActions.galleryPage.albumCard.cards).toHaveCount(albums.length);
    await frames.start({ atOnce: true });
    expect(cardsOf((await frames.read()).frames[0])).toBe(APART);
  });

  const joined = await stepLogger.step('The matcher stores its decision, and the page shows one card without a reload', async () => {
    expect(await queueJobsBehindTheHeldJoin()).toBe(BEHIND.length);
    const watched = await watchJoin(release, { seconds: JOINED_WITHIN / 1000 });
    await decision.release();
    decision = null;
    await expect.poll(async () => {
      watched.failIfItEnded();
      return cardsOf((await frames.read()).frames.at(-1));
    }, { timeout: JOINED_WITHIN, intervals: [250] }).toBe(JOINED);
    return watched.seen();
  });

  // Nothing goes back on it afterwards.
  await page.waitForTimeout(5000);
  const { frames: seen, startedAt } = await frames.stop();
  const shown = seen.map((frame) => (
    { cards: cardsOf(frame), afterDecisionMs: Math.round(startedAt + frame.at - joined.decided) }));
  const card = shown.find(({ cards }) => cards === JOINED);
  console.log(`[disc-join-frames] ${JSON.stringify(seen.map((frame) => (
    { ...frame, at: Math.round(startedAt + frame.at - joined.decided) })))}`);
  console.log(`[disc-join-reads] ${JSON.stringify(reads.map((read) => (
    { ...read, at: Math.round(read.at - joined.decided) })))}`);
  console.log(`[disc-join-answers] ${JSON.stringify(answers.map((answer) => (
    { ...answer, at: Math.round(answer.at - joined.decided) })))}`);
  console.log(`[disc-join-time] ${JSON.stringify({ decisionToAppliedMs: Math.round(joined.applied - joined.decided),
    decisionToCardMs: card.afterDecisionMs, jobsBehindWhenApplied: joined.behind, frames: shown })}`);
  await stepLogger.step('The join did not wait for the jobs behind it', async () => {
    expect(joined.behind).toBeGreaterThan(1);
  });
  await stepLogger.step('Every frame shows the two cards or the one, and none goes back', async () => {
    const states = shown.map(({ cards }) => cards).filter((cards, index, all) => cards !== all[index - 1]);
    expect(states, JSON.stringify(shown)).toEqual([APART, JOINED]);
  });
});
