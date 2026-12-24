const { test, expect } = require('./sdk');

test('gallery scroller ends at the player top edge without an empty gutter', async ({ mount }) => {
  const { page } = await mount('NavigationTree', {
    fixture: 'NavigationTree/shell', viewport: { width: 1200, height: 500 },
    backend: b => b.get('/api/account/appearance/selection-accent').json({}),
  });
  await page.locator('#albums-scroll').evaluate((gallery) => {
    gallery.hidden = false;
    gallery.innerHTML = '<div style="height:600px"></div>';
  });

  const geometry = await page.evaluate(() => {
    const gallery = document.querySelector('#albums-scroll').getBoundingClientRect();
    const player = document.querySelector('.global-player').getBoundingClientRect();
    return { galleryBottom: gallery.bottom, playerTop: player.top };
  });

  expect(geometry.galleryBottom).toBe(geometry.playerTop);
});
