import { expect, test } from '../support/baseFixtures.js';
import { NavigationFrameActions } from '../actions/navigationFrameActions.js';
import { createWatchedAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';
import { featuredOnViolations } from '../helpers/navigationFrameChecks.js';

// ID-001: a slash inside one band's name.
const SLASH_BAND = Object.freeze({ artist: 'To/Die/For', album: 'Watcher Slash Identity', year: 2001 });
// ID-009: a release credited to two artists whose tracks each name one of them.
const JOINT = Object.freeze({
  album: 'Watcher Joint Every Track', year: 2003, members: Object.freeze(['Odric Vale', 'Senna Hollis']),
});
const JOINT_CREDIT = JOINT.members.join(' / ');
// SMALL-SOUNDTRACK-ALBUM-ARTIST, INT-017, INT-003: a score whose third track has a guest singer and
// whose fourth track has another performer.
const SCORE = Object.freeze({
  album: 'Halloway Score Collection', year: 2012, composer: 'Corwin Halloway',
  guest: 'Ivo Brightwater', other: 'Lena Marrowfield',
});
// ID-016: data without the accent the search uses.
const UNACCENTED = Object.freeze({ artist: 'Marsegen Trio', query: 'Marségen Trio', album: 'Marsegen Field Notes', year: 2015 });
// GROUP-WAGNER: two albums in one folder whose name is the only place a word appears.
const SHARED_FOLDER = Object.freeze({
  folder: 'Quixbury Folder', folderWord: 'Quixbury', artist: 'Tamsin Oakhurst', year: 2009,
  first: 'Lyrical Quill Songs', second: 'Nibelung Echo Excerpts',
});
// INT-019: only the literal word matches.
const INFINITY = Object.freeze({
  query: 'infinity',
  literal: { artist: 'Corvane Lights', album: 'Infinity Lantern', year: 2016 },
  symbol: { artist: 'Teslow Lights', album: '∞ Lantern', year: 2017 },
});
// UI-025: Featured On releases whose alphabetical order is the reverse of their release order.
const FEATURED_ARTIST = 'Pellam Ashgrove';
const FEATURED_OWN = 'Ashgrove Own Record';
const FEATURED_RELEASES = Object.freeze([
  { album: 'Zephyr Guest Release', year: 1995, albumArtist: 'Rusk Tamberlane', trackArtists: [FEATURED_ARTIST, 'Rusk Tamberlane'] },
  { album: 'Aardvark Guest Release', year: 2018, albumArtist: 'Quenby Holt', trackArtists: ['Quenby Holt', FEATURED_ARTIST] },
]);

test('FTC-SEARCH-NAV-052 watcher identities keep slash names joint credits soundtrack guests accents and folder names apart', {
  tag: '@area:gallery-search',
}, async ({
  appBarActions, context, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle,
  navigationPanelActions, searchToolbarActions, stepLogger, trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(300000);
  const { trackModal } = trackModalActions;
  const searchFor = async (query) => {
    await searchToolbarActions.search(query, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(query);
  };
  const openAlbum = async (album) => {
    await galleryActions.waitForAlbumVisible(album, { timeout: 60000 });
    await galleryActions.clickAlbumDetailsByAlbumName(album);
    await trackModalActions.waitForLoadedSummary();
  };
  const readCredits = async () => {
    const credits = [];
    for (let index = 0; index < await trackModal.trackRows.count(); index += 1) {
      credits.push((await trackModalActions.readTrackCreditAt(index)).secondaryArtist);
    }
    return credits;
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add the identity albums to a watched folder', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);
      fixture = await createWatchedAlbumFixture({
        artist: 'Watcher Identity Cases',
        trackArtist: SLASH_BAND.artist,
        albumArtist: SLASH_BAND.artist,
        album: SLASH_BAND.album,
        year: SLASH_BAND.year,
        trackTitles: ['Slash First Signal', 'Slash Second Signal'],
        context,
        managedAppLifecycle,
      });
      await fixture.createSiblingAlbum({
        album: JOINT.album, year: JOINT.year, albumArtist: JOINT_CREDIT,
        trackTitles: ['Joint First Signal', 'Joint Second Signal', 'Joint Third Signal'],
        // As in the owner's library: each track tag names one of the two artists the album credits.
        trackArtists: [JOINT.members[0], JOINT.members[1], JOINT.members[0]],
      });
      await fixture.createSiblingAlbum({
        album: SCORE.album, year: SCORE.year, albumArtist: SCORE.composer,
        trackTitles: ['Score Opening', 'Score Theme', 'Score Guest Song', 'Score Other Song'],
        trackArtists: [SCORE.composer, SCORE.composer, SCORE.guest, SCORE.other],
      });
      await fixture.createSiblingAlbum({
        album: UNACCENTED.album, year: UNACCENTED.year, albumArtist: UNACCENTED.artist,
        trackTitles: ['Unaccented Signal'], trackArtist: UNACCENTED.artist,
      });
      await fixture.createSiblingAlbum({
        album: SHARED_FOLDER.first, folderName: SHARED_FOLDER.folder, year: SHARED_FOLDER.year,
        albumArtist: SHARED_FOLDER.artist, trackArtist: SHARED_FOLDER.artist,
        trackTitles: ['Quill First', 'Quill Second', 'Echo First', 'Echo Second'],
        trackAlbums: [SHARED_FOLDER.first, SHARED_FOLDER.first, SHARED_FOLDER.second, SHARED_FOLDER.second],
      });
      for (const target of [INFINITY.literal, INFINITY.symbol]) {
        await fixture.createSiblingAlbum({
          album: target.album, folderName: target.artist, year: target.year,
          albumArtist: target.artist, trackArtist: target.artist, trackTitles: ['Lantern Signal'],
        });
      }
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await appBarActions.waitForScanAndCoverRefreshIdle();
      // The library tree takes new artists on its next full load, as a reload gives.
      await expect.poll(async () => {
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady();
        const names = await navigationPanelActions.readHydratedSidebarArtistNames();
        return [SLASH_BAND.artist, ...JOINT.members, SCORE.composer, UNACCENTED.artist, SHARED_FOLDER.artist,
          INFINITY.literal.artist, INFINITY.symbol.artist].filter(name => !names.includes(name));
      }, { timeout: 90000, intervals: [1000, 2000] }).toEqual([]);
    });

    await stepLogger.step('ID-001: "To/Die/For" is one artist, with no "To", "Die" or "For"', async () => {
      const names = await navigationPanelActions.readHydratedSidebarArtistNames();
      expect(names.filter(name => name === SLASH_BAND.artist)).toHaveLength(1);
      expect(names.filter(name => ['To', 'Die', 'For'].includes(name))).toEqual([]);
      await searchFor(SLASH_BAND.artist);
      await galleryActions.waitForAlbumVisible(SLASH_BAND.album, { timeout: 60000 });
      const searched = await navigationPanelActions.readHydratedSidebarArtistNames();
      expect(searched).toContain(SLASH_BAND.artist);
      expect(searched.filter(name => ['To', 'Die', 'For'].includes(name))).toEqual([]);
    });

    await stepLogger.step('ID-009: both artists of a joint credit are separate artists and every track shows both', async () => {
      await searchFor(JOINT.album);
      const names = await navigationPanelActions.readHydratedSidebarArtistNames();
      expect(names).toEqual(expect.arrayContaining([...JOINT.members]));
      expect(names).not.toContain(JOINT_CREDIT);
      await openAlbum(JOINT.album);
      const credits = await readCredits();
      expect(credits).toHaveLength(3);
      // Every track carries both artists, never one of them alone.
      expect(credits.filter(credit => !JOINT.members.every(member => credit.includes(member)))).toEqual([]);
      await trackModalActions.close();
    });

    await stepLogger.step('SMALL-SOUNDTRACK-ALBUM-ARTIST: the score is credited to its composer and the guest only on the guest track', async () => {
      await searchFor(SCORE.album);
      await galleryActions.waitForAlbumVisible(SCORE.album, { timeout: 60000 });
      expect(await galleryActions.readAlbumCreditByName(SCORE.album)).toBe(SCORE.composer);
      await openAlbum(SCORE.album);
      expect(await readCredits()).toEqual(['', '', SCORE.guest, SCORE.other]);
      await trackModalActions.close();
    });

    await stepLogger.step('INT-017 and INT-003: a guest search shows only the guest and highlights only the guest track', async () => {
      await searchFor(SCORE.guest);
      const names = await navigationPanelActions.readHydratedSidebarArtistNames();
      expect(names).toContain(SCORE.guest);
      expect(names).not.toContain(SCORE.other);
      await openAlbum(SCORE.album);
      for (const [index, matched] of [false, false, true, false].entries()) {
        if (matched) await expect(trackModal.trackRows.nth(index)).toHaveClass(/album-track-table__row--search-match/);
        else await expect(trackModal.trackRows.nth(index)).not.toHaveClass(/album-track-table__row--search-match/);
      }
      await trackModalActions.close();
    });

    await stepLogger.step('ID-016: the accented spelling finds the artist stored without the accent', async () => {
      await searchFor(UNACCENTED.query);
      await galleryActions.waitForAlbumVisible(UNACCENTED.album, { timeout: 60000 });
      expect(await navigationPanelActions.readHydratedSidebarArtistNames()).toContain(UNACCENTED.artist);
    });

    await stepLogger.step('GROUP-WAGNER: a word only in the folder name finds nothing, and folder-mates stay separate albums', async () => {
      await searchFor(SHARED_FOLDER.folderWord);
      await expect(galleryActions.galleryPage.libraryLoaderTitle).toHaveText('Nothing found');
      for (const album of [SHARED_FOLDER.first, SHARED_FOLDER.second]) {
        await searchFor(album);
        await openAlbum(album);
        await expect(trackModal.trackRows).toHaveCount(2);
        await trackModalActions.close();
        expect(await galleryActions.readAlbumIdentityCardCount({
          artist: SHARED_FOLDER.artist, album, year: String(SHARED_FOLDER.year),
        })).toBe(1);
      }
    });

    await stepLogger.step('INT-019: "infinity" finds the album that says it, not the one titled with the symbol', async () => {
      await searchFor(INFINITY.query);
      await galleryActions.waitForAlbumVisible(INFINITY.literal.album, { timeout: 60000 });
      const names = await navigationPanelActions.readHydratedSidebarArtistNames();
      expect(names).toContain(INFINITY.literal.artist);
      expect(names).not.toContain(INFINITY.symbol.artist);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-SEARCH-NAV-053 Featured On is right on the first painted frame and in release order and an old search clears after a restart', {
  tag: '@area:gallery-search',
}, async ({
  appBarActions, context, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle,
  navigationPanelActions, page, searchToolbarActions, stepLogger,
}, testInfo) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(300000);
  const frames = new NavigationFrameActions(page, testInfo);
  const expectedSections = [
    { title: null, albums: [FEATURED_OWN] },
    { title: 'Featured On', albums: FEATURED_RELEASES.map(({ album }) => album) },
  ];
  const featuredAlbums = FEATURED_RELEASES.map(({ album }) => album);
  const artistSection = frame => frame.sections.find(section => section.name === FEATURED_ARTIST);
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add an artist with an own album and two guest releases', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);
      fixture = await createWatchedAlbumFixture({
        artist: 'Watcher Featured Order',
        trackArtist: FEATURED_ARTIST,
        albumArtist: FEATURED_ARTIST,
        album: FEATURED_OWN,
        year: 2005,
        trackTitles: ['Own First', 'Own Second'],
        context,
        managedAppLifecycle,
      });
      for (const release of FEATURED_RELEASES) {
        await fixture.createSiblingAlbum({ ...release, trackTitles: ['Guest First', 'Guest Second'] });
      }
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await expect.poll(async () => {
        await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(FEATURED_ARTIST)}`);
        await galleryActions.waitForGalleryReady();
        const settled = await frames.readSettled();
        return artistSection(settled)?.blocks || null;
      }, { timeout: 90000, intervals: [1000, 2000] }).toEqual(expectedSections);
    });

    await stepLogger.step('UI-025: opening the artist page paints Featured On correctly from its first frame', async () => {
      const recording = await frames.gotoAndRecord(`/?surface=albums&artist=${encodeURIComponent(FEATURED_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      const recorded = await frames.finishWhenQuiet(recording);
      expect(featuredOnViolations(recorded, FEATURED_ARTIST, featuredAlbums)).toEqual([]);
      expect(artistSection(recorded.at(-1)).blocks).toEqual(expectedSections);
    });

    await stepLogger.step('UI-025: choosing the artist in the tree paints Featured On correctly from its first frame', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const recording = await frames.record();
      await navigationPanelActions.selectSidebarArtistByName(FEATURED_ARTIST);
      await navigationPanelActions.waitForSidebarSelection(FEATURED_ARTIST);
      await galleryActions.waitForAlbumVisible(FEATURED_OWN, { timeout: 60000 });
      const recorded = await frames.finishWhenQuiet(recording);
      expect(featuredOnViolations(recorded, FEATURED_ARTIST, featuredAlbums)).toEqual([]);
      expect(artistSection(recorded.at(-1)).blocks).toEqual(expectedSections);
    });

    await stepLogger.step('SEARCH-CLEAR-RESTART-01: after a server restart, clearing the old search brings back the whole library', async () => {
      await searchToolbarActions.search(FEATURED_ARTIST, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(FEATURED_ARTIST);
      await galleryActions.waitForAlbumVisible(FEATURED_OWN, { timeout: 60000 });
      await managedAppLifecycle.restart();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await searchToolbarActions.clearSearchWithEnter({ timeout: 60000 });
      await navigationPanelActions.waitForAllArtistsVisibility(true, { timeout: 60000 });
      await galleryActions.waitForGalleryReady({ timeout: 60000 });
      const settled = await frames.readSettled();
      expect(settled.tree).toEqual(expect.arrayContaining([FEATURED_ARTIST, ...FEATURED_RELEASES.map(({ albumArtist }) => albumArtist)]));
      expect(settled.loaderVisible).toBe(false);
      expect(settled.cardTitles.length).toBeGreaterThan(0);
      expect(new URL(page.url()).searchParams.get('q')).toBeNull();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
