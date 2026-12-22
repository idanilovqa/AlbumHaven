const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const repoRoot = path.resolve(__dirname, '..', '..');

// Runs an observer's page function in a fake page whose animation frames run only when the test asks.
function createFramePage() {
  let queued = [];
  const page = {
    async evaluateHandle(callback, arg) {
      const observation = callback(arg);
      return {
        async evaluate(read) { return read(observation); },
        async dispose() {},
      };
    },
  };
  return {
    page,
    requestAnimationFrame(callback) { queued.push(callback); },
    runFrame() {
      const callbacks = queued;
      queued = [];
      callbacks.forEach((callback) => callback());
    },
  };
}

test('Cover Lookup frame observers record a state painted after their last frame before they stop', async () => {
  // FTC-COVERS-028: a cached reopen renders inside the click, the ready check passes without a frame,
  // and the observer used to stop before any frame sampled it.
  const { CoverLookup } = await import(pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/coverLookup.js')).href);
  const frames = createFramePage();
  const lookup = Object.create(CoverLookup.prototype);
  lookup.page = frames.page;
  let titles = [];
  const originalDocument = globalThis.document;
  const originalRequestAnimationFrame = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = frames.requestAnimationFrame;
  globalThis.document = {
    querySelectorAll: () => titles.map((title) => ({
      getClientRects: () => [{}],
      querySelector: () => ({ textContent: title }),
    })),
  };
  try {
    const observation = await lookup.startDrawerOrderObservation();
    frames.runFrame();
    titles = ['Crack The Skye Fixture 09'];
    const finishing = lookup.finishFrameObservation(observation);
    frames.runFrame();
    assert.deepEqual(await finishing, [[], ['Crack The Skye Fixture 09']]);
  } finally {
    globalThis.document = originalDocument;
    globalThis.requestAnimationFrame = originalRequestAnimationFrame;
  }
});
