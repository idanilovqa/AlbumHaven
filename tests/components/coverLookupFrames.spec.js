const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// INT-028 (owner, 11-08): a suggested cover that is also selected shows both frames — the solid selection and the
// green suggestion ring. Selecting it never hides the green one.
const root = path.join(__dirname, '..', '..');

// The selection has the player's colour, on PC and phone, dark and light, also where that colour is green.
const players = { green: ['#1DB954', 'rgb(29, 185, 84)', '#051D0C', 'rgb(5, 29, 12)'], blue: ['#456B90', 'rgb(69, 107, 144)', '#FFFFFF', 'rgb(255, 255, 255)'] };
// The mark's colours as they are painted, whatever notation the style has them in.
const markOf = (page) => page.evaluate(() => {
  const style = getComputedStyle(document.querySelector('#selected .cover-lookup-art-check'));
  const context = Object.assign(document.createElement('canvas'), { width: 1, height: 1 }).getContext('2d', { willReadFrequently: true });
  return [style.backgroundColor, style.color].map((colour) => {
    context.fillStyle = colour;
    context.fillRect(0, 0, 1, 1);
    return `rgb(${[...context.getImageData(0, 0, 1, 1).data].slice(0, 3).join(', ')})`;
  });
});
for (const [player, [play, selection, playInk, ink]] of Object.entries(players)) for (const mode of ['dark', 'light']) for (const width of [1280, 390])
test(`a selected suggested cover keeps the green suggestion ring around the selection (${player} player, ${mode}, ${width} px)`, async ({ page }) => {
  await page.setViewportSize({ width, height: 844 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.setContent(`<!doctype html><html data-appearance-mode="${mode}" style="--appearance-play:${play};--appearance-play-ink:${playInk}"><body style="padding:40px">
    <div class="cover-lookup-gallery is-mobile-page" id="cover-lookup-modal" style="display:flex;gap:24px">
      <button class="cover-lookup-art-card is-suggested" id="suggested">Suggested</button>
      <button class="cover-lookup-art-card is-active" id="selected">Selected<span class="cover-lookup-art-check">&#10003;</span></button>
      <button class="cover-lookup-art-card is-suggested is-active" id="both">Both</button>
    </div></body></html>`);
  for (const file of ['runtime/cover-lookup-modal.css', 'mobile-layout.css']) await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  const frames = await page.evaluate(() => Object.fromEntries(['suggested', 'selected', 'both'].map((id) => {
    const style = getComputedStyle(document.getElementById(id));
    return [id, { outline: style.outlineColor, border: style.borderTopColor, shadow: style.boxShadow }];
  })));
  const green = 'rgb(82, 215, 170)';
  expect(frames.selected).toEqual({ outline: selection, border: selection, shadow: 'none' });
  expect(frames.suggested.outline).toBe(green);
  expect([frames.both.outline, frames.both.border]).toEqual([selection, selection]);
  expect(frames.both.shadow).toContain(green);
  expect(await markOf(page)).toEqual([selection, ink]);
  // A player with its own controls names no colour: the theme's accent is taken, light or dark, or the plain one.
  for (const [accent, painted, sign] of [['#52D7AA', 'rgb(82, 215, 170)', 'rgb(0, 0, 0)'], ['#596775', 'rgb(89, 103, 117)', 'rgb(255, 255, 255)'],
    ['', 'rgb(52, 202, 120)', 'rgb(0, 0, 0)']]) {
    await page.evaluate((value) => {
      const { style } = document.documentElement;
      for (const name of ['--appearance-play', '--appearance-play-ink', '--appearance-accent']) style.removeProperty(name);
      if (value) style.setProperty('--appearance-accent', value);
    }, accent);
    expect(await markOf(page)).toEqual([painted, sign]);
  }
});

// Owner (11-09, reconfirmed 11-15): the suggested cover glows with a pulse; reduced motion keeps it still.
test('a suggested cover pulses unless the user asks for reduced motion', async ({ page }) => {
  const animations = async (reducedMotion) => {
    await page.emulateMedia({ reducedMotion });
    await page.setContent(`<!doctype html><html><body style="padding:40px">
      <button class="cover-lookup-art-card is-suggested" id="suggested">Suggested</button>
      <button class="cover-lookup-art-card is-suggested is-active" id="both">Both</button></body></html>`);
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css/runtime/cover-lookup-modal.css') });
    return page.evaluate(() => ['suggested', 'both'].map((id) => getComputedStyle(document.getElementById(id)).animationName));
  };
  expect(await animations('no-preference')).toEqual(['cover-lookup-suggested-pulse', 'cover-lookup-suggested-active-pulse']);
  expect(await animations('reduce')).toEqual(['none', 'none']);
});
