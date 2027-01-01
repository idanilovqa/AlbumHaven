// FTC-GENRE-PILLS-001/002/003: an album's MusicBrainz genres as genre pills, through the real UI.
// - A card shows whole compact labels, the last with the number of the others ("art rock +7"), never a number alone
//   and no "…" label. On a desktop its tracks line holds one; pointing at the counted label lists every genre inside
//   the card. A phone card fills its line with the labels that fit, or shows none.
// - The Album Details header and the phone block under the cover show every genre their line holds, in pills of their
//   labels' size, then a "…" pill for the others and none when all fit. The "…" opens the rest as an overlay: nothing on the page moves.
// - On a desktop a card's genres sit on its tracks line, between the track count and the length, so a card with
//   genres is as tall as one without.
// - Every genre label reads in lower case, however the genre is stored ("Progressive Rock", "IDM").
// - Genres are the release group's genres, then its tags that a stored, reviewed class calls a genre. Moods and tags
//   never classified are not shown.
// - On a phone grid the genres sit on the card's bottom line, left of the length, or for a whole row of cards on a line
//   below it, at one level: never cut, and 6 px below the lines above. The Album Details header has no genre pill: the genres show only under the cover.
import { expect, test } from '../support/baseFixtures.js';
import { GenrePills } from '../poms/genrePills.js';
import { picture, solidBlack } from '../helpers/solidBlackPictures.js';
import {
  GENRE_PILLS_ARTIST, GENRE_TAG, MANY_GENRES, MOOD_TAG, ONE_GENRE, SIX_SHORT_GENRES, STORED_SIX_SHORT_GENRES, UNCLASSIFIED_TAG,
  removeGenrePillsFixture, seedGenrePillsFixture,
} from '../helpers/genrePillsFixture.js';

const tag = { tag: '@area:gallery' };
const ARTIST_URL = `/?surface=albums&artist=${encodeURIComponent(GENRE_PILLS_ARTIST)}`;
const EVERY_GENRE = [...MANY_GENRES, GENRE_TAG];

// A card's line: the first genres in compact labels, whole and inside the line, the last with the number of the
// others where it fits, and no "…".
function expectCardLine(read, genres) {
  const shown = genres.slice(0, read.pills.length);
  const rest = genres.length - shown.length;
  if (rest && shown.length && read.pills.join() !== genres[0]) shown[shown.length - 1] += ` +${rest}`;
  expect(read.pills).toEqual(shown);
  expect(read.compact).toBe(true);
  expect(read.whole, 'the label is whole and inside the line').toBe(true);
  expect(read.hasMore, 'a card has no "…"').toBe(false);
  expect(read.popover).toBeNull();
}

// An Album Details list shows a leading run of the genres in pills of its labels' size, then "…"; its popover holds every genre
// the line leaves out.
function expectDetailsList(read, genres) {
  expect(read.pills.length).toBeGreaterThan(0);
  expect(read.pills).toEqual(genres.slice(0, read.pills.length));
  expect(read.whole, 'every pill is whole and inside the line').toBe(true);
  expect(read.label).toBe(true);
  expect(new Set(read.tops).size, 'the pills stay on one line').toBe(1);
  expect(read.more).toBe(read.pills.length < genres.length ? '…' : null);
}

async function expectRestInPopover(pills, scope, genres) {
  let before;
  let open;
  // Album Details may still redraw its header and cover block once after it opens, which drops an open list and
  // fits the new one: read and open it again until a drawn list stays put.
  await expect(async () => {
    before = await pills.readList(scope);
    expect(before.pills.length).toBeGreaterThan(0);
    if (!(await pills.popover(scope).count())) await pills.more(scope).click();
    await expect(pills.popover(scope)).toBeVisible({ timeout: 2000 });
    open = await pills.readList(scope);
    expect(open.popover).not.toBeNull();
    expect(open.pills, 'opening the rest moves no pill').toEqual(before.pills);
    expect(open.box, 'opening the rest moves nothing').toEqual(before.box);
  }).toPass({ timeout: 20000 });
  expect([...open.pills, ...open.popover.filter((name) => !open.pills.includes(name))]).toEqual(genres);
  for (const hidden of [MOOD_TAG, UNCLASSIFIED_TAG]) expect(open.popover).not.toContain(hidden);
  return open;
}

