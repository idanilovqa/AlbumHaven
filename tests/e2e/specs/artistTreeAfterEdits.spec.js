import { randomUUID } from 'node:crypto';
import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { createLibraryRootsFixture } from '../helpers/libraryRootsFixture.js';
import { createArtistTreeFixture, removeArtistTreeFixture } from '../helpers/artistTreeEditFixture.js';
import { GalleryStructureFrames } from '../poms/galleryStructureFrames.js';
import { AlbumDetailsFrames } from '../poms/albumDetailsFrames.js';
import { GalleryRegressions } from '../poms/galleryRegressions.js';
import { holdInventoryPublication, holdSaveBeforeMediaWrite } from '../helpers/structuralSavePollWindowHelpers.js';
import { expectEveryAlbumDetailsFrame, expectShownWithinBudgetAndKept } from '../helpers/editTagsFrameExpectations.js';
import { withTrackPaths } from '../helpers/trackReferences.js';

let ownedFixture;

function ownerName() {
  return `E2E Artist Tree ${randomUUID().replaceAll('-', '').slice(0, 12)}`;
}

function albumTracks(albumArtist, album, titles, { artist = albumArtist, folder, fileName, number, year, extra } = {}) {
  return titles.map((title, index) => ({
    path: `${folder || album}/${fileName?.(index, title) || `${String(index + 1).padStart(2, '0')}. ${title}.mp3`}`,
    album,
    albumArtist,
    artist: typeof artist === 'function' ? artist(index) : artist,
    title,
    number: number?.(index) ?? index + 1,
    year,
    ...extra?.(index),
  }));
}

