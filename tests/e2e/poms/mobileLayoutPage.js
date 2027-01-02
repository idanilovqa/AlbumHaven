import { expect } from '../helpers/clockExpect.js';
import { stopPageRecorder } from '../helpers/frameStateRecorder.js';
import { resolveTextBaselines } from '../helpers/textBaseline.js';
import { readThemeColorChannels } from './settingsModalAppBar.js';

/** Selectors and user interactions for the shared responsive application shell. */
// The owner-approved indicator dot (2026-12-01): one solid 8 px fill, no ring.
const PAINTED_INDICATOR_DOT = Object.freeze({
  content: '""', width: '8px', height: '8px', background: 'rgb(100, 168, 255)', boxShadow: 'none', borderWidth: '0px',
});
// Long enough for a keyboard that moves the caret after focus to have done so.
const SEARCH_CARET_SETTLE_MS = 500;

export class MobileLayoutPage {
  constructor(page) {
    this.page = page;
    this.loginForm = page.getByRole('form', { name: 'Album Haven sign in' });
    this.username = page.getByLabel('Username');
    this.password = page.getByLabel('Password', { exact: true });
    this.signInButton = page.getByRole('button', { name: 'Sign in', exact: true });
    this.appShell = page.locator('#app-shell');
    this.documentRoot = page.locator('html');
    this.home = page.locator('#mobile-home');
    this.homeLink = page.locator('[data-library-home="1"]');
    this.artistTreeEntries = page.locator('#sidebar-list [data-sidebar-artist]');
    this.galleryContextName = page.locator('[data-gallery-bar-instance="gallery"] [data-gallery-context-name]');
    this.galleryBar = page.locator('[data-gallery-bar-instance="gallery"]');
    // The library trees' entries: All artists, every entry drawn or announced as selected, the marked artist.
    this.allArtistsTreeEntry = page.locator('#sidebar-list [data-sidebar-all-artists="1"]');
    this.selectedTreeEntries = page.locator('#sidebar-list [data-navigation-tree-item]:is([aria-current], .is-selected, .active)');
    this.markedArtistTreeEntry = page.locator('#sidebar-list [data-sidebar-artist][aria-current="true"]');
    // The collapsed side bar's view buttons (Artists, Series, Custom Collections).
    this.collapsedRailViewButtons = page.locator('#shell-navigation-compact [data-library-navigation-mode]');
    this.looseTracksPage = page.locator('#non-album-modal');
    // Owner-approved 2026-11-29: on a phone the drawer's pressed Artists mode button carries the "Artists" label (146e0d988).
    this.artistHeading = page.locator('#shell-navigation-rail :is(h2, .mobile-artists-mode-button[aria-pressed="true"]):visible');
    this.homeCards = this.home.locator('.album-card');
    this.homeAlbums = this.home.locator('[data-open-tracklist]');
    this.homeTabs = this.home.getByRole('tablist', { name: 'Recent listening' });
    this.homePanel = this.home.locator('.mobile-home-empty:visible');
    this.recentTab = page.getByRole('tab', { name: 'Recent', exact: true });
    this.newsTab = page.getByRole('tab', { name: 'News', exact: true });
    this.searchInput = page.locator('#search-input');
    this.searchButton = page.locator('#mobile-search-button');
    this.libraryButton = page.locator('#mobile-library-button');
    this.sourcesButton = page.locator('#gallery-sources-button');
    this.sourceFilterEmpty = page.locator('[data-gallery-source-filter-empty]');
    this.selectedTreeArtist = page.locator('#sidebar-list [data-sidebar-artist].active');
    this.artistRail = page.locator('#shell-navigation-rail');
    this.artistBackdrop = page.getByRole('button', { name: 'Close artists drawer', exact: true });
    this.artistList = page.locator('#sidebar-list');
    this.artistTreeEntries = this.artistList.locator('[data-sidebar-artist]');
    this.closeArtistRail = this.artistRail.locator('[data-close-artists-drawer]');
    this.artistPlaceholderTabs = page.locator('[data-mobile-library-mode]');
    this.galleryCards = page.locator('#artist-groups .album-card');
    this.galleryAlbums = this.galleryCards.locator('[data-open-tracklist]');
    this.galleryCardTitles = this.galleryCards.locator('.album-title-button');
    this.galleryGrid = this.galleryCards.first().locator('..');
    this.albumContextMenu = page.locator('#album-card-context-menu');
    this.albumContextMenuItems = this.albumContextMenu.locator('.album-card-context-menu-item');
    this.albumIdentity = page.locator('.mobile-album-identity');
    this.albumIdentityCopy = this.albumIdentity.locator('.album-details-header__copy');
    this.albumIdentityTitle = this.albumIdentity.locator('.album-details-header__primary');
    this.albumIdentitySummary = this.albumIdentity.locator('.album-details-header__secondary');
    this.timeline = page.locator('#player-timeline');
    this.playerPlay = page.locator('#player-play');
    this.cancelAppearance = page.locator('#utility-modal-footer [data-editor-footer-action="secondary"]');
    this.thinOption = page.locator('[data-appearance-seekbar-mode="thin"]');
    this.regularOption = page.locator('[data-appearance-seekbar-mode="default"]');
    this.waveformOption = page.locator('[data-appearance-seekbar-mode="waveform"]');
    this.playerPreview = page.locator('[data-player-live-preview]');
    this.playerPreviewKnob = this.playerPreview.locator('.player-preview-seekbar > span');
    this.familyButton = page.locator('[data-gallery-bar-action="artist-family"]');
    this.familyPanel = page.locator('#artist-family-panel');
    this.viewCluster = page.locator('#gallery-view-cluster-options');
    this.activeView = this.viewCluster.locator('.is-active');
    this.zoomButton = page.getByRole('button', { name: 'Gallery zoom', exact: true });
    this.albumPage = page.locator('#mobile-page-outlet #track-modal');
    this.trackTable = page.locator('#track-modal .album-track-table');
    this.albumDialogs = page.locator('#track-modal [aria-modal="true"]');
    this.editTags = page.locator('#track-modal-edit-tags');
    this.backButton = page.locator('#mobile-back-button');
    this.backGlyph = this.backButton.locator('svg');
    this.player = page.locator('.global-player');
    this.settingsButton = page.locator('#app-shell [data-account-menu-trigger]');
    this.signOut = page.getByRole('menuitem', { name: 'Sign Out', exact: true });
    this.utilitiesButton = page.locator('#app-shell [data-open-utilities]');
    this.utilitiesPage = page.locator('#mobile-page-outlet #utility-modal');
    this.albumDetails = page.locator('#track-modal');
    this.utilities = page.locator('#utility-modal');
    this.problematicAlbumDetailsLink = this.utilitiesPage.locator('[data-open-problematic-album-details="1"]');
    this.utilitiesDialogs = page.locator('#utility-modal [role="dialog"]');
    this.pageTitle = page.locator('#mobile-page-title');
    this.pageSummary = page.locator('#mobile-page-summary');
    this.pageHeader = page.locator('#mobile-page-header');
    // The #159 merge kept the follow-on's side panel (43c09cd6c, 6de0470d4): one tree element whose
    // data-navigation-tree says which tree it shows, switched by the Artists / Custom Collections view rail.
    this.artistsTree = page.locator('#sidebar-list[data-navigation-tree="artists"]');
    this.collectionsTree = page.locator('#sidebar-list[data-navigation-tree="custom-collections"]');
    this.galleryTracklistOpeners = page.locator('#artist-groups [data-open-tracklist]');
    this.looseTracksTab = page.locator(this.looseTracksTabSelector);
    this.currentTreeEntries = this.artistTreeEntries.and(page.locator('[aria-current="true"]'));
    this.galleryContextMetadata = page.locator('[data-gallery-bar-instance="gallery"] [data-gallery-context-metadata]');
    this.nonAlbumPage = page.locator('#non-album-modal');
    this.outletNonAlbumPage = page.locator('#mobile-page-outlet > #non-album-modal');
    this.collectionsModeButton = this.navigationModeButton('collections');
    // All Loose Tracks is the Custom Collections tree's leading row; its name carries its track count.
    this.collectionsLibraryWideLooseTracksButton = page.locator('#sidebar-list [data-open-loose-tracks]');
    this.profileButton = page.locator('#app-shell .account-profile-button');
    this.adminLink = page.locator('#app-shell [data-account-menu-admin]');
    this.accountNavToggle = page.locator('[data-settings-outlet] [data-settings-nav-toggle]');
    this.accountLink = page.locator('[data-settings-nav] [data-settings-section="account"]');
    this.securityHeading = page.getByRole('heading', { name: 'Password', exact: true });
    this.settingsSectionsButton = page.locator('#mobile-settings-button');
    this.settingsDrawer = page.locator('#mobile-settings-drawer');
    this.subsectionButton = page.locator('#mobile-settings-section-button');
    this.subsectionMenu = page.locator('#mobile-settings-subsection-menu');
    // Album Details' Series and Featured In lines; each name on them is a link to that series' gallery.
    this.albumSeriesLine = page.locator('#track-modal [data-album-details-series="series"]');
    this.albumFeaturedInLine = page.locator('#track-modal [data-album-details-series="featured_in"]');
    this.albumCover = page.locator('#track-modal-cover');
    this.albumThumbnail = page.locator('#mobile-page-cover');
    this.albumOverview = page.locator('#track-modal .mobile-album-overview');
    this.albumCoverSearch = page.locator('#track-modal [data-open-track-modal-cover-lookup]');
    this.albumQuickSearch = page.locator('#track-modal [data-track-modal-fast-cover-fetch]');
    // Owner 2026-12-05 (3d41ceb98): Nothing is playing shows in the full-player idle overlay, not the boxed message.
    this.playerEmptyMessage = page.locator('.global-player [data-player-elsewhere] .player-elsewhere-label');
    this.albumRows = page.locator('#track-modal .album-track-table__row');
    this.albumDetailsTrackLines = page.locator('#track-modal').locator([
      '.album-track-table__disc-heading', '.album-track-table__section-title', '.album-track-table__row',
      '.album-track-table__main-total', '.album-track-table__disc-total', '.album-track-table__bonus-total',
      '.album-track-table__aggregate-total'].join(', '));
    this.pageOutlet = page.locator('#mobile-page-outlet');
    this.playerTime = page.locator('#player-time');
    this.playerArtist = page.locator('#player-artist');
    this.playerGlyph = page.locator('#player-play > svg');
    this.appearanceEditor = page.locator('#utility-modal .appearance-background-editor');
    this.searchControl = page.locator('#search-form .search-field-control');
    this.findBetterArt = page.locator('#cover-lookup-find-better-button');
    this.coverCandidates = page.locator('#cover-lookup-modal .cover-lookup-gallery').first().locator('.cover-lookup-art-card');
    this.coverBody = page.locator('#cover-lookup-modal-body');
    this.manualCoverSearch = page.locator('#cover-lookup-modal .cover-lookup-manual-add');
    this.coverResults = page.locator('#cover-lookup-modal .cover-lookup-results');
    this.mobileAlbumLayoutChoice = page.locator('.appearance-background-editor [data-album-details-layout]').first();
    this.familyArtists = page.locator('#artist-family-panel [data-gallery-family-artist]');
    this.fullArtwork = page.locator('#image-lightbox-image');
    this.fullArtworkNav = page.locator('.image-lightbox-navigation');
    this.previousCoverButton = page.locator('#image-lightbox-prev');
    this.nextCoverButton = page.locator('#image-lightbox-next');
    this.allArtists = page.locator('#sidebar-list a').filter({ hasText: /All artists/i }).first();
    this.galleryScroll = page.locator('#albums-scroll');
    this.mobileNavigation = page.locator('#mobile-navigation');
    this.coverLookupPage = page.locator('#mobile-page-outlet #cover-lookup-modal');
    this.mobileAppearance = page.locator('[data-appearance-device="mobile"]');
    this.followAppearance = page.locator('[data-appearance-device-mode="follow"]');
    this.customAppearance = page.locator('[data-appearance-device-mode="custom"]');
    this.appearanceFields = page.locator('.appearance-device-fields');
    this.saveAppearance = page.locator('#utility-modal-footer [data-editor-footer-action="primary"]');
    this.visibleGallerySummaryCount = page.locator('[data-gallery-bar-instance="gallery"] .gallery-bar__summary-count:visible');
    this.settingsSectionDropdown = page.locator('.ui-dropdown-control > #mobile-settings-section-button');
    this.outletAppearanceDeviceButtons = page.locator('#mobile-page-outlet .appearance-device-selector button');
    this.galleryArtistInfoTrigger = page.locator('[data-gallery-bar-instance="gallery"] [data-artist-info-trigger]').first();
    this.artistInfoSheet = page.locator('[data-artist-info-overlay]');
    this.artistInfoClose = page.locator('.is-mobile-artist-dialog .mobile-artist-info-close');
    this.artistInfoBackdrop = page.locator('.mobile-artist-info-backdrop');
    this.accountMenu = page.locator('#account-menu');
    this.settingsSectionControl = page.locator('.mobile-settings-section-control');
  }

