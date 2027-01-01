const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { applyFixtureAppearance } = require('./appearanceFixture');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const STYLES = ['runtime/base-layout.css', 'button-component.css', 'runtime/utilities.css', 'runtime/non-album-and-player.css', 'gallery-main.css', 'appearance-backgrounds.css', 'mobile-layout.css'];
const SCRIPTS = ['runtime/markup-format-helpers.js', 'runtime/response-state-helpers.js', 'runtime/gallery-main-components.js', 'button-component.js', 'path-input.js', 'runtime/utility-list-builders.js', 'runtime/library-settings.js', 'runtime/foobar-source.js'];
// Each tab opens with its first section heading; the tab name is never a separate title line.
const TABS = {
  // Move policy, Library data corrections and Convert rare lossless formats to are regular sections, in that order.
  library: { headings: ['Library', 'Move policy', 'Library data corrections', 'Convert rare lossless formats to'], labels: ['Main Library', 'Hoard', 'New Arrivals'] },
  lastfm: { headings: ['Scrobbling', 'Playback statistics', 'Listening history and loved songs'], labels: [] },
  foobar: { headings: ['Foobar2000', 'Setup'], labels: [] },
  local_playlist_import: { headings: ['Import Local Playlist'], labels: [] },
};
const LIBRARY_COPY = ['Folders for the music you will never listen to. Probably.', 'New Releases folders.'];
const TYPE_PROPERTIES = ['fontFamily', 'fontSize', 'fontWeight', 'letterSpacing', 'textTransform', 'color'];

