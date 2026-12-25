const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');

const globalPlayerUrl = pathToFileURL(path.join(
  __dirname,
  '..',
  'e2e',
  'poms',
  'globalPlayer.js',
)).href;

async function withBrowserArtworkFakes(options, callback) {
  const originals = {
    document: globalThis.document,
    getComputedStyle: globalThis.getComputedStyle,
    HTMLButtonElement: globalThis.HTMLButtonElement,
    Image: globalThis.Image,
    performance: Object.getOwnPropertyDescriptor(globalThis, 'performance'),
  };
  const entryReads = [];

  class FakeButton {
    constructor() {
      this.hidden = Boolean(options.hidden);
    }

    getBoundingClientRect() {
      return {
        width: options.width ?? 72,
        height: options.height ?? 72,
      };
    }
  }

  const button = new FakeButton();
  const entries = options.entries ?? [{ name: 'http://127.0.0.1:4173/cover/Joseph.png', responseEnd: 41.5, decodedBodySize: 2048 }];
  globalThis.HTMLButtonElement = FakeButton;
  globalThis.document = {
    baseURI: 'http://127.0.0.1:4173/?surface=albums',
    querySelector(selector) {
      return selector === '#player-cover-button' ? button : null;
    },
  };
  globalThis.getComputedStyle = () => ({
    backgroundImage: options.backgroundImage ?? 'url("/cover/Joseph.png")',
  });
  // A page that loads or decodes anything for this read fails here.
  globalThis.Image = class {
    constructor() { throw new Error('The player cover read must not create an image of its own.'); }
  };
  Object.defineProperty(globalThis, 'performance', {
    configurable: true,
    value: {
      getEntriesByName(name, type) {
        entryReads.push([name, type]);
        return entries.filter((entry) => entry.name === name);
      },
      getEntriesByType: () => entries,
    },
  });

  try {
    await callback({ button, entryReads });
  } finally {
    for (const [name, value] of Object.entries(originals)) {
      if (name === 'performance') Object.defineProperty(globalThis, name, value);
      else if (value === undefined) delete globalThis[name];
      else globalThis[name] = value;
    }
  }
}

test('player artwork checkpoint reads the computed address and the page\'s own finished load of it, and loads nothing itself', async () => {
  const { readPlayerCoverLoadCheckpoint } = await import(globalPlayerUrl);
  const serializedCheckpoint = Function(
    `"use strict"; return (${readPlayerCoverLoadCheckpoint.toString()});`,
  )();

  await withBrowserArtworkFakes({}, async ({ button, entryReads }) => {
    const checkpoint = serializedCheckpoint(button);

    assert.deepEqual(entryReads, [['http://127.0.0.1:4173/cover/Joseph.png', 'resource']]);
    assert.deepEqual(checkpoint, {
      hidden: false,
      backgroundImage: 'url("/cover/Joseph.png")',
      sourceUrl: 'http://127.0.0.1:4173/cover/Joseph.png',
      width: 72,
      height: 72,
      loadedBodyBytes: 2048,
    });
  });
});

test('player artwork checkpoint rejects an address the page has not finished loading', async () => {
  const { readPlayerCoverLoadCheckpoint } = await import(globalPlayerUrl);
  const other = { name: 'http://127.0.0.1:4173/cover/Other.png', responseEnd: 12, decodedBodySize: 900 };
  const unfinished = { name: 'http://127.0.0.1:4173/cover/Joseph.png', responseEnd: 0, decodedBodySize: 0 };

  for (const entries of [[], [other], [other, unfinished]]) {
    await withBrowserArtworkFakes({ entries }, async ({ button }) => {
      assert.throws(
        () => readPlayerCoverLoadCheckpoint(button),
        new RegExp(`no finished load of the player cover address among its ${entries.length} resource entries`, 'u'),
      );
    });
  }
});

test('player artwork checkpoint rejects a load that ended with an empty body', async () => {
  const { readPlayerCoverLoadCheckpoint } = await import(globalPlayerUrl);
  const entries = [{ name: 'http://127.0.0.1:4173/cover/Joseph.png', responseEnd: 30, decodedBodySize: 0 }];

  await withBrowserArtworkFakes({ entries }, async ({ button }) => {
    assert.throws(() => readPlayerCoverLoadCheckpoint(button), /loaded the player cover address with an empty body/u);
  });
});

test('player artwork checkpoint rejects a hidden button, a button without a box and a background without an address', async () => {
  const { readPlayerCoverLoadCheckpoint } = await import(globalPlayerUrl);

  await withBrowserArtworkFakes({ hidden: true }, async ({ button }) => {
    assert.throws(() => readPlayerCoverLoadCheckpoint(button), /not visible for its artwork/u);
  });
  await withBrowserArtworkFakes({ width: 0 }, async ({ button }) => {
    assert.throws(() => readPlayerCoverLoadCheckpoint(button), /no rendered size for its artwork/u);
  });
  await withBrowserArtworkFakes({ backgroundImage: 'none' }, async ({ button }) => {
    assert.throws(() => readPlayerCoverLoadCheckpoint(button), /does not contain an artwork URL/u);
  });
});

test('FTC-PLAYER-010 reads the page first and only then proves the bytes are an image, outside the page', () => {
  const pom = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'poms', 'globalPlayer.js'), 'utf8');
  const actions = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'actions', 'galleryActions.js'), 'utf8');
  const spec = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'specs', 'galleryCoverStability.spec.js'), 'utf8');
  const playerScenario = spec.split("test('FTC-PLAYER-010", 2)[1];

  assert.match(
    pom,
    /coverButton\.evaluate\(readPlayerCoverLoadCheckpoint\)/,
  );
  assert.doesNotMatch(pom, /new Image\(|\.decode\(\)/u, 'the player POM loads and decodes nothing in the page');
  assert.match(playerScenario, /new URL\(playerCover\.sourceUrl\)/);
  assert.match(playerScenario, /playerCover\.loadedBodyBytes\)\.toBeGreaterThan\(0\)/);
  assert.match(
    playerScenario,
    /waitForLoadedCover\(\);[\s\S]*?toBe\(expectedCoverPathname\);[\s\S]*?authenticatedPageGet\(page, playerCover\.sourceUrl\);[\s\S]*?readImageSize\(await coverResponse\.body\(\)\);\s*expect\(coverImage\.width\)\.toBeGreaterThan\(0\);\s*expect\(coverImage\.height\)\.toBeGreaterThan\(0\);/u,
    'the request from outside the page comes after every page-side fact',
  );
  assert.doesNotMatch(spec, /sourceMatch\s*=\s*\/\^url/);
  assert.match(
    actions,
    /async waitForMinimumAlbumCountByHeading\(artistName, minimumAlbumCount, options = \{\}\)[\s\S]*>= selectors\.minimumAlbumCount/,
  );
  assert.match(
    playerScenario,
    /waitForSelectedArtistGallery\(ARTIST\);[\s\S]{0,200}waitForMinimumAlbumCountByHeading\(ARTIST, 2\);[\s\S]{0,200}readAlbumNamesByHeading\(ARTIST\)/,
  );
});