  homeTab(key) {
    if (!['tracks', 'albums', 'artists'].includes(key)) throw new TypeError('Unknown Home tab');
    return this.page.locator(`#mobile-home-tabs-${key}`);
  }

  homePanelFor(key) {
    if (!['tracks', 'albums', 'artists'].includes(key)) throw new TypeError('Unknown Home tab');
    return this.page.locator(`#mobile-home-${key}`);
  }

  /** Frame-recorder probes for the phone Home tabs (NEW-001). */
  get homeTabProbes() {
    const tab = (key) => ({ selector: `#mobile-home-tabs-${key}`, properties: ['disabled'], attributes: ['aria-selected', 'aria-disabled'] });
    return {
      home: { selector: '#mobile-home' },
      tracks: tab('tracks'),
      albums: tab('albums'),
      artists: tab('artists'),
      tracksPanel: { selector: '#mobile-home-tracks' },
      albumsPanel: { selector: '#mobile-home-albums' },
      artistsPanel: { selector: '#mobile-home-artists' },
    };
  }

  /** Frame-recorder probes for the search results dot, the query badge, the field and the gallery's first card. */
  get searchStateProbes() {
    return {
      home: { selector: '#mobile-home' },
      libraryButton: { selector: '#mobile-library-button', attributes: ['data-search-results'] },
      searchButton: { selector: '#mobile-search-button', attributes: ['data-indicator', 'aria-description'] },
      input: { selector: '#search-input', properties: ['value'] },
      firstCard: { selector: '#artist-groups .album-card .album-title-button', visibleOnly: true, text: true },
      looseTracksTab: { selector: this.looseTracksTabSelector, attributes: ['data-search-match', 'aria-description'] },
    };
  }

  /** Frame-recorder probes of the side bar while it collapses: the expanded panel, its heading, tree and rows,
   *  and the marked button of the collapsed rail. */
  get sideBarCollapseProbes() {
    return {
      panel: { selector: '#artist-tree-expanded' },
      heading: { selector: '#library-navigation-heading', text: true },
      tree: { selector: '#sidebar-list', attributes: ['data-navigation-tree'] },
      rows: { selector: '#sidebar-list [data-navigation-tree-item], #sidebar-list .artist-link', count: true, text: true },
      marked: {
        selector: '#shell-navigation-compact [data-library-navigation-mode][aria-pressed="true"]',
        count: true,
        attributes: ['data-library-navigation-mode'],
      },
    };
  }

  /** The phone Artists panel's Loose Tracks tab, which carries the search dot for loose-track matches. */
  get looseTracksTabSelector() {
    // The Loose Tracks search dot rides the Custom Collections view button, whose tree holds Loose Tracks.
    return '.library-navigation-mode-action[data-library-navigation-mode="custom-collections"]';
  }

  /** Frame-recorder probes for the Artists drawer sliding in: both possible scroll boxes and the selected row. */
  get drawerRevealProbes() {
    return {
      rail: { selector: '#shell-navigation-rail', attributes: ['aria-hidden', 'class'], properties: ['scrollTop', 'clientHeight', 'scrollHeight'], styles: ['transform', 'overflowY'], rect: true, animations: true },
      list: { selector: '#sidebar-list', properties: ['scrollTop', 'clientHeight', 'scrollHeight'], styles: ['overflowY'], rect: true },
      selected: { selector: '#sidebar-list [data-sidebar-artist][aria-current="true"]', attributes: ['data-sidebar-artist'], rect: true },
    };
  }

