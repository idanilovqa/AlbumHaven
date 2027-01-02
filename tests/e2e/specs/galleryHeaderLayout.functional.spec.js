// FTC-GALLERY-HDR-001/002: an artist and a series Gallery header share one layout, through the real UI.
// - The name stays on one line; a name too long for it is cut with an ellipsis, never wrapped.
// - The sub-line (the album count) sits right under the name, at the name's left edge. On a phone both lines stand
//   exactly where Album Details has its title and sub-line.
// - With a name too long for the line beside the actions, the actions move down beside the sub-line, top-aligned
//   with it; otherwise they stay on the name line.
// - A series header has no Artist Family button; an artist header keeps it.
import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { PageHeaders } from '../poms/pageHeaders.js';
import {
  expectSeriesTreeAnswers, localArtistNamesByLength, removeSeriesTreeSeries, seedSeriesTreeSeries,
} from '../helpers/seriesTreeFixture.js';

const tag = { tag: '@area:series' };
// The shape of a long list name, longer than any header line on a desktop.
const LONG_SERIES = 'Series 002 One Thousand And One Albums You Must Hear Before You Die Revised And Expanded With Every Bonus Disc';

async function openHeader(page, mobile, url, { kind, name }) {
  await page.goto(url);
  await expect(mobile.galleryCards.first()).toBeVisible({ timeout: 60000 });
  await expect(mobile.galleryContextName).toHaveText(name, { timeout: 60000 });
  await expect(mobile.galleryBar).toHaveAttribute('data-gallery-context-kind', kind);
  // The fit runs once the bar is drawn; read it once it holds still.
  let previous = '';
  await expect.poll(async () => {
    const current = JSON.stringify(await mobile.readGalleryHeaderLayout());
    const steady = current === previous;
    previous = current;
    return steady;
  }, { timeout: 10000, intervals: [250] }).toBe(true);
  return mobile.readGalleryHeaderLayout();
}

function expectSharedHeader(layout, { series, cut, phone }) {
  const label = `${layout.kind} "${layout.name}"`;
  expect(layout.nameLines, `${label}: the name is one line`).toBe(1);
  if (cut !== undefined) expect(layout.controlsBelow, `${label}: actions ${cut ? 'below' : 'on the name line'}`).toBe(cut);
  expect(layout.subLine, `${label}: the sub-line names the album count`).toMatch(/\b\d+ albums?\b/u);
  expect(layout.subLineBox, `${label}: the sub-line is drawn`).not.toBeNull();
  if (!phone) { // A phone's lines are compared with Album Details' (expectAlbumDetailsPlace).
    const gap = layout.subLineBox.top - layout.nameBox.bottom;
    expect(gap, `${label}: the sub-line sits right under the name`).toBeGreaterThanOrEqual(-6);
    expect(gap, `${label}: the sub-line sits right under the name`).toBeLessThanOrEqual(6);
  }
  expect(Math.abs(layout.subLineBox.left - layout.nameBox.left), `${label}: the sub-line starts under the name`).toBeLessThanOrEqual(2);
  if (layout.controlsBelow) {
    expect(layout.actionsBox.top, `${label}: the actions sit below the name`).toBeGreaterThanOrEqual(layout.nameBox.bottom - 2);
    expect(Math.abs(layout.actionsBox.top - layout.subLineBox.top), `${label}: the actions are top-aligned with the sub-line`)
      .toBeLessThanOrEqual(6);
    expect(layout.actionsBox.left, `${label}: the actions sit beside the sub-line`).toBeGreaterThanOrEqual(layout.subLineBox.left + 40);
  } else {
    expect(layout.nameCut, `${label}: a name beside the actions is never cut`).toBe(false);
    expect(layout.actionsBox.top, `${label}: the actions sit on the name line`).toBeLessThan(layout.nameBox.bottom);
  }
  expect(layout.familyDrawn, `${label}: Artist Family ${series ? 'is absent' : 'is there'}`).toBe(!series);
}