test.describe('FTC-GENRE-PILLS-001 desktop genre pills', () => {
  test('FTC-GENRE-PILLS-001 on a desktop a card shows its first genre and the number of the others, and Album Details shows every one its line holds, then "…" opening the rest over the page', tag,
    async ({ galleryActions, page, stepLogger, trackModalActions, settingsModalAppBarActions, utilityTabBarActions, utilityAppearanceActions }) => {
      test.setTimeout(600000);
      const pills = new GenrePills(page);
      try {
        const { many, one } = await seedGenrePillsFixture();
        const manyCard = pills.card(many);
        const oneCard = pills.card(one);
        await solidBlack({ page, settingsModalAppBarActions, utilityTabBarActions, utilityAppearanceActions }, 'genre-list');

        await stepLogger.step('Open the artist whose albums carry the seeded genres', async () => {
          await galleryActions.goto(ARTIST_URL);
          await galleryActions.waitForGalleryReady();
          await galleryActions.waitForAlbumVisible(many);
          await galleryActions.waitForAlbumVisible(one);
        });

        await stepLogger.step('A card shows its first genre and the number of the others, no number for one genre; the mood and the unclassified tag never show', async () => {
          const manyLine = await pills.readList(manyCard);
          expect(manyLine.pills).toEqual([`${EVERY_GENRE[0]} +${EVERY_GENRE.length - 1}`]);
          expectCardLine(manyLine, EVERY_GENRE);
          await expect(manyCard).not.toContainText(MOOD_TAG);
          await expect(manyCard).not.toContainText(UNCLASSIFIED_TAG);
          const single = await pills.readList(oneCard);
          expect(single.pills).toEqual(ONE_GENRE);
          expectCardLine(single, ONE_GENRE);
        });

        // The list as the page draws it: under its label, so none of the card's own details is covered, past the
        // card's edge, which cannot clip it, on top of whatever is there, with nothing on the card or the page moved.
        const expectListUnderItsLabel = async (before) => {
          await expect(pills.popover(manyCard)).toBeVisible();
          expect((await pills.readList(manyCard)).popover).toEqual(EVERY_GENRE);
          const open = await pills.readOpenCardList(manyCard);
          expect(await pills.readCardLayout(manyCard), 'nothing on the card moves').toEqual(before.layout);
          expect(open.scroll, 'the page keeps its place').toEqual(before.scroll);
          expect(open.list.top, 'under the label').toBeGreaterThanOrEqual(open.label.bottom);
          expect(open.list.top - open.label.bottom, 'and next to it').toBeLessThanOrEqual(5);
          for (const detail of open.details) {
            const apart = open.list.right <= detail.left || detail.right <= open.list.left || open.list.bottom <= detail.top || detail.bottom <= open.list.top;
            expect(apart, 'the list covers none of its card\'s own details').toBe(true);
          }
          expect(open.details.length, 'artwork, title, artist line, track count and length were read').toBeGreaterThanOrEqual(4);
          expect(open.list.bottom, 'the card does not clip it').toBeGreaterThan(open.card.bottom);
          expect(open.list.left).toBeGreaterThanOrEqual(0);
          expect(open.list.right).toBeLessThanOrEqual(open.window.width);
          expect(open.list.bottom).toBeLessThanOrEqual(open.window.height);
          expect(open.inSight, 'every genre is on top where it is drawn').toBe(true);
        };

        await stepLogger.step('Pointing at the counted label lists every genre under it, clear of the card\'s details; leaving it closes the list', async () => {
          // Pointing at a label off the screen scrolls the page, so the card is brought into view before it is measured.
          await pills.counted(manyCard).scrollIntoViewIfNeeded();
          await pills.trackCount(manyCard).hover();
          const before = { layout: await pills.readCardLayout(manyCard) };
          await picture(page, 'genre-list-closed');
          await pills.counted(manyCard).hover();
          await expect(pills.popover(manyCard)).toBeVisible();
          await picture(page, 'genre-list-open-under-the-pointer');
          before.scroll = (await pills.readOpenCardList(manyCard)).scroll;
          await expectListUnderItsLabel(before);
          await pills.trackCount(manyCard).hover();
          await expect(pills.popover(manyCard)).toHaveCount(0);

          // The keyboard: the artwork is the card's first stop and the label the next; Escape closes the list alone.
          await pills.artwork(manyCard).focus();
          await page.keyboard.press('Tab');
          await expect(pills.counted(manyCard)).toBeFocused();
          await expectListUnderItsLabel(before);
          await picture(page, 'genre-list-open-with-keyboard-focus');
          await page.keyboard.press('Escape');
          await expect(pills.popover(manyCard)).toHaveCount(0);
          await expect(pills.counted(manyCard)).toBeFocused();
          // Escape was the list's: Album Details is not open.
          await trackModalActions.waitForClosed();

          // A press keeps it open with the pointer elsewhere; a press elsewhere closes it.
          await pills.counted(manyCard).click();
          // On the card's own track count: another album may be off the screen, and pointing at it would scroll the page.
          await pills.trackCount(manyCard).hover();
          await expectListUnderItsLabel(before);
          await page.keyboard.press('Escape');
          await expect(pills.popover(manyCard)).toHaveCount(0);
        });

        await stepLogger.step('A card with genres is as tall as one without: its genres sit on the tracks line', async () => {
          const withGenres = await pills.readCardLayout(manyCard);
          const plain = await pills.readCardLayout(pills.cardsWithoutGenres.first());
          expect(plain.genre).toBeNull();
          expect(Math.abs(withGenres.info.height - plain.info.height), 'the card keeps its old height').toBeLessThanOrEqual(0.5);
          const { tracks, length, pill } = withGenres;
          expect(Math.abs((pill.top + pill.bottom) / 2 - (tracks.top + tracks.bottom) / 2), 'on the tracks line').toBeLessThanOrEqual(1);
          expect(pill.left).toBeGreaterThan(tracks.right);
          expect(pill.right).toBeLessThan(length.left);
        });

        await stepLogger.step('The Album Details header shows as many genres as it holds, then "…" listing every genre', async () => {
          await galleryActions.clickAlbumDetailsByAlbumName(many);
          await trackModalActions.waitForLoadedSummary();
          const header = pills.albumDetailsHeaderGenres;
          await expect(header).toBeVisible();
          const line = await pills.readList(header);
          expectDetailsList(line, EVERY_GENRE);
          expect(line.pills.length, 'the width decides, not a fixed number').toBeGreaterThan(4);
          const open = await expectRestInPopover(pills, header, EVERY_GENRE);
          expect(open.popoverBox.top, 'the rest opens below the header').toBeGreaterThanOrEqual(open.box.bottom - 1);
        });

        await stepLogger.step('Every label on the header line has the type label\'s height and shares one centre with the others', async () => {
          const line = await pills.readAlbumDetailsLabelLine();
          const kinds = line.map((item) => item.kind);
          expect(kinds).toContain('type');
          expect(kinds.filter((kind) => kind === 'genre').length).toBeGreaterThanOrEqual(2);
          expect(kinds).toContain('more');
          const type = line.find((item) => item.kind === 'type');
          expect(type.height).toBeGreaterThan(0);
          for (const label of line.filter((item) => item.kind !== 'year')) {
            expect(label.height, `${label.kind}: the type label's height`).toBe(type.height);
          }
          // A label's box and its text share the line's centre; the year is text alone.
          const centres = line.flatMap((item) => (item.kind === 'year' ? [item.textCentre] : [item.centre, item.textCentre]));
          expect(Math.max(...centres) - Math.min(...centres), `one centre for ${kinds.join(', ')}`).toBeLessThanOrEqual(1);
        });
      } finally {
        await removeGenrePillsFixture();
      }
    });
});

