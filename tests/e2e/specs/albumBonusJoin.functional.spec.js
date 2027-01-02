// FTC-MBID-034/035: an album that holds only the bonus songs of another album's edition is joined to that album
// (the bonus-only join, migration 0484), through the real UI.
// - 034: after the join the artist's gallery shows one album, and Album Details lists the main album's songs and
//   the bonus songs together; a reload and a full rescan keep it joined.
// - 035: Log History holds one entry for the join naming the bonus files, its Undo gives the bonus album its songs
//   back, and a full rescan does not join them again.
// - 045/046/047/048: Album Details shows the joined bonus songs apart from the album's own, at PC width and at 390 px:
//   files numbered from 1 again as a bonus disc (045 "CD 2 • Bonus Disc", 046 "CD 2 • Bonus EP"), files numbered
//   on from the album's last song as a headed subsection (048, four or more) or closing the track list without a
//   heading (047, one to three). No bonus song sits inside the main list.
//   046 is an album of eleven songs with a card of four "Bonus EP": one card after the join, both back after Undo.
// - 054: an extra disc with a name of its own, which says nothing of a bonus, is headed by that name ("CD 2 • Night
//   Ferry Tapes") and has no card of its own; a song played from it is listened to on the main album. The main
//   album's song without an artist tag stands on the album, not on a card under Unknown Artist.
// - 064: an edition whose discs have names on MusicBrainz heads both: "CD 1 • Morning Shift" for the album's own songs
//   and "CD 2 • Night Shift" for the joined disc's, which is no "Bonus Disc" then.
// - 070: two folders tagged as the parts of one album with a cut title, matched to the two discs of one release, are one
//   album under the release's title: "CD 1 • Morning Shift" and "CD 2 • Night Shift", each disc numbered from 1, a misspelt
//   song of the second disc corrected. No second card comes back with a rescan, and the title has its Undo.
// No file is moved by a join: the fixture's files stay in their two folders throughout.
import { randomUUID } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import {
  BONUS_JOIN_BONUS, BONUS_JOIN_CONTINUED, BONUS_JOIN_DISC, BONUS_JOIN_ELEVEN, BONUS_JOIN_EP, BONUS_JOIN_MAIN,
  BONUS_JOIN_NAMED, BONUS_JOIN_UNTAGGED, OWN_NAME_ONE, OWN_NAME_RELEASE, OWN_NAME_TWO, WHOLE_DISC_ONE,
  WHOLE_DISC_RELEASE, WHOLE_DISC_TWO, correctJoinedAlbum,
  createBonusJoinFixture, recordBonusJoin, recordWholeDiscs, removeBonusJoinFixture,
} from '../helpers/bonusJoinFixture.js';
import { disconnectLastfmAfterTest, readLastfmProviderRequests } from '../helpers/lastfmProviderHelpers.js';
import { rememberRecentCoverMissesExcept } from '../helpers/rescanCoverPassScope.js';

const tag = { tag: '@area:album-details' };
let fixture = null;
let coverPassScope = null;
// The albums a case's title names; every other case has the two-song bonus album.
const FIXTURE_ALBUMS = [
  ['FTC-MBID-045', { main: BONUS_JOIN_ELEVEN, bonus: BONUS_JOIN_DISC }],
  ['FTC-MBID-046', { main: BONUS_JOIN_ELEVEN, bonus: BONUS_JOIN_EP }],
  ['FTC-MBID-048', { main: BONUS_JOIN_ELEVEN, bonus: BONUS_JOIN_CONTINUED }],
  ['FTC-MBID-064', { main: BONUS_JOIN_ELEVEN, bonus: BONUS_JOIN_DISC }],
  ['FTC-MBID-070', { main: WHOLE_DISC_ONE, bonus: WHOLE_DISC_TWO }],
  ['FTC-MBID-054', { main: BONUS_JOIN_UNTAGGED, bonus: BONUS_JOIN_NAMED }],
  ['FTC-MBID-091', { main: OWN_NAME_ONE, bonus: OWN_NAME_TWO }],
];

async function rescan(galleryActions, appBarActions) {
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
}

