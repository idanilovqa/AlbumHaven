const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { contrastRatio, palettes, resolveAppearance } = require('../../music_app/static/js/appearance-backgrounds.js');
const { applyFixtureAppearance } = require('./appearanceFixture.js');
const { expandTemplate } = require('./templateSource.js');

// Owner (2026-12-09): "Why is there text shifted to the bottom? it does not look centered? check all the buttons".
// Every Button variant, in both themes, on every host that loads the component, centres its label: the label's
// capitals (from cap height to baseline, located through the text's own Range rect) sit as far from the top of
// the button's content box as from its bottom, and its text as far from the left as from the right.
const root = path.join(__dirname, '..', '..');
const staticRoot = path.join(root, 'music_app', 'static');

// The stylesheets a template links, in its order, following its includes.
function stylesheets(template) {
  const found = [];
  for (const [tag] of expandTemplate(template).matchAll(/<link[^>]+rel="stylesheet"[^>]*>/g)) {
    const href = tag.match(/filename='(css\/[^']+)'/)?.[1] || tag.match(/href="\/static\/(css\/[^"?{]+)/)?.[1];
    if (href) found.push(href);
  }
  return found;
}

// Each host: the page whose stylesheets it loads and the surface the buttons sit in there.
const hosts = [
  { name: 'settings', template: 'index.html', open: '<div class="utility-modal" id="utility-modal"><div class="utility-modal-dialog" role="dialog"><div class="utility-modal-footer" id="utility-modal-footer"></div><div class="utility-detail" data-variants>', close: '</div></div></div>' },
  { name: 'account-settings', template: 'account.html', open: '<div class="settings-host"><main class="account-main"><section class="account-section" data-variants>', close: '</section></main></div>' },
  { name: 'server-settings', template: 'admin-server.html', open: '<div class="settings-host"><main class="account-main"><section class="account-section" data-variants>', close: '</section></main></div>' },
  { name: 'dialog', template: 'index.html', open: '<div class="confirm-modal"><div class="confirm-modal-dialog" role="dialog"><div class="confirm-modal-actions" data-variants>', close: '</div></div></div>' },
  { name: 'gallery-bar', template: 'index.html', open: '<header class="gallery-bar"><div class="gallery-bar__actions" data-variants>', close: '</div></header>' },
  { name: 'album-details', template: 'index.html', open: '<div class="track-modal"><div class="track-modal-dialog" role="dialog"><div class="on-page-alert__actions" data-variants>', close: '</div></div></div>' },
  { name: 'log-history', template: 'index.html', open: '<section class="utility-detail"><div class="utility-log-toolbar" data-variants>', close: '</div></section>' },
];

// Dark is the app as it comes, with no palette. Light is a light palette as the app applies it, its colours with it:
// the mode attribute alone leaves every surface dark.
const themes = ['dark', 'light'];

// Every Button variant and state. Labels hold no descenders, so the label's capitals are its whole glyph box.
function renderVariants() {
  const B = window.ButtonComponent;
  const written = (classes, label, extra = '') => `<button type="button" class="button ui-button ${classes}"${extra}>${label}</button>`;
  return [
    B.renderButton({ label: 'Save', variant: 'primary', attributes: { 'data-variant': 'primary' } }),
    B.renderButton({ label: 'Cancel', variant: 'secondary', attributes: { 'data-variant': 'secondary' } }),
    B.renderButton({ label: 'Cancel', quiet: true, attributes: { 'data-variant': 'quiet' } }),
    '<button type="button" class="button ui-button ui-button--destructive ui-button--medium" data-variant="destructive"><span class="ui-button__content">Delete</span></button>',
    B.renderButton({ label: 'Re-scan', size: 'small', attributes: { 'data-variant': 'small' } }),
    B.renderButton({ label: 'Remove', variant: 'primary', size: 'small', attributes: { 'data-variant': 'small-primary' } }),
    B.renderButton({ label: 'Save', variant: 'primary', disabled: true, attributes: { 'data-variant': 'disabled' } }),
    B.renderButton({ label: 'Saved', variant: 'primary', attributes: { 'data-variant': 'busy' } }),
    // Dialogs and older pages write the label straight into the button.
    written('ui-button--quiet ui-button--medium', 'Cancel', ' data-variant="label-in-button-quiet"'),
    written('ui-button--primary ui-button--medium', 'Apply', ' data-variant="label-in-button-primary"'),
    written('ui-button--secondary ui-button--small', 'Mobile', ' data-variant="label-in-button-small"'),
    '<a href="#open" class="button ui-button ui-button--secondary ui-button--medium" data-variant="link"><span class="ui-button__content">Open</span></a>',
    B.renderActionButton({ ariaLabel: 'Edit', icon: 'edit', attributes: { 'data-variant': 'icon' } }),
    B.renderActionButton({ ariaLabel: 'Close', icon: 'close', size: 'small', attributes: { 'data-variant': 'icon-small' } }),
    B.renderActionButton({ ariaLabel: 'Next', icon: 'next', presentation: 'bare', attributes: { 'data-variant': 'icon-bare' } }),
    B.renderTextSwitch({ attribute: 'data-variant-switch', label: 'Shuffle', variant: 'compact', value: 'shuffle' }),
    B.renderTextSwitch({ attribute: 'data-variant-switch', label: 'Repeat' }),
  ].join('');
}