async function runHeaderCases({ page, stepLogger }, phone) {
  test.setTimeout(300000);
  const mobile = new MobileLayoutPage(page);
  const headers = new PageHeaders(page);
  let albumDetailsPlace = null;
  const expectAlbumDetailsPlace = async (name) => {
    if (phone) expect(await headers.readTextPlace(), `${name}: title and sub-line where Album Details has them`).toEqual(albumDetailsPlace);
  };
  const seeded = await seedSeriesTreeSeries({ albums: 10, series: 2, lists: 0, longSeriesName: LONG_SERIES });
  try {
    const names = (await localArtistNamesByLength()).filter((name) => /\p{L}{3}/u.test(name));
    const [shortArtist, longArtist] = [names[0], names.at(-1)];
    await stepLogger.step('Let the Series projection answer', async () => {
      await page.goto('/albums');
      await expectSeriesTreeAnswers(page, expect);
    });
    if (phone) await stepLogger.step('Album Details: where the title and the sub-line stand', async () => {
      await openHeader(page, mobile, `/albums?artist=${encodeURIComponent(shortArtist)}`,
        { kind: /^(single-)?artist$/u, name: shortArtist });
      await mobile.openFirstAlbumBody();
      await expect(mobile.pageTitle).toBeVisible();
      await expect(mobile.pageSummary).not.toBeEmpty();
      albumDetailsPlace = await headers.readTextPlace();
      expect(albumDetailsPlace.subLine, 'Album Details has a sub-line').not.toBeNull();
    });
    await stepLogger.step(`A short artist name (${shortArtist}): one line, actions beside it, Artist Family there`, async () => {
      const layout = await openHeader(page, mobile, `/albums?artist=${encodeURIComponent(shortArtist)}`,
        { kind: /^(single-)?artist$/u, name: shortArtist });
      expectSharedHeader(layout, { series: false, cut: false, phone });
      await expectAlbumDetailsPlace(shortArtist);
    });
    await stepLogger.step(`A long artist name (${longArtist}): one line; on a phone the actions move beside the sub-line`, async () => {
      const layout = await openHeader(page, mobile, `/albums?artist=${encodeURIComponent(longArtist)}`,
        { kind: /^(single-)?artist$/u, name: longArtist });
      expectSharedHeader(layout, { series: false, cut: phone ? true : undefined, phone });
      await expectAlbumDetailsPlace(longArtist);
    });
    await stepLogger.step('A short series name: one line, the count under it, no Artist Family', async () => {
      const layout = await openHeader(page, mobile, `/albums?series=${seeded.largestSeries.mbid}`,
        { kind: 'series', name: seeded.largestSeries.name });
      // The edit icon stands on the title line and must not make it taller.
      await expect(headers.seriesKindEdit).toBeVisible();
      expectSharedHeader(layout, { series: true, cut: phone ? undefined : false, phone });
      await expectAlbumDetailsPlace(seeded.largestSeries.name);
    });
    await stepLogger.step('A long series name: cut on one line, the count under it, the actions beside it, no Artist Family', async () => {
      const layout = await openHeader(page, mobile, `/albums?series=${seeded.longSeries.mbid}`,
        { kind: 'series', name: seeded.longSeries.name });
      expect(layout.nameCut, 'the long series name is cut with an ellipsis').toBe(true);
      expectSharedHeader(layout, { series: true, cut: true, phone });
      await expectAlbumDetailsPlace(seeded.longSeries.name);
    });
  } finally {
    await removeSeriesTreeSeries();
  }
}

test.describe('FTC-GALLERY-HDR-001 desktop Gallery header', () => {
  test.use({ viewport: { width: 1440, height: 960 } });

  test('FTC-GALLERY-HDR-001 on a desktop artist and series headers keep one name line, the count under it and no Family button on a series', tag,
    ({ page, stepLogger }) => runHeaderCases({ page, stepLogger }, false));
});

test.describe('FTC-GALLERY-HDR-002 phone Gallery header', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-GALLERY-HDR-002 on a phone artist and series headers keep one name line, move the actions beside the count when long and show no Family button on a series', tag,
    ({ page, stepLogger }) => runHeaderCases({ page, stepLogger }, true));
});
