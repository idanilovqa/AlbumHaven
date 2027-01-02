const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const fs = require('node:fs');
const path = require('node:path');
const { applyFixtureAppearance } = require('./appearanceFixture');

const root = path.resolve(__dirname, '../..');

const renderProgressMarkup = initialPercent => fs.readFileSync(
  path.join(root, 'music_app/templates/components/startup-progress.html'),
  'utf8',
)
  .replace(/{% set startup_progress_percent = [^%]+%}\s*/, '')
  .replaceAll('{{ startup_progress_percent }}', String(initialPercent))
  .replace(/{% if not startup_progress_percent %} hidden{% endif %}/, initialPercent ? '' : ' hidden')
  .replace(/<script[\s\S]*?<\/script>/, '');

const loadProgress = async (page, initialPercent, {
  themed = true,
  appearance = { palette_id: 'parchment-pine', panel_index: 0 },
} = {}) => {
  const markup = renderProgressMarkup(initialPercent);
  await page.setContent(`<body>${markup}<main><button>Gallery action</button></main></body>`);
  if (themed) await applyFixtureAppearance(page, appearance);
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/base-layout.css') });
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/startup-progress.css') });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/startup-progress.js') });
};

for (const width of [390, 1280]) {
  test(`startup progress glides with player-colored glow at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 844 });
    await loadProgress(page, 50);

    const overlay = page.locator('[data-startup-progress]');
    await expect(overlay).toHaveCSS('background-color', 'rgb(7, 16, 29)');
    await expect(overlay).toContainText('Just a sec');
    await expect(overlay.locator('[data-startup-percent]')).toHaveText('50%');
    await expect(page.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '50');

    const appearance = await page.evaluate(() => {
      const expected = document.createElement('span');
      expected.style.color = 'var(--appearance-play)';
      document.body.append(expected);
      const player = getComputedStyle(expected).color;
      expected.style.color = 'var(--appearance-ink)';
      const ink = getComputedStyle(expected).color;
      expected.remove();

      const fill = getComputedStyle(document.querySelector('.progress-fill'));
      const track = getComputedStyle(document.querySelector('.progress-bar'));
      const percent = getComputedStyle(document.querySelector('[data-startup-percent]'));
      return {
        fillColor: fill.backgroundColor,
        fillGlow: fill.boxShadow,
        headingColor: getComputedStyle(document.querySelector('h1')).color,
        ink,
        percentColor: percent.color,
        percentGlow: percent.textShadow,
        player,
        trackGlow: track.boxShadow,
      };
    });
    expect(appearance.fillColor).toBe(appearance.player);
    expect.soft(appearance.percentColor).toBe(appearance.player);
    expect(appearance.headingColor).toBe(appearance.ink);
    expect.soft(appearance.trackGlow).not.toBe('none');
    expect.soft(appearance.fillGlow).not.toBe('none');
    expect.soft(appearance.percentGlow).not.toBe('none');
    const shadowCount = value => (value.match(/0px 0px/g) || []).length;
    expect.soft(shadowCount(appearance.trackGlow)).toBeGreaterThanOrEqual(2);
    expect.soft(shadowCount(appearance.fillGlow)).toBeGreaterThanOrEqual(2);
    expect.soft(shadowCount(appearance.percentGlow)).toBeGreaterThanOrEqual(2);

    const meter = overlay.locator('.startup-progress-meter');
    await expect(meter).toHaveCSS('width', width === 390 ? '342px' : '560px');
    const layout = await meter.evaluate(element => {
      const bar = element.querySelector('.progress-bar').getBoundingClientRect();
      const percent = element.querySelector('[data-startup-percent]').getBoundingClientRect();
      return {
        centerDelta: Math.abs((percent.left + percent.width / 2) - (bar.left + bar.width / 2)),
        percentBelowBar: percent.top >= bar.bottom,
      };
    });
    expect.soft(layout.centerDelta).toBeLessThan(1);
    expect.soft(layout.percentBelowBar).toBe(true);

    const widths = await page.evaluate(async () => {
      window.AlbumHavenStartupProgress.reset();
      window.AlbumHavenStartupProgress.show(73);
      const fill = document.querySelector('.progress-fill');
      const samples = [];
      for (let index = 0; index < 6; index += 1) {
        await new Promise(resolve => requestAnimationFrame(() => {
          samples.push(fill.style.width);
          resolve();
        }));
      }
      return samples;
    });
    expect.soft(widths.some(value => /\.\d+%$/.test(value))).toBe(true);
    expect.soft(Number.parseFloat(widths[0])).toBeLessThan(73);

    await page.screenshot({ path: testInfo.outputPath(`startup-progress-${width}.png`) });
    await page.evaluate(() => window.AlbumHavenStartupProgress.finish());
    await expect(overlay).toBeHidden();
    await page.getByRole('button', { name: 'Gallery action' }).click();
    await page.evaluate(() => window.AlbumHavenStartupProgress.show(75));
    await expect(overlay).toBeHidden();
  });
}

test('startup progress keeps a colored bar without a themed palette or the sign-in stylesheet', async ({ page }) => {
  await loadProgress(page, 50, { themed: false });
  const colors = await page.evaluate(() => ({
    track: getComputedStyle(document.querySelector('.progress-bar')).backgroundColor,
    fill: getComputedStyle(document.querySelector('.progress-fill')).backgroundColor,
    fillTransition: getComputedStyle(document.querySelector('.progress-fill')).transitionDuration,
  }));
  expect(colors.track).toBe('rgba(24, 36, 53, 0.82)');
  expect(colors.fill).toBe('rgb(50, 188, 115)');
  expect(colors.fillTransition).toBe('0s');
});

test('startup progress paints its starting stage before the script runs', async ({ page }) => {
  await page.setContent(`<body>${renderProgressMarkup(50)}</body>`);
  await expect(page.locator('[data-startup-percent]')).toHaveText('50%');
  await expect(page.locator('.progress-fill')).toHaveAttribute('style', /width:\s*50%/);
  await expect(page.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '50');
});

test('a startup failure hides the whole meter, never a lone percent', async ({ page }) => {
  await loadProgress(page, 50);
  // A failure shows only once the server is confirmed unreachable or the device is offline (owner 2026-12-06).
  await page.evaluate(() => window.AlbumHavenStartupProgress.fail({ serverUnreachable: true }));
  await expect(page.locator('[data-startup-meter]')).toBeHidden();
  await expect(page.locator('[data-startup-percent]')).toBeHidden();
  await expect(page.getByRole('alert')).toBeVisible();
});

// Owner 2026-12-09: a normal, slow or restarting load never shows Reload or "Unable to load the library".
test('an unreachable server says it cannot connect, with Retry; Reload is only for a broken load, never beside the bar', async ({ page }) => {
  await loadProgress(page, 50);
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/button-component.css') });
  const reload = page.getByRole('button', { name: 'Reload' });
  const retry = page.getByRole('button', { name: 'Retry' });
  await expect(retry).toBeHidden();
  await expect(reload).toBeHidden();
  await expect(page.getByText('Unable to load the library')).toBeHidden();

  await page.evaluate(() => window.AlbumHavenStartupProgress.fail({ broken: true }));
  await expect(page.getByRole('progressbar')).toBeVisible();
  await expect(reload).toBeHidden();
  await expect(page.getByText('Unable to load the library')).toBeHidden();

  await page.evaluate(() => window.AlbumHavenStartupProgress.fail({ serverUnreachable: true }));
  await expect(page.getByRole('heading', { name: "Can't connect to the server" })).toBeVisible();
  await expect(page.getByRole('alert')).toContainText('Album Haven opens on its own as soon as it can.');
  await expect(page.getByText('Just a sec')).toBeHidden();
  await expect(retry).toBeVisible();
  const [icon, label, button] = await Promise.all([
    retry.locator('svg').boundingBox(), retry.getByText('Retry').boundingBox(), retry.boundingBox(),
  ]);
  expect(icon.y + icon.height, 'the record stands above its word').toBeLessThanOrEqual(label.y);
  for (const part of [icon, label]) {
    expect(Math.abs((part.x + part.width / 2) - (button.x + button.width / 2)), 'centred in the button').toBeLessThanOrEqual(1);
  }
  await expect(reload).toBeHidden();
  await expect(page.getByText('Unable to load the library')).toBeHidden();

  await page.evaluate(() => window.AlbumHavenStartupProgress.finish());
  await expect(page.locator('[data-startup-progress]')).toBeHidden();
  await page.evaluate(() => window.AlbumHavenStartupProgress.fail({ broken: true }));
  await expect(page.locator('[data-startup-progress]')).toBeHidden();
});

for (const width of [390, 1280]) {
  test(`a load that failed stands centred on black, in a light palette too, at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 844 });
    await loadProgress(page, 50);
    // The app-wide press and hover rules for buttons live in the second file.
    for (const file of ['button-component.css', 'appearance-backgrounds.css']) {
      await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
    }
    await page.evaluate(() => window.AlbumHavenStartupProgress.fail({ serverUnreachable: true }));
    const overlay = page.locator('[data-startup-progress]');
    const info = overlay.locator('.startup-progress-info');
    const title = page.getByRole('heading', { name: "Can't connect to the server" });
    const message = overlay.locator('[data-startup-error-message]');
    const retry = page.getByRole('button', { name: 'Retry' });

    await expect(overlay).toHaveCSS('background-color', 'rgb(0, 0, 0)');
    await expect(overlay.locator('img')).toHaveCount(0);
    await expect(info).toHaveCSS('color', 'rgb(85, 199, 255)');
    await expect(title).toHaveCSS('color', 'rgb(255, 255, 255)');
    await expect(retry).toHaveCSS('color', 'rgb(255, 255, 255)');
    await expect(retry).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    await expect(retry).toHaveCSS('border-top-color', 'rgba(0, 0, 0, 0)');

    const boxes = [];
    for (const part of [info, title, message, retry]) boxes.push(await part.boundingBox());
    boxes.forEach((box, index) => {
      expect(Math.abs(box.x + box.width / 2 - width / 2), `part ${index} is centred`).toBeLessThanOrEqual(1);
      expect(box.x, `part ${index} is on the screen`).toBeGreaterThanOrEqual(0);
      if (index) expect(box.y, `part ${index} stands below the one before`).toBeGreaterThanOrEqual(boxes[index - 1].y + boxes[index - 1].height);
    });
    expect(boxes[0].y, 'the whole stands above the middle').toBeLessThan(844 - (boxes.at(-1).y + boxes.at(-1).height) - 100);
    const record = retry.locator('.ui-icon');
    const word = await retry.getByText('Retry').boundingBox();
    const showsOnlyAGrownRecord = async () => {
      // The record grows over as long a time as a fill or a border would need to appear.
      await expect(record).toHaveCSS('scale', '1.2');
      for (const property of ['background-color', 'border-top-color', 'outline-color']) {
        await expect(retry, property).toHaveCSS(property, 'rgba(0, 0, 0, 0)');
      }
      const grown = await record.boundingBox();
      expect(grown.y + grown.height, 'the grown record leaves its word free').toBeLessThanOrEqual(word.y);
      expect(await retry.getByText('Retry').boundingBox(), 'the word stays in place').toEqual(word);
    };
    await expect(record).toHaveCSS('scale', 'none');
    await retry.hover();
    await showsOnlyAGrownRecord();
    await page.mouse.down();
    await showsOnlyAGrownRecord();
    await page.screenshot({ path: testInfo.outputPath(`startup-failure-${width}.png`) });
  });
}

