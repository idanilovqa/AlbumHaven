const FRAME_MS = 16;
const START = new Date('2026-01-01T12:00:00Z');
const SETTLE_CAP_MS = 60_000;

// Page half: counts the one-shot timers and frames the app has pending, over the installed fake clock.
function trackPendingWork() {
  const pending = new Map();
  const wrap = (schedule, cancel, dueIn) => {
    const start = window[schedule].bind(window);
    const stop = window[cancel].bind(window);
    window[schedule] = (callback, ...rest) => {
      const id = start((...args) => { pending.delete(`${schedule}${id}`); callback(...args); }, ...rest);
      pending.set(`${schedule}${id}`, performance.now() + dueIn(rest[0]));
      return id;
    };
    window[cancel] = (id) => { pending.delete(`${schedule}${id}`); stop(id); };
  };
  wrap('setTimeout', 'clearTimeout', delay => Math.max(0, Number(delay) || 0));
  wrap('requestAnimationFrame', 'cancelAnimationFrame', () => 16);
  Object.defineProperty(window, '__componentNextWorkIn', {
    value: () => (pending.size ? Math.max(1, Math.ceil(Math.min(...pending.values()) - performance.now())) : null),
  });
}

// Time stands still from before the first page script until the spec moves it. Date, timers, frames and
// performance.now all follow it.
class ComponentClock {
  constructor(page) { this.page = page; }

  static async install(page) {
    await page.clock.install({ time: START });
    await page.clock.pauseAt(new Date(START.getTime() + 1000));
    await page.addInitScript(trackPendingWork);
    return new ComponentClock(page);
  }

  runFor(milliseconds) { return this.page.clock.runFor(milliseconds); }

  frames(count = 1) { return this.runFor(count * FRAME_MS); }

  // Runs time forward until no timer or frame is pending. Intervals never end, so they do not count.
  async settle({ capMs = SETTLE_CAP_MS } = {}) {
    for (let elapsed = 0; ;) {
      const next = await this.page.evaluate(() => window.__componentNextWorkIn());
      if (next === null) return elapsed;
      if (elapsed + next > capMs) throw new Error(`Timers or frames were still pending after ${capMs} ms of component time`);
      await this.runFor(next);
      elapsed += next;
    }
  }
}

module.exports = { ComponentClock };
