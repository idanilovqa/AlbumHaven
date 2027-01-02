// What an album shows once it has a certain MusicBrainz release (Delivery 2), through the real UI on desktop and at
// 390 px: named discs numbered from 1, a placeholder song title filled in, guests under a song as names of their own,
// album titles spelled out with their second part kept, and the edition on the cards of two editions.
// The seeds (musicbrainzIdentityFixture.js, FTC-MBID-021 to 025) run before the app starts; the application compares
// the seeded releases by itself afterwards, so each case waits for the result to be shown.
import { expect, test } from '../support/baseFixtures.js';
import { SHOWN_ALBUMS } from '../helpers/musicbrainzIdentityFixture.js';
import { ShownAlbums } from '../poms/shownAlbums.js';
import { holdFinger, tapFinger } from '../helpers/fingerHold.js';

const { band, songs, discs, placeholder, guests, titles, editions, loneEditions } = SHOWN_ALBUMS;
// The band is reached by searching its name: the seeds rename an artist in its rows, which a search finds, while
// the artist's own address answers with no albums for a name the seeds gave.
const BAND_URL = `/?surface=albums&q=${encodeURIComponent(band.name)}`;
const PHONE = { width: 390, height: 844 };
const SHOWN_WITHIN = { timeout: 180000, intervals: [2000, 5000] };
const NO_COLOUR = 'rgba(0, 0, 0, 0)';
const numbers = (count) => Array.from({ length: count }, (_, index) => String(index + 1));
// A song's title cell starts with its title; a credit line may follow, further title words in parentheses may not.
const titled = (title) => new RegExp(`^\\s*${title.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?!\\s*[(\\[])`);

// One check on the desktop page, then the same check on a 390 px wide page.
async function atBothSizes({ page, stepLogger }, check) {
  await stepLogger.step('On desktop', () => check('desktop'));
  const desktop = page.viewportSize();
  await page.setViewportSize(PHONE);
  try {
    await stepLogger.step('On a phone, 390 px wide', () => check('phone'));
  } finally {
    await page.setViewportSize(desktop);
  }
}

async function openBand({ galleryActions }, album) {
  await galleryActions.goto(BAND_URL);
  await galleryActions.waitForAlbumVisible(album, { timeout: 60000 });
}

// Opens the album's details from its card (`card` is the card's whole title line). The compare runs after start-up,
// so the page is loaded again until `shown` holds.
async function openAlbumShowing(fixtures, card, shown) {
  const { galleryActions, trackModalActions } = fixtures;
  await expect(async () => {
    await openBand(fixtures, card);
    await galleryActions.clickAlbumDetailsByAlbumName(card);
    await trackModalActions.waitForLoadedSummary();
    await shown();
  }).toPass(SHOWN_WITHIN);
}

test('FTC-MBID-021 a flat album shows its release\'s named discs, each numbered from 1', { tag: '@area:album-details' }, async ({
  galleryActions, page, stepLogger, trackModalActions,
}) => {
  test.setTimeout(480000);
  const shown = new ShownAlbums(page);
  await atBothSizes({ page, stepLogger }, async () => {
    await openAlbumShowing({ galleryActions, trackModalActions }, discs.album, async () => {
      await expect(shown.discHeadings).toHaveCount(2, { timeout: 5000 });
      await expect(shown.discNumbers(1)).toHaveText(numbers(discs.counts[1]), { timeout: 5000 });
    });
    // The discs carry the release's names as CD names.
    await expect(shown.discHeadings).toHaveText(discs.names.map((name, index) => new RegExp(`^\\s*CD ${index + 1} • ${name}`)));
    await expect(shown.discHeadings.nth(1)).toBeVisible();
    await expect(shown.discHeadings.first()).toBeVisible();
    // Each disc holds its own songs in order, and the second disc starts at 1 again.
    await expect(shown.discNumbers(0)).toHaveText(numbers(discs.counts[0]));
    await expect(shown.discTitles(0)).toHaveText(songs.slice(0, discs.counts[0]).map(titled));
    await expect(shown.discNumbers(1)).toHaveText(numbers(discs.counts[1]));
    await expect(shown.discTitles(1)).toHaveText(songs.slice(discs.counts[0]).map(titled));
    await expect(shown.detailsTitle).toContainText(discs.album);
  });
});

