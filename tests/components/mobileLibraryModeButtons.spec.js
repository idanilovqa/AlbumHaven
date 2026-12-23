const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { renderActionButton } = require(path.join(__dirname, '..', '..', 'music_app/static/js/button-component.js'));

// Owner (11-08): in the mobile library drawer the selected mode is drawn selected and the other stays an icon button
// with its icon (owner 11-09: the unselected button showed no icon at all). The #159 merge kept the follow-on's side
// panel (owner 2026-12-06, 43c09cd6c): the modes are the view rail's Artists and Custom Collections buttons, whose
// tree holds Loose Tracks. Markup mirrors index.html's .library-navigation-mode-rail.
const root = path.join(__dirname, '..', '..');
const icon = '<svg class="action-button__icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 18V5l11-2v13"/></svg>';
const mode = (label, value, pressed) => renderActionButton({
  ariaLabel: label, title: label, presentation: 'bare',
  className: `library-navigation-mode-action${pressed ? ' is-active' : ''}`,
  attributes: { 'aria-pressed': String(pressed), 'data-library-navigation-mode': value },
}).replace('<span class="action-button__icon" aria-hidden="true"></span>', icon);

for (const selected of ['artists', 'custom-collections']) {
  test(`mobile library drawer expands only the selected mode (${selected === 'artists' ? 'artists' : 'collections'})`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.setContent(`<!doctype html><html><body><div class="shell-layout"><aside class="sidebar shell-navigation-rail is-mobile-drawer is-mobile-drawer-open" id="shell-navigation-rail"><div id="artist-tree-expanded">
      <div class="sidebar-top shell-navigation-rail-header"><h2 id="library-navigation-heading">${selected === 'artists' ? 'Artists' : 'Custom Collections'}</h2></div>
      <div class="library-navigation-body navigation-tree-shell">
        <nav class="library-navigation-mode-rail navigation-tree-mode-bar" aria-label="Library views">${mode('Artists', 'artists', selected === 'artists')}${mode('Custom Collections', 'custom-collections', selected === 'custom-collections')}</nav>
        <div class="artist-list navigation-tree" id="sidebar-list" data-navigation-tree="${selected}"></div>
      </div>
    </div></aside></div></body></html>`);
    for (const file of ['base.css', 'runtime/base-layout.css', 'app-chrome.css', 'button-component.css', 'navigation-tree.css', 'mobile-layout.css']) {
      await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
    }
    // Each added sheet restyles the buttons, and .action-button eases its background over 150 ms: read the colours
    // the drawer settles on, not one caught mid-transition.
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished)));
    const buttons = await page.locator('[data-library-navigation-mode]').evaluateAll((nodes) => nodes.map((node) => {
      const svg = node.querySelector('svg');
      const box = node.getBoundingClientRect();
      return {
        mode: node.dataset.libraryNavigationMode,
        pressed: node.getAttribute('aria-pressed'),
        width: box.width,
        height: box.height,
        visible: node.checkVisibility({ visibilityProperty: true, opacityProperty: true }),
        iconShown: svg.checkVisibility({ visibilityProperty: true }) && svg.getBoundingClientRect().width >= 18,
        background: getComputedStyle(node).backgroundColor,
        name: node.getAttribute('aria-label'),
      };
    }));
    expect(buttons.map((button) => button.mode)).toEqual(['artists', 'custom-collections']);
    const active = buttons.find((button) => button.mode === selected);
    const inactive = buttons.find((button) => button.mode !== selected);
    for (const button of buttons) {
      expect(button.visible, button.mode).toBe(true);
      expect(button.iconShown, button.mode).toBe(true);
      expect(button.name).toBeTruthy();
      expect(button.width, button.mode).toBeGreaterThanOrEqual(36);
    }
    // Only the selected mode is drawn selected, not only announced.
    expect(active.pressed).toBe('true');
    expect(inactive.pressed).toBe('false');
    expect(active.background).not.toBe('rgba(0, 0, 0, 0)');
    expect(active.background).not.toBe(inactive.background);
  });
}