async function mountHost(page, host, theme) {
  await page.setContent(`<!doctype html><html><body>${host.open}${host.close}</body></html>`);
  for (const file of stylesheets(host.template)) await page.addStyleTag({ path: path.join(staticRoot, file) });
  for (const file of ['button-component.js', 'editor-page.js']) await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  if (theme === 'light') await applyFixtureAppearance(page, { palette_id: 'paper', panel_index: 0 });
  const variants = await page.evaluate(renderVariants);
  await page.evaluate((html) => {
    document.querySelector('[data-variants]').innerHTML = html;
    const B = window.ButtonComponent;
    B.setBusy(document.querySelector('[data-variant="busy"]'), true);
    const compact = document.querySelector('.ui-text-switch--compact');
    B.syncTextSwitch(compact, true);
    compact.dataset.variant = 'switch-compact-on';
    const full = document.querySelector('.ui-text-switch--full');
    B.syncTextSwitch(full, true);
    full.querySelector('.ui-text-switch__option--on').dataset.variant = 'switch-on';
    full.querySelector('.ui-text-switch__option--off').dataset.variant = 'switch-off';
    const footer = document.getElementById('utility-modal-footer');
    if (footer) {
      window.EditorPage.mountFooter(footer, {
        resetLabel: 'Reset', status: 'Saved to your account', canSave: false,
        secondary: { label: 'Cancel', action() {} }, primary: { label: 'Save', action() {} },
      });
      for (const button of footer.querySelectorAll('[data-editor-footer-action]')) button.dataset.variant = `footer-${button.dataset.editorFooterAction}`;
    }
  }, variants);
}

// The label's glyph box and the button's content box, in CSS pixels.
function measureAll() {
  const capHeight = (element) => {
    const probe = document.createElement('span');
    probe.style.cssText = 'position:absolute;display:block;width:0;height:1cap;';
    element.append(probe);
    const height = probe.getBoundingClientRect().height;
    probe.remove();
    return height;
  };
  const results = [];
  for (const button of document.querySelectorAll('[data-variant]')) {
    if (button.hidden || !button.getClientRects().length) continue;
    const style = getComputedStyle(button);
    const box = button.getBoundingClientRect();
    const content = {
      top: box.top + parseFloat(style.borderTopWidth) + parseFloat(style.paddingTop),
      bottom: box.bottom - parseFloat(style.borderBottomWidth) - parseFloat(style.paddingBottom),
      left: box.left + parseFloat(style.borderLeftWidth) + parseFloat(style.paddingLeft),
      right: box.right - parseFloat(style.borderRightWidth) - parseFloat(style.paddingRight),
    };
    const walker = document.createTreeWalker(button, NodeFilter.SHOW_TEXT, { acceptNode: node => (node.data.trim() ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT) });
    const text = walker.nextNode();
    let glyph;
    if (text) {
      const range = document.createRange();
      range.selectNodeContents(text);
      const rect = range.getBoundingClientRect();
      const font = getComputedStyle(text.parentElement);
      const context = document.createElement('canvas').getContext('2d');
      context.font = `${font.fontStyle} ${font.fontWeight} ${font.fontSize} ${font.fontFamily}`;
      const metrics = context.measureText(text.data);
      // The Range rect spans the font's ascent and descent around the text's baseline.
      const baseline = rect.top + metrics.fontBoundingBoxAscent;
      glyph = { top: baseline - capHeight(text.parentElement), bottom: baseline, left: rect.left, right: rect.right };
    } else {
      const icon = button.querySelector('svg, .action-button__icon').getBoundingClientRect();
      glyph = { top: icon.top, bottom: icon.bottom, left: icon.left, right: icon.right };
    }
    const round = value => Math.round(value * 100) / 100;
    results.push({
      variant: button.dataset.variant,
      label: text ? text.data.trim() : '(icon)',
      busy: button.getAttribute('aria-busy') === 'true',
      top: round(glyph.top - content.top), bottom: round(content.bottom - glyph.bottom),
      left: round(glyph.left - content.left), right: round(content.right - glyph.right),
    });
  }
  return results;
}

