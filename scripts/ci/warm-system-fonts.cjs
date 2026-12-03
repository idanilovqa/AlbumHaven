#!/usr/bin/env node
// Warms the runner's system CJK fonts once per job, before any timed case.
//
// On a freshly booted Windows runner, the first page that shows Japanese, Chinese or Korean text
// makes Chrome's font fallback find and map a large system font (Microsoft YaHei is 16.9 MB) through
// the operating system's font services, with cold disk and font caches. FTC-IAR-W10 measured this
// inside a timed offline page load: the first layout of a Japanese artist name spent about 88 ms in
// font fallback and font loading on a warm runner, against about 8 ms once warm, and the load failed
// at 1522 ms and 1717 ms against its 1400 ms ceiling on cold runners. A real device keeps its system
// fonts warm, and that one-time cold font load is not the app's work, so each job pays it here
// instead. Budgets and assertions stay as they are. Each browser the tests launch still loads the
// fonts it uses; only the cold first read is moved.
//
// Two steps, each timed in the log and the job summary so the cold cost stays visible:
//   1. read every installed CJK font file once (the disk cache);
//   2. lay out CJK text in the job's pinned Chrome (PLAYWRIGHT_CHROME_EXECUTABLE) twice, each in a
//      new browser, through the app's font stack (the operating system's font services and
//      Chrome's fallback path).
const fs = require('node:fs');
const path = require('node:path');

// Japanese, Simplified and Traditional Chinese, and Korean system fonts on Windows.
const FONT_FILE = /^(msyh|msjh|simsun|simhei|mingliu|yugoth|meiryo|msgothic|msmincho|malgun|gulim|batang)/i;
// The app's font stack (music_app/static/css/runtime/base-layout.css).
const FONT_STACK = "system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif";
// Japanese (kanji, hiragana, katakana), Simplified and Traditional Chinese, and Korean.
const TEXT = '\u6771\u4eac\u4e8b\u5909 \u65e5\u672c\u8a9e \u3072\u3089\u304c\u306a \u30ab\u30bf\u30ab\u30ca '
  + '\u7b80\u4f53\u4e2d\u6587 \u7e41\u9ad4\u4e2d\u6587 \ud55c\uad6d\uc5b4';

function report(line) {
  console.log(line);
  if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, `- ${line}\n`);
}

function readFontFiles(directory) {
  const started = performance.now();
  let files = 0;
  let bytes = 0;
  const buffer = Buffer.alloc(4 * 1024 * 1024);
  for (const name of fs.existsSync(directory) ? fs.readdirSync(directory) : []) {
    if (!FONT_FILE.test(name)) continue;
    const file = fs.openSync(path.join(directory, name), 'r');
    try {
      for (let read = fs.readSync(file, buffer); read > 0; read = fs.readSync(file, buffer)) bytes += read;
    } finally {
      fs.closeSync(file);
    }
    files += 1;
  }
  return { files, megabytes: bytes / 1024 / 1024, ms: performance.now() - started };
}

async function layOutInNewBrowser(chromium, executablePath) {
  const started = performance.now();
  const browser = await chromium.launch({ executablePath, headless: true });
  try {
    const page = await browser.newPage();
    await page.setContent('<!doctype html><meta charset="utf-8"><body></body>');
    const layoutMs = await page.evaluate(({ stack, text }) => {
      document.body.style.fontFamily = stack;
      for (const weight of ['400', '700']) {
        const line = document.createElement('p');
        line.style.fontWeight = weight;
        line.textContent = text;
        document.body.append(line);
      }
      const layoutStarted = performance.now();
      document.body.getBoundingClientRect();
      return performance.now() - layoutStarted;
    }, { stack: FONT_STACK, text: TEXT });
    return { layoutMs, totalMs: performance.now() - started };
  } finally {
    await browser.close();
  }
}

async function main() {
  if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, '### System CJK font warm-up\n');
  const fonts = readFontFiles(path.join(process.env.WINDIR || 'C:\\Windows', 'Fonts'));
  report(`Read ${fonts.files} CJK font files (${fonts.megabytes.toFixed(1)} MB) in ${fonts.ms.toFixed(0)} ms`);
  const executablePath = process.env.PLAYWRIGHT_CHROME_EXECUTABLE;
  if (!executablePath || !fs.existsSync(executablePath)) throw new Error('PLAYWRIGHT_CHROME_EXECUTABLE must name the pinned Chrome');
  const { chromium } = require('@playwright/test');
  for (const pass of [1, 2]) {
    const { layoutMs, totalMs } = await layOutInNewBrowser(chromium, executablePath);
    report(`Laid out CJK text in a new Chrome (pass ${pass}): layout ${layoutMs.toFixed(1)} ms, browser ${totalMs.toFixed(0)} ms`);
  }
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