test('FTC-MBID-022 a song tagged with a placeholder shows its release\'s title', { tag: '@area:album-details' }, async ({
  galleryActions, page, stepLogger, trackModalActions,
}) => {
  test.setTimeout(480000);
  const shown = new ShownAlbums(page);
  await atBothSizes({ page, stepLogger }, async () => {
    const song = shown.discTitles(placeholder.disc - 1).nth(placeholder.position - 1);
    await openAlbumShowing({ galleryActions, trackModalActions }, placeholder.album, async () => {
      await expect(song).toHaveText(titled(placeholder.title), { timeout: 5000 });
    });
    await expect(song).toBeVisible();
    await expect(shown.discNumbers(placeholder.disc - 1).nth(placeholder.position - 1)).toHaveText(String(placeholder.position));
    // The placeholder is shown nowhere, and no other song changed.
    await expect(shown.rowTitles().filter({ hasText: placeholder.tag })).toHaveCount(0);
    await expect(shown.rowTitles()).toHaveText(songs.map(titled));
  });
});

test('FTC-MBID-023 guests stand under their song as "feat." names of their own, and a guest in the library opens its gallery', { tag: '@area:album-details' }, async ({
  galleryActions, page, stepLogger, trackModalActions,
}, testInfo) => {
  test.setTimeout(480000);
  const shown = new ShownAlbums(page);
  const row = shown.rows.nth(guests.number - 1);
  const linked = shown.creditLink(row, guests.linked);
  const picture = async (name) => testInfo.attach(name, { body: await page.screenshot(), contentType: 'image/png' });
  await atBothSizes({ page, stepLogger }, async (size) => {
    await openAlbumShowing({ galleryActions, trackModalActions }, guests.album, async () => {
      await expect(shown.credit(row)).toHaveText(`feat. ${guests.linked}, ${guests.outside}`, { timeout: 5000 });
    });
    // The line stands under the song's title, inside the song's row.
    await expect(shown.rowTitle(row)).toContainText(songs[guests.number - 1]);
    const [cell, credit, rowBox] = await Promise.all([
      shown.rowTitle(row).boundingBox(), shown.credit(row).boundingBox(), row.boundingBox()]);
    expect(credit.y, 'the credit starts below the title line').toBeGreaterThan(cell.y + 4);
    expect(credit.y + credit.height).toBeLessThanOrEqual(rowBox.y + rowBox.height + 0.5);
    // Each credited name is a part of its own: the guest in the library a link, the other text with a tooltip.
    await expect(shown.creditGuests(row)).toHaveText([guests.linked, guests.outside]);
    await expect(linked).toBeVisible();
    await expect(shown.creditOutside(row, guests.outside)).toBeVisible();
    await expect(shown.credit(row).getByRole('button', { name: guests.outside })).toHaveCount(0);
    // What is drawn is compared below: the start-up screen, which fades out over the page, is gone first.
    await expect(shown.startUp).toBeHidden({ timeout: 20000 });
    // At rest the guest who can be pressed is underlined and the guest who cannot is not, so the underline says
    // which name opens a gallery.
    await page.mouse.move(0, 0);
    await expect(linked).toHaveCSS('text-decoration-line', 'underline');
    await expect(shown.creditOutside(row, guests.outside)).toHaveCSS('text-decoration-line', 'none');
    // The underline is drawn, not only set: it crosses the gap between the name's two words, where the name beside
    // it, in the same line, shows nothing.
    const outsideGap = await shown.drawnWordGap(row, shown.creditOutside(row, guests.outside));
    expect(outsideGap.equals(await shown.drawnWordGap(row, linked)), 'the underline is drawn under the name that can be pressed').toBe(false);
    await picture(`guest-at-rest-${size}.png`);
    const atRest = { top: await shown.drawnEdge(linked, 'top'), bottom: await shown.drawnEdge(linked, 'bottom') };
    // The pointer adds no line: the guest in the library stays underlined, the guest outside it never is.
    await linked.hover();
    await expect(linked).toHaveCSS('text-decoration-line', 'underline');
    await picture(`guest-under-the-pointer-${size}.png`);
    // Its tooltip is the artist's name alone.
    await expect(linked).toHaveAttribute('title', guests.linked);
    const underPointer = await shown.drawnName(linked);
    await shown.creditOutside(row, guests.outside).hover();
    await expect(linked).toHaveCSS('text-decoration-line', 'underline');
    // The name is drawn the same with the pointer on it as with the pointer on the name beside it, in the same row.
    expect(underPointer.equals(await shown.drawnName(linked)), 'the pointer changes nothing in how the name is drawn').toBe(true);
    await expect(shown.creditOutside(row, guests.outside)).toHaveCSS('text-decoration-line', 'none');
    for (const guest of await shown.creditGuests(row).all()) await expect(guest).toHaveCSS('text-decoration-line', 'none');
    // A press draws no ring and no other outline on the name: with the mouse button held down on it, and after
    // the button is let go beside it, which presses nothing, so Album Details stays and the name keeps the focus
    // the press gave it.
    const noRing = async (when, before = atRest) => {
      // A button's outline is there at rest too, in no colour: a ring is that outline taking a colour.
      await expect(linked, `no outline ${when}`).toHaveCSS('outline-color', NO_COLOUR);
      await expect(linked, `no shadow ring ${when}`).toHaveCSS('box-shadow', 'none');
      expect(before.top.equals(await shown.drawnEdge(linked, 'top')), `nothing is drawn on the name's top edge ${when}`).toBe(true);
      expect(before.bottom.equals(await shown.drawnEdge(linked, 'bottom')), `nothing is drawn on the name's bottom edge ${when}`).toBe(true);
    };
    // The pointer lights its row, so the held press is compared with the name under the pointer, not at rest.
    await linked.hover();
    const underThePointer = { top: await shown.drawnEdge(linked, 'top'), bottom: await shown.drawnEdge(linked, 'bottom') };
    await page.mouse.down();
    await noRing('while the mouse button is down', underThePointer);
    await page.mouse.move(0, 0);
    await page.mouse.up();
    await expect(linked).toBeFocused();
    await noRing('after the mouse press');
    await expect(shown.table).toBeVisible();
    await picture(`guest-after-a-press-${size}.png`);
    // Nor does a finger on it. While it is there only the styles are read, so it lies too short for a long press.
    const liftFinger = await shown.touchHold(linked);
    try {
      await expect(linked, 'no outline while a finger is on it').toHaveCSS('outline-color', NO_COLOUR);
      await expect(linked, 'no shadow ring while a finger is on it').toHaveCSS('box-shadow', 'none');
    } finally {
      await liftFinger();
    }
    await noRing('after the finger is taken away');
    await expect(shown.table).toBeVisible();
    // The keyboard's ring is still drawn when Tab reaches the name: away with Shift+Tab and back with Tab.
    await page.mouse.move(0, 0);
    await linked.focus();
    await page.keyboard.press('Shift+Tab');
    await expect(linked).not.toBeFocused();
    await page.keyboard.press('Tab');
    await expect(linked).toBeFocused();
    await expect(linked).toHaveCSS('text-decoration-line', 'underline');
    // The whole focus ring is drawn: its top and bottom edges too, which the one-line credit would clip outside it.
    expect(atRest.top.equals(await shown.drawnEdge(linked, 'top')), 'the ring\'s top edge is drawn').toBe(false);
    expect(atRest.bottom.equals(await shown.drawnEdge(linked, 'bottom')), 'the ring\'s bottom edge is drawn').toBe(false);
    await picture(`guest-with-keyboard-focus-${size}.png`);
    // The guest's name opens that artist's gallery in place of Album Details.
    await linked.click();
    await expect.poll(() => new URL(page.url()).searchParams.get('artist'), { timeout: 30000 }).toBe(guests.linked);
    await expect(shown.table).toBeHidden();
    await galleryActions.waitForContextName(guests.linked);
  });
});

