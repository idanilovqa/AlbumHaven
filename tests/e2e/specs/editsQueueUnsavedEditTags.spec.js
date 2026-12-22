import { expect, test } from '../support/baseFixtures.js';
import { readGeneratedMp3TagSnapshots } from '../helpers/physicalTagHelpers.js';

// An Edit Tags save the server never answered is a data correction not yet written, and the user's own edit:
// Settings → Edits Queue lists it in its field's kind (a Genre under Other tags) like any applied change, marked
// "Manual edit", and the next write (Write to files) sends it again, even with MusicBrainz file writing turned off
// on the server.
const FIXTURE_ARTIST = 'E2E Rarity Artist';
const FIXTURE_ALBUM = 'Two Track Rarity Fixture';
const FIXTURE_YEAR = '2026';
const ARTIST_VIEW_URL = `/?surface=albums&artist=${encodeURIComponent(FIXTURE_ARTIST)}`;
const KEPT_GENRE = 'Kept Until Written';
const SAVE_PATH = '/utilities/edit-tags';
const STATUS_PATH = '/utilities/edit-tags/requests/status';
// The device checks a kept save after 2 s, then 4, 8, 16 and 32 s, then every 60 s (pending-tag-edits.js): after
// its fifth check the next is a minute away, so a resend within RESEND_AFTER_CLICK_MS of the click is the click's.
const CHECKS_BEFORE_A_MINUTE_APART = 5;
const RESEND_AFTER_CLICK_MS = 1500;

test('FTC-TAGS-072 an Edit Tags save with no server answer is listed in the Edits Queue as an applied Manual edit, and Write to files writes it', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  galleryActions,
  page,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
  utilityEditsQueueActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(240_000);
  const genres = async () => (await readGeneratedMp3TagSnapshots({ artist: FIXTURE_ARTIST, album: FIXTURE_ALBUM }))
    .map((snapshot) => snapshot.frames.TCON || []);
  const before = await genres();
  expect(before).toHaveLength(2);
  expect(before.flat()).not.toContain(KEPT_GENRE);
  const isPost = (pathname) => (request) => request.method() === 'POST' && new URL(request.url()).pathname === pathname;
  // The device's checks of its kept save, answered or not.
  let checks = 0;
  const countCheck = (request) => { if (isPost(STATUS_PATH)(request)) checks += 1; };
  page.on('requestfinished', countCheck);
  page.on('requestfailed', countCheck);

  await stepLogger.step('Save a new Genre on both tracks with the device off the network: the save is kept on it', async () => {
    await galleryActions.goto(ARTIST_VIEW_URL);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: FIXTURE_ARTIST, album: FIXTURE_ALBUM, year: FIXTURE_YEAR });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setGenre(KEPT_GENRE);
    await tagEditorActions.applyWithoutServerAnswer({ beforeConfirm: () => page.context().setOffline(true) });
    await trackModalActions.close();
    await expect.poll(() => checks, { timeout: 90_000, message: 'the device checks its kept save, less and less often' })
      .toBeGreaterThanOrEqual(CHECKS_BEFORE_A_MINUTE_APART);
    await page.context().setOffline(false);
    expect(await genres(), 'nothing reached the files').toEqual(before);
  });

  await stepLogger.step('Settings → Edits Queue lists the save under Other tags as an applied Manual edit with Undo', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    const rows = await utilityEditsQueueActions.expectUnsavedSaveListed({
      kind: 'other_tags', artist: FIXTURE_ARTIST, album: FIXTURE_ALBUM, field: 'Genre', to: KEPT_GENRE,
    });
    expect(rows.join(' '), 'tracks are named by place and title, never by file path').not.toMatch(/\.mp3|[\\/]/u);
  });

  await stepLogger.step('Write to files sends the save again at once; both files carry the Genre and the rows leave', async () => {
    const resent = page.waitForRequest(isPost(SAVE_PATH));
    const clickedAt = Date.now();
    await utilityEditsQueueActions.writeToFiles();
    const request = await resent;
    expect(Date.now() - clickedAt, 'sent by the click, not by the device\'s next check').toBeLessThan(RESEND_AFTER_CLICK_MS);
    const response = await request.response();
    expect(response.ok()).toBe(true);
    expect((await response.json()).ok).toBe(true);
    await expect.poll(genres, { timeout: 60_000 }).toEqual([[KEPT_GENRE], [KEPT_GENRE]]);
    await utilityEditsQueueActions.expectNoUnsavedSaves({ timeout: 60_000 });
  });
});