test.beforeEach(async ({ managedAppLifecycle, galleryActions, appBarActions }, testInfo) => {
  await managedAppLifecycle.stop();
  try {
    const albums = FIXTURE_ALBUMS.find(([id]) => testInfo.title.startsWith(id))?.[1];
    fixture = await createBonusJoinFixture(`E2E Bonus Join ${randomUUID().replaceAll('-', '')}`, albums);
  } finally {
    await managedAppLifecycle.restart();
  }
  // Each rescan's cover lookup searches only this case's own albums.
  coverPassScope = await rememberRecentCoverMissesExcept({ trackPathPrefixes: [fixture.owner] });
  await rescan(galleryActions, appBarActions);
});

test.afterEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  const scope = coverPassScope;
  coverPassScope = null;
  try {
    await managedAppLifecycle.stop();
    try {
      if (fixture) await removeBonusJoinFixture(fixture);
    } finally {
      fixture = null;
      await managedAppLifecycle.restart();
    }
    await rescan(galleryActions, appBarActions);
  } finally {
    if (scope) await scope.restore();
  }
});

// The artist's gallery and Album Details, read from the screen.
function artistAlbums({ page, galleryActions }) {
  const mobile = new MobileLayoutPage(page);
  const open = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
  };
  return {
    open,
    // The artist's cards are exactly these albums, each with these songs in Album Details.
    async expectAlbums(albums, { timeout = 30000 } = {}) {
      await expect(async () => {
        await open();
        await expect(mobile.galleryCardTitles).toHaveText(albums.map(album => album.title), { timeout: 5000 });
      }).toPass({ timeout });
      await expect(mobile.galleryContextName).toHaveText(fixture.artist);
      for (const album of albums) {
        await mobile.galleryCards.getByRole('button', { name: album.title, exact: true }).click();
        await expect(mobile.albumDetails).toBeVisible({ timeout: 60000 });
        await expect(mobile.albumRows).toHaveCount(album.songs.length, { timeout: 60000 });
        // The songs by their titles alone: one without an artist tag has "Unknown Artist" under its title.
        await expect.poll(async () => songsOf(await mobile.albumTrackList())
          .map(song => song.replace(/^song: \d* /u, '')).sort()).toEqual([...album.songs].sort());
        await page.keyboard.press('Escape');
        await expect(mobile.albumDetails).toBeHidden();
      }
    },
  };
}

// Opens the joined album's Album Details at PC width and at 390 px and gives each width's track list, once it holds
// the given heading: the gallery's copy, which the page opens with, does not know the songs' places. `picture` names
// a picture of the open Album Details kept for each width.
async function trackListsAtBothWidths({ page, galleryActions }, title, heading = null, picture = null) {
  const mobile = new MobileLayoutPage(page);
  const desktop = page.viewportSize();
  const lists = {};
  for (const [name, size] of [['pc', desktop], ['phone', { width: 390, height: 844 }]]) {
    await page.setViewportSize(size);
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await mobile.galleryCards.getByRole('button', { name: title, exact: true }).click();
    await expect(mobile.albumDetails).toBeVisible({ timeout: 60000 });
    await expect(mobile.albumRows).toHaveCount(fixture.main.songs.length + fixture.bonus.songs.length, { timeout: 60000 });
    if (heading) await expect.poll(() => mobile.albumTrackList(), { message: name, timeout: 30000 }).toContain(heading);
    lists[name] = await mobile.albumTrackList();
    if (picture) await page.screenshot({ path: test.info().outputPath(`${picture}-${name}.png`) });
    // On a phone Album Details is a page of its own: its Back button leads back to the artist's albums.
    if (name === 'phone') await mobile.backButton.click();
    else await page.keyboard.press('Escape');
    await expect(mobile.albumDetails).toBeHidden();
    await expect(mobile.galleryCards.getByRole('button', { name: title, exact: true })).toBeInViewport();
  }
  await page.setViewportSize(desktop);
  return lists;
}

const songsOf = (list) => list.filter(item => item.startsWith('song: '));
const numbered = (songs, from = 1) => songs.map((song, index) => `song: ${from + index} ${song}`);

