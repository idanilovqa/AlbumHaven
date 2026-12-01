// Home from the in-library Settings and admin pages (owner, sandbox2).
export class LibraryHomeFromSettings {
  constructor(page) {
    this.page = page;
    this.settingsHost = page.locator('[data-settings-host]:not([hidden])');
    this.homeLogo = page.locator('a.app-bar-brand:visible').first();
    this.searchInput = page.locator('#search-input');
    this.galleryTitle = page.locator('[data-gallery-bar-instance="gallery"] .gallery-bar__title');
    this.albumCards = page.locator('#artist-groups .album-card');
    this.pageTitle = this.settingsHost.locator('[data-settings-outlet] .gallery-bar__title');
    this.navToggle = this.settingsHost.locator('[data-settings-outlet] [data-settings-nav-toggle]');
    this.nav = this.settingsHost.locator('[data-settings-nav]');
    // The drawer's first control: focus lands here when it opens.
    this.navBackButton = this.nav.locator('[data-settings-nav-close]');
  }

  /** Frame-recorder probes for the Admin page title and its Settings navigation drawer. */
  get settingsProbes() {
    return {
      pageTitle: { selector: '[data-settings-host]:not([hidden]) [data-settings-outlet] .gallery-bar__title', visibleOnly: true, text: true },
      nav: { selector: '[data-settings-host] [data-settings-nav]', visibleOnly: true },
    };
  }

  navSection(section) {
    return this.nav.locator(`[data-settings-section="${section}"]`);
  }

  viewParameters() {
    const url = new URL(this.page.url());
    return { path: url.pathname, query: url.searchParams.get('q'), artist: url.searchParams.get('artist') };
  }
}
