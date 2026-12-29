const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// FTC-PLAYER-017 / FTC-UTIL-LOOPS-024 (PR Gates run 51674354272): the test started a 0.6 s saved loop and then
// pressed repeat. The loop ended first, stayed paused at its end with repeat on, and the wait for its next
// cycle ran out after 60 s. The real loop actions run here against a stand-in for the page with its own clock.
const LOOP_SECONDS = 0.6;
const STEP_SECONDS = 0.02;

// The page's rules (utility-loop-playback.js, bootstrap-utility-event-handlers.js): repeat is a flag any loop's
// button toggles, playing or paused; a loop that ends starts over only if the flag is on, else it stays at its end.
function standInLoopPage({ repeatClickSeconds, snapshotSeconds = 0, stopAfterFirstLook = null }) {
  const audio = { duration: LOOP_SECONDS, currentTime: 0, paused: true, readyState: 4, networkState: 1 };
  let repeat = false;
  let waited = 0;
  let frozen = false;
  const advance = (seconds) => {
    if (frozen) return;
    for (let left = seconds; left > 1e-9; left -= STEP_SECONDS) {
      if (audio.paused) continue;
      audio.currentTime += STEP_SECONDS;
      if (audio.currentTime < LOOP_SECONDS) continue;
      if (repeat) audio.currentTime = 0;
      else Object.assign(audio, { currentTime: LOOP_SECONDS, paused: true });
    }
  };
  class HTMLMediaElement {}
  HTMLMediaElement.NETWORK_IDLE = 1;
  Object.setPrototypeOf(audio, HTMLMediaElement.prototype);
  const entry = { count: async () => 1, getAttribute: async () => 'loop-1' };
  const loopEntryCard = {
    entryByName: () => entry,
    audioSelectorByLoopId: () => 'audio',
    // The page answers [snapshotSeconds] after it was asked: a busy runner.
    readAudioSnapshot: async () => {
      advance(snapshotSeconds);
      const seen = { currentTime: audio.currentTime, duration: audio.duration, paused: audio.paused };
      if (stopAfterFirstLook === 'paused') audio.paused = true;
      if (stopAfterFirstLook === 'frozen') frozen = true;
      return seen;
    },
    playButtonForEntry: () => ({ click: async () => { if (audio.currentTime >= LOOP_SECONDS) audio.currentTime = 0; audio.paused = false; } }),
    repeatButtonForEntry: () => ({
      getAttribute: async () => String(repeat),
      // The click lands [repeatClickSeconds] after it was asked for: a busy runner.
      click: async () => { advance(repeatClickSeconds); repeat = !repeat; },
    }),
    expectRepeatPressedForEntry: async () => { assert.equal(repeat, true); },
  };
  const utilityLoopsTab = {
    loopEntryCard,
    // Playwright's waitForFunction: the page's time passes while the condition is polled.
    async waitForPageCondition(callback, options, arg) {
      const globals = { document: globalThis.document, HTMLMediaElement: globalThis.HTMLMediaElement };
      Object.assign(globalThis, { document: { querySelector: () => audio }, HTMLMediaElement });
      try {
        for (let elapsed = 0; !callback(arg); elapsed += STEP_SECONDS) {
          if (elapsed * 1000 >= options.timeout) throw new Error(`Timeout ${options.timeout}ms exceeded.`);
          advance(STEP_SECONDS);
          waited += STEP_SECONDS;
        }
      } finally {
        Object.assign(globalThis, globals);
      }
    },
  };
  return { utilityLoopsTab, audio, waitedSeconds: () => waited };
}

async function loopActions(options) {
  const { UtilityLoopsActions } = await import('../e2e/actions/utilityLoopsActions.js');
  const page = standInLoopPage(options);
  return { ...page, actions: new UtilityLoopsActions(page.utilityLoopsTab) };
}

test('starting a short loop and then pressing repeat loses the loop when the click lands after its end', async () => {
  const { actions, audio } = await loopActions({ repeatClickSeconds: 0.7 });
  const loopId = await actions.playLoopByName('Expiry Lease Loop');
  await actions.enableRepeatByName('Expiry Lease Loop');
  assert.deepEqual({ paused: audio.paused, at: audio.currentTime }, { paused: true, at: LOOP_SECONDS });
  await assert.rejects(actions.waitForRepeatCycle(loopId), /Timeout 60000ms exceeded/);
});

test('a loop whose repeat is pressed before Play cycles however late the repeat click lands', async () => {
  for (const repeatClickSeconds of [0, 0.7, 5]) {
    const { actions, audio, waitedSeconds } = await loopActions({ repeatClickSeconds });
    await actions.enableRepeatByName('Expiry Lease Loop');
    const loopId = await actions.playLoopByName('Expiry Lease Loop');
    assert.equal(loopId, 'loop-1');
    const cycled = await actions.waitForRepeatCycle(loopId);
    assert.equal(cycled.paused, false);
    assert.equal(audio.paused, false);
    assert.ok(waitedSeconds() < 3, `two cycles of a 0.6 s loop, not a timeout: waited ${waitedSeconds()} s`);
  }
});

// PR Gates run 52476468456: the first look at the repeating loop came less than 0.2 s before its end, so the wait
// for a point 0.2 s further on ran out after 60 s while the loop went on playing.
test('a repeating short loop is seen to play wherever in the loop the first look lands', async () => {
  for (const snapshotSeconds of [0, 0.1, 0.3, 0.45, 0.55]) {
    const { actions, audio, waitedSeconds } = await loopActions({ repeatClickSeconds: 0, snapshotSeconds });
    await actions.enableRepeatByName('Expiry Lease Loop');
    await actions.playLoopByName('Expiry Lease Loop');
    assert.equal(audio.paused, false);
    assert.ok(waitedSeconds() < 1, `first look after ${snapshotSeconds} s: waited ${waitedSeconds()} s`);
  }
});

test('a loop that stops after the first look is never taken for a playing one', async () => {
  for (const stopAfterFirstLook of ['paused', 'frozen']) {
    for (const snapshotSeconds of [0, 0.3, 0.45]) {
      const { actions } = await loopActions({ repeatClickSeconds: 0, snapshotSeconds, stopAfterFirstLook });
      await actions.enableRepeatByName('Expiry Lease Loop');
      await assert.rejects(actions.playLoopByName('Expiry Lease Loop'), /Timeout 60000ms exceeded/, `${stopAfterFirstLook} at ${snapshotSeconds} s`);
    }
  }
});

test('the loop specs that wait for a repeat cycle press repeat before Play', () => {
  for (const spec of ['loop-edit-expiry.functional.spec.js', 'loops.functional.spec.js']) {
    const source = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'specs', spec), 'utf8');
    assert.match(source, /await utilityLoopsActions\.enableRepeatByName\(([^)]+)\);\s*\n[^\n]*utilityLoopsActions\.playLoopByName\(\1\)/, spec);
    assert.doesNotMatch(source, /playLoopByName\([^\n]*\);\s*\n\s*await utilityLoopsActions\.enableRepeatByName\(/, spec);
  }
});
