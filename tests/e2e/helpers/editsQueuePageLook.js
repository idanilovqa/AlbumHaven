// Run-only, never merged: what the page does after decisions on a long Edits Queue, printed and not judged.
import fs from 'node:fs';
import { expect } from '@playwright/test';

const BUNDLE = 'music_app/static/js/runtime-bundle.js';
const BURST = 10;

export async function lookAtThePage({ page, open, tab, settings, tabs, queue, gallery, searchInput }) {
  const say = (label, value) => console.log(`[page-look] ${label} ${JSON.stringify(value)}`);
  const sent = [];
  page.on('request', (request) => {
    const { pathname, searchParams } = new URL(request.url());
    sent.push({ path: `${request.method()} ${pathname}${[...searchParams.keys()].length ? `?${[...searchParams.keys()].sort().join('&')}` : ''}`,
      at: Date.now(), request, ended: 0 });
  });
  for (const name of ['requestfinished', 'requestfailed']) {
    page.on(name, (request) => { const entry = sent.find((one) => one.request === request); if (entry) entry.ended = Date.now(); });
  }
  const watch = () => page.evaluate(() => {
    if (window.pageLook) return;
    const look = window.pageLook = { tasks: [], frames: [] };
    new PerformanceObserver((list) => look.tasks.push(...list.getEntries().map((task) => Math.round(task.duration)))).observe({ type: 'longtask' });
    new PerformanceObserver((list) => look.frames.push(...list.getEntries().map((frame) => ({
      ms: Math.round(frame.duration), layoutMs: Math.round(frame.startTime + frame.duration - (frame.styleAndLayoutStart || frame.startTime + frame.duration)),
      scripts: [...frame.scripts].sort((a, b) => b.duration - a.duration).slice(0, 3).map((script) => (
        `${Math.round(script.duration)} (layout ${Math.round(script.forcedStyleAndLayoutDuration)}) ${script.sourceFunctionName || '?'} by ${script.invoker}`.slice(0, 160))),
    })))).observe({ type: 'long-animation-frame' });
  });
  const taken = () => page.evaluate(() => {
    const { tasks, frames } = window.pageLook;
    const answer = { tasks: tasks.length, longest: Math.max(0, ...tasks), blocked: tasks.reduce((sum, ms) => sum + ms, 0),
      worst: [...frames].sort((a, b) => b.ms - a.ms).slice(0, 3) };
    tasks.length = 0; frames.length = 0;
    return answer;
  });
  const counted = (entries) => entries.reduce((all, { path, at, ended }) => {
    const one = all[path] || (all[path] = { times: 0, slowestMs: 0 });
    one.times += 1; one.slowestMs = Math.max(one.slowestMs, ended ? ended - at : -1);
    return all;
  }, {});
  // One action, from the click to its result; then what the page still does in the next `after` ms.
  const step = async (label, action, ready, after = 1000) => {
    const between = await taken();
    if (between.tasks || sent.length) say(`${label}: left over from between the steps`, { ...between, requests: counted(sent) });
    sent.length = 0;
    const from = Date.now();
    // A step that finds nothing to click or never gets its result says so; the round goes on with the next one.
    let failed = '';
    try {
      await action();
      await ready();
    } catch (error) {
      failed = String(error.message).slice(0, 400);
      await page.screenshot({ path: `test-results/page-look-${label.replace(/[^a-z0-9]+/gi, '-')}.png` }).catch(() => {});
    }
    const ms = Date.now() - from;
    const until = await taken();
    await page.waitForTimeout(after);
    say(label, { ...(failed && { failed }), ms, until, later: await taken(), requests: counted(sent) });
    return ms;
  };
  const button = (id, name) => tab.rowById(id).getByRole('button', { name, exact: true });
  // Waits look at every frame; an expectation asks again only after 100, 250 and 500 ms, too coarse for a time.
  const shows = (id, name) => tab.rowById(id).getByRole('button', { name, exact: true, disabled: false }).waitFor();
  const firstIds = async (kind, count) => {
    await tab.kindSummary(kind).scrollIntoViewIfNeeded();
    await expect.poll(() => tab.kindRows(kind).count()).toBeGreaterThanOrEqual(count);
    return tab.kindRows(kind).evaluateAll((rows, wanted) => rows.slice(0, wanted).map((row) => row.dataset.editsQueueRow), count);
  };
  const cards = page.locator('#albums-scroll .album-card');
  const details = page.locator('#track-modal');
  const input = page.locator(searchInput);
  // The search is for an album the gallery shows further down: its card comes first, and the first one again after it.
  const title = '.album-title-button';
  const firstCardIs = (name) => cards.first().locator(title).filter({ hasText: name }).waitFor();
  let [first, wanted] = ['', ''];
  const chooseSearch = async () => {
    await cards.first().locator(title).waitFor();
    const names = (await cards.locator(title).allInnerTexts()).map((name) => name.trim()).filter(Boolean);
    [first, wanted] = [names[0], names.filter((name) => !names[0].includes(name) && !name.includes(names[0])).at(-1)];
    say('searched for', { first, wanted, cards: names.length });
  };
  const nextClicks = async (label, after = 1000) => {
    await step(`${label}: gallery, album details open`, () => gallery.clickFirstAlbumDetailsInView(),
      async () => { await details.waitFor(); await page.locator('#track-modal-list > *').first().waitFor(); }, after);
    await step(`${label}: album details close`, () => page.keyboard.press('Escape'), () => details.waitFor({ state: 'hidden' }), 300);
    await step(`${label}: search`, async () => { await input.fill(wanted); await input.press('Enter'); },
      () => firstCardIs(wanted), after);
    await step(`${label}: search cleared`, async () => { await input.fill(''); await input.press('Enter'); },
      () => firstCardIs(first), after);
  };
  const session = await page.context().newCDPSession(page);
  const own = fs.readFileSync(BUNDLE);
  let round = 0;
  // Without this a wait for something that never comes lasts until the whole run is stopped.
  page.setDefaultTimeout(20000);
  for (const [code, slower] of [['before', 1], ['now', 1], ['before', 1], ['now', 1], ['before', 4], ['now', 4]]) {
    round += 1;
    const name = `${round} ${code}${slower > 1 ? `, processor ${slower} times slower` : ''}`;
    try {
      await session.send('Emulation.setCPUThrottlingRate', { rate: 1 });
      fs.writeFileSync(BUNDLE, code === 'now' ? own : fs.readFileSync('tests/py/edits_queue_before/bundle.js'));
      await open(`Load the page with the code: ${code}`);
      const runs = await page.evaluate(() => (typeof window.readEditsQueueRedonePlace === 'function' ? 'now' : 'before'));
      if (runs !== code) throw new Error('the page runs the other code');
      await watch();
      await session.send('Emulation.setCPUThrottlingRate', { rate: slower });
      await settings.closeSettings();
      await page.waitForTimeout(2000);
      await chooseSearch();
      await nextClicks(`${name}, before any decision`);

      const openQueue = async (label) => step(`${name}: ${label}`, async () => { await settings.openSettings(); await tabs.openTab('edits-queue'); },
        () => queue.waitForFirstChanges(), 3000);
      await openQueue('Settings open on the queue');
      const [one] = await firstIds('case', 1);
      await step(`${name}: one Undo`, () => button(one, 'Undo').click(), () => shows(one, 'Redo'), 4000);
      await step(`${name}: one Redo`, () => button(one, 'Redo').click(), () => shows(one, 'Undo'), 4000);
      const [waiting] = await firstIds('track_title', 1);
      await step(`${name}: one Approve`, () => button(waiting, 'Approve').click(), () => button(waiting, 'Approve').waitFor({ state: 'hidden' }), 4000);

      // Many rows right after one another, each clicked as soon as the one before shows its new state.
      const ids = await firstIds('case', BURST);
      const burst = async (from, to, after) => {
        const each = [];
        await step(`${name}: ${BURST} ${from}s in a row`, async () => {
          for (const id of ids) {
            const started = Date.now();
            await button(id, from).click();
            await shows(id, to);
            each.push(Date.now() - started);
          }
        }, async () => {}, after);
        say(`${name}: each ${from}`, each);
      };
      // Three times with 4 s after the last click, to see what piles up; then the Redos followed by the next click at once.
      await burst('Undo', 'Redo', 4000);
      await burst('Redo', 'Undo', 4000);
      await burst('Undo', 'Redo', 4000);
      await burst('Redo', 'Undo', 0);
      await step(`${name}: right after them, Settings close`, () => settings.closeSettings(), async () => {}, 0);
      await nextClicks(`${name}, right after ${BURST} Redos`, 300);
      await openQueue('Settings open on the queue again');
      await settings.closeSettings();
      say(`${name}: page`, await page.evaluate(() => ({ nodes: document.querySelectorAll('*').length, heapMb: Math.round((performance.memory?.usedJSHeapSize || 0) / 1048576) })));
    } catch (error) {
      say(`${name} ended early`, String(error.message).slice(0, 700));
      await page.screenshot({ path: `test-results/page-look-${round}.png` }).catch(() => {});
    }
  }
  await session.send('Emulation.setCPUThrottlingRate', { rate: 1 });
  page.setDefaultTimeout(0);
  fs.writeFileSync(BUNDLE, own);
}