async function openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, tracks) {
  await managedAppLifecycle.stop();
  try {
    ownedFixture = await createArtistTreeFixture(ownerName(), tracks);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
}

async function openArtist(galleryActions, artist, { exclusive = true } = {}) {
  await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
  await galleryActions.waitForSelectedArtistGallery(artist, { requireExclusiveView: exclusive });
}

// The page's sections as the frames record them, without the cards' order inside a block.
function sectionsOf(frame) {
  return (frame?.sections || []).map(({ kind, name, blocks }) => ({
    kind, name, blocks: blocks.map(({ title, albums }) => ({ title, albums: [...albums].sort() })),
  }));
}

// The section of an artist: by its header, or the page's own section when the page is that artist's.
function sectionOf(frame, artist) {
  const sections = sectionsOf(frame);
  return sections.find(section => section.name === artist)
    || (frame?.context === artist ? sections.find(section => section.kind.includes('primary')) : undefined);
}

// Optimistic edits change what they change within 150 ms of the Save click, with 200 ms of grace (FTC-TAGS-034).
const OPTIMISTIC_BUDGET_MS = 150 + 200;

// From the Save click the page keeps what it showed, or shows the saved result, and draws nothing between.
// ``describe`` reads a frame as ``expected`` shows it. ``timed``: an artist the tree gains (``adds``) or loses
// (``removes``), and a title the open Album Details comes to show (``details``), each at the click and kept.
async function saveAndExpectOneRender(page, tagEditorActions, describe, expected, timed = {}) {
  const frames = new GalleryStructureFrames(page);
  await frames.start();
  expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
  const wanted = JSON.stringify(expected);
  let shownAt = null;
  await expect.poll(async () => {
    const { elapsed, frames: recorded } = await frames.read();
    const last = recorded.at(-1);
    if (JSON.stringify(describe(last)) !== wanted) {
      shownAt = null;
      return describe(last);
    }
    shownAt ??= last.at;
    return elapsed - shownAt > 1500 ? expected : 'shown, not yet kept for 1.5 s';
  }, { message: 'The saved result shows and stays.', timeout: 30000 }).toEqual(expected);
  const { frames: seen, trees, details } = await frames.stop();
  expect(describe(seen.at(-1))).toEqual(expected);
  const changes = [
    [timed.adds, trees, ({ names }) => names.includes(timed.adds), `The tree's ${timed.adds} row`],
    [timed.removes, trees, ({ names }) => !names.includes(timed.removes), `The tree's drop of ${timed.removes}`],
    [timed.details, details, ({ title }) => title.includes(timed.details), `Album Details' ${timed.details}`],
  ];
  for (const [wanted, timeline, shows, what] of changes) {
    if (!wanted) continue;
    const first = timeline.findIndex(shows);
    expect(first, `${what} never showed.`).toBeGreaterThanOrEqual(0);
    expect(timeline[first].at, `${what} showed too long after the Save click.`).toBeLessThanOrEqual(OPTIMISTIC_BUDGET_MS);
    expect(timeline.slice(first).filter(frame => !shows(frame)).map(({ at }) => Math.round(at)),
      `${what} went away again.`).toEqual([]);
  }
  const between = seen.slice(1, -1).map(frame => ({ at: Math.round(frame.at), context: frame.context, sections: sectionsOf(frame) }));
  const final = { context: seen.at(-1).context, sections: sectionsOf(seen.at(-1)) };
  expect({ between, final }, 'The page drew another structure between what it showed and the saved result.')
    .toEqual({ between: [], final });
  return seen.at(-1);
}

test.afterEach(async ({ galleryActions, appBarActions }) => {
  try {
    if (ownedFixture) await removeArtistTreeFixture(ownedFixture);
  } finally {
    ownedFixture = null;
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
});

test.describe('Artist tree after searches and Album Artist edits', () => {
  test.describe.configure({ timeout: 300000 });

  test('FTC-SEARCH-NAV-003 a reloaded exact-artist search shows the same tree as the typed search when only another artist\'s file name matches', { tag: '@area:gallery-search' }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, navigationPanelActions, searchToolbarActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Moorhaven ${suffix}`;
    const other = `Infinity Spire ${suffix}`;
    const guest = `Guest Voice ${suffix}`;
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [
      ...albumTracks(band, 'Shadow Vale', ['Shadow Vale', 'North Gate']),
      // The other band's first track is a guest's, and only its file name names the searched band.
      ...albumTracks(other, 'Open Orbit', ['Stone Hall', 'Open Orbit'], {
        artist: index => (index === 0 ? guest : other),
        fileName: (index, title) => (index === 0
          ? `01. ${title} [feat. members of '${band}'].mp3`
          : `0${index + 1}. ${title}.mp3`),
      }),
    ]);

    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await searchToolbarActions.search(band, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(band);
    await navigationPanelActions.waitForSidebarSelection(band);
    await galleryActions.waitForSelectedArtistGallery(band, { queryValue: band });
    const typedTree = await navigationPanelActions.readSidebarArtistNames();
    // The guest's own track names the band; the other band only holds that guest's track.
    expect(typedTree, 'The typed search tree shows the band and the guest, never the other band.').toEqual([guest, band]);

    await page.reload();
    await searchToolbarActions.waitForQuery(band);
    await navigationPanelActions.waitForSidebarSelection(band);
    await galleryActions.waitForSelectedArtistGallery(band, { queryValue: band });
    await expect.poll(() => navigationPanelActions.readSidebarArtistNames(), {
      message: 'The reloaded search tree must equal the typed search tree.',
      timeout: 30000,
    }).toEqual(typedTree);
    await expect(galleryActions.galleryPage.albumCard.cardByAlbumName('Shadow Vale')).toHaveCount(1);
  });

  test('FTC-GALLERY-034 an album whose Album Artist repeats one artist is that artist\'s own album, never Featured On', { tag: '@area:gallery-search' }, async ({
    managedAppLifecycle, galleryActions, appBarActions, navigationPanelActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Quartzline ${suffix}`;
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [
      ...albumTracks(band, 'Paper Lines', ['Market Step', 'Quiet Song']),
      // The tag names the band twice, as a joint credit of the band with itself.
      ...albumTracks(`${band} / ${band}`, 'Night Score', ['City Lights', "Low Tide"], { artist: band }),
    ]);

    await openArtist(galleryActions, band);
    await expect.poll(() => galleryActions.readArtistDiscographySections(band).then(sections => (
      sections.map(({ title, albums }) => ({ title, names: albums.map(({ name }) => name).sort() }))
    )), { message: 'Both albums are the band\'s own, with no Featured On section.', timeout: 30000 }).toEqual([
      { title: null, names: ['Night Score', 'Paper Lines'] },
    ]);
    expect(await navigationPanelActions.readSidebarArtistAlbumCount(band), 'The band\'s count includes the album.').toBe(2);
    expect(await navigationPanelActions.readHydratedSidebarArtistNames()).not.toContain(`${band} / ${band}`);
  });

  test('FTC-TAGS-045 an Album Artist edit of some tracks shows the new artist with its album, and restoring it leaves no empty artist behind', { tag: '@area:tag-edit' }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, navigationPanelActions, tagEditorActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Duskmoor ${suffix}`;
    const renamed = `Duskmoor2 ${suffix}`;
    const album = 'Grey Shore';
    const titles = ['Grey Shore', 'North Gate', 'Glass Field', 'Last Signal'];
    const moved = ['02. North Gate.mp3', '03. Glass Field.mp3'];
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, albumTracks(band, album, titles));

    await openArtist(galleryActions, band);
    await galleryActions.openAlbumTagEditorFromContextMenu(album);
    await tagEditorActions.waitForOpen({ expectedTrackCount: 4 });
    await tagEditorActions.selectTracksByFilenames(moved);
    await tagEditorActions.setAlbumArtist(renamed);
    await tagEditorActions.applyAndWaitForSavedFiles();

    await openArtist(galleryActions, renamed);
    await navigationPanelActions.waitForSidebarSelection(renamed);
    expect(await navigationPanelActions.readSidebarArtistAlbumCount(renamed), 'The new album artist owns one album.').toBe(1);
    await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(album)).toHaveCount(1);
    await expect(galleryActions.galleryPage.albumCard.trackCountByAlbumName(album)).toContainText('2');

    // Restore the moved tracks from the new artist's album.
    await openArtist(galleryActions, renamed);
    await galleryActions.openAlbumTagEditorFromContextMenu(album);
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumArtist(band);
    await tagEditorActions.applyAndWaitForSavedFiles();

    for (const reload of [false, true]) {
      if (reload) await page.reload();
      await openArtist(galleryActions, band);
      await expect.poll(() => navigationPanelActions.readHydratedSidebarArtistNames(), {
        message: `After the restore${reload ? ' and a reload' : ''} the tree has no ${renamed} row.`,
        timeout: 30000,
      }).not.toContain(renamed);
      expect(await navigationPanelActions.readSidebarArtistAlbumCount(band)).toBe(1);
      await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(album)).toHaveCount(1);
      await expect(galleryActions.galleryPage.albumCard.trackCountByAlbumName(album)).toContainText('4');
    }
  });

  test('FTC-TAGS-051 track and Album Artist edits that make and then undo a new artist render each step once, and the undone artist leaves the tree and its page', { tag: '@area:tag-edit' }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, navigationPanelActions, searchToolbarActions,
    settingsModalAppBarActions, tagEditorActions, utilityProblematicFilesActions, utilityTabBarActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Dark Moor ${suffix}`;
    const renamed = `Dark Moor2 ${suffix}`;
    const album = 'Shadowland';
    const otherAlbum = 'Olden Dreams';
    const titles = ['Shadowland', 'Hand of Doom', 'Calling', 'Born in the Dark', 'Mirror',
      'Walking in the Rain', 'Dragon Into the Sky', 'Under the Sign', 'Flight of the Moon', 'Last Light'];
    const firstTrack = ['01. Shadowland.mp3'];
    const featuring = ['02. Hand of Doom.mp3', '03. Calling.mp3'];
    const bandAlbums = shadowland => [{ title: null, albums: [[album, shadowland], [otherAlbum, 2]].sort() }];
    const bandBlocks = frame => sectionOf(frame, band)?.blocks ?? null;
    // The band's folder holds its albums one level down, one of them in a disc folder, as a library filed by
    // genre does: today's folder rule makes the band and any artist filed in that folder one family.
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [
      ...albumTracks(band, album, titles, { folder: `${band}/Albums/1999 - ${album}/CD 1` }),
      ...albumTracks(band, otherAlbum, ['Olden Dreams', 'Silver Lake'], { folder: `${band}/Albums/2000 - ${otherAlbum}` }),
    ]);
    const { galleryPage } = galleryActions;
    // The band's own Shadowland, then the new artist's one-track album the band is the track artist of.
    const expectBandShadowlands = async (...trackCounts) => {
      await openArtist(galleryActions, band);
      await expect(galleryPage.albumCard.cardsByArtistAndAlbum(band, album)
        .locator(galleryPage.albumCard.trackCountWithinCardSelector))
        .toHaveText(trackCounts.map(count => `${count} ${count === 1 ? 'track' : 'tracks'}`));
    };
    const editShadowland = async (filenames, expectedTrackCount, edit) => {
      await galleryActions.openAlbumTagEditorFromContextMenu(album);
      await tagEditorActions.waitForOpen({ expectedTrackCount });
      if (filenames) await tagEditorActions.selectTracksByFilenames(filenames);
      else await tagEditorActions.selectAllTracks();
      await edit(tagEditorActions);
    };
    const readRenamedPage = () => galleryActions.readArtistDiscographySections(renamed).then(sections => sections
      .filter(({ title, albums }) => title !== null || albums.length)
      .map(({ title, albums }) => ({ title, albums: albums.map(({ name }) => name) })));
    // 1: two tracks credit the new artist; the album stays the band's own.
    await openArtist(galleryActions, band);
    await editShadowland(featuring, 10, actions => actions.setArtist(renamed));
    await saveAndExpectOneRender(page, tagEditorActions, bandBlocks, bandAlbums(10), { adds: renamed });
    await openArtist(galleryActions, renamed);
    await expect.poll(readRenamedPage, { message: 'The new artist shows the album under Featured On only.', timeout: 30000 })
      .toEqual([{ title: 'Featured On', albums: [album] }]);
    await expect(galleryPage.albumCard.trackCountByAlbumName(album)).toHaveText('10 tracks');
    await expect(galleryPage.familyArtistSections).toHaveCount(0);
    await expectBandShadowlands(10);

    // 2: the first track's Album Artist is the new artist, which now owns a one-track album in the band's folder.
    await editShadowland(firstTrack, 10, actions => actions.setAlbumArtist(renamed));
    await saveAndExpectOneRender(page, tagEditorActions, bandBlocks,
      [...bandAlbums(9), { title: 'Featured On', albums: [[album, 1]] }]);
    await expectBandShadowlands(9, 1);
    await openArtist(galleryActions, renamed, { exclusive: false });
    await expect.poll(readRenamedPage, { message: 'The new artist owns its one-track album and is featured on the band\'s.', timeout: 30000 })
      .toEqual([{ title: null, albums: [album] }, { title: 'Featured On', albums: [album] }]);
    await expect(galleryPage.sectionByArtistHeading(renamed).locator(galleryPage.albumCard.trackCountWithinCardSelector))
      .toHaveText(['1 track', '9 tracks']);
    // Today's folder rule: the band, whose folder holds the new artist's album, is its family.
    await expect(galleryPage.familyArtistSectionByName(band)).toHaveCount(1);
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await utilityProblematicFilesActions.search(album);
    await utilityProblematicFilesActions.waitForSearchResults(album);
    // Both albums of the folder are listed. The strict multi-album rule (owner, 11-24) flags a folder of two
    // albums only when both are complete, so the band's album, which lost its first track, is flagged for it.
    const listed = await utilityProblematicFilesActions.readVisibleListItems();
    const shadowlands = listed.flatMap((item, index) => (item.title === album ? [index] : []));
    expect(shadowlands).toHaveLength(2);
    const reasons = [];
    for (const index of shadowlands) {
      await utilityProblematicFilesActions.selectListItemByIndex(index);
      reasons.push(...(await utilityProblematicFilesActions.readSelectedDetailSummary()).problemReasons);
    }
    expect(reasons).toContain('Incomplete track order: Disc 1 missing 1');
    await settingsModalAppBarActions.closeSettings();

    // 3-4: from the new artist's page its album goes back to the band: the page stays, with Featured On only.
    await openArtist(galleryActions, renamed, { exclusive: false });
    await navigationPanelActions.waitForSidebarSelection(renamed);
    await editShadowland(null, 1, actions => actions.setAlbumArtist(band));
    await saveAndExpectOneRender(page, tagEditorActions,
      frame => ({ page: frame.context, sections: sectionsOf(frame).map(({ blocks }) => blocks) }),
      { page: renamed, sections: [[{ title: 'Featured On', albums: [[album, 10]] }]] });
    await expectBandShadowlands(10);

    // 5: from the new artist's page the two tracks credit the band again: nothing credits the new artist, so
    // the app lands on the band with the whole album and the tree and search no longer hold the new artist.
    await openArtist(galleryActions, renamed);
    await editShadowland(featuring, 10, actions => actions.setArtist(band));
    await saveAndExpectOneRender(page, tagEditorActions,
      frame => ({ page: frame.context, blocks: bandBlocks(frame) }),
      { page: band, blocks: bandAlbums(10) }, { removes: renamed });
    for (const reload of [false, true]) {
      if (reload) await page.reload();
      await expect.poll(() => navigationPanelActions.readHydratedSidebarArtistNames(), {
        message: `After the restore${reload ? ' and a reload' : ''} the tree has no ${renamed} row.`, timeout: 30000,
      }).not.toContain(renamed);
      expect(await navigationPanelActions.readSidebarArtistAlbumCount(band)).toBe(2);
    }
    await searchToolbarActions.search(renamed, { submitWithEnter: true });
    // Search finds nothing under the undone artist's name, and the tree keeps no row for it.
    await expect(galleryPage.libraryLoaderTitle).toHaveText('Nothing found');
    expect(await navigationPanelActions.readHydratedSidebarArtistNames()).not.toContain(renamed);
  });

  test('FTC-TAGS-052 an Album Artist edit from Album Details that makes a new artist shows it in the tree, the page and Album Details at Save, and draws the page once', { tag: '@area:tag-edit' }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, navigationPanelActions, tagEditorActions, trackModalActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Quillmere ${suffix}`;
    const renamed = `Quillmere Collective ${suffix}`;
    const moved = 'North Shore';
    const kept = 'South Shore';
    // Filed as FTC-TAGS-051's band is: today's folder rule makes an artist filed in the band's folder its family.
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [
      ...albumTracks(band, moved, ['Harbor', 'Tide', 'Lantern'], { folder: `${band}/Albums/${moved}` }),
      ...albumTracks(band, kept, ['Gull', 'Pier'], { folder: `${band}/Albums/${kept}` }),
    ]);
    await openArtist(galleryActions, band);
    await galleryActions.selectAlbumDetailsByIdentity({ artist: band, album: moved, year: '2026' });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 3 });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setArtist(renamed);
    await tagEditorActions.setAlbumArtist(renamed);
    // At the click: the tree lists the new artist, Album Details names it, and the band's page shows the album
    // as its new artist's, a family member's.
    await saveAndExpectOneRender(page, tagEditorActions,
      frame => sectionsOf(frame).map(({ name, blocks }) => [name, blocks.flatMap(({ albums }) => albums)]),
      [[band, [[kept, 2]]], [renamed, [[moved, 3]]]], { adds: renamed, details: renamed });
    expect(await navigationPanelActions.readSidebarArtistAlbumCount(renamed)).toBe(1);
    await trackModalActions.close();
    await openArtist(galleryActions, renamed, { exclusive: false });
    await expect(galleryActions.galleryPage.albumCard.cardsByArtistAndAlbum(renamed, moved)
      .locator(galleryActions.galleryPage.albumCard.trackCountWithinCardSelector)).toHaveText('3 tracks');
  });

  // TRACK-ARTIST-FEATURED / ALBUM-MOVE-IN-PLACE / EDIT-ALBUM-ARTIST-NEW-ENTRY (owner, 11-29, Dark Moor2): a track
  // artist edited in Album Details shows on its rows at Save; an album moved to the new artist and back lands at
  // its alphabetical place without the gallery jumping; a track merged back leaves Album Details complete.
  test('FTC-TAGS-054 Dark Moor2 edits from Album Details show the new track artist on its rows at Save and an album moved away and back lands at its alphabetical place without a gallery jump and a track merged back leaves Album Details complete from its first frame', { tag: '@area:tag-edit' }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, navigationPanelActions, tagEditorActions, trackModalActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Dark Moor ${suffix}`;
    const renamed = `Dark Moor2 ${suffix}`;
    const album = 'Shadowland';
    const moved = 'Tarot';
    const titles = ['Shadowland', 'Hand of Doom', 'Calling', 'Born in the Dark', 'Mirror',
      'Walking in the Rain', 'Dragon Into the Sky', 'Under the Sign', 'Flight of the Moon', 'Last Light'];
    const featuring = ['02. Hand of Doom.mp3', '03. Calling.mp3'];
    // Enough albums that the band's page scrolls; Tarot sorts between them.
    const others = ['Ancestral Romance', 'Autumnal', 'Beyond the Sea', 'Between Light and Darkness', 'Cold Sound',
      'Dawn Rider', 'Echoes', 'Fields of Ash', 'Gates of Oblivion', 'Iron Crown', 'Lost Kingdom', 'Moonlit Hall',
      'Origins', 'Project X', 'Raven Song', 'Silent Lands', 'Tarot', 'The Hall of the Olden Dreams', 'Winter Fable'];
    const bandAlbums = [album, ...others].sort((left, right) => left.localeCompare(right));
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [
      ...albumTracks(band, album, titles, { folder: `${band}/Albums/1999 - ${album}/CD 1` }),
      ...others.flatMap(name => albumTracks(band, name, [`${name} I`, `${name} II`], { folder: `${band}/Albums/${name}` })),
    ]);
    const rows = credited => titles.map((title, index) => ({
      number: index + 1, title, artist: credited.includes(index) ? renamed : '',
    }));
    const sameRows = expected => frame => JSON.stringify(frame.rows) === JSON.stringify(expected);
    const { galleryPage } = galleryActions;

    // 1: in Album Details, two tracks credit the new artist: their rows name it at Save, every other row is as
    // it was, the list never loses a row, and the tree gains the new artist at Save.
    await openArtist(galleryActions, band);
    await galleryActions.selectAlbumDetailsByIdentity({ artist: band, album, year: '2026' });
    await trackModalActions.waitForExactAlbumDetails({ title: `${band} • ${album} • 2026`, trackTitles: titles });
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: titles.length });
    await tagEditorActions.selectTracksByFilenames(featuring);
    await tagEditorActions.setArtist(renamed);
    const details = new AlbumDetailsFrames(page);
    await details.start();
    await saveAndExpectOneRender(page, tagEditorActions,
      frame => sectionOf(frame, band)?.blocks.flatMap(({ albums }) => albums).length ?? null,
      bandAlbums.length, { adds: renamed });
    const { frames: detailFrames, clickAt } = await details.stop();
    const listed = detailFrames.filter(frame => frame.visible && frame.rows?.length && frame.at >= clickAt);
    expect(listed.filter(frame => !sameRows(rows([]))(frame) && !sameRows(rows([1, 2]))(frame))
      .map(({ at, rows: shown }) => ({ at: Math.round(at - clickAt), rows: shown })),
    'Album Details drew a track list other than the old one or the saved one.').toEqual([]);
    expectShownWithinBudgetAndKept(listed, sameRows(rows([1, 2])), `The rows' ${renamed} credit`, { since: clickAt });
    await trackModalActions.close();

    // 2-3: Tarot moves to the new artist and back. Each Save keeps the gallery where it is; back on the band, its
    // card is at its alphabetical place from its first frame.
    for (const [owner, expectedPlace] of [[renamed, null], [band, bandAlbums.indexOf(moved)]]) {
      await openArtist(galleryActions, band, { exclusive: false });
      await galleryActions.openAlbumTagEditorFromContextMenu(moved);
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumArtist(owner);
      const scrolledTo = (await galleryActions.readGalleryScrollState()).scrollTop;
      expect(scrolledTo, 'The card menu was opened on a scrolled page.').toBeGreaterThan(0);
      const frames = new GalleryStructureFrames(page);
      await frames.start();
      expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
      await tagEditorActions.waitForSavedNotificationClosed();
      const { frames: seen, scrolls } = await frames.stop();
      // The gallery stays where it was, as far as its content still reaches.
      expect(scrolls.filter(({ top, max }) => Math.abs(top - Math.min(scrolledTo, max)) > 2)
        .map(({ at, top, max }) => ({ at: Math.round(at), top, max })),
      `Moving ${moved} to ${owner} moved the gallery from ${scrolledTo}.`).toEqual([]);
      // The band's own albums: Tarot, still credited to the band's tracks, moves to its Featured On while away.
      const bandOrder = frame => (sectionOf(frame, band)?.blocks ?? []).filter(({ title }) => title === null)
        .flatMap(({ albums }) => albums.map(([name]) => name));
      if (expectedPlace === null) {
        expectShownWithinBudgetAndKept(seen, frame => !bandOrder(frame).includes(moved), `${moved} leaving the band`);
      } else {
        expectShownWithinBudgetAndKept(seen, frame => bandOrder(frame).includes(moved), `${moved} back on the band`);
        expect(seen.filter(frame => bandOrder(frame).includes(moved))
          .filter(frame => JSON.stringify(bandOrder(frame)) !== JSON.stringify(bandAlbums))
          .map(frame => ({ at: Math.round(frame.at), order: bandOrder(frame) })),
        `${moved} drew outside its alphabetical place.`).toEqual([]);
      }
    }

    // 4: the first track becomes the new artist's own album, then merges back while the write is held: the band's
    // Album Details lists all ten tracks from its first frame, never the nine or the one.
    await openArtist(galleryActions, band);
    await galleryActions.openAlbumTagEditorFromContextMenu(album);
    await tagEditorActions.waitForOpen({ expectedTrackCount: titles.length });
    await tagEditorActions.selectTracksByFilenames(['01. Shadowland.mp3']);
    await tagEditorActions.setAlbumArtist(renamed);
    await tagEditorActions.applyAndWaitForSavedFiles();
    await openArtist(galleryActions, renamed, { exclusive: false });
    await navigationPanelActions.waitForSidebarSelection(renamed);
    await expect(galleryPage.sectionByArtistHeading(renamed).locator(galleryPage.albumCard.trackCountWithinCardSelector))
      .toHaveText(['1 track', '9 tracks']);
    // The new artist's own one-track album comes first on its page.
    await galleryActions.openAlbumTagEditorFromContextMenu(album);
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumArtist(band);
    const gate = await holdSaveBeforeMediaWrite();
    try {
      const accepted = await tagEditorActions.applyAndReturnAcceptedEdit({
        onBeforeResponse: async () => {
          await expect(tagEditorActions.tagEditor.overlay).toBeHidden();
          await trackModalActions.closeIfOpen();
          // Without leaving the page (a navigation would abandon the save): the new artist's own card is gone at
          // Save, so the page's Shadowland card is the band's merged album, under Featured On.
          await expect(galleryPage.albumCard.cardByAlbumName(album)).toHaveCount(1);
          const merged = new AlbumDetailsFrames(page);
          await merged.start();
          let seen;
          try {
            await galleryActions.clickAlbumDetailsByAlbumName(album);
            await trackModalActions.waitForExactAlbumDetails({ title: `${band} • ${album} • 2026`, trackTitles: titles });
          } finally {
            seen = (await merged.stop()).frames;
          }
          expectEveryAlbumDetailsFrame(seen, { title: album, rows: rows([1, 2]) });
          await gate.release();
        },
      });
      await accepted.waitForCompletion({ timeout: 90000 });
    } finally {
      await gate.dispose();
    }
  });

  // UI-037 / S-TAG-1 (owner, 11-01): Album Type is its own field and round-trips: set to Live it reads Live when
  // reopened, also after a reload, and Edition is left as it was. (This build has no Live Albums gallery section;
  // release-type sections are the planned artist-sections feature.)
  test('FTC-TAGS-056 an Album Type of Live set in Edit Tags reads Live when reopened and after a reload and leaves Edition unchanged', { tag: '@area:tag-edit' }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Quillon ${suffix}`;
    const live = 'Live at Harbor';
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [
      ...albumTracks(band, 'Night Signals', ['Signal One', 'Signal Two']),
      ...albumTracks(band, live, ['Harbor One', 'Harbor Two']),
    ]);
    await openArtist(galleryActions, band);
    await galleryActions.openAlbumTagEditorFromContextMenu(live);
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectAllTracks();
    const { edition } = await tagEditorActions.readEditableValues(['edition']);
    await tagEditorActions.setAlbumType('Live');
    expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
    for (const reload of [false, true]) {
      if (reload) await page.reload();
      await openArtist(galleryActions, band);
      await galleryActions.openAlbumTagEditorFromContextMenu(live);
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectAllTracks();
      expect(await tagEditorActions.readEditableValues(['album_type', 'edition']),
        `Album Type and Edition${reload ? ' after a reload' : ''}.`).toEqual({ album_type: 'Live', edition });
      await tagEditorActions.close();
    }
  });

  // PF-STALE-YEAR (owner, 11-18): once a year is erased, Edit Tags opened from Problematic Files shows an empty
  // Year, not the year the list showed before.
  test('FTC-TAGS-057 Edit Tags opened from Problematic Files after the year was erased shows an empty Year', { tag: '@area:tag-edit' }, async ({
    managedAppLifecycle, galleryActions, appBarActions, tagEditorActions, settingsModalAppBarActions,
    utilityProblematicFilesActions, utilityTabBarActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Carousel ${suffix}`;
    const album = `Carousel of Ages ${suffix}`;
    // Tracks 2 and 3 only: the missing first track keeps the album in Problematic Files.
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, albumTracks(band, album, ['Gerzlania', 'Second Age'], {
      fileName: (index, title) => `0${index + 2}. ${title}.mp3`, number: index => index + 2, year: '2006',
    }));
    const openFromProblematicFiles = async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await utilityProblematicFilesActions.search(album);
      await utilityProblematicFilesActions.waitForSearchResults(album);
      const listed = await utilityProblematicFilesActions.readVisibleListItems();
      const index = listed.findIndex(item => item.title === album);
      expect(index).toBeGreaterThanOrEqual(0);
      await utilityProblematicFilesActions.selectListItemByIndex(index);
      return listed[index];
    };
    expect((await openFromProblematicFiles()).meta).toContain('2006');
    await settingsModalAppBarActions.closeSettings();

    await openArtist(galleryActions, band);
    await galleryActions.openAlbumTagEditorFromContextMenu(album);
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.clearYear();
    expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');

    await openFromProblematicFiles();
    await utilityProblematicFilesActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    for (const filename of ['02. Gerzlania.mp3', '03. Second Age.mp3']) {
      await tagEditorActions.selectTrackByFilename(filename);
      expect((await tagEditorActions.readEditableValues(['year'])).year, `${filename} shows an erased year.`).toBe('');
    }
    await tagEditorActions.close();
    await settingsModalAppBarActions.closeSettings();
  });

  // TAG-3 / TAG-3-FIX / ORDINAL-CASE (owner, 11-07 and 11-25): version tabs print release title case, and an
  // ordinal's suffix stays lower case.
  test('FTC-TAGS-058 version tabs print release title case with lower case ordinal suffixes', { tag: '@area:tag-edit' }, async ({
    managedAppLifecycle, galleryActions, appBarActions, trackModalActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Bushveld ${suffix}`;
    const titles = ['Tide One', 'Tide Two'];
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [
      ...albumTracks(band, 'Bush Tide', titles, { year: '2001' }),
      ...albumTracks(band, 'Bush Tide (2005 remaster)', titles, { year: '2006' }),
      ...albumTracks(band, 'Bush Tide (20th anniversary edition)', titles, { year: '2021' }),
    ]);
    await openArtist(galleryActions, band);
    await galleryActions.clickAlbumDetailsByAlbumName('Bush Tide');
    await trackModalActions.waitForReady();
    await expect.poll(async () => (await trackModalActions.readReleaseTabLabels()).sort(), {
      message: 'The version tabs print release title case.', timeout: 30000,
    }).toEqual(['2005 Remaster - 2006', '20th Anniversary Edition - 2021', 'Original - 2001']);
  });

  // REC-005 / ID-011 / INT-038 / UI-LOAD-FOLDER-LINK (owner, 11-01..11-14): disc folders that sort backwards stay
  // one album ordered by their disc tags, a named second disc gets its own length plus the total, and loading
  // the rest of a folder adds the missing disc after the first, under a plain text link.
  test('FTC-TAGS-059 disc folders that sort backwards stay one album in disc order with a named disc length and loading the rest of the folder adds the second disc after the first', { tag: '@area:tag-edit' }, async ({
    managedAppLifecycle, galleryActions, appBarActions, tagEditorActions, trackModalActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Kultivator ${suffix}`;
    const album = 'Waiting Room';
    const partial = 'Harbor Lights';
    const disc = (number, extra = {}) => () => ({ disc: `${number}/2`, ...extra });
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [
      ...albumTracks(band, album, ['Main One', 'Main Two', 'Main Three'], { folder: `${band}/${album}/Disc B - Main`, extra: disc(1) }),
      ...albumTracks(band, album, ['Path One', 'Path Two'], {
        folder: `${band}/${album}/Disc A - Waiting Paths`, extra: disc(2, { discTitle: 'Waiting Paths' }),
      }),
      // A second album whose second disc is tagged as another album, in a folder whose name sorts first: Edit
      // Tags misses the second disc until asked, then lists CD 1 before CD 2 (REC-005, whatever the names).
      ...albumTracks(band, partial, ['Harbor Main One', 'Harbor Main Two'], { folder: `${band}/${partial}/CD 1 - Main`, extra: disc(1) }),
      ...albumTracks(band, `${partial} Extras`, ['Harbor Extra One', 'Harbor Extra Two'], {
        folder: `${band}/${partial}/Bonus CD 2`, extra: disc(2),
      }),
    ]);
    await openArtist(galleryActions, band);
    const { albumCard } = galleryActions.galleryPage;
    await expect(albumCard.cardByAlbumName(album)).toHaveCount(1);
    await expect(albumCard.duplicateMarkerByAlbumName(album)).toHaveCount(0);
    await galleryActions.selectAlbumDetailsByIdentity({ artist: band, album, year: '2026' });
    await trackModalActions.waitForExactAlbumDetails({
      title: `${band} • ${album} • 2026`, trackTitles: ['Main One', 'Main Two', 'Main Three', 'Path One', 'Path Two'],
    });
    expect(await trackModalActions.readReleaseTabLabels()).toEqual([]);
    const { headers, totals } = await trackModalActions.readDiscGroupPresentation();
    expect(headers).toHaveLength(2);
    expect(headers[0]).toBe('CD 1');
    expect(headers[1]).toMatch(/Waiting Paths/u);
    expect(totals).toHaveLength(3);
    expect(totals[0]).toMatch(/^CD 1 Length: \S+/u);
    expect(totals[1]).toMatch(/Waiting Paths Length: \S+/u);
    expect(totals[2]).toMatch(/^Total Length: \S+/u);
    await trackModalActions.close();

    await galleryActions.openAlbumTagEditorFromContextMenu(partial);
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.expectFolderLinkPresentation();
    await tagEditorActions.loadAllFilesFromFolder({ expectedTrackCount: 4 });
    // The rows name their files and discs in disc order; each row's track reference names that fixture file.
    await expect(tagEditorActions.tagEditor.trackTitles).toHaveText([
      '01. Harbor Main One.mp3', '02. Harbor Main Two.mp3', '01. Harbor Extra One.mp3', '02. Harbor Extra Two.mp3',
    ]);
    await expect(tagEditorActions.tagEditor.trackListFolderLabels).toHaveText(['CD 1', 'CD 1', 'CD 2', 'CD 2']);
    expect((await withTrackPaths(await tagEditorActions.readTrackPaths())).map(path => path.split(/[\\/]/u).slice(-2).join('/'))).toEqual([
      'CD 1 - Main/01. Harbor Main One.mp3', 'CD 1 - Main/02. Harbor Main Two.mp3',
      'Bonus CD 2/01. Harbor Extra One.mp3', 'Bonus CD 2/02. Harbor Extra Two.mp3',
    ]);
    await tagEditorActions.close();
  });

  // UI-11 / INT-007 / UI-VERSION-ROWS (owner, 11-03..11-09): Separate release updates the gallery in the
  // background with no Loading page frame; Mark as a version opens the shared modal with no "Choose which"
  // sentence, which its X and a click outside close without saving.
  test('FTC-TAGS-060 Separate release updates the gallery without a Loading page frame and the Mark as a version dialog has no Choose which sentence and closes on its X and outside it', { tag: '@area:tag-edit' }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, trackModalActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Bushfield ${suffix}`;
    const original = 'Bush Tide';
    const version = 'Bush Tide (2005 remaster)';
    const titles = ['Tide One', 'Tide Two'];
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [
      ...albumTracks(band, original, titles, { year: '2001' }),
      ...albumTracks(band, version, titles, { year: '2006' }),
    ]);
    await openArtist(galleryActions, band);
    const { albumCard } = galleryActions.galleryPage;
    const releaseTabs = async () => {
      await galleryActions.clickAlbumDetailsByAlbumName(original);
      await trackModalActions.waitForReady();
      const labels = await trackModalActions.readReleaseTabLabels();
      await trackModalActions.close();
      return labels.sort();
    };
    expect(await releaseTabs()).toEqual(['2005 Remaster - 2006', 'Original - 2001']);
    const regressions = new GalleryRegressions(page);
    const loader = await regressions.startLoaderFrameRecording();
    await galleryActions.chooseAlbumContextMenuItem(original, 'Separate release');
    await expect.poll(releaseTabs, { message: 'The separated release is no longer a version tab.' }).toEqual([]);
    const loaderFrames = await regressions.finishLoaderFrameRecording(loader);
    expect(loaderFrames.length).toBeGreaterThan(5);
    expect(loaderFrames.filter(Boolean), 'Separating the release showed the Loading page.').toEqual([]);

    for (const control of ['x', 'backdrop']) {
      await galleryActions.chooseAlbumContextMenuItem(version, 'Mark as a version');
      await expect(albumCard.versionPickerDialog).not.toContainText(/Choose which/u);
      await expect(albumCard.versionPickerTargets.filter({ hasText: original })).toHaveCount(1);
      await galleryActions.closeVersionPickerWith(control);
      // Closing saved nothing: the releases stay separate.
      expect(await releaseTabs()).toEqual([]);
    }
  });

  // INT-018 / P2-TAGS-1 / SMALL-EDITTAGS-ERROR / EDIT-TAGS-STUCK (owner, 11-01..11-22): an edit made while a real
  // Full Rescan runs saves with the normal notice, never "still being reconciled", and the finished rescan keeps it.
  test('FTC-TAGS-061 an Edit Tags save made while a full rescan runs saves with the normal notice and the finished rescan keeps the new album name', { tag: '@area:tag-edit' }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    const suffix = randomUUID().replaceAll('-', '').slice(0, 8);
    const band = `Rescan Harbor ${suffix}`;
    const album = 'Harbor Room';
    const renamed = 'Harbor Room Renamed';
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions },
      albumTracks(band, album, ['Pier One', 'Pier Two', 'Pier Three']));
    await openArtist(galleryActions, band);
    // The publication is held only until the edit is ready, so the real rescan is still running at Save.
    const publication = await holdInventoryPublication();
    let notices = [];
    try {
      await appBarActions.triggerFullRescanAndWaitForBusy();
      await galleryActions.openAlbumTagEditorFromContextMenu(album);
      await tagEditorActions.waitForOpen({ expectedTrackCount: 3 });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(renamed);
      const recording = await tagEditorActions.tagEditor.startRepairAlertLifecycleObservation();
      await publication.release();
      expect(await appBarActions.readIncrementalScanBusyState(), 'The rescan was still running at Save.').toBe(true);
      await tagEditorActions.applyAndWaitForSavedFiles();
      notices = await recording.finish();
    } finally {
      await publication.dispose();
    }
    expect(notices.filter(({ text, error }) => error || /reconcil|warning|retry/iu.test(text)).map(({ text }) => text),
      'A notice of the save refused or qualified it.').toEqual([]);
    await appBarActions.waitForScanAndCoverRefreshIdle();
    for (const reload of [false, true]) {
      if (reload) await page.reload();
      await openArtist(galleryActions, band);
      await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(renamed)).toHaveCount(1);
      await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(album)).toHaveCount(0);
    }
    await galleryActions.openAlbumTagEditorFromContextMenu(renamed);
    await tagEditorActions.waitForOpen({ expectedTrackCount: 3 });
    await tagEditorActions.selectAllTracks();
    expect((await tagEditorActions.readEditableValues(['album'])).album).toBe(renamed);
    await tagEditorActions.close();
  });
});

const SEQUENCE_ARTIST = 'Roots TagSeq Artist';
const SEQUENCE_ALBUMS = {
  alpha: { album: 'Roots TagSeq Alpha', titles: ['Alpha One', 'Alpha Two', 'Alpha Three'] },
  beta: { album: 'Roots TagSeq Beta', titles: ['Beta One', 'Beta Two', 'Beta Three'] },
  gamma: { album: 'Roots TagSeq Gamma', titles: ['Gamma One', 'Gamma Two'] },
};
const sequenceFile = (titles, index) => `${String(index + 1).padStart(2, '0')} - ${titles[index]}.mp3`;

// Every frame's Album Details title, from a read-only recorder.
async function recordDetailsTitles(page, titleSelector) {
  // parity-check: allow-read-only-measurement-evaluate -- install a read-only Album Details title sampler
  const handle = await page.evaluateHandle((selector) => {
    const titles = [];
    const sample = () => {
      const node = document.querySelector(selector);
      const text = node && node.getClientRects().length ? String(node.textContent || '').replace(/\s+/gu, ' ').trim() : '';
      if (titles[titles.length - 1] !== text) titles.push(text);
    };
    let frame = requestAnimationFrame(function tick() { sample(); frame = requestAnimationFrame(tick); });
    const observer = new MutationObserver(sample);
    observer.observe(document.body, { subtree: true, childList: true, characterData: true });
    return { finish() { cancelAnimationFrame(frame); observer.disconnect(); sample(); return titles; } };
  }, titleSelector);
  return {
    async finish() {
      try {
        // parity-check: allow-read-only-measurement-evaluate -- stop the sampler and return its titles
        return await handle.evaluate((recorder) => recorder.finish());
      } finally { await handle.dispose(); }
    },
  };
}

// Owner journey J-E (E2E backfill, 2026-12-05).
// REC-009: Album Details closed while album A loads, then opened on album B, shows only B from B's first frame.
// REC-008: context-menu Edit Tags opens the album the menu was opened on, not the album last viewed.
// REC-002: alternating saves on two albums each persist, each reaches a terminal state, and no save leaves the
// other album selected; a reload agrees.
// UI-037: Album Type Single saved on its own leaves the album title as it was.
test('FTC-TAGS-062 alternating Edit Tags saves on two albums each persist, context-menu Edit Tags opens its own album, a closed load never shows in the next album, and Album Type Single keeps the title', { tag: '@area:tag-edit' }, async ({
  page, galleryActions, libraryRootsActions, stepLogger, tagEditorActions, trackModalActions,
}) => {
  test.setTimeout(480000);
  const { alpha, beta, gamma } = SEQUENCE_ALBUMS;
  const { albumCard } = galleryActions.galleryPage;
  const { trackModal } = trackModalActions;
  let before;
  let fixture;
  let hoard;
  const openArtist = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(SEQUENCE_ARTIST)}`);
    await galleryActions.waitForSelectedArtistGallery(SEQUENCE_ARTIST, { requireExclusiveView: true });
  };
  const expectDetails = async (album, year, titles) => {
    await trackModalActions.waitForTitle(`${SEQUENCE_ARTIST} • ${album} • ${year}`);
    await expect.poll(() => trackModalActions.readTrackTitles(), { timeout: 60000 }).toEqual(titles);
  };
  const openDetails = async (album, year, titles) => {
    await galleryActions.selectAlbumDetailsByIdentity({ artist: SEQUENCE_ARTIST, album, year });
    await expectDetails(album, year, titles);
  };
  const editFromContextMenu = async ({ album, titles }, edit) => {
    await galleryActions.openAlbumTagEditorFromContextMenu(album);
    await tagEditorActions.waitForOpen({ expectedTrackCount: titles.length });
    expect((await tagEditorActions.readSummary()).trackFilenames.sort())
      .toEqual(titles.map((_, index) => sequenceFile(titles, index)).sort());
    await edit();
    expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
    await tagEditorActions.closeIfOpen();
    await trackModalActions.closeIfOpen();
  };
  try {
    await stepLogger.step('Save a Hoard root holding three albums of one artist', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      hoard = fixture.root('Roots E2E TagSeq Hoard');
      for (const { album, titles } of [alpha, beta, gamma]) {
        await fixture.album({ directory: path.join(hoard, album), artist: SEQUENCE_ARTIST, album, year: 2015, titles });
      }
      await libraryRootsActions.chooseRoot('Hoard', path.basename(hoard));
      await libraryRootsActions.saveAndIndex();
      await openArtist();
      await galleryActions.waitForAlbumVisible(gamma.album, { timeout: 60000 });
    });

    await stepLogger.step('REC-009: closing a loading Alpha and opening Beta shows only Beta', async () => {
      const recording = await recordDetailsTitles(page, trackModal.titleSelector);
      let titles;
      try {
        await galleryActions.clickAlbumDetailsByAlbumName(alpha.album);
        await page.keyboard.press('Escape');
        await trackModalActions.waitForClosed();
        await galleryActions.clickAlbumDetailsByAlbumName(beta.album);
        await expectDetails(beta.album, '2015', beta.titles);
        // Alpha's late answer has had time to land: Beta stays.
        await page.waitForLoadState('networkidle');
        await expectDetails(beta.album, '2015', beta.titles);
      } finally {
        titles = await recording.finish();
      }
      const firstBeta = titles.findIndex(title => title.includes(beta.album));
      expect(firstBeta).toBeGreaterThanOrEqual(0);
      expect(titles.slice(firstBeta).filter(title => title.includes(alpha.album)), `titles: ${JSON.stringify(titles)}`).toEqual([]);
      await trackModalActions.close();
    });

    await stepLogger.step('REC-008: after viewing Alpha, context-menu Edit Tags on Beta opens Beta', async () => {
      await openDetails(alpha.album, '2015', alpha.titles);
      await trackModalActions.close();
      await galleryActions.openAlbumTagEditorFromContextMenu(beta.album);
      await tagEditorActions.waitForOpen({ expectedTrackCount: beta.titles.length });
      expect((await tagEditorActions.readSummary()).trackFilenames.sort())
        .toEqual(beta.titles.map((_, index) => sequenceFile(beta.titles, index)).sort());
      expect(path.basename(await tagEditorActions.readFolderPath())).toBe(beta.album);
      expect(await tagEditorActions.readEditableValues(['album'])).toEqual({ album: beta.album });
      await tagEditorActions.close();
    });

    await stepLogger.step('REC-002: alternating saves on Alpha, Beta, Alpha each persist and select nothing else', async () => {
      await editFromContextMenu(alpha, async () => {
        await tagEditorActions.selectTrackByFilename(sequenceFile(alpha.titles, 0));
        await tagEditorActions.setTrackName('Alpha One Edited');
      });
      await openDetails(alpha.album, '2015', ['Alpha One Edited', 'Alpha Two', 'Alpha Three']);
      await trackModalActions.close();
      await editFromContextMenu(beta, async () => {
        await tagEditorActions.selectAllTracks();
        await tagEditorActions.setYear('2016');
      });
      await openDetails(beta.album, '2016', beta.titles);
      await trackModalActions.close();
      await editFromContextMenu(alpha, async () => {
        await tagEditorActions.selectTrackByFilename(sequenceFile(alpha.titles, 1));
        await tagEditorActions.setTrackName('Alpha Two Edited');
      });
      await openDetails(alpha.album, '2015', ['Alpha One Edited', 'Alpha Two Edited', 'Alpha Three']);
      await trackModalActions.close();
      // A reload shows every save, each on its own album.
      await openArtist();
      expect(await galleryActions.readAlbumIdentityCardCount({ artist: SEQUENCE_ARTIST, album: beta.album, year: 2016 })).toBe(1);
      expect(await galleryActions.readAlbumIdentityCardCount({ artist: SEQUENCE_ARTIST, album: beta.album, year: 2015 })).toBe(0);
      await openDetails(alpha.album, '2015', ['Alpha One Edited', 'Alpha Two Edited', 'Alpha Three']);
      await trackModalActions.close();
      await openDetails(beta.album, '2016', beta.titles);
      await trackModalActions.close();
    });

    await stepLogger.step('UI-037: Album Type Single saved on its own keeps the Gamma title', async () => {
      await editFromContextMenu(gamma, async () => {
        await tagEditorActions.selectAllTracks();
        await tagEditorActions.setAlbumType('Single');
      });
      for (const reload of [false, true]) {
        if (reload) await openArtist();
        await expect(albumCard.cardByAlbumName(gamma.album)).toHaveCount(1, { timeout: 60000 });
        await galleryActions.openAlbumTagEditorFromContextMenu(gamma.album);
        await tagEditorActions.waitForOpen({ expectedTrackCount: gamma.titles.length });
        await tagEditorActions.selectAllTracks();
        expect(await tagEditorActions.readEditableValues(['album', 'album_type']),
          `Album and Album Type${reload ? ' after a reload' : ''}.`).toEqual({ album: gamma.album, album_type: 'Single' });
        await tagEditorActions.close();
      }
      await openDetails(gamma.album, '2015', gamma.titles);
      await trackModalActions.close();
    });
  } finally {
    if (before) await libraryRootsActions.restore(before);
    fixture?.cleanup();
  }
});
