// The scroll bar of a virtualized list held with the mouse and pulled, as the user does, and what the page shows
// meanwhile. The browser must show its scroll bars (Playwright hides them unless --hide-scrollbars is left out).
import { expect } from './clockExpect.js';

const SPACER = '[data-problematic-virtual-spacer]';

// parity-check: allow-read-only-measurement-evaluate -- the scroll area's box, bar and position
const readBar = (scroller) => scroller.evaluate((node) => {
  const box = node.getBoundingClientRect();
  const style = getComputedStyle(node);
  const borders = parseFloat(style.borderLeftWidth) + parseFloat(style.borderRightWidth);
  return { right: box.right - parseFloat(style.borderRightWidth), top: box.top + node.clientTop, width: node.offsetWidth - node.clientWidth - borders,
    track: node.clientHeight, content: node.scrollHeight, at: node.scrollTop };
});

// Every painted frame from now on: where the area stands, how tall its content is, the first row on screen and its
// top, and at how many of ten heights of the area an unmounted part of a list is seen instead of a row. And the page's
// long tasks. `take` hands over what was seen since the last call.
export async function watchList(page, { scroller, row, controls = null }) {
  const [area, pinned] = [await scroller.elementHandle(), controls ? await controls.elementHandle() : null];
  // parity-check: allow-read-only-measurement-evaluate -- sample the list every frame into a recorder
  const watch = await page.evaluateHandle(({ area: node, pinned: over, rowSelector, spacer }) => {
    const frames = [];
    const tasks = [];
    const observer = new PerformanceObserver((list) => list.getEntries().forEach((entry) => tasks.push([entry.startTime, entry.duration])));
    observer.observe({ type: 'longtask' });
    const sample = () => {
      const box = node.getBoundingClientRect();
      const top = Math.max(box.top, over ? over.getBoundingClientRect().bottom : 0) + 4;
      const bottom = Math.min(box.bottom, window.innerHeight) - 4;
      const hits = Array.from({ length: 10 }, (_, index) => document.elementFromPoint(box.left + box.width * 0.4, top + ((bottom - top) * index) / 9));
      const first = hits.map((hit) => hit?.closest?.(rowSelector)).find(Boolean);
      frames.push({ at: performance.now(), scroll: node.scrollTop, content: node.scrollHeight,
        empty: hits.filter((hit) => hit?.closest?.(spacer)).length, rows: hits.filter((hit) => hit?.closest?.(rowSelector)).length,
        first: first ? first.getAttribute('data-edits-queue-row') || first.getAttribute('data-problematic-album-key') : null,
        firstTop: first ? first.getBoundingClientRect().top : null });
    };
    // A message sent from a frame is handled once that frame was painted: the list mounts its rows in the same frame,
    // after this callback, which would see the scrolled list without them.
    const painted = new MessageChannel();
    painted.port1.onmessage = sample;
    let frame = requestAnimationFrame(function tick() { painted.port2.postMessage(null); frame = requestAnimationFrame(tick); });
    return {
      take: () => ({ now: performance.now(), frames: frames.splice(0), tasks: tasks.splice(0) }),
      stop: () => { cancelAnimationFrame(frame); observer.disconnect(); },
    };
  }, { area, pinned, rowSelector: row, spacer: SPACER });
  return {
    // parity-check: allow-read-only-measurement-evaluate -- hand over the samples
    take: () => watch.evaluate((record) => record.take()),
    async stop() {
      // parity-check: allow-read-only-measurement-evaluate -- end the recorder
      await watch.evaluate((record) => record.stop());
      await watch.dispose();
    },
  };
}

// Takes hold of the bar's thumb.
export async function holdBar(page, scroller) {
  const bar = await readBar(scroller);
  expect(bar.width, 'the area shows its scroll bar').toBeGreaterThan(0);
  const thumb = Math.max(20, (bar.track * bar.track) / bar.content);
  const x = bar.right - bar.width / 2;
  let y = bar.top + (bar.at / Math.max(1, bar.content - bar.track)) * (bar.track - thumb) + thumb / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  return {
    // Pulls the thumb to a share of the track (0 its top, 1 its end), in a few quick moves.
    async pullTo(share) {
      const target = bar.top + thumb / 2 + share * (bar.track - thumb) + (share === 1 ? 4 : share === 0 ? -4 : 0);
      await page.mouse.move(x, target, { steps: 6 });
      y = target;
    },
    release: () => page.mouse.up(),
  };
}

