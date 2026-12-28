import fs from 'node:fs';
import { expect, test } from '../support/baseFixtures.js';
import { createDamagedFilesFixture, generatePlayableMp3Source } from '../helpers/libraryFilesystemWatcherFixture.js';

// FTC-MBID-057: a file no sound can be read from says so in Problematic Files, instead of a row of "Missing ..." labels
// for the tags nobody could read. The files are made up: zeros where the audio should begin, a file cut off after two
// bytes, a file of 0 bytes, and a tagged song of a third of a second, which its album lists by name.
const FOLDER = 'Damaged Audio Fixture';
const DAMAGED = 'Damaged audio file';
const EMPTY = 'Empty audio file';
const NO_SOUND = 'No sound could be read from this file.';
const SHORT_ALBUM = 'Short Song Fixture';
// Twelve silent frames of MPEG-1 Layer III behind an ID3v2.3 tag.
const shortSong = (tags) => {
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
const slashPath = (value) => String(value || '').replaceAll('\\', '/');

test('FTC-MBID-057 scanned files without readable sound are listed as damaged or empty with one sentence and no missing-tag labels, until a playable file replaces them', {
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
  const openFixtureFolder = async (filter, album = '') => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    if (filter) {
      expect(await utilityProblematicFilesActions.readProblemFilterValues()).toContain(filter);
      await utilityProblematicFilesActions.applySingleProblemFilter(filter);
    }
    const cards = (await utilityProblematicFilesActions.readCompleteListItems())
      .filter((item) => (album ? item.title === album : item.title !== SHORT_ALBUM && slashPath(item.meta).includes(FOLDER)));
    expect(cards, 'the folder or album is listed once').toHaveLength(1);
    await utilityProblematicFilesActions.selectListItemByKey(cards[0].key);
    const { rows } = await utilityProblematicFilesActions.readDetectedTrackTable();
    return {
      rows: new Map(rows.map((row) => [row.label, row])),
      problems: (await utilityProblematicFilesActions.readSelectedDetailSummary()).problemReasons,
    };
  };
  try {
    await stepLogger.step('Scan a folder of files no sound can be read from', async () => {
      await managedAppLifecycle.stop();
      fixture = await createDamagedFilesFixture({
        folder: FOLDER,
        files: { 'zeros.mp3': Buffer.alloc(1_800_000), 'cut.flac': Buffer.from('fL'), 'empty.mp3': Buffer.alloc(0),
          [`${SHORT_ALBUM}/Blip.mp3`]: shortSong({
            TIT2: 'Blip', TPE1: 'Short Song Artist', TPE2: 'Short Song Artist', TALB: SHORT_ALBUM, TYER: '2001', TRCK: '1',
          }) },
        ownedDirectoryName: 'damaged-audio-files', context, managedAppLifecycle,
      });
      await managedAppLifecycle.restart();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
    });

    await stepLogger.step('The label is a filter, and each file shows its own label and sentence alone', async () => {
      const { rows, problems } = await openFixtureFolder(DAMAGED);
      expect([...rows.keys()].sort()).toEqual(['cut.flac', 'empty.mp3', 'zeros.mp3']);
      for (const [name, reason, sentence] of [
        ['zeros.mp3', DAMAGED, NO_SOUND], ['cut.flac', DAMAGED, NO_SOUND], ['empty.mp3', EMPTY, 'The file is empty.'],
      ]) {
        expect(rows.get(name).reasons, name).toEqual([reason]);
        expect(rows.get(name).values, name).toBe(sentence);
      }
      expect([...new Set(problems)].sort(), 'no "Missing ..." label anywhere in the entry').toEqual([DAMAGED, EMPTY]);
    });

    await stepLogger.step('An album lists by name its song of under a second', async () => {
      await settingsModalAppBarActions.closeSettings();
      const { rows, problems } = await openFixtureFolder(DAMAGED, SHORT_ALBUM);
      expect([...rows.keys()]).toEqual(['01. Blip']);
      expect(rows.get('01. Blip').reasons).toEqual([DAMAGED]);
      expect(rows.get('01. Blip').values).toBe(NO_SOUND);
      expect(problems).toContain(DAMAGED);
    });

    await stepLogger.step('A playable file in its place is judged by its tags again', async () => {
      await settingsModalAppBarActions.closeSettings();
      // The generator leaves a file that is already there as it is.
      fs.rmSync(fixture.pathOf('zeros.mp3'));
      await generatePlayableMp3Source(fixture.pathOf('zeros.mp3'));
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      const { rows } = await openFixtureFolder(DAMAGED);
      expect(rows.get('zeros.mp3').reasons).not.toContain(DAMAGED);
      expect(rows.get('zeros.mp3').reasons).toContain('Missing artist and album');
      expect(rows.get('zeros.mp3').values).not.toContain(NO_SOUND);
      expect(rows.get('cut.flac').reasons).toEqual([DAMAGED]);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
