// FTC-MBID-066: an album MusicBrainz lacks has one short tag in Problematic Files and one short line under it, through
// the real UI; an album whose release group MusicBrainz knows keeps the edition's tag; an undecided artist's tag and line
// are short too. The albums are seeded before the app starts (musicbrainzIdentityFixture.js, SHORT_TAGS).
import { expect, test } from '../support/baseFixtures.js';
import { RELEASE_CANDIDATES, SHORT_TAGS } from '../helpers/musicbrainzIdentityFixture.js';

const NOT_FOUND = 'MBID: Album not found';
// The stand-in's release group carries no genre, so an album linked to it is listed for that alone.
const NO_GENRE = 'MBID: Remote info update needed';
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

// How both release-list cases move about: Problematic Files found by an album's name, and an artist's albums.
const releaseListMoves = ({
  galleryActions, searchToolbarActions, settingsModalAppBarActions, utilityProblematicFilesActions, utilityTabBarActions,
}) => {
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
  return { openProblems, findAlbum, selectAlbum, openArtist };
};

const releaseGroupPage = (candidate) => `https://musicbrainz.org/release-group/${candidate.mbid}`;
// A suggested release as its row reads: its title, whose it is, its ID, and how far the album's songs agree.
const releaseRow = (candidate, agreeing) => ({
  text: `${candidate.title} ${candidate.artist} · ${candidate.year} · ${candidate.releaseTracks} tracks ${candidate.mbid} ${agreeing}`,
  pages: [releaseGroupPage(candidate), ...(candidate.discogs ? [`https://www.discogs.com/release/${candidate.discogs}`] : [])],
});

