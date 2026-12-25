const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const styles = ['gallery-main.css', 'runtime/alert-components.css', 'runtime/album-details-components.css',
  'runtime/track-modal-and-lightbox.css', 'mobile-layout.css'];
const LONG_EDITION = '30th Anniversary Super Deluxe Collector Edition Remastered From The Original Tapes';

// The album as an unwritten correction sends it: the tag's title still has the edition, the shown one does not.
async function openAlbum(page, layout, edition) {
  await page.setContent(`<style>body{margin:0;--muted:rgb(150, 150, 150);color:rgb(255, 255, 255);background:#000}</style>
    <main class="shell-main-surface" id="shell-main-surface">
      <header class="gallery-bar mobile-page-header" id="mobile-page-header"><button id="mobile-settings-button" hidden></button>
        <button class="mobile-bar-action" id="mobile-back-button">Back</button>
        <div class="gallery-bar__context"><h1 class="gallery-bar__title" id="mobile-page-title"></h1><p class="gallery-bar__summary" id="mobile-page-summary"></p></div>
        <div class="gallery-bar__actions" id="mobile-settings-actions" hidden></div></header>
      <div class="mobile-page-outlet" id="mobile-page-outlet"><section id="track-modal" class="track-modal is-mobile-page"><div class="track-modal-dialog">
        <div class="track-modal-header"></div><div class="track-modal-body"><div id="track-modal-cover" class="track-modal-cover">
          <div class="track-modal-cover-shell" style="width:100px;height:100px;background:#345"></div></div><div id="track-modal-list"></div></div></div></section></div>
    </main><button id="mobile-library-button" hidden></button>`);
  for (const file of styles) await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime-bundle.js') });
  await page.evaluate(({ layout, edition }) => {
    document.documentElement.setAttribute('data-album-details-layout', layout);
    const album = { key: 'quiet', name: `Quiet Harbour (${edition})`, display_title: 'Quiet Harbour', display_edition: edition,
      album_artist: 'Example Band', year: '1994', total_duration_display: '41m 12s', tracks: [] };
    mobilePageState.pages = [mobilePageDescriptor('album', album)];
    syncMobileAlbumComposition(album);
  }, { layout, edition });
  // Classic names the album in the page's header, the other layouts beside or under the cover.
  return page.locator(layout === 'classic_bar' ? '#mobile-page-title' : '#mobile-album-identity-title');
}

for (const width of [320, 390]) for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
  test(`mobile ${layout} shows the edition dimmed after the album title at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    const title = await openAlbum(page, layout, 'Deluxe Edition');
    await expect(title).toBeVisible();
    await expect(title).toHaveText('Quiet Harbour (Deluxe Edition)');
    const edition = title.locator('.album-details-header__edition');
    await expect(edition).toHaveText('(Deluxe Edition)');
    await expect(edition).toHaveCSS('color', 'rgb(150, 150, 150)');
    await expect(title).toHaveCSS('color', 'rgb(255, 255, 255)');
    expect(await edition.evaluate((node) => getComputedStyle(node).fontWeight))
      .toBe(await title.evaluate((node) => getComputedStyle(node).fontWeight));
  });

  test(`mobile ${layout} wraps or ends a long edition in an ellipsis at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    const title = await openAlbum(page, layout, LONG_EDITION);
    await expect(title).toHaveText(`Quiet Harbour (${LONG_EDITION})`);
    const box = await title.evaluate((node) => {
      const style = getComputedStyle(node);
      const range = document.createRange(); range.selectNodeContents(node);
      const text = range.getBoundingClientRect(); const own = node.getBoundingClientRect();
      return { display: style.display, ellipsis: style.textOverflow, wraps: style.whiteSpace === 'normal', cut: node.scrollWidth > node.clientWidth,
        textRight: text.right, right: own.right, textBottom: text.bottom, bottom: own.bottom, pageCut: document.documentElement.scrollWidth > innerWidth };
    });
    expect(box.pageCut).toBe(false);
    expect(box.right).toBeLessThanOrEqual(width);
    if (layout === 'editorial_canvas') {
      // Centered cover has the width of the page: the title wraps and nothing is cut.
      expect(box).toMatchObject({ wraps: true, cut: false });
      expect(box.textRight).toBeLessThanOrEqual(box.right + 1);
      expect(box.textBottom).toBeLessThanOrEqual(box.bottom + 1);
    } else {
      // One line; an ellipsis is drawn only by a block box, never by a flex one.
      expect(box).toMatchObject({ display: 'block', ellipsis: 'ellipsis', wraps: false, cut: true });
    }
  });
}
