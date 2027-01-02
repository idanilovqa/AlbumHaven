// MusicBrainz Delivery 2, tag warnings, through the real UI: Edit Tags measured against the album's matched
// MusicBrainz release (rows 4–6: the hint under a field, the difference panel, the footer note), Apply on an edit
// that no longer matches it (rows 7–8: Cancel, Save, keep match, Save & unlink), and a rename to a title the band has
// nowhere (row 11), which with rows 7–8 is one dialog. The classifier's own thresholds are covered at unit level
// (tests/py/test_musicbrainz_tag_warnings.py, tests/js/runtime/tag-warnings*.test.js), not here.
import { expect, test } from '../support/baseFixtures.js';
import { readGeneratedMp3TagSnapshots } from '../helpers/physicalTagHelpers.js';
import { readMatchAndExceptions, TAG_WARNINGS } from '../helpers/musicbrainzTagWarningsFixture.js';

// Each case's match is seeded before its app starts (musicbrainzIdentityFixture.js --case, TAG_WARNING_CASES).
const { artist: ARTIST, album: ALBUM, differingAlbum: DIFFERING_ALBUM, unmatchedAlbum: UNMATCHED_ALBUM,
  year: YEAR } = TAG_WARNINGS;
const TRACKS = 18;
const RELEASE = `${ARTIST} – ${ALBUM} (${YEAR})`;

async function openEditor({ galleryActions, tagEditorActions, trackModalActions }, album = ALBUM) {
  await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
  await galleryActions.waitForGalleryReady();
  await tagEditorActions.openForAlbum({ artist: ARTIST, album, year: YEAR, expectedTrackCount: TRACKS,
    galleryActions, trackModalActions });
  // Rows 7-8 and 11 ask only for an album-wide edit: every track is selected.
  await tagEditorActions.selectAllTracks();
  return tagEditorActions.tagEditor;
}

// The album's files, each with its album and album artist frames.
async function fileTags(album) {
  const snapshots = await readGeneratedMp3TagSnapshots({ artist: ARTIST, album, allowedProfiles: ['functional-core'] });
  return snapshots.map(({ frames }) => ({ album: frames.TALB?.[0], albumArtist: frames.TPE2?.[0] }));
}

// Unlink removes the album's match and records no exception. The look up it starts may already have run and,
// with no provider match in the fixture, recorded the album as unresolved: either way it is matched to nothing.
function expectUnlinked({ match, exceptions }) {
  expect([null, 'unresolved']).toContain(match);
  expect(exceptions).toEqual([]);
}

function everyFile(tags, expected) {
  expect(tags).toHaveLength(TRACKS);
  expect(new Set(tags.map((tag) => JSON.stringify(tag)))).toEqual(new Set([JSON.stringify(expected)]));
}

