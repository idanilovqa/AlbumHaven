import { expect } from '../helpers/clockExpect.js';
import { MobileLayoutPage } from './mobileLayoutPage.js';
import { UtilityAppearanceTab } from './utilityAppearanceTab.js';
import { waitForSettledMotion } from '../helpers/settledMotion.js';

// Runs in the page, on every gallery card at once (locator.evaluateAll finds the cards and calls this in the same
// step): the first card with a numeric rating, and that rating's text, read together. A card drawn again between
// two steps cannot leave the rating without its card (FTC-PHONE-FEEDBACK-037, PR Gates run 51674354272).
export function readFirstRatedCardPaint(cards) {
  for (const card of cards) {
    for (const row of card.querySelectorAll('.rating-row')) {
      const text = row.getAttribute('data-rating-value') === '0' ? null : row.querySelector('.rating-text');
      if (!text) continue;
      const style = getComputedStyle(text);
      return {
        ink: style.color,
        background: style.backgroundColor,
        width: text.getBoundingClientRect().width,
        parent: card.getBoundingClientRect().width,
      };
    }
  }
  return null;
}

/** Native phone interactions and read-only visual measurements for the feedback batch. */
export class MobilePolishPage extends MobileLayoutPage {
  constructor(page) {
    super(page);
    this.pinchHint = page.getByRole('status').filter({ hasText: 'Pinch with two fingers to resize covers' });
    this.pinchHintLights = this.pinchHint.locator('i');
    this.albumTypes = page.getByRole('button', { name: 'Album types', exact: true });
    this.mainGalleryBar = page.locator('[data-gallery-bar-instance="gallery"]');
    this.firstTrackTitle = this.albumRows.first().locator('.album-track-table__title');
    this.selectedCover = this.coverLookupPage.locator('.cover-lookup-art-card.is-active');
    this.accountHost = page.locator('[data-settings-host]:not([hidden])');
    this.accountBar = this.accountHost.locator('.page-gallery-bar');
    this.selectedSettingsSection = this.settingsDrawer.locator('.navigation-tree-item.is-selected');
    this.settingsDrawerBack = this.settingsDrawer.getByRole('button', { name: 'Back to settings', exact: true });
    this.adminDrawer = this.accountHost.locator('[data-settings-nav]');
    this.adminBack = this.adminDrawer.getByRole('button', { name: 'Back to page', exact: true });
    this.adminActions = this.accountHost.locator('[data-admin-action]:not(.is-danger)');
    this.ownerInfo = this.accountHost.locator('#admin-role-description[role="note"]');
    this.parentLink = this.accountBar.locator('[data-settings-parent]');
    this.usersTable = this.accountHost.getByRole('table');
    this.userActions = this.accountHost.getByRole('button', { name: 'Actions for Rendref', exact: true });
    this.memberMenu = this.accountHost.locator('[data-member-menu]:not([hidden])');
    this.permissionLabels = this.accountHost.locator('.permission-group label');
    this.recentSuggestions = page.locator('#recent-search-popover');
    this.clearSearch = page.locator('#search-form [data-search-clear]');
    this.searchField = page.locator('#search-form .search-field-control');
    this.artistDialog = page.locator('.artist-info-overlay[aria-modal="true"]');
    this.artistInfo = page.locator('#artist-groups [data-artist-info-trigger]').first();
    this.familyBody = this.familyPanel.locator('[data-gallery-family-panel-body]');
    this.loopSongs = this.utilitiesPage.locator('[data-utility-loop-group-key]');
    this.loopEntries = this.utilitiesPage.locator('[data-utility-loop-entry]');
    this.loopPlay = this.loopEntries.first().locator('[data-loop-play]');
    this.loopTime = this.loopEntries.first().locator('[data-loop-time]');
    this.mainSurface = page.locator('#shell-main-surface');
    this.header = page.locator('.app-bar--library');
    this.brand = this.header.locator('.app-bar-brand');
    this.albumContextMenu = page.locator('#album-card-context-menu');
    this.albumContextMenuItems = this.albumContextMenu.locator('.album-card-context-menu-item');
    this.selectionPreviewRow = page.locator('.selection-preview-example.is-navigation-selected');
    this.alertFamily = page.locator('[data-alert-family="signal"].appearance-alert-family-card');
    this.lightbox = page.locator('#image-lightbox');
    this.visibleAccountMenu = page.locator('#app-shell [data-account-menu]:not([hidden])');
  }

