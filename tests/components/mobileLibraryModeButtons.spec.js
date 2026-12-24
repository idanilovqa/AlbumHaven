const { test, expect } = require('./sdk');

// Owner (11-08): in the mobile library drawer the selected mode is drawn selected and the other stays an icon button
// with its icon (owner 11-09: the unselected button showed no icon at all). The #159 merge kept the follow-on's side
// panel (owner 2026-12-06, 43c09cd6c): the modes are the view rail's Artists and Custom Collections buttons, whose
// tree holds Loose Tracks. The rail is the app's own, opened as the mobile drawer.
for (const selected of ['artists', 'custom-collections']) {
  test(`mobile library drawer expands only the selected mode (${selected === 'artists' ? 'artists' : 'collections'})`, async ({ mount }) => {
    const { page } = await mount('NavigationTree', {
      fixture: 'NavigationTree/rail', viewport: 'phone', backend: b => b.get('/api/account/appearance/selection-accent').json({}),
    });
    await page.locator('#shell-navigation-rail').evaluate((rail, mode) => {
      rail.hidden = false;
      rail.classList.add('is-mobile-drawer', 'is-mobile-drawer-open');
      for (const button of rail.querySelectorAll('.library-navigation-mode-rail [data-library-navigation-mode]')) {
        const pressed = button.dataset.libraryNavigationMode === mode;
        button.classList.toggle('is-active', pressed);
        button.setAttribute('aria-pressed', String(pressed));
      }
    }, selected);
    // .action-button eases its background: read the colours the drawer settles on, not one caught mid-transition.
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished)));
    const buttons = await page.locator('.library-navigation-mode-rail [data-library-navigation-mode]').evaluateAll((nodes) => nodes.map((node) => {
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
