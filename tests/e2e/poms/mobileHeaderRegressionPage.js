import { expect } from '@playwright/test';
import { MobileHeaderPage } from './mobileHeaderPage.js';

export class MobileHeaderRegressionPage extends MobileHeaderPage {
  async expectHomePeriodOnNameLine() {
    const button = await this.libraryButton.boundingBox();
    const bar = await this.mainGalleryBar.boundingBox();
    expect(button.width).toBeGreaterThanOrEqual(40);
    expect(button.height).toBeGreaterThanOrEqual(40);
    expect(button.x).toBeCloseTo(bar.x, 0);
    // Owner (2026-12-29): the Recent tab starts at the bar's edge; the period dropdown is small and ends the name's line.
    const recent = await this.recentTab.boundingBox();
    const name = await this.galleryContextName.boundingBox();
    const period = await this.homePeriodBox.boundingBox();
    expect(recent.x).toBeCloseTo(bar.x, 0);
    expect(period.x + period.width).toBeCloseTo(bar.x + bar.width, 0);
    expect(period.width, 'a small dropdown').toBeLessThanOrEqual(144);
    expect(name.x + name.width, 'beside the name').toBeLessThanOrEqual(period.x);
    expect(period.y + period.height, 'above the tabs').toBeLessThanOrEqual(recent.y);
  }

  async labelGeometry(artist) {
    // parity-check: allow-read-only-measurement-evaluate -- atomically observe virtualized label and clipping viewport.
    return this.page.locator('[data-scroll-artist]').evaluateAll((sections, name) => {
      const section = sections.find(node => node.dataset.scrollArtist === name);
      const label = section?.querySelector('.artist-name');
      const scroll = document.getElementById('albums-scroll');
      if (!label || !scroll) return null;
      const bounds = label.getBoundingClientRect(), viewport = scroll.getBoundingClientRect();
      const lines = new Set(), walker = document.createTreeWalker(label, NodeFilter.SHOW_TEXT);
      let text;
      while ((text = walker.nextNode())) if (text.textContent.trim()) {
        const range = document.createRange(); range.selectNodeContents(text);
        for (const rect of range.getClientRects()) if (rect.height > 0) lines.add(Math.round(rect.top));
      }
      return { top: bounds.top, bottom: bounds.bottom, height: bounds.height,
        lineCount: lines.size, viewportTop: viewport.top,
        viewportHeight: viewport.height, scrollTop: scroll.scrollTop };
    }, artist);
  }

  async wheelAndSettle(delta) {
    const bounds = await this.galleryScroll.boundingBox();
    // parity-check: allow-read-only-measurement-evaluate -- observe native scroll completion without setting scroll offsets.
    const before = await this.galleryScroll.evaluate(node => node.scrollTop);
    await this.page.mouse.move(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2);
    await this.page.mouse.wheel(0, delta);
    let last = before, stable = 0;
    await expect.poll(async () => {
      // parity-check: allow-read-only-measurement-evaluate -- sample native scrolling stability.
      const value = await this.galleryScroll.evaluate(node => node.scrollTop);
      stable = value !== before && value === last ? stable + 1 : 0;
      last = value;
      return stable;
    }).toBeGreaterThanOrEqual(2);
  }

  async expectLabelBoundary(artist, previousArtist, wrapped, snapshot) {
    let geometry;
    for (let step = 0; step < 150; step++) {
      geometry = await this.labelGeometry(artist);
      if (geometry) break;
      const viewport = await this.galleryScroll.boundingBox();
      await this.wheelAndSettle(Math.round(viewport.height * .7));
    }
    expect(geometry, `Expected virtualized artist separator ${artist}`).not.toBeNull();
    if (wrapped) expect(geometry.lineCount).toBeGreaterThan(1);
    for (let attempt = 0; attempt < 8; attempt++) {
      geometry = await this.labelGeometry(artist);
      if (geometry && geometry.bottom > geometry.viewportTop && geometry.bottom <= geometry.viewportTop + 8) break;
      expect(geometry).not.toBeNull();
      await this.wheelAndSettle(Math.round(geometry.bottom - geometry.viewportTop - 4));
    }
    geometry = await this.labelGeometry(artist);
    expect(geometry.bottom).toBeGreaterThan(geometry.viewportTop);
    expect(geometry.bottom).toBeLessThanOrEqual(geometry.viewportTop + 8);
    await expect(this.galleryContextName).toHaveText(previousArtist);
    await snapshot(`sticky-${wrapped ? 'wrapped' : 'plain'}-partial`);
    await this.wheelAndSettle(Math.ceil(geometry.bottom - geometry.viewportTop + 2));
    geometry = await this.labelGeometry(artist);
    expect(geometry.bottom).toBeLessThanOrEqual(geometry.viewportTop);
    expect(geometry.bottom).toBeGreaterThanOrEqual(geometry.viewportTop - 8);
    await expect(this.galleryContextName).toHaveText(artist);
    await snapshot(`sticky-${wrapped ? 'wrapped' : 'plain'}-hidden`);
    await this.wheelAndSettle(-Math.ceil(geometry.viewportTop - geometry.bottom + 4));
    geometry = await this.labelGeometry(artist);
    expect(geometry.bottom).toBeGreaterThan(geometry.viewportTop);
    await expect(this.galleryContextName).toHaveText(previousArtist);
    await snapshot(`sticky-${wrapped ? 'wrapped' : 'plain'}-reverse-partial`);
  }
}
