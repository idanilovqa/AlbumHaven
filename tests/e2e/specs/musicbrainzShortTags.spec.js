// FTC-MBID-066: an album MusicBrainz lacks has one short tag in Problematic Files and one short line under it, through
// the real UI; an album whose release group MusicBrainz knows keeps the edition's tag; an undecided artist's tag and line
// are short too. The albums are seeded before the app starts (musicbrainzIdentityFixture.js, SHORT_TAGS).
import { expect, test } from '../support/baseFixtures.js';
import { SHORT_TAGS } from '../helpers/musicbrainzIdentityFixture.js';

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
