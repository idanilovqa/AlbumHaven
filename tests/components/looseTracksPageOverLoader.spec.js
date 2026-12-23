const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Owner report (11-29): a search whose only match is a loose track, or an artist whose only music is loose tracks,
// shows the library loader's "Nothing found" in the main surface. Opening Loose Tracks there must show its page:
// the loader's rule hid every other child of the main surface, the desktop Loose Tracks page included.
const root = path.join(__dirname, '../..');

async function mountMainSurface(page, { pageOpen }) {
  // Component-only inputs: the shell's main surface with the loader showing and the Loose Tracks page as
  // openNonAlbumModal leaves it on the desktop (closing removes its page class and hides it).
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.setContent(`<!doctype html><html><body>
    <main class="main shell-main-surface has-library-loader" id="shell-main-surface">
      <section class="library-loader" id="library-loader"><h2 id="library-loader-title">Nothing found</h2></section>
      <div class="albums-scroll" id="albums-scroll" hidden>Gallery</div>
      <div class="non-album-modal${pageOpen ? ' non-album-modal--page' : ''}" id="non-album-modal" ${pageOpen ? '' : 'hidden'}>
        <div class="non-album-modal-dialog" role="region" aria-label="Loose Tracks">
          <table><tbody><tr><td>Apply Rarity Here</td></tr></tbody></table>
        </div>
      </div>
    </main>
  </body></html>`);
  for (const file of ['app-chrome.css', 'mobile-layout.css', 'runtime/non-album-and-player.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
}

test('the Loose Tracks page shows over the library loader\'s Nothing found', async ({ page }) => {
  await mountMainSurface(page, { pageOpen: true });

  const looseTracks = page.getByRole('region', { name: 'Loose Tracks', exact: true });
  await expect(looseTracks).toBeVisible();
  await expect(looseTracks.getByText('Apply Rarity Here', { exact: true })).toBeVisible();
  const covers = await page.evaluate(() => {
    const surface = document.getElementById('shell-main-surface').getBoundingClientRect();
    const overlay = document.getElementById('non-album-modal').getBoundingClientRect();
    return overlay.width >= surface.width - 1 && overlay.height >= surface.height - 1;
  });
  expect(covers, 'the page covers the main surface, loader included').toBe(true);
});

test('with Loose Tracks closed the loader still hides the rest of the main surface', async ({ page }) => {
  await mountMainSurface(page, { pageOpen: false });

  await expect(page.getByRole('heading', { name: 'Nothing found', exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Loose Tracks', exact: true })).toBeHidden();
});