const APART = [BONUS_JOIN_MAIN, BONUS_JOIN_BONUS];
const JOINED = [{ title: BONUS_JOIN_MAIN.title, songs: [...BONUS_JOIN_MAIN.songs, ...BONUS_JOIN_BONUS.songs] }];

async function expectFilesInTheirFolders() {
  for (const album of APART) {
    const names = (await fs.readdir(path.join(fixture.owner, album.title))).filter(name => name.endsWith('.mp3')).sort();
    expect(names).toEqual(album.songs.map((_song, index) => `${String((album.firstNumber || 1) + index).padStart(2, '0')}.mp3`));
  }
}

test('FTC-MBID-034 a bonus disc joins its album: one card, one song list, kept by a reload and a rescan', tag,
  async ({ page, galleryActions, appBarActions, stepLogger }) => {
    test.setTimeout(600000);
    const albums = artistAlbums({ page, galleryActions });
    await stepLogger.step('Before the join the artist has two albums, each with its own songs', () => albums.expectAlbums(APART));
    await stepLogger.step('The join is decided, and the next scan lets the app apply it', async () => {
      await recordBonusJoin(fixture);
      await rescan(galleryActions, appBarActions);
    });
    await stepLogger.step('One album is left, and Album Details lists the album songs and the bonus songs', async () => {
      await albums.expectAlbums(JOINED, { timeout: 180000 });
    });
    await stepLogger.step('A reload keeps the one album', async () => {
      await page.reload();
      await albums.expectAlbums(JOINED);
    });
    await stepLogger.step('A full rescan keeps the one album, and no file left its folder', async () => {
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums(JOINED);
      await expectFilesInTheirFolders();
    });
  });

test('FTC-MBID-035 Log History names the joined bonus files, and its Undo gives the bonus album its songs back for good', tag,
  async ({ page, galleryActions, appBarActions, settingsModalAppBarActions, utilityTabBarActions, utilityLogHistoryActions, stepLogger }) => {
    test.setTimeout(600000);
    const albums = artistAlbums({ page, galleryActions });
    const history = utilityLogHistoryActions.utilityLogHistoryTab;
    await stepLogger.step('The join is decided and applied: one album is left', async () => {
      await recordBonusJoin(fixture);
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums(JOINED, { timeout: 180000 });
    });
    await stepLogger.step('Log History holds the join, naming the album and the bonus files by name only', async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('log-history');
      await utilityLogHistoryActions.waitForReady();
      await utilityLogHistoryActions.selectEntryByAction('Bonus songs joined to album', { timeout: 60000 });
      await expect(history.activeListItem).toHaveCount(1);
      await expect(history.detail).toContainText(BONUS_JOIN_MAIN.title);
      await expect(history.detail).toContainText(`File names: ${BONUS_JOIN_BONUS.files.join(', ')}`);
      await expect(history.detail).not.toContainText(fixture.owner);
      await expect(history.undoWrite).toBeEnabled({ timeout: 60000 });
    });
    await stepLogger.step('Undo is recorded on the entry', async () => {
      await history.undoWrite.click();
      await expect(history.undoneBadge).toBeVisible({ timeout: 60000 });
      await expect(history.undoWrite).toHaveCount(0);
    });
    await stepLogger.step('The bonus album is back with exactly its own songs, and the main album with its own', async () => {
      await albums.expectAlbums(APART, { timeout: 120000 });
    });
    await stepLogger.step('A full rescan does not join them again, and no file left its folder', async () => {
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums(APART);
      await expectFilesInTheirFolders();
    });
  });