for (const answer of ['refused', 'silent']) {
  test(`a click on Retry turns the record once and asks a ${answer} server at once`, async ({ page }) => {
    await loadProgress(page, 50);
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css/button-component.css') });
    await page.evaluate(() => window.AlbumHavenStartupProgress.fail({ serverUnreachable: true }));
    const retry = page.getByRole('button', { name: 'Retry' });
    await expect(retry).toBeVisible();
    const seen = await retry.evaluate(async (button, silent) => {
      const noted = { asked: 0, turns: 0, angles: [], barDuringTurn: false };
      window.fetch = () => {
        noted.asked += 1;
        return silent ? new Promise(() => {}) : Promise.reject(new TypeError('refused'));
      };
      button.click();
      await Promise.resolve();
      noted.askedAtOnce = noted.asked > 0;
      const record = button.querySelector('.ui-icon');
      const turn = record.getAnimations().find(animation => animation.effect.getKeyframes().some(frame => frame.rotate));
      button.click();
      noted.turns = record.getAnimations().filter(animation => animation === turn || animation.effect.getKeyframes().some(frame => frame.rotate)).length;
      const meter = document.querySelector('[data-startup-meter]');
      let running = true;
      const ended = turn.finished.then(() => { running = false; });
      while (running) {
        noted.angles.push(Number.parseFloat(getComputedStyle(record).rotate) || 0);
        noted.barDuringTurn ||= !meter.hidden;
        await new Promise(resolve => requestAnimationFrame(resolve));
      }
      await ended;
      return noted;
    }, answer === 'silent');
    expect(seen.askedAtOnce, 'the server is asked before the turn ends').toBe(true);
    expect(seen.turns, 'a second click during the turn adds none').toBe(1);
    expect(Math.max(...seen.angles), 'it goes all the way round').toBeGreaterThan(180);
    expect(seen.angles.every((angle, index) => !index || angle >= seen.angles[index - 1] || angle === 0), 'one way only').toBe(true);
    expect(seen.barDuringTurn, 'the record stays on screen while it turns').toBe(false);
    if (answer === 'silent') await expect(page.getByRole('progressbar')).toBeVisible();
    else await expect(retry).toBeVisible();
  });
}

