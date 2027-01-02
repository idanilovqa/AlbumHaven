// MusicBrainz Info (MusicBrainz Delivery 2, U8), through the real UI: the album menu's dialog shows
// each album's stored release, its suggested release groups or none, and its Discogs release; a
// pasted release is verified with the provider, saved, and files the album under its credited band.
// The seeds (musicbrainzIdentityFixture.js, FTC-MBID-009 and FTC-MBID-019) run before the app starts.
import { GalleryActions } from '../actions/galleryActions.js';
import { MusicBrainzInfoActions } from '../actions/musicbrainzInfoActions.js';
import { SearchToolbarActions } from '../actions/searchToolbarActions.js';
import { MUSICBRAINZ_INFO, MUSICBRAINZ_INFO_EDITS } from '../helpers/musicbrainzIdentityFixture.js';
import { GalleryPage } from '../poms/galleryPage.js';
import { MusicBrainzInfoDialog } from '../poms/musicbrainzInfoDialog.js';
import { SearchToolbar } from '../poms/searchToolbar.js';
import { expect, test } from '../support/baseFixtures.js';

const { band, scenes, stored, suggestions, discogs, pasted } = MUSICBRAINZ_INFO;
const BAND = `${band.name} (${band.disambiguation})`;
const ADD = 'Add MusicBrainz Release Group ID';
const EDIT = 'Edit MusicBrainz ID';
const NO_RELEASE = 'No release group matched this album';
const HINT = 'Paste a MusicBrainz release group or release page URL or MBID.';
const REFUSED = 'Enter a MusicBrainz release group or release URL or MBID.';
const WRONG_PAGE = 'That is not a release group or release. Paste a release group or release page.';
const UNKNOWN_ID = 'MusicBrainz has no release group or release with that ID.';
const UNLINKS = 'Saving with an empty field unlinks this album from MusicBrainz.';
const CHANGED = 'This album changed, so nothing was saved. Open MusicBrainz Info again.';
const CHOSEN_AGAIN = 'This album\'s release was changed again since, so this choice cannot be undone.';
const title = ({ title: name, year }) => `${name} (${year})`;

async function openArtist({ galleryActions, searchToolbarActions }, artist) {
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  await searchToolbarActions.search(artist, { submitWithEnter: true });
  await searchToolbarActions.waitForQuery(artist);
  await galleryActions.waitForContextName(artist);
}

// Another tab of the same browser saves ``reference`` for the album, reads ``saved`` in its window, and takes the
// release away again, each in its own MusicBrainz Info.
async function changeInAnotherTab(page, album, reference, releaseTitle, saved) {
  const tab = await page.context().newPage();
  try {
    const gallery = new GalleryActions(new GalleryPage(tab, test.info()));
    const search = new SearchToolbarActions(new SearchToolbar(tab, test.info()));
    const info = new MusicBrainzInfoActions(gallery, new MusicBrainzInfoDialog(tab, test.info()));
    // Found by its own title: a saved release may file the album under another artist. The search is settled by
    // the album standing there: the settled-query watch belongs to the test's own page.
    const find = async () => {
      await gallery.goto('/?surface=albums');
      await gallery.waitForGalleryReady();
      await search.search(album, { submitWithEnter: true });
      await gallery.waitForAlbumVisible(album);
    };
    await find();
    await info.open(album, ADD);
    await info.paste(reference, releaseTitle);
    await info.saveAndWait();
    await find();
    await info.open(album, EDIT);
    expect((await info.read()).lines).toEqual(saved);
    await info.unlinkByEmptyField(UNLINKS);
  } finally {
    await tab.close();
  }
  await page.bringToFront();
}

