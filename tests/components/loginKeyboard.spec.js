const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '../..');

// The sign-in form exactly as login.html renders it, without its Jinja alerts and hidden fields.
const loginMarkup = fs.readFileSync(path.join(root, 'music_app/templates/login.html'), 'utf8')
  .match(/<main[\s\S]*<\/main>/)[0]
  .replace(/^\s*{{[^}]*}}\s*$/gm, '')
  .replace(/{{[^}]*}}/g, '');

const PHONE = { width: 390, height: 844 };
// A phone keyboard covers about this much of an 844px-high page.
const KEYBOARD = 330;

const loadLogin = async (page, viewport) => {
  await page.setViewportSize(viewport);
  await page.route('http://login.test/**', route => (new URL(route.request().url()).pathname.endsWith('.png')
    ? route.fulfill({ path: path.join(root, 'music_app/static/images/album-haven-cloud-vinyl.png') })
    : route.fulfill({ contentType: 'text/html', body: `<!doctype html><html><head></head><body>${loginMarkup}</body></html>` })));
  await page.goto('http://login.test/login');
  await page.addStyleTag({ path: path.join(root, 'music_app/static/css/login.css') });
  await page.locator('.login-mark').evaluate(image => image.decode());
};

const formBoxes = page => page.evaluate(() => {
  const box = selector => {
    const rect = document.querySelector(selector).getBoundingClientRect();
    return { top: rect.top, bottom: rect.bottom, height: rect.height };
  };
  return {
    mark: box('.login-mark'),
    username: box('#login-username'),
    password: box('#login-password'),
    submit: box('.login-submit'),
    scrollY: window.scrollY,
  };
});

const expectAbove = (boxes, limit) => {
  for (const name of ['username', 'password', 'submit']) {
    expect(boxes[name].top, `${name} is on screen`).toBeGreaterThanOrEqual(0);
    expect(boxes[name].bottom, `${name} is above the keyboard`).toBeLessThanOrEqual(limit);
  }
};

test('sign-in keeps its full mark when no keyboard is open', async ({ page }) => {
  await loadLogin(page, PHONE);
  const boxes = await formBoxes(page);
  expect(boxes.mark.height).toBeCloseTo(113, 0);
  expectAbove(boxes, PHONE.height);
});

test('the Android app keyboard inset moves the fields and Sign in above the keyboard', async ({ page }) => {
  await loadLogin(page, PHONE);
  await page.evaluate(inset => document.documentElement.style.setProperty('--album-haven-keyboard-inset', `${inset}px`), KEYBOARD);
  const boxes = await formBoxes(page);
  expect(boxes.scrollY).toBe(0);
  expectAbove(boxes, PHONE.height - KEYBOARD);
});

test('a browser that shrinks the page for its keyboard keeps Sign in in view', async ({ page }) => {
  const shrunk = { width: PHONE.width, height: PHONE.height - KEYBOARD };
  await loadLogin(page, shrunk);
  expectAbove(await formBoxes(page), shrunk.height);
});
