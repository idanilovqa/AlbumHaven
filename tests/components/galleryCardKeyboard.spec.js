const { test, expect } = require('./sdk');

const TITLES = ['First Album', 'Second Album', 'Third Album'];

// Three production cards that carry every hover control: Hoard, New Arrivals and the duplicate warning.
async function mountCards(mount, displayMode) {
  const { page, root } = await mount('GalleryCard');
  await root.evaluate((element) => {
    document.documentElement.setAttribute('data-library-source-icons', 'true');
    element.innerHTML = `<button id="before-gallery">Before</button>
      <main class="album-row" style="display:grid;grid-template-columns:repeat(3, 200px);gap:12px;padding:20px"></main>
      <button id="after-gallery">After</button>`;
  });
  await page.evaluate(({ titles, displayMode }) => {
    document.querySelector('main').innerHTML = titles.map((title, index) => buildGalleryCardHtml({
      identity: `card-${index}`, renderKey: `card-${index}`, albumKey: `album-${index}`,
      title, artist: 'Artist', year: '2026', trackCount: 2, lengthDisplay: '4m', displayMode,
      sourceCategories: ['main', 'hoard', 'new_arrivals'], hasDuplicateFiles: true,
      artboxHtml: '<span class="album-artbox album-artbox--ready">Album artwork</span>',
    })).join('');
    // The app's own delegated entry points: activation opens the tracklist, contextmenu opens actions.
    window.opened = [];
    window.contextMenus = [];
    document.addEventListener('click', event => {
      const trigger = event.target.closest('[data-open-tracklist="1"]');
      if (trigger) opened.push(trigger.getAttribute('data-album-key'));
    });
    document.addEventListener('contextmenu', event => {
      const card = event.target.closest('.album-card');
      if (!card) return;
      event.preventDefault();
      contextMenus.push(card.getAttribute('data-gallery-card-key'));
    });
  }, { titles: TITLES, displayMode });
  return page;
}

const focusedCardStop = page => page.evaluate(() => {
  const active = document.activeElement;
  return {
    card: active?.closest('.album-card')?.getAttribute('data-gallery-card-key') || active?.id || '',
    isCardTrigger: Boolean(active?.matches('.album-card__artbox-trigger')),
    label: active?.getAttribute('aria-label') || active?.textContent.trim() || '',
  };
});

for (const displayMode of ['cards', 'covers']) {
  test(`Tab moves card to card in ${displayMode} view without stopping on hover controls`, async ({ mount }) => {
    const page = await mountCards(mount, displayMode);
    // The hover controls exist and are rendered on every card.
    await expect(page.locator('.gallery-source-action--hoard')).not.toHaveCount(0);
    await expect(page.locator('.gallery-source-action--new_arrivals')).not.toHaveCount(0);
    await expect(page.locator('.gallery-source-action--duplicate')).toHaveCount(3);

    await page.locator('#before-gallery').focus();
    const stops = [];
    for (let index = 0; index < 4; index += 1) {
      await page.keyboard.press('Tab');
      stops.push(await focusedCardStop(page));
    }
    expect(stops).toEqual([
      ...TITLES.map((title, index) => ({ card: `card-${index}`, isCardTrigger: true, label: `Open ${title} tracklist` })),
      { card: 'after-gallery', isCardTrigger: false, label: 'After' },
    ]);

    // Shift+Tab walks the same three stops back.
    const reverse = [];
    for (let index = 0; index < 3; index += 1) {
      await page.keyboard.press('Shift+Tab');
      reverse.push((await focusedCardStop(page)).card);
    }
    expect(reverse).toEqual(['card-2', 'card-1', 'card-0']);
  });
}

test('a keyboard-focused card still reveals its markers, opens with Enter and offers actions with Shift+F10', async ({ mount }) => {
  const page = await mountCards(mount, 'cards');
  await page.locator('#before-gallery').focus();
  await page.keyboard.press('Tab');
  await page.keyboard.press('Tab');
  const second = page.locator('.album-card').nth(1);
  await expect(second.locator('.album-card__artbox-trigger')).toBeFocused();
  // Focus inside the card shows the same markers a pointer hover shows (another card's stay hidden).
  await expect(second.locator('.gallery-card__source-actions--artwork')).toHaveCSS('opacity', '1');
  await expect(second.locator('.gallery-card__source-overlay')).toHaveCSS('opacity', '1');
  await expect(page.locator('.album-card').nth(0).locator('.gallery-card__source-actions--artwork')).toHaveCSS('opacity', '0');

  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => opened)).toEqual(['album-1']);
  await page.keyboard.press('Shift+F10');
  await expect.poll(() => page.evaluate(() => contextMenus)).toEqual(['card-1']);

  // Pointer users keep the hover controls.
  await second.hover();
  await second.locator('.gallery-card__source-actions--artwork .gallery-source-action--hoard').click();
  await expect.poll(() => page.evaluate(() => opened)).toEqual(['album-1', 'album-1']);
});