test('FTC-MBID-024 abbreviated album titles are spelled out with their second part, and songs keep their own closing words', { tag: '@area:album-details' }, async ({
  galleryActions, page, stepLogger, trackModalActions,
}) => {
  test.setTimeout(600000);
  const shown = new ShownAlbums(page);
  await atBothSizes({ page, stepLogger }, async () => {
    // Both cards show the corrected titles; neither tag is left on a card.
    await expect(async () => {
      await openBand({ galleryActions }, titles.albums[0].shown);
    }).toPass(SHOWN_WITHIN);
    for (const album of titles.albums) {
      await expect(shown.card(album.shown)).toHaveCount(1);
      await expect(shown.card(album.shown)).toBeVisible();
      await expect(shown.card(album.tag)).toHaveCount(0);
    }
    for (const album of titles.albums) {
      await openAlbumShowing({ galleryActions, trackModalActions }, album.shown, async () => {
        await expect(shown.detailsTitle).toContainText(album.shown, { timeout: 5000 });
      });
      await expect(shown.detailsTitle).toBeVisible();
      await expect(shown.detailsTitle).not.toContainText(album.tag);
      // The shorter title is not the longer one cut short, and the longer keeps the part after the colon.
      if (!album.shown.includes(':')) await expect(shown.detailsTitle).not.toContainText(':');
      // Songs whose tags end with words the release lacks keep them.
      await expect(shown.rowTitles()).toHaveText(songs.map((song, index) => titled(titles.songs[index + 1]?.tag || song)));
      for (const number of Object.keys(titles.songs)) await expect(shown.rowTitles().nth(Number(number) - 1)).toBeVisible();
    }
  });
});

