import { expect } from '@playwright/test';
import { MobileGalleryPinchPage } from './mobileGalleryPinchPage.js';

/** Native two-finger input on an Album Details track table, and read-only painted evidence. */
export class MobileTrackTablePinchPage extends MobileGalleryPinchPage {
  constructor(page) {
    super(page);
    this.trackRows = page.locator('#mobile-page-outlet .album-track-table__row');
  }

  async table() {
    // parity-check: allow-read-only-measurement-evaluate -- read the painted table, rows and cells without changing DOM or app state.
    return this.pageOutlet.evaluate(outlet => {
      const rect = element => element.getBoundingClientRect().toJSON();
      const table = outlet.querySelector('.album-track-table');
      const rows = [...outlet.querySelectorAll('.album-track-table__row')].map(row => {
        const title = row.querySelector('.album-track-table__title');
        const duration = row.querySelector('[data-cdt-column="duration"]');
        return {
          title: title?.textContent.trim(),
          box: rect(row),
          titleEllipsized: Boolean(title) && title.scrollWidth > title.clientWidth + 1
            && getComputedStyle(title).textOverflow === 'ellipsis',
          durationWhole: Boolean(duration) && duration.scrollWidth <= duration.clientWidth + 1,
          durationRight: duration ? rect(duration).right : null,
        };
      });
      return {
        scale: Number(getComputedStyle(table).zoom),
        box: rect(table),
        viewportWidth: document.documentElement.clientWidth,
        pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        rows,
      };
    });
  }

  /** Fingers spread horizontally around the middle of a visible row. */
  async rowCenter(index) {
    const row = this.trackRows.nth(index);
    await expect(row).toBeVisible();
    const box = await row.boundingBox();
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  }

  tapRowTitle(index) {
    return this.trackRows.nth(index).locator('.album-track-table__title').tap();
  }

  /** Two fingers 120 px apart on the album page, centred on `center`. */
  beginPagePinch(center) {
    return this.beginPinch({ center, span: 120, region: this.pageOutlet });
  }

  async pinchRow(index, scale) {
    const gesture = await this.beginPagePinch(await this.rowCenter(index));
    try { await gesture.move(scale); await gesture.end(); }
    finally { await gesture.close(); }
  }
}
