const { test, expect } = require('./sdk');

// FTC-GALLERY-STARTUP-005Q: the Home click found All artists detached, because a newly arrived tree and each
// window scroll replaced the whole list. The row and its separator stay mounted; only the rows under them change.
test('All artists stays mounted while the artist rows under it are replaced', async ({ mount }) => {
  const { page, root } = await mount('NavigationTree', {
    modules: ['js/runtime/render-markup-helpers.js'], backend: b => b.get('/api/account/appearance/selection-accent').json({}),
  });
  await root.evaluate((element) => { element.innerHTML = '<div id="sidebar-list" class="navigation-tree"></div>'; });

  const result = await page.evaluate(() => {
    const list = document.getElementById('sidebar-list');
    const artists = count => Array.from({ length: count }, (_, index) => ({ artist: `Artist ${index}`, count: 1 }));
    const view = { surface: { active: 'albums' }, selected_artist: 'Artist 0' };
    const read = () => ({
      allArtists: list.querySelector('[data-sidebar-all-artists="1"]'),
      separator: list.querySelector('.navigation-tree-separator'),
      count: list.querySelector('[data-sidebar-all-artists="1"] .navigation-tree-count')?.textContent,
      selected: list.querySelector('[data-sidebar-all-artists="1"]')?.getAttribute('aria-current'),
      artists: Array.from(list.querySelectorAll('[data-sidebar-artist]'), row => row.getAttribute('data-sidebar-artist')),
      leading: list.firstElementChild?.getAttribute('data-sidebar-all-artists'),
    });
    renderSidebarListMarkup(list, view, artists(1), { allArtistsActiveOverride: false });
    const startup = read();
    // The selected startup's tree is replaced by the whole library's, then a window scroll moves its rows.
    const library = artists(6000);
    renderSidebarListMarkup(list, view, library, {
      allArtistsActiveOverride: false,
      virtualWindow: { virtualized: true, start: 0, end: 40, before: 0, after: 5960 * 30 },
    });
    const arrived = read();
    renderSidebarListMarkup(list, { surface: { active: 'albums' } }, library, {
      allArtistsActiveOverride: true,
      virtualWindow: { virtualized: true, start: 100, end: 140, before: 3000, after: 5860 * 30 },
    });
    const scrolled = read();
    return {
      startup: { ...startup, allArtists: undefined, separator: undefined },
      arrived: { ...arrived, allArtists: undefined, separator: undefined },
      scrolled: { ...scrolled, allArtists: undefined, separator: undefined, artists: [scrolled.artists[0], scrolled.artists.length] },
      sameRow: arrived.allArtists === startup.allArtists && scrolled.allArtists === startup.allArtists,
      sameSeparator: arrived.separator === startup.separator && scrolled.separator === startup.separator,
    };
  });

  expect(result.startup).toMatchObject({ count: '1', selected: null, artists: ['Artist 0'], leading: '1' });
  expect(result.arrived).toMatchObject({ count: '6000', selected: null, leading: '1' });
  expect(result.arrived.artists).toHaveLength(40);
  expect(result.scrolled).toMatchObject({ count: '6000', selected: 'true', artists: ['Artist 100', 40], leading: '1' });
  expect(result.sameRow).toBe(true);
  expect(result.sameSeparator).toBe(true);
});