test.describe('FTC-GENRE-PILLS-003 desktop genres that all fit', () => {
  test('FTC-GENRE-PILLS-003 on a desktop Album Details shows six short genres whole on its header line, with no "…"', tag,
    async ({ galleryActions, page, stepLogger, trackModalActions }) => {
      test.setTimeout(300000);
      const pills = new GenrePills(page);
      try {
        const { many: album } = await seedGenrePillsFixture({ firstGenres: STORED_SIX_SHORT_GENRES });

        await stepLogger.step('Open Album Details of an album with six short genres', async () => {
          await galleryActions.goto(ARTIST_URL);
          await galleryActions.waitForGalleryReady();
          await galleryActions.waitForAlbumVisible(album);
          // The first genre is stored in capitals ("IDM"); its label reads in lower case.
          expectCardLine(await pills.readList(pills.card(album)), SIX_SHORT_GENRES);
          await galleryActions.clickAlbumDetailsByAlbumName(album);
          await trackModalActions.waitForLoadedSummary();
          await expect(pills.albumDetailsHeaderGenres).toBeVisible();
        });

        await stepLogger.step('Every genre stands whole on the header line, and no "…" is drawn', async () => {
          const line = await pills.readList(pills.albumDetailsHeaderGenres);
          expect(line.pills).toEqual(SIX_SHORT_GENRES);
          expect(line.more, 'no "…"').toBeNull();
          expectDetailsList(line, SIX_SHORT_GENRES);
          await expect(pills.more(pills.albumDetailsHeaderGenres)).toBeHidden();
          await expect(pills.popover(pills.albumDetailsHeaderGenres)).toHaveCount(0);
          const kinds = (await pills.readAlbumDetailsLabelLine()).map((item) => item.kind);
          expect(kinds.filter((kind) => kind === 'genre')).toHaveLength(SIX_SHORT_GENRES.length);
          expect(kinds).not.toContain('more');
        });
      } finally {
        await removeGenrePillsFixture();
      }
    });
});

