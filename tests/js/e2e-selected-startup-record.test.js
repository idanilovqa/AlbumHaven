const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const test = require('node:test');

const ARTIST = 'Fixture Artist A';
const SELECTORS = {
  headingSelector: '.heading', albumCardSelector: '.card', sidebarArtistSelector: '.artist', sidebarListSelector: '#sidebar-list',
};

// The page as its scripts see it, one state per frame; the wait asks once per frame, like Playwright's own.
function pageWithFrames(frames) {
  return {
    async waitForFunction(predicate, argument) {
      for (const frame of frames) {
        const list = {
          getAttribute: () => (frame.virtual ? 'true' : null),
          albumHavenSidebarArtistsSource: frame.virtual,
          albumHavenSidebarArtistList: { windowed: Boolean(frame.windowed) },
        };
        globalThis.window = {
          __ALBUM_HAVEN_STARTUP_METRICS__: frame.booted === false ? undefined
            : { marks: { runtime_boot_complete: {} }, startupTiming: { relationProjection: { ready: frame.ready } } },
        };
        globalThis.document = {
          querySelector: (selector) => (selector === '#sidebar-list' ? list : frame.card === false ? null : {}),
          querySelectorAll: (selector) => (selector === '.heading'
            ? (frame.headings || [ARTIST]).map((textContent) => ({ textContent }))
            : (frame.tree || []).map((name) => ({ getAttribute: () => name }))),
        };
        const value = predicate(argument);
        if (value) return { jsonValue: async () => value };
      }
      throw new Error('Timeout');
    },
  };
}

async function record(frames) {
  const helpers = path.resolve(__dirname, '../e2e/helpers/appOpenAllArtistsHelpers.js');
  const { recordSelectedStartup } = await import(pathToFileURL(helpers));
  try {
    const { projectionReady, treeArtists } = await recordSelectedStartup(pageWithFrames(frames), ARTIST, SELECTORS);
    return { projectionReady, treeArtists };
  } finally {
    delete globalThis.window;
    delete globalThis.document;
  }
}

test('the first frame that shows the selected gallery is recorded, not the complete tree of a later one', async () => {
  const complete = ['Fixture Artist A', 'Fixture Artist B'];
  assert.deepEqual(await record([
    { headings: [], tree: complete, ready: true },
    { card: false, tree: complete, ready: true },
    { booted: false, tree: complete },
    { tree: [ARTIST], ready: false },
    { tree: complete, ready: true },
  ]), { projectionReady: false, treeArtists: [ARTIST] });
});

test('stale rows and a ready projection in that frame are recorded as they are', async () => {
  const stale = [ARTIST, 'Fixture Artist B'];
  assert.deepEqual(await record([{ tree: stale, ready: true }, { tree: [ARTIST], ready: false }]),
    { projectionReady: true, treeArtists: stale });
  assert.deepEqual(await record([{ virtual: stale.map((artist) => ({ artist })), tree: [ARTIST], ready: false }]),
    { projectionReady: false, treeArtists: stale });
  assert.deepEqual(await record([{ windowed: true, tree: [ARTIST], ready: false }]),
    { projectionReady: false, treeArtists: null });
});

test('a start-up that never shows its gallery fails, and nothing is recorded', async () => {
  await assert.rejects(record([{ headings: [] }]), /Timeout/u);
});
