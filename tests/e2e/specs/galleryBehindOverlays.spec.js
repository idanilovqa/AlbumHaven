import { expect, test } from '../support/baseFixtures.js';
import { pullFingerUp, waysThatScrollGallery } from '../helpers/galleryBehindOverlay.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { UtilityAppearanceTab } from '../poms/utilityAppearanceTab.js';

const ONE_ALBUM_ARTIST = 'Album Haven Last.fm Fixture';
const PLAYABLE_ALBUM = 'Signed Scrobble Journey';
const LONG_ALBUM = { artist: 'Neal Morse', name: 'The Transatlantic Demos' };

test.use({
  // The gallery's scroll bar must be there: its room is what a change of width would come from.
  launchOptions: async ({ launchOptions }, use) => use({ ...launchOptions, ignoreDefaultArgs: ['--hide-scrollbars'] }),
});

test('FTC-MBID-075 the gallery behind Album Details, Settings, Edit Tags, Cover Look Up, Loose Tracks, a full-size cover or a confirmation is not scrolled by wheel, touch, keys or a turn begun before, keeps its place and width, and scrolls again once the last one is closed', { tag: '@area:gallery-search' }, async ({
  artistPageSettingsActions,
  coverLookupActions,
  galleryActions,
  page,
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
    await galleryActions.goto(`/albums?artist=${encodeURIComponent(ONE_ALBUM_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    before = await settled();
    expect.soft(before.bar, 'the short gallery has no scroll bar').toBe(0);
    await galleryActions.clickFirstAlbumDetailsInView();
    await trackModalActions.waitForInteractiveSummary();
    await expectStill('Album Details over a short gallery', albumDetails);
    await trackModalActions.close();
    await expectBack('Album Details over a short gallery');
  });

  await stepLogger.step('On a phone, a finger on Album Details or on Settings does not move the gallery behind, and Back finds it at its place', async () => {
    const mobile = new MobileLayoutPage(page);
    await page.setViewportSize({ width: 390, height: 844 });
    await galleryActions.goto('/?surface=albums&all_artists=1');
    await galleryActions.waitForGalleryReady();
    await galleryActions.scrollGalleryBy(1500);
    await expect.poll(async () => (await galleryActions.readSettledGalleryTopAlbum()).scrollTop).toBeGreaterThan(700);
    const finger = { x: 195, y: 520 };
    await pullFingerUp(page, finger);
    const place = await galleryActions.readSettledGalleryTopAlbum();
    for (const [name, shown, open] of [
      ['Album Details', galleryPage.phoneAlbumPage, () => galleryActions.clickFirstAlbumDetailsInView()],
      ['Settings', mobile.utilitiesPage, () => mobile.openSettings()],
    ]) {
      await open();
      await expect(shown).toBeVisible();
      const behind = await galleryPage.readScrollTop();
      for (let pull = 0; pull < 3; pull += 1) await pullFingerUp(page, finger);
      await page.waitForTimeout(400);
      expect.soft(await galleryPage.readScrollTop(), `${name}: the gallery behind, after a finger on it`).toBe(behind);
      await mobile.backButton.click();
      await expect(shown).toBeHidden();
      const after = await galleryActions.readSettledGalleryTopAlbum();
      expect.soft({ shown: after.shown, key: after.key }, `Back from ${name}: the album at the gallery's top`).toEqual({ shown: true, key: place.key });
      expect.soft(Math.abs(after.offset - place.offset), `Back from ${name}: pixels between its top and where it was`).toBeLessThanOrEqual(2);
    }
  });

  await stepLogger.step('On a phone, a confirmation over Settings leaves no open-window mark on the page', async () => {
    const mobile = new MobileLayoutPage(page);
    const appearance = new UtilityAppearanceTab(page);
    const { appConfirmDialog } = appearance;
    await mobile.openSettings();
    await mobile.selectUtility('appearance');
    await mobile.customAppearance.click();
    await appearance.paletteButton('paper').click();
    for (const answer of ['cancelButton', 'acceptButton']) {
      await mobile.backButton.click();
      await expect(appConfirmDialog.overlay).toBeVisible();
      await appConfirmDialog[answer].click();
      await expect(appConfirmDialog.overlay).toBeHidden();
      await expect.soft(galleryPage.pageMarkedWithWindow, `the mark, after the confirmation's ${answer}`).toHaveCount(0);
    }
    await expect(mobile.utilitiesPage).toBeHidden();
    await page.setViewportSize({ width: 1400, height: 760 });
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

test('FTC-MBID-076 a window that opens takes the keyboard: Tab goes round between it and the player, Page Down and the arrows scroll it, Space plays, and closing it gives the focus back to the card without moving the gallery', { tag: '@area:gallery-search' }, async ({
  artistPageSettingsActions,
  coverLookupActions,
  galleryActions,
  globalPlayerActions,
  page,
  playbackEvidence,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  testArtifacts,
  trackModalActions,
}) => {
  test.setTimeout(300_000);
  const { dialog: albumDetails } = trackModalActions.trackModal;
  const { tagEditor } = tagEditorActions;
  const { galleryPage } = galleryActions;
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const walked = {};
  const focus = () => galleryPage.readKeyboardFocus();
  const galleryTop = async () => (await galleryPage.readGalleryBehind()).top;

  // Every press is made before anything is judged, so one run names every place Tab went to.
  const expectRound = async (name, id, { playerToo = true } = {}) => {
    const top = await galleryTop();
    const visited = {};
    const outside = [];
    let furthest = 0;
    let held = (await focus()).element;
    for (const key of ['Tab', 'Shift+Tab']) {
      for (let press = 0; press < 24; press += 1) {
        await page.keyboard.press(key);
        const { area, element } = await focus();
        visited[area] = (visited[area] || 0) + 1;
        // What held the focus before the press names the control a stray press left.
        if (area !== id && !(playerToo && area === 'player')) outside.push(`${key} ${press + 1}: ${area}, ${element}, after ${held}`);
        held = element;
        furthest = Math.max(furthest, Math.abs(await galleryTop() - top));
      }
    }
    walked[name] = { visited, furthest: Math.round(furthest) };
    expect.soft(outside, `${name}: places Tab went to outside it and the player`).toEqual([]);
    expect.soft(visited[id], `${name}: presses that stopped in it`).toBeGreaterThan(0);
    expect.soft(walked[name].furthest, `${name}: pixels the gallery moved by Tab`).toBe(0);
  };
  // Softly, so one run names all that is wrong.
  const expectFocus = (what, wanted, message) => expect.configure({ soft: true })
    .poll(async () => (await focus())[what], { message, timeout: 3000 }).toBe(wanted);
  const expectOnWindow = async (name, id) => {
    await expectFocus('area', id, `${name}: it has the focus`);
    const { onWindow, outline } = await focus();
    expect.soft({ onWindow, outline }, `${name}: the window itself has it, and nothing shows it`).toEqual({ onWindow: true, outline: 'none' });
  };
  const openGallery = async (address, by) => {
    await galleryActions.goto(address);
    await galleryActions.waitForGalleryReady();
    await galleryActions.scrollGalleryBy(by);
    await galleryActions.readSettledGalleryTopAlbum();
  };

  await stepLogger.step('Album Details takes the focus, Tab stays in it and the player, and closing gives it back to the card', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    for (const [name, close] of [['the close button', () => trackModalActions.close()], ['Escape', () => trackModalActions.closeForegroundWithEscape()]]) {
      await openGallery('/?surface=albums&all_artists=1', 700);
      const top = await galleryTop();
      expect(top).toBeGreaterThan(300);
      const index = await galleryActions.clickFirstAlbumDetailsInView();
      const card = await galleryPage.readAlbumCardKeyAt(index);
      await trackModalActions.waitForInteractiveSummary();
      await expectOnWindow('Album Details', 'track-modal');
      await expectRound(`Album Details, closed by ${name}`, 'track-modal');
      await close();
      await expectFocus('card', card, `the card has the focus after ${name}`);
      expect.soft(await galleryTop(), `the gallery's place after ${name}`).toBe(top);
    }
    expect.soft(Object.values(walked).some(({ visited }) => visited.player > 0), 'the player was reached').toBe(true);
  });

  await stepLogger.step('Page Down, End, Home and the arrows scroll the songs of Album Details', async () => {
    await page.setViewportSize({ width: 1400, height: 560 });
    await galleryActions.goto(`/albums?artist=${encodeURIComponent(LONG_ALBUM.artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.clickAlbumDetailsByAlbumName(LONG_ALBUM.name);
    await trackModalActions.waitForInteractiveSummary();
    await expectOnWindow('Album Details', 'track-modal');
    const top = await galleryTop();
    expect.soft((await focus()).scrollable, 'its songs are longer than the window').toBeGreaterThan(40);
    const places = {};
    for (const key of ['ArrowDown', 'End', 'Home', 'PageDown']) {
      await page.keyboard.press(key);
      await page.waitForTimeout(400);
      places[key] = (await focus()).scrolled;
    }
    walked['Album Details scrolled to'] = places;
    expect.soft([places.ArrowDown > 0, places.End > places.ArrowDown, places.Home === 0, places.PageDown > places.ArrowDown], `the songs after each key: ${JSON.stringify(places)}`).toEqual([true, true, true, true]);
    expect.soft(await galleryTop(), 'the gallery behind').toBe(top);
  });

  await stepLogger.step('A window over Album Details has the round for itself, and closing it gives the focus back to Album Details', async () => {
    const expectBelow = name => expectFocus('area', 'track-modal', `${name} closed: Album Details has the focus`);
    await trackModalActions.openCoverLightbox();
    await expectRound('full-size cover', 'image-lightbox', { playerToo: false });
    await trackModalActions.closeCoverLightbox();
    await expectBelow('full-size cover');
    await trackModalActions.openCoverLookup();
    await expectRound('Cover Look Up', 'cover-lookup-modal');
    await coverLookupActions.closeModal();
    await expectBelow('Cover Look Up');
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen();
    await expectRound('Edit Tags', 'tag-editor-modal');
    await tagEditor.albumNameInput.fill('A title that is not saved');
    await tagEditor.applyButton.click();
    await expect(tagEditor.confirmOverlay).toBeVisible();
    await expectRound('confirmation', 'tag-edit-confirm-modal');
    await tagEditor.confirmCancelButton.click();
    await expect(tagEditor.confirmOverlay).toBeHidden();
    await expectFocus('area', 'tag-editor-modal', 'confirmation closed: Edit Tags has the focus');
    await tagEditorActions.close();
    await expectBelow('Edit Tags');
    await trackModalActions.closeIfOpen();
  });

  await stepLogger.step('Settings and Loose Tracks', async () => {
    await page.setViewportSize({ width: 1400, height: 760 });
    await openGallery('/?surface=albums&all_artists=1', 700);
    await settingsModalAppBarActions.openSettings();
    await expectOnWindow('Settings', 'utility-modal');
    await expectRound('Settings', 'utility-modal');
    await settingsModalAppBarActions.closeSettings();
    await artistPageSettingsActions.revealLibraryWideNonAlbumTracksButton();
    await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
    await expectOnWindow('Loose Tracks', 'non-album-modal');
    await expectRound('Loose Tracks', 'non-album-modal');
    await artistPageSettingsActions.closeNonAlbumTracks();
  });

  testArtifacts.queueJsonAttachment('where-tab-went', walked);
  console.log(`[window-focus] ${JSON.stringify(walked)}`);

  // The song is heard, not only shown as playing: its sound reaches the output after the mark.
  let playedPath = '';
  const expectHeardSince = async (mark, when) => {
    const heard = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: playedPath });
    expect(heard.nonZeroSamples, `${when}: sound that is not silence`).toBeGreaterThan(0);
    expect(heard.renderedFrameDelta, `${when}: frames played`).toBeGreaterThan(0);
  };

  await stepLogger.step('Space with the focus on the window pauses and plays, and presses nothing', async () => {
    await galleryActions.goto(`/albums?artist=${encodeURIComponent(ONE_ALBUM_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.clickAlbumDetailsByAlbumName(PLAYABLE_ALBUM);
    await trackModalActions.waitForInteractiveSummary();
    playedPath = (await trackModalActions.playTrackAt(0)).path;
    await globalPlayerActions.waitForPlaybackState({ paused: false });
    await trackModalActions.close();
    await galleryActions.clickAlbumDetailsByAlbumName(PLAYABLE_ALBUM);
    await trackModalActions.waitForInteractiveSummary();
    await expectOnWindow('Album Details before Space', 'track-modal');
    for (const paused of [true, false, true, false]) {
      const mark = await playbackEvidence.playbackMark();
      await page.keyboard.press('Space');
      await globalPlayerActions.waitForPlaybackState({ paused }, { timeout: 10_000 });
      await expect(albumDetails).toBeVisible();
      await expectFocus('area', 'track-modal', 'Space leaves the focus on the window');
      if (!paused) await expectHeardSince(mark, 'after Space played it again');
    }
  });

  await stepLogger.step('Space in a text field writes a space there and leaves the song playing', async () => {
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen();
    const mark = await playbackEvidence.playbackMark();
    await tagEditor.albumNameInput.fill('Two');
    await tagEditor.albumNameInput.press('End');
    await page.keyboard.press('Space');
    await page.keyboard.type('words');
    await expect(tagEditor.albumNameInput).toHaveValue('Two words');
    await expect(tagEditor.albumNameInput).toBeFocused();
    await globalPlayerActions.waitForPlaybackState({ paused: false });
    await expectHeardSince(mark, 'while a space was typed');
    await tagEditorActions.close();
    await expectFocus('area', 'track-modal', 'Edit Tags closed: Album Details has the focus');
  });

  await stepLogger.step('Space on a focused button pauses and plays, and does not press that button', async () => {
    // The action keeps the focus on Close and the window loaded after each press: a pressed Close would have shut it.
    await trackModalActions.pressSpaceOnFocusedCloseControl({
      afterSpace: () => globalPlayerActions.waitForPlaybackState({ paused: true }),
    });
    await expect(albumDetails).toBeVisible();
    const mark = await playbackEvidence.playbackMark();
    await trackModalActions.pressSpaceOnFocusedCloseControl({
      afterSpace: () => globalPlayerActions.waitForPlaybackState({ paused: false }),
    });
    await expect(albumDetails).toBeVisible();
    await expectHeardSince(mark, 'after Space on Close played again');
  });
  expect(errors).toEqual([]);
});