test('FTC-MBTW-001 Edit Tags hints a near spelling under its field, lists a big difference in one panel, and explains an opened difference in the footer', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(180_000);
  const actors = { galleryActions, tagEditorActions, trackModalActions };
  const editor = await openEditor(actors);

  await stepLogger.step('Row 6 negative: an album that matches its release opens with no glow, hint or note', async () => {
    await expect(editor.glowingFields).toHaveCount(0);
    await expect(editor.musicbrainzHints).toHaveCount(0);
    await expect(editor.musicbrainzNote).toBeHidden();
  });

  await stepLogger.step('Row 4: a near spelling of the album glows and offers "MusicBrainz: <title> (Use this)"', async () => {
    await editor.albumNameInput.fill('Rating Absnet');
    await expect(editor.albumNameInput).toHaveClass(/ui-field-warning-glow/u);
    const hint = editor.musicbrainzHintFor('album');
    await expect(hint).toHaveText(`MusicBrainz: ${ALBUM} (Use this)`);
    await expect(editor.musicbrainzHintIconFor('album')).toBeVisible();
    await expect(editor.musicbrainzPanel).toHaveCount(0);
    await editor.musicbrainzUseThis('album').click();
    await expect(editor.albumNameInput).toHaveValue(ALBUM);
    await expect(editor.glowingFields).toHaveCount(0);
    await expect(editor.musicbrainzHints).toHaveCount(0);
  });

  await stepLogger.step('Row 4: an album artist one letter away gets the same hint line', async () => {
    await editor.albumArtistInput.fill('Album Rating Contrct');
    await expect(editor.albumArtistInput).toHaveClass(/ui-field-warning-glow/u);
    await expect(editor.musicbrainzHintFor('album_artist')).toHaveText(`MusicBrainz: ${ARTIST} (Use this)`);
    await editor.musicbrainzUseThis('album_artist').click();
    await expect(editor.albumArtistInput).toHaveValue(ARTIST);
    await expect(editor.glowingFields).toHaveCount(0);
  });

  await stepLogger.step('Row 4: a track title is measured against its own track on the release', async () => {
    await tagEditorActions.selectTrackByFilename('05 - Track 5.mp3');
    await editor.trackNameInput.fill(`${ALBUM} Trak 5`);
    await expect(editor.musicbrainzHintFor('title')).toHaveText(`MusicBrainz: ${ALBUM} Track 5 (Use this)`);
    await editor.musicbrainzUseThis('title').click();
    await expect(editor.trackNameInput).toHaveValue(`${ALBUM} Track 5`);
    await expect(editor.glowingFields).toHaveCount(0);
    await tagEditorActions.selectAllTracks();
  });

  await stepLogger.step('Row 5: a big difference glows and is listed field by field; "Use this" restores that field only', async () => {
    await editor.albumArtistInput.fill('The Quillmere Collective');
    await editor.albumNameInput.fill('Rehearsal Room Sessions');
    await expect(editor.albumArtistInput).toHaveClass(/ui-field-warning-glow/u);
    await expect(editor.albumNameInput).toHaveClass(/ui-field-warning-glow/u);
    await expect(editor.musicbrainzPanel).toBeVisible();
    await expect(editor.musicbrainzPanel).toContainText('Tags differ significantly from MusicBrainz match');
    await expect(editor.musicbrainzPanelLines).toHaveText([
      `Album artist: MusicBrainz: ${ARTIST} (Use this)`,
      `Album: MusicBrainz: ${ALBUM} (Use this)`,
    ]);
    await expect(editor.musicbrainzHints).toHaveCount(0);
    await editor.musicbrainzUseThis('album').click();
    await expect(editor.albumNameInput).toHaveValue(ALBUM);
    await expect(editor.albumArtistInput).toHaveValue('The Quillmere Collective');
    await expect(editor.musicbrainzPanelLines).toHaveText([`Album artist: MusicBrainz: ${ARTIST} (Use this)`]);
    await editor.musicbrainzUseThis('album_artist').click();
    await expect(editor.musicbrainzPanel).toHaveCount(0);
    await expect(editor.glowingFields).toHaveCount(0);
  });
  await tagEditorActions.close();

  await stepLogger.step('Row 6: an album that opens already differing explains it once in the footer', async () => {
    await trackModalActions.close();
    const differing = await openEditor(actors, DIFFERING_ALBUM);
    await expect(differing.musicbrainzNote).toBeVisible();
    await expect(differing.musicbrainzNote).toHaveText(
      'Fields marked in yellow are shown corrected in your library. See Edits Queue → Data Correction.');
    await expect(differing.musicbrainzNote.getByRole('button', { name: 'Edits Queue → Data Correction' })).toBeVisible();
    await tagEditorActions.selectTrackByFilename('03 - Track 3.mp3');
    await expect(differing.trackNameInput).toHaveClass(/ui-field-warning-glow/u);
    await expect(differing.musicbrainzNote).toHaveCount(1);
    await tagEditorActions.close();
  });

  await stepLogger.step('Row 4 negative: an album without a MusicBrainz match shows no glow or line', async () => {
    await trackModalActions.close();
    const unmatched = await openEditor(actors, UNMATCHED_ALBUM);
    await unmatched.albumNameInput.fill('Rehearsal Room Sessions');
    await expect(unmatched.glowingFields).toHaveCount(0);
    await expect(unmatched.musicbrainzHints).toHaveCount(0);
    await expect(unmatched.musicbrainzPanel).toHaveCount(0);
    await tagEditorActions.close();
  });
});

