// Look-ups by sound (0955), through the real UI: what they found waits in the Edits Queue and changes nothing until it
// is approved; then the album has that release, as if it had been saved in MusicBrainz Info. An album nothing, or
// several releases, were found for says so in MusicBrainz Info. The look-ups' results are seeded before the app starts
// (musicbrainzIdentityFixture.js, FTC-MBID-058): no song is looked up here.
import { expect, test } from '../support/baseFixtures.js';
import { MUSICBRAINZ_INFO, SOUND_AGREEING } from '../helpers/musicbrainzIdentityFixture.js';

const { band, scenes, pasted } = MUSICBRAINZ_INFO;
const KIND = 'sound_release';
const ADD = 'Add MusicBrainz Release Group ID';
const EDIT = 'Edit MusicBrainz ID';
const FOUND = `Found by sound: ${SOUND_AGREEING} of ${pasted.tracks.length} songs are on this release`;

test('FTC-MBID-058 a release found by the songs\' sound waits in the Edits Queue, is the album\'s once approved, and MusicBrainz Info says where nothing or several were found', { tag: '@area:album-details' }, async ({
  galleryActions, musicBrainzInfoActions, searchToolbarActions, settingsModalAppBarActions, stepLogger,
  utilityEditsQueueActions, utilityTabBarActions,
}) => {
  test.setTimeout(300_000);
  const openArtist = async (artist) => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(artist, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(artist);
    await galleryActions.waitForContextName(artist);
  };
  await openArtist(band.name);

  await stepLogger.step('Each album still has no release; the two without a suggestion say what the look-up came to', async () => {
    for (const [album, said] of [[scenes.pasted, null], [scenes.bare, 'Not found by sound'],
      [scenes.suggested, 'Several different songs found by sound']]) {
      await musicBrainzInfoActions.open(album, ADD);
      const { alerts, lines, reference } = await musicBrainzInfoActions.read();
      expect({ alerts, reference }).toEqual({ alerts: ['No release group matched this album'], reference: '' });
      expect(lines.filter((line) => /by sound/.test(line))).toEqual(said ? [said] : []);
      await musicBrainzInfoActions.closeDialog();
    }
  });

  await stepLogger.step('The Edits Queue lists the one release found, with how many songs are on it, waiting for approval', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    const rows = await utilityEditsQueueActions.readKindRows(KIND, { shows: FOUND, timeout: 120_000 });
    expect(await utilityEditsQueueActions.readKindSummary(KIND)).toMatch(/release found by sound 1 album, 1 change/iu);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toContain(pasted.title);
    expect(rows[0]).toContain(FOUND);
    await expect(utilityEditsQueueActions.changeRow(KIND, scenes.pasted, FOUND).getByRole('button'))
      .toHaveText(['Approve', 'Undo']);
  });

  await stepLogger.step('Approved, it leaves the queue by itself once it is saved, and what the release corrects is listed as applied', async () => {
    await utilityEditsQueueActions.approveChange(KIND, scenes.pasted, FOUND);
    // The queue stays open: nothing is clicked, closed or loaded again until the row has gone.
    await utilityEditsQueueActions.expectNoChangesOf(scenes.pasted, { kind: KIND, timeout: 90_000 });
    await expect(async () => {
      await settingsModalAppBarActions.closeSettings();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('edits-queue');
      await utilityEditsQueueActions.expectNoChangesOf(scenes.pasted, { kind: KIND, timeout: 5_000 });
      await utilityEditsQueueActions.expectChangeState('album_artist_renamed', scenes.pasted, pasted.artist.name, 'Applied',
        { timeout: 5_000 });
    }).toPass({ timeout: 90_000, intervals: [5_000] });
    await settingsModalAppBarActions.closeSettings();
  });

  await stepLogger.step('The album is under the release\'s band, and MusicBrainz Info shows the release', async () => {
    await openArtist(pasted.artist.name);
    await musicBrainzInfoActions.open(scenes.pasted, EDIT);
    const { facts, lines } = await musicBrainzInfoActions.read();
    expect(facts).toEqual([`Release: ${pasted.title} ${pasted.year}`, `Artist: ${pasted.artist.name}`]);
    expect(lines).toEqual([pasted.title]);
    await musicBrainzInfoActions.closeDialog();
  });
});
