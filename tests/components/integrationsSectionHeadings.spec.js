const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { applyFixtureAppearance } = require('./appearanceFixture');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const STYLES = ['runtime/base-layout.css', 'button-component.css', 'runtime/utilities.css', 'gallery-main.css', 'appearance-backgrounds.css', 'mobile-layout.css'];
const SCRIPTS = ['runtime/markup-format-helpers.js', 'runtime/response-state-helpers.js', 'runtime/gallery-main-components.js', 'button-component.js', 'path-input.js', 'runtime/utility-list-builders.js', 'runtime/library-settings.js'];
const TABS = {
  library: ['Main Library', 'Hoard', 'New Arrivals', 'Move policy', 'Library Data Corrections', 'Album ratings'],
  lastfm: ['Scrobbling', 'Playback statistics'],
  foobar: ['Database', 'Import playback history', 'Setup'],
  local_playlist_import: [],
};
const TYPE_PROPERTIES = ['fontFamily', 'fontSize', 'fontWeight', 'letterSpacing', 'textTransform', 'color'];

async function mountIntegrations(page, width, palette) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent(`<div class="utility-modal" id="utility-modal" data-active-tab="integrations"><div class="utility-modal-dialog">
    <section class="utility-detail" id="detail" style="width:100%;box-sizing:border-box"></section>
    <span class="utility-detail-section-title" id="pf-title">Duplicate files</span><span class="gallery-divider__line" id="gallery-line"></span>
  </div></div>`);
  for (const name of STYLES) await page.addStyleTag({ path: path.join(staticRoot, 'css', name) });
  await page.evaluate(() => {
    window.state = { utility: {
      foobarFormat: 'Playback Statistics XML', integrationDrafts: {}, lastfmScrobbles: { summary: { scrobbled: 12, pending: 3, lastfm_total: 40, can_submit: true } },
      librarySettings: { loaded: true, settings: { main_library_roots: [{ id: 'm1', path: 'Music' }] }, draft: null, error: '', allowedActions: { 'library.settings.manage': true } },
    } };
    window.getDetectedBrowserTimeZone = () => 'UTC';
    window.getSupportedBrowserTimeZones = () => ['UTC'];
    window.buildOnPageAlertHtml = () => '';
  });
  for (const name of SCRIPTS) await page.addScriptTag({ path: path.join(staticRoot, 'js', name) });
  await applyFixtureAppearance(page, { palette_id: palette, panel_index: 0 });
}

async function renderTab(page, key) {
  await page.evaluate((integrationKey) => {
    const items = {
      library: { key: 'library', title: 'Library' },
      lastfm: { key: 'lastfm', title: 'Last.FM', api_configured: true, connected: true, username: 'listener', playback_statistics: { local_playcount: 7, total_listening_seconds: 3720 } },
      foobar: { key: 'foobar', title: 'Foobar2000' },
      local_playlist_import: { key: 'local_playlist_import', title: 'Import Local Playlist' },
    };
    document.getElementById('detail').innerHTML = window.buildUtilityIntegrationDetail(items[integrationKey]);
  }, key);
}

// Reads the detail's headings, the PF/gallery references and any leftover one-sided rules.
function measure(page) {
  return page.evaluate((properties) => {
    const pick = (element) => Object.fromEntries(properties.map(name => [name, getComputedStyle(element)[name]]));
    const detail = document.getElementById('detail');
    const detailBox = detail.getBoundingClientRect();
    const contentRight = detailBox.left + detail.clientLeft + detail.clientWidth - parseFloat(getComputedStyle(detail).paddingRight);
    const headings = Array.from(detail.querySelectorAll('h4')).map((heading) => {
      const title = Array.from(heading.querySelectorAll('*')).find(element => element.children.length === 0 && element.textContent.trim()) || heading;
      const line = heading.lastElementChild && heading.lastElementChild !== title ? heading.lastElementChild : null;
      const titleBox = title.getBoundingClientRect();
      const lineBox = line?.getBoundingClientRect();
      return {
        text: heading.textContent.trim(), style: pick(title), visibleText: title.innerText.trim(),
        titleBox: { left: titleBox.left, right: titleBox.right, top: titleBox.top, bottom: titleBox.bottom },
        line: line && { left: lineBox.left, right: lineBox.right, height: lineBox.height, middle: lineBox.top + lineBox.height / 2, background: getComputedStyle(line).backgroundColor },
      };
    });
    const plainRules = Array.from(detail.querySelectorAll('*')).filter((element) => {
      if (element.matches('hr, .utility-divider')) return true;
      const style = getComputedStyle(element);
      const side = edge => parseFloat(style[`border${edge}Width`]) > 0 && style[`border${edge}Style`] !== 'none';
      return (side('Top') || side('Bottom')) && !side('Left') && !side('Right');
    }).map(element => element.outerHTML.slice(0, 120));
    return {
      contentRight, headings, plainRules,
      pf: pick(document.getElementById('pf-title')),
      galleryLine: getComputedStyle(document.getElementById('gallery-line')).backgroundColor,
      overflow: detail.scrollWidth - detail.clientWidth,
    };
  }, TYPE_PROPERTIES);
}

for (const [label, width] of [['desktop', 1000], ['phone', 375]]) {
  for (const palette of ['steelblue', 'paper']) {
    test(`Integrations sections use PF-style titles with a gallery divider to the body edge (${label}, ${palette})`, async ({ page }) => {
      await mountIntegrations(page, width, palette);
      for (const [key, expected] of Object.entries(TABS)) {
        await renderTab(page, key);
        const result = await measure(page);
        expect(result.headings.map(heading => heading.text), key).toEqual(expected);
        expect(result.plainRules, `${key} keeps no standalone plain divider`).toEqual([]);
        expect(result.overflow, `${key} does not scroll sideways`).toBeLessThanOrEqual(1);
        for (const heading of result.headings) {
          expect(heading.style, `${key} ${heading.text} typography`).toEqual(result.pf);
          expect(heading.visibleText, `${key} ${heading.text} renders in capitals`).toBe(heading.text.toUpperCase());
          expect(heading.line, `${key} ${heading.text} divider`).not.toBeNull();
          expect(heading.line.height, `${key} ${heading.text} divider thickness`).toBeCloseTo(1, 0);
          expect(heading.line.background, `${key} ${heading.text} divider colour`).toBe(result.galleryLine);
          expect(heading.line.left, `${key} ${heading.text} divider follows the title`).toBeGreaterThan(heading.titleBox.right);
          expect(heading.line.middle, `${key} ${heading.text} divider shares the title line`).toBeGreaterThan(heading.titleBox.top);
          expect(heading.line.middle, `${key} ${heading.text} divider shares the title line`).toBeLessThan(heading.titleBox.bottom);
          expect(Math.abs(heading.line.right - result.contentRight), `${key} ${heading.text} divider reaches the body edge`).toBeLessThanOrEqual(1);
        }
      }
    });
  }
}
