const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// FTC-GALLERY-NAV-052: replacing the rows of a deep tree removed the clicked row while it had focus. Its blur and
// focusout ran with the list part-emptied, and a layout read there let the browser clamp the tree's scroll to 0.
// Which read did it in the real page is not known; any read at that moment is enough, so these cases use one.
// Focus now leaves a row before anything is removed, and the rows are replaced in one step.
const repositoryRoot = path.resolve(__dirname, '../..');
const scripts = [
  'music_app/static/js/navigation-tree.js',
  'music_app/static/js/runtime/view-state-helpers.js',
  'music_app/static/js/runtime/browser-navigation-helpers.js',
  'music_app/static/js/runtime/render-markup-helpers.js',
];
const styles = [
  'music_app/static/css/navigation-tree.css',
  'music_app/static/css/app-chrome.css',
  'music_app/static/css/runtime/base-layout.css',
];

async function openDeepTree(page) {
  const template = fs.readFileSync(path.join(repositoryRoot, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');
  await page.setContent(`
    <button id="outside">Outside</button>
    <div id="artist-tree-expanded" style="height:828px">
      <div class="library-navigation-body navigation-tree-shell" style="height:828px;display:flex;flex-direction:column">
        <div class="artist-list navigation-tree" data-navigation-tree="artists" id="sidebar-list"></div>
      </div>
    </div>
    <script type="text/plain" id="navigation-tree-item-template"></script>`);
  for (const style of styles) await page.addStyleTag({ path: path.join(repositoryRoot, style) });
  await page.locator('#navigation-tree-item-template').evaluate((element, markup) => { element.textContent = markup; }, template);
  for (const script of scripts) await page.addScriptTag({ path: path.join(repositoryRoot, script) });
  await page.evaluate(() => {
    const list = document.getElementById('sidebar-list');
    const rows = Array.from({ length: 200 }, (_, index) => ({ artist: `Artist ${5015 + index}`, count: 1 }));
    window.deepTree = window.NavigationTree.windowedList(rows, 5015, 6344);
    window.treeWindow = (start, end) => ({
      virtualized: true, start, end,
      before: getSidebarVirtualSpacerHeight(start), after: getSidebarVirtualSpacerHeight(6344 - end),
    });
    window.redrawTree = (start, end, selected = 'Artist 5081') => renderSidebarListMarkup(
      list, { surface: { active: 'albums' }, selected_artist: selected }, window.deepTree,
      { allArtistsActiveOverride: false, virtualWindow: window.treeWindow(start, end) },
    );
    renderSidebarListMarkup(list, { surface: { active: 'albums' } }, window.deepTree,
      { allArtistsActiveOverride: false, virtualWindow: window.treeWindow(5035, 5195) });
    window.focusLossReads = [];
    document.addEventListener('focusout', () => {
      window.focusLossReads.push({ children: list.children.length, height: Math.round(list.getBoundingClientRect().height) });
    });
  });
}

async function scrollAndFocus(page, scrollTop, selector) {
  return page.evaluate(({ top, focusSelector }) => {
    const list = document.getElementById('sidebar-list');
    list.scrollTop = top;
    document.querySelector(focusSelector)?.focus({ preventScroll: true });
    return { scrollTop: list.scrollTop, children: list.children.length };
  }, { top: scrollTop, focusSelector: selector });
}

const readTree = page => page.evaluate(() => {
  const list = document.getElementById('sidebar-list');
  return {
    scrollTop: list.scrollTop,
    focused: document.activeElement === document.body ? 'body'
      : document.activeElement?.getAttribute('data-sidebar-artist')
        || (document.activeElement?.matches('[data-sidebar-all-artists="1"]') ? 'all-artists' : document.activeElement?.id),
    reads: window.focusLossReads,
  };
});

test.describe('FTC-GALLERY-NAV-052 a deep tree redraw keeps its place while its focused row is replaced', () => {
  test('the click\'s redraw keeps the place when a focus listener reads layout', async ({ page }) => {
    await openDeepTree(page);
    const before = await scrollAndFocus(page, 238525, '[data-sidebar-artist="Artist 5081"]');
    await page.evaluate(() => window.redrawTree(5001, 5161));
    const after = await readTree(page);
    expect(after.scrollTop).toBe(before.scrollTop);
    // Focus left while the list still held every row it had, so the read saw the whole tree.
    expect(after.reads).toEqual([{ children: before.children, height: expect.any(Number) }]);
    // renderSidebar puts focus back on the same artist (restoreSidebarFocus); the replacement itself leaves none.
    expect(after.focused).toBe('body');
  });

  test('the scroll listener\'s redraw keeps the place it was revealed at', async ({ page }) => {
    await openDeepTree(page);
    const before = await scrollAndFocus(page, 238511, '[data-sidebar-artist="Artist 5081"]');
    await page.evaluate(() => window.redrawTree(0, 160));
    expect((await readTree(page)).scrollTop).toBe(before.scrollTop);
  });

  test('a redraw leaves focus outside the tree, and on All artists, where it was', async ({ page }) => {
    await openDeepTree(page);
    await scrollAndFocus(page, 238525, '#outside');
    await page.evaluate(() => window.redrawTree(5001, 5161));
    expect(await readTree(page)).toMatchObject({ scrollTop: 238525, focused: 'outside', reads: [] });
    await scrollAndFocus(page, 238525, '[data-sidebar-all-artists="1"]');
    await page.evaluate(() => window.redrawTree(5001, 5161));
    expect(await readTree(page)).toMatchObject({ scrollTop: 238525, focused: 'all-artists' });
  });

  test('a focused artist the new rows do not hold leaves focus on no other row', async ({ page }) => {
    await openDeepTree(page);
    await scrollAndFocus(page, 238525, '[data-sidebar-artist="Artist 5194"]');
    await page.evaluate(() => window.redrawTree(5001, 5161, 'Artist 5081'));
    expect(await readTree(page)).toMatchObject({ scrollTop: 238525, focused: 'body' });
  });
});
