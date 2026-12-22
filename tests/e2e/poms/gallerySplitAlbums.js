import { BasePage } from './basePage.js';

// The Album Types menu's three-position "Split albums" switch and the gallery's section labels.
export class GallerySplitAlbums extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.albumTypesTrigger = page.locator('[data-gallery-bar-instance="gallery"] [data-gallery-bar-action="album-types"]');
    this.albumTypesMenu = page.locator('#gallery-album-types-menu');
    this.splitSwitch = this.albumTypesMenu.locator('[data-gallery-split-albums]');
    this.splitLabel = this.splitSwitch.locator('[data-gallery-split-albums-label]');
    this.splitTrack = this.splitSwitch.locator('.gallery-switch__track');
    this.sectionTitles = page.locator('#artist-groups .artist-subsection-title');
  }

  card(album) {
    return this.page.locator('#artist-groups .album-card').filter({ hasText: album });
  }

  async readSwitchLook() {
    // parity-check: allow-read-only-measurement-evaluate -- read the switch's painted track and label colours
    return this.splitSwitch.evaluate(control => ({
      track: getComputedStyle(control.querySelector('.gallery-switch__track')).backgroundColor,
      label: getComputedStyle(control).color,
    }));
  }
}
