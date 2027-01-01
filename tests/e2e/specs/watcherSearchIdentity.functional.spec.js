import { expect, test } from '../support/baseFixtures.js';
import { NavigationFrameActions } from '../actions/navigationFrameActions.js';
import { createWatchedAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';
import { artistSectionOf, featuredOnViolations } from '../helpers/navigationFrameChecks.js';

// ID-001: a slash inside one band's name.
const SLASH_BAND = Object.freeze({ artist: 'To/Die/For', album: 'Watcher Slash Identity', year: 2001 });
// ID-009 (owner, 2026-11-29): two releases credited "Odric Vale / Senna Hollis" whose tracks each name
// one of them: one in equal shares (no owner: every track names its artist) and one Odric Vale owns
// with more tracks (only Senna Hollis's track names its artist). The credit is never a third artist.
const JOINT_MEMBERS = Object.freeze(['Odric Vale', 'Senna Hollis']);
const JOINT_CREDIT = JOINT_MEMBERS.join(' / ');
const JOINT_RELEASES = Object.freeze([
  { album: 'Watcher Joint Even Shares', year: 2003, trackArtists: [...JOINT_MEMBERS, ...JOINT_MEMBERS],
    credits: [...JOINT_MEMBERS, ...JOINT_MEMBERS] },
  { album: 'Watcher Joint Majority Owner', year: 2004, trackArtists: [JOINT_MEMBERS[0], JOINT_MEMBERS[1], JOINT_MEMBERS[0]],
    credits: ['', JOINT_MEMBERS[1], ''] },
]);
// SMALL-SOUNDTRACK-ALBUM-ARTIST, INT-017, INT-003: a score whose third track has a guest singer and
// whose fourth track has another performer.
const SCORE = Object.freeze({
  album: 'Halloway Score Collection', year: 2012, composer: 'Corwin Halloway',
  guest: 'Ivo Brightwater', other: 'Lena Marrowfield',
});
// SMALL-SOUNDTRACK-ALBUM-ARTIST with a joint tag ("Howard Shore / Billy Boyd"): the composer owns it,
// and only the guest's track names its artist.
const JOINT_SCORE = Object.freeze({ album: 'Halloway Joint Tag Score', year: 2013 });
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
// UI-HELLOWEEN-VERSIONS: one artist's two same-titled albums from different years, with no song in common.
const SAME_TITLE = Object.freeze({
  artist: 'Kestrel Pumpkin', album: 'Kestrel Pumpkin',
  releases: Object.freeze([
    { year: 2021, tracks: ['Pumpkin Later First', 'Pumpkin Later Second'] },
    { year: 1985, tracks: ['Pumpkin Early First', 'Pumpkin Early Second'] },
  ]),
});
// CHAT-07: a name too long for its tree row, with descenders.
const LONG_NAME = Object.freeze({
  artist: 'Gwyneth Pengally and the Hyperborean Glyph Society Orchestra of Quaying Hollow', album: 'Glyph Society Signals', year: 2019,
});
// UI-025: Featured On releases whose alphabetical order is the reverse of their release order.
const FEATURED_ARTIST = 'Pellam Ashgrove';
const FEATURED_OWN = 'Ashgrove Own Record';
const FEATURED_RELEASES = Object.freeze([
  { album: 'Zephyr Guest Release', year: 1995, albumArtist: 'Rusk Tamberlane', trackArtists: [FEATURED_ARTIST, 'Rusk Tamberlane'] },
  { album: 'Aardvark Guest Release', year: 2018, albumArtist: 'Quenby Holt', trackArtists: ['Quenby Holt', FEATURED_ARTIST] },
]);

// Owner regression (2026-11-30): the Japanese artist 天門 (Tenmon) appeared in the artist tree as "??".
// One album's track-artist frames hold only "??" (a Latin-1 tagger lost every character); the other
// album's only artist tags are APEv2 values stored NUL-separated, "??" then the real name.
const TENMON = Object.freeze({
  artist: '天門',
  lostFrames: Object.freeze({ album: 'Tenmon Lost Frames', year: 2007, trackTitles: ['Lost Frame Theme', 'Lost Frame Ending'] }),
  nulValues: Object.freeze({ album: 'Tenmon NUL Values', year: 2008, trackTitles: ['NUL Value Theme', 'NUL Value Ending'] }),
});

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
  // INT-019: the album titled with the symbol, in a folder of its own.
  let symbolFixture;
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
      for (const release of JOINT_RELEASES) {
        await fixture.createSiblingAlbum({
          album: release.album, year: release.year, albumArtist: JOINT_CREDIT,
          trackTitles: release.trackArtists.map((_artist, index) => `${release.album} Signal ${index + 1}`),
          trackArtists: release.trackArtists,
        });
      }
      await fixture.createSiblingAlbum({
        album: SCORE.album, year: SCORE.year, albumArtist: SCORE.composer,
        trackTitles: ['Score Opening', 'Score Theme', 'Score Guest Song', 'Score Other Song'],
        trackArtists: [SCORE.composer, SCORE.composer, SCORE.guest, SCORE.other],
      });
      await fixture.createSiblingAlbum({
        album: JOINT_SCORE.album, year: JOINT_SCORE.year, albumArtist: `${SCORE.composer} / ${SCORE.guest}`,
        trackTitles: ['Joint Score One', 'Joint Score Two', 'Joint Score Three', 'Joint Score Guest'],
        trackArtists: [SCORE.composer, SCORE.composer, SCORE.composer, SCORE.guest],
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
      await fixture.createSiblingAlbum({
        album: INFINITY.literal.album, folderName: INFINITY.literal.artist, year: INFINITY.literal.year,
        albumArtist: INFINITY.literal.artist, trackArtist: INFINITY.literal.artist, trackTitles: ['Lantern Signal'],
      });
      symbolFixture = await createWatchedAlbumFixture({
        artist: INFINITY.symbol.artist,
        trackArtist: INFINITY.symbol.artist,
        albumArtist: INFINITY.symbol.artist,
        album: INFINITY.symbol.album,
        year: INFINITY.symbol.year,
        trackTitles: ['Lantern Signal'],
        ownedDirectoryName: 'watcher-artist-collation-curly',
        context,
        managedAppLifecycle,
      });
      for (const release of SAME_TITLE.releases) {
        await fixture.createSiblingAlbum({
          album: SAME_TITLE.album, folderName: `${SAME_TITLE.album} (${release.year})`, year: release.year,
          albumArtist: SAME_TITLE.artist, trackArtist: SAME_TITLE.artist, trackTitles: release.tracks,
        });
      }
      await fixture.createSiblingAlbum({
        album: LONG_NAME.album, year: LONG_NAME.year, albumArtist: LONG_NAME.artist,
        trackArtist: LONG_NAME.artist, trackTitles: ['Glyph Signal'],
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await appBarActions.waitForScanAndCoverRefreshIdle();
      // The library tree takes new artists on its next full load, as a reload gives.
      await expect.poll(async () => {
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady();
        const names = await navigationPanelActions.readHydratedSidebarArtistNames();
        return [SLASH_BAND.artist, ...JOINT_MEMBERS, SCORE.composer, UNACCENTED.artist, SHARED_FOLDER.artist,
          INFINITY.literal.artist, INFINITY.symbol.artist, SAME_TITLE.artist, LONG_NAME.artist].filter(name => !names.includes(name));
      }, { timeout: 90000, intervals: [1000, 2000] }).toEqual([]);
      // ID-009: the library's own tree never lists the joint credit as an artist.
      expect(await navigationPanelActions.readHydratedSidebarArtistNames()).not.toContain(JOINT_CREDIT);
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

    await stepLogger.step('ID-009: a joint "A / B" credit is never a third artist, and only tracks not by the owner name their artist', async () => {
      for (const release of JOINT_RELEASES) {
        await searchFor(release.album);
        const names = await navigationPanelActions.readHydratedSidebarArtistNames();
        expect(names).toEqual(expect.arrayContaining([...JOINT_MEMBERS]));
        expect(names).not.toContain(JOINT_CREDIT);
        await openAlbum(release.album);
        expect(await readCredits()).toEqual(release.credits);
        await trackModalActions.close();
      }
    });

    await stepLogger.step('SMALL-SOUNDTRACK-ALBUM-ARTIST: the score is credited to its composer and the guest only on the guest track', async () => {
      await searchFor(SCORE.album);
      await galleryActions.waitForAlbumVisible(SCORE.album, { timeout: 60000 });
      expect(await galleryActions.readAlbumCreditByName(SCORE.album)).toBe(SCORE.composer);
      await openAlbum(SCORE.album);
      expect(await readCredits()).toEqual(['', '', SCORE.guest, SCORE.other]);
      await trackModalActions.close();
      // The same score tagged "composer / guest": still the composer's, the guest only on the guest track.
      await searchFor(JOINT_SCORE.album);
      await galleryActions.waitForAlbumVisible(JOINT_SCORE.album, { timeout: 60000 });
      expect(await galleryActions.readAlbumCreditByName(JOINT_SCORE.album)).toBe(SCORE.composer);
      expect(await navigationPanelActions.readHydratedSidebarArtistNames()).not.toContain(`${SCORE.composer} / ${SCORE.guest}`);
      await openAlbum(JOINT_SCORE.album);
      expect(await readCredits()).toEqual(['', '', '', SCORE.guest]);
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

    await stepLogger.step('UI-HELLOWEEN-VERSIONS: same-titled albums from different years open alike, neither as a version of the other', async () => {
      await searchFor(SAME_TITLE.album);
      await galleryActions.waitForAlbumVisible(SAME_TITLE.album, { timeout: 60000 });
      // The later album first, as the owner opened it, and each straight from the search's gallery.
      for (const release of SAME_TITLE.releases) {
        const identity = { artist: SAME_TITLE.artist, album: SAME_TITLE.album, year: release.year };
        expect(await galleryActions.readAlbumIdentityCardCount(identity)).toBe(1);
        await galleryActions.selectAlbumDetailsByIdentity(identity);
        expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(release.tracks.length);
        expect(await trackModalActions.readTrackTitles()).toEqual(release.tracks);
        await expect(trackModal.duplicateSourceTabs).toHaveCount(0);
        await trackModalActions.close();
      }
    });

    await stepLogger.step('CHAT-07: a long artist name stays on one line in its tree row, cut short, with no glyph cut off', async () => {
      await searchFor(LONG_NAME.artist);
      await galleryActions.waitForAlbumVisible(LONG_NAME.album, { timeout: 60000 });
      expect(await navigationPanelActions.readSidebarArtistLabelLayout(LONG_NAME.artist)).toEqual({
        lines: 1, truncated: true, textOverflow: 'ellipsis', inkInsideLabel: true,
      });
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (symbolFixture) {
      try {
        await symbolFixture.cleanup({ context, managedAppLifecycle, originalFailure: fixture ? undefined : originalFailure });
      } catch (cleanupFailure) {
        originalFailure ||= cleanupFailure;
      }
    }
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
  // Sharing a folder makes no family: the artist is alone on the page, named by the Gallery bar.
  const artistSection = frame => (frame.contextName === FEATURED_ARTIST ? artistSectionOf(frame, FEATURED_ARTIST) : undefined);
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

test('FTC-SEARCH-NAV-055 a Japanese artist whose tags lost characters or hold NUL-separated values keeps its name in the artist tree and is never question marks after a watcher reconcile and a full scan', {
  tag: '@area:gallery-search',
}, async ({
  appBarActions, context, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle,
  navigationPanelActions, searchToolbarActions, stepLogger, trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(300000);
  const albums = [TENMON.lostFrames, TENMON.nulValues];
  const unreadableNames = names => names.filter(name => name.includes('??'));
  const expectTenmonEverywhere = async () => {
    const tree = await navigationPanelActions.readHydratedSidebarArtistNames();
    expect(tree.filter(name => name === TENMON.artist)).toHaveLength(1);
    expect(unreadableNames(tree)).toEqual([]);
    for (const { album, trackTitles } of albums) {
      await searchToolbarActions.search(album, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(album);
      await navigationPanelActions.waitForSidebarSelection(TENMON.artist);
      expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(TENMON.artist);
      expect(unreadableNames(await navigationPanelActions.readHydratedSidebarArtistNames())).toEqual([]);
      await galleryActions.waitForAlbumVisible(album, { timeout: 60000 });
      expect(await galleryActions.readAlbumCreditByName(album)).toBe(TENMON.artist);
      await galleryActions.clickAlbumDetailsByAlbumName(album);
      await trackModalActions.waitForLoadedSummary();
      const tracks = [];
      for (let index = 0; index < await trackModalActions.trackModal.trackRows.count(); index += 1) {
        tracks.push(await trackModalActions.readTrackCreditAt(index));
      }
      // Every track is the album artist's own: no "??" guest credit.
      expect(tracks.map(({ title, secondaryArtist }) => [title, secondaryArtist])).toEqual(trackTitles.map(title => [title, '']));
      await trackModalActions.close();
    }
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add both Tenmon albums to a watched folder', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);
      fixture = await createWatchedAlbumFixture({
        artist: TENMON.artist,
        trackArtist: '??',
        albumArtist: TENMON.artist,
        ...TENMON.lostFrames,
        context,
        managedAppLifecycle,
      });
      await fixture.createSiblingAlbum({
        ...TENMON.nulValues, trackArtist: '', albumArtist: '', apeArtistValues: ['??', TENMON.artist],
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await appBarActions.waitForScanAndCoverRefreshIdle();
      // The library tree takes new artists on its next full load, as a reload gives.
      await expect.poll(async () => {
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady();
        return (await navigationPanelActions.readHydratedSidebarArtistNames()).includes(TENMON.artist);
      }, { timeout: 90000, intervals: [1000, 2000] }).toBe(true);
    });

    await stepLogger.step('After the watcher reconcile: 天門 owns both albums and the tree has no "??" artist', async () => {
      await expectTenmonEverywhere();
    });

    await stepLogger.step('After a full scan: still 天門 for both albums and no "??" artist', async () => {
      await searchToolbarActions.clearSearchWithEnter({ timeout: 60000 });
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await expectTenmonEverywhere();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