test('FTC-MBID-025 cards name the edition where the library holds two editions of an album', { tag: '@area:gallery-search' }, async ({
  galleryActions, page, stepLogger,
}) => {
  test.setTimeout(480000);
  const shown = new ShownAlbums(page);
  const line = (album) => (album.edition ? `${album.title} (${album.edition})` : album.title);
  await atBothSizes({ page, stepLogger }, async (size) => {
    await expect(async () => {
      await openBand({ galleryActions }, line(editions[0]));
    }).toPass(SHOWN_WITHIN);
    const placed = { after: [], below: [], third: [] };
    for (const album of editions) {
      const card = shown.card(line(album));
      await expect(card, `one card reads "${line(album)}"`).toHaveCount(1);
      await card.scrollIntoViewIfNeeded();
      if (!album.edition) {
        // The album without an edition in its tags shows its title alone, beside its other edition.
        await expect(shown.cardEdition(card)).toHaveCount(0);
        continue;
      }
      const [name, edition] = [shown.cardTitleName(card), shown.cardEdition(card)];
      await expect(name).toHaveText(album.title);
      await expect(edition).toHaveText(`(${album.edition})`);
      await expect(edition).toBeVisible();
      const [nameBox, editionBox, cardBox] = await Promise.all([name.boundingBox(), edition.boundingBox(), card.boundingBox()]);
      expect(editionBox.x).toBeGreaterThanOrEqual(cardBox.x - 0.5);
      if (size === 'phone') expect(editionBox.x + editionBox.width).toBeLessThanOrEqual(PHONE.width);
      if (await card.getAttribute('data-gallery-display') === 'list') {
        // A list row is one line: the title shortens first and the edition follows it.
        expect(Math.abs(editionBox.y - nameBox.y), `${line(album)}: one line`).toBeLessThan(2);
        expect(editionBox.x, `${line(album)}: the edition starts after its title`).toBeGreaterThanOrEqual(nameBox.x + nameBox.width);
        continue;
      }
      // A card: the title keeps its two lines whatever its edition. The edition is one piece, whole and inside
      // the title: after the title where the title's last line has room for it, else at the start of the next
      // line, which under a two-line title is a third line.
      const { title, nameLines, nameLineCount, nameLastLine, editionLines, editionWidth, spaceWidth } = await shown.cardEditionPlacement(card);
      expect(nameLines, `${line(album)}: the title shows as many of its lines as two hold`).toHaveLength(Math.min(2, nameLineCount));
      if (editionWidth > title.right - title.left) continue; // wider than a line
      expect(editionLines, `${line(album)}: the edition is not split over lines`).toHaveLength(1);
      expect(editionLines[0].bottom, `${line(album)}: the edition is not cut off under the title`).toBeLessThanOrEqual(title.bottom + 1);
      const room = title.right - (nameLastLine.right + spaceWidth + editionWidth);
      if (nameLineCount > 2 || (nameLines.length === 2 && room < -3)) {
        expect(editionLines[0].top, `${line(album)}: the edition is on a third line`).toBeGreaterThanOrEqual(nameLastLine.bottom - 2);
        expect(Math.abs(editionLines[0].left - title.left), `${line(album)}: the edition starts its line`).toBeLessThan(1.5);
        placed.third.push(line(album));
        continue;
      }
      if (Math.abs(room) < 3) continue; // too close to call from measured text widths
      if (room > 0) {
        expect(Math.abs(editionLines[0].top - nameLastLine.top), `${line(album)}: there is room, so the edition follows its title`).toBeLessThan(3);
        expect(editionLines[0].left).toBeGreaterThanOrEqual(nameLastLine.right - 0.5);
        placed.after.push(line(album));
      } else {
        expect(editionLines[0].top, `${line(album)}: no room, so the edition is on the next line`).toBeGreaterThan(nameLastLine.top + 3);
        expect(Math.abs(editionLines[0].left - title.left), `${line(album)}: the edition starts its line`).toBeLessThan(1.5);
        placed.below.push(line(album));
      }
    }
    if (size === 'desktop') {
      expect(placed.after, 'a card whose edition follows its title was checked').not.toHaveLength(0);
      expect(placed.below, 'a card whose edition stands on its own line was checked').not.toHaveLength(0);
      expect(placed.third, 'a card whose edition stands on a third line under a two-line title was checked').not.toHaveLength(0);
    }
  });
});

