// Instant return behind a server that takes every connection and answers none (FTC-IAR-W26): what
// was seen opens from the device after the short wait, as instant return always has; what was never
// seen says Server unavailable at the 10 s no-answer verdict, never Offline, since the device keeps
// its network (owner, 2026-12-06), and loads again by itself. Through the real UI, with the app's service worker allowed and the real server,
// reached through a real relay that holds every connection as a tunnel does for its stopped server.
import { expect, test } from '../support/baseFixtures.js';
import { defineTimingBudget, expectTimingBudget } from '../helpers/timingBudget.js';
import {
  albumNeverRequested, keptDataKeys, primeCopy, requestedAlbumKeys,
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