test.describe('FTC-GENRE-PILLS-002 phone genre pills', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-GENRE-PILLS-002 on a phone every card with genres shows one whole and clear of its other lines, also in a narrower window, and Album Details shows genres only under the cover', tag,
    async ({ galleryActions, page, stepLogger, trackModalActions }) => {
      test.setTimeout(300000);
      const pills = new GenrePills(page);
      try {
        const { many, one } = await seedGenrePillsFixture();
        const manyCard = pills.card(many);
        const oneCard = pills.card(one);

        await stepLogger.step('Open the artist whose albums carry the seeded genres', async () => {
          // The phone's card grid, whose tiles give the genres their own row (a phone list row keeps them on its
          // tracks line).
          await galleryActions.goto(`${ARTIST_URL}&gallery_display=cards`);
          await galleryActions.waitForAlbumVisible(many, { timeout: 60000 });
          await galleryActions.waitForAlbumVisible(one, { timeout: 60000 });
        });

        // Each card shows a whole genre that touches nothing; a label below the tracks line stands 6 px under what is
        // above it. Cards of one row have their genres at one level.
        const expectPhoneCards = async () => {
          for (const [card, genres] of [[manyCard, EVERY_GENRE], [oneCard, ONE_GENRE]]) {
            const line = await pills.readList(card);
            expect(line.pills.length, 'a genre shows').toBeGreaterThan(0);
            await expect(pills.counted(card), 'a phone card\'s genre is text: it opens no list').toHaveCount(0);
            expectCardLine(line, genres);
            const { info, pill, tracks, length, rating } = await pills.readCardLayout(card);
            const others = [tracks, length, rating].filter(Boolean);
            expect(pill.left).toBeGreaterThanOrEqual(info.left);
            expect(line.box.right).toBeLessThanOrEqual(info.right);
            for (const other of others) {
              expect(line.box.right <= other.left + 0.5 || line.box.left >= other.right - 0.5 || pill.top >= other.bottom - 0.5, 'the label is clear of the others').toBe(true);
            }
            if (pill.top >= tracks.bottom) {
              const above = others.map(({ bottom }) => bottom).filter((bottom) => bottom <= pill.top + 0.5);
              expect(pill.top - Math.max(...above), 'the air above the label').toBeCloseTo(6, 0);
            }
          }
          const [first, second] = [await pills.readCardLayout(manyCard), await pills.readCardLayout(oneCard)];
          if (Math.abs(first.card.top - second.card.top) <= 1) expect(Math.abs(first.genre.bottom - second.genre.bottom)).toBeLessThanOrEqual(1);
        };
        const cardWidth = async () => { const { card } = await pills.readCardLayout(manyCard); return card.right - card.left; };

        await stepLogger.step('Every card with genres shows one whole, clear of its other lines', expectPhoneCards);

        await stepLogger.step('The same after the window becomes wider and then narrower with the cards in view', async () => {
          const before = await cardWidth();
          await page.setViewportSize({ width: 860, height: 844 });
          await expect.poll(cardWidth).toBeGreaterThan(before + 20);
          await expectPhoneCards();
          await page.setViewportSize({ width: 360, height: 844 });
          await expect.poll(cardWidth).toBeLessThan(before);
          await expectPhoneCards();
          await page.setViewportSize({ width: 390, height: 844 });
          await expect.poll(cardWidth).toBe(before);
        });

        await stepLogger.step('Album Details: no genre pill in the header, every genre under the cover', async () => {
          await galleryActions.clickAlbumDetailsByAlbumName(many);
          await trackModalActions.waitForLoadedSummary();
          const cover = pills.albumDetailsCoverGenres;
          await expect(cover).toBeVisible();
          await expect(pills.albumDetailsHeaderGenres).toBeHidden();
          await expect(pills.mobilePageSummaryGenres).toHaveCount(0);
          expectDetailsList(await pills.readList(cover), EVERY_GENRE);
          await expectRestInPopover(pills, cover, EVERY_GENRE);
        });
      } finally {
        await removeGenrePillsFixture();
      }
    });
});