for (const host of hosts) {
  for (const theme of themes) {
    test(`${host.name} (${theme}): every Button label and icon sits in the middle of its button`, async ({ page }) => {
      await page.setViewportSize({ width: 900, height: 420 });
      await mountHost(page, host, theme);
      const measured = await page.evaluate(measureAll);      const expected = 18 +(host.name === 'settings' ? 3 : 0);
      expect(measured.map(item => item.variant).length, 'every variant is rendered and visible').toBe(expected);
      for (const item of measured) {
        const where = `${host.name} ${theme} ${item.variant} "${item.label}" top ${item.top} bottom ${item.bottom} left ${item.left} right ${item.right}`;
        expect.soft(Math.abs(item.top - item.bottom), `${where}: vertically centred`).toBeLessThanOrEqual(1);
        // A busy button's spinner stands before its label, so only its height is centred.
        if (!item.busy) expect.soft(Math.abs(item.left - item.right), `${where}: horizontally centred`).toBeLessThanOrEqual(1);
      }
      await expect(page.locator('body')).toHaveScreenshot(`button-label-centering-${host.name}-${theme}.png`, { animations: 'disabled', caret: 'hide' });
    });
  }
}

// The Text Switch as drawn: its unselected word, the track behind it, and what the switch lies on.
async function switchColours(page) {
  const places = await page.evaluate(() => {
    const option = document.querySelector('.ui-text-switch--full .ui-text-switch__option--off').getBoundingClientRect();
    const track = document.querySelector('.ui-text-switch--full').getBoundingClientRect();
    // Between the two options, and just under the switch.
    return [{ x: option.left - 2, y: track.top + track.height / 2 }, { x: track.left + track.width / 2, y: track.bottom + 3 }];
  });
  const picture = (await page.screenshot({ animations: 'disabled' })).toString('base64');
  return page.evaluate(async ([held, [track, ground]]) => {
    const drawing = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
    const shown = () => `#${[...drawing.getImageData(0, 0, 1, 1).data].slice(0, 3).map(value => value.toString(16).padStart(2, '0')).join('')}`;
    const image = await createImageBitmap(new Blob([Uint8Array.from(atob(held), letter => letter.charCodeAt(0))]));
    const at = ({ x, y }) => { drawing.drawImage(image, -Math.floor(x), -Math.floor(y)); return shown(); };
    const word = (selector) => {
      drawing.fillStyle = getComputedStyle(document.querySelector(selector)).color;
      drawing.fillRect(0, 0, 1, 1);
      return shown();
    };
    return { track: at(track), ground: at(ground), off: word('.ui-text-switch__option--off'), compactOff: word('.ui-text-switch--compact') };
  }, [picture, [places[0], places[1]]]);
}

test('the unselected word of a text switch is readable in every light palette, on a page, in a dialog and on a phone', async ({ page }) => {
  const settings = hosts.find(host => host.name === 'settings');
  const places = [hosts.find(host => host.name === 'log-history'), settings, {
    ...settings,
    name: 'phone page',
    size: { width: 390, height: 844 },
    // As the app hosts it: on a phone Settings is a page in the page outlet, with no dialog backdrop.
    open: `<main class="shell-main-surface has-mobile-page"><div class="mobile-page-outlet">${settings.open.replace('class="utility-modal"', 'class="utility-modal is-mobile-page"')}`,
    close: `${settings.close}</div></main>`,
  }];
  const light = palettes.filter(palette => resolveAppearance({ palette_id: palette.id, panel_index: 0 }).mode === 'light');
  expect(light.length, 'the light palettes').toBe(5);
  for (const host of places) {
    await page.setViewportSize(host.size || { width: 900, height: 420 });
    await mountHost(page, host, 'light');
    await page.evaluate(() => window.ButtonComponent.syncTextSwitch(document.querySelector('.ui-text-switch--compact'), false));
    for (const palette of light) {
      await applyFixtureAppearance(page, { palette_id: palette.id, panel_index: 0 });
      await expect(page.locator('.ui-text-switch--full')).toBeInViewport({ ratio: 1 });
      const drawn = await switchColours(page);
      const where = `${palette.id}, ${host.name}: ${JSON.stringify(drawn)}`;
      expect.soft(contrastRatio(drawn.off, drawn.track), `${where}: Off on its track`).toBeGreaterThanOrEqual(4.5);
      expect.soft(contrastRatio(drawn.compactOff, drawn.ground), `${where}: the one-button switch's Off`).toBeGreaterThanOrEqual(4.5);
      expect.soft(contrastRatio(drawn.track, drawn.ground), `${where}: the track stands out from what it lies on`).toBeGreaterThanOrEqual(1.1);
    }
  }
});
