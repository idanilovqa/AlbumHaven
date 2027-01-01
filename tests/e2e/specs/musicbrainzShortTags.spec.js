// FTC-MBID-066: an album MusicBrainz lacks has one short tag in Problematic Files and one short line under it, through
// the real UI; an album whose release group MusicBrainz knows keeps the edition's tag; an undecided artist's tag and line
// are short too. The albums are seeded before the app starts (musicbrainzIdentityFixture.js, SHORT_TAGS).
import { expect, test } from '../support/baseFixtures.js';
import { RELEASE_CANDIDATES, SHORT_TAGS } from '../helpers/musicbrainzIdentityFixture.js';

const NOT_FOUND = 'MBID: Album not found';
const EDITION_MISSING = 'MBID: Edition missing on MusicBrainz';
const UNDECIDED = 'MBID: Artist undecided';
const RETIRED = ['MusicBrainz has no info', 'MusicBrainz: artist undecided', 'MBID: No matching edition'];

test('FTC-MBID-066 an album MusicBrainz lacks has one short tag with one line under it, and an undecided artist says how many share the name', { tag: '@area:problematic-files' }, async ({
  galleryActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  const { onDiscogs, nowhere, knownGroup, undecided } = SHORT_TAGS;
  // The album's MusicBrainz tags, exactly: whatever else it lists is not this case's.
  const expectMusicBrainzTags = async (album, tags) => {
    await utilityProblematicFilesActions.selectAlbumByTitle(album);
    await expect(tab.detailTitle).toHaveText(album, { timeout: 60000 });
    await expect(tab.detailAlbumLabels.filter({ hasText: /MBID|MusicBrainz/ })).toHaveText(tags, { timeout: 60000 });
  };

  await stepLogger.step('Problematic Files offers the short names as filters and none of the earlier ones', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await expect.poll(() => utilityProblematicFilesActions.readProblemFilterValues(), { timeout: 60000 })
      .toEqual(expect.arrayContaining([NOT_FOUND, EDITION_MISSING, UNDECIDED]));
    const filters = await utilityProblematicFilesActions.readProblemFilterValues();
    for (const name of RETIRED) expect(filters).not.toContain(name);
  });

  await stepLogger.step('An album on Discogs but not on MusicBrainz: one tag, one line, and the look up', async () => {
    await utilityProblematicFilesActions.applySingleProblemFilter(NOT_FOUND);
    await expectMusicBrainzTags(onDiscogs.album, [NOT_FOUND]);
    await expect(tab.detailMetaLines.filter({ hasText: 'MusicBrainz' })).toHaveText(['Not on MusicBrainz. Discogs has it.']);
    await expect(tab.musicBrainzAlbumLookupButton).toBeVisible();
  });

  await stepLogger.step('An album neither has: the same tag, and the line names MusicBrainz alone', async () => {
    await expectMusicBrainzTags(nowhere, [NOT_FOUND]);
    await expect(tab.detailMetaLines.filter({ hasText: 'MusicBrainz' })).toHaveText(['Not on MusicBrainz.']);
    await expect(tab.musicBrainzAlbumLookupButton).toBeVisible();
  });

  await stepLogger.step('The album name in that detail is the link that opens the album in Album Details', async () => {
    await tab.detailTitle.getByRole('button', { name: nowhere, exact: true }).click();
    await trackModalActions.waitForReady();
    await expect(trackModalActions.trackModal.header).toContainText(nowhere);
    await expect(trackModalActions.trackModal.trackRows.first()).toBeVisible();
    await trackModalActions.closeForegroundWithEscape();
    await expect(tab.detailTitle).toHaveText(nowhere);
    await utilityProblematicFilesActions.clearProblemFilter(NOT_FOUND);
  });

  await stepLogger.step('An album MusicBrainz knows in another edition keeps the edition tag alone', async () => {
    await utilityProblematicFilesActions.applySingleProblemFilter(EDITION_MISSING);
    await expectMusicBrainzTags(knownGroup.album, [EDITION_MISSING]);
    await utilityProblematicFilesActions.clearProblemFilter(EDITION_MISSING);
  });

  await stepLogger.step('An undecided artist: the short tag, how many artists share the name, and the choice', async () => {
    await utilityProblematicFilesActions.applySingleProblemFilter(UNDECIDED);
    await expectMusicBrainzTags(undecided, [UNDECIDED]);
    await expect(tab.detailMetaLines.filter({ hasText: 'artists have this name' }))
      .toHaveText(['2 artists have this name. Choose one:']);
    expect((await utilityProblematicFilesActions.readMusicBrainzIdentityTable()).rows).toHaveLength(2);
  });
});

