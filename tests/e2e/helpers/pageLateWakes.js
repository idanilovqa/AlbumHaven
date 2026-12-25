// The page's part of scripts/ci/late-wakes.cjs, and the steps of a test with their exact start and end.
import { appendFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

const { parts } = createRequire(import.meta.url)('../../../scripts/ci/late-wakes.cjs');
const READ_LIMIT_MS = 2000;

// Runs in the page once it has loaded, beside the app: a timer of its own and a list only the test holds. A hidden
// tab's timers are slowed by the browser, so no wake is noted that began before the tab was shown again.
export function watchPageWakes({ intervalMs, lateMs }) {
  const seen = { startedAt: Date.now(), wakes: [] };
  let slept = performance.now();
  let hiddenMeanwhile = document.hidden;
  let timer = null;
  const hide = () => { hiddenMeanwhile = true; };
  const wake = () => {
    const now = performance.now();
    const late = now - slept - intervalMs;
    if (late > lateMs && !hiddenMeanwhile) seen.wakes.push({ at: Math.round(Date.now() - late), lateMs: Math.round(late * 10) / 10 });
    hiddenMeanwhile = document.hidden;
    slept = now;
    timer = setTimeout(wake, intervalMs);
  };
  document.addEventListener('visibilitychange', hide);
  timer = setTimeout(wake, intervalMs);
  return { seen, stop: () => { clearTimeout(timer); document.removeEventListener('visibilitychange', hide); } };
}

const keep = (folder, part, entries) => {
  if (entries.length) appendFileSync(path.join(folder, `${part}-${process.pid}.jsonl`), entries.map((entry) => `${JSON.stringify(entry)}\n`).join(''));
};

const folderOf = (env) => String(env.ALBUM_HAVEN_LATE_WAKES_DIR || '').trim();

async function stopWatch(starting) {
  const { watch, error } = await starting;
  if (error) throw error;
  // parity-check: allow-read-only-measurement-evaluate -- reads what the watch kept and stops it, after the test
  return watch.evaluate((record) => {
    record.stop();
    return { ...record.seen, endedAt: Date.now() };
  });
}

// Watches the page while `use` runs and reads the list once the test, and so every clock, has ended. Only the last
// document is read, from its load event on: the span says which time was watched. A watch that could not be read is
// counted in the record; it never fails the test, whose own result does not depend on it.
export async function withPageWakes(page, use, env = process.env) {
  const folder = folderOf(env);
  if (!folder || !parts(env).includes('page')) {
    await use(page);
    return;
  }
  let starting = null;
  const watchDocument = () => {
    // parity-check: allow-read-only-measurement-evaluate -- times its own sleeps; touches nothing of the app's
    starting = page.evaluateHandle(watchPageWakes, { intervalMs: 20, lateMs: 30 })
      // Kept for the reading, which counts it; a document that is left first takes its watch along.
      .then((watch) => ({ watch }), (error) => ({ error }));
  };
  page.on('load', watchDocument);
  await use(page);
  page.off('load', watchDocument);
  if (!starting) return;
  // A page that no longer answers must not hold the test's end.
  let limit;
  const outOfTime = new Promise((_resolve, reject) => { limit = setTimeout(reject, READ_LIMIT_MS, new Error('the page did not answer')); });
  try {
    const { startedAt, endedAt, wakes } = await Promise.race([stopWatch(starting), outOfTime]);
    keep(folder, 'page', [{ startedAt, endedAt }, ...wakes]);
  } catch (_error) {
    keep(folder, 'page', [{ unread: true }]);
  } finally {
    clearTimeout(limit);
  }
}

export function keepSteps(folder, events) {
  keep(folder, 'steps', events.filter((event) => event.type === 'step').map(({ label, level, status, durationMs, recordedAt }) => {
    const endedAt = Date.parse(recordedAt);
    return { label, level, status, startedAt: endedAt - durationMs, endedAt };
  }));
}

export async function withKeptSteps(stepLogger, use, env = process.env) {
  try {
    await use(stepLogger);
  } finally {
    if (folderOf(env)) keepSteps(folderOf(env), stepLogger.events);
  }
}
