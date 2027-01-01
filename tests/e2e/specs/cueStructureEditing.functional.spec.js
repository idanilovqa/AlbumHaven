import { expect, test } from '../support/baseFixtures.js';
import { createWatchedCueAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';

// Owner report 2026-12-05, Edit Tags > CUE structure of a four-track CUE album: "I did change the end of the track
// to 5s, but 1. apply button did not become enabled 2. In the second track the start number did not change
// automatically to be after the end of the first track". The image row showed an opaque reference.
const ARTIST = 'CUE Boundary Fixture Artist';
const ALBUM = 'Four Tone CUE Boundary Fixture';
const YEAR = 2011;
const TRACKS = ['Tone One', 'Tone Two', 'Tone Three', 'Tone Four'];

test("FTC-TAGS-062 a lenient CUE END enables Apply, moves the next track's start and names the image", { tag: '@area:tag-edit' }, async ({
  appBarActions,
  context,
  galleryActions,
  managedAppLifecycle,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(300000);
  const { tagEditor } = tagEditorActions;
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Index a four-track album held as one image and its CUE sheet', async () => {
      await managedAppLifecycle.stop();
      fixture = await createWatchedCueAlbumFixture({
        artist: ARTIST, album: ALBUM, year: YEAR, trackTitles: TRACKS, context, managedAppLifecycle,
      });
      await managedAppLifecycle.restart();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
    });

    await stepLogger.step('Open the CUE structure of track 1: Apply waits for a change and the image is named', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      await tagEditorActions.openForAlbum({
        artist: ARTIST, album: ALBUM, year: YEAR, expectedTrackCount: TRACKS.length, galleryActions, trackModalActions,
      });
      await tagEditorActions.openCueStructure();
      await tagEditorActions.selectTrackByTitle(TRACKS[0]);
      await expect(tagEditor.cueIndex01Input).toHaveValue('00:00:00');
      await expect(tagEditor.cueEndInput).toHaveValue('00:10:00');
      await expect(tagEditor.applyButton).toBeDisabled();
      await expect(tagEditor.folderPath).toHaveText(fixture.imageName);
      await expect(tagEditor.folderPath).not.toHaveText(/^[A-Za-z0-9_-]{22}$/u);
    });

    await stepLogger.step('Type 00:5:00 as its END: Apply enables and the time reads 00:05:00 without an error', async () => {
      await tagEditorActions.commitCueTime(tagEditor.cueEndInput, '00:5:00');
      await expect(tagEditor.cueEndInput).toHaveValue('00:05:00');
      await expect(tagEditor.applyButton).toBeEnabled();
      await expect(tagEditor.cueAlert).not.toContainText('CUE change not applied');
    });

    await stepLogger.step('Track 2 starts where track 1 now ends, and Apply stays enabled', async () => {
      await tagEditorActions.selectTrackByTitle(TRACKS[1]);
      await expect(tagEditor.cueIndex01Input).toHaveValue('00:05:00');
      await expect(tagEditor.cueEndInput).toHaveValue('00:20:00');
      await expect(tagEditor.applyButton).toBeEnabled();
    });

    await stepLogger.step('An unreadable time says how to write one; the saved time again leaves nothing to apply', async () => {
      await tagEditorActions.commitCueTime(tagEditor.cueIndex01Input, '00:5:99');
      await expect(tagEditor.cueAlert).toContainText('Enter the time as mm:ss or mm:ss:ff (seconds 0-59, frames 0-74).');
      await expect(tagEditor.cueIndex01Input).toHaveValue('00:5:99');
      await expect(tagEditor.applyButton).toBeDisabled();
      await tagEditorActions.commitCueTime(tagEditor.cueIndex01Input, '0:10');
      await expect(tagEditor.cueIndex01Input).toHaveValue('00:10:00');
      await expect(tagEditor.cueAlert).not.toContainText('CUE change not applied');
      await expect(tagEditor.applyButton).toBeDisabled();
      await tagEditorActions.selectTrackByTitle(TRACKS[0]);
      await expect(tagEditor.cueEndInput).toHaveValue('00:10:00');
      await tagEditorActions.close();
    });

    await stepLogger.step('An Album Rating is saved for the CUE album, shows on its card at once and stays after a reload', async () => {
      const openArtist = async () => {
        await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
        await galleryActions.waitForGalleryReady();
      };
      const openEditor = () => tagEditorActions.openForAlbum({
        artist: ARTIST, album: ALBUM, year: YEAR, expectedTrackCount: TRACKS.length, galleryActions, trackModalActions,
      });
      const cardShowsTheRating = (when) => expect.poll(
        // The stars an owner can click are a slider named "Album rating": the number stands beside them.
        async () => (await galleryActions.readAlbumRatingSurface(ARTIST, ALBUM)).text,
        { message: `the card shows the rating ${when}`, timeout: 15000 },
      ).toBe('4/10');
      await openArtist();
      await openEditor();
      await tagEditorActions.setAlbumRating(4);
      await tagEditorActions.applyCueTagsAndWaitForSave();
      await tagEditorActions.close();
      await cardShowsTheRating('at once');
      await openArtist();
      await cardShowsTheRating('after a reload');
      await openEditor();
      await expect(tagEditor.albumRatingInput, 'Edit Tags reads it back').toHaveValue('4');
      await tagEditorActions.close();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