test('FTC-MBID-045 a joined bonus disc is its own disc in Album Details, after the album\'s songs, at PC width and at 390 px', tag,
  async ({ page, galleryActions, appBarActions, stepLogger }) => {
    test.setTimeout(600000);
    const albums = artistAlbums({ page, galleryActions });
    const joined = [{ title: fixture.main.title, songs: [...fixture.main.songs, ...fixture.bonus.songs] }];
    await stepLogger.step('The join is decided with the bonus songs on disc 2 of the edition, and applied', async () => {
      await recordBonusJoin(fixture, { editionDisc: 2 });
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums(joined, { timeout: 180000 });
    });
    const lists = await stepLogger.step('Album Details is read at both widths', () => trackListsAtBothWidths({ page, galleryActions }, fixture.main.title,
      'disc: CD 2 • Bonus Disc'));
    for (const [width, list] of Object.entries(lists)) {
      await stepLogger.step(`At ${width}: the album's songs, then "CD 2 • Bonus Disc" with the bonus songs numbered from 1`, async () => {
        expect(songsOf(list), width).toEqual([...numbered(fixture.main.songs), ...numbered(fixture.bonus.songs)]);
        const heading = list.indexOf('disc: CD 2 • Bonus Disc');
        expect(heading, `${width}: ${JSON.stringify(list)}`).toBeGreaterThan(-1);
        // No bonus song sits above the bonus disc's heading, and no song of the album below it.
        expect(songsOf(list.slice(0, heading)), width).toEqual(numbered(fixture.main.songs));
        expect(songsOf(list.slice(heading)), width).toEqual(numbered(fixture.bonus.songs));
        expect(list.filter(item => item.startsWith('section: ')), width).toEqual([]);
        // The main album's length, the bonus disc's own and the total each have their line.
        expect(list.filter(item => /^length: Total Main Album Length\b.*\d/u.test(item)), width).toHaveLength(1);
        expect(list.filter(item => /^length: CD 2 • Bonus Disc Length\b.*\d/u.test(item)), width).toHaveLength(1);
        expect(list.filter(item => /^length: Total Length\b.*\d/u.test(item)), width).toHaveLength(1);
      });
    }
  });

test('FTC-MBID-046 a card of four songs numbered from 1 joins its album of eleven as its bonus disc: one card, the four under the card\'s own name, and Undo brings both cards back', tag,
  async ({ page, galleryActions, appBarActions, settingsModalAppBarActions, utilityTabBarActions, utilityLogHistoryActions, stepLogger }) => {
    test.setTimeout(900000);
    const albums = artistAlbums({ page, galleryActions });
    const history = utilityLogHistoryActions.utilityLogHistoryTab;
    const apart = [fixture.bonus, fixture.main];
    const joined = [{ title: fixture.main.title, songs: [...fixture.main.songs, ...fixture.bonus.songs] }];
    await stepLogger.step('Before the join the artist has two cards', () => albums.expectAlbums(apart));
    await stepLogger.step('The join is decided with the four songs listed after the eleven, and applied: one card', async () => {
      await recordBonusJoin(fixture);
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums(joined, { timeout: 180000 });
    });
    const lists = await stepLogger.step('Album Details is read at both widths', () => trackListsAtBothWidths({ page, galleryActions }, fixture.main.title,
      'disc: CD 2 • Bonus EP'));
    for (const [width, list] of Object.entries(lists)) {
      await stepLogger.step(`At ${width}: "CD 1" with the eleven songs, then "CD 2 • Bonus EP" with the four numbered from 1`, async () => {
        // The files carry no disc number: "CD 1" comes from the bonus disc after them.
        expect(list[0], width).toBe('disc: CD 1');
        expect(list.filter(item => item.startsWith('disc: ')), width).toEqual(['disc: CD 1', 'disc: CD 2 • Bonus EP']);
        const heading = list.indexOf('disc: CD 2 • Bonus EP');
        expect(heading, `${width}: ${JSON.stringify(list)}`).toBeGreaterThan(-1);
        expect(songsOf(list.slice(0, heading)), width).toEqual(numbered(fixture.main.songs));
        expect(songsOf(list.slice(heading)), width).toEqual(numbered(fixture.bonus.songs));
        expect(list.filter(item => item.startsWith('section: ')), width).toEqual([]);
        expect(list.filter(item => /^length: Total Length\b.*\d/u.test(item)), width).toHaveLength(1);
      });
    }
    await stepLogger.step('Undo of the join in Log History brings both cards back, each with its own songs', async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('log-history');
      await utilityLogHistoryActions.waitForReady();
      await utilityLogHistoryActions.selectEntryByAction('Bonus songs joined to album', { timeout: 60000 });
      await expect(history.undoWrite).toBeEnabled({ timeout: 60000 });
      await history.undoWrite.click();
      await expect(history.undoneBadge).toBeVisible({ timeout: 60000 });
      await albums.expectAlbums(apart, { timeout: 120000 });
    });
  });

