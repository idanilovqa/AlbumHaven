import { expect } from '@playwright/test';
import { CapabilityPage } from './capabilityPage.js';

export class CapabilityPracticePage extends CapabilityPage {
  constructor(page) {
    super(page);
    this.artwork = page.locator('.utility-loop-detail-header .utility-detail-cover img');
    // A phone shows the song's artwork in its page header (owner demo feedback, mobile-layout.css).
    this.phoneArtwork = page.locator('#mobile-page-header #mobile-loop-page-cover img');
  }

  async expectOwnedArtwork(loopId, { phone = false } = {}) {
    const artwork = phone ? this.phoneArtwork : this.artwork;
    await expect(artwork).toBeVisible();
    await expect(artwork).toHaveAttribute('src', new RegExp(`loop_id=${loopId}(?:&|$)`));
    await expect(artwork).toHaveJSProperty('complete', true);
    // parity-check: allow-read-only-measurement-evaluate -- verify the real owned artwork decoded
    await expect.poll(() => artwork.evaluate(image => image.naturalWidth)).toBeGreaterThan(0);
  }
}