test('FTC-MBID-086 the next album opens at the top after one was scrolled down, on desktop and on a phone', { tag: '@area:album-details' }, async ({
  galleryActions, page, stepLogger, trackModalActions,
}) => {
  test.setTimeout(480000);
  const shown = new ShownAlbums(page);
  const [first, second] = loneEditions.map((album) => album.title);
  const atTop = async (name) => {
    await expect(shown.rows.first(), `${name}: its first song is in sight`).toBeInViewport();
    expect(await shown.albumScrolled(), `${name}: no part of it is scrolled`).toEqual([]);
  };
  // By the wheel, over the songs, as far as they go.
  const scrollDown = async (name) => {
    await shown.rows.first().hover();
    await page.mouse.wheel(0, 4000);
    await expect(shown.rows.last(), `${name}: scrolled to its last song`).toBeInViewport();
    await expect(shown.rows.first(), `${name}: its first song is out of sight`).not.toBeInViewport();
    expect(await shown.albumScrolled(), `${name}: a part of it is scrolled`).not.toEqual([]);
  };
  const openNext = async (album) => {
    await galleryActions.waitForAlbumVisible(album, { timeout: 60000 });
    await galleryActions.clickAlbumDetailsByAlbumName(album);
    await trackModalActions.waitForLoadedSummary();
    await expect(shown.rows).toHaveCount(songs.length);
  };
  const desktop = page.viewportSize();
  // The desktop window is kept low, so eighteen songs do not fit it. A phone goes back by its own back step.
  const sizes = [['desktop', { width: 1280, height: 620 }, () => trackModalActions.close()],
    ['a phone, 390 px wide', PHONE, () => page.goBack()]];
  try {
    for (const [size, viewport, close] of sizes) {
      await stepLogger.step(`On ${size}: one album scrolled down and closed, the next one and the same one again open at the top`, async () => {
        await page.setViewportSize(viewport);
        await openAlbumShowing({ galleryActions, trackModalActions }, first, async () => {
          await expect(shown.rows).toHaveCount(songs.length);
        });
        await atTop(`${first}, ${size}`);
        await scrollDown(`${first}, ${size}`);
        if (viewport === PHONE) {
          // Scrolled, the phone's header holds the album's small cover: the line under the title ends level with it.
          await expect(shown.headerCover).toBeVisible();
          const { coverEnd, lineEnd } = await shown.headerCoverAndLine();
          expect(lineEnd, 'the line under the title ends level with the small cover').toBe(coverEnd);
        }
        await close();
        await openNext(second);
        await atTop(`${second} after ${first}, ${size}`);
        await scrollDown(`${second}, ${size}`);
        await close();
        await openNext(second);
        await atTop(`${second} opened again, ${size}`);
        await close();
      });
    }
  } finally {
    await page.setViewportSize(desktop);
  }
});