test('a click on Retry shows the bar at once where motion is reduced', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await loadProgress(page, 50);
  await page.evaluate(() => window.AlbumHavenStartupProgress.fail({ serverUnreachable: true }));
  const barShown = await page.getByRole('button', { name: 'Retry' }).evaluate((button) => {
    window.fetch = () => new Promise(() => {});
    button.click();
    return !document.querySelector('[data-startup-meter]').hidden;
  });
  expect(barShown).toBe(true);
});

// Default accounts set no player tokens, and the app page does not load login.css.
test('startup bar stays visible on the app page for a default-appearance account', async ({ page }) => {
  await loadProgress(page, 50, { appearance: { palette_id: null, panel_index: 0 } });
  await expect(page.locator('[data-startup-percent]')).toHaveText('50%');

  const bar = await page.evaluate(() => {
    const track = document.querySelector('.progress-bar');
    const fill = document.querySelector('.progress-fill');
    const percent = document.querySelector('[data-startup-percent]');
    return {
      fillColor: getComputedStyle(fill).backgroundColor,
      fillWidth: fill.getBoundingClientRect().width,
      percentColor: getComputedStyle(percent).color,
      trackBorder: getComputedStyle(track).borderTopStyle,
      trackColor: getComputedStyle(track).backgroundColor,
      trackHeight: track.getBoundingClientRect().height,
      trackWidth: track.getBoundingClientRect().width,
    };
  });
  expect(bar.fillColor).toBe('rgb(50, 188, 115)');
  expect(bar.percentColor).toBe(bar.fillColor);
  expect(bar.trackColor).not.toBe('rgba(0, 0, 0, 0)');
  expect(bar.trackBorder).toBe('solid');
  expect(bar.trackHeight).toBeGreaterThanOrEqual(12);
  expect(bar.fillWidth).toBeGreaterThan(bar.trackWidth * 0.45);
});

