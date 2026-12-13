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

  // wheel() does not wait for the browser's scroll frame: read finger positions only once the page rests.
  waitForAlbumScrollToRest() {
    // parity-check: allow-read-only-measurement-evaluate -- read the album page's scroll offset while it settles.
    return this.waitForScrollToRest(() => this.pageOutlet.evaluate(outlet => outlet.scrollTop));
  }

  /**
   * Failure evidence for a page pinch centred on `center`: from now on it records the touch events the album
   * page receives (with their targets) and the events that cancel a pinch (window blur, pagehide, a hidden
   * page, touchcancel). `read()` adds what lies under each finger, the page's scroll offset and the table scale.
   */
  async observePagePinch(center, span = 120) {
    // parity-check: allow-read-only-measurement-evaluate -- failure diagnostics: listen passively and read painted state only.
    const handle = await this.pageOutlet.evaluateHandle((outlet, input) => {
      const startedAt = performance.now();
      const describe = node => {
        if (!node?.tagName) return null;
        const row = node.closest?.('.album-track-table__row');
        return { element: `${node.tagName.toLowerCase()}${node.className && typeof node.className === 'string' ? `.${node.className.trim().split(/\s+/).join('.')}` : ''}`,
          inTable: Boolean(node.closest?.('.album-track-table')),
          row: row?.querySelector('.album-track-table__title')?.textContent.trim() ?? null };
      };
      const events = [];
      const record = (type, extra = {}) => { if (events.length < 60) events.push({ type, at: Math.round(performance.now() - startedAt), ...extra }); };
      const onTouch = event => record(event.type, { touches: event.touches.length, target: describe(event.target),
        cancelable: event.cancelable, defaultPrevented: event.defaultPrevented, scrollTop: outlet.scrollTop });
      const onWindow = event => record(event.type, { hasFocus: document.hasFocus(), visibility: document.visibilityState });
      const touchTypes = ['touchstart', 'touchmove', 'touchend', 'touchcancel'];
      touchTypes.forEach(type => outlet.addEventListener(type, onTouch, { passive: true }));
      window.addEventListener('blur', onWindow);
      window.addEventListener('pagehide', onWindow);
      document.addEventListener('visibilitychange', onWindow);
      const scrollTopAtStart = outlet.scrollTop;
      return {
        read: () => {
          const fingers = [-1, 1].map(direction => {
            const x = input.center.x + direction * input.span / 2;
            return { x, y: input.center.y, under: describe(document.elementFromPoint(x, input.center.y)) };
          });
          const table = outlet.querySelector('.album-track-table');
          return {
            fingers, scrollTopAtStart, scrollTop: outlet.scrollTop, scrollHeight: outlet.scrollHeight,
            clientHeight: outlet.clientHeight,
            tableZoom: table ? Number(getComputedStyle(table).zoom) : null,
            scaleVariable: getComputedStyle(document.documentElement).getPropertyValue('--album-track-table-scale').trim(),
            mobilePageLayout: typeof usesMobilePageLayout === 'function' ? usesMobilePageLayout() : null,
            scaleBound: outlet.dataset.trackTableScaleBound ?? null,
            pageKind: outlet.getAttribute('data-mobile-page-kind'),
            hasFocus: document.hasFocus(), visibility: document.visibilityState,
            events,
          };
        },
        stop: () => {
          touchTypes.forEach(type => outlet.removeEventListener(type, onTouch));
          window.removeEventListener('blur', onWindow);
          window.removeEventListener('pagehide', onWindow);
          document.removeEventListener('visibilitychange', onWindow);
        },
      };
    }, { center, span });
    return {
      // parity-check: allow-read-only-measurement-evaluate -- failure diagnostics: read the recorded pinch evidence.
      read: () => handle.evaluate(observation => observation.read()),
      dispose: async () => {
        try {
          // parity-check: allow-read-only-measurement-evaluate -- remove the passive diagnostic listeners.
          await handle.evaluate(observation => observation.stop());
        } finally { await handle.dispose(); }
      },
    };
  }

  async pinchRow(index, scale) {
    const gesture = await this.beginPagePinch(await this.rowCenter(index));
    try { await gesture.move(scale); await gesture.end(); }
    finally { await gesture.close(); }
  }
}