// FTC-MBID-079: the releases a look-up compared for an album it could not decide, read when the album opens.
test('FTC-MBID-079 an album without a certain match lists its suggested releases with both services\' pages, whole at PC and phone width, and one with only a release titled like it lists none', { tag: '@area:problematic-files' }, async ({
  galleryActions,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  utilityAppearanceActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(300000);
  const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  const { album, unlabelled, titledAlike, candidates: [first], other } = RELEASE_CANDIDATES;
  const listed = [releaseRow(first, '17 of 18 tracks agree')];
  const { findAlbum, selectAlbum } = releaseListMoves({
    galleryActions, searchToolbarActions, settingsModalAppBarActions, utilityProblematicFilesActions, utilityTabBarActions });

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
  await stepLogger.step('The list reads whole at PC width, the pages\' badges included', async () => {
    await readsWhole('pc');
    await utilityProblematicFilesActions.clearProblemFilter(NOT_FOUND);
  });

  await stepLogger.step('An album with nothing but a release titled like it says it is not on MusicBrainz, lists no release and offers no pick', async () => {
    await utilityProblematicFilesActions.applySingleProblemFilter(NOT_FOUND);
    await selectAlbum(titledAlike.album);
    await expect(tab.detailTitle).toHaveText(titledAlike.album, { timeout: 60000 });
    await expect(tab.detailMetaLines.filter({ hasText: 'MusicBrainz' })).toHaveText(['Not on MusicBrainz.']);
    await expect(tab.releaseCandidateRows).toHaveCount(0);
    await expect(tab.saveReleaseButton).toHaveCount(0);
    await utilityProblematicFilesActions.clearProblemFilter(NOT_FOUND);
  });

  await stepLogger.step('An album without another tag is listed for a correction once its songs support a suggested release', async () => {
    await utilityProblematicFilesActions.applySingleProblemFilter('Data Correction Needed');
    await selectAlbum(unlabelled);
    await expect(tab.detailTitle).toHaveText(unlabelled, { timeout: 60000 });
    expect(await utilityProblematicFilesActions.readReleaseCandidates()).toEqual([releaseRow(other, '11 of 18 tracks agree')]);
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

// FTC-MBID-083: a suggested release is picked in the album's own details in Problematic Files and saved as MusicBrainz
// Info saves it; and that window at its widths. Seeded as FTC-MBID-079 is.
const ADD = 'Add MusicBrainz Release Group ID';
const EDIT = 'Edit MusicBrainz ID';
test('FTC-MBID-083 a suggested release is picked and saved in the album\'s details in Problematic Files, the album shows it, Undo in Log History brings the album and its list back, and MusicBrainz Info is only as wide as it needs', { tag: '@area:problematic-files' }, async ({
  galleryActions,
  musicBrainzInfoActions,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  utilityLogHistoryActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(300000);
  const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  const { album, band, titledAlike, unlinked, candidates: [first] } = RELEASE_CANDIDATES;
  const listed = [releaseRow(first, '17 of 18 tracks agree')];
  const chosen = `Release: ${first.title} (${first.year})`;
  const { openProblems, findAlbum, selectAlbum, openArtist } = releaseListMoves({
    galleryActions, searchToolbarActions, settingsModalAppBarActions, utilityProblematicFilesActions, utilityTabBarActions });
  const entryPicture = (name) => utilityProblematicFilesActions.savePicture(test.info().outputPath(`release-pick-${name}.png`));
  // The window of an album, checked to fit at ``width`` and kept as a picture.
  const windowFits = async (name, label, width, picture) => {
    await musicBrainzInfoActions.open(name, label);
    await musicBrainzInfoActions.expectFits(width);
    await musicBrainzInfoActions.savePicture(test.info().outputPath(`musicbrainz-info-${picture}.png`));
  };
  const openListed = async () => {
    await openProblems();
    await utilityProblematicFilesActions.applySingleProblemFilter(NOT_FOUND);
    await selectAlbum(album);
    await expect(tab.detailTitle).toHaveText(album, { timeout: 60000 });
    expect(await utilityProblematicFilesActions.readReleaseCandidates()).toEqual(listed);
  };

  await stepLogger.step('MusicBrainz Info is the dialog\'s regular width with nothing stored, and its wide one only to list candidates', async () => {
    await openArtist(band.name);
    await windowFits(titledAlike.album, ADD, 440, 'pc-nothing-stored');
    await musicBrainzInfoActions.closeDialog();
    await windowFits(album, ADD, 'wide', 'pc-candidates');
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('The album\'s details list its suggested release to pick from, with nothing picked, Save off and no button to MusicBrainz Info', async () => {
    await openListed();
    await utilityProblematicFilesActions.expectNoReleasePicked();
    await expect(tab.musicBrainzInfoButtons).toHaveCount(0);
    await entryPicture('pc-before-a-pick');
  });

  await stepLogger.step('A picked release says what saving it would do, and Save saves it: the album is found no more as not found, and no CD of its release is said to be missing', async () => {
    await utilityProblematicFilesActions.pickSuggestedRelease(first.title);
    expect(await utilityProblematicFilesActions.readReleasePickLines())
      .toEqual([chosen, `This album will change ownership from ${band.name} to ${first.artist}`]);
    await entryPicture('pc-after-a-pick');
    await utilityProblematicFilesActions.saveSuggestedRelease();
    await expect(tab.listItemByTitle(album)).toBeHidden({ timeout: 60000 });
    // Out from under the filter, so nothing hides what the saved album is still listed for.
    await utilityProblematicFilesActions.clearProblemFilter(NOT_FOUND);
    await selectAlbum(album);
    await expect(tab.detailTitle).toHaveText(album, { timeout: 60000 });
    await utilityProblematicFilesActions.expectMusicBrainzLabels([NO_GENRE]);
  });

  await stepLogger.step('The album shows the release, in a window of the regular width that holds its ID uncut', async () => {
    await openArtist(first.artist);
    await windowFits(album, EDIT, 440, 'pc-release-stored');
    const shown = await musicBrainzInfoActions.read();
    expect(shown.lines).toEqual([chosen, `This album belongs to ${first.artist}`]);
    expect(shown.reference).toHaveLength(36);
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('Log History has the choice, and its Undo brings the album and its suggested release back with nothing picked', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('log-history');
    await utilityLogHistoryActions.waitForReady();
    await utilityLogHistoryActions.selectEntryByAction('MusicBrainz release chosen', { timeout: 60000 });
    await utilityLogHistoryActions.undoSelectedWrite();
    await openArtist(band.name);
    await openListed();
    await utilityProblematicFilesActions.expectNoReleasePicked();
    await utilityProblematicFilesActions.clearProblemFilter(NOT_FOUND);
  });

  await stepLogger.step('An album unlinked by hand lists its suggested release too: picking it reads the album once, Save links it, and Undo in Log History unlinks it again', async () => {
    const openUnlinked = async () => {
      await selectAlbum(unlinked);
      await expect(tab.detailTitle).toHaveText(unlinked, { timeout: 60000 });
      await utilityProblematicFilesActions.expectUnlinkedSuggestion([first.title, first.mbid, '17 of 18 tracks agree']);
    };
    await openUnlinked();
    // The entry holds no revision of its own, so the pick reads the album: once.
    expect(await utilityProblematicFilesActions.pickUnlinkedSuggestionCountingReads()).toBe(1);
    expect(await utilityProblematicFilesActions.readReleasePickLines())
      .toEqual([chosen, `This album will change ownership from ${band.name} to ${first.artist}`]);
    await utilityProblematicFilesActions.saveSuggestedRelease();
    // Linked, it is unlinked no more and no CD of its release is said to be missing: only the genre lists it.
    await expect(tab.mainBody.detail).not.toContainText('You unlinked this album', { timeout: 60000 });
    await utilityProblematicFilesActions.expectMusicBrainzLabels([NO_GENRE]);
    await utilityTabBarActions.openTab('log-history');
    await utilityLogHistoryActions.waitForReady();
    await utilityLogHistoryActions.selectEntryByAction('MusicBrainz release chosen', { timeout: 60000 });
    await utilityLogHistoryActions.undoSelectedWrite();
    await openArtist(band.name);
    await openProblems();
    await openUnlinked();
  });

  // A phone's album menu holds only "Go to artist", so the window has no door there: the album's page is the phone's place.
  await stepLogger.step('On a phone the album\'s page lists the release whole with its choice, nothing cut', async () => {
    await findAlbum(album);
    await page.setViewportSize({ width: 390, height: 844 });
    await utilityProblematicFilesActions.openAlbumOnPhone(album);
    await utilityProblematicFilesActions.expectReleaseCandidatesWhole(listed.length);
    await entryPicture('phone-390');
  });
});
