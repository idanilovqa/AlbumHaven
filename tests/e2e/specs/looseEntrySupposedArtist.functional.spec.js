import { expect, test } from '../support/baseFixtures.js';
import { createDamagedFilesFixture } from '../helpers/libraryFilesystemWatcherFixture.js';

// FTC-MBID-082: a file without an artist tag is a Loose Tracks entry under "Unknown Artist" even in a folder that is
// plainly one artist's. Its details name a supposed artist where the folder's other files agree on one, and none where
// they name two. The files are made up: tagged songs of a third of a second, and a file of 0 bytes beside them.
const AGREE = 'Supposed Artist Agree';
const DIFFER = 'Supposed Artist Differ';
const BAND = 'Supposed Fixture Band';
// Twelve silent frames of MPEG-1 Layer III behind an ID3v2.3 tag.
const song = (tags) => {
  const frames = Buffer.concat(Object.entries(tags).map(([id, value]) => {
    const text = Buffer.from(`\0${value}`, 'latin1');
    const head = Buffer.alloc(10);
    head.write(id, 0, 'latin1');
    head.writeUInt32BE(text.length, 4);
    return Buffer.concat([head, text]);
  }));
  const size = [21, 14, 7, 0].map((shift) => (frames.length >> shift) & 0x7f);
  const sound = Buffer.concat([Buffer.from([0xff, 0xfb, 0x90, 0x00]), Buffer.alloc(413)]);
  return Buffer.concat([Buffer.from('ID3\x03\0\0', 'latin1'), Buffer.from(size), frames, ...Array(12).fill(sound)]);
};
const tagged = (artist, album, number) => song({
  TIT2: `Song ${number}`, TPE1: artist, TPE2: artist, TALB: album, TYER: '2004', TRCK: String(number) });
const slashPath = (value) => String(value || '').replaceAll('\\', '/');

test('FTC-MBID-082 a Loose Tracks entry without an artist shows the artist its folder\'s other files agree on, marked as supposed, and Unknown Artist where they name two', {
  tag: '@area:problematic-files',
}, async ({
  appBarActions,
  context,
  galleryActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420000);
  let fixture;
  let originalFailure;
  const openLooseEntryOf = async (folder) => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await utilityProblematicFilesActions.applySingleProblemFilter('Broken Files');
    const cards = (await utilityProblematicFilesActions.readCompleteListItems())
      .filter((item) => item.title === 'Loose Tracks' && slashPath(item.meta).endsWith(`/${folder}`));
    expect(cards, `${folder} has one Loose Tracks entry`).toHaveLength(1);
    await utilityProblematicFilesActions.selectListItemByKey(cards[0].key);
    const { rows } = await utilityProblematicFilesActions.readDetectedTrackTable();
    expect(rows.map((row) => row.label), 'the entry holds the empty file alone').toEqual(['05 - Broken.mp3']);
    return utilityProblematicFilesActions.readSelectedDetailSummary();
  };
  try {
    await stepLogger.step('Scan two folders, each with tagged songs and one empty file', async () => {
      await managedAppLifecycle.stop();
      fixture = await createDamagedFilesFixture({
        folder: 'Supposed Artist Fixture',
        files: {
          [`${AGREE}/01 - Song 1.mp3`]: tagged(BAND, 'Supposed Fixture Album', 1),
          [`${AGREE}/02 - Song 2.mp3`]: tagged(BAND, 'Supposed Fixture Album', 2),
          [`${AGREE}/05 - Broken.mp3`]: Buffer.alloc(0),
          [`${DIFFER}/01 - Song 1.mp3`]: tagged('Supposed First Band', 'Supposed First Album', 1),
          [`${DIFFER}/02 - Song 2.mp3`]: tagged('Supposed Second Band', 'Supposed Second Album', 2),
          [`${DIFFER}/05 - Broken.mp3`]: Buffer.alloc(0),
        },
        ownedDirectoryName: 'loose-entry-supposed-artist', context, managedAppLifecycle,
      });
      await managedAppLifecycle.restart();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
    });

    await stepLogger.step('Where the other files are one artist\'s, the entry names that artist as supposed', async () => {
      const shown = await openLooseEntryOf(AGREE);
      expect(shown.title).toBe('Loose Tracks');
      expect(shown.artist).toBe(`${BAND} (supposed)`);
    });

    await stepLogger.step('Where they name two artists, it stays Unknown Artist', async () => {
      await settingsModalAppBarActions.closeSettings();
      const shown = await openLooseEntryOf(DIFFER);
      expect(shown.title).toBe('Loose Tracks');
      expect(shown.artist).toBe('Unknown Artist');
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
