const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Owner (2026-12-09): Integrations > Library uses Appearance's footer, always on screen; buttons the two pages
// share keep one label and place ("Save library settings" is "Save"), and a button a page lacks is not rendered.
const staticRoot = path.resolve(__dirname, '../../music_app/static');
const settingsUrl = 'http://settings-footer-component.test/settings';
const STYLES = ['runtime/base-layout.css', 'button-component.css', 'navigation-tree.css', 'runtime/utilities.css',
  'runtime/non-album-and-player.css', 'runtime/shell-persistent-player.css', 'gallery-main.css', 'appearance-backgrounds.css'];
const SCRIPTS = ['button-component.js', 'runtime/alert-components.js', 'editor-page.js', 'path-input.js',
  'appearance-palettes.js', 'appearance-device-profiles.js', 'appearance-backgrounds.js',
  'runtime/markup-format-helpers.js', 'runtime/response-state-helpers.js', 'runtime/gallery-main-components.js',
  'runtime/utility-list-builders.js', 'runtime/library-settings.js', 'runtime/utility-renderers-and-actions.js'];
const appearance = {
  revision: 7, main_surface_color: null, panel_background_color: null,
  palette_id: 'steelblue', panel_index: 0, player_override: null,
  compact_player_style: 'docked', album_details_layout: 'classic_bar',
  album_playing_row_animation: 'enabled', alert_family: 'ember',
  interaction_overrides: { item_hover: null, item_selected: null, button_hover_background: null, button_pressed: null,
    item_outline: { source: 'automatic', color: null } },
  selection_accent: { enabled: true, color: '#34CA78' },
  player_style_override: null, player_recent_sets: [],
};
const roots = prefix => Array.from({ length: 4 }, (_, index) => ({ id: `${prefix}-${index + 1}`, path: `D:/Music/${prefix}/${index + 1}` }));

async function openSettings(page, tab) {
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.route(settingsUrl, route => route.fulfill({ contentType: 'text/html', body: `<!doctype html><html><head></head><body>
    <script id="appearance-bootstrap" type="application/json">${JSON.stringify(appearance)}</script>
    <div class="utility-modal" id="utility-modal" data-active-tab="${tab}"><div class="utility-modal-dialog" role="dialog" aria-label="Settings">
      <div class="utility-modal-header"><div class="utility-modal-tabs" role="tablist"><button class="utility-tab is-active" type="button">${tab}</button></div></div>
      <div class="utility-modal-body"><aside class="utility-sidebar"><div class="utility-list" id="utility-problematic-list"></div></aside>
        <section class="utility-detail" id="utility-problematic-detail"></section></div>
      <div class="utility-modal-footer" id="utility-modal-footer" hidden></div>
    </div></div></body></html>` }));
  await page.route('**/account/appearance', route => route.fulfill({ json: { ...appearance, csrf_token: 'component-token' } }));
  await page.goto(settingsUrl);
  for (const name of STYLES) await page.addStyleTag({ path: path.join(staticRoot, 'css', name) });
  await page.evaluate(() => {
    window.state = { utility: {
      activeTab: 'integrations', selectedIntegrationKey: 'library',
      librarySettings: { loaded: true, draft: null, error: '', saveBusy: false,
        allowedActions: { 'library.settings.manage': true, 'library.files.edit_tags': true } },
    } };
    window.closeUtilityModal = () => {};
    window.buildOnPageAlertHtml = () => '';
  });
  await page.evaluate(settings => { window.state.utility.librarySettings.settings = settings; }, {
    main_library_roots: roots('main'), hoarding_library_roots: roots('hoard'), new_arrivals_roots: roots('new'),
    move_policy: {}, metadata_corrections: 'display_only',
  });
  for (const name of SCRIPTS) await page.addScriptTag({ path: path.join(staticRoot, 'js', name) });
  const detail = page.locator('#utility-problematic-detail');
  if (tab === 'appearance') {
    await page.evaluate(async () => {
      const instance = window.AlbumHavenAppearance.instance;
      if (!await instance.load()) throw new Error('Appearance must load.');
      instance.mount(document.getElementById('utility-problematic-detail'));
    });
  } else {
    await page.evaluate(() => {
      document.getElementById('utility-problematic-detail').innerHTML = window.buildUtilityIntegrationDetail({ key: 'library', title: 'Library' });
      window.syncLibrarySettingsFooter();
    });
  }
  await expect(detail).not.toBeEmpty();
  return { detail, footer: page.locator('#utility-modal-footer') };
}

