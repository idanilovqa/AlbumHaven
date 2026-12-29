// Instant return behind a server that takes every connection and answers none (FTC-IAR-W26): what
// was seen opens from the device after the short wait, as instant return always has; what was never
// seen says Server unavailable at the 10 s no-answer verdict, never Offline, since the device keeps
// its network (owner, 2026-12-06), and loads again by itself. Through the real UI, with the app's service worker allowed and the real server,
// reached through a real relay that holds every connection as a tunnel does for its stopped server.
import { expect, test } from '../support/baseFixtures.js';
import { GalleryActions } from '../actions/index.js';
import { GalleryPage } from '../poms/index.js';
import { defineTimingBudget, expectTimingBudget } from '../helpers/timingBudget.js';
import {
  albumNeverRequested, clearBrowserHttpCache, keptCoverReferences, keptDataKeys, keptPages, keptStaticPaths,
  primeCopy, recordPictures, requestedAlbumKeys, visibleAlbumNames, LIBRARY_PATH,
} from '../helpers/instantReturnHelpers.js';
import { startNetworkRelay } from '../helpers/networkRelay.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

// The library rail widens the navigation panel by 80 px; the window is 80 px wider so the gallery keeps
// main's 1440 px geometry and the first never-requested album stays below the prewarmed window.
test.use({ serviceWorkers: 'allow', viewport: { width: 1520, height: 960 } });

const OFFLINE_BUDGET = defineTimingBudget({ metricId: 'instant-return.heldDetailsOfflineMs', targetMaximum: 10_000, graceMs: 400 });

test(`FTC-IAR-W26 when the server holds every connection open, albums already seen open from the device and an album never seen shows 'Server unavailable. Can't reach the server to load the details, try again later' within 10 s of one request, and loads by itself when the server answers again, without a reload`, {
  tag: ['@area:gallery-search', '@runner-exclusive'],
}, async ({ page, galleryActions, trackModalActions }, testInfo) => {
  test.setTimeout(150_000);
  const { trackModal } = trackModalActions;
  const requested = requestedAlbumKeys(page);
  // Each request for an album's details, with when the page sent it.
  const detailRequests = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname === '/album-details') detailRequests.push({ key: url.searchParams.get('album_key'), at: Date.now() });
  });
  const relay = await startNetworkRelay(Number(new URL(testInfo.project.use.baseURL).port));
  try {
    await primeCopy(page, galleryActions, relay.origin);

    // Seen: its details were opened online and are on the device.
    const [artist] = (await galleryActions.readArtistHeadings()).map(heading => heading.trim());
    const [seen] = await galleryActions.readAlbumNamesByHeading(artist);
    const seenKey = await galleryActions.readAlbumKeyByName(seen);
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(artist, seen);
    await trackModalActions.waitForLoadedSummary();
    const seenTracks = await trackModalActions.readTrackTitles();
    expect(seenTracks.length).toBeGreaterThan(0);
    await trackModalActions.close();
    await expect.poll(async () => (await keptDataKeys(page))
      .map(key => new URL(key, page.url()).searchParams.get('album_key')), { timeout: 15_000 }).toContain(seenKey);

    let loads = 0;
    page.on('load', () => { loads += 1; });
    await relay.hang();

    // Nothing answers, so these tracks can come only from the device, after the short wait (about
    // 3 s), never the 10 s verdict.
    const seenAt = Date.now();
    await galleryActions.clickAlbumDetailsByArtistAndAlbum(artist, seen);
    await trackModalActions.waitForLoadedSummary();
    expect(Date.now() - seenAt, 'a seen album opens from the device before the 10 s verdict').toBeLessThan(10_000);
    await expect(trackModal.unreachableNotice).toHaveCount(0);
    expect(await trackModalActions.readTrackTitles()).toEqual(seenTracks);
    await trackModalActions.close();

    // Never seen: chosen under the hold, so no earlier request can have kept it.
    const never = await albumNeverRequested(galleryActions, requested);
    const neverKey = await galleryActions.readAlbumKeyByName(never);
    await galleryActions.clickAlbumDetailsByAlbumName(never);
    // Read every 100 ms, so the moment it shows is measured, not a later poll.
    await expect.poll(async () => (await trackModal.unreachableTitle.allTextContents())[0] ?? null, {
      timeout: 20_000, intervals: [100],
    }).toBe('Server unavailable');
    const shownAt = Date.now();
    await expect(trackModal.unreachableTitle).toHaveText('Server unavailable');
    await expect(trackModal.title).toContainText(never);
    await expect(trackModal.unreachableDetail).toHaveText("Can't reach the server to load the details, try again later");
    await expect(trackModal.loadingRow).toHaveCount(0);
    const sent = detailRequests.filter(request => request.key === neverKey && request.at <= shownAt);
    expect(sent, 'one request before Server unavailable shows').toHaveLength(1);
    expectTimingBudget(expect, shownAt - sent[0].at, OFFLINE_BUDGET, 'Server unavailable after the one request');

    // The server answers again: the same window fills in by itself.
    await relay.restore();
    await expect(trackModal.unreachableNotice).toHaveCount(0, { timeout: 15_000 });
    await expect(trackModal.title).toContainText(never);
    await expect(trackModal.trackRows.first()).toBeVisible();
    expect(loads, 'no reload').toBe(0);
  } finally {
    await relay.restore();
    relay.close();
  }
});

