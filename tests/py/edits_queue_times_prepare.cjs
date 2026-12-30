// Run-only, never merged: builds the bundle of the checkout given from its own sources, and has its long-albums case
// open the queue six times warm and print each opening and its read; then scroll it, a step a frame and in jumps, and
// print each way's median and longest frame, its frames over 50 ms and the rows it passed. Settings are closed and opened
// again four times before the scrolling and after it, each with its longest task. The case goes on in a page loaded anew.
const scrolling = async () => {
  const scroller = document.querySelector('#utility-problematic-detail');
  const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
  const drawn = () => { const row = document.querySelector('[data-edits-queue-row]'); return row ? Math.round(row.getBoundingClientRect().height) : 0; };
  const run = async (count, step, rest) => {
    const gaps = [];
    for (let index = 0; index < count; index += 1) {
      const before = performance.now();
      scroller.scrollTop += step;
      await frame();
      await frame();
      gaps.push(performance.now() - before);
      for (let wait = 0; wait < rest; wait += 1) await frame();
    }
    gaps.sort((a, b) => a - b);
    return { median: Math.round(gaps[gaps.length >> 1]), longest: Math.round(gaps[gaps.length - 1]), over50: gaps.filter((gap) => gap > 50).length,
      moved: Math.round(scroller.scrollTop) };
  };
  scroller.scrollTop = 0;
  await frame();
  const steps = await run(240, 120, 0);
  const jumps = await run(30, 4000, 12);
  return { row: drawn(), steps, jumps };
};
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const [root, label] = process.argv.slice(2);
execFileSync(process.execPath, [path.join(root, 'scripts', 'build-runtime-bundle.cjs')], { cwd: root, stdio: 'inherit' });
const spec = path.join(root, 'tests', 'e2e', 'utilityProblematicFiles', 'editsQueueLongAlbums.spec.js');
const text = fs.readFileSync(spec, 'utf8');
if (!text.includes('[queue-times]')) {
  const warm = "    const warm = await open('Load the page again and open the Edits Queue warm');";
  if (text.split(warm).length !== 2) throw new Error('the warm opening is not where it was');
  fs.writeFileSync(spec, text.replace(warm, `${warm}
    const opened = [cold, warm];
    for (let more = 0; more < 5; more += 1) opened.push(await open('Open the Edits Queue warm once more'));
    console.log(\`[queue-times] ${label} \${JSON.stringify(opened.map(({ elapsedMs, read }) => [Math.round(elapsedMs), read.split(' ').slice(-2)[0]]))}\`);
    const reopen = async (when) => {
      const longest = [];
      for (let again = 0; again < 4; again += 1) {
        await page.evaluate(() => {
          window.queueTasks = [];
          window.queueTaskObserver ||= new PerformanceObserver((list) => window.queueTasks.push(...list.getEntries().map((entry) => Math.round(entry.duration))));
          window.queueTaskObserver.observe({ type: 'longtask' });
        });
        await settingsModalAppBarActions.closeSettings();
        await settingsModalAppBarActions.openSettings();
        await utilityTabBarActions.openTab('edits-queue');
        await utilityEditsQueueActions.waitForFirstChanges();
        await page.waitForTimeout(1000);
        longest.push(await page.evaluate(() => Math.max(0, ...window.queueTasks)));
      }
      console.log(\`[queue-reopen] ${label} \${when} \${JSON.stringify(longest)}\`);
    };
    await reopen('as opened');
    for (let again = 0; again < 3; again += 1) {
      console.log(\`[queue-scroll] ${label} \${JSON.stringify(await page.evaluate(${scrolling.toString()}))}\`);
      await page.waitForTimeout(500);
    }
    await reopen('after scrolling');
    requests.splice(0);
    await open('Load the page anew after the added measurements');`)
    .replace('performanceTestTimeout(240000)', '900000'));
}