// FTC-MBID-079: the releases a look-up compared for an album it could not decide, read when the album opens.
test('FTC-MBID-079 an album without a certain match lists its suggested releases with both services\' pages, picking one makes it the album\'s release, and Undo brings the list back', { tag: '@area:problematic-files' }, async ({
  galleryActions,
  musicBrainzInfoActions,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  utilityAppearanceActions,
  utilityLogHistoryActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(300000);
  const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  const { album, band, unlabelled, titledAlike, candidates: [first], other } = RELEASE_CANDIDATES;
  const group = (candidate) => `https://musicbrainz.org/release-group/${candidate.mbid}`;
  const listed = [
    { text: `${first.title} ${first.artist} · ${first.year} · 18 tracks 17 of 18 tracks agree`,
      pages: [group(first), `https://www.discogs.com/release/${first.discogs}`] },
  ];
  const openProblems = async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
  };
  // Found by its name: albums looked up meanwhile join the list and move its rows, and a search leaves none to scroll past.
  const findAlbum = async (name) => {
    await utilityProblematicFilesActions.search(name);
    await utilityProblematicFilesActions.waitForSearchResults(name);
  };
  const selectAlbum = async (name) => {
    await findAlbum(name);
    await utilityProblematicFilesActions.selectAlbumByTitle(name);
  };
  const openArtist = async (name) => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(name, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(name);
    await galleryActions.waitForContextName(name);
  };

  await stepLogger.step('The album lists the release its songs support, with its pages, not the one only titled alike, and does not say MusicBrainz lacks it', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.choosePalette('black');
    await utilityAppearanceActions.save();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await utilityProblematicFilesActions.applySingleProblemFilter(NOT_FOUND);
    await selectAlbum(album);
    await expect(tab.detailTitle).toHaveText(album, { timeout: 60000 });
    expect(await utilityProblematicFilesActions.readReleaseCandidates()).toEqual(listed);
    await expect(tab.detailMetaLines.filter({ hasText: 'MusicBrainz' })).toHaveText(['MusicBrainz suggests the matches below.']);
  });

  const readsWhole = async (name) => {
    await utilityProblematicFilesActions.expectReleaseCandidatesWhole(listed.length);
    await utilityProblematicFilesActions.savePicture(test.info().outputPath(`release-candidates-${name}.png`));
  };
  await stepLogger.step('The list reads whole at PC width, the pages\' badges included', () => readsWhole('pc'));

  await stepLogger.step('Picked in MusicBrainz Info, the release is the album\'s, and the album leaves that list', async () => {
    await tab.pickMatchButton.click();
    await musicBrainzInfoActions.chooseCandidate(first.title, `${first.title} (${first.year})`);
    await musicBrainzInfoActions.saveAndWait();
    await expect(tab.listItemByTitle(album)).toBeHidden({ timeout: 60000 });
    await openArtist(first.artist);
    await musicBrainzInfoActions.open(album, 'Edit MusicBrainz ID');
    expect((await musicBrainzInfoActions.read()).lines)
      .toEqual([`Release: ${first.title} (${first.year})`, `This album belongs to ${first.artist}`]);
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('Undo of the choice in Log History brings the album and its suggested releases back', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('log-history');
    await utilityLogHistoryActions.waitForReady();
    await utilityLogHistoryActions.selectEntryByAction('MusicBrainz release chosen', { timeout: 60000 });
    await utilityLogHistoryActions.undoSelectedWrite();
    await openArtist(band.name);
    await openProblems();
    await utilityProblematicFilesActions.applySingleProblemFilter(NOT_FOUND);
    await selectAlbum(album);
    await expect(tab.detailTitle).toHaveText(album, { timeout: 60000 });
    expect(await utilityProblematicFilesActions.readReleaseCandidates()).toEqual(listed);
    await utilityProblematicFilesActions.clearProblemFilter(NOT_FOUND);
  });

  await stepLogger.step('An album with nothing but a release titled like it says it is not on MusicBrainz, lists no release and offers no pick', async () => {
    await utilityProblematicFilesActions.applySingleProblemFilter(NOT_FOUND);
    await selectAlbum(titledAlike.album);
    await expect(tab.detailTitle).toHaveText(titledAlike.album, { timeout: 60000 });
    await expect(tab.detailMetaLines.filter({ hasText: 'MusicBrainz' })).toHaveText(['Not on MusicBrainz.']);
    await expect(tab.releaseCandidateRows).toHaveCount(0);
    await expect(tab.pickMatchButton).toBeHidden();
    await utilityProblematicFilesActions.clearProblemFilter(NOT_FOUND);
  });

  await stepLogger.step('An album without another tag is listed for a correction once its songs support a suggested release', async () => {
    await utilityProblematicFilesActions.applySingleProblemFilter('Data Correction Needed');
    await selectAlbum(unlabelled);
    await expect(tab.detailTitle).toHaveText(unlabelled, { timeout: 60000 });
    expect(await utilityProblematicFilesActions.readReleaseCandidates()).toEqual([
      { text: `${other.title} ${other.artist} · ${other.year} · 12 tracks 11 of 18 tracks agree`, pages: [group(other)] }]);
  });

  await stepLogger.step('On a phone the album\'s page lists them whole too, and Back returns to the albums', async () => {
    await utilityProblematicFilesActions.clearProblemFilter('Data Correction Needed');
    await findAlbum(album);
    await page.setViewportSize({ width: 390, height: 844 });
    await utilityProblematicFilesActions.openAlbumOnPhone(album);
    await readsWhole('phone-390');
    await utilityProblematicFilesActions.returnToListOnPhone();
  });
});