  async expectAdminFeedback() {
    await expect(this.ownerInfo).toHaveAttribute('data-on-page-alert', 'info');
    await expect(this.ownerInfo).not.toHaveAttribute('aria-live');
    // parity-check: allow-read-only-measurement-evaluate -- compare the shared action controls' rendered dimensions.
    const boxes = await this.adminActions.evaluateAll(nodes => nodes.map(node => ({ width: node.getBoundingClientRect().width, height: node.getBoundingClientRect().height })));
    expect(boxes.length).toBeGreaterThan(1);
    for (const box of boxes) { expect(box.width).toBeCloseTo(140, 0); expect(box.height).toBeCloseTo(40, 0); }
    const header = await this.accountBar.boundingBox();
    expect(header.y).toBeLessThanOrEqual(85);
    await this.accountNavToggle.click();
    await expect(this.adminDrawer.getByRole('heading', { name: 'Admin', exact: true })).toBeVisible();
    await expect(this.adminBack.locator('svg')).toHaveCSS('stroke-width', '1.7px');
    await this.adminBack.click();
    await expect(this.adminDrawer).not.toBeVisible();
  }

  async readSharedHeaderGeometry(bar, surfaceSelector, leadingSelector, backSelector = null) {
    await expect(bar).toBeVisible();
    if (leadingSelector) await expect(bar.locator(leadingSelector)).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- compare the same rendered GalleryBar slots across routes.
    return bar.evaluate((node, selectors) => {
      const box = element => element.getBoundingClientRect();
      const surfaceNode = node.closest(selectors.surface);
      const title = node.querySelector('.gallery-bar__title');
      const summary = node.querySelector('.gallery-bar__summary');
      const leading = selectors.leading ? node.querySelector(selectors.leading) : null;
      const actions = node.querySelector(':scope > .gallery-bar__actions');
      const back = selectors.back ? node.querySelector(selectors.back) : null;
      const [barBox, surfaceBox, titleBox, summaryBox, leadingBox, actionsBox] =
        [node, surfaceNode, title, summary, leading, actions].map(element => (element ? box(element) : null));
      const titleStyle = getComputedStyle(title), summaryStyle = getComputedStyle(summary);
      return {
        surfaceTop: barBox.top - surfaceBox.top,
        titleTop: titleBox.top - barBox.top,
        titleLeft: titleBox.left - barBox.left,
        summaryTop: summaryBox.top - barBox.top,
        summaryLeft: summaryBox.left - barBox.left,
        leadingTop: leadingBox ? leadingBox.top - barBox.top : null,
        leadingLeft: leadingBox ? leadingBox.left - barBox.left : null,
        actionsTop: actionsBox.top - barBox.top,
        backLeft: back ? box(back).left - barBox.left : null,
        titleFontSize: titleStyle.fontSize,
        titleLineHeight: titleStyle.lineHeight,
        titleWeight: titleStyle.fontWeight,
        summaryFontSize: summaryStyle.fontSize,
        summaryLineHeight: summaryStyle.lineHeight,
      };
    }, { surface: surfaceSelector, leading: leadingSelector, back: backSelector });
  }

  async readGalleryHeaderGeometry() {
    return this.readSharedHeaderGeometry(this.mainGalleryBar, '.shell-main-surface', '#mobile-library-button');
  }

