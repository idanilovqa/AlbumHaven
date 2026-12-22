'use strict';

// Loaded by playwright.component.config.js only when COMPONENT_COVERAGE_DIR is set. Records V8
// coverage of every page the component suite opens, without a change to any spec: the browser
// fixture launches through this same `chromium` object.

const { randomUUID } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('@playwright/test');
const { applicationSources, sourceMatcher } = require('../../../scripts/ci/v8-coverage.cjs');

const directory = path.resolve(process.env.COMPONENT_COVERAGE_DIR);
fs.mkdirSync(directory, { recursive: true });
const fileOf = sourceMatcher(applicationSources());

/** Replaces a method so `around` runs with the original call. */
function wrap(target, method, around) {
  const original = target[method].bind(target);
  target[method] = (...args) => around(() => original(...args));
}

async function record(page) {
  const scripts = (await page.coverage.stopJSCoverage())
    .map(({ source, functions }) => ({ file: fileOf(source), functions })).filter(({ file }) => file);
  if (scripts.length) fs.writeFileSync(path.join(directory, `${randomUUID()}.json`), JSON.stringify(scripts));
}

wrap(chromium, 'launch', async (launch) => {
  const browser = await launch();
  wrap(browser, 'newContext', async (newContext) => {
    const context = await newContext();
    const open = new Set();
    const finish = async (page) => { if (open.delete(page) && !page.isClosed()) await record(page); };
    wrap(context, 'newPage', async (newPage) => {
      const page = await newPage();
      await page.coverage.startJSCoverage({ resetOnNavigation: false });
      open.add(page);
      wrap(page, 'close', async (close) => { await finish(page); return close(); });
      return page;
    });
    wrap(context, 'close', async (close) => {
      for (const page of [...open]) await finish(page);
      return close();
    });
    return context;
  });
  return browser;
});
