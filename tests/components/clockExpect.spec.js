'use strict';
// The clock's expect against a real page: it ends at the frame the condition first holds, Playwright's own assertion
// gives the verdict, and what Playwright would fail still fails.
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { stripVTControlCharacters } = require('node:util');
const { test } = require('../e2e/helpers/ownedBrowserTest.cjs');

const load = (file) => import(pathToFileURL(path.join(__dirname, '..', 'e2e', 'helpers', file)).href);

test('each watched assertion ends its clock no later after the page changed than it says it can be', async ({ page }) => {
  const { expect } = await load('clockExpect.js');
  const { takeEndedClocks, whileClockRuns } = await load('clockScope.js');
  const cases = [
    ['toHaveAttribute', ['data-state', 'open'], '<p id=a>x</p>', (element) => { element.dataset.state = 'open'; }],
    ['toBeInViewport', [], '<div style="height:3000px"></div><p id=a>x</p>', (element) => { element.scrollIntoView(); }],
    ['toHaveClass', ['open'], '<p id=a>x</p>', (element) => { element.className = 'open'; }],
    ['not.toHaveText', ['old'], '<p id=a>old</p>', (element) => { element.textContent = 'new'; }],
    ['not.toBeVisible', [], '<p id=a>x</p>', (element) => { element.hidden = true; }],
    ['toBeVisible', [], '<p id=a hidden>x</p>', (element) => { element.hidden = false; }],
    ['toBeHidden', [], '<p id=a>x</p>', (element) => { element.hidden = true; }],
    ['toHaveCount', [0], '<p id=a>x</p>', (element) => { element.remove(); }],
    ['toHaveText', ['new text'], '<p id=a>old</p>', (element) => { element.textContent = ' new\n text '; }],
    ['toContainText', ['w te'], '<p id=a>old</p>', (element) => { element.textContent = 'new text'; }],
    ['toBeEnabled', [], '<fieldset disabled><button id=a>x</button></fieldset>', (element) => { element.parentElement.disabled = false; }],
    ['toBeDisabled', [], '<button id=a>x</button>', (element) => { element.disabled = true; }],
    ['toBeFocused', [], '<input id=a>', (element) => { element.focus(); }],
    ['toHaveValue', ['typed'], '<input id=a>', (element) => { element.value = 'typed'; }],
  ];
  for (const [name, args, html, change] of cases) {
    await page.setContent(html);
    await page.locator('#a').evaluate((element, source) => {
      window.changedAt = 0;
      setTimeout(() => { (0, eval)(`(${source})`)(element); window.changedAt = Date.now(); }, 230);
    }, change.toString());
    takeEndedClocks();
    const { end, waits } = await whileClockRuns(() => name.split('.').reduce((at, key) => at[key], expect(page.locator('#a')))(...args, { timeout: 5000 }), Date.now);
    const lateMs = end - await page.evaluate(() => window.changedAt);
    assert.equal(waits.length, 1, name);
    assert.ok(waits[0].looks > 1, name);
    const [{ latestMs }] = takeEndedClocks();
    // Both times are whole milliseconds, cut off, so their difference is under the bound rounded up.
    assert.ok(lateMs <= Math.ceil(latestMs), `${name} ended ${lateMs} ms after the change, at most ${latestMs} by its own bound`);
  }
});

test('what never holds fails with Playwright\'s own words, and outside a clock nothing changes', async ({ page }) => {
  const { expect } = await load('clockExpect.js');
  const { whileClockRuns } = await load('clockScope.js');
  await page.setContent('<p id=a>old</p><i>1</i><i>2</i>');
  await assert.rejects(whileClockRuns(() => expect(page.locator('#a'), 'the title').toHaveText('new', { timeout: 100 })), /the title[\s\S]*Expected:[\s\S]*new[\s\S]*old/u);
  await assert.rejects(whileClockRuns(() => expect(page.locator('i')).toHaveText('1', { timeout: 100 })), /strict mode violation/u);
  await assert.rejects(expect(page.locator('#a')).toHaveText('new', { timeout: 100 }), /Expected/u);
  await expect(page.locator('#a')).not.toHaveText('new');
  await whileClockRuns(async () => {
    await expect(page.locator('#a')).not.toBeHidden();
    await expect(page.locator('i')).toHaveText(['1', '2']);
    await expect(page.locator('#a')).toHaveAttribute('id', 'a');
    expect(3).toBe(3);
    let looks = 0;
    await expect.poll(() => { looks += 1; return looks; }, { timeout: 2000, intervals: [1000], message: 'the count' }).toBe(4);
  });
});

test('a state that holds for one look only fails and says when it held and when the verdict failed', async ({ page }) => {
  const { expect } = await load('clockExpect.js');
  const { whileClockRuns } = await load('clockScope.js');
  await page.setContent('<input id=a>');
  // Only the page's own world, where the look reads, sees this value; Playwright's verdict reads the empty input.
  await page.locator('#a').evaluate((element) => {
    let reads = 0;
    Object.defineProperty(element, 'value', { get: () => { reads += 1; return reads === 1 ? 'typed' : ''; } });
  });
  const said = /The look held at (\d+) ms, Playwright's verdict failed at (\d+) ms: the page changed again in between/u;
  await assert.rejects(whileClockRuns(() => expect(page.locator('#a')).toHaveValue('typed', { timeout: 2000 })), (error) => {
    // The runner prints the stack's words, not the message's.
    for (const words of [error.message, error.stack].map(stripVTControlCharacters)) {
      const [, heldMs, failedMs] = said.exec(words) || [];
      assert.ok(Number(heldMs) <= Number(failedMs), words);
      assert.match(words, /Expected: "typed"[\s\S]*Received: ""/u);
    }
    return true;
  });
  // A page that is only slow never held, and does not say so.
  await assert.rejects(whileClockRuns(() => expect(page.locator('#a')).toHaveValue('typed', { timeout: 60 })), (error) => !/The look held/u.test(error.stack));
});

test('a poll, a locator state and a refused toPass inside a clock', async ({ page }) => {
  const { expect } = await load('clockExpect.js');
  const { waitForState, whileClockRuns } = await load('clockScope.js');
  await page.setContent('<p id=a>x</p><i>1</i><i>2</i>');
  let looks = 0;
  const { waits } = await whileClockRuns(async () => {
    await expect.poll(() => { looks += 1; return looks; }, { timeout: 2000, intervals: [1000], message: 'the count' }).toBe(4);
    for (const [selector, state] of [['#a', 'attached'], ['#a', 'visible'], ['#b', 'detached'], ['#b', 'hidden']]) {
      await waitForState(page.locator(selector), { state, timeout: 2000 });
    }
  });
  assert.deepEqual(waits.map((wait) => wait.looks), [4, 1, 1, 1, 1]);
  assert.ok(waits[0].what === 'the count' && waits[0].latestMs > 0 && waits[0].latestMs < 1000, JSON.stringify(waits[0]));
  for (const state of ['attached', 'detached', 'visible']) {
    await assert.rejects(whileClockRuns(() => waitForState(page.locator('i'), { state, timeout: 500 })), /strict mode violation/u, state);
  }
  await assert.rejects(whileClockRuns(() => expect(async () => {}).toPass()), /No toPass while a clock runs/u);
  await expect(async () => {}).toPass();
  await whileClockRuns(async () => { expect(() => { throw new Error('x'); }).toThrow('x'); });
});