test('FTC-MBTW-002 an album artist change that no longer matches MusicBrainz asks first: Cancel keeps the edit unsaved, Save, keep match writes it and keeps the match', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(240_000);
  const editor = await openEditor({ galleryActions, tagEditorActions, trackModalActions });
  const changed = 'The Quillmere Collective';

  await stepLogger.step('Row 7: Apply opens "This edit no longer matches MusicBrainz" with the release and the change', async () => {
    await tagEditorActions.setAlbumArtist(changed);
    await editor.applyButton.click();
    await expect(editor.musicbrainzConfirmDialog).toBeVisible();
    await expect(editor.musicbrainzConfirmDiffers).toContainText(`MusicBrainz: ${RELEASE}`);
    await expect(editor.musicbrainzConfirmDiffersLines).toHaveText([
      `Album artist: ${ARTIST}→${changed}`]);
    await expect(editor.musicbrainzConfirmDialog).toContainText('Are you sure to apply these tag edits?');
    await expect(editor.musicbrainzConfirmNo).toBeVisible();
    await expect(editor.musicbrainzConfirmContinue).toBeVisible();
    await expect(editor.musicbrainzConfirmUnlink).toBeVisible();
  });

  await stepLogger.step('Row 7.1: No goes back to the editor with the edit kept and writes nothing', async () => {
    await editor.musicbrainzConfirmNo.click();
    await expect(editor.confirmOverlay).toBeHidden();
    await expect(editor.dialog).toBeVisible();
    await expect(editor.albumArtistInput).toHaveValue(changed);
    everyFile(await fileTags(ALBUM), { album: ALBUM, albumArtist: ARTIST });
  });

  await stepLogger.step('Row 7.2: Save, keep match writes the tags; the match stays and the change is a tag exception', async () => {
    await tagEditorActions.applyAndWaitForSavedFiles({ confirmButton: editor.musicbrainzConfirmContinue });
    everyFile(await fileTags(ALBUM), { album: ALBUM, albumArtist: changed });
    const stored = await readMatchAndExceptions({ artist: changed, album: ALBUM });
    expect(stored).toEqual({ match: 'release', exceptions: [
      { field: 'album_artist', user_value: changed, musicbrainz_value: ARTIST }] });
  });

  await stepLogger.step('Row 8: Album Details shows the kept value alone, with no extra label', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(changed)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: changed, album: ALBUM, year: YEAR });
    await trackModalActions.waitForTitle(`${changed} • ${ALBUM} • ${YEAR}`);
    expect(await trackModalActions.readHeaderTags()).not.toContain('Your edit');
  });
});