  // Owner-approved 2026-11-30: at desktop width the Gallery has no leading hamburger (the Artist Tree has its own
  // toggle), so its header is read without a leading slot and that absence is asserted.
  async readDesktopGalleryHeaderGeometry() {
    await expect(this.mainGalleryBar.locator('#mobile-library-button')).not.toBeVisible();
    return this.readSharedHeaderGeometry(this.mainGalleryBar, '.shell-main-surface', null);
  }

  async expectSharedHeaderGeometry(reference, bar, surfaceSelector, leadingSelector, backSelector = null) {
    if (reference.leadingLeft === null) {
      // The desktop exemption (owner 2026-11-30): the desktop Gallery has no leading hamburger and neither has this
      // surface, so with no leading slot on either side every other slot and the typography match the Gallery's.
      await expect(bar.locator(leadingSelector)).not.toBeVisible();
      const desktop = await this.readSharedHeaderGeometry(bar, surfaceSelector, null, backSelector);
      // A page with Back (2026-11-29 rule) puts Back where the Gallery title starts and its title after Back.
      const horizontal = desktop.backLeft === null ? ['titleLeft', 'summaryLeft'] : [];
      if (desktop.backLeft !== null) {
        expect(desktop.backLeft, 'backLeft').toBeCloseTo(reference.titleLeft, 0);
        expect(desktop.titleLeft, 'title after Back').toBeGreaterThan(desktop.backLeft);
        expect(desktop.summaryLeft, 'summaryLeft').toBeCloseTo(desktop.titleLeft, 0);
      }
      for (const key of ['surfaceTop', 'titleTop', 'summaryTop', 'actionsTop', ...horizontal]) {
        expect(desktop[key], key).toBeCloseTo(reference[key], 0);
      }
      for (const key of ['titleFontSize', 'titleLineHeight', 'titleWeight', 'summaryFontSize', 'summaryLineHeight']) {
        expect(desktop[key], key).toBe(reference[key]);
      }
      return;
    }
    const actual = await this.readSharedHeaderGeometry(bar, surfaceSelector, leadingSelector, backSelector);
    // Owner-approved 2026-11-29 (hamburger, then Back, then title): a page with Back puts Back where the Gallery
    // title starts and moves the title and its summary one slot right (the Admin title at 92 px beside Gallery's 46).
    const slot = reference.titleLeft - reference.leadingLeft;
    const shift = backSelector ? slot : 0;
    if (backSelector) expect(actual.backLeft, 'backLeft').toBeCloseTo(reference.titleLeft, 0);
    // Owner-approved 2026-11-30: a page with Back (Admin) keeps its actions in its own bar, while the phone
    // Gallery's sit beside its title and counts; every other slot matches Gallery's.
    if (backSelector) expect(actual.actionsTop, 'actionsTop').toBeCloseTo(0, 0);
    const keys = ['surfaceTop', 'titleTop', 'titleLeft', 'summaryTop', 'summaryLeft', 'leadingTop', 'leadingLeft',
      ...(backSelector ? [] : ['actionsTop'])];
    for (const key of keys) {
      const expected = ['titleLeft', 'summaryLeft'].includes(key) ? reference[key] + shift : reference[key];
      expect(actual[key], key).toBeCloseTo(expected, 0);
    }
    for (const key of ['titleFontSize', 'titleLineHeight', 'titleWeight', 'summaryFontSize', 'summaryLineHeight']) {
      expect(actual[key], key).toBe(reference[key]);
    }
  }

  async expectAdminHeaderMatches(reference) {
    await this.expectSharedHeaderGeometry(reference, this.accountBar, '.settings-outlet', '[data-settings-nav-toggle]', '.page-gallery-bar__back');
  }

  async expectGalleryHeaderMatches(reference) {
    await this.expectSharedHeaderGeometry(reference, this.mainGalleryBar, '.shell-main-surface', '#mobile-library-button');
  }

