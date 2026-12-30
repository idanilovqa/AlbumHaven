const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const runtimeRoot = path.resolve(__dirname, '../../music_app/static/js/runtime');

test.beforeEach(async ({ page }) => {
  await page.route('http://player-component.test/', route => route.fulfill({
    contentType: 'text/html',
    body: `<html><body>
      <button id="action">Action</button>
      <label><input type="checkbox" id="choice"> Choice</label>
      <input type="search" id="words" aria-label="Words">
      <section class="global-player">
        <button type="button" id="player-cover-button" aria-label="Open album details"></button>
        <button type="button" id="player-album-link">Album</button>
        <button type="button" data-compact-player-cover aria-label="Compact cover"></button>
      </section>
    </body></html>`,
  }));
  await page.goto('http://player-component.test/');
  await page.addScriptTag({ content: `
    var state = { player: { current: { src: '/song', path: 'song.flac' } }, utility: {}, ui: {} };
    var observed = { toggles: 0, clicks: 0, opened: 0, loaded: true };
  ` });
  for (const file of ['running-line.js', 'compact-player-helpers.js', 'playback-control-cluster.js', 'compact-player-controller.js', 'player-loop-playback.js']) {
    await page.addScriptTag({ path: path.join(runtimeRoot, file) });
  }
  await page.evaluate(() => {
    // The playback engine and the album page are not under test: only who gets the key and the focus.
    getPlayerElements = () => ({
      player: document.querySelector('.global-player'),
      coverButton: document.getElementById('player-cover-button'),
      albumLink: document.getElementById('player-album-link'),
    });
    getPlayerPlaybackSnapshot = () => ({ src: observed.loaded ? '/song' : '', paused: false });
    isPlayerSurfaceVisible = () => true;
    togglePlayerPlayback = () => { observed.toggles += 1; return true; };
    openPlayerTrackAlbum = async () => { observed.opened += 1; };
    updatePlayerUi = () => {};
    restorePlayerState = () => {};
    syncCompactPlayerUi = () => {};
    document.getElementById('action').addEventListener('click', () => { observed.clicks += 1; });
    attachPlayerEvents();
    initCompactPlayer();
    compactPlayerPresentation = 'floating';
  });
});

const observed = page => page.evaluate(() => ({ ...window.observed }));

test('Space plays or pauses while a button or checkbox has the focus, and leaves the control alone', async ({ page }) => {
  await page.locator('#action').click();
  await page.keyboard.press('Space');
  expect(await observed(page)).toMatchObject({ toggles: 1, clicks: 1 });
  await expect(page.locator('#action')).toBeFocused();
  await page.locator('#choice').focus();
  await page.keyboard.press('Space');
  expect(await observed(page)).toMatchObject({ toggles: 2 });
  await expect(page.locator('#choice')).not.toBeChecked();
  // The keyboard's way to tick it while a song is loaded.
  await page.keyboard.press('Shift+Space');
  await expect(page.locator('#choice')).toBeChecked();
  expect(await observed(page)).toMatchObject({ toggles: 2 });
});

test('Space held on a button toggles once and never activates the button', async ({ page }) => {
  await page.locator('#action').focus();
  await page.keyboard.down('Space');
  await page.keyboard.down('Space');
  await page.keyboard.down('Space');
  await page.keyboard.up('Space');
  expect(await observed(page)).toMatchObject({ toggles: 1, clicks: 0 });
});

test('Space types in a text field, and activates a button while no song is loaded', async ({ page }) => {
  await page.locator('#words').focus();
  await page.keyboard.press('Space');
  await expect(page.locator('#words')).toHaveValue(' ');
  await page.evaluate(() => { window.observed.loaded = false; state.player.current = null; });
  await page.locator('#action').focus();
  await page.keyboard.press('Space');
  expect(await observed(page)).toMatchObject({ toggles: 0, clicks: 1 });
});

for (const [name, selector] of [['art', '#player-cover-button'], ['album link', '#player-album-link'], ['compact art', '[data-compact-player-cover]']]) {
  test(`a click on the player's ${name} opens the album and leaves no highlight, also after a key`, async ({ page }) => {
    const control = page.locator(selector);
    await control.click();
    await expect(control).not.toBeFocused();
    // The floating player's art opens the album on a double click.
    if (name === 'compact art') await control.dblclick();
    await page.keyboard.press('Space');
    expect(await observed(page)).toMatchObject({ opened: 1, toggles: 1 });
    await expect(page.locator(':focus-visible')).toHaveCount(0);
    await expect(control).not.toBeFocused();
  });

  test(`Enter on the player's ${name} opens the album and keeps the keyboard's place`, async ({ page }) => {
    const control = page.locator(selector);
    await control.focus();
    await page.keyboard.press('Enter');
    expect(await observed(page)).toMatchObject({ opened: 1 });
    await expect(control).toBeFocused();
  });
}