test('FTC-MBTW-003 Save & unlink writes the album artist change, removes this album\'s match and starts its MusicBrainz look up', { tag: '@area:tag-edit' }, async ({
  coverLookupActions,
  galleryActions,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(240_000);
  const editor = await openEditor({ galleryActions, tagEditorActions, trackModalActions });
  const changed = 'The Quillmere Collective';

  await stepLogger.step('Row 7.3: Save & unlink writes the tags and records no tag exception', async () => {
    await tagEditorActions.setAlbumArtist(changed);
    // The message that the look up runs shows over the open Album Details, beside the save's own.
    await Promise.all([
      expect(coverLookupActions.coverLookup.musicBrainzAlbumLookupToast).toBeVisible({ timeout: 60000 }),
      tagEditorActions.applyAndWaitForSavedFiles({ confirmButton: editor.musicbrainzConfirmUnlink }),
    ]);
    everyFile(await fileTags(ALBUM), { album: ALBUM, albumArtist: changed });
    expectUnlinked(await readMatchAndExceptions({ artist: changed, album: ALBUM }));
  });

  await stepLogger.step('Row 7.3: the album\'s MusicBrainz look up has started: its card is in the notification drawer', async () => {
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await expect(coverLookupActions.coverLookup.musicBrainzLookupCard(ALBUM).root).toHaveCount(1);
    await coverLookupActions.closeDrawer();
  });

  await stepLogger.step('Row 7.3: the album stays under "Data Correction Needed" in Problematic Files until a match is picked', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.applySingleProblemFilter('Data Correction Needed');
    await utilityProblematicFilesActions.selectAlbumByTitle(ALBUM);
    const detail = utilityProblematicFilesActions.utilityProblematicFilesTab.mainBody.detail;
    await expect(detail).toContainText(
      'You unlinked this album from MusicBrainz, so no match is picked for it automatically. No match is suggested yet.');
    // Nothing is suggested yet, so there is nothing to pick here: another ID is pasted from the album's menu.
    await expect(detail.getByRole('radio')).toHaveCount(0);
    await expect(detail.getByRole('button', { name: 'Save', exact: true })).toHaveCount(0);
  });
});

test('FTC-MBTW-004 a rename to a title the band has nowhere that also leaves MusicBrainz asks once: No keeps it unsaved, a chosen suggestion turns Save anyway into Save', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(240_000);
  const known = TAG_WARNINGS.knownTitle;
  const editor = await openEditor({ galleryActions, tagEditorActions, trackModalActions });
  const wanted = 'Quillmere Hall Rehearsals';

  await stepLogger.step('Rows 7–8 + 11: one dialog lists the change against the match and the suggestions', async () => {
    await tagEditorActions.setAlbumName(wanted);
    await editor.applyButton.click();
    await expect(editor.newAlbumDialog).toBeVisible();
    await expect(editor.newAlbumDialog).toContainText(
      `No MusicBrainz or Discogs release of ${ARTIST} is titled “${wanted}”.`);
    await expect(editor.newAlbumDiffers).toHaveText([`Album: ${ALBUM}→${wanted}`]);
    await expect(editor.newAlbumSuggestions.filter({ hasText: known })).toHaveCount(1);
    await expect(editor.newAlbumActions.filter({ visible: true })).toHaveText(['No', 'Save anyway', 'Save anyway & Unlink']);
    await expect(editor.musicbrainzConfirmDialog).toBeHidden();
  });

  await stepLogger.step('No goes back to the editor with the rename kept and writes nothing', async () => {
    await editor.newAlbumOverlay.getByRole('button', { name: 'No', exact: true }).click();
    await expect(editor.newAlbumOverlay).toBeHidden();
    await expect(editor.albumNameInput).toHaveValue(wanted);
    everyFile(await fileTags(ALBUM), { album: ALBUM, albumArtist: ARTIST });
  });

  await stepLogger.step('Choosing a suggestion turns "Save anyway" into "Save", which saves that release\'s title', async () => {
    await editor.applyButton.click();
    await expect(editor.newAlbumDialog).toBeVisible();
    await editor.newAlbumSuggestions.filter({ hasText: known }).click();
    await expect(editor.newAlbumActions.filter({ visible: true })).toHaveText(['No', 'Save', 'Save anyway & Unlink']);
    await tagEditorActions.applyAndWaitForSavedFiles({
      alreadyApplied: true,
      confirmButton: editor.newAlbumOverlay.getByRole('button', { name: 'Save', exact: true }),
    });
    everyFile(await fileTags(ALBUM), { album: known, albumArtist: ARTIST });
    expect(await readMatchAndExceptions({ artist: ARTIST, album: known })).toEqual({ match: 'release', exceptions: [
      { field: 'album', user_value: known, musicbrainz_value: ALBUM }] });
  });
});