  /** Frame-recorder probes for the phone Artist information bottom sheet and its backdrop. */
  get artistInfoSheetProbes() {
    return {
      sheet: { selector: '[data-artist-info-overlay]', attributes: ['class'], animations: true, rect: true },
      backdrop: { selector: '.mobile-artist-info-backdrop', animations: true },
    };
  }

  /** Frame-recorder probes for what a backdrop tap must never do to the gallery behind it (SMALL-19). */
  get backdropTapProbes() {
    return {
      albumDetails: { selector: '#track-modal' },
      artistRail: { selector: '#shell-navigation-rail', attributes: ['aria-hidden'] },
      accountMenu: { selector: '#account-menu' },
      gallery: {
        selector: '#artist-groups',
        matches: ['#artist-groups .album-card:focus-within', '#artist-groups :focus-visible', '#artist-groups .album-card[aria-current]'],
      },
    };
  }

  /** The caret position inside the phone search field. */
  async readSearchCaret() {
    // parity-check: allow-read-only-measurement-evaluate -- read the search field's value and caret
    return this.searchInput.evaluate((input) => ({
      value: input.value, start: input.selectionStart, end: input.selectionEnd, focused: document.activeElement === input,
    }));
  }

  /**
   * The focused search field shows `value` with the caret at `offset`, and keeps it there once the keyboard
   * and layout have settled (a keyboard may move the caret after focus).
   */
  async expectSearchCaretSettledAt(value, offset) {
    const placed = { value, start: offset, end: offset, focused: true };
    await expect.poll(() => this.readSearchCaret()).toEqual(placed);
    await this.page.waitForTimeout(SEARCH_CARET_SETTLE_MS);
    expect(await this.readSearchCaret()).toEqual(placed);
  }

  async collapseSearch() {
    await this.searchInput.press('Escape');
    await expect(this.searchButton).toHaveAttribute('aria-expanded', 'false');
  }

  /** Taps the open search field at the start of its text, where a finger moves the caret into the query. */
  async tapSearchTextStart() {
    const box = await this.searchInput.boundingBox();
    await this.page.touchscreen.tap(box.x + 4, box.y + box.height / 2);
  }

  /**
   * A point over a gallery album card that the open surface (`cover`) does not cover, so a tap there lands on
   * the backdrop in front of that card.
   */
  async galleryCardPointBeside(cover) {
    const coverBox = await cover.boundingBox();
    // parity-check: allow-read-only-measurement-evaluate -- find a mounted card centre outside the open surface
    const point = await this.galleryCards.evaluateAll((cards, covered) => {
      for (const card of cards) {
        const box = card.getBoundingClientRect();
        const y = box.top + Math.min(box.height / 2, 60);
        const coversRow = covered && y >= covered.y && y <= covered.y + covered.height;
        // An open surface leaves only the card's strips beside it; aim at the middle of the wider one.
        const strips = coversRow
          ? [[box.left, Math.min(box.right, covered.x - 4)], [Math.max(box.left, covered.x + covered.width + 4), box.right]]
          : [[box.left, box.right]];
        const [left, right] = strips.sort((a, b) => (b[1] - b[0]) - (a[1] - a[0]))[0];
        if (right - left >= 8 && y > 0 && y < window.innerHeight - 120) return { x: (left + right) / 2, y };
      }
      return null;
    }, coverBox);
    if (!point) throw new Error('No gallery card sits outside the open surface.');
    return point;
  }

  /** Header geometry of the phone Gallery bar and the phone page header, read from the visible nodes. */
  async readPhoneHeaderGeometry() {
    // parity-check: allow-read-only-measurement-evaluate -- header geometry of the real phone pages
    return this.page.evaluate((selectors) => {
      const box = (selector) => { const node = [...document.querySelectorAll(selector)].find((match) => match.getClientRects().length); if (!node) return null;
        const bounds = node.getBoundingClientRect(); return { x: Math.round(bounds.x), y: Math.round(bounds.y), height: Math.round(bounds.height), bottom: Math.round(bounds.bottom), fontSize: getComputedStyle(node).fontSize }; };
      return Object.fromEntries(Object.entries(selectors).map(([name, selector]) => [name, box(selector)]));
    }, {
      hamburger: '#mobile-library-button',
      title: '[data-gallery-bar-instance="gallery"] .gallery-bar__title',
      summary: '[data-gallery-bar-instance="gallery"] .gallery-bar__summary-count',
      back: '#mobile-back-button',
      pageHamburger: '#mobile-settings-button',
      pageTitle: '#mobile-page-title',
      picker: '#mobile-settings-section-button',
    });
  }

  /**
   * Records the phone page header on every frame for `durationMs`, plus every distinct look of the Appearance device
   * selector and its controls while it loads. Read-only: it only observes the rendered nodes.
   */
  async startSettingsHeaderObservation(durationMs = 2500) {
    // parity-check: allow-read-only-measurement-evaluate -- records each change of the Settings header (title, top, height) and of the Appearance device selector's look, for the given time; reads only
    this.settingsHeaderObservation = await this.page.evaluateHandle(({ selectors, durationMs }) => {
      const frames = [];
      const looks = [];
      const until = performance.now() + durationMs;
      let finish;
      const done = new Promise((resolve) => { finish = resolve; });
      const read = () => {
        const header = document.querySelector(selectors.header);
        const box = header?.getBoundingClientRect();
        const style = header && getComputedStyle(header);
        const shown = Boolean(header && !header.hidden && box.height > 0 && style.visibility !== 'hidden' && Number(style.opacity) > 0.05);
        const title = shown ? String(document.querySelector(selectors.title)?.textContent || '').trim() : '';
        const entry = shown ? `shown|${title}|${Math.round(box.top)}:${Math.round(box.height)}` : 'hidden';
        if (frames.at(-1) !== entry) frames.push(entry);
        // UI-MOBILE-SETTINGS (11-09): the device selector and the section's controls never change look while it loads.
        const deviceSelector = document.querySelector(selectors.deviceSelector);
        if (deviceSelector?.getClientRects().length) {
          const devices = [...deviceSelector.querySelectorAll('button')].map((button) => `${button.textContent.trim()}:${button.disabled ? 'locked' : 'open'}:${button.getAttribute('aria-pressed')}:${getComputedStyle(button).opacity}`).join(',');
          const control = document.querySelector(selectors.deviceControl);
          const look = `${devices}|${control ? getComputedStyle(control).opacity : 'none'}`;
          if (looks.at(-1) !== look) looks.push(look);
        }
        if (frames.length < 200 && performance.now() < until) requestAnimationFrame(read);
      };
      requestAnimationFrame(read);
      setTimeout(finish, durationMs);
      return { frames, looks, done };
    }, {
      durationMs,
      selectors: {
        header: '#mobile-page-header',
        title: '#mobile-page-title',
        deviceSelector: '#mobile-page-outlet .appearance-device-selector',
        deviceControl: '#mobile-page-outlet .appearance-device-fields button',
      },
    });
  }

