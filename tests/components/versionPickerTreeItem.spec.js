const { test, expect } = require('./sdk');

// Owner (11-08): Mark As A Version lists albums with the same navigation-tree element as the split-release choice
// (the wide item with the green accent on the left when selected).
test('Mark As A Version selects an album with the same wide navigation-tree item as the split-release choice', async ({ mount }) => {
  const { page, root } = await mount('NavigationTree', {
    modules: ['js/runtime/modal-and-overlay-helpers.js'], backend: b => b.get('/api/account/appearance/selection-accent').json({}),
  });
  await root.evaluate((element) => {
    element.innerHTML = '<div id="app-form-modal"><div id="app-form-content" style="width:420px"></div></div>';
  });
  const styles = await page.evaluate(() => {
    const content = document.getElementById('app-form-content');
    const album = { key: 'holy-war-2014', name: 'Holy War', year: '2014', album_artist: 'Thy Majestie' };
    const read = (item) => {
      const style = getComputedStyle(item);
      const accent = getComputedStyle(item, '::before');
      return { tree: item.getAttribute('data-navigation-tree-item'), background: style.backgroundColor, border: style.borderColor,
        radius: style.borderRadius, padding: style.padding, accent: accent.backgroundColor, accentWidth: accent.width,
        accentContent: accent.content, height: Math.round(item.getBoundingClientRect().height) };
    };
    content.innerHTML = `<nav class="navigation-tree navigation-tree--choice">${buildVersionPickerListHtml([album], new Set([album.key]))}</nav>`;
    const version = read(content.querySelector('[data-version-picker-target]'));
    content.innerHTML = `<nav class="navigation-tree navigation-tree--choice">${window.NavigationTree.renderItem({
      variant: 'wide', action: true, key: '1', label: album.name, selected: true, subtitle: album.album_artist, year: album.year,
      artworkHtml: buildUtilityAlbumArtbox(album, { label: `Artwork for ${album.name}` }), attributes: { 'data-cover-lookup-split-release': '1' } })}</nav>`;
    const split = read(content.querySelector('[data-cover-lookup-split-release]'));
    return { version, split };
  });
  expect(styles.version.tree).toBe('wide');
  expect(styles.version).toEqual(styles.split);
});
