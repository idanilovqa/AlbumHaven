import { test, expect } from '../fixtures/mobileFeedbackTest.js';
import { MobileTrackTablePinchPage } from '../poms/mobileTrackTablePinchPage.js';

// Owner 2026-12-07 (accepted on sandbox5): a phone pinch on an album's track table sizes the whole
// table continuously from today's size (1x) up to 1.6x; titles ellipsize, lengths stay whole, the
// row under the fingers stays under them, and the size is remembered for the account's phone profile.
const ALBUM = 'Sixteen Horizons';

async function openAlbum(phone) {
  await phone.browseArtist();
  await phone.search(ALBUM);
  await phone.openAlbumTitle(ALBUM);
  await expect(phone.trackRows).toHaveCount(16);
}

test('a phone pinch grows the track table continuously to 1.6x at the page width, keeping the touched row under the fingers', async ({ page, app }, testInfo) => {
  const phone = new MobileTrackTablePinchPage(page);
  await openAlbum(phone);
  await phone.scrollRegion('album', 300);
  await phone.waitForAlbumScrollToRest();
  const before = await phone.table();
  expect(before.scale).toBe(1);
  const anchorIndex = 6;
  const anchor = before.rows[anchorIndex];
  const center = await phone.rowCenter(anchorIndex);
  // A first try once left the table at 1x after the first finger step, with no trace of why.
  const pinchEvidence = await phone.observePagePinch(center);
  const gesture = await phone.beginPagePinch(center);
  const samples = [];
  try {
    for (const scale of [1.15, 1.3, 1.45, 2.4]) {
      await gesture.move(scale);
      await expect.poll(async () => (await phone.table()).scale).toBeGreaterThan(samples.at(-1)?.scale ?? 1);
      const sample = await phone.table();
      samples.push(sample);
      const row = sample.rows[anchorIndex];
      expect(row.title).toBe(anchor.title);
      // The row the fingers rest on is still the one under their midpoint.
      expect(row.box.top).toBeLessThanOrEqual(center.y + 1);
      expect(row.box.bottom).toBeGreaterThanOrEqual(center.y - 1);
    }
    await testInfo.attach('track-table-pinch-max', { body: await page.screenshot(), contentType: 'image/png' });
    await gesture.end();
  } catch (failure) {
    const evidence = await pinchEvidence.read();
    await testInfo.attach('track-table-pinch-failure.json', { body: JSON.stringify(evidence, null, 2), contentType: 'application/json' });
    failure.message += `\nPinch at ${JSON.stringify(center)} after steps ${JSON.stringify(samples.map(sample => sample.scale))}: ${JSON.stringify(evidence)}`;
    throw failure;
  } finally {
    try { await gesture.close(); } finally { await pinchEvidence.dispose(); }
  }
  // Continuous: each finger step gave a new, larger size, not a jump to a preset.
  const scales = samples.map(sample => sample.scale);
  expect(new Set(scales).size).toBe(scales.length);
  expect(scales[0]).toBeGreaterThan(1.05);
  expect(scales[0]).toBeLessThan(1.25);
  expect(scales.at(-1)).toBeCloseTo(1.6, 5);
  const grown = await phone.table();
  expect(grown.scale).toBeCloseTo(1.6, 5);
  expect(grown.rows[0].box.height).toBeGreaterThan(before.rows[0].box.height * 1.5);
  expect(grown.box.width).toBeCloseTo(before.box.width, 0);
  expect(grown.box.right).toBeLessThanOrEqual(grown.viewportWidth + 0.5);
  expect(grown.pageOverflow).toBeLessThanOrEqual(0);
  expect(grown.rows.some(row => row.titleEllipsized)).toBe(true);
  for (const row of grown.rows) {
    expect(row.durationWhole).toBe(true);
    expect(row.durationRight).toBeLessThanOrEqual(grown.viewportWidth + 0.5);
  }
  await expect(phone.pageOutlet).toHaveAttribute('data-mobile-page-kind', 'album');
});

