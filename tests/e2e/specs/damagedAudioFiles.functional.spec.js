import { expect, test } from '../support/baseFixtures.js';
import { createDamagedFilesFixture, generatePlayableMp3Source } from '../helpers/libraryFilesystemWatcherFixture.js';

// FTC-MBID-057: a file no sound can be read from says so in Problematic Files, instead of a row of "Missing ..." labels
// for the tags nobody could read. The files are made up: zeros where the audio should begin, a file cut off after two
// bytes, and a file of 0 bytes.
const FOLDER = 'Damaged Audio Fixture';
const DAMAGED = 'Damaged audio file';
const EMPTY = 'Empty audio file';
const NO_SOUND = 'No sound could be read from this file.';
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
  const openFixtureFolder = async (filter) => {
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
      .filter((item) => slashPath(item.meta).includes(FOLDER));
    expect(cards, 'the folder is listed once').toHaveLength(1);
    await utilityProblematicFilesActions.selectListItemByKey(cards[0].key);
    const { rows } = await utilityProblematicFilesActions.readDetectedTrackTable();
    return {
      rows: new Map(rows.map((row) => [row.label.replace(/^\d+\.\s*/, ''), row])),
      problems: (await utilityProblematicFilesActions.readSelectedDetailSummary()).problemReasons,
    };
  };
  try {
    await stepLogger.step('Scan a folder of files no sound can be read from', async () => {
      await managedAppLifecycle.stop();
      fixture = await createDamagedFilesFixture({
        folder: FOLDER,
        files: { 'zeros.mp3': Buffer.alloc(1_800_000), 'cut.flac': Buffer.from('fL'), 'empty.mp3': Buffer.alloc(0) },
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
      expect([...rows.keys()].sort()).toEqual(['cut', 'empty', 'zeros']);
      for (const [name, reason, sentence] of [
        ['zeros', DAMAGED, NO_SOUND], ['cut', DAMAGED, NO_SOUND], ['empty', EMPTY, 'The file is empty.'],
      ]) {
        expect(rows.get(name).reasons, name).toEqual([reason]);
        expect(rows.get(name).values, name).toBe(sentence);
      }
      expect([...new Set(problems)].sort(), 'no "Missing ..." label anywhere in the entry').toEqual([DAMAGED, EMPTY]);
    });

    await stepLogger.step('A playable file in its place is judged by its tags again', async () => {
      await settingsModalAppBarActions.closeSettings();
      await generatePlayableMp3Source(fixture.pathOf('zeros.mp3'));
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      const { rows } = await openFixtureFolder(DAMAGED);
      expect(rows.get('zeros').reasons).not.toContain(DAMAGED);
      expect(rows.get('zeros').reasons).toContain('Missing artist and album');
      expect(rows.get('zeros').values).not.toContain(NO_SOUND);
      expect(rows.get('cut').reasons).toEqual([DAMAGED]);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
