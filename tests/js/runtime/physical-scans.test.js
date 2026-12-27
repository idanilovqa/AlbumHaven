const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const read = (name) => fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', name), 'utf8');

function scanState() {
  const context = { physicalEditionLine: (edition) => edition.format };
  vm.runInNewContext(`${read('physical-scans.js')}\nthis.state = physicalScanState;`, context);
  return (scan) => { const { text, action } = context.state({ searched: true, editions: [], yours: [], ...scan }); return [text, action]; };
}

test('each scan says what it still needs', () => {
  const state = scanState();
  const edition = { release_id: 1, format: 'CD', owned: false };
  const mine = [{ copy_id: 5, release_id: 2 }];
  assert.deepEqual(state({ searched: false }), ['Discogs did not answer', 'retry']);
  assert.deepEqual(state({}), ['No edition found', 'search']);
  assert.deepEqual(state({ editions: [edition] }), ['CD', 'add']);
  assert.deepEqual(state({ editions: [edition], yours: mine }), ['You have another edition', 'compare']);
  assert.deepEqual(state({ editions: [{ ...edition, owned: true }], yours: mine }), ['Already in your collection', 'add']);
  assert.deepEqual(state({ editions: [edition, edition] }), ['2 editions match', 'choose']);
  assert.deepEqual(state({ editions: [edition, { ...edition, owned: true }] }), ['2 editions match · one is yours', 'choose']);
});

test('the camera reports a barcode once while it stays in view, and again after it was away', async () => {
  let now = 0;
  let inView = '4006381333931';
  const timers = [];
  const heard = [];
  const context = {
    Date: { now: () => now },
    setTimeout: (callback) => { timers.push(callback); return timers.length; },
    clearTimeout: () => {},
    navigator: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [] }) } },
    document: { createElement: () => ({ getContext: () => ({ drawImage() {}, getImageData: () => ({}) }) }) },
  };
  vm.runInNewContext(`${read('barcode-scanner.js')}\nthis.start = startBarcodeCamera; this.give = (reader) => barcodeLibraries.set('reader', reader);`, context);
  context.give(Promise.resolve({ readBarcodes: async () => (inView ? [{ isValid: true, text: inView }] : []) }));
  const video = { isConnected: true, videoWidth: 10, videoHeight: 10, play: async () => {} };
  context.start(video, { onDigits: (digits) => heard.push(digits), onState: () => {} });
  const step = async (ms) => { await new Promise(setImmediate); now += ms; timers.shift()?.(); await new Promise(setImmediate); };
  now = 10_000;
  await step(200);
  await step(200);
  await step(200);
  assert.deepEqual(heard, ['4006381333931']);
  inView = '';
  await step(1000);
  await step(1000);
  inView = '4006381333931';
  await step(200);
  assert.equal(heard.length, 2);
  inView = '9002236311036';
  await step(200);
  assert.equal(heard.length, 3);
});