// The footer's rendered buttons (in DOM order), whether or not the page currently shows them.
function renderedButtons(footer) {
  return footer.locator('button').evaluateAll(buttons => buttons.map(button => ({
    label: button.textContent.trim(), visible: button.getClientRects().length > 0,
  })));
}

async function expectFooterOnScreen(page, detail, footer) {
  const scrollable = await detail.evaluate(element => element.scrollHeight - element.clientHeight);
  expect(scrollable, 'the page content scrolls').toBeGreaterThan(100);
  for (const [name, fraction] of [['top', 0], ['middle', 0.5], ['end', 1]]) {
    await detail.evaluate((element, share) => { element.scrollTop = Math.round((element.scrollHeight - element.clientHeight) * share); }, fraction);
    await expect(footer, `footer at the ${name}`).toBeVisible();
    const box = await footer.boundingBox();
    const detailBox = await detail.boundingBox();
    const dialogBox = await page.locator('.utility-modal-dialog').boundingBox();
    const viewport = page.viewportSize();
    expect(box.y, `footer below the content at the ${name}`).toBeGreaterThanOrEqual(detailBox.y + detailBox.height - 1);
    expect(box.y + box.height, `footer inside the dialog at the ${name}`).toBeLessThanOrEqual(dialogBox.y + dialogBox.height + 1);
    expect(box.y + box.height, `footer inside the viewport at the ${name}`).toBeLessThanOrEqual(viewport.height);
    const save = footer.getByRole('button', { name: 'Save', exact: true });
    await expect(save, `Save on screen at the ${name}`).toBeInViewport();
  }
}

test('Appearance and Integrations > Library share one always-visible footer with the same Save', async ({ page }) => {
  const appearance = await openSettings(page, 'appearance');
  await expectFooterOnScreen(page, appearance.detail, appearance.footer);
  const appearanceButtons = await renderedButtons(appearance.footer);
  const appearanceSave = await appearance.footer.getByRole('button', { name: 'Save', exact: true }).boundingBox();

  const library = await openSettings(page, 'integrations');
  await expectFooterOnScreen(page, library.detail, library.footer);
  const libraryButtons = await renderedButtons(library.footer);
  const librarySave = await library.footer.getByRole('button', { name: 'Save', exact: true }).boundingBox();

  // Library offers Refresh and Save; it has no Reset, Try again or Cancel, so none is rendered.
  expect(libraryButtons).toEqual([{ label: 'Refresh', visible: true }, { label: 'Save', visible: true }]);
  // Appearance renders Reset, its load-failure Try again (shown only after a failed load), Cancel and Save, and no Refresh.
  expect(appearanceButtons.map(button => button.label)).toEqual(['Reset Main elements', 'Try again', 'Cancel', 'Save']);
  const common = libraryButtons.map(button => button.label).filter(label => appearanceButtons.some(button => button.label === label));
  expect(common).toEqual(['Save']);
  expect(Math.abs(librarySave.x + librarySave.width - (appearanceSave.x + appearanceSave.width)), 'Save keeps its place').toBeLessThanOrEqual(1);
  expect(Math.abs(librarySave.y - appearanceSave.y), 'Save keeps its row').toBeLessThanOrEqual(1);

  // The page's actions live only in the footer, not at the end of the scrolled content.
  await expect(library.detail.getByRole('button', { name: /^(Save|Refresh|Save library settings)$/ })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Save library settings' })).toHaveCount(0);
});