test('startup progress honors reduced motion with an immediate stage update', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await loadProgress(page, 0);
  await page.evaluate(() => window.AlbumHavenStartupProgress.show(73));
  await expect(page.locator('.progress-fill')).toHaveAttribute('style', /width:\s*73%/);
  await expect(page.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '73');
});

test('sign-in progress continues on the app document without restarting or uncovering the page', async ({ page }) => {
  const script = fs.readFileSync(path.join(root, 'music_app/static/js/startup-progress.js'), 'utf8');
  const css = fs.readFileSync(path.join(root, 'music_app/static/css/startup-progress.css'), 'utf8');
  const documentFor = initialPercent => `<!doctype html><html><head><style>${css}</style></head>`
    + `<body style="background:#000">${renderProgressMarkup(initialPercent)}<script>${script}</script></body></html>`;
  await page.route('http://startup.test/**', route => route.fulfill({
    contentType: 'text/html',
    body: documentFor(route.request().url().endsWith('/app') ? 50 : 0),
  }));
  await page.goto('http://startup.test/login');
  await page.evaluate(() => window.AlbumHavenStartupProgress.show(25));
  await expect(page.locator('[data-startup-percent]')).toHaveText('25%');

  await page.goto('http://startup.test/app');
  const overlay = page.locator('[data-startup-progress]');
  // The overlay is painted with the first app frame, so the black body never shows.
  await expect(overlay).toBeVisible();
  await expect(overlay).toHaveCSS('background-color', 'rgb(7, 16, 29)');
  const widths = await page.evaluate(async () => {
    const fill = document.querySelector('.progress-fill');
    const samples = [Number.parseFloat(fill.style.width)];
    for (let index = 0; index < 4; index += 1) {
      await new Promise(resolve => requestAnimationFrame(resolve));
      samples.push(Number.parseFloat(fill.style.width));
    }
    return samples;
  });
  expect(Math.min(...widths)).toBeGreaterThanOrEqual(50);
  await expect(page.locator('[data-startup-percent]')).toHaveText('50%');
  await page.evaluate(() => window.AlbumHavenStartupProgress.finish());
  await expect(overlay).toBeHidden();
});