test('FTC-MBID-047 one to three joined bonus songs close the album\'s track list, numbered on, without a heading, at PC width and at 390 px', tag,
  async ({ page, galleryActions, appBarActions, stepLogger }) => {
    test.setTimeout(600000);
    const albums = artistAlbums({ page, galleryActions });
    await stepLogger.step('The join is decided with the two songs listed after the album\'s own, and applied', async () => {
      await recordBonusJoin(fixture);
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums(JOINED, { timeout: 180000 });
    });
    const lists = await stepLogger.step('Album Details is read at both widths', () => trackListsAtBothWidths({ page, galleryActions }, fixture.main.title));
    for (const [width, list] of Object.entries(lists)) {
      await stepLogger.step(`At ${width}: the album's three songs, then the two numbered 4 and 5, no heading`, async () => {
        expect(songsOf(list), width).toEqual([...numbered(fixture.main.songs), ...numbered(fixture.bonus.songs, 4)]);
        expect(list.filter(item => item.startsWith('section: ')), width).toEqual([]);
        expect(list.filter(item => /^disc: .*Bonus/iu.test(item)), width).toEqual([]);
        expect(list.filter(item => /^length: Total Length\b.*\d/u.test(item)), width).toHaveLength(1);
      });
    }
  });

test('FTC-MBID-048 four joined songs numbered on from 12 stand under a heading after the album\'s eleven songs, at PC width and at 390 px', tag,
  async ({ page, galleryActions, appBarActions, stepLogger }) => {
    test.setTimeout(600000);
    const albums = artistAlbums({ page, galleryActions });
    const joined = [{ title: fixture.main.title, songs: [...fixture.main.songs, ...fixture.bonus.songs] }];
    await stepLogger.step('The join is decided for files numbered 12 to 15, and applied: one card', async () => {
      await recordBonusJoin(fixture);
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums(joined, { timeout: 180000 });
    });
    const lists = await stepLogger.step('Album Details is read at both widths', () => trackListsAtBothWidths({ page, galleryActions }, fixture.main.title,
      'section: BONUS FROM ANOTHER EDITION'));
    for (const [width, list] of Object.entries(lists)) {
      await stepLogger.step(`At ${width}: eleven songs, the heading in capitals, then the four numbered 12 to 15`, async () => {
        expect(songsOf(list), width).toEqual([...numbered(fixture.main.songs), ...numbered(fixture.bonus.songs, 12)]);
        expect(list.filter(item => item.startsWith('section: ')), width).toEqual(['section: BONUS FROM ANOTHER EDITION']);
        const heading = list.indexOf('section: BONUS FROM ANOTHER EDITION');
        expect(songsOf(list.slice(0, heading)), width).toEqual(numbered(fixture.main.songs));
        expect(songsOf(list.slice(heading)), width).toEqual(numbered(fixture.bonus.songs, 12));
        expect(list.filter(item => /^disc: .*Bonus/iu.test(item)), width).toEqual([]);
        expect(list.filter(item => /^length: Total Length\b.*\d/u.test(item)), width).toHaveLength(1);
      });
    }
  });

