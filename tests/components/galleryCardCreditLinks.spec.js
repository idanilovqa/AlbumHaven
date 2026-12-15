const path = require('node:path');
const { test, expect } = require('@playwright/test');

const repositoryRoot = path.join(__dirname, '..', '..');

// Owner, 2026-12-15 (mock6): a card credited to several artists names each one in the library as a text link
// to its gallery on desktop, in the surrounding text's look; on phones the card's credit is plain text.
const CREDIT = [{ name: 'Ada North', join: ' & ', artist: 'Ada North' }, { name: 'Ben Sol', join: '', artist: 'Ben Sol' }];

async function mountCard(page, { mobile }) {
  await page.setContent('<main id="gallery-fixture"></main>');
  await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css/button-component.css') });
  await page.evaluate((mobile) => {
    window.escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
    window.usesMobilePageLayout = () => mobile;
  }, mobile);
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/button-component.js') });
  for (const filename of ['alert-components.js', 'album-artbox.js', 'gallery-main-components.js', 'gallery-card-component.js']) {
    await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime', filename) });
  }
  await page.evaluate((credit) => {
    document.getElementById('gallery-fixture').innerHTML = `<div id="artist-groups" style="color: rgb(200, 200, 200)">${buildGalleryCardHtml({
      identity: 'card-0', renderKey: 'card-0', albumKey: 'album-0', albumVersionKey: 'version-0', albumFallback: '{}',
      title: 'Shared Night', artist: 'Ada North & Ben Sol', artistCredit: credit, year: '2001',
      trackCount: 2, lengthDisplay: '4m', artboxHtml: '<div class="album-artbox">Cover</div>' })}</div>`;
  }, CREDIT);
  return page.locator('.gallery-card__artist');
}

test('desktop card credits are text links: plain at rest, underline and pointer on hover', async ({ page }) => {
  const artist = await mountCard(page, { mobile: false });
  await expect(artist).toHaveText('Ada North & Ben Sol');
  const links = artist.locator('[data-open-artist]');
  await expect(links).toHaveCount(2);
  const ben = links.nth(1);
  const rest = await ben.evaluate((node) => { const style = getComputedStyle(node);
    return { line: style.textDecorationLine, color: style.color, parent: getComputedStyle(node.parentElement).color,
      background: style.backgroundColor }; });
  expect(rest.line).toBe('none');
  expect(rest.color).toBe(rest.parent);
  expect(rest.background).toBe('rgba(0, 0, 0, 0)');
  await ben.hover();
  const hovered = await ben.evaluate((node) => { const style = getComputedStyle(node); return [style.textDecorationLine, style.cursor]; });
  expect(hovered).toEqual(['underline', 'pointer']);
});

test('phone card credits are plain text', async ({ page }) => {
  const artist = await mountCard(page, { mobile: true });
  await expect(artist).toHaveText('Ada North & Ben Sol');
  await expect(artist.locator('button, a, [data-open-artist]')).toHaveCount(0);
});
