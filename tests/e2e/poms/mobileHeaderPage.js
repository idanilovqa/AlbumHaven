import { expect } from '@playwright/test';
import { MobilePolishPage } from './mobilePolishPage.js';

/** Geometry checks for the shared GalleryBar, through normal mobile navigation. */
export class MobileHeaderPage extends MobilePolishPage {
  constructor(page) {
    super(page);
    this.galleryActions = this.mainGalleryBar.locator(':scope > .gallery-bar__actions');
  }

  async expectBorderlessNavigation() {
    await expect(this.libraryButton).toHaveCSS('border-top-width', '0px');
    await expect(this.libraryButton).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    await expect(this.libraryButton).toHaveCSS('box-shadow', 'none');
    const button = await this.libraryButton.boundingBox();
    const bar = await this.mainGalleryBar.boundingBox();
    const name = await this.galleryContextName.boundingBox();
    // The 40px bare hit area stands 2px below the first text line's middle, level with its lowercase letters, without stretching it.
    // parity-check: allow-read-only-measurement-evaluate -- measure the actual title's first line height, including wrapped long names.
    const lineHeight = await this.galleryContextName.evaluate(node => parseFloat(getComputedStyle(node).lineHeight));
    expect(button.x).toBeCloseTo(bar.x, 0);
    expect(name.x).toBeCloseTo(button.x + button.width + 6, 0);
    expect(button.y + button.height / 2).toBeCloseTo(name.y + lineHeight / 2 + 2, 0);
    expect(button.width).toBeGreaterThanOrEqual(40);
    expect(button.height).toBeGreaterThanOrEqual(40);
  }

  async expectHomeTabsTogether() {
    await expect(this.recentTab).toHaveAttribute('aria-selected', 'true');
    await expect(this.newReleasesTab).toBeEnabled();
    const recent = await this.recentTab.boundingBox();
    const releases = await this.newReleasesTab.boundingBox();
    const bar = await this.mainGalleryBar.boundingBox();
    expect(recent.x).toBeCloseTo(bar.x, 0);
    expect(releases.y).toBeCloseTo(recent.y, 0);
    expect(releases.x - recent.x - recent.width).toBeGreaterThanOrEqual(12);
    expect(releases.x - recent.x - recent.width).toBeLessThanOrEqual(28);
    await this.expectBorderlessNavigation();
  }

  /** Returns where the buttons and name went (see expectArtistHeaderControlsPlacement). */
  async expectCompactGalleryRows() {
    const placement = await this.expectArtistHeaderControlsPlacement();
    const actions = await this.galleryActions.boundingBox();
    const bar = await this.mainGalleryBar.boundingBox();
    const main = await this.mainSurface.boundingBox();
    expect(bar.y - main.y).toBeLessThanOrEqual(10);
    // The header ends with its count line; the buttons sit on the title line or on that count line.
    const artistCountLine = this.mainGalleryBar.locator('[data-gallery-context-mobile-summary]');
    const countLine = await artistCountLine.isVisible()
      ? artistCountLine : this.mainGalleryBar.locator('[data-gallery-context-summary]');
    const count = await countLine.boundingBox();
    expect(bar.y + bar.height - Math.max(count.y + count.height, actions.y + actions.height)).toBeLessThanOrEqual(8);
    expect(bar.x + bar.width).toBeLessThanOrEqual(this.page.viewportSize().width);
    await this.expectBorderlessNavigation();
    // Opening the view selector must not enlarge the compact header's row.
    await this.activeView.click();
    await expect(this.viewCluster).toHaveClass(/is-open/);
    expect((await this.mainGalleryBar.boundingBox()).height).toBeCloseTo(bar.height, 0);
    await this.page.keyboard.press('Escape');
    return placement;
  }
}