test('FTC-MBID-064 the album\'s first disc and its joined disc are headed by their MusicBrainz names in Album Details, at PC width and at 390 px', tag,
  async ({ page, galleryActions, appBarActions, stepLogger }) => {
    test.setTimeout(600000);
    const { main, bonus } = fixture;
    const headings = ['disc: CD 1 • Morning Shift', 'disc: CD 2 • Night Shift'];
    await stepLogger.step('The join is decided on an edition that names both its discs, and applied', async () => {
      await recordBonusJoin(fixture, { editionDisc: 2, discTitles: ['Morning Shift', 'Night Shift'] });
      await rescan(galleryActions, appBarActions);
      await artistAlbums({ page, galleryActions }).expectAlbums(
        [{ title: main.title, songs: [...main.songs, ...bonus.songs] }], { timeout: 180000 });
    });
    const lists = await stepLogger.step('Album Details is read at both widths', () => (
      trackListsAtBothWidths({ page, galleryActions }, main.title, headings[1])));
    for (const [width, list] of Object.entries(lists)) {
      await stepLogger.step(`At ${width}: each disc's songs under its own name, and never "Bonus Disc"`, async () => {
        const shown = `${width}: ${JSON.stringify(list)}`;
        expect(list.filter(item => item.startsWith('disc: ')), shown).toEqual(headings);
        const at = list.indexOf(headings[1]);
        expect(list[0], shown).toBe(headings[0]);
        expect(songsOf(list.slice(0, at)), shown).toEqual(numbered(main.songs));
        expect(songsOf(list.slice(at)), shown).toEqual(numbered(bonus.songs));
        expect(list.filter(item => /bonus/iu.test(item)), shown).toEqual([]);
        expect(list.filter(item => item.startsWith('length: CD 2')), shown).toEqual([expect.stringMatching(/^length: CD 2 • Night Shift Length\b.*\d/u)]);
      });
    }
  });

test('FTC-MBID-070 two folders that are the two discs of one release are one album under its title, with both discs named, at PC width and at 390 px', tag,
  async ({ page, galleryActions, appBarActions, settingsModalAppBarActions, utilityEditsQueueActions, utilityLogHistoryActions,
    utilityTabBarActions, stepLogger }) => {
    test.setTimeout(600000);
    const albums = artistAlbums({ page, galleryActions });
    const [first, second] = WHOLE_DISC_RELEASE.discs;
    const songs = [...first.songs, ...second.songs];
    const headings = [`disc: CD 1 • ${first.title}`, `disc: CD 2 • ${second.title}`];
    await stepLogger.step('Before the match the artist has two cards with the cut titles', () => (
      albums.expectAlbums([fixture.main, fixture.bonus])));
    await stepLogger.step('Both folders are matched to the release\'s discs: one card is left, under the release\'s title', async () => {
      expect(await recordWholeDiscs(fixture)).toEqual({ joins: [['joined', 2]] });
      await rescan(galleryActions, appBarActions);
      await expect.poll(async () => (await correctJoinedAlbum(fixture)).songs, { timeout: 180000 }).toBe(songs.length);
      await albums.expectAlbums([{ title: WHOLE_DISC_RELEASE.title, songs }], { timeout: 180000 });
    });
    const lists = await stepLogger.step('Album Details is read at both widths', () => (
      trackListsAtBothWidths({ page, galleryActions }, WHOLE_DISC_RELEASE.title, headings[1])));
    for (const [width, list] of Object.entries(lists)) {
      await stepLogger.step(`At ${width}: each disc's songs under its own name, numbered from 1, the misspelt song corrected`, async () => {
        const shown = `${width}: ${JSON.stringify(list)}`;
        expect(list.filter(item => item.startsWith('disc: ')), shown).toEqual(headings);
        const at = list.indexOf(headings[1]);
        expect(list[0], shown).toBe(headings[0]);
        expect(songsOf(list.slice(0, at)), shown).toEqual(numbered(first.songs));
        expect(songsOf(list.slice(at)), shown).toEqual(numbered(second.songs));
        expect(list.filter(item => /bonus/iu.test(item)), shown).toEqual([]);
      });
    }
    await stepLogger.step('A full rescan brings no second card back', async () => {
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums([{ title: WHOLE_DISC_RELEASE.title, songs }]);
    });
    await stepLogger.step('Log History calls it a joined disc, not bonus songs', async () => {
      const history = utilityLogHistoryActions.utilityLogHistoryTab;
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('log-history');
      await utilityLogHistoryActions.waitForReady();
      await utilityLogHistoryActions.selectEntryByAction('Disc joined to album', { timeout: 60000 });
      await expect(history.activeListItem).toHaveCount(1);
      await expect(history.detail).toContainText(`${second.songs.length} songs of ${fixture.bonus.title} joined`);
      await expect(history.detail).not.toContainText('bonus songs');
      await settingsModalAppBarActions.closeSettings();
    });
    await stepLogger.step('The title is an applied change in the Edits Queue, and its Undo shows the files\' title again', async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('edits-queue');
      await utilityEditsQueueActions.expectLoaded();
      await utilityEditsQueueActions.expectChangeState('album_title', fixture.artist, WHOLE_DISC_RELEASE.title, 'Applied', { timeout: 60000 });
      await utilityEditsQueueActions.undoChange('album_title', fixture.artist, WHOLE_DISC_RELEASE.title);
      await settingsModalAppBarActions.closeSettings();
      await albums.expectAlbums([{ title: fixture.main.title, songs }], { timeout: 60000 });
    });
  });

