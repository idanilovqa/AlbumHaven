const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const path = require('path');
const { applyFixtureAppearance } = require('./appearanceFixture.js');

const repositoryRoot = path.resolve(__dirname, '../..');
const componentUrl = 'http://gallery-bar-alignment.test/';

test('Gallery-bar actions align with the right edge of their layout boundary', async ({ page }) => {
  await page.route(componentUrl, route => route.fulfill({
    contentType: 'text/html; charset=utf-8',
    body: `<!doctype html>
      <html>
        <body style="margin: 0">
          <section class="gallery-bar" style="width: 480px; box-sizing: border-box">
            <div class="gallery-bar__context">Gallery</div>
            <div class="gallery-bar__actions">
              <button class="gallery-action-button" type="button">Family</button>
              <button class="gallery-action-button" type="button">View</button>
              <button class="gallery-action-button" type="button">Types</button>
            </div>
          </section>
        </body>
      </html>`,
  }));

  await page.goto(componentUrl);
  await page.addStyleTag({
    path: path.join(repositoryRoot, 'music_app/static/css/gallery-main.css'),
  });

  const geometry = await page.evaluate(() => {
    const bar = document.querySelector('.gallery-bar').getBoundingClientRect();
    const actions = document.querySelector('.gallery-bar__actions').getBoundingClientRect();
    return { barRight: bar.right, actionsRight: actions.right };
  });

  expect(geometry.actionsRight).toBe(geometry.barRight);
});

test('desktop page GalleryBar aligns its back control with the title row', async ({ page }) => {
  await page.setViewportSize({ width: 1200, height: 700 });
  await page.route(componentUrl, route => route.fulfill({
    contentType: 'text/html; charset=utf-8',
    body: `<!doctype html>
      <html><body style="margin:0">
        <header class="gallery-bar page-gallery-bar" style="width:800px">
          <a class="action-button action-button--bare page-gallery-bar__back" href="#">Back</a>
          <div class="gallery-bar__context">
            <h1 class="gallery-bar__title">Edit user</h1>
            <div class="gallery-bar__summary">example-user</div>
          </div>
          <div class="gallery-bar__actions"><button type="button">Save</button></div>
        </header>
      </body></html>`,
  }));
  await page.goto(componentUrl);
  for (const stylesheet of ['gallery-main.css', 'button-component.css', 'mobile-layout.css']) {
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css', stylesheet) });
  }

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

test('mobile collection GalleryBar keeps the track count directly under its title', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 700 });
  await page.route(componentUrl, route => route.fulfill({
    contentType: 'text/html; charset=utf-8',
    body: `<!doctype html><html><body style="margin:0">
      <main class="shell-main-surface has-mobile-page">
        <header id="mobile-page-header" class="gallery-bar page-gallery-bar mobile-page-header" data-gallery-bar-layout="mobile-primary">
          <button id="mobile-page-library-button" class="action-button mobile-bar-action" type="button">Menu</button>
          <span class="custom-collection-header-art"><img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==" alt=""></span>
          <div class="gallery-bar__context">
            <h1 class="gallery-bar__title">Женя машина</h1>
            <p class="gallery-bar__summary">85 tracks</p>
          </div>
          <div class="gallery-bar__actions"></div>
        </header>
      </main>
    </body></html>`,
  }));
  await page.goto(componentUrl);
  for (const stylesheet of ['base.css', 'app-chrome.css', 'button-component.css', 'gallery-main.css', 'runtime/non-album-and-player.css', 'mobile-layout.css']) {
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css', stylesheet) });
  }

  const geometry = await page.evaluate(() => {
    const title = document.querySelector('.gallery-bar__title').getBoundingClientRect();
    const summary = document.querySelector('.gallery-bar__summary').getBoundingClientRect();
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

for (const mode of ['light', 'dark']) {
  test(`${mode} Gallery-bar hover uses its approved surface`, async ({ page }) => {
    await page.route(componentUrl, route => route.fulfill({
      contentType: 'text/html; charset=utf-8',
      body: `<!doctype html>
        <html data-appearance-mode="${mode}" data-appearance-palette="custom" style="
          --appearance-main-surface: rgb(100, 120, 140);
          --appearance-item-action-hover-background: rgb(20, 30, 40);
          --appearance-item-action-hover-border: rgb(60, 70, 80);
          --appearance-play: rgb(0, 160, 80);
          --text: rgb(10, 12, 14);
          --border: rgb(50, 55, 60);
        ">
          <body>
            <div class="gallery-bar__actions">
              <button id="action" class="gallery-action-button" type="button">Types</button>
              <div id="cluster" class="gallery-view-cluster">
                <button id="choice" class="gallery-view-choice" type="button">View</button>
              </div>
            </div>
            <button id="ordinary-action" type="button">Other action</button>
            <div id="light-expected" style="background: color-mix(in srgb, rgb(100, 120, 140) 85%, white 15%)"></div>
          </body>
        </html>`,
    }));
    await page.goto(componentUrl);
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css/gallery-main.css') });
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css/appearance-backgrounds.css') });
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css/button-component.css') });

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

    // A saved explicit outline remains authoritative over the automatic neutral edge.
    await applyFixtureAppearance(page, {
      palette_id: mode === 'light' ? 'paper' : 'steelblue', panel_index: 0,
      selection_accent: { enabled: true, color: '#A1B2C3' },
      interaction_overrides: {
        item_hover: null, item_selected: null, button_hover_background: '#27384B',
        button_pressed: '#203246', item_outline: { source: 'custom', color: '#86B7EF' },
      },
    });
    await page.locator('#action').hover();
    await expect(page.locator('#action')).toHaveCSS('border-color', 'rgb(134, 183, 239)');
    await page.locator('#ordinary-action').hover();
    await expect(page.locator('#ordinary-action')).toHaveCSS('border-color', 'rgb(134, 183, 239)');
    await page.locator('#action').focus();
    await page.keyboard.press('Tab');
    await page.keyboard.press('Shift+Tab');
    await expect(page.locator('#action')).toBeFocused();
    await expect(page.locator('#action')).toHaveCSS('outline-color', 'rgb(134, 183, 239)');
  });
}
