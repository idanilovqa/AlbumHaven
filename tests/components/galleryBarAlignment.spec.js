const { test, expect } = require('./sdk');

test('Gallery-bar actions align with the right edge of their layout boundary', async ({ mount }) => {
  const { page, root } = await mount('GalleryBar', { modules: ['js/runtime/gallery-main-components.js'] });
  await root.evaluate((element) => {
    element.innerHTML = `<section class="gallery-bar" style="width:480px;box-sizing:border-box">${buildGalleryBarHtml({ contextKind: 'gallery', artistCount: 1, albumCount: 1 })}</section>`;
  });

  const geometry = await page.evaluate(() => {
    const bar = document.querySelector('.gallery-bar').getBoundingClientRect();
    const actions = document.querySelector('.gallery-bar__actions').getBoundingClientRect();
    return { barRight: bar.right, actionsRight: actions.right };
  });

  expect(geometry.actionsRight).toBe(geometry.barRight);
});

test('desktop page GalleryBar aligns its back control with the title row', async ({ mount }) => {
  const { page } = await mount('GalleryBar', {
    fixture: 'GalleryBar/account-page', page: 'admin-account-detail.html', viewport: { width: 1200, height: 700 },
  });

  const geometry = await page.evaluate(() => {
    const back = document.querySelector('.page-gallery-bar__back').getBoundingClientRect();
    const title = document.querySelector('.gallery-bar__title').getBoundingClientRect();
    const summary = document.querySelector('.gallery-bar__summary').getBoundingClientRect();
    return {
      backCenter: back.y + back.height / 2,
      titleCenter: title.y + title.height / 2,
      summaryTop: summary.y,
      titleBottom: title.y + title.height,
    };
  });

  expect(Math.abs(geometry.backCenter - geometry.titleCenter)).toBeLessThan(5);
  expect(geometry.summaryTop).toBeGreaterThanOrEqual(geometry.titleBottom);
});

test('mobile collection GalleryBar keeps the track count directly under its title', async ({ mount }) => {
  const { page } = await mount('GalleryBar', {
    fixture: 'NavigationTree/shell', viewport: { width: 390, height: 700 },
    backend: b => b.get('/api/account/appearance/selection-accent').json({}),
  });
  await page.evaluate(() => {
    document.getElementById('shell-main-surface').classList.add('has-mobile-page');
    document.getElementById('mobile-page-header').hidden = false;
    document.getElementById('mobile-page-library-button').hidden = false;
    const artwork = document.getElementById('mobile-page-collection-artwork');
    artwork.hidden = false;
    artwork.innerHTML = '<img src="/__component-sdk/art/teal" alt="">';
    document.getElementById('mobile-page-title').textContent = 'Женя машина';
    document.getElementById('mobile-page-summary').textContent = '85 tracks';
  });

  const geometry = await page.evaluate(() => {
    const title = document.querySelector('#mobile-page-title').getBoundingClientRect();
    const summary = document.querySelector('#mobile-page-summary').getBoundingClientRect();
    return {
      titleLeft: title.left,
      summaryLeft: summary.left,
      verticalGap: summary.top - title.bottom,
    };
  });

  expect(geometry.summaryLeft).toBe(geometry.titleLeft);
  // Owner MOBILE-SETTINGS-HEADER 2 (main 3da3a3905): the subtext's line box tucks up to 4px under the title's.
  expect(geometry.verticalGap).toBeGreaterThanOrEqual(-4);
  expect(geometry.verticalGap).toBeLessThanOrEqual(4);
});