test('FTC-MBID-091 an album titled by its own name joins the album titled as their release as its second disc, headed by that name, at PC width and at 390 px', tag,
  async ({ page, galleryActions, appBarActions, settingsModalAppBarActions, utilityAppearanceActions, utilityLogHistoryActions,
    utilityTabBarActions, stepLogger }) => {
    test.setTimeout(600000);
    const albums = artistAlbums({ page, galleryActions });
    const { main, bonus } = fixture;
    const songs = [...main.songs, ...bonus.songs];
    // The first disc by the release's name for it; the second, which the release does not name, by its album's own.
    const headings = [`disc: CD 1 • ${OWN_NAME_RELEASE.discs[0].title}`, `disc: CD 2 • ${bonus.title}`];
    // Both are of one year, so the cards stand by title: the second album's first.
    await stepLogger.step('Before the match the artist has two cards, each under its own title', () => (
      albums.expectAlbums([bonus, main])));
    await stepLogger.step('Both are matched to the two discs of one release titled as the first: one card is left, under that title', async () => {
      expect(await recordWholeDiscs(fixture, OWN_NAME_RELEASE)).toEqual({ joins: [['joined', 2]] });
      await rescan(galleryActions, appBarActions);
      await expect.poll(async () => (await correctJoinedAlbum(fixture)).songs, { timeout: 180000 }).toBe(songs.length);
      await albums.expectAlbums([{ title: main.title, songs }], { timeout: 180000 });
    });
    await stepLogger.step('The app is shown in Solid Black for the pictures', async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('appearance');
      await utilityAppearanceActions.choosePalette('black');
      await utilityAppearanceActions.save();
      await settingsModalAppBarActions.closeSettings();
    });
    const lists = await stepLogger.step('Album Details is read and pictured at both widths', () => (
      trackListsAtBothWidths({ page, galleryActions }, main.title, headings[1], 'two-discs-one-album')));
    for (const [width, list] of Object.entries(lists)) {
      await stepLogger.step(`At ${width}: the album's songs as CD 1, then "${headings[1].slice(6)}" with the second album's songs numbered from 1`, async () => {
        const shown = `${width}: ${JSON.stringify(list)}`;
        expect(list.filter(item => item.startsWith('disc: ')), shown).toEqual(headings);
        const at = list.indexOf(headings[1]);
        expect(list[0], shown).toBe(headings[0]);
        expect(songsOf(list.slice(0, at)), shown).toEqual(numbered(main.songs));
        expect(songsOf(list.slice(at)), shown).toEqual(numbered(bonus.songs));
        expect(list.filter(item => /bonus/iu.test(item)), shown).toEqual([]);
      });
    }
    await stepLogger.step('A full rescan brings no second card back', async () => {
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums([{ title: main.title, songs }]);
    });
    await stepLogger.step('Log History calls it a joined disc and names the second album', async () => {
      const history = utilityLogHistoryActions.utilityLogHistoryTab;
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('log-history');
      await utilityLogHistoryActions.waitForReady();
      await utilityLogHistoryActions.selectEntryByAction('Disc joined to album', { timeout: 60000 });
      await expect(history.activeListItem).toHaveCount(1);
      await expect(history.detail).toContainText(`${bonus.songs.length} songs of ${bonus.title} joined`);
      await expect(history.detail).not.toContainText('bonus songs');
      await settingsModalAppBarActions.closeSettings();
    });
  });

