const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// FTC-SEARCH-NAV-031: a watcher change rebuilt the tree's rows between the press and the release of a click on an
// artist. The pressed row was gone at the release, so the browser's click carried no artist row and the click did
// nothing. A rebuild of the rows now waits while a row is pressed and is drawn once the press has ended, after
// its click. A render with no row pressed replaces the rows at once, as before.
const repositoryRoot = path.resolve(__dirname, '../..');
const scripts = [
  'music_app/static/js/navigation-tree.js',
  'music_app/static/js/runtime/view-state-helpers.js',
  'music_app/static/js/runtime/browser-navigation-helpers.js',
  'music_app/static/js/runtime/browser-scheduling-helpers.js',
  'music_app/static/js/runtime/render-markup-helpers.js',
];
const styles = [
  'music_app/static/css/navigation-tree.css',
  'music_app/static/css/app-chrome.css',
  'music_app/static/css/runtime/base-layout.css',
];
const SHOWN = ['Belle Stars', 'Ben Del Maestro', 'Watcher Owner'];
const ARRIVING = 'Watcher Spirit Composer';

// The tree as the side bar draws it: its rows come from the list's owner (here the page's own list), and the
// render names that owner's draw as its redraw, as renderSidebar does in the app.
async function openTree(page) {
  const template = fs.readFileSync(path.join(repositoryRoot, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');
  await page.setContent(`
    <button id="outside" style="display:block;height:40px">Outside</button>
    <div id="artist-tree-expanded" style="height:400px;width:280px">
      <div class="library-navigation-body navigation-tree-shell" style="height:400px;display:flex;flex-direction:column">
        <div class="artist-list navigation-tree" data-navigation-tree="artists" id="sidebar-list"></div>
      </div>
    </div>
    <script type="text/plain" id="navigation-tree-item-template"></script>`);
  for (const style of styles) await page.addStyleTag({ path: path.join(repositoryRoot, style) });
  await page.locator('#navigation-tree-item-template').evaluate((element, markup) => { element.textContent = markup; }, template);
  for (const script of scripts) await page.addScriptTag({ path: path.join(repositoryRoot, script) });
  await page.evaluate((shown) => {
    const list = document.getElementById('sidebar-list');
    window.treeArtists = shown.map(artist => ({ artist, count: 1 }));
    window.treeDraws = 0;
    window.drawTree = () => {
      window.treeDraws += 1;
      return renderSidebarListMarkup(list, { surface: { active: 'albums' } }, window.treeArtists,
        { allArtistsActiveOverride: true, redraw: window.drawTree });
    };
    window.drawTree();
    // What the page's delegated click handler reads: the artist row the click landed on, if any.
    window.rowClicks = [];
    document.addEventListener('click', (event) => {
      event.preventDefault();
      window.rowClicks.push(event.target.closest?.('[data-sidebar-artist]')?.getAttribute('data-sidebar-artist') ?? null);
    });
  }, SHOWN);
}

// A watcher change that adds an artist: the list's owner holds the new list and draws the tree.
const artistArrives = page => page.evaluate((artist) => {
  window.treeArtists = [...window.treeArtists, { artist, count: 1 }];
  window.drawTree();
}, ARRIVING);

const readTree = page => page.evaluate(() => ({
  rows: Array.from(document.querySelectorAll('#sidebar-list [data-sidebar-artist]'),
    row => row.getAttribute('data-sidebar-artist')),
  rowClicks: window.rowClicks,
}));

const artistRow = (page, artist) => page.locator(`#sidebar-list [data-sidebar-artist="${artist}"]`);

test.describe('FTC-SEARCH-NAV-031 a press on an artist row survives a rebuild of the tree', () => {
  test('a tree rebuilt between the press and the release still gives the click to the pressed artist', async ({ page }) => {
    await openTree(page);
    await artistRow(page, 'Belle Stars').hover();
    await page.mouse.down();
    await artistArrives(page);
    const pressed = await readTree(page);
    await page.mouse.up();
    const released = await readTree(page);
    await expect.poll(async () => (await readTree(page)).rows).toEqual([...SHOWN, ARRIVING]);

    expect({ pressed, releasedClicks: released.rowClicks }).toEqual({
      // The rows under the press are the ones that were pressed: the arriving artist is not drawn yet.
      pressed: { rows: SHOWN, rowClicks: [] },
      // One click, on the pressed artist's row.
      releasedClicks: ['Belle Stars'],
    });
    // The held rebuild ran once, after the click, and nothing asks for another.
    expect(await page.evaluate(() => window.treeDraws)).toBe(3);
    expect((await readTree(page)).rowClicks).toEqual(['Belle Stars']);
  });

  test('a press the browser cancels draws the held rebuild without waiting for a release', async ({ page }) => {
    await openTree(page);
    await artistRow(page, 'Ben Del Maestro').hover();
    await page.mouse.down();
    await artistArrives(page);
    expect((await readTree(page)).rows).toEqual(SHOWN);
    // A browser cancels a press when it takes the pointer for a scroll or a drag; no release follows it.
    await page.evaluate(() => document.dispatchEvent(new PointerEvent('pointercancel', { bubbles: true })));
    await expect.poll(async () => (await readTree(page)).rows).toEqual([...SHOWN, ARRIVING]);
    await page.mouse.up();
    expect(await page.evaluate(() => window.treeDraws)).toBe(3);
  });

  test('a later click on the arrived artist, after a held rebuild, reaches its row', async ({ page }) => {
    await openTree(page);
    await artistRow(page, 'Belle Stars').hover();
    await page.mouse.down();
    await artistArrives(page);
    await page.mouse.up();
    await expect(artistRow(page, ARRIVING)).toBeVisible();
    await artistRow(page, ARRIVING).click();
    expect((await readTree(page)).rowClicks).toEqual(['Belle Stars', ARRIVING]);
  });

  test('with no row pressed, the tree is rebuilt in the same step, as before', async ({ page }) => {
    await openTree(page);
    await artistArrives(page);
    expect(await readTree(page)).toEqual({ rows: [...SHOWN, ARRIVING], rowClicks: [] });
    expect(await page.evaluate(() => window.treeDraws)).toBe(2);
    // A press that began outside the tree holds nothing either.
    await page.locator('#outside').hover();
    await page.mouse.down();
    await page.evaluate(() => { window.treeArtists = window.treeArtists.slice(0, 2); window.drawTree(); });
    expect((await readTree(page)).rows).toEqual(['Belle Stars', 'Ben Del Maestro']);
    await page.mouse.up();
  });

  test('a row chosen from the keyboard is clicked while the tree is rebuilt around it', async ({ page }) => {
    await openTree(page);
    await artistRow(page, 'Belle Stars').focus();
    await artistArrives(page);
    // No pointer is down, so the rebuild is not held; the keyboard's click goes to the row that has focus.
    expect((await readTree(page)).rows).toEqual([...SHOWN, ARRIVING]);
    await artistRow(page, 'Ben Del Maestro').focus();
    await page.keyboard.press('Enter');
    expect((await readTree(page)).rowClicks).toEqual(['Ben Del Maestro']);
  });
});