async function mountIntegrations(page, width, palette) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent(`<div class="utility-modal" id="utility-modal" data-active-tab="integrations"><div class="utility-modal-dialog">
    <section class="utility-detail" id="detail" style="width:100%;box-sizing:border-box"></section>
    <span class="utility-detail-section-title" id="pf-title">Duplicate files</span><span class="gallery-divider__line" id="gallery-line"></span>
    <div id="gallery-group" style="width:300px"><div class="artist-subsection-label" id="gallery-label"><span>Studio Albums</span><span class="gallery-divider__line"></span><span>3 albums</span></div></div>
    <span id="token-probe" style="color:var(--subsection-label-color)">token</span>
  </div></div>`);
  for (const name of STYLES) await page.addStyleTag({ path: path.join(staticRoot, 'css', name) });
  await page.evaluate(() => {
    window.state = { utility: {
      integrationDrafts: {}, lastfmScrobbles: { summary: { scrobbled: 12, pending: 3, lastfm_total: 40, can_submit: true } },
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

// Reads the detail's headings and subsection labels, the PF/gallery references and any leftover one-sided rules.
function measure(page) {
  return page.evaluate((properties) => {
    const pick = (element) => Object.fromEntries(properties.map(name => [name, getComputedStyle(element)[name]]));
    const detail = document.getElementById('detail');
    const detailBox = detail.getBoundingClientRect();
    const detailStyle = getComputedStyle(detail);
    const contentLeft = detailBox.left + detail.clientLeft + parseFloat(detailStyle.paddingLeft);
    const contentRight = detailBox.left + detail.clientLeft + detail.clientWidth - parseFloat(detailStyle.paddingRight);
    const describe = (heading) => {
      const title = Array.from(heading.querySelectorAll('*')).find(element => element.children.length === 0 && element.textContent.trim()) || heading;
      const line = heading.lastElementChild && heading.lastElementChild !== title ? heading.lastElementChild : null;
      const titleBox = title.getBoundingClientRect();
      const lineBox = line?.getBoundingClientRect();
      return {
        text: heading.textContent.trim(), style: pick(title), visibleText: title.innerText.trim(), left: heading.getBoundingClientRect().left,
        titleBox: { left: titleBox.left, right: titleBox.right, top: titleBox.top, bottom: titleBox.bottom },
        line: line && { left: lineBox.left, right: lineBox.right, height: lineBox.height, middle: lineBox.top + lineBox.height / 2, background: getComputedStyle(line).backgroundColor },
      };
    };
    const plainRules = Array.from(detail.querySelectorAll('*')).filter((element) => {
      if (element.matches('hr, .utility-divider')) return true;
      const style = getComputedStyle(element);
      const side = edge => parseFloat(style[`border${edge}Width`]) > 0 && style[`border${edge}Style`] !== 'none';
      return (side('Top') || side('Bottom')) && !side('Left') && !side('Right');
    }).map(element => element.outerHTML.slice(0, 120));
    const firstHeading = detail.querySelector('h4');
    const galleryLabel = document.getElementById('gallery-label');
    const lastfmIdentity = detail.querySelector('.settings-lastfm-identity');
    const scrobbled = detail.querySelector('[data-lastfm-scrobbled]');
    return {
      contentLeft, contentRight, plainRules,
      headings: Array.from(detail.querySelectorAll('h4')).map(describe),
      labels: Array.from(detail.querySelectorAll('h5')).map(describe),
      titleLines: detail.querySelectorAll('h1, h2, h3').length,
      subsectionRows: Array.from(detail.querySelectorAll('.library-settings-section-heading')).filter(row => row.querySelector('[data-add-library-root]')).map((row) => {
        const labelElement = row.querySelector('h5') || row.closest('section').querySelector('h5');
        const label = labelElement.getBoundingClientRect();
        const button = row.querySelector('[data-add-library-root]').getBoundingClientRect();
        const description = row.nextElementSibling?.matches('.library-settings-section-description') ? row.nextElementSibling.getBoundingClientRect() : null;
        return { label: labelElement.textContent.trim(), nameInRow: row.contains(labelElement), labelMiddle: label.top + label.height / 2, labelRight: label.right,
          buttonMiddle: button.top + button.height / 2, buttonLeft: button.left, headingTop: row.getBoundingClientRect().top, headingBottom: row.getBoundingClientRect().bottom, descriptionTop: description ? description.top : null };
      }),
      opensWithHeading: Boolean(firstHeading) && detail.textContent.trim().startsWith(firstHeading.textContent.trim()),
      text: detail.textContent.replace(/\s+/g, ' '),
      lastfm: lastfmIdentity && {
        text: lastfmIdentity.textContent.replace(/\s+/g, ' ').trim(),
        inFirstSection: firstHeading.closest('section')?.contains(lastfmIdentity) === true,
        top: lastfmIdentity.getBoundingClientRect().top,
        bottom: lastfmIdentity.getBoundingClientRect().bottom,
        headingBottom: firstHeading.getBoundingClientRect().bottom,
        scrobbledTop: scrobbled?.getBoundingClientRect().top,
      },
      pf: pick(document.getElementById('pf-title')),
      gallery: { style: pick(galleryLabel.firstElementChild), indent: galleryLabel.getBoundingClientRect().left - galleryLabel.parentElement.getBoundingClientRect().left },
      token: getComputedStyle(document.getElementById('token-probe')).color,
      galleryLine: getComputedStyle(document.getElementById('gallery-line')).backgroundColor,
      overflow: detail.scrollWidth - detail.clientWidth,
    };
  }, TYPE_PROPERTIES);
}

function expectRuleToBodyEdge(result, key, heading) {
  expect(heading.line, `${key} ${heading.text} divider`).not.toBeNull();
  expect(heading.line.height, `${key} ${heading.text} divider thickness`).toBeCloseTo(1, 0);
  expect(heading.line.background, `${key} ${heading.text} divider colour`).toBe(result.galleryLine);
  expect(heading.line.left, `${key} ${heading.text} divider follows the title`).toBeGreaterThan(heading.titleBox.right);
  expect(heading.line.middle, `${key} ${heading.text} divider shares the title line`).toBeGreaterThan(heading.titleBox.top);
  expect(heading.line.middle, `${key} ${heading.text} divider shares the title line`).toBeLessThan(heading.titleBox.bottom);
  expect(Math.abs(heading.line.right - result.contentRight), `${key} ${heading.text} divider reaches the body edge`).toBeLessThanOrEqual(1);
}

for (const [label, width] of [['desktop', 1000], ['phone', 375]]) {
  for (const palette of ['steelblue', 'paper']) {
    test(`Integrations sections use PF-style titles with a gallery divider to the body edge (${label}, ${palette})`, async ({ page }) => {
      await mountIntegrations(page, width, palette);
      for (const [key, expected] of Object.entries(TABS)) {
        await renderTab(page, key);
        const result = await measure(page);
        expect(result.headings.map(heading => heading.text), key).toEqual(expected.headings);
        expect(result.titleLines, `${key} has no tab title line besides its headings`).toBe(0);
        expect(result.opensWithHeading, `${key} opens with its first section heading`).toBe(true);
        expect(result.plainRules, `${key} keeps no standalone plain divider`).toEqual([]);
        expect(result.overflow, `${key} does not scroll sideways`).toBeLessThanOrEqual(1);
        for (const heading of result.headings) {
          expect(heading.style, `${key} ${heading.text} typography`).toEqual(result.pf);
          expect(heading.visibleText, `${key} ${heading.text} renders in capitals`).toBe(heading.text.toUpperCase());
          expect(Math.abs(heading.left - result.contentLeft), `${key} ${heading.text} starts at the body edge`).toBeLessThanOrEqual(1);
          expectRuleToBodyEdge(result, key, heading);
        }
        expect(result.labels.map(item => item.text), `${key} subsection labels`).toEqual(expected.labels);
        expect(result.gallery.indent, 'gallery release-type labels are indented').toBeGreaterThan(0);
        for (const item of result.labels) {
          expect(item.style, `${key} ${item.text} uses the gallery release-type label style`).toEqual(result.gallery.style);
          expect(item.style.color, `${key} ${item.text} uses the shared golden token`).toBe(result.token);
          expect(item.visibleText, `${key} ${item.text} renders in capitals`).toBe(item.text.toUpperCase());
          // Owner (11-29): Settings subsection labels start at the body edge, not indented.
          expect(Math.abs(item.left - result.contentLeft), `${key} ${item.text} has no indent`).toBeLessThanOrEqual(1);
          // Owner (11-29): a Settings subsection label is its name only, with no divider.
          expect(item.line, `${key} ${item.text} has no divider`).toBeNull();
        }
        if (key === 'library') {
          const gap = result.subsectionRows[0].headingTop - result.headings[0].titleBox.bottom;
          expect(gap, 'the MAIN LIBRARY row sits close under LIBRARY').toBeLessThanOrEqual(6);
          // Owner (11-29): "Add path" shares the subsection name's line; the description sits right under the name.
          for (const row of result.subsectionRows) {
            expect(row.nameInRow, `${row.label} Add path shares a row with the name`).toBe(true);
            expect(Math.abs(row.buttonMiddle - row.labelMiddle), `${row.label} Add path on the name's line`).toBeLessThanOrEqual(2);
            expect(row.buttonLeft, `${row.label} Add path right of the name`).toBeGreaterThan(row.labelRight);
            if (row.descriptionTop !== null) expect(row.descriptionTop - row.headingBottom, `${row.label} description close under the name`).toBeLessThanOrEqual(4);
          }
          expect(result.subsectionRows.map(row => row.label), 'root subsections').toEqual(['Main Library', 'Hoard', 'New Arrivals']);
        }
        if (key === 'library') for (const copy of LIBRARY_COPY) expect(result.text, `library copy ${copy}`).toContain(copy);
        if (key === 'lastfm') {
          expect(result.lastfm, 'Last.FM status line').not.toBeNull();
          expect(result.lastfm.text.replace(/\s/g, ''), 'Last.FM status line').toBe('Last.FM✓Connected');
          expect(result.lastfm.inFirstSection, 'Last.FM status belongs to Scrobbling').toBe(true);
          expect(result.lastfm.top, 'Last.FM status sits under the Scrobbling heading').toBeGreaterThanOrEqual(result.lastfm.headingBottom);
          expect(result.lastfm.bottom, 'Last.FM status is the first line, above Scrobbled').toBeLessThanOrEqual(result.lastfm.scrobbledTop);
        }
      }
    });
  }
}

// Gold subsection labels (Settings and gallery release-type groups) stay readable on light surfaces.
test('subsection label gold keeps 4.5:1 on light Settings and gallery surfaces and is unchanged in dark', async ({ page }) => {
  const { contrastRatio } = require('../../music_app/static/js/appearance-backgrounds.js');
  await mountIntegrations(page, 1000, 'steelblue');
  await page.evaluate(() => {
    document.body.insertAdjacentHTML('beforeend', '<main class="shell-main-surface" id="gallery-surface" style="background:var(--app-surface);color-scheme:inherit"><div class="artist-subsection-label" id="gallery-main-label"><span>Studio Split</span><span class="gallery-divider__line"></span><span>2 albums</span></div></main>');
  });
  await renderTab(page, 'library');
  const read = () => page.evaluate(() => {
    const hex = (rgb) => '#' + rgb.match(/\d+/g).slice(0, 3).map(v => Number(v).toString(16).padStart(2, '0')).join('');
    return {
      settings: hex(getComputedStyle(document.querySelector('#detail .subsection-label')).color),
      dialog: hex(getComputedStyle(document.querySelector('.utility-modal-dialog')).backgroundColor),
      gallery: hex(getComputedStyle(document.getElementById('gallery-main-label')).color),
      surface: hex(getComputedStyle(document.getElementById('gallery-surface')).backgroundColor),
    };
  });
  const dark = await read();
  expect(dark.settings, 'dark Settings gold is unchanged').toBe('#d6c8ab');
  expect(dark.gallery, 'dark gallery gold is unchanged').toBe('#d6c8ab');
  for (const palette of ['paper', 'powderblue', 'silver', 'coollight', 'parchment-pine']) {
    for (const panelIndex of [0, 1, 2]) {
      await applyFixtureAppearance(page, { palette_id: palette, panel_index: panelIndex });
      const colors = await read();
      expect(contrastRatio(colors.settings, colors.dialog), `${palette}/${panelIndex} Settings label ${colors.settings} on ${colors.dialog}`).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(colors.gallery, colors.surface), `${palette}/${panelIndex} gallery label ${colors.gallery} on ${colors.surface}`).toBeGreaterThanOrEqual(4.5);
    }
  }
});

for (const width of [1100, 390]) {
  test(`a long library path stays inside its closed destination dropdown at ${width}px`, async ({ page }) => {
    await mountIntegrations(page, width, 'midnight');
    const longPath = `D:/${'a-long-library-folder-name/'.repeat(8)}media`;
    await page.evaluate((path) => {
      const owner = window.state.utility.librarySettings;
      owner.settings.main_library_roots = [{ id: 'm1', path }, { id: 'm2', path: 'Music' }];
      owner.moveAutomationDraft = { preferred_main_write_root: true };
    }, longPath);
    await renderTab(page, 'library');
    const trigger = page.getByRole('button', { name: 'Library destination', exact: true });
    await expect(trigger).toHaveText(longPath);
    const seen = await trigger.evaluate((button) => {
      const label = button.querySelector('.ui-button__content');
      const style = getComputedStyle(label);
      return { button: button.getBoundingClientRect().right, label: label.getBoundingClientRect().right,
        longer: label.scrollWidth > label.clientWidth, x: style.overflowX, y: style.overflowY, end: style.textOverflow };
    });
    expect(seen.label, 'the path ends before the button does').toBeLessThan(seen.button);
    expect(seen).toMatchObject({ longer: true, x: 'clip', y: 'visible', end: 'ellipsis' });
  });
}

for (const width of [1100, 390]) {
  test(`A foobar2000 file is chosen in the computer's file window and read at once at ${width}px`, async ({ page }) => {
    await mountIntegrations(page, width, 'midnight');
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/bootstrap-utility-event-handlers.js') });
    await page.evaluate(() => {
      window.state.coverLookup = {};
      for (const name of ['closeTagEditorExceptionMenu', 'closeUtilityLoopSettingMenu']) window[name] = () => {};
      window.requests = [];
      const chosen = { phase: 'reading', can_manage: true, reading: true, zone: 'UTC',
        database: { name: 'metadb.sqlite', location: 'C:\\foobar\\metadb.sqlite', uploaded: false },
        progress: { step: 'database', processed: 1500, total: 3000 } };
      window.state.utility.foobarSource = { status: { phase: 'not_chosen', can_manage: true } };
      window.fetch = async (url, options = {}) => {
        window.requests.push([options.method || 'GET', url]);
        return Response.json(url.endsWith('/locate') ? { ok: true, location: 'C:\\foobar\\metadb.sqlite' } : { ok: true, ...chosen });
      };
      document.addEventListener('click', event => window.handleUtilityBootstrapClick(event));
    });
    await renderTab(page, 'foobar');
    const [window_] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: 'Choose the database file' }).click(),
    ]);
    expect(window_.isMultiple()).toBe(true);
    await window_.setFiles({ name: 'metadb.sqlite', mimeType: 'application/octet-stream', buffer: Buffer.from('songs') });
    await expect(page.getByRole('textbox', { name: 'Database' })).toHaveValue('C:\\foobar\\metadb.sqlite');
    await expect(page.getByRole('textbox', { name: 'Playback statistics' })).toBeVisible();
    const step = page.locator('.foobar-step[aria-current="step"]');
    await expect(step).toContainText('Reading the database');
    await expect(step).toContainText('1,500 of 3,000 records');
    expect(await page.evaluate(() => window.requests.slice(0, 2))).toEqual([
      ['POST', '/utilities/integrations/foobar/source/locate'], ['POST', '/utilities/integrations/foobar/source']]);
    // Progress is below the files and above the setup instructions.
    const top = async locator => (await locator.boundingBox()).y;
    const [files, progress, setup] = [await top(page.locator('[data-foobar-file="statistics"]')), await top(step), await top(page.getByRole('button', { name: /Setup instructions/ }))];
    expect(files < progress && progress < setup).toBe(true);
    // The instructions are opened by the shared text link: hovering it fills nothing, on the link or on its line.
    const instructions = page.getByRole('button', { name: /Setup instructions/ });
    await expect(instructions).toHaveClass(/ui-text-link/);
    await instructions.hover();
    expect(await instructions.evaluate(link => [link, link.closest('.foobar-guide-row')].map(node => getComputedStyle(node).backgroundColor)))
      .toEqual(['rgba(0, 0, 0, 0)', 'rgba(0, 0, 0, 0)']);
    // The path fields stay open while the source is managed: a path or a network share can be typed at any time.
    await expect(page.getByRole('textbox', { name: 'Database' })).toBeEnabled();
    await expect(page.getByRole('textbox', { name: 'Playback statistics' })).toBeEnabled();
    const box = page.locator('.ui-checkbox');
    expect(await box.evaluate(item => getComputedStyle(item).cursor)).toBe('default');
    expect(await page.locator('#detail').evaluate(detail => detail.scrollWidth - detail.clientWidth)).toBeLessThanOrEqual(1);
  });
}