  /** Waits until the recording window has passed and returns the recorded header frames and device looks. */
  async finishSettingsHeaderObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- wait out the read-only recording window and return its frames
    const result = await this.settingsHeaderObservation.evaluate(async (observation) => {
      await observation.done;
      return { frames: [...observation.frames], looks: [...observation.looks] };
    });
    await this.settingsHeaderObservation.dispose();
    this.settingsHeaderObservation = null;
    return result;
  }

  async isRetainedSurface(handle) {
    // parity-check: allow-read-only-measurement-evaluate -- verify responsive reparenting retains the original live surface.
    return handle.evaluate(node => node.isConnected && node === document.getElementById(node.id));
  }

  async signIn(username, password) {
    await this.page.goto('/');
    await expect(this.loginForm).toBeVisible();
    await this.username.fill(username);
    await this.password.fill(password);
    await this.signInButton.click();
    await expect(this.appShell).toBeVisible();
  }

  async browseArtist(name = 'Northlight') {
    await this.revealHeaderActions();
    await this.libraryButton.click();
    await this.artist(name).click();
    await expect(this.home).not.toBeVisible();
    await expect(this.galleryCards.first()).toBeVisible();
  }

  // Settings > Album page > Transliteration (D2 row 21).
  get albumPageSettings() {
    return this.page.locator('.appearance-album-page');
  }

  get latinLanguagesSection() {
    return this.albumPageSettings.locator('.appearance-transliteration-picker');
  }

  get latinLanguagesLabel() {
    return this.latinLanguagesSection.locator('strong').first();
  }

  get latinLanguagePillArea() {
    return this.albumPageSettings.locator('[data-latin-language-pills]');
  }

  get latinLanguagesSectionPills() {
    return this.latinLanguagesSection.locator('[data-latin-language-pills] .ui-metadata-pill--removable');
  }

  // The preview's Latin form of one language's title.
  latinPreview(language) {
    return this.page.locator(`[data-latin-preview="${language}"]`);
  }

  get latinLanguagesButton() {
    return this.page.locator('.appearance-album-page [data-account-menu-trigger]', { hasText: 'Choose languages' });
  }

  latinLanguageSwitch(label) {
    return this.page.locator('.appearance-album-page [data-latin-language-switch]').filter({ hasText: label });
  }

  get latinLanguagePills() {
    return this.page.locator('.appearance-album-page [data-latin-language-pills] .ui-metadata-pill--removable');
  }

  // A pill's painted fill, border and ink, beside the neutral control tokens an untoned pill takes them from.
  async readPillColors(pill) {
    // parity-check: allow-read-only-measurement-evaluate -- read one pill's computed colours and the page's tokens.
    const { painted, tokens } = await pill.evaluate((node) => {
      const style = getComputedStyle(node);
      return {
        painted: [style.backgroundColor, style.borderTopColor, style.color],
        tokens: ['control', 'line', 'ink'].map((token) => style.getPropertyValue(`--appearance-${token}`).trim()),
      };
    });
    return { painted, neutral: tokens.map((token) => `rgb(${readThemeColorChannels(token).map(Math.round).join(', ')})`) };
  }

  // A phone tracklist's row by a text it shows, and the parts of its second line (D2 row 20).
  trackRow(text) {
    return this.trackTable.locator('[data-track-row-path]').filter({ hasText: text });
  }

  trackLatinForm(row) {
    return row.locator('.album-track-table__transliteration');
  }

  trackLatinDot(row) {
    return this.trackLatinForm(row).locator('[aria-hidden="true"]');
  }

  trackCredit(row) {
    return row.locator('.album-track-table__secondary');
  }

  trackCreditGuest(row) {
    return this.trackCredit(row).locator('.album-track-table__credit-guest');
  }

  trackCreditOutsideLibrary(row) {
    return this.trackCredit(row).locator('[title="Not in your library"]');
  }

  // The boxes of a title's own text and of the first line its Latin form paints.
  async readTitleAndLatinLines(row) {
    const [title, latin] = await Promise.all([
      // parity-check: allow-read-only-measurement-evaluate -- measure the title's rendered text.
      row.locator('.album-track-table__title').evaluate((node) => {
        const range = document.createRange();
        range.selectNodeContents(node.firstChild);
        return range.getBoundingClientRect().toJSON();
      }),
      // parity-check: allow-read-only-measurement-evaluate -- measure the Latin form's first rendered line.
      this.trackLatinForm(row).evaluate((node) => node.getClientRects()[0].toJSON()),
    ]);
    return { title, latin };
  }

  cardArtwork(card) {
    return card.locator('.album-card__artbox-trigger');
  }

  cardTextSourceMarks(card) {
    return card.locator('.gallery-card-info .gallery-source-action');
  }

  async readSourceGlyphFrame(glyph) {
    // parity-check: allow-read-only-measurement-evaluate -- read the glyph's computed border, fill and shadow.
    return glyph.evaluate((node) => {
      const style = getComputedStyle(node);
      return [style.borderTopWidth, style.backgroundColor, style.boxShadow];
    });
  }

  albumLayout(value) {
    if (!['classic_bar', 'stacked_bar', 'editorial_canvas'].includes(value)) throw new TypeError('Invalid album layout');
    return this.page.locator(`.appearance-album-layout-card[data-album-details-layout="${value}"]`);
  }

  async saveAppearanceChanges() {
    const saved = this.page.waitForResponse(response => response.url().endsWith('/account/appearance') && response.request().method() === 'PUT');
    await this.saveAppearance.click();
    expect((await saved).status()).toBe(200);
    await expect(this.saveAppearance).toBeDisabled();
  }

  async seekAt(fraction) {
    const box = await this.timeline.boundingBox();
    await this.timeline.click({ position: { x: box.width * fraction, y: box.height - 2 } });
  }

  async thinProgressGeometry() {
    // parity-check: allow-read-only-measurement-evaluate -- inspect the live range's visual track and actual audio progress.
    return this.timeline.evaluate(input => ({
      backgroundSize: getComputedStyle(input).backgroundSize,
      height: input.getBoundingClientRect().height,
      bottom: input.getBoundingClientRect().bottom,
      playerBottom: input.closest('.global-player').getBoundingClientRect().bottom,
      progress: parseFloat(input.style.getPropertyValue('--player-seek-progress')),
      value: Number(input.value), max: Number(input.max),
    }));
  }

  async expectHeaderNavigationBeforeTitle(kind) {
    const selectors = {
      gallery: ['#mobile-library-button', '[data-gallery-bar-instance="gallery"] [data-gallery-context-name]'],
      settings: ['#mobile-settings-button', '#mobile-page-title'],
      account: ['[data-settings-outlet] [data-settings-nav-toggle]', '[data-settings-outlet] .gallery-bar__title'],
    };
    if (!selectors[kind]) throw new TypeError('Unknown header kind');
    const [buttonSelector, titleSelector] = selectors[kind];
    await expect(this.page.locator(buttonSelector)).toBeVisible();
    await expect(this.page.locator(titleSelector)).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- inspect visual and DOM order of existing controls.
    const order = await this.page.evaluate(([buttonSelector, titleSelector]) => {
      const button = document.querySelector(buttonSelector), title = document.querySelector(titleSelector);
      const a = button.getBoundingClientRect(), b = title.getBoundingClientRect();
      return { right: a.right, left: b.left, before: Boolean(button.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING) };
    }, [buttonSelector, titleSelector]);
    expect(order.before).toBe(true);
    expect(order.right).toBeLessThanOrEqual(order.left);
  }

  async expectThinPlayerComposition() {
    await expect(this.player).toHaveAttribute('data-player-seekbar-presentation', 'thin');
    await expect(this.playerArtist).toBeVisible();
    await expect(this.playerTime).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- measure the live transport and hit-test the existing play control.
    const geometry = await this.player.evaluate(player => {
      const play = player.querySelector('#player-play'), icon = play.querySelector('svg');
      const rect = node => { const b = node.getBoundingClientRect(); return { x: b.x, y: b.y, width: b.width, height: b.height, right: b.right, bottom: b.bottom }; };
      const button = rect(play);
      return { player: rect(player), play: button, icon: rect(icon), time: rect(player.querySelector('#player-time')),
        artist: rect(player.querySelector('#player-artist')), song: rect(player.querySelector('#player-title')), album: rect(player.querySelector('#player-album-link')),
        lowerPlayTarget: play.contains(document.elementFromPoint(button.x + button.width / 2, button.bottom - 6)),
        iconTransform: getComputedStyle(icon).transform,
      };
    });
    expect(geometry.player.height).toBeLessThanOrEqual(80);
    expect(geometry.time.right).toBeLessThanOrEqual(geometry.play.x);
    expect(geometry.time.y).toBeGreaterThan(geometry.play.y);
    expect(geometry.time.height).toBeLessThan(20);
    expect(geometry.song.y).toBeGreaterThanOrEqual(geometry.artist.bottom);
    expect(geometry.album.y).toBeGreaterThanOrEqual(geometry.song.bottom);
    expect(geometry.time.y + geometry.time.height / 2).toBeCloseTo(geometry.album.y + geometry.album.height / 2, 0);
    expect(geometry.song.height).toBeLessThan(20);
    expect(geometry.album.height).toBeLessThan(20);
    expect(geometry.icon.x + geometry.icon.width / 2).toBeCloseTo(geometry.play.x + geometry.play.width / 2, 0);
    expect(geometry.icon.y + geometry.icon.height / 2).toBeCloseTo(geometry.play.y + geometry.play.height / 2, 0);
    expect(geometry.iconTransform).toBe('none');
    expect(geometry.lowerPlayTarget).toBe(true);
    expect(await this.hasNoHorizontalOverflow()).toBe(true);
  }

  async expectPlayerPreviewReadable() {
    await expect(this.playerPreview).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- compare the three metadata rows in the rendered shared preview.
    const rows = await this.playerPreview.evaluate(preview =>
      ['artist', 'title', 'album'].map(name => preview.querySelector(`[data-player-preview-${name}]`).getBoundingClientRect().toJSON()));
    expect(rows[1].y).toBeGreaterThanOrEqual(rows[0].bottom);
    expect(rows[2].y).toBeGreaterThanOrEqual(rows[1].bottom);
    for (const row of rows) expect(row.width).toBeGreaterThan(40);
  }

  async expectApprovedAlbumOverview(layout) {
    await expect(this.albumOverview).toBeVisible();
    await expect(this.backButton).toBeVisible();
    await expect(this.albumCoverSearch).toBeVisible();
    await expect(this.albumQuickSearch).toBeVisible();
    const art = await this.albumCover.boundingBox();
    const back = await this.backButton.boundingBox();
    const search = await this.albumCoverSearch.boundingBox();
    const quick = await this.albumQuickSearch.boundingBox();
    const overview = await this.albumOverview.boundingBox();
    const table = await this.trackTable.boundingBox();
    expect(art.width).toBeCloseTo(art.height, 0);
    expect(back.y).toBeCloseTo(art.y, 0);
    expect(back.x + back.width).toBeLessThanOrEqual(art.x);
    expect(quick.x + quick.width).toBeCloseTo(overview.x + overview.width, 0);
    await expect(this.albumCover.locator('.track-modal-cover-tool')).toHaveCount(0);
    await expect(this.albumIdentityTitle).toHaveCSS('outline-style', 'none');
    if (layout === 'stacked_bar') {
      expect(search.y).toBeCloseTo(quick.y, 0);
      expect(search.x + search.width).toBeLessThan(quick.x);
      expect(quick.y + quick.height).toBeCloseTo(art.y + art.height, 0);
      expect(table.y - (art.y + art.height)).toBeLessThan(40);
    } else {
      expect(search.y).toBeCloseTo(art.y, 0);
      expect(search.x).toBeCloseTo(quick.x, 0);
      expect(quick.y).toBeGreaterThanOrEqual(search.y + search.height);
      await expect(this.albumIdentity.locator('.album-details-header__eyebrow')).toHaveText('Northlight • 2026');
      await expect(this.albumIdentitySummary).not.toBeVisible();
    }
    expect(await this.hasNoHorizontalOverflow()).toBe(true);
  }

  async expectEmptyPlayerComposition() {
    await expect(this.playerEmptyMessage).toBeVisible();
    await expect(this.playerEmptyMessage).toHaveText('Nothing is playing');
    await expect(this.playerPlay).toBeDisabled();
    // parity-check: allow-read-only-measurement-evaluate -- sample both centerlines in one frame while the shared player height animates.
    const { message, play } = await this.player.evaluate(player => ({
      message: player.querySelector('[data-player-elsewhere] .player-elsewhere-label').getBoundingClientRect().toJSON(),
      play: player.querySelector('#player-play').getBoundingClientRect().toJSON(),
    }));
    expect(message.y + message.height / 2).toBeCloseTo(play.y + play.height / 2, 0);
    expect(message.x + message.width).toBeLessThanOrEqual(play.x);
    await expect(this.playerTime).not.toBeVisible();
    await expect(this.timeline).not.toBeVisible();
    expect(await this.hasNoHorizontalOverflow()).toBe(true);
  }

  async expectGalleryAlbumInventory(titles, lastTitle) {
    // A virtual gallery mounts its viewport, not the entire library at once.
    const labels = this.galleryCards.locator('.album-title-button');
    await expect(labels.first()).toBeVisible();
    const seen = new Set(await labels.allTextContents());
    await this.scrollRegion('gallery', 1400);
    await expect(this.galleryCards.getByRole('button', { name: lastTitle, exact: true })).toBeVisible();
    for (const title of await labels.allTextContents()) seen.add(title);
    expect([...seen].map(title => title.trim()).sort()).toEqual([...titles].sort());
  }

  async expectPlayerPreviewPinned(preview, maximumTop) {
    // wheel() dispatches input but does not wait for the browser's scroll frame.
    // Keep the original geometry bounds; wait through the normal assertion policy.
    await expect(preview).toBeVisible();
    await expect.poll(async () => (await preview.boundingBox())?.y ?? Number.POSITIVE_INFINITY)
      .toBeLessThan(maximumTop);
    const bounds = await preview.boundingBox(), header = await this.pageTitle.boundingBox();
    expect(bounds.y).toBeGreaterThanOrEqual(header.y);
    expect(bounds.y).toBeLessThan(maximumTop);
  }

  async selectView(view) {
    if (!['cards', 'covers', 'list'].includes(view)) throw new TypeError('Unknown gallery view');
    await this.activeView.click();
    await this.viewCluster.locator(`[data-gallery-view-choice="${view}"]`).click();
    await expect(this.viewCluster).not.toHaveClass(/is-open/);
  }

  // The tree row of exactly this artist, not one whose longer name contains it.
  artist(name) {
    return this.page.locator(`#sidebar-list [data-sidebar-artist=${JSON.stringify(name)}]`).first();
  }

  treeArtistNames() {
    // parity-check: allow-read-only-measurement-evaluate -- reads the rendered tree rows' artist identities.
    return this.page.locator('#sidebar-list [data-sidebar-artist]')
      .evaluateAll(links => links.map(link => link.getAttribute('data-sidebar-artist')));
  }

  async expectSourcesDot(shown) {
    if (!shown) {
      await expect(this.sourcesButton).not.toHaveAttribute('data-indicator');
      await expect(this.sourcesButton).not.toHaveAttribute('aria-description');
      return;
    }
    await expect(this.sourcesButton).toHaveAttribute('data-indicator', 'dot');
    await expect(this.sourcesButton).toHaveAttribute('aria-description', 'Some sources hidden');
    expect(await this.indicatorDot(this.sourcesButton)).toMatchObject(PAINTED_INDICATOR_DOT);
  }

  /** The search button's query dot (owner-approved indicator dot): marked, described and painted, or none at all. */
  async expectSearchDot(shown) {
    if (!shown) {
      await expect(this.searchButton).not.toHaveAttribute('data-indicator');
      await expect(this.searchButton).not.toHaveAttribute('aria-description');
      expect((await this.indicatorDot(this.searchButton)).content).toBe('none');
      return;
    }
    await expect(this.searchButton).toHaveAttribute('data-indicator', 'dot');
    await expect(this.searchButton).toHaveAttribute('aria-description', 'Search query present');
    expect(await this.indicatorDot(this.searchButton)).toMatchObject(PAINTED_INDICATOR_DOT);
  }

  async indicatorDot(button) {
    // parity-check: allow-read-only-measurement-evaluate -- the dot must actually be painted, not only marked in state.
    return button.evaluate(node => {
      const css = getComputedStyle(node, '::before');
      return {
        content: css.content, width: css.width, height: css.height, background: css.backgroundColor,
        boxShadow: css.boxShadow, borderWidth: css.borderTopWidth,
        // The open ring lies on the trigger's border box; its interior fills the box inside the ring's line.
        openInteriorWidth: node.getBoundingClientRect().width
          - 2 * (parseFloat(getComputedStyle(node).getPropertyValue('--trigger-anchor-line')) || 2),
      };
    });
  }

  async setSource(label, on) {
    await this.switchSource(label, on);
    await this.expectSourcesMenuOpen();
    await this.closeSourcesMenu();
  }

  /** Opens Sources and sets one source's switch, leaving the menu open. */
  async switchSource(label, on) {
    await this.revealHeaderActions();
    await this.sourcesButton.click();
    const source = this.page.locator('#gallery-sources-menu').getByRole('switch', { name: label, exact: true });
    if ((await source.getAttribute('aria-checked')) !== String(on)) await source.click();
    await expect(source).toHaveAttribute('aria-checked', String(on));
  }

  /**
   * Resolves once a Sources switch on an artist page has refreshed that page and, when the server answered before
   * the root tree was built, the tree it named (root_sidebar_followup_endpoint). Start it before the switch.
   */
  waitForArtistPageSourceRefresh() {
    const seen = [];
    const record = response => { if (new URL(response.url()).pathname === '/view-data') seen.push(response); };
    this.page.on('response', record);
    return async () => {
      try {
        await expect.poll(async () => {
          const artistPage = seen.find(response => new URL(response.url()).searchParams.get('root_sidebar') === '1');
          if (!artistPage) return 'waiting for the artist page';
          const tree = String((await artistPage.json()).root_sidebar_followup_endpoint || '');
          return !tree || seen.some(response => response.url().endsWith(tree)) ? 'settled' : 'waiting for the root tree';
        }, { message: 'the Sources switch never refreshed the artist page and its tree' }).toBe('settled');
      } finally {
        this.page.off('response', record);
      }
    };
  }

  async expectSourcesMenuOpen() {
    await expect(this.page.locator('#gallery-sources-menu')).toBeVisible();
    await expect(this.sourcesButton).toHaveAttribute('aria-expanded', 'true');
    // No dot while the menu is open, even with a source off; the open highlight keeps its whole interior. The open
    // ring is painted a frame after the switch flips, so wait for it instead of reading once (12-05: read as auto).
    await expect.poll(async () => {
      const ring = await this.indicatorDot(this.sourcesButton);
      return Math.abs(parseFloat(ring.width) - ring.openInteriorWidth) < 0.5;
    }, { message: 'the open Sources trigger never painted its open ring' }).toBe(true);
    const open = await this.indicatorDot(this.sourcesButton);
    expect(parseFloat(open.width)).toBeCloseTo(open.openInteriorWidth, 0);
    expect(open.background).not.toBe('rgb(100, 168, 255)');
  }

  async closeSourcesMenu() {
    await this.page.keyboard.press('Escape');
    await expect(this.page.locator('#gallery-sources-menu')).not.toBeVisible();
  }

  utilityTab(name) {
    if (!['appearance', 'integrations', 'problematic-files', 'rules'].includes(name)) {
      throw new TypeError('Unknown utility tab');
    }
    return this.page.locator(`#utility-modal [data-utility-tab="${name}"]`);
  }

  async openSettings() {
    await this.revealHeaderActions();
    await this.settingsButton.click();
    await this.utilitiesButton.click();
    await expect(this.utilitiesPage).toBeVisible();
  }

  async backOwnsHit() {
    // parity-check: allow-read-only-measurement-evaluate -- verify the real mobile navigation target is unobscured.
    return this.backButton.evaluate(button => {
      const bounds = button.getBoundingClientRect();
      return bounds.width > 0 && bounds.height > 0 && button.contains(document.elementFromPoint(
        bounds.left + bounds.width / 2, bounds.top + bounds.height / 2,
      ));
    });
  }

  async diagnosticState() {
    // parity-check: allow-read-only-measurement-evaluate -- capture existing view and computed geometry without mutating production state.
    return this.page.evaluate(() => {
      const selectors = ['#artist-family-panel', '.player-shell', '.player-play-cluster', '#player-play', '#player-time', '#shell-navigation-rail'];
      const nodes = Object.fromEntries(selectors.map(selector => {
        const el = document.querySelector(selector);
        if (!el) return [selector, null];
        const style = getComputedStyle(el), box = el.getBoundingClientRect();
        return [selector, { hidden: el.hidden, classes: el.className, x: box.x, y: box.y, width: box.width, height: box.height,
          display: style.display, opacity: style.opacity, visibility: style.visibility, gridColumns: style.gridTemplateColumns, position: style.position }];
      }));
      return { nodes, url: location.href, selectedArtist: state.view.selected_artist, query: state.view.query,
        activeSurface: galleryMainSurfaceController?.current()?.key, pendingView: state.ui.pendingViewTransition,
        pendingRequest: state.ui.activeViewRequestUrl, searchTimer: Boolean(state.ui.pendingSelectedArtistReconcileTimer) };
    });
  }

  async galleryTitleFits() {
    // parity-check: allow-read-only-measurement-evaluate -- measure the visible title beside its real gallery controls.
    return this.galleryContextName.evaluate(title => title.scrollWidth <= title.clientWidth);
  }

  async librarySectionLabelsFit() {
    // parity-check: allow-read-only-measurement-evaluate -- measure the requested single drawer heading.
    return this.artistHeading.evaluate(heading => heading.scrollWidth <= heading.clientWidth);
  }

  async artistDrawerGeometry() {
    // parity-check: allow-read-only-measurement-evaluate -- measure the rendered drawer and its real scroll owner.
    return this.artistRail.evaluate((rail) => {
      const bounds = rail.getBoundingClientRect();
      const list = rail.querySelector('#sidebar-list');
      return {
        x: bounds.x,
        right: bounds.right,
        width: bounds.width,
        viewportWidth: window.innerWidth,
        documentScrollWidth: document.documentElement.scrollWidth,
        listClientWidth: list?.clientWidth || 0,
        listScrollWidth: list?.scrollWidth || 0,
        listScrollTop: list?.scrollTop || 0,
        listScrollHeight: list?.scrollHeight || 0,
        listClientHeight: list?.clientHeight || 0,
      };
    });
  }

  async dismissArtistDrawerThroughBackdrop() {
    const [rail, backdrop] = await Promise.all([
      this.artistRail.boundingBox(),
      this.artistBackdrop.boundingBox(),
    ]);
    if (!rail || !backdrop) throw new Error('Artist drawer backdrop is not visible.');
    const x = Math.min(backdrop.x + backdrop.width - 8, rail.x + rail.width + 24);
    const y = Math.min(backdrop.y + backdrop.height - 8, rail.y + 48);
    await this.page.mouse.click(x, y);
  }

  // A phone search opens the Artists drawer over its results by design; close it to reach the gallery.
  async closeArtistDrawerIfOpen() {
    if ((await this.artistRail.getAttribute('aria-hidden')) !== 'false') return;
    await this.dismissArtistDrawerThroughBackdrop();
    await expect(this.artistRail).toHaveAttribute('aria-hidden', 'true');
  }

  async scrollArtistTreeToEnd() {
    await this.artistList.hover();
    await this.page.mouse.wheel(0, 100_000);
    await expect.poll(async () => (await this.artistDrawerGeometry()).listScrollTop).toBeGreaterThan(0);
  }

  // A real one-finger horizontal swipe across the full artwork: 'left' asks for the next cover, 'right' the previous.
  async swipeFullArtwork(direction) {
    const box = await this.fullArtwork.boundingBox();
    const y = box.y + box.height / 2;
    const [from, to] = direction === 'left' ? [0.8, 0.2] : [0.2, 0.8];
    const x = fraction => box.x + box.width * fraction;
    const cdp = await this.page.context().newCDPSession(this.page);
    try {
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: x(from), y, id: 0 }] });
      for (let step = 1; step <= 8; step++) {
        await cdp.send('Input.dispatchTouchEvent', {
          type: 'touchMove', touchPoints: [{ x: x(from + (to - from) * step / 8), y, id: 0 }],
        });
      }
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    } finally { await cdp.detach(); }
  }

  async longPressAlbum(title = null) {
    const card = title ? this.galleryCards.filter({ has: this.page.getByRole('button', { name: title, exact: true }) }) : this.galleryCards.first();
    const box = await card.boundingBox();
    const cdp = await this.page.context().newCDPSession(this.page);
    try {
      await cdp.send('Input.synthesizeTapGesture', {
        x: box.x + box.width / 2, y: box.y + Math.min(30, box.height / 2),
        duration: 1000, gestureSourceType: 'touch',
      });
    } finally { await cdp.detach(); }
  }

  async dismissAlbumContextMenu() {
    await this.page.keyboard.press('Escape');
    await expect(this.albumContextMenu).toBeHidden();
  }

  // The rendered lines of a gallery card title, for the two-line clamp (D2 U2).
  async cardTitleLines(title) {
    const button = this.galleryCards.getByRole('button', { name: title, exact: true });
    // parity-check: allow-read-only-measurement-evaluate -- reads the rendered line boxes of a real card title.
    const { rects, bottom, width, clamped } = await button.evaluate((node) => {
      const range = document.createRange();
      range.selectNodeContents(node.querySelector('[data-gallery-metadata-text]'));
      return {
        rects: Array.from(range.getClientRects(), ({ top, left, right }) => ({ top, left, right })),
        bottom: node.getBoundingClientRect().bottom,
        width: node.clientWidth,
        clamped: node.classList.contains('gallery-card__title--clamped'),
      };
    });
    const rows = [];
    for (const rect of rects) {
      const row = rows.find((item) => Math.abs(item.top - rect.top) < 2);
      if (row) row.right = Math.max(row.right, rect.right); else rows.push(rect);
    }
    return { width, visible: rows.filter((row) => row.top < bottom - 2).map((row) => row.right - row.left), clamped };
  }

  async nativePinch(scale) {
    const box = await this.galleryScroll.boundingBox();
    const center = { x: box.x + box.width / 2, y: box.y + Math.min(150, box.height / 2) };
    const cdp = await this.page.context().newCDPSession(this.page);
    const points = span => [0, 1].map(index => ({ x: center.x + (index ? 1 : -1) * span / 2, y: center.y, id: index }));
    try {
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: points(110) });
      for (let step = 1; step <= 12; step++) await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: points(110 * (1 + (scale - 1) * step / 12)) });
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    } finally { await cdp.detach(); }
  }

  async expectGridColumns(count) {
    // parity-check: allow-read-only-measurement-evaluate -- count computed grid tracks after a real gesture.
    await expect.poll(async () => (await this.galleryGrid.evaluate(grid => getComputedStyle(grid).gridTemplateColumns)).split(' ').length).toBe(count);
    // parity-check: allow-read-only-measurement-evaluate -- pinch changes application density, not browser magnification.
    expect(await this.page.evaluate(() => window.visualViewport.scale)).toBe(1);
  }

  async selectColumns(columns) {
    if (![1, 2, 3].includes(columns)) throw new TypeError('Invalid column count');
    await this.nativePinch(.45);
    await this.expectGridColumns(3);
    if (columns < 3) await this.nativePinch(columns === 2 ? 1.4 : 1.8);
    await this.expectGridColumns(columns);
  }

  async revealHeaderActions() {
    if (await this.searchInput.isVisible()) {
      await this.searchInput.fill('');
      await this.searchInput.press('Escape');
    }
  }

  async selectUtility(section) {
    if (!['problematic-files', 'rules', 'loops', 'log-history', 'appearance', 'integrations'].includes(section)) throw new TypeError('Invalid section');
    await this.settingsSectionsButton.click();
    await this.settingsDrawer.locator(`[data-mobile-settings-choice="${section}"]`).click();
    await expect(this.settingsDrawer).not.toBeVisible();
  }

  problematicAlbum(title) {
    return this.utilitiesPage.locator('[data-problematic-album-key]').filter({ hasText: title }).first();
  }

  // Problematic Files -> album -> its name, which opens that album's Album Details page.
  async openProblematicAlbumDetails(title) {
    await this.openSettings();
    await this.selectUtility('problematic-files');
    await this.problematicAlbum(title).tap();
    await expect(this.problematicAlbumDetailsLink).toHaveText(title);
    await this.problematicAlbumDetailsLink.tap();
    await expect(this.albumPage).toBeVisible();
    await expect(this.pageTitle).toHaveText(title);
  }

  async selectSubsection(key) {
    if (!['library', 'lastfm', 'backgrounds', 'seekbar', 'selection-accent', 'alerts', 'album-page', 'version-exceptions', 'problem-ignores'].includes(key)) throw new TypeError('Invalid subsection');
    await this.subsectionButton.click();
    await this.subsectionMenu.locator(`[data-mobile-subsection="${key}"]`).click();
    await expect(this.subsectionMenu).not.toBeVisible();
  }

  async openPassword() {
    await this.settingsButton.click();
    await this.adminLink.click();
    await this.accountNavToggle.click();
    await this.accountLink.click();
    await expect(this.securityHeading).toBeVisible();
  }

  // The drawer's mode buttons only show a tree; library-wide Loose Tracks opens from its tree item.
  async openLooseTracksFromDrawer() {
    if ((await this.artistRail.getAttribute('aria-hidden')) !== 'false') await this.libraryButton.click();
    await expect(this.artistRail).toHaveAttribute('aria-hidden', 'false');
    await this.collectionsModeButton.click();
    await this.collectionsLibraryWideLooseTracksButton.click();
  }

  async search(query) {
    if (!(await this.searchInput.isVisible())) await this.searchButton.click();
    await this.searchInput.fill(query);
    await this.searchInput.press('Enter');
    await expect(this.galleryCards.first()).toBeVisible();
  }

  // Choosing the artist in the tree selects it explicitly (a search only auto-selects its top match).
  async selectRailArtist(name) {
    if ((await this.artistRail.getAttribute('aria-hidden')) !== 'false') await this.libraryButton.click();
    await expect(this.artistRail).toHaveAttribute('aria-hidden', 'false');
    const target = this.railArtistNamed(name).first();
    await target.scrollIntoViewIfNeeded();
    await target.click();
    // An artist with family shows "<artist> family" while its family is combined.
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    await expect(this.galleryContextName).toHaveText(new RegExp(`^${escaped}(?: family)?$`, 'u'));
  }

  async openAlbumBody(title) {
    const card = this.galleryCards.filter({ has: this.page.getByRole('button', { name: title, exact: true }) });
    await card.locator('.album-meta-row').click();
    await expect(this.trackTable).toBeVisible();
  }

  async openFirstAlbumBody() {
    await this.galleryCards.first().locator('.album-meta-row').click();
    await expect(this.trackTable).toBeVisible();
  }

  async playRow(index) { await this.albumRows.nth(index).locator('.album-track-table__title').click(); }

  /** Album Details' track list as it reads from top to bottom: each disc heading, subsection heading, song (its
   *  shown number and title) and length line. */
  async albumTrackList() {
    // parity-check: allow-read-only-measurement-evaluate -- read the open track table's headings, songs and length lines in order
    return this.albumDetailsTrackLines.evaluateAll((nodes) => nodes.map((node) => {
      const text = (element) => String(element?.textContent || '').replace(/\s+/gu, ' ').trim();
      if (node.matches('.album-track-table__disc-heading')) return `disc: ${text(node)}`;
      if (node.matches('.album-track-table__section-title')) return `section: ${text(node)}`;
      if (node.matches('.album-track-table__row')) {
        const number = text(node.querySelector('.album-track-table__number')).match(/\d+/u)?.[0] || '';
        // A title with a badge has its text in an element of its own; any other title's text comes first in it.
        const title = node.querySelector('.album-track-table__title');
        const own = title?.querySelector('.album-track-table__title-text') || title;
        return `song: ${number} ${text(own?.firstChild)}`;
      }
      return `length: ${text(node)}`;
    }));
  }

  async scrollRegion(region, delta) {
    const target = region === 'album' ? this.pageOutlet : region === 'cover' ? this.coverBody : this.galleryScroll;
    await target.hover();
    const before = await this.readScroll(target);
    await this.page.mouse.wheel(0, delta);
    // wheel() dispatches input but does not wait for the browser to apply the scroll: wait until the region holds
    // still having moved in the wheel's direction, or having no room left to move that way.
    await expect.poll(async () => {
      const settled = await this.readSettledScroll(target, Math.sign(delta));
      return settled !== null && (settled.room === 0 || Math.sign(settled.total - before) === Math.sign(delta));
    }).toBe(true);
  }

  async readScroll(region) {
    // parity-check: allow-read-only-measurement-evaluate -- read actual native scroll owners.
    return region.evaluate(node => [node, ...node.querySelectorAll('*')].reduce((total, item) => total + item.scrollTop, 0));
  }

  async readSettledScroll(region, direction) {
    // parity-check: allow-read-only-measurement-evaluate -- read native scroll positions once they hold across two frames.
    return region.evaluate(async (node, way) => {
      const owners = [node, ...node.querySelectorAll('*')];
      const total = () => owners.reduce((sum, item) => sum + item.scrollTop, 0);
      const first = total();
      await new Promise(requestAnimationFrame);
      await new Promise(requestAnimationFrame);
      if (total() !== first) return null;
      const scrollable = owners.filter(item => /auto|scroll|overlay/.test(getComputedStyle(item).overflowY));
      const room = scrollable.reduce((sum, item) => sum + Math.max(0, way > 0 ? item.scrollHeight - item.clientHeight - item.scrollTop : item.scrollTop), 0);
      return { total: first, room: Math.floor(room) };
    }, direction);
  }

  // 'collections' names the Custom Collections view, the tree that lists Loose Tracks.
  navigationModeButton(mode) {
    const value = mode === 'collections' ? 'custom-collections' : mode;
    return this.artistRail.locator(`.library-navigation-mode-rail [data-library-navigation-mode="${value}"]`);
  }

  railArtistNamed(name) {
    return this.artistRail.locator(`#sidebar-list [data-sidebar-artist=${JSON.stringify(name)}]`);
  }

  async readGalleryCardKeys() {
    // parity-check: allow-read-only-measurement-evaluate -- read the mounted gallery card identities in order
    return this.galleryTracklistOpeners.evaluateAll(
      (nodes) => nodes.map((node) => node.getAttribute('data-album-key') || node.textContent.trim()),
    );
  }

  // Counts gallery DOM changes from now on; read with readGalleryMutationCount and end with
  // stopGalleryMutationCount in a finally.
  async startGalleryMutationCount() {
// parity-check: allow-read-only-measurement-evaluate -- counts child-list mutation records under the gallery; listens only
    return this.page.evaluateHandle((gallerySelector) => {
      let mutations = 0;
      const observer = new MutationObserver((records) => { mutations += records.length; });
      observer.observe(document.querySelector(gallerySelector), { childList: true, subtree: true });
      return { count: () => mutations, stop: () => observer.disconnect() };
    }, '#artist-groups');
  }

  async readGalleryMutationCount(observation) {
    // parity-check: allow-read-only-measurement-evaluate -- read the read-only gallery MutationObserver count
    return observation.evaluate((handle) => handle.count());
  }

  async stopGalleryMutationCount(observation) {
    await stopPageRecorder(observation);
  }

  // The shared GalleryBar slots: hamburger, its icon, Back, and the main text's start and baseline.
  async readHeaderSlots() {
    // parity-check: allow-read-only-measurement-evaluate -- read the slot boxes and the main-text run
    const { textRun, ...slots } = await this.page.evaluate((selectors) => {
      const shown = (el) => Boolean(el && !el.hidden && el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
      const pageHeader = document.querySelector(selectors.pageHeader);
      const header = shown(pageHeader) ? pageHeader : document.querySelector(selectors.galleryBar);
      const box = (el) => {
        const r = el.getBoundingClientRect();
        return { x: Math.round(r.x), y: Math.round(r.y), width: Math.round(r.width), height: Math.round(r.height) };
      };
      const menu = [...header.querySelectorAll(selectors.menu)].find(shown);
      const back = [...header.querySelectorAll(selectors.back)].find(shown);
      const title = header.querySelector(selectors.title);
      const textNode = [...title.childNodes].find((node) => node.nodeType === 3 && node.textContent.trim()) || title;
      const range = document.createRange();
      range.selectNodeContents(textNode);
      const textBox = range.getBoundingClientRect();
      return {
        menu: menu ? box(menu) : null,
        menuIcon: menu ? box(menu.querySelector(selectors.menuIcon)) : null,
        back: back ? box(back) : null,
        text: title.textContent.trim(),
        textX: Math.round(textBox.x),
        // The baseline sits beside the text itself, so it is read from the text run, not the (flex) title.
        textRun: { top: textBox.top, font: getComputedStyle(textNode.nodeType === 3 ? textNode.parentElement : textNode).font, text: textNode.textContent },
      };
    }, {
      pageHeader: '#mobile-page-header',
      galleryBar: '[data-gallery-bar-instance="gallery"]',
      menu: '#mobile-library-button, #mobile-page-library-button, #mobile-settings-button',
      back: '[data-mobile-back]',
      title: '#mobile-page-title, [data-gallery-context-name]',
      menuIcon: 'svg',
    });
    const [baseline] = await resolveTextBaselines(this.page, [textRun]);
    return { ...slots, baseline: Math.round(baseline) };
  }

  async readTreeArtistNames() {
    // parity-check: allow-read-only-measurement-evaluate -- read the mounted Artists tree entry names in order
    return this.artistTreeEntries.evaluateAll(
      (nodes) => nodes.map((node) => node.getAttribute('data-sidebar-artist')),
    );
  }

  // One album's title on its card, by the album's key.
  galleryCardTitle(albumKey) {
    return this.galleryCardTitles.and(this.page.locator(`[data-album-key=${JSON.stringify(albumKey)}]`));
  }

  async readGalleryCardKeys() {
    // parity-check: allow-read-only-measurement-evaluate -- read the drawn cards' album keys in order, at one moment
    return this.galleryCardTitles.evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-album-key')));
  }

  async readPageHeaderSummaryGeometry() {
    // parity-check: allow-read-only-measurement-evaluate -- read the settled phone page-header title and count geometry
    return this.page.evaluate(() => {
      const box = (id) => document.getElementById(id).getBoundingClientRect();
      const t = box('mobile-page-title'), s = box('mobile-page-summary');
      // The phone page header is the shared mobile-primary bar (e84060a4d): its count line is pulled 4px up
      // into the title's line box (mobile-layout.css, MOBILE-SETTINGS-HEADER 2), so it counts as below the
      // title when its line's centre is under the title box, never beside it.
      return { below: s.top + (s.height / 2) >= t.bottom, height: s.height, inView: s.bottom <= window.innerHeight && s.top >= 0 };
    });
  }

  async hasNoHorizontalOverflow() {
    // parity-check: allow-read-only-measurement-evaluate -- measure rendered document width without changing application state.
    return this.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
  }

  // The Gallery header's name, sub-line and actions as drawn: their boxes, the name's line count and whether it is cut,
  // and whether the Artist Family button is drawn at all.
  async readGalleryHeaderLayout() {
    // parity-check: allow-read-only-measurement-evaluate -- read the Gallery header's drawn name, sub-line and actions
    return this.page.locator('[data-gallery-bar-instance="gallery"]').evaluate((bar) => {
      const shown = (element) => Boolean(element && element.getClientRects().length && getComputedStyle(element).visibility !== 'hidden');
      const box = (element) => {
        if (!shown(element)) return null;
        const rect = element.getBoundingClientRect();
        return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right, height: rect.height };
      };
      const name = bar.querySelector('[data-gallery-context-name]');
      const lineHeight = Number.parseFloat(getComputedStyle(name).lineHeight) || name.getBoundingClientRect().height;
      const subLine = [...bar.querySelectorAll('[data-gallery-context-mobile-summary], [data-gallery-context-summary]')]
        .find((element) => shown(element) && element.textContent.trim());
      const family = bar.querySelector('[data-gallery-bar-action="artist-family"]');
      return {
        kind: bar.dataset.galleryContextKind,
        controlsBelow: bar.classList.contains('is-controls-below'),
        name: name.textContent,
        nameBox: box(name),
        nameLines: Math.round(name.getBoundingClientRect().height / lineHeight),
        nameCut: name.scrollWidth > name.clientWidth + 1,
        // Its parts as drawn, one after another: the dot between two parts is drawn by CSS, not text.
        subLine: subLine ? [...subLine.childNodes].map((node) => node.textContent.replace(/\s+/gu, ' ').trim()).filter(Boolean).join(' ') : '',
        subLineBox: box(subLine),
        actionsBox: box(bar.querySelector('.gallery-bar__actions')),
        familyDrawn: shown(family),
      };
    });
  }


  collapsedRailViewButton(mode) {
    return this.page.locator(`#shell-navigation-compact [data-library-navigation-mode="${mode}"]`);
  }

}
