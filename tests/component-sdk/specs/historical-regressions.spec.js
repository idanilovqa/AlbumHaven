// Recorded historical UI regressions (P9-COMPSDK-004), each from its fix commit in regressions.json. Each test asserts the visible outcome the
// fix restored. `npm run test:component:sdk:replay` re-introduces each regression from
// tests/component-sdk/regressions and shows its test fails on the regression and passes on the fix.
const { test, expect, expectStableDuring, expectUnobscured, rect } = require('../index.js');

// Whether the element is what a click at its centre would hit: laid out, unclipped and on top.
const paintedAtCentre = (locator) => locator.evaluate((element) => {
  const box = element.getBoundingClientRect();
  return box.width > 0 && element.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
});
const contains = (outer, inner) => inner.left >= outer.left - 0.5 && inner.right <= outer.right + 0.5
  && inner.top >= outer.top - 0.5 && inner.bottom <= outer.bottom + 0.5;
// The alert grows to its text with a transition, so containment is read once it settles.
const expectInside = (outer, inner, message) => expect.poll(async () => contains(await rect(outer), await rect(inner)), { message }).toBe(true);

test('HR-01 a dismissible SmallAlert shows its close X inside the alert while expanded', async ({ mount, page }) => {
  const host = await mount('SmallAlert');
  await host.evaluate((root) => {
    root.innerHTML = window.buildSmallAlertHtml({ message: 'Cover Look Up was interrupted.', severity: 'warning', dismiss: { ariaLabel: 'Dismiss notice' } });
  });
  const alert = page.getByRole('status', { name: 'Cover Look Up was interrupted.' });
  const close = page.getByRole('button', { name: 'Dismiss notice' });
  expect(await paintedAtCentre(close), 'close X while the alert is collapsed').toBe(false);

  await page.keyboard.press('Tab');
  await expect(alert).toBeFocused();
  await expectInside(alert, close, 'close X inside the expanded alert');
  expect(await paintedAtCentre(close), 'close X painted while the alert is expanded').toBe(true);
  await expectUnobscured(close);

  await page.keyboard.press('Tab');
  await expect(close).toBeFocused();
  await expectInside(alert, close, 'focused close X inside the alert');
});

test('HR-02 a navigation tree waiting for search results leaves its rail nothing to scroll', async ({ mount, backend, page }) => {
  // The tree's asset partial also loads the account's selection accent; none is saved.
  backend.on('GET', '/api/account/appearance/selection-accent', { json: {} });
  const host = await mount('NavigationTree', { template: 'partials/navigation-tree-assets.html', context: {} });
  await host.evaluate((root) => {
    const items = Array.from({ length: 80 }, (_, index) => ({ label: `Artist ${index + 1}`, key: `artist:${index + 1}`, count: index + 1 }));
    root.insertAdjacentHTML('beforeend', `<nav class="sdk-rail" aria-label="Artists" style="height: 240px; overflow-y: auto"><div class="artist-list navigation-tree">${window.NavigationTree.renderItems(items)}</div></nav>`);
  });
  const rail = page.getByRole('navigation', { name: 'Artists' });
  await rail.evaluate((element) => { element.scrollTop = 600; });
  await expect(page.getByRole('link', { name: /^Artist 1\b/ })).not.toBeInViewport();

  await rail.evaluate((element) => window.NavigationTree.setPending(element.querySelector('.navigation-tree'), true));
  const scroll = await rail.evaluate((element) => ({ top: element.scrollTop, overflow: element.scrollHeight - element.clientHeight }));
  expect(scroll, 'the pending rail has no stale scroll height or position').toEqual({ top: 0, overflow: 0 });
  await expect(page.getByRole('link', { name: /^Artist 40\b/ })).toBeHidden();

  await rail.evaluate((element) => window.NavigationTree.setPending(element.querySelector('.navigation-tree'), false));
  await expect(page.getByRole('link', { name: /^Artist 1\b/ })).toBeInViewport();
});

