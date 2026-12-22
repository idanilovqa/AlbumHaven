import assert from 'node:assert/strict';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const galleryPageUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;

// FTC-GALLERY-NAV-031 failed by exactly 500 px: a wheel sent while the previous page's request was starting landed
// after the prepend's anchor restore. This gallery is one the test steps by hand: a wheel's scroll, its render, its
// settle and its measurement each happen in a later turn than the wheel, as in the browser.
async function driveGallery({ scrollTop, requestAt, requestOnSettle = false }) {
  const { GalleryPage } = await import(galleryPageUrl);
  const names = ['document', 'state', 'rootGalleryPageRequest', '__ALBUM_HAVEN_VIRTUAL_GRID__'];
  const saved = names.map(name => Object.getOwnPropertyDescriptor(globalThis, name));
  const log = [];
  const listeners = new Set();
  const pending = [];
  let sequence = 1;
  let outstanding = 0;
  const gallery = {
    scrollTop,
    addEventListener: (_type, listener) => listeners.add(listener),
    removeEventListener: (_type, listener) => listeners.delete(listener),
  };
  const grid = {
    events: [{ sequence }],
    lastByType: { 'measure-completed': { sequence } },
    latestScroll: { renderGeneration: 3, renderRafOwner: 1, scrollTop },
    latestRender: { renderGeneration: 3, renderRafOwner: 1, viewportTop: scrollTop },
    latestMeasurement: { renderGeneration: 3, changed: false },
  };
  const record = type => {
    sequence += 1;
    grid.events.push({ sequence, type });
    grid.lastByType[type] = { sequence };
  };
  const requestIfNear = () => {
    if (gallery.scrollTop > requestAt || globalThis.rootGalleryPageRequest) return;
    globalThis.rootGalleryPageRequest = { cursor: 'previous-1' };
    log.push('request');
  };
  const wheel = (_x, deltaY) => {
    assert.equal(globalThis.rootGalleryPageRequest, null, 'no wheel is sent once the previous page is requested');
    assert.equal(outstanding, 0, 'no wheel is sent while another is outstanding');
    outstanding += 1;
    log.push('wheel');
    pending.push(() => {
      gallery.scrollTop = Math.max(0, gallery.scrollTop + deltaY);
      if (!requestOnSettle) requestIfNear();
      grid.latestScroll = { renderGeneration: 3, renderRafOwner: sequence + 1, scrollTop: gallery.scrollTop };
      record('scroll-event');
      listeners.forEach(listener => listener());
    }, () => {
      grid.latestRender = { ...grid.latestRender, renderRafOwner: grid.latestScroll.renderRafOwner, viewportTop: gallery.scrollTop };
      record('render-completed');
    }, () => {
      if (requestOnSettle) requestIfNear();
    }, () => {
      record('measure-completed');
      outstanding -= 1;
    });
  };
  const handle = value => ({
    evaluate: async (callback, arg) => callback(value, arg),
    jsonValue: async () => value,
    dispose: async () => {},
  });
  let watched = null;
  const pom = Object.assign(Object.create(GalleryPage.prototype), {
    galleryScroll: { boundingBox: async () => ({ x: 0, y: 0, width: 900, height: 320 }) },
    page: {
      mouse: { move: async () => {}, wheel: async (x, y) => wheel(x, y) },
      evaluateHandle: async (callback, arg) => handle(watched = callback(arg)),
      async waitForFunction(predicate, arg) {
        for (let turn = 0; turn < 20; turn += 1) {
          const value = predicate({ ...arg, watch: watched });
          if (value) return handle(value);
          pending.shift()?.();
        }
        throw new Error('waitForFunction timed out');
      },
    },
  });
  Object.assign(globalThis, {
    document: { querySelector: () => gallery },
    state: { view: { gallery_page: { previous_cursor: 'previous-1' } } },
    rootGalleryPageRequest: null,
    __ALBUM_HAVEN_VIRTUAL_GRID__: grid,
  });
  try {
    await pom.wheelUpUntilPreviousPageRequested({ maxWheels: 5 });
    return { log, scrollTop: gallery.scrollTop, listeners: listeners.size };
  } finally {
    names.forEach((name, index) => {
      if (saved[index]) Object.defineProperty(globalThis, name, saved[index]); else delete globalThis[name];
    });
  }
}

test('a request started by a wheel\'s own scroll ends the wheels, and each earlier wheel settles first', async () => {
  assert.deepEqual(await driveGallery({ scrollTop: 2000, requestAt: 1000 }),
    { log: ['wheel', 'wheel', 'request'], scrollTop: 1000, listeners: 0 });
});

test('a request the app starts only when the scroll settles still ends the wheels', async () => {
  assert.deepEqual(await driveGallery({ scrollTop: 2000, requestAt: 1000, requestOnSettle: true }),
    { log: ['wheel', 'wheel', 'request'], scrollTop: 1000, listeners: 0 });
});

test('a request that never starts fails by name instead of wheeling on', async () => {
  await assert.rejects(driveGallery({ scrollTop: 9000, requestAt: -1 }), /No previous gallery page was requested after 5 settled wheels/);
});

test('the wheels end when the page was already applied before its request could be seen in flight', async () => {
  const { readPreviousPageWheelOutcome } = await import(galleryPageUrl);
  const saved = Object.getOwnPropertyDescriptor(globalThis, 'state');
  globalThis.state = { view: { gallery_page: { previous_cursor: 'previous-0' } } };
  try {
    const watch = { appliedSequence: 4, previousCursor: 'previous-1' };
    assert.equal(readPreviousPageWheelOutcome({ galleryScrollSelector: '#albums-scroll', watch }), 'requested');
    assert.equal(readPreviousPageWheelOutcome({ galleryScrollSelector: '#albums-scroll', watch: { ...watch, appliedSequence: null } }), false,
      'a wheel still on its way is never settled');
  } finally {
    if (saved) Object.defineProperty(globalThis, 'state', saved); else delete globalThis.state;
  }
});