// A page's `load` waits for its pictures. A kept page asked the silent server again for a picture the
// browser's own cache no longer held, and stayed loading until the browser gave the request up after minutes.
// The artist's one album makes this page ask for two pictures without a version: its cover and the icon.
const ONE_ALBUM = { artist: 'Album Haven Last.fm Fixture', album: 'Signed Scrobble Journey' };
const PAGE_ICON = '/static/images/cover-lookup-notification-icon-offwhite.png';
// Longer than the 10 s after which the worker gives up a script it never kept, far below those minutes.
const LOAD_WAIT_MS = 15_000;
const coversOf = paths => paths.filter(path => path.startsWith('/cover/')).map(path => path.slice('/cover/'.length));

test('FTC-IAR-W31 when the server holds every connection open and the browser has dropped its cached files, the saved library finishes loading, its icon answered by the copy', {
  tag: ['@area:gallery-search', '@runner-exclusive'],
}, async ({ page, galleryActions }, testInfo) => {
  const address = `${LIBRARY_PATH}?artist=${encodeURIComponent(ONE_ALBUM.artist)}`;
  const relay = await startNetworkRelay(Number(new URL(testInfo.project.use.baseURL).port));
  try {
    await primeCopy(page, galleryActions, relay.origin);
    const firstVisit = recordPictures(page);
    await galleryActions.goto(`${relay.origin}${address}`);
    await galleryActions.waitForGalleryReady();
    await expect.poll(async () => (await keptPages(page)).map(({ key }) => new URL(key, relay.origin).searchParams.get('artist')))
      .toContain(ONE_ALBUM.artist);
    await expect.poll(() => keptStaticPaths(page), 'the copy keeps the icon').toContain(PAGE_ICON);
    await expect.poll(() => coversOf(firstVisit.asked()).length, 'the page asks for its covers').toBeGreaterThan(0);
    const covers = coversOf(firstVisit.asked());
    await expect.poll(() => keptCoverReferences(page), 'the copy keeps them').toEqual(expect.arrayContaining(covers));

    await clearBrowserHttpCache(page);
    await relay.hang();
    const tab = await page.context().newPage();
    const pictures = recordPictures(tab);
    const library = new GalleryActions(new GalleryPage(tab, testInfo));
    await tab.goto(`${relay.origin}${address}`, { waitUntil: 'commit' });

    await expect(library.galleryPage.appCopyMarker).toHaveAttribute('content', 'cache');
    await expect(library.galleryPage.appCopyOfflineNotice).toBeVisible();
    await expect.poll(() => visibleAlbumNames(library.galleryPage)).toEqual([ONE_ALBUM.album]);

    // The cover counted here is the gallery's full-size art preload: the card's own picture is fetched, not an image
    // request. It leaves 250 ms or more after the card is drawn, so it may follow `load`; both share one wait.
    const waitEndsAt = Date.now() + LOAD_WAIT_MS;
    const loaded = await tab.waitForLoadState('load', { timeout: LOAD_WAIT_MS }).then(() => true, () => false);
    const settled = await expect.poll(() => coversOf(pictures.asked()).length > 0 && pictures.waiting().length === 0, {
      timeout: Math.max(1, waitEndsAt - Date.now()), intervals: [100],
    }).toBe(true).then(() => true, () => false); // Kept in the record; the checks below say what is missing.
    const record = { asked: pictures.asked(), loaded, settled, waiting: pictures.waiting() };
    await testInfo.attach('pictures.json', { body: JSON.stringify(record, null, 2), contentType: 'application/json' });
    expect(record.asked, 'the page asks for its icon').toContain(PAGE_ICON);
    expect(coversOf(record.asked).length, 'and for a cover').toBeGreaterThan(0);
    expect(covers, 'of those the copy keeps').toEqual(expect.arrayContaining(coversOf(record.asked)));
    expect({ loaded, waiting: record.waiting }, 'the page finishes loading with no picture still waiting').toEqual({ loaded: true, waiting: [] });
  } finally {
    await relay.restore();
    relay.close();
  }
});