test('HR-03 a long track credit pans to show its end', async ({ mount, page }) => {
  const host = await mount('AlbumTrackTable');
  await host.evaluate((root) => {
    root.innerHTML = window.buildAlbumTrackTableHtml({ groups: [{ tracks: [
      { title: 'Track with guests', secondaryArtist: 'Featured guest artist and orchestra with a very long complete credit '.repeat(5).trim(), duration: '3:42' },
    ] }] });
    window.syncAlbumTrackCreditMotion(root);
  });
  const credit = page.locator('.album-track-table__secondary');
  await expect(credit).toHaveClass(/is-credit-overflowing/);
  // Seek the pan to its end hold: the credit's last word lines up with the column's right edge.
  const boxes = await credit.evaluate(async (node) => {
    const [animation] = node.firstElementChild.getAnimations();
    if (!animation) return null;
    animation.pause();
    animation.currentTime = animation.effect.getComputedTiming().duration * 0.9;
    await new Promise(requestAnimationFrame);
    return { outer: node.getBoundingClientRect().toJSON(), inner: node.firstElementChild.getBoundingClientRect().toJSON() };
  });
  expect(boxes, 'the credit has a running pan').not.toBeNull();
  expect(boxes.inner.left).toBeLessThan(boxes.outer.left);
  expect(Math.abs(boxes.inner.right - boxes.outer.right)).toBeLessThanOrEqual(1);
});

test('HR-04 focusing a bare close button never fades its outline in from the text colour', async ({ mount, page }) => {
  const host = await mount('ActionButton');
  await host.evaluate((root) => {
    root.innerHTML = window.ButtonComponent.renderActionButton({ icon: 'close', presentation: 'bare', ariaLabel: 'Close notice' });
  });
  const close = page.getByRole('button', { name: 'Close notice' });
  const outlineColor = () => close.evaluate((element) => getComputedStyle(element).outlineColor);
  // The unfocused colour is where a focus transition starts: transparent, never the icon's text colour.
  expect(await outlineColor(), 'unfocused outline colour').toMatch(/rgba\(\d+, \d+, \d+, 0\)|transparent/);

  await page.keyboard.press('Tab');
  await expect(close).toBeFocused();
  const transitions = await close.evaluate((element) => element.getAnimations()
    .filter((animation) => animation.transitionProperty === 'outline-color')
    .map((animation) => animation.effect.getKeyframes()[0].outlineColor));
  for (const from of transitions) expect(from, 'outline-color transition start').toMatch(/rgba\(\d+, \d+, \d+, 0\)|transparent/);
});

test('HR-05 credits that arrive after the rows render move no row', async ({ mount, page }) => {
  const host = await mount('AlbumTrackTable');
  await host.evaluate((root) => {
    root.innerHTML = window.buildAlbumTrackTableHtml({ groups: [{ tracks: [
      { path: 'one.flac', title: 'Credit One', duration: '3:42' },
      { path: 'two.flac', title: 'Credit Two', duration: '2:10' },
      { path: 'three.flac', title: 'Plain Three', duration: '2:10' },
    ] }] });
  });
  const rows = page.locator('[data-track-row-path]');
  const arrive = () => host.evaluate((root) => window.applyAlbumTrackRows(root, [
    { path: 'one.flac', title: 'Credit One', secondary_artist: 'feat. The Long Credit Orchestra' },
    { path: 'two.flac', title: 'Credit Two', secondary_artist: 'feat. Kim' },
    { path: 'three.flac', title: 'Plain Three', secondary_artist: null },
  ]));
  await expectStableDuring(rows.last(), arrive);
  await expect(rows.nth(0).locator('.album-track-table__secondary')).toHaveText('feat. The Long Credit Orchestra');
  await expect(rows.nth(2).locator('.album-track-table__secondary')).toHaveCount(0);
});
