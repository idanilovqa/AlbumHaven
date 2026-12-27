// Trial branch only, never merged: does Chrome's stack profiler crash the browser while screenshots are taken?
// Launches Chrome as the functional suite does, alternating with and without --disable-stack-profiler, and takes
// screenshots at device scale 2 for its first seconds. Prints one line per launch and a tally.
import playwright from 'playwright';
import { crashDumpLaunchOptions, removeCrashDumps } from '../e2e/helpers/chromeFailureDiagnostics.js';

const launches = Number(process.env.TRIAL_LAUNCHES || 80);
const seconds = Number(process.env.TRIAL_SECONDS || 28);
const executablePath = process.env.PLAYWRIGHT_CHROME_EXECUTABLE || undefined;
const cells = Array.from({ length: 1500 }, (_, index) => (
  `<i style="background:hsl(${(index * 47) % 360} 70% 50%)">${index}</i>`)).join('');
const html = `<!doctype html><style>body{margin:0;font:14px sans-serif}i{display:inline-block;width:90px;height:60px;
  margin:4px;border-radius:9px;box-shadow:0 2px 6px #0008}</style>${cells}`;
const tally = { on: { launches: 0, lost: 0, screenshots: 0 }, off: { launches: 0, lost: 0, screenshots: 0 } };

for (let index = 0; index < launches; index += 1) {
  const profiler = index % 2 === 0 ? 'on' : 'off';
  const arm = tally[profiler];
  const started = Date.now();
  const browser = await playwright.chromium.launch(crashDumpLaunchOptions({
    executablePath,
    headless: true,
    args: [
      ...(profiler === 'off' ? ['--disable-stack-profiler'] : []),
      '--disable-gpu', '--enable-features=PerformanceMeasureMemory,CDPScreenshotNewSurface',
    ],
  }));
  if (index === 0) process.stdout.write(`[trial] chrome ${browser.version()}\n`);
  arm.launches += 1;
  let screenshots = 0;
  let lost = '';
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, deviceScaleFactor: 2 });
    const page = await context.newPage();
    await page.setContent(html);
    while (Date.now() - started < seconds * 1000) {
      await page.screenshot({ scale: 'device', animations: 'disabled', fullPage: screenshots % 2 === 1 });
      screenshots += 1;
    }
  } catch (error) {
    lost = `${Date.now() - started} ms: ${String(error.message).split('\n')[0]}`;
    if (browser.isConnected()) throw error;
    arm.lost += 1;
    // The dump is written while Chrome dies; the summary names the crash's place and deletes the dump.
    await new Promise((resolve) => { setTimeout(resolve, 3000); });
  }
  arm.screenshots += screenshots;
  process.stdout.write(`[trial] launch ${index + 1} profiler=${profiler} screenshots=${screenshots}${lost ? ` LOST at ${lost}` : ''}\n`);
  await browser.close().catch(() => {});
  removeCrashDumps();
}
process.stdout.write(`[trial] ${JSON.stringify(tally)}\n`);