test('pinching in returns to today\'s size and never smaller; a tap right after a pinch does not play', async ({ page, app }) => {
  const phone = new MobileTrackTablePinchPage(page);
  await openAlbum(phone);
  const base = await phone.table();
  await phone.pinchRow(1, 1.5);
  await expect.poll(async () => (await phone.table()).scale).toBeGreaterThan(1.4);
  // The lifted fingers' click is swallowed, and so is a tap straight after.
  await phone.tapRowTitle(1);
  await expect(phone.playerPlay).toHaveAttribute('aria-label', 'Play');
  await phone.pinchRow(1, 0.3);
  await expect.poll(async () => (await phone.table()).scale).toBe(1);
  const shrunk = await phone.table();
  expect(shrunk.rows[0].box.height).toBeCloseTo(base.rows[0].box.height, 0);
  await phone.pinchRow(1, 0.5);
  expect((await phone.table()).scale).toBe(1);
  // A deliberate tap later still plays.
  await page.waitForTimeout(600);
  await phone.playRow(0);
  await expect(phone.playerPlay).toHaveAttribute('aria-label', 'Pause');
});

test('the pinched size saves once for the phone, survives a reload and applies to another album page', async ({ page, app }) => {
  const phone = new MobileTrackTablePinchPage(page);
  await openAlbum(phone);
  // parity-check: allow-read-only-measurement-evaluate -- let earlier preference saves finish before observing this gesture's writes.
  await expect.poll(() => page.evaluate(() => window.AlbumHavenDevicePreferences.syncState)).toBe('saved');
  const writes = [];
  const observe = request => {
    if (new URL(request.url()).pathname === '/account/layout-preferences' && request.method() === 'PUT') {
      const body = request.postDataJSON();
      if (Object.hasOwn(body.changes || {}, 'trackTableScalePercent')) writes.push(body);
    }
  };
  page.on('request', observe);
  try {
    const gesture = await phone.beginPagePinch(await phone.rowCenter(2));
    try {
      await gesture.move(1.3);
      expect(writes).toHaveLength(0);
      const saved = page.waitForResponse(response => new URL(response.url()).pathname === '/account/layout-preferences'
        && response.request().method() === 'PUT' && Object.hasOwn(response.request().postDataJSON()?.changes || {}, 'trackTableScalePercent'));
      await gesture.end();
      expect((await saved).ok()).toBe(true);
    } finally { await gesture.close(); }
  } finally { page.off('request', observe); }
  expect(writes).toHaveLength(1);
  expect(writes[0].profile).toBe('mobile');
  const percent = writes[0].changes.trackTableScalePercent;
  expect(percent).toBeGreaterThan(115);
  expect(percent).toBeLessThanOrEqual(160);
  await page.reload();
  await expect(phone.trackRows.first()).toBeVisible();
  await expect.poll(async () => (await phone.table()).scale).toBeCloseTo(percent / 100, 5);
  await phone.backButton.click();
  // Another of the artist's albums (mobileLayoutFixture.py).
  await phone.search('Night Atlas');
  await phone.openAlbumTitle('Night Atlas');
  await expect(phone.pageTitle).toHaveText('Night Atlas');
  await expect(phone.trackRows.first()).toBeVisible();
  expect((await phone.table()).scale).toBeCloseTo(percent / 100, 5);
});

test('two fingers outside the track table leave its size alone', async ({ page, app }) => {
  const phone = new MobileTrackTablePinchPage(page);
  await openAlbum(phone);
  const box = await phone.pageOutlet.boundingBox();
  const firstRow = await phone.trackRows.first().boundingBox();
  // The album header above the table.
  const gesture = await phone.beginPagePinch({ x: box.x + box.width / 2, y: Math.max(box.y + 40, firstRow.y - 80) });
  try { await gesture.move(1.5); await gesture.end(); } finally { await gesture.close(); }
  expect((await phone.table()).scale).toBe(1);
});
