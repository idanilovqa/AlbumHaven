// MusicBrainz Info (MusicBrainz Delivery 2, U8), through the real UI: the album menu's dialog shows
// each album's stored release, its suggested release groups or none, and its Discogs release; a
// pasted release is verified with the provider, saved, and files the album under its credited band.
// The seed (musicbrainzIdentityFixture.js, FTC-MBID-009) runs before the app starts.
import { expect, test } from '../support/baseFixtures.js';
import { MUSICBRAINZ_INFO } from '../helpers/musicbrainzIdentityFixture.js';

const { band, scenes, stored, suggestions, discogs, pasted } = MUSICBRAINZ_INFO;
const BAND = `Artist: ${band.name} ${band.disambiguation}`;
const ADD = 'Add MusicBrainz Release Group ID';
const EDIT = 'Edit MusicBrainz ID';
const NO_RELEASE = 'No release group matched this album';
const HINT = 'Paste a MusicBrainz release group or release page URL or MBID.';
const OTHER_SITE = 'Only a MusicBrainz release group or release goes here. Connect any other page under Remote resources.';
const REFUSED = 'Enter a MusicBrainz release group or release URL or MBID.';
const NO_RESOURCES = 'No connected resources yet.';
const released = ({ title, year }) => `Release: ${title} ${year}`;

async function openArtist({ galleryActions, searchToolbarActions }, artist) {
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  await searchToolbarActions.search(artist, { submitWithEnter: true });
  await searchToolbarActions.waitForQuery(artist);
  await galleryActions.waitForContextName(artist);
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
      headings: ['MusicBrainz', 'Discogs', 'Remote resources'],
      facts: [released(stored), BAND, released(discogs.stored)], lines: [stored.title, discogs.stored.title],
      alerts: [], candidates: [], reference: stored.release, helper: expect.any(String), saveEnabled: false,
    });
    // The field holds a release's ID, so its link opens the release's page, never a release group's.
    expect(await musicBrainzInfoActions.openPageInNewTab()).toBe(`https://musicbrainz.org/release/${stored.release}`);
    await musicBrainzInfoActions.closeDialog();
    // One click opens one tab: a second one would stay in front of the app for the rest of the session.
    expect(musicBrainzInfoActions.openTabs(), 'the click opened no second tab').toBe(1);
  });

  await stepLogger.step('An album with no release says so and asks for one', async () => {
    await musicBrainzInfoActions.open(scenes.bare, ADD);
    expect(await musicBrainzInfoActions.read()).toEqual({
      headings: ['Add MusicBrainz release', 'Remote resources'], facts: [BAND], lines: [NO_RESOURCES], alerts: [NO_RELEASE],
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
    expect(shown).toEqual(expect.objectContaining({ headings: ['Add MusicBrainz release', 'Remote resources'], alerts: [NO_RELEASE],
      reference: '', saveEnabled: false }));
    expect(shown.candidates).toEqual(suggestions.map((item) => expect.stringMatching(new RegExp(
      `${item.title.replace(/[()]/g, '\\$&')}.*${item.year}.*${item.mbid}.*${item.titleAgrees
        ? `Title and ${item.trackCount} tracks agree` : `${item.tracksAgree} of ${item.trackCount} tracks agree`}`))));
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('An album known only to Discogs shows its Discogs release', async () => {
    await musicBrainzInfoActions.open(scenes.discogs, ADD);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({
      headings: ['Add MusicBrainz release', 'Discogs', 'Remote resources'],
      facts: [BAND, released(discogs.only)], lines: [discogs.only.title], alerts: [NO_RELEASE],
    }));
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('A pasted release credited to another band says the album changes ownership', async () => {
    await musicBrainzInfoActions.open(scenes.pasted, ADD);
    await musicBrainzInfoActions.paste(pasted.release, pasted.title);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({
      facts: [released(pasted), `Artist: ${pasted.artist.name}`],
      lines: [`This album will change ownership from ${band.name} to ${pasted.artist.name}`, NO_RESOURCES],
      // Its tracks fit the release: no tracklist warning beside the "no release" note.
      alerts: [NO_RELEASE], reference: pasted.release, saveEnabled: true,
    }));
  });

  await stepLogger.step('Nonsense in its place is refused with its reason, and closing without saving keeps no release', async () => {
    const none = { facts: [BAND], lines: [NO_RESOURCES], alerts: [NO_RELEASE], saveEnabled: false };
    await musicBrainzInfoActions.expectRefused('https://www.discogs.com/release/9100901', OTHER_SITE);
    await musicBrainzInfoActions.expectRefused('lanterns, not a link', REFUSED);
    expect(await musicBrainzInfoActions.read(), 'the verified release is gone').toEqual(expect.objectContaining(none));
    await musicBrainzInfoActions.closeDialog();
    await musicBrainzInfoActions.open(scenes.pasted, ADD);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({ ...none, reference: '', helper: HINT }));
  });

  await stepLogger.step('Saving a pasted link files the album under that band, and MusicBrainz Info shows the release', async () => {
    await musicBrainzInfoActions.paste(`https://musicbrainz.org/release/${pasted.release}`, pasted.title);
    await musicBrainzInfoActions.saveAndWait();
    await openArtist({ galleryActions, searchToolbarActions }, pasted.artist.name);
    await musicBrainzInfoActions.open(scenes.pasted, EDIT);
    expect(await musicBrainzInfoActions.read()).toEqual(expect.objectContaining({
      headings: ['MusicBrainz', 'Remote resources'],
      facts: [released(pasted), `Artist: ${pasted.artist.name}`], lines: [pasted.title],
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