test('FTC-MBID-085 a long hold on a cut edition tab shows its whole name on a phone, and a tap still switches tabs', { tag: '@area:album-details' }, async ({
  galleryActions, page, stepLogger, trackModalActions,
}) => {
  test.setTimeout(480000);
  const shown = new ShownAlbums(page);
  const [short, long] = loneEditions;
  const named = new RegExp(`^\\s*${long.edition} - \\d{4}\\s*$`, 'i');
  // An album with one edition is carded by its title alone and has that edition's one tab.
  const openLone = (album) => openAlbumShowing({ galleryActions, trackModalActions }, album.title, async () => {
    await expect(shown.editionTabs).toHaveCount(1, { timeout: 5000 });
  });
  const desktop = page.viewportSize();

  await stepLogger.step('On desktop the long name fits its row: no label, and never the browser\'s tooltip', async () => {
    await openLone(long);
    await expect(shown.editionTabs).toHaveText(named);
    expect(await shown.cutsItsText(shown.editionTabs), 'the name is shown whole').toBe(false);
    await shown.editionTabs.hover();
    await expect(shown.nameLabel).toBeHidden();
    await expect(shown.editionTabs).not.toHaveAttribute('title');
  });

  await page.setViewportSize(PHONE);
  try {
    await stepLogger.step('On a phone a short tap on the cut tab shows nothing', async () => {
      await openLone(long);
      await expect(shown.editionTabs).toHaveText(named);
      expect(await shown.cutsItsText(shown.editionTabs), 'the name is cut at 390 px').toBe(true);
      await tapFinger(page, shown.editionTabs);
      await page.waitForTimeout(900);
      await expect(shown.nameLabel).toBeHidden();
      await expect(shown.editionTabs).toHaveAttribute('aria-selected', 'true');
    });

    await stepLogger.step('A long hold on the cut tab shows its whole name inside the screen', async () => {
      const name = (await shown.editionTabs.textContent()).trim();
      await holdFinger(page, shown.editionTabs, 900, async () => {
        await expect(shown.nameLabel, 'the name shows while the finger is still down').toBeVisible();
      });
      // It stays after the finger lifts, whole and unclipped, and the hold changed no tab.
      await expect(shown.nameLabel).toBeVisible();
      await expect(shown.nameLabel).toHaveText(name);
      // A mouse that rests on the page and passes over the songs does not take it away.
      const songs = await shown.table.boundingBox();
      await page.mouse.move(songs.x + 40, songs.y + 30);
      await page.mouse.move(songs.x + 140, songs.y + 110, { steps: 5 });
      await expect(shown.nameLabel).toBeVisible();
      await expect(shown.nameLabel).toHaveText(name);
      const box = await shown.nameLabel.boundingBox();
      expect(box.x, 'the label starts inside the screen').toBeGreaterThanOrEqual(0);
      expect(box.x + box.width, 'the label ends inside the screen').toBeLessThanOrEqual(PHONE.width);
      expect(box.y + box.height, 'the label is not under the screen\'s end').toBeLessThanOrEqual(PHONE.height);
      expect(await shown.cutsItsText(shown.nameLabel), 'none of the name is cut in the label').toBe(false);
      await expect(shown.editionTabs).not.toHaveAttribute('title');
      await expect(shown.editionTabs).toHaveCount(1);
      await expect(shown.editionTabs).toHaveAttribute('aria-selected', 'true');
      // The next touch takes the label away.
      await tapFinger(page, shown.pageTitle);
      await expect(shown.nameLabel).toBeHidden();
    });

    await stepLogger.step('A long hold on a tab whose name fits shows nothing', async () => {
      await openLone(short);
      await expect(shown.editionTabs).toHaveText(new RegExp(`^\\s*${short.edition} - \\d{4}\\s*$`));
      expect(await shown.cutsItsText(shown.editionTabs)).toBe(false);
      await holdFinger(page, shown.editionTabs, 900, async () => {
        await expect(shown.nameLabel).toBeHidden();
      });
      await expect(shown.nameLabel).toBeHidden();
    });

    await stepLogger.step('A tap still switches between two editions', async () => {
      const [first] = editions;
      await openAlbumShowing({ galleryActions, trackModalActions }, `${first.title} (${first.edition})`, async () => {
        await expect(shown.editionTabs).toHaveCount(2, { timeout: 5000 });
      });
      await expect(shown.otherEditionTab).toHaveCount(1);
      const name = (await shown.otherEditionTab.textContent()).trim();
      await tapFinger(page, shown.otherEditionTab);
      await expect(shown.selectedEditionTab).toHaveText(name);
      await expect(shown.nameLabel).toBeHidden();
    });
  } finally {
    await page.setViewportSize(desktop);
  }
});
