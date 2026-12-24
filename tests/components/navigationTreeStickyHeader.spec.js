const { test, expect } = require('./sdk');

// Owner (11-08): the navigation-tree header stays visible when the user scrolls down the tree. The #159 merge kept
// the follow-on's side panel (owner 2026-12-06, 43c09cd6c): the header sits above the view rail and the tree list,
// and only the tree list scrolls. The rail is the app's own.
test('the navigation-tree header stays at the top of the side panel while the tree scrolls', async ({ mount }) => {
  const { page } = await mount('NavigationTree', {
    fixture: 'NavigationTree/rail', viewport: { width: 1280, height: 700 }, backend: b => b.get('/api/account/appearance/selection-accent').json({}),
  });
  await page.locator('#sidebar-list').evaluate((list) => {
    list.innerHTML = NavigationTree.renderItems(Array.from({ length: 120 }, (_, index) => ({ key: `artist-${index + 1}`, label: `Artist ${index + 1}` })));
  });
  const read = () => page.evaluate(() => {
    const rail = document.getElementById('shell-navigation-rail');
    const header = rail.querySelector('.shell-navigation-rail-header');
    const heading = header.querySelector('h2').getBoundingClientRect();
    const firstItem = rail.querySelector('#sidebar-list > :first-child').getBoundingClientRect();
    const headerBox = header.getBoundingClientRect();
    // The element painted at the heading's center must be the heading itself, never a tree row under it.
    const painted = document.elementFromPoint(heading.left + 4, heading.top + heading.height / 2);
    return {
      railTop: rail.getBoundingClientRect().top, headingTop: heading.top, headerBottom: headerBox.bottom,
      firstItemTop: firstItem.top, headingPainted: Boolean(painted?.closest('.shell-navigation-rail-header')),
      background: getComputedStyle(header).backgroundColor,
      listScrollTop: rail.querySelector('#sidebar-list').scrollTop,
    };
  });
  const before = await read();
  await page.locator('#sidebar-list').evaluate((list) => { list.scrollTop = 900; });
  const after = await read();
  // The tree list itself scrolled; the side panel did not move.
  expect(after.listScrollTop).toBeGreaterThan(0);
  expect(after.railTop).toBeCloseTo(before.railTop, 0);
  expect(after.headingTop).toBeCloseTo(before.headingTop, 0);
  expect(after.headingPainted).toBe(true);
  expect(after.firstItemTop).toBeLessThan(after.headerBottom);
  expect(after.background).not.toBe('rgba(0, 0, 0, 0)');
});