async function expectApprovedHover(page, mode) {
  await page.locator('#action').hover();
  const action = await page.locator('#action').evaluate(element => {
    const style = getComputedStyle(element);
    return { background: style.backgroundColor, border: style.borderColor };
  });
  const expectedLight = await page.locator('#light-expected').evaluate(element => getComputedStyle(element).backgroundColor);
  expect(action.background).toBe(mode === 'light' ? expectedLight : 'rgb(20, 30, 40)');
  expect(action.border).toBe('rgb(60, 70, 80)');

  await page.locator('#choice').hover();
  const cluster = await page.locator('#cluster').evaluate(element => getComputedStyle(element).backgroundColor);
  const choice = await page.locator('#choice').evaluate(element => {
    const style = getComputedStyle(element);
    return { background: style.backgroundColor, color: style.color };
  });
  expect(cluster).toBe(mode === 'light' ? expectedLight : 'rgb(20, 30, 40)');
  expect(choice.background).toBe(mode === 'light' ? expectedLight : 'rgb(100, 120, 140)');
  expect(choice.color).toBe('rgb(0, 160, 80)');

  await page.locator('#ordinary-action').hover();
  await expect(page.locator('#ordinary-action')).toHaveCSS('background-color', 'rgb(20, 30, 40)');
  await expect(page.locator('#ordinary-action')).toHaveCSS('border-color', 'rgb(60, 70, 80)');
}

async function expectSavedOutline(page) {
  await page.locator('#action').hover();
  await expect(page.locator('#action')).toHaveCSS('border-color', 'rgb(134, 183, 239)');
  await page.locator('#ordinary-action').hover();
  await expect(page.locator('#ordinary-action')).toHaveCSS('border-color', 'rgb(134, 183, 239)');
  await page.locator('#action').focus();
  await page.keyboard.press('Tab');
  await page.keyboard.press('Shift+Tab');
  await expect(page.locator('#action')).toBeFocused();
  await expect(page.locator('#action')).toHaveCSS('outline-color', 'rgb(134, 183, 239)');
}

// The header's buttons stand on the control color on a wide screen and on the main surface on a narrow one.
const HOVER_VIEWPORTS = [{ width: 1280, height: 800 }, { width: 480, height: 640 }];

for (const mode of ['light', 'dark']) {
  test(`${mode} Gallery-bar hover uses its approved surface`, async ({ mount }) => {
    const { page, root } = await mount('GalleryBar', { theme: mode === 'light' ? 'paper' : 'steelblue', viewport: HOVER_VIEWPORTS[0] });
    const probe = {
      '--appearance-main-surface': 'rgb(100, 120, 140)', '--appearance-control': 'rgb(100, 120, 140)',
      '--appearance-item-action-hover-background': 'rgb(20, 30, 40)',
      '--appearance-item-action-hover-border': 'rgb(60, 70, 80)', '--appearance-play': 'rgb(0, 160, 80)',
      '--text': 'rgb(10, 12, 14)', '--border': 'rgb(50, 55, 60)',
    };
    await root.evaluate((element, tokens) => {
      for (const [name, value] of Object.entries(tokens)) document.documentElement.style.setProperty(name, value);
      element.innerHTML = `
        <div class="gallery-bar__actions">
          <button id="action" class="gallery-action-button" type="button">Types</button>
          <div id="cluster" class="gallery-view-cluster"><button id="choice" class="gallery-view-choice" type="button">View</button></div>
        </div>
        <button id="ordinary-action" type="button">Other action</button>
        <div id="light-expected" style="background:color-mix(in srgb, rgb(100, 120, 140) 85%, white 15%)"></div>`;
    }, probe);

    for (const viewport of HOVER_VIEWPORTS) {
      await page.setViewportSize(viewport);
      await expectApprovedHover(page, mode);
    }

    // A saved explicit outline remains authoritative over the automatic neutral edge.
    await page.evaluate(({ tokens, saved }) => {
      for (const name of tokens) document.documentElement.style.removeProperty(name);
      AlbumHavenAppearance.applyTheme(saved, document.documentElement);
    }, { tokens: Object.keys(probe), saved: {
      main_surface_color: null, panel_background_color: null, player_override: null,
      palette_id: mode === 'light' ? 'paper' : 'steelblue', panel_index: 0,
      selection_accent: { enabled: true, color: '#A1B2C3' },
      interaction_overrides: {
        item_hover: null, item_selected: null, button_hover_background: '#27384B',
        button_pressed: '#203246', item_outline: { source: 'custom', color: '#86B7EF' },
      },
    } });
    for (const viewport of HOVER_VIEWPORTS) {
      await page.setViewportSize(viewport);
      await page.locator('#action').blur();
      await expectSavedOutline(page);
    }
  });
}