  async expectHeaderActionsAligned() {
    const controls = this.page.locator('.app-bar--library .toolbar-right > .action-button, .app-bar--library [data-account-menu-trigger], #search-form .search-field-control');
    // parity-check: allow-read-only-measurement-evaluate -- measure actual mobile header button rectangles.
    const boxes = await controls.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect()).filter(box => box.width && box.height).map(box => ({ width: box.width, height: box.height, center: box.y + box.height / 2 })));
    expect(boxes.length).toBeGreaterThanOrEqual(4);
    for (const box of boxes) { expect(box.width).toBeCloseTo(40, 0); expect(box.height).toBeCloseTo(40, 0); }
    expect(Math.max(...boxes.map(box => box.center)) - Math.min(...boxes.map(box => box.center))).toBeLessThanOrEqual(1);
  }

  async expectAppearanceFooterFits() {
    const footer = this.page.locator('#utility-modal-footer');
    const boxes = await Promise.all(['reset', 'secondary', 'primary'].map(action => footer.locator(`[data-editor-footer-action="${action}"]`).boundingBox()));
    for (const box of boxes) { expect(box).not.toBeNull(); expect(box.x).toBeGreaterThanOrEqual(0); expect(box.x + box.width).toBeLessThanOrEqual(this.page.viewportSize().width); }
    expect(Math.max(...boxes.map(box => box.y)) - Math.min(...boxes.map(box => box.y))).toBeLessThanOrEqual(1);
    expect(boxes[0].x + boxes[0].width).toBeLessThanOrEqual(boxes[1].x);
    expect(boxes[1].x + boxes[1].width).toBeLessThanOrEqual(boxes[2].x);
  }

  async expectNumericRatings() {
    const rating = this.galleryCards.locator('.rating-row:not([data-rating-value="0"])').first();
    await expect(rating.locator('.rating-text')).toBeVisible();
    await expect(rating.locator('.rating-text')).toHaveText(/^[1-9]0?\/10$/);
    await expect(rating.locator('.stars')).not.toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- verify rendered rating colors and bounds.
    const paint = await this.galleryCards.evaluateAll(readFirstRatedCardPaint);
    expect(paint, 'a gallery card with a numeric rating').not.toBeNull();
    expect(paint.width).toBeLessThan(paint.parent);
    this.expectContrast([paint]);
  }

  async expectChromeMenu(menu) {
    await expect(menu).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- compare the menu paint against its actual app bar owner.
    const paint = await menu.evaluate(node => ({ ink: getComputedStyle(node).color, background: getComputedStyle(node).backgroundColor, bar: getComputedStyle(document.querySelector('.app-bar')).backgroundColor }));
    expect(paint.background).toBe(paint.bar);
    this.expectContrast([paint]);
  }

  async inspectHeaderMenus() {
    const sources = this.page.locator('#gallery-sources-button');
    const sourceMenu = this.page.locator('#gallery-sources-menu');
    await sources.click();
    await this.expectChromeMenu(sourceMenu);
    await sources.click();
    await expect(sourceMenu).not.toBeVisible();
    await sources.click();
    await this.homePanel.click();
    await expect(sourceMenu).not.toBeVisible();
    await sources.click();
    await this.page.keyboard.press('Escape');
    await this.page.locator('#scan-indicator').click({ button: 'right' });
    await this.expectChromeMenu(this.page.locator('#status-context-menu'));
    await this.page.keyboard.press('Escape');
  }

  /**
   * Owner (PHONE-ONE-HEADER, approved 11-17; ARTIST-HEADER-LABELS, approved 11-29): the phone Gallery header's
   * buttons stay on the title line unless the name needs the room, and the name is never ellipsized. An artist
   * header stays two lines: a name that needs the room moves the buttons to line two beside the count, never
   * to a third line. Other contexts (a family) wrap a long name beside the buttons; only a name that takes the
   * buttons' room pushes them down, directly under the count.
   */
  async expectArtistHeaderControlsPlacement() {
    const actionsLocator = this.mainGalleryBar.locator(':scope > .gallery-bar__actions');
    const artistCountLine = this.mainGalleryBar.locator('[data-gallery-context-mobile-summary]');
    const artistHeader = await artistCountLine.isVisible();
    const countLine = artistHeader ? artistCountLine : this.mainGalleryBar.locator('[data-gallery-context-summary]');
    await expect(actionsLocator).toBeVisible();
    await expect(countLine).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- the name's natural width and first line decide whether it needs the controls' room.
    const nameMetrics = await this.galleryContextName.evaluate(node => ({
      natural: node.scrollWidth, shown: node.clientWidth, lineHeight: parseFloat(getComputedStyle(node).lineHeight),
    }));
    const [name, actions, count, bar] = await Promise.all([
      this.galleryContextName.boundingBox(), actionsLocator.boundingBox(), countLine.boundingBox(), this.mainGalleryBar.boundingBox(),
    ]);
    const classes = String(await this.mainGalleryBar.getAttribute('class') || '').split(/\s+/);
    const controlsBelow = classes.includes('is-controls-below');
    const nameWraps = classes.includes('is-name-wrapping');
    expect(count.y, 'the count line sits under the name').toBeGreaterThanOrEqual(name.y + name.height - 4);
    expect(count.x).toBeCloseTo(name.x, 0);
    expect(actions.x + actions.width).toBeCloseTo(bar.x + bar.width, 0);
    expect(nameMetrics.natural, 'the name is never ellipsized').toBeLessThanOrEqual(nameMetrics.shown + 1);
    if (artistHeader) {
      expect(actions.y, 'an artist header never gets a third line').toBeLessThanOrEqual(count.y + 4.5);
    }
    if (!artistHeader && nameWraps && actions.y >= name.y + nameMetrics.lineHeight) {
      expect(name.x + name.width, 'the buttons move down only when the name takes their room').toBeGreaterThan(actions.x);
      expect(actions.y - count.y - count.height, 'buttons a wrapped name pushed down follow the count').toBeGreaterThanOrEqual(0);
      expect(actions.y - count.y - count.height).toBeLessThanOrEqual(4);
    } else if (!artistHeader && nameWraps) {
      expect(name.x + name.width, 'a wrapped name beside the buttons stops before them').toBeLessThanOrEqual(actions.x + 0.5);
    } else if (controlsBelow) {
      expect(name.x + nameMetrics.natural, 'the buttons move down only when the name needs their room').toBeGreaterThan(actions.x);
      // The text keeps its place: the buttons start beside the count, which stays right under the name.
      expect(Math.abs(actions.y - count.y), 'moved buttons start beside the count line').toBeLessThanOrEqual(4.5);
      expect(count.y - name.y - name.height, 'the count stays right under the name').toBeLessThanOrEqual(0.5);
      expect(count.x + count.width).toBeLessThanOrEqual(actions.x + 0.5);
    } else {
      expect(actions.y, 'the buttons stay on the title line').toBeLessThan(name.y + nameMetrics.lineHeight);
      expect(nameWraps, "a wrapped name means the buttons moved").toBe(false);
      expect(name.x + name.width).toBeLessThanOrEqual(actions.x + 0.5);
    }
    return { controlsBelow, nameWraps };
  }

  async expectGalleryHeaderLayout() {
    await this.expectArtistHeaderControlsPlacement();
    await this.albumTypes.focus();
    await expect(this.albumTypes).toHaveCSS('outline-style', 'solid');
    // parity-check: allow-read-only-measurement-evaluate -- ordinary gallery actions paint focus with an outline.
    const outline = await this.albumTypes.evaluate(node => {
      const style = getComputedStyle(node);
      return { color: style.outlineColor, width: style.outlineWidth };
    });
    await this.activeView.focus();
    await expect(this.activeView).toBeFocused();
    // The shared unfolding control paints its focus border on the enclosing cluster.
    await expect(this.viewCluster).toHaveCSS('border-top-color', outline.color);
    await expect(this.viewCluster).toHaveCSS('border-top-width', outline.width);
  }

  async expectPlayerMetadataNearCover() {
    // The player shows the pressed song once the server confirms the press (v0.11.56), not on the click itself.
    await expect(this.playerArtist).toBeVisible();
    await expect(this.page.locator('#player-cover-button')).toBeVisible();
    const art = await this.page.locator('#player-cover-button').boundingBox();
    const title = await this.playerArtist.boundingBox();
    expect(title.x - (art.x + art.width)).toBeGreaterThanOrEqual(0);
    expect(title.x - (art.x + art.width)).toBeLessThanOrEqual(12);
  }

  async expectGalleryLoadingOwnsPage() {
    const cdp = await this.page.context().newCDPSession(this.page);
    try {
      await cdp.send('Network.enable');
      await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 1000, downloadThroughput: -1, uploadThroughput: -1 });
      await this.libraryButton.click();
      await this.artist('Northlight').click();
      const loader = this.page.locator('#library-loader');
      await expect(loader).toBeVisible();
      await expect(this.mainGalleryBar).not.toBeVisible();
      await expect(this.home).not.toBeVisible();
      const main = await this.page.locator('#shell-main-surface').boundingBox();
      const loading = await loader.boundingBox();
      expect(loading.y - main.y).toBeLessThanOrEqual(20);
      await expect(this.galleryCards.first()).toBeVisible();
    } finally { await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 }); await cdp.detach(); }
  }

  async usePalette(id) {
    await this.openSettings();
    await this.selectSubsection('backgrounds');
    await this.customAppearance.click();
    await new UtilityAppearanceTab(this.page).paletteButton(id).click();
    await this.saveAppearanceChanges();
    await this.backButton.click();
    await expect(this.galleryContextName).toHaveText('Rendref');
  }

  async openUsers() {
    await this.settingsButton.click();
    await this.adminLink.click();
    await expect(this.usersTable).toBeVisible();
  }

  async expectResponsiveUsers() {
    await expect(this.usersTable.getByRole('columnheader')).toHaveCount(3);
    await expect(this.userActions).toBeVisible();
    const frame = await this.usersTable.boundingBox();
    expect(frame.width).toBeLessThanOrEqual(this.page.viewportSize().width);
    expect(await this.hasNoHorizontalOverflow()).toBe(true);
    await this.userActions.click();
    await expect(this.memberMenu.getByRole('menuitem', { name: 'Edit', exact: true })).toBeVisible();
    const menu = await this.memberMenu.boundingBox();
    expect(menu.x).toBeGreaterThanOrEqual(0);
    expect(menu.x + menu.width).toBeLessThanOrEqual(this.page.viewportSize().width);
  }

  async expectPermissionContrast() {
    await expect(this.permissionLabels.first()).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- read text and surrounding theme colors, never modify the page.
    const colors = await this.permissionLabels.evaluateAll(labels => labels.map(label => ({
      ink: getComputedStyle(label).color,
      background: getComputedStyle(label.closest('.settings-outlet')).backgroundColor,
    })));
    this.expectContrast(colors);
  }

  async expectPrimaryActionContrast(name = 'Add user', role = 'link') {
    const button = this.accountHost.getByRole(role, { name, exact: true });
    await expect(button).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- verify the actual button's paired theme colors.
    const colors = await button.evaluate(node => ({ ink: getComputedStyle(node).color, background: getComputedStyle(node).backgroundColor }));
    this.expectContrast([colors]);
  }

  expectContrast(colors) {
    const luminance = color => {
      const numbers = String(color).match(/[-+]?(?:\d*\.)?\d+(?:e[-+]?\d+)?/gi);
      if (!numbers) throw new Error(`Unparseable color ${JSON.stringify(color)} in ${JSON.stringify(colors)}`);
      const values = numbers.map(Number).slice(0, 3);
      if (color.startsWith('oklab(')) {
        const [L, a, b] = values;
        const l = (L + .3963377774 * a + .2158037573 * b) ** 3;
        const m = (L - .1055613458 * a - .0638541728 * b) ** 3;
        const s = (L - .0894841775 * a - 1.291485548 * b) ** 3;
        const rgb = [4.0767416621 * l - 3.3077115913 * m + .2309699292 * s,
          -1.2684380046 * l + 2.6097574011 * m - .3413193965 * s,
          -.0041960863 * l - .7034186147 * m + 1.707614701 * s].map(value => Math.max(0, Math.min(1, value)));
        return rgb[0] * .2126 + rgb[1] * .7152 + rgb[2] * .0722;
      }
      const rgb = values.map(value => color.startsWith('color(') ? value : value / 255)
        .map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
      return rgb[0] * .2126 + rgb[1] * .7152 + rgb[2] * .0722;
    };
    for (const pair of colors) {
      const ink = luminance(pair.ink), background = luminance(pair.background);
      expect((Math.max(ink, background) + .05) / (Math.min(ink, background) + .05), JSON.stringify(pair)).toBeGreaterThanOrEqual(4.5);
    }
  }

  async expectBarAligned(bar) {
    // parity-check: allow-read-only-measurement-evaluate -- inspect visible shared bar controls in a single frame.
    const centers = await bar.evaluate(node => [...(node.matches('[data-gallery-bar-instance="gallery"]') ? node.querySelector('.gallery-bar__actions') : node).querySelectorAll('.action-button:not(.unfolding-action-button__action), .gallery-action-button, .gallery-view-cluster')]
      .map(button => button.getBoundingClientRect()).filter(rect => rect.width && rect.height)
      .map(rect => rect.top + rect.height / 2));
    expect(centers.length).toBeGreaterThan(1);
    expect(Math.max(...centers) - Math.min(...centers)).toBeLessThanOrEqual(1);
  }

  async expectSettingsDrawerAtBodyTop() {
    const body = await this.page.locator('#shell-main-surface').boundingBox();
    const drawer = await this.settingsDrawer.boundingBox();
    expect(drawer.y).toBeCloseTo(body.y, 0);
    expect(drawer.width).toBeLessThanOrEqual(this.page.viewportSize().width * .75 + 1);
  }

  async expectViewUnfoldsDown() {
    const before = await this.viewCluster.boundingBox();
    await this.activeView.click();
    await expect(this.viewCluster).toHaveClass(/is-open/);
    const after = await this.viewCluster.boundingBox();
    expect(after.width).toBeCloseTo(before.width, 0);
    expect(after.x).toBeCloseTo(before.x, 0);
    await expect.poll(async () => {
      const boxes = await Promise.all(['cards', 'covers', 'list'].map(view => this.viewCluster.locator(`[data-gallery-view-choice="${view}"]`).boundingBox()));
      return Math.max(...boxes.map(box => box.y)) - Math.min(...boxes.map(box => box.y));
    }).toBeGreaterThan(40);
    await this.viewCluster.locator('[data-gallery-view-choice="covers"]').click();
  }

  async firstFamilySwipe() {
    await expect(this.familyBody).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- confirm the prepared short-phone panel has overflowing real entries.
    expect(await this.familyBody.evaluate(body => body.scrollHeight - body.clientHeight)).toBeGreaterThan(0);
    await expect.poll(async () => { const box = await this.familyPanel.boundingBox(); return box.x + box.width; }).toBeCloseTo(this.page.viewportSize().width, 0);
    const box = await this.familyBody.boundingBox();
    const cdp = await this.page.context().newCDPSession(this.page);
    const point = y => [{ x: box.x + box.width / 2, y, id: 0 }];
    try {
      const start = box.y + box.height - 20, end = box.y + 20;
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: point(start) });
      for (let step = 1; step <= 12; step++) await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: point(start + (end - start) * step / 12) });
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    } finally { await cdp.detach(); }
    // parity-check: allow-read-only-measurement-evaluate -- inspect native scroll position after the first swipe.
    await expect.poll(() => this.familyBody.evaluate(body => body.scrollTop)).toBeGreaterThan(0);
  }

  async expectArtistInfoBottomSheet() {
    const viewport = this.page.viewportSize();
    // The sheet slides up when it opens (FTC-MOBILE-SHEET-001): measure it once it has arrived.
    // A read before the slide starts sees it at rest, so wait for the motion first.
    await waitForSettledMotion(this.artistDialog);
    await expect.poll(async () => {
      const sheet = await this.artistDialog.boundingBox();
      return sheet ? sheet.y + sheet.height : 0;
    }).toBeCloseTo(viewport.height, 0);
    const box = await this.artistDialog.boundingBox();
    expect(box.x + box.width / 2).toBeCloseTo(viewport.width / 2, 0);
    expect(box.y + box.height).toBeCloseTo(viewport.height, 0);
    expect(box.width).toBeCloseTo(viewport.width, 0);
    await expect(this.artistInfo).toHaveCSS('box-shadow', 'none');
    await expect(this.artistInfo).toHaveCSS('outline-style', 'none');
    await expect(this.artistDialog.getByRole('button', { name: 'Close artist information' })).toBeVisible();
  }

  async resumeBeforeDoubleTap() {
    const seconds = text => { const parts = text.split('/')[0].trim().split(':').map(Number); return parts[0] * 60 + parts[1]; };
    const frozen = seconds(await this.playerTime.textContent());
    await this.playerPlay.tap();
    await expect.poll(async () => seconds(await this.playerTime.textContent())).toBeGreaterThan(frozen);
  }

  async expectLoopAdvancing() {
    // parity-check: allow-read-only-measurement-evaluate -- observe the real saved-loop audio clock after tapping its play control.
    await expect.poll(() => this.loopEntries.first().locator('audio').evaluate(audio => audio.currentTime)).toBeGreaterThan(.2);
  }

  async expectJoinedSuggestions() {
    await expect(this.recentSuggestions).toBeVisible();
    await expect.poll(async () => {
      const field = await this.searchField.boundingBox(), menu = await this.recentSuggestions.boundingBox();
      return Math.abs(menu.x - field.x) + Math.abs(menu.width - field.width);
    }).toBeLessThanOrEqual(2);
    await expect(this.searchButton).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  }

  async expectCardTextAndStats() {
    // Owner-approved 2026-11-30: since the card's artist and year are separate rows only a long artist name
    // overflows, so the gallery is scrolled (real wheel input) to a long family artist's card first.
    const longCard = this.galleryCards.filter({
      has: this.page.locator('.gallery-card__artist', { hasText: 'Northlight & The Lumen Trio' }),
    }).first();
    for (let step = 0; step < 40 && !(await longCard.isVisible()); step += 1) {
      await this.galleryScroll.hover();
      await this.page.mouse.wheel(0, 300);
    }
    await expect(longCard).toBeVisible();
    await expect(longCard.locator('.is-card-text-overflowing').first()).toBeVisible();
    await this.expectNumericRatings();
    await expect(this.page.locator('.album-card .rating-row[data-rating-value="0"]:visible')).toHaveCount(0);
    // Owner-approved 2026-11-30 ("Keep wrapping titles"): card titles may wrap in cards view; the subtitle and
    // statistics keep a single line.
    // parity-check: allow-read-only-measurement-evaluate -- every rendered subtitle and statistic keeps a single line.
    const wraps = await this.galleryCards.locator('.album-subtitle, .track-count, .album-length')
      .evaluateAll(nodes => nodes.map(node => getComputedStyle(node).whiteSpace));
    expect(wraps.length).toBeGreaterThan(0);
    expect(wraps.every(value => value === 'nowrap')).toBe(true);
  }
}