// What one pull did, from the samples taken since it began: until rows filled the area (`rowsMs`), and what still
// moved after that while the bar was held still.
export function readPull({ frames, tasks }, stoppedAt) {
  const after = frames.filter((frame) => frame.at >= stoppedAt);
  const filled = after.findIndex((frame) => frame.empty === 0 && frame.rows > 0);
  const still = filled < 0 ? [] : after.slice(filled);
  const spread = (values) => (values.length ? Math.max(...values) - Math.min(...values) : 0);
  const sameRow = still.filter((frame) => frame.first === still[0]?.first && frame.firstTop !== null);
  return {
    rowsMs: filled < 0 ? null : Math.round(after[filled].at - stoppedAt),
    emptyFrames: after.filter((frame) => frame.empty > 0).length,
    emptyAtEnd: after.at(-1)?.empty ?? null,
    contentGrewPx: Math.round(spread(after.map((frame) => frame.content))),
    contentSteps: after.filter((frame, index) => index > 0 && frame.content !== after[index - 1].content).length,
    scrollMovedPx: Math.round(spread(after.map((frame) => frame.scroll))),
    firstRows: new Set(still.map((frame) => frame.first)).size,
    firstRowMovedPx: Math.round(spread(sameRow.map((frame) => frame.firstTop))),
    longTasks: tasks.length,
    longestTaskMs: Math.round(Math.max(0, ...tasks.map(([, duration]) => duration))),
    longTasksMs: Math.round(tasks.reduce((sum, [, duration]) => sum + duration, 0)),
    slowestFrameMs: Math.round(Math.max(0, ...frames.map((frame, index) => (index ? frame.at - frames[index - 1].at : 0)))),
    contentPx: after.at(-1)?.content ?? null,
  };
}

// Every frame from now on: whether the section of a heading is open, how tall it is and how many rows it shows; the
// clicks on the page by the browser's own time; and the page's long tasks.
export async function watchSection(page, { section, row }) {
  const details = await section.elementHandle();
  // parity-check: allow-read-only-measurement-evaluate -- sample the section every frame into a recorder
  const watch = await page.evaluateHandle(({ details: node, rowSelector }) => {
    const frames = [];
    const clicks = [];
    const tasks = [];
    const observer = new PerformanceObserver((list) => list.getEntries().forEach((entry) => tasks.push([entry.startTime, entry.duration])));
    observer.observe({ type: 'longtask' });
    const clicked = (event) => { clicks.push(event.timeStamp); };
    document.addEventListener('click', clicked, true);
    const sample = () => frames.push({ at: performance.now(), open: node.open, height: node.getBoundingClientRect().height,
      rows: node.querySelectorAll(rowSelector).length });
    let frame = requestAnimationFrame(function tick() { sample(); frame = requestAnimationFrame(tick); });
    return {
      take: () => ({ frames: frames.splice(0), clicks: clicks.splice(0), tasks: tasks.splice(0) }),
      stop: () => { cancelAnimationFrame(frame); observer.disconnect(); document.removeEventListener('click', clicked, true); },
    };
  }, { details, rowSelector: row });
  return {
    // parity-check: allow-read-only-measurement-evaluate -- hand over the samples
    take: () => watch.evaluate((record) => record.take()),
    async stop() {
      // parity-check: allow-read-only-measurement-evaluate -- end the recorder
      await watch.evaluate((record) => record.stop());
      await watch.dispose();
    },
  };
}

// What one click on a heading cost: until the frame that shows its section the other way round, and, opened, with rows.
export function readHeadingClick({ frames, clicks, tasks }) {
  const [at] = clicks;
  const before = frames.filter((frame) => frame.at < at).at(-1);
  const after = frames.filter((frame) => frame.at >= at);
  const answered = after.findIndex((frame) => frame.open !== before.open && frame.height !== before.height);
  const filled = after.find((frame) => frame.open && !before.open && frame.rows > 0);
  const own = tasks.filter(([start, duration]) => start + duration >= at);
  return {
    opened: !before.open,
    answeredMs: answered < 0 ? null : Math.round(after[answered].at - at),
    framesBefore: answered < 0 ? null : answered,
    rowsMs: filled ? Math.round(filled.at - at) : null,
    longTasks: own.length,
    longestTaskMs: Math.round(Math.max(0, ...own.map(([, duration]) => duration))),
    slowestFrameMs: Math.round(Math.max(0, ...after.map((frame, index) => frame.at - (index ? after[index - 1].at : at)))),
  };
}