test('FTC-MBID-009 MusicBrainz Info shows each album\'s release, suggestions or none, and a pasted release moves the album to its band', { tag: '@area:album-details' }, async ({
  galleryActions, musicBrainzInfoActions, searchToolbarActions, settingsModalAppBarActions, stepLogger,
  utilityEditsQueueActions, utilityTabBarActions,
}) => {
  await openArtist({ galleryActions, searchToolbarActions }, band.name);

  await stepLogger.step('An album\'s menu is whole when it opens: MusicBrainz Info stands last, worded by its ID', async () => {
    for (const [album, label] of [[scenes.stored, EDIT], [scenes.bare, ADD]]) {
      const opening = await galleryActions.watchAlbumContextMenuOpen(album);
      expect(opening.entries, 'no entry joins the open menu').toHaveLength(1);
      expect(opening.entries[0].at(-1)).toBe(label);
      expect(opening.sizes, 'the menu keeps its size').toHaveLength(1);
      expect(opening.requests, 'opening the menu asks nothing').toEqual([]);
    }
  });

  await stepLogger.step('An album with a stored release shows it, its band and its Discogs release', async () => {
    await musicBrainzInfoActions.open(scenes.stored, EDIT);
    expect(await musicBrainzInfoActions.read()).toEqual({
      headings: ['MusicBrainz', 'Discogs'],
      lines: [`Release: ${title(stored)}`, `This album belongs to ${BAND}`, `Release: ${title(discogs.stored)}`],
      alerts: [], candidates: [], reference: stored.release, helper: expect.any(String), saveEnabled: false,
    });
    // The field holds a release's ID, so its link opens the release's page, never a release group's.
    expect(await musicBrainzInfoActions.openPageInNewTab()).toBe(`https://musicbrainz.org/release/${stored.release}`);
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('An album with no release says so and asks for one', async () => {
    await musicBrainzInfoActions.open(scenes.bare, ADD);
    expect(await musicBrainzInfoActions.read()).toEqual({
      headings: ['Add MusicBrainz release'], lines: [`This album belongs to ${BAND}`], alerts: [NO_RELEASE],
      candidates: [], reference: '', helper: HINT, saveEnabled: false,
    });
    expect(await musicBrainzInfoActions.openedPage()).toBe('');
    // A pasted page address names its kind itself.
    await musicBrainzInfoActions.type(`https://musicbrainz.org/release-group/${stored.group}`);
    expect(await musicBrainzInfoActions.openedPage()).toBe(`https://musicbrainz.org/release-group/${stored.group}`);
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('An album with suggestions lists the release groups, best first', async () => {
    await musicBrainzInfoActions.open(scenes.suggested, ADD);
    const shown = await musicBrainzInfoActions.read();
    expect(shown).toEqual(expect.objectContaining({ headings: ['Add MusicBrainz release'], alerts: [NO_RELEASE],
      reference: '', saveEnabled: false }));
    // A release with fewer than six in ten of the album's songs is not listed: the stored one with half of them.
    const supported = suggestions.filter((item) => item.tracksAgree * 100 >= item.trackCount * 60);
    expect(supported, 'one stored suggestion falls short').toHaveLength(suggestions.length - 1);
    expect(shown.candidates).toEqual(supported.map((item) => expect.stringMatching(new RegExp(
      `${item.title.replace(/[()]/g, '\\$&')}.*${item.year}.*${item.mbid}.*${item.titleAgrees
        ? `Title and ${item.trackCount} tracks agree` : `${item.tracksAgree} of ${item.trackCount} tracks agree`}`))));
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('An album known only to Discogs shows its Discogs release', async () => {
    await musicBrainzInfoActions.open(scenes.discogs, ADD);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({
      headings: ['Add MusicBrainz release', 'Discogs'],
      lines: [`This album belongs to ${BAND}`, `Release: ${title(discogs.only)}`], alerts: [NO_RELEASE],
    }));
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('A pasted release credited to another band says the album changes ownership', async () => {
    await musicBrainzInfoActions.open(scenes.pasted, ADD);
    await musicBrainzInfoActions.paste(pasted.release, title(pasted));
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({
      lines: [`Release: ${title(pasted)}`, `This album will change ownership from ${band.name} to ${pasted.artist.name}`],
      // Its tracks fit the release: no tracklist warning beside the "no release" note.
      alerts: [NO_RELEASE], reference: pasted.release, saveEnabled: true,
    }));
  });

  await stepLogger.step('Nonsense in its place is refused with its reason, and closing without saving keeps no release', async () => {
    const none = { lines: [`This album belongs to ${BAND}`], alerts: [NO_RELEASE], saveEnabled: false };
    await musicBrainzInfoActions.expectRefused('lanterns, not a link', REFUSED);
    expect(await musicBrainzInfoActions.read(), 'the verified release is gone').toEqual(expect.objectContaining(none));
    await musicBrainzInfoActions.closeDialog();
    await musicBrainzInfoActions.open(scenes.pasted, ADD);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({ ...none, reference: '', helper: HINT }));
  });

  await stepLogger.step('Saving a pasted link files the album under that band, and MusicBrainz Info shows the release', async () => {
    await musicBrainzInfoActions.paste(`https://musicbrainz.org/release/${pasted.release}`, title(pasted));
    await musicBrainzInfoActions.saveAndWait();
    await openArtist({ galleryActions, searchToolbarActions }, pasted.artist.name);
    await musicBrainzInfoActions.open(scenes.pasted, EDIT);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({
      headings: ['MusicBrainz'], lines: [`Release: ${title(pasted)}`, `This album belongs to ${pasted.artist.name}`],
      alerts: [], reference: pasted.release, saveEnabled: false,
    }));
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('The Edits Queue lists what the saved release corrects, with no other save, scan or restart', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.waitForUsable('case');
    await utilityEditsQueueActions.expectChangeState('case', scenes.pasted, pasted.misspelt.shown, 'Applied');
  });
});

test('FTC-MBID-019 MusicBrainz Info refuses another kind of page and an unknown ID, warns of another track count, saves nothing over a change made meanwhile, and a choice unlinked since cannot be undone', { tag: '@area:album-details' }, async ({
  galleryActions, musicBrainzInfoActions, page, searchToolbarActions, settingsModalAppBarActions, stepLogger,
  utilityLogHistoryActions, utilityTabBarActions,
}) => {
  const { scenes, shortCount, unknown } = MUSICBRAINZ_INFO_EDITS;
  const unlinked = { headings: ['Add MusicBrainz release'], alerts: [NO_RELEASE], reference: '', saveEnabled: false };
  await openArtist({ galleryActions, searchToolbarActions }, band.name);
  // The chosen album goes first, before any unlink starts a look-up of the band's albums.
  await stepLogger.step('A saved release is taken away by saving an empty field, and the album asks for one again', async () => {
    await musicBrainzInfoActions.open(scenes.chosen, ADD);
    await musicBrainzInfoActions.paste(pasted.release, title(pasted));
    await musicBrainzInfoActions.saveAndWait();
    await openArtist({ galleryActions, searchToolbarActions }, pasted.artist.name);
    await musicBrainzInfoActions.open(scenes.chosen, EDIT);
    expect((await musicBrainzInfoActions.read()).reference).toBe(pasted.release);
    await musicBrainzInfoActions.unlinkByEmptyField(UNLINKS);
    // Unlinked, it is its own band's album again, and its menu asks for an ID.
    await openArtist({ galleryActions, searchToolbarActions }, band.name);
    await musicBrainzInfoActions.open(scenes.chosen, ADD);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining(unlinked));
    await musicBrainzInfoActions.closeDialog();
  });

  await musicBrainzInfoActions.open(scenes.short, ADD);

  await stepLogger.step('A page of another kind and an ID MusicBrainz does not know are refused, each with its reason', async () => {
    await musicBrainzInfoActions.expectRefused(`https://musicbrainz.org/artist/${pasted.artist.mbid}`, WRONG_PAGE);
    await musicBrainzInfoActions.expectRefused(unknown, UNKNOWN_ID);
    expect(await musicBrainzInfoActions.read(), 'neither left a release in the window').toEqual(expect.objectContaining({
      lines: [`This album belongs to ${BAND}`], alerts: [NO_RELEASE], saveEnabled: false }));
  });

  await stepLogger.step('A release with another number of tracks warns with both counts and can still be saved', async () => {
    await musicBrainzInfoActions.paste(pasted.release, title(pasted));
    const shown = await musicBrainzInfoActions.read();
    // Fewer songs than the release lists: it is not this album, so saving it moves the album nowhere.
    expect(shown.lines).toEqual([`Release: ${title(pasted)}`,
      `Its songs differ, so this album stays where it is. The release is by ${pasted.artist.name}`]);
    expect(shown.alerts).toEqual([NO_RELEASE,
      `This album has ${shortCount} tracks; the release lists ${pasted.tracks.length}. Saving still links it.`]);
    expect(shown.saveEnabled).toBe(true);
  });

  await stepLogger.step('Saved over a change made meanwhile, it says so, stays open and saves nothing', async () => {
    // Saved there, the album is still the band's own, and its window says whose the chosen release is.
    await changeInAnotherTab(page, scenes.short, pasted.release, title(pasted), [`Release: ${title(pasted)}`,
      `This album stays under ${band.name}. Its chosen release is by ${pasted.artist.name}`]);
    await musicBrainzInfoActions.expectSaveRefused(CHANGED);
    await musicBrainzInfoActions.closeDialog();
    await musicBrainzInfoActions.open(scenes.short, ADD);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining(unlinked));
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('Log History offers no Undo of that choice and says the release changed again since', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('log-history');
    await utilityLogHistoryActions.waitForReady();
    await utilityLogHistoryActions.selectEntryByAction('MusicBrainz release chosen', { timeout: 60000 });
    await utilityLogHistoryActions.expectUndoRefused(CHOSEN_AGAIN);
  });
});

test('FTC-MBID-089 a pasted link to a release of the album\'s own band names the release and the band before saving, and closing then keeps nothing', { tag: '@area:album-details' }, async ({
  galleryActions, musicBrainzInfoActions, searchToolbarActions, stepLogger,
}) => {
  const own = pasted.artist.name;
  const none = { lines: [`This album belongs to ${own}`], alerts: [NO_RELEASE], reference: '', saveEnabled: false };
  await openArtist({ galleryActions, searchToolbarActions }, own);

  await stepLogger.step('The album has no release yet: the window names its band alone, and Save is off', async () => {
    await musicBrainzInfoActions.open(pasted.title, ADD);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({ ...none, helper: HINT }));
  });

  await stepLogger.step('A pasted link to a release of the same band is checked: the window names the release and the band, and Save turns on', async () => {
    await musicBrainzInfoActions.paste(`https://musicbrainz.org/release/${pasted.release}`, title(pasted));
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({
      lines: [`Release: ${title(pasted)}`, `This album belongs to ${own}`],
      alerts: [NO_RELEASE], saveEnabled: true,
    }));
  });

  await stepLogger.step('Closing with the checked release in the window saves nothing: opened again, the album has no release', async () => {
    await musicBrainzInfoActions.closeDialog();
    // Still under its band, and its menu still offers to add a release.
    await openArtist({ galleryActions, searchToolbarActions }, own);
    await musicBrainzInfoActions.open(pasted.title, ADD);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({ ...none, helper: HINT }));
    await musicBrainzInfoActions.closeDialog();
  });
});
