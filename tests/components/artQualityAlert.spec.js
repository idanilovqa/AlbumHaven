const { test, expect } = require('./sdk');

// Album Details as the app draws it, for an album whose art is poor.
async function mountAlbumPage(mount, { mobile = false, setting = 'enabled', album = { poor_art_quality: true } } = {}) {
  const { page } = await mount('AlbumArtbox', {
    fixture: 'AlbumArtbox/album-details', modules: ['js/runtime/bootstrap-event-handlers.js'],
    viewport: mobile ? 'phone' : 'desktop', browserContext: { reducedMotion: 'no-preference' },
  });
  await page.evaluate(({ mobile, setting, album }) => {
    document.documentElement.setAttribute('data-album-art-quality-alert', setting);
    const release = {
      key: 'sandy alex g::rocket', name: 'Rocket', album_artist: 'Sandy Alex G', cover_preview_url: '/__component-sdk/art/teal',
      selected_covers_loaded: true, tracks: [{ path: 'one.flac', title: 'One', duration: '3:00' }], ...album,
    };
    state.modalReleases = [release];
    state.modalReleaseIndex = 0;
    const modal = document.getElementById('track-modal');
    modal.classList.toggle('is-mobile-page', mobile);
    modal.hidden = false;
    renderTrackModalRelease(release);
  }, { mobile, setting, album });
  return page;
}

test('desktop poor-art warning sits on the art top-right and expands leftward to its text with no dead space', async ({ mount }) => {
  const page = await mountAlbumPage(mount);
  await expect(page.locator('.track-modal-header')).not.toContainText('Poor art quality');
  const alert = page.locator('.track-modal-cover-shell > .album-details-art-quality-alert');
  await expect(alert).toBeVisible();
  const art = await page.locator('.track-modal-cover-shell').boundingBox();
  const collapsed = await alert.boundingBox();
  expect(art.x + art.width - (collapsed.x + collapsed.width)).toBeCloseTo(8, 0);
  expect(collapsed.y - art.y).toBeCloseTo(8, 0);
  expect(collapsed.width).toBeLessThanOrEqual(31);

  await alert.hover();
  await expect.poll(async () => (await alert.boundingBox()).width).toBeGreaterThan(collapsed.width + 40);
  await page.waitForTimeout(250);
  const expanded = await alert.boundingBox();
  expect(expanded.x + expanded.width).toBeCloseTo(collapsed.x + collapsed.width, 0);
  expect(expanded.x).toBeLessThan(collapsed.x - 40);
  const text = await alert.locator('.small-alert__text').boundingBox();
  await expect(alert.locator('.small-alert__text')).toHaveText('Poor art quality');
  // No dead space: the pill ends right after its text padding.
  expect(expanded.x + expanded.width - (text.x + text.width)).toBeLessThanOrEqual(2);
});

test('the Album page setting hides the poor-art warning', async ({ mount }) => {
  const page = await mountAlbumPage(mount, { setting: 'disabled' });
  await expect(page.locator('.album-details-art-quality-alert')).toHaveCount(1);
  await expect(page.locator('.album-details-art-quality-alert')).toBeHidden();
  await expect(page.getByText('Poor art quality')).toBeHidden();
});

test('mobile poor-art warning sits on the page body top-right, not in the header', async ({ mount }) => {
  const page = await mountAlbumPage(mount, { mobile: true });
  const alert = page.locator('.track-modal-body > .album-details-art-quality-alert');
  await expect(alert).toBeVisible();
  await expect(page.locator('.track-modal-header .album-details-art-quality-alert')).toHaveCount(0);
  const body = await page.locator('.track-modal-body').boundingBox();
  const box = await alert.boundingBox();
  expect(body.x + body.width - (box.x + box.width)).toBeCloseTo(8, 0);
  expect(box.y - body.y).toBeCloseTo(8, 0);
});

test('an expanded SmallAlert shows its whole message, wrapping instead of cutting it (owner, 11-08)', async ({ mount }) => {
  const { page, root } = await mount('SmallAlert', { viewport: 'phone', browserContext: { reducedMotion: 'no-preference' } });
  await root.evaluate((element) => {
    element.innerHTML = '<div style="padding:16px"><div id="host" style="display:flex;align-items:center;gap:8px"><h4 style="margin:0">LOCAL</h4></div></div>';
    document.getElementById('host').insertAdjacentHTML('beforeend', buildSmallAlertHtml({
      severity: 'warning', focusable: true, className: 'cover-lookup-local-alert',
      message: 'Some of these covers could not be listed because a folder is busy; the list refreshes on its own.',
    }));
  });
  const alert = page.locator('.cover-lookup-local-alert');
  await alert.focus();
  // The text may wrap only once the pill has fully widened (260 ms after focus, owner 11-16): measure that end state.
  await expect.poll(() => alert.locator('.small-alert__text').evaluate((text) => getComputedStyle(text).whiteSpace))
    .toBe('normal');
  const fit = await alert.evaluate((node) => {
    const text = node.querySelector('.small-alert__text');
    const box = node.getBoundingClientRect();
    const textBox = text.getBoundingClientRect();
    return { clipped: node.scrollWidth > node.clientWidth + 1 || node.scrollHeight > node.clientHeight + 1 || textBox.right > box.right + 1,
      right: node.getBoundingClientRect().right, viewport: window.innerWidth };
  });
  expect(fit.clipped).toBe(false);
  expect(fit.right).toBeLessThanOrEqual(fit.viewport);
});

test('a SmallAlert expands only horizontally: its height never grows past its final size (owner, 11-16)', async ({ mount }) => {
  const { page, root } = await mount('SmallAlert', { viewport: 'desktop', browserContext: { reducedMotion: 'no-preference' } });
  await root.evaluate((element) => {
    element.innerHTML = '<div style="padding:16px"><div id="host" style="display:flex;flex-direction:column;align-items:flex-start;gap:16px"></div></div>';
    const host = document.getElementById('host');
    host.insertAdjacentHTML('beforeend', buildSmallAlertHtml({ severity: 'error', focusable: true, className: 'short-alert', message: 'Album does not contain any tracks' }));
    host.insertAdjacentHTML('beforeend', buildSmallAlertHtml({ severity: 'warning', focusable: true, className: 'long-alert',
      message: 'Some of these covers could not be listed because a folder is busy; the list refreshes on its own.' }));
  });
  for (const [selector, lines] of [['.short-alert', 1], ['.long-alert', 2]]) {
    const heights = await page.locator(selector).evaluate(async (node) => {
      const samples = [];
      node.focus();
      const started = performance.now();
      while (performance.now() - started < 400) {
        samples.push(node.getBoundingClientRect().height);
        await new Promise((resolve) => requestAnimationFrame(resolve));
      }
      return samples;
    });
    const final = heights.at(-1);
    expect(Math.max(...heights), `${selector} heights ${heights.join(',')}`).toBeLessThanOrEqual(final + 0.5);
    if (lines === 1) expect(final).toBeCloseTo(30, 0);
    else expect(final).toBeGreaterThan(30);
    const widths = await page.locator(selector).evaluate((node) => node.getBoundingClientRect().width);
    expect(widths).toBeGreaterThan(150);
  }
});

test('an album opened from Problematic Files shows the poor-art warning from its problem reasons (owner, 11-17)', async ({ mount }) => {
  const page = await mountAlbumPage(mount, { album: { problem_reasons: ['Missing year', 'Poor art quality'] } });
  await expect(page.locator('.track-modal-cover-shell > .album-details-art-quality-alert')).toBeVisible();
});
