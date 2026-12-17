// FTC-TAGS-052 rarely reads an artist's tree count as 2 just after Save (P9-CI-033). Until that race is found,
// this records, from just before Save, every count the artist's tree rows show and every response the page
// gets, and prints them, so any run that fails carries its own timeline. It only observes.
export class ArtistTreeCountRecorder {
  constructor(page, rowSelector, name) {
    this.page = page;
    this.rowSelector = rowSelector;
    this.name = name;
    this.responses = [];
    this.onResponse = response => this.responses.push({
      at: Date.now() - this.startedAt,
      method: response.request().method(),
      url: response.url().replace(/^https?:\/\/[^/]+/u, '').slice(0, 200),
      status: response.status(),
    });
  }

  async start() {
    this.startedAt = Date.now();
    this.page.on('response', this.onResponse);
    // parity-check: allow-read-only-measurement-evaluate -- watch the artist's tree row counts
    this.observation = await this.page.evaluateHandle((rowSelector) => {
      const startedAt = performance.now();
      const counts = [];
      const read = () => {
        const shown = [...document.querySelectorAll(rowSelector)]
          .map(row => row.querySelector('.artist-count')?.textContent?.trim() ?? null);
        const key = JSON.stringify(shown);
        if (counts.at(-1)?.key !== key) counts.push({ at: Math.round(performance.now() - startedAt), key });
      };
      read();
      const observer = new MutationObserver(read);
      observer.observe(document.body, { subtree: true, childList: true, characterData: true });
      return {
        finish() {
          observer.disconnect();
          return counts;
        },
      };
    }, this.rowSelector);
  }

  async stopAndPrint(label) {
    this.page.off('response', this.onResponse);
    // parity-check: allow-read-only-measurement-evaluate -- stop the observer and read its counts
    const counts = await this.observation.evaluate(observation => observation.finish());
    console.log(`[tree-count-recorder] ${label} ${JSON.stringify({ artist: this.name, counts, responses: this.responses })}`);
  }
}