test('FTC-MBID-054 an extra disc with a name of its own stands on its album under that name, and its songs are listened to on the main album', tag,
  async ({
    page, galleryActions, appBarActions, globalPlayerActions, playbackEvidence, settingsModalAppBarActions, stepLogger,
    trackModalActions, utilityIntegrationsActions, utilityTabBarActions,
  }, testInfo) => {
    test.setTimeout(600000);
    const albums = artistAlbums({ page, galleryActions });
    const mobile = new MobileLayoutPage(page);
    const { main, bonus } = fixture;
    const heading = `CD 2 • ${bonus.title}`;
    await stepLogger.step('Before the join the artist has both cards, and the song without an artist tag is on its album', () => (
      albums.expectAlbums([main, bonus])));
    await stepLogger.step('The join is decided and applied: one card is left, none for the extra disc', async () => {
      await recordBonusJoin(fixture);
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums([{ title: main.title, songs: [...main.songs, ...bonus.songs] }], { timeout: 180000 });
    });
    const lists = await stepLogger.step('Album Details is read at both widths', () => (
      trackListsAtBothWidths({ page, galleryActions }, main.title, `disc: ${heading}`)));
    for (const [width, list] of Object.entries(lists)) {
      await stepLogger.step(`At ${width}: the album's songs, then "${heading}" with the disc's own, and never "Bonus Disc"`, async () => {
        const shown = `${width}: ${JSON.stringify(list)}`;
        expect(list.filter(item => item.startsWith('disc: ')), shown).toEqual(['disc: CD 1', `disc: ${heading}`]);
        const at = list.indexOf(`disc: ${heading}`);
        expect(songsOf(list.slice(0, at)), shown).toEqual(numbered(main.songs));
        expect(songsOf(list.slice(at)), shown).toEqual(numbered(bonus.songs));
        expect(list.filter(item => item.startsWith('section: ')), shown).toEqual([]);
        expect(list.filter(item => /bonus/iu.test(item)), shown).toEqual([]);
        // The three lengths: the main album's, the disc's under its name, and the total.
        const lengths = list.filter(item => item.startsWith('length: '));
        expect(lengths, shown).toHaveLength(3);
        expect(lengths[0], shown).toMatch(/^length: Total Main Album Length\b.*\d/u);
        expect(lengths[1], shown).toMatch(new RegExp(`^length: ${heading} Length\\b.*\\d`, 'u'));
        expect(lengths[2], shown).toMatch(/^length: Total Length\b.*\d/u);
      });
    }
    try {
      await stepLogger.step('A song of the disc is played to its end with a connected Last.fm account', async () => {
        await settingsModalAppBarActions.openSettings();
        await utilityTabBarActions.openTab('integrations');
        await utilityIntegrationsActions.waitForReady();
        await utilityIntegrationsActions.ensureLastfmConnected({ username: 'fixture_listener', password: 'fixture-password' });
        await settingsModalAppBarActions.closeSettings();
        await albums.open();
        await mobile.galleryCards.getByRole('button', { name: main.title, exact: true }).click();
        await trackModalActions.waitForInteractiveSummary();
        // The album's last song, so nothing plays after it.
        const mark = await playbackEvidence.playbackMark();
        const { path: songPath } = await trackModalActions.playTrackByTitle(bonus.songs.at(-1));
        await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: songPath }, { timeout: 30000 });
        await expect(globalPlayerActions.globalPlayer.title).toContainText(bonus.songs.at(-1));
      });
      await stepLogger.step('Last.fm is told the main album, both while the song plays and in the scrobble', async () => {
        const told = async method => (await readLastfmProviderRequests(testInfo))
          .filter(request => request.method === method && request.track === bonus.songs.at(-1) && request.artist === fixture.artist)
          .map(request => request.album);
        await expect.poll(() => told('track.updateNowPlaying'), { timeout: 30000 }).toEqual([main.title]);
        await expect.poll(() => told('track.scrobble'), { timeout: 60000 }).toEqual([main.title]);
      });
    } finally {
      await disconnectLastfmAfterTest(page).catch(error => console.error(`[lastfm-teardown] ${error.message}`));
    }
  });
