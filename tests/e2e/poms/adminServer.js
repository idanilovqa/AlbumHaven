export class AdminServerPage {
  constructor(page) {
    this.page = page;
    this.heading = page.getByRole('heading', { name: 'Album previews' });
    this.form = page.getByRole('form', { name: 'Album previews' });
    this.path = page.locator('[data-preview-path]');
    this.counts = page.locator('[data-preview-counts]');
    this.browse = page.getByRole('button', { name: 'Choose server folder', exact: true });
    this.save = page.getByRole('button', { name: 'Save', exact: true });
    this.retry = page.locator('[data-preview-retry]');
    this.status = page.locator('[data-preview-status]');
    this.failure = page.locator('[data-preview-failure]');
    this.folderChooser = page.getByRole('dialog', { name: 'Choose server folder' });
    this.folderChooserEntries = this.folderChooser.locator('[data-folder-path]');
    this.moveFailedToast = page.locator('#toast-layer .toast')
      .filter({ hasText: 'Move album previews failed.' });
    this.moveAttention = page.locator('#preview-move-attention [data-preview-move-attention]');
  }

  mode(value) {
    return this.page.locator(`[data-preview-mode=${JSON.stringify(String(value))}]`);
  }

  modeOption(value) {
    return this.page.locator('label.ui-radio-option').filter({ has: this.mode(value) });
  }

  /**
   * Records the Retry button's busy state, the note and the summary line on every frame until the summary reports
   * the cache cleanup (or 400 distinct frames). Read-only: it only observes the rendered nodes.
   */
  async startRetryObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- records each change of the Retry button's busy state, whether the status note shows, and the counts text; reads only
    this.retryObservation = await this.page.evaluateHandle((selectors) => {
      const frames = [];
      const read = () => {
        const button = document.querySelector(selectors.retry);
        const status = document.querySelector(selectors.status);
        const counts = document.querySelector(selectors.counts)?.textContent || '';
        const entry = `${button?.getAttribute('aria-busy') === 'true' ? 'busy' : 'idle'}|${status && !status.hidden ? 'note' : 'no-note'}|${counts}`;
        if (frames.at(-1) !== entry) frames.push(entry);
        if (frames.length < 400 && !/cleaned up/.test(counts)) requestAnimationFrame(read);
      };
      requestAnimationFrame(read);
      return { frames };
    }, { retry: '[data-preview-retry]', status: '[data-preview-status]', counts: '[data-preview-counts]' });
  }

  async finishRetryObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- return the frames the read-only recorder captured
    const frames = await this.retryObservation.evaluate((observation) => [...observation.frames]);
    await this.retryObservation.dispose();
    this.retryObservation = null;
    return frames;
  }
}