test('FTC-MBTW-005 "Save anyway & Unlink" in the one dialog saves the new title and removes this album\'s match', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(240_000);
  const editor = await openEditor({ galleryActions, tagEditorActions, trackModalActions });
  const wanted = 'Quillmere Hall Rehearsals';

  await stepLogger.step('Save anyway & Unlink writes the title and leaves the album without a match', async () => {
    await tagEditorActions.setAlbumName(wanted);
    await tagEditorActions.applyAndWaitForSavedFiles({
      confirmButton: editor.newAlbumOverlay.getByRole('button', { name: 'Save anyway & Unlink', exact: true }),
    });
    everyFile(await fileTags(ALBUM), { album: wanted, albumArtist: ARTIST });
    expectUnlinked(await readMatchAndExceptions({ artist: ARTIST, album: wanted }));
  });

  await stepLogger.step('Album Details shows the saved title', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: ARTIST, album: wanted, year: YEAR });
    await trackModalActions.waitForTitle(`${ARTIST} • ${wanted} • ${YEAR}`);
  });
});

test("FTC-MBTW-006 one song's new artist that no longer matches MusicBrainz asks first: Cancel writes nothing, Save, keep match writes that song alone and keeps the match", { tag: '@area:tag-edit' }, async ({
  galleryActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(240_000);
  const actors = { galleryActions, tagEditorActions, trackModalActions };
  const editor = await openEditor(actors);
  const changed = 'The Quillmere Collective';
  const songArtists = async () => (await readGeneratedMp3TagSnapshots({ artist: ARTIST, album: ALBUM,
    allowedProfiles: ['functional-core'] })).map(({ frames }) => frames.TPE1?.[0]);
  const before = await songArtists();

  await stepLogger.step('Apply on one song asks, with the release and that song\'s artist', async () => {
    await tagEditorActions.selectTrackByFilename('02 - Track 2.mp3');
    await tagEditorActions.setArtist(changed);
    await editor.applyButton.click();
    await expect(editor.musicbrainzConfirmDialog).toBeVisible();
    await expect(editor.musicbrainzConfirmDiffers).toContainText(`MusicBrainz: ${RELEASE}`);
    await expect(editor.musicbrainzConfirmDiffersLines).toHaveText([`Artist: ${ARTIST}→${changed}`]);
    await expect(editor.musicbrainzConfirmContinue).toBeVisible();
    await expect(editor.musicbrainzConfirmUnlink).toBeVisible();
  });

  await stepLogger.step('No goes back to the editor with the edit kept and writes nothing', async () => {
    await editor.musicbrainzConfirmNo.click();
    await expect(editor.confirmOverlay).toBeHidden();
    await expect(editor.artistInput).toHaveValue(changed);
    expect(await songArtists()).toEqual(before);
  });

  await stepLogger.step('Continue writes that song alone; the match stays and the change is a tag exception', async () => {
    await tagEditorActions.applyAndWaitForSavedFiles({ confirmButton: editor.musicbrainzConfirmContinue });
    const after = await songArtists();
    expect(after.filter((artist) => artist === changed)).toHaveLength(1);
    expect(after.filter((artist, place) => artist !== before[place])).toEqual([changed]);
    // The save stores the answer; the comparison that follows it in the background records the exception.
    await expect.poll(() => readMatchAndExceptions({ artist: ARTIST, album: ALBUM }), { timeout: 30_000 }).toEqual({
      match: 'release', exceptions: [{ field: 'artist', user_value: changed, musicbrainz_value: ARTIST }] });
  });
});

test("FTC-MBTW-007 Edit MusicBrainz ID is in the right-click menu of an album's card and of its page while no look up can run", { tag: '@area:album-details' }, async ({
  galleryActions,
  musicBrainzInfoActions,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(180_000);
  const { albumCard } = galleryActions.galleryPage;
  const openArtist = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
    await galleryActions.waitForGalleryReady();
  };
  await openArtist();

  for (const [album, label] of [[ALBUM, 'Edit MusicBrainz ID'], [UNMATCHED_ALBUM, 'Add MusicBrainz Release Group ID']]) {
    await stepLogger.step(`The card of ${album} offers "${label}", which opens MusicBrainz Info`, async () => {
      await galleryActions.openAlbumContextMenu(album);
      await expect(albumCard.contextMenuItem(label)).toBeVisible();
      await expect(albumCard.contextMenuItem('Search MusicBrainz for the album')).toHaveCount(0);
      await galleryActions.dismissAlbumContextMenu();
      await musicBrainzInfoActions.open(album, label);
      await musicBrainzInfoActions.closeDialog();
    });

    await stepLogger.step(`The page of ${album} offers it in the menu of its cover`, async () => {
      await galleryActions.selectAlbumDetailsByIdentity({ artist: ARTIST, album, year: YEAR });
      await trackModalActions.waitForTitle(`${ARTIST} • ${album} • ${YEAR}`);
      await trackModalActions.trackModal.mainCoverShell.click({ button: 'right' });
      await expect(albumCard.contextMenuItem(label)).toBeVisible();
      await albumCard.contextMenuItem(label).click();
      await expect(musicBrainzInfoActions.dialog.title).toHaveText('MusicBrainz Info');
      await musicBrainzInfoActions.closeDialog();
      await trackModalActions.close();
      await openArtist();
    });
  }
});

test('FTC-MBID-088 a matched album renamed to a name of its own is listed as named apart from its release; one renamed onto another album says so first, and that album lists a mixed track list with the songs marked', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  settingsModalAppBarActions,
  stepLogger,
  tagEditorActions,
  trackModalActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  const actors = { galleryActions, tagEditorActions, trackModalActions };
  const renamed = 'Quillmere Hall Rehearsals';
  const detail = utilityProblematicFilesActions.utilityProblematicFilesTab.mainBody.detail;
  const openListed = async (label, album) => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady();
    await utilityProblematicFilesActions.applySingleProblemFilter(label);
    await utilityProblematicFilesActions.selectAlbumByTitle(album);
  };
  const openDetails = async (album) => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: ARTIST, album, year: YEAR });
    await trackModalActions.waitForTitle(`${ARTIST} • ${album} • ${YEAR}`);
  };

  await stepLogger.step('A rename to a name no album of the artist has says nothing about joining; Save anyway keeps the match', async () => {
    const editor = await openEditor(actors, DIFFERING_ALBUM);
    await tagEditorActions.setAlbumName(renamed);
    await editor.applyButton.click();
    await expect(editor.newAlbumDialog).toBeVisible();
    await expect(editor.newAlbumDialog).not.toContainText('will join it');
    await tagEditorActions.applyAndWaitForSavedFiles({
      alreadyApplied: true,
      confirmButton: editor.newAlbumOverlay.getByRole('button', { name: 'Save anyway', exact: true }),
    });
    everyFile(await fileTags(DIFFERING_ALBUM), { album: renamed, albumArtist: ARTIST });
    await expect.poll(() => readMatchAndExceptions({ artist: ARTIST, album: renamed }), { timeout: 30_000 }).toEqual({
      match: 'release', exceptions: [{ field: 'album', user_value: renamed, musicbrainz_value: DIFFERING_ALBUM }] });
    await trackModalActions.close();
  });

  await stepLogger.step('Problematic Files lists it under "MBID: Album name differs" with both names', async () => {
    await openListed('MBID: Album name differs', renamed);
    await expect(detail).toContainText(`Named “${renamed}”; its MusicBrainz release is “${DIFFERING_ALBUM}”.`);
  });

  await stepLogger.step('Its Album Details still lead to its MusicBrainz release', async () => {
    await openDetails(renamed);
    await expect(trackModalActions.trackModal.releasePageLinks.filter({ hasText: 'MusicBrainz' })).toHaveCount(1);
    await trackModalActions.close();
  });

  await stepLogger.step('A rename onto another album of the artist asks with the line that the songs will join it', async () => {
    const editor = await openEditor(actors);
    await tagEditorActions.setAlbumName(UNMATCHED_ALBUM);
    await editor.applyButton.click();
    await expect(editor.musicbrainzConfirmDialog).toBeVisible();
    await expect(editor.musicbrainzConfirmDiffersLines).toHaveText([`Album: ${ALBUM}→${UNMATCHED_ALBUM}`]);
    await expect(editor.musicbrainzConfirmJoins).toHaveText(
      `“${UNMATCHED_ALBUM}” is already an album of ${ARTIST}. These songs will join it.`);
    await expect(editor.musicbrainzConfirmNo).toBeVisible();
    await expect(editor.musicbrainzConfirmUnlink).toBeVisible();
    await tagEditorActions.applyAndWaitForSavedFiles({ alreadyApplied: true, confirmButton: editor.musicbrainzConfirmContinue });
    everyFile(await fileTags(ALBUM), { album: UNMATCHED_ALBUM, albumArtist: ARTIST });
  });

  await stepLogger.step('Problematic Files lists the joined album under "Mixed track list", naming the album its songs belong to', async () => {
    await openListed('Mixed track list', UNMATCHED_ALBUM);
    await expect(detail).toContainText(
      `This album holds songs of another album: ${ALBUM}. Move them back to it with Edit Tags.`);
  });

  await stepLogger.step('Its Album Details mark each joined song, and only those, as belonging to the other album', async () => {
    await openDetails(UNMATCHED_ALBUM);
    const reason = `Belongs to ${ALBUM}`;
    await expect(trackModalActions.trackModal.problemButtonsReading('Belongs to ')).toHaveCount(TRACKS);
    for (const number of [1, TRACKS]) {
      await expect(trackModalActions.trackModal.problemButtonByTrackTitle(`${ALBUM} Track ${number}`))
        .toHaveAttribute('title', new RegExp(`(^|, )${reason}\\. Open this track in Problematic Files$`, 'u'));
    }
  });

  await stepLogger.step("A click on a joined song's icon opens that album's entry in Problematic Files", async () => {
    // The entry must stay open when the list's first page arrives without its album: the page once took the
    // album for gone there. So the click waits until that page does not list it: the app's own MusicBrainz look ups
    // list one album after another as "MBID: Album not found", nearly all named before this one, and only add to
    // the list. How many are listed by now depends on how long the app has run, not on the case.
    await expect.poll(async () => {
      const firstPage = await utilityProblematicFilesActions.readFirstListPage();
      return { hasMore: firstPage.hasMore, holdsAlbum: firstPage.albumNames.includes(UNMATCHED_ALBUM) };
    }, { timeout: 90_000, intervals: [1000], message: 'the album is past the first page of the list' })
      .toEqual({ hasMore: true, holdsAlbum: false });
    await trackModalActions.trackModal.problemButtonByTrackTitle(`${ALBUM} Track 1`).click();
    await expect(detail).toBeVisible({ timeout: 60_000 });
    await expect(detail).toContainText(
      `This album holds songs of another album: ${ALBUM}. Move them back to it with Edit Tags.`);
    await expect(utilityProblematicFilesActions.utilityProblematicFilesTab.listItemByTitle(UNMATCHED_ALBUM)).toBeVisible();
    // Still open once the list has answered: the entry was dropped some 30 ms after it opened.
    await expect.poll(async () => (await utilityProblematicFilesActions.readVisibleListItems()).length,
      { timeout: 30_000, message: 'the first list page is listed beside the opened album' }).toBeGreaterThan(1);
    await expect(detail).toContainText(
      `This album holds songs of another album: ${ALBUM}. Move them back to it with Edit Tags.`);
  });
});
