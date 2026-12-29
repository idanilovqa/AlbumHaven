import { expect, test } from '../support/baseFixtures.js';
import { waysThatScrollGallery } from '../helpers/galleryBehindOverlay.js';

const ONE_ALBUM = 'The Transatlantic Demos';

test.use({
  // The gallery's scroll bar must be there: its room is what a change of width would come from.
  launchOptions: async ({ launchOptions }, use) => use({ ...launchOptions, ignoreDefaultArgs: ['--hide-scrollbars'] }),
});

test('FTC-MBID-075 the gallery behind Album Details, Settings, Edit Tags, Cover Look Up, Loose Tracks, a full-size cover or a confirmation is not scrolled by wheel, touch, keys or a turn begun before, keeps its place and width, and scrolls again once the last one is closed', { tag: '@area:gallery-search' }, async ({
  artistPageSettingsActions,
  coverLookupActions,
  galleryActions,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  testArtifacts,
  trackModalActions,
}) => {
  test.setTimeout(300_000);
  const { trackModal } = trackModalActions;
  const { tagEditor } = tagEditorActions;
  const { modal: coverLookup } = coverLookupActions.coverLookup;
  const { modal: settings } = settingsModalAppBarActions.settingsModalAppBar;
  const { nonAlbumTracksModal: looseTracks } = artistPageSettingsActions.artistPageSettings;
  const { dialog: albumDetails } = trackModal;
  const { galleryPage } = galleryActions;
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const moved = {};
  let before = null;

  const settled = async () => {
    await galleryActions.readSettledGalleryTopAlbum();
    return galleryPage.readGalleryBehind();
  };
  const scrollToMiddle = async () => {
    await galleryActions.scrollGalleryBy(700);
    await expect.poll(async () => (await settled()).top, 'the gallery is scrolled down').toBeGreaterThan(300);
    before = await settled();
    expect(before.below, 'and could be scrolled further').toBeGreaterThan(300);
    expect(before.bar, 'the gallery shows its scroll bar').toBeGreaterThan(0);
  };
  // Every way is tried before anything is judged, so one run names all that scrolled the gallery.
  const expectStill = async (name, overlay, options = {}) => {
    await expect(overlay).toBeVisible();
    const there = await galleryPage.readGalleryBehind(overlay);
    expect.soft(there.barCovered, `${name}: it covers the gallery's scroll bar`).toBe(true);
    expect.soft({ width: there.width, card: there.card }, `${name}: the gallery's width and its first card's`).toEqual({ width: before.width, card: before.card });
    moved[name] = await waysThatScrollGallery(galleryPage, { overlay, ...options });
    expect.soft(moved[name], `${name}: ways that scrolled the gallery behind it, in pixels`).toEqual({});
    await expect(overlay).toBeVisible();
  };
  const expectBack = async (name) => {
    const { top, width, card, bar } = await settled();
    expect.soft({ top, width, card, bar }, `${name} closed: the gallery stands where it was, as wide as it was`)
      .toEqual({ top: before.top, width: before.width, card: before.card, bar: before.bar });
  };

  await stepLogger.step('With nothing open, the wheel and a finger scroll the gallery', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    await galleryActions.goto('/?surface=albums&all_artists=1');
    await galleryActions.waitForGalleryReady();
    await scrollToMiddle();
    expect(Object.keys(await waysThatScrollGallery(galleryPage)), 'ways that scroll the open gallery').toEqual(expect.arrayContaining([
      'wheel over the middle, past the end of what scrolls there', 'a finger pulled up',
    ]));
    await galleryActions.goto('/?surface=albums&all_artists=1');
    await galleryActions.waitForGalleryReady();
    await scrollToMiddle();
  });

  await stepLogger.step('Album Details, and over it the full-size cover and Cover Look Up, each closed again', async () => {
    await galleryActions.clickFirstAlbumDetailsInView();
    await trackModalActions.waitForInteractiveSummary();
    await expectStill('Album Details', albumDetails);
    await trackModalActions.openCoverLightbox();
    // One finger on the cover is the cover's own gesture.
    await expectStill('full-size cover', trackModal.lightbox, { touch: false });
    await trackModalActions.closeCoverLightbox();
    await expectStill('Album Details after the full-size cover', albumDetails);
    await trackModalActions.openCoverLookup();
    await expectStill('Cover Look Up', coverLookup);
    await coverLookupActions.closeModal();
    await expectStill('Album Details after Cover Look Up', albumDetails);
  });

  await stepLogger.step('Edit Tags over Album Details, and its confirmation, cancelled', async () => {
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen();
    await expectStill('Edit Tags', tagEditor.overlay);
    await tagEditor.albumNameInput.fill('A title that is not saved');
    await tagEditor.applyButton.click();
    await expectStill('confirmation', tagEditor.confirmOverlay);
    await tagEditor.confirmCancelButton.click();
    await expect(tagEditor.confirmOverlay).toBeHidden();
    await expectStill('Edit Tags after its confirmation', tagEditor.overlay);
    await tagEditorActions.close();
    await trackModalActions.closeIfOpen();
    await expectBack('Album Details and Edit Tags');
  });

  await stepLogger.step('Settings', async () => {
    await settingsModalAppBarActions.openSettings();
    await expectStill('Settings', settings);
    await settingsModalAppBarActions.closeSettings();
    await expectBack('Settings');
  });

  await stepLogger.step('A wheel turn that began over the gallery goes on after the click that opens Album Details', async () => {
    const { box } = await galleryActions.firstAlbumDetailsInView();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.wheel(0, 4);
    await page.mouse.down();
    await page.mouse.up();
    // The turn never pauses, and the pointer never moves: the browser keeps giving it to what it began over.
    for (let turn = 0; turn < 60 && !(await albumDetails.isVisible()); turn += 1) await page.mouse.wheel(0, 2);
    await expect(albumDetails).toBeVisible();
    const opened = await galleryPage.readGalleryBehind();
    for (let turn = 0; turn < 12; turn += 1) await page.mouse.wheel(0, 120);
    await page.waitForTimeout(400);
    const by = Math.round((await galleryPage.readGalleryBehind()).top - opened.top);
    moved['a wheel turn begun before'] = by;
    // The small turns before the window was there may still be running out.
    expect.soft(Math.abs(by), 'pixels the gallery moved by a wheel turn begun before Album Details opened').toBeLessThanOrEqual(8);
    await trackModalActions.close();
  });

  await stepLogger.step('With all of them closed, the wheel scrolls the gallery again', async () => {
    before = await settled();
    await galleryActions.scrollGalleryBy(-200);
    await expect.poll(async () => (await settled()).top, 'the gallery follows the wheel').toBeLessThan(before.top);
  });

  await stepLogger.step('A gallery too short to scroll, without a scroll bar, keeps its width as well', async () => {
    await searchToolbarActions.search(ONE_ALBUM);
    await searchToolbarActions.waitForQuery(ONE_ALBUM);
    await galleryActions.waitForGalleryReady();
    before = await settled();
    expect(before.bar, 'the short gallery has no scroll bar').toBe(0);
    await galleryActions.clickFirstAlbumDetailsInView();
    await trackModalActions.waitForInteractiveSummary();
    await expectStill('Album Details over a short gallery', albumDetails);
    await trackModalActions.close();
    await expectBack('Album Details over a short gallery');
  });

  await stepLogger.step('Loose Tracks', async () => {
    await galleryActions.goto('/?surface=albums&all_artists=1');
    await galleryActions.waitForGalleryReady();
    await artistPageSettingsActions.revealLibraryWideNonAlbumTracksButton();
    await scrollToMiddle();
    await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
    await expectStill('Loose Tracks', looseTracks);
    await artistPageSettingsActions.closeNonAlbumTracks();
    await expectBack('Loose Tracks');
  });

  testArtifacts.queueJsonAttachment('what-scrolled-the-gallery', moved);
  console.log(`[gallery-behind-overlays] ${JSON.stringify(moved)}`);
  expect(errors).toEqual([]);
});
