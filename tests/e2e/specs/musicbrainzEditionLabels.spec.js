// FTC-MBID-028: the five labels Problematic Files gives an album decided on an edition its files do not fit whole,
// through the real UI. Each label is a filter that lists its album, stands in the opened album's details without
// the other four, and has under it what is missing or different: the edition's track no file holds, the disc no
// file holds, the longer track the files add up to, what makes an edition rare, and the files that are one track.
// The albums are seeded before the app starts (musicbrainzIdentityFixture.js, EDITION_LABELS).
import { expect, test } from '../support/baseFixtures.js';
import { EDITION_LABELS } from '../helpers/musicbrainzIdentityFixture.js';

const LABELS = EDITION_LABELS.albums.map((album) => album.label);
const [missingTracks, missingCd, editionMissing, rareEdition, needCombining] = EDITION_LABELS.albums;
const words = (row) => row.replace(/\s+/g, ' ').trim();

test('FTC-MBID-028 Problematic Files lists an album under each of the five edition labels, and the opened album says what is missing or different', { tag: '@area:problematic-files' }, async ({
  galleryActions,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}, testInfo) => {
  const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  const lines = tab.detailMetaLines;
  // The filter lists the album; opened, it carries this label and none of the other four.
  const openUnder = async (album) => {
    await utilityProblematicFilesActions.applySingleProblemFilter(album.label);
    await utilityProblematicFilesActions.selectAlbumByTitle(album.title);
    await expect(tab.detailTitle).toHaveText(album.title, { timeout: 60000 });
    await expect.poll(async () => (await tab.detailAlbumLabels.allInnerTexts()).map(words).filter((text) => LABELS.includes(text)),
      { message: `${album.title} carries ${album.label} alone of the five`, timeout: 60000 }).toEqual([album.label]);
  };
  const done = async (album) => {
    await testInfo.attach(`edition-label-${LABELS.indexOf(album.label) + 1}.png`, { body: await tab.page.screenshot(), contentType: 'image/png' });
    await utilityProblematicFilesActions.clearProblemFilter(album.label);
  };

  await stepLogger.step('Problematic Files offers the five labels as filters', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await expect.poll(() => utilityProblematicFilesActions.readProblemFilterValues(), { timeout: 120000 })
      .toEqual(expect.arrayContaining(LABELS));
  });

  await stepLogger.step('Missing tracks: the edition\'s track no file holds is named with its number', async () => {
    await openUnder(missingTracks);
    await expect(lines.filter({ hasText: 'these aren\'t in your files' }))
      .toHaveText(["MusicBrainz's edition has 3 tracks on disc 1; these aren't in your files:"]);
    await expect.poll(async () => (await tab.missingTrackRows(1).allInnerTexts()).map(words)).toEqual(['3 Chimney Smoke']);
    await done(missingTracks);
  });

  await stepLogger.step('Missing CD: the disc no file holds is named with its track count, with no list of tracks', async () => {
    await openUnder(missingCd);
    await expect(lines.filter({ hasText: 'isn\'t in your files' })).toHaveText(["CD 2 of 2 isn't in your files (3 tracks)."]);
    await expect(tab.missingTrackRows(2)).toHaveCount(0);
    await done(missingCd);
  });

  await stepLogger.step('Edition missing: the closest edition\'s longer track, the files that add up to it and their sum', async () => {
    await openUnder(editionMissing);
    await expect(lines.filter({ hasText: 'No MusicBrainz edition has your tracklist' })).toHaveText([
      'No MusicBrainz edition has your tracklist. On the closest edition, your tracks add up to these longer tracks:']);
    await expect.poll(async () => (await tab.editionMappingRows.allInnerTexts()).map(words))
      .toEqual(['The Long Crossing 10:10 1, 2 10:10']);
    await done(editionMissing);
  });

  await stepLogger.step('Rare edition: the line says what makes an edition rare and that the album is kept', async () => {
    await openUnder(rareEdition);
    await expect(lines.filter({ hasText: 'rare edition' })).toHaveText([
      'This album matches a rare edition: a bootleg, a pseudo-release or an unofficial release. It is kept as it is.']);
    await done(rareEdition);
  });

  await stepLogger.step('Tracks need combining: the one track, each file that is a part of it, and the suggestion', async () => {
    await openUnder(needCombining);
    await expect(lines.filter({ hasText: 'these files are one track' })).toHaveText([
      'On MusicBrainz these files are one track. Join them into one file, or keep them as its parts:']);
    await expect(lines.filter({ hasText: 'Suggested:' })).toHaveText(['Suggested: join these files into one track']);
    await expect.poll(async () => (await tab.tracksToCombineRows.allInnerTexts()).map(words))
      .toEqual(['Gull Suite 10:10 1. Gull Suite I · 5:00 2. Gull Suite II · 5:10 10:10']);
    await done(needCombining);
  });
});
