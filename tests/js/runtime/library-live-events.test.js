const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const sourcePath = path.join(
  __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'library-live-events.js',
);

class FakeEventSource {
  static CLOSED = 2;

  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.listeners = {};
    FakeEventSource.instances.push(this);
  }

  addEventListener(type, listener) {
    (this.listeners[type] ||= []).push(listener);
  }

  emit(type, data = {}, lastEventId = '') {
    for (const listener of this.listeners[type] || []) listener({ data: JSON.stringify(data), lastEventId });
  }

  close() {
    this.readyState = FakeEventSource.CLOSED;
  }
}

function load({ locks = 'granted', allows = true, channel = true } = {}) {
  FakeEventSource.instances = [];
  const calls = { viewRefreshes: 0, viewRefreshRevisions: [], ratedAlbumKeys: [], coverSaves: [], soundReleases: [], artwork: [], savedLists: [], loops: 0, loopLoads: [], appearance: 0, settings: 0, posted: [] };
  const timers = [];
  const channels = [];
  const context = {
    console,
    JSON,
    Number,
    Set,
    Object,
    Array,
    String,
    Promise,
    EventSource: FakeEventSource,
    navigator: {},
    window: {
      AlbumHavenCapabilities: { allows: (action) => allows && action === 'library.browse.read' },
      albumHavenWritesInFlight: 0,
      AlbumHavenAppearance: {
        instance: {
          controller: { dirty: false, getState() { return { dirty: this.dirty }; } },
          load: async (options) => { calls.appearance += 1; calls.appearanceOptions = options; },
        },
      },
    },
    state: {
      ui: { customCollectionArtworkByName: { Night: null, Day: null } },
      utility: {
        loopsLoaded: false,
        librarySettings: { loaded: true, settings: { a: 1 }, draft: { a: 1 } },
      },
    },
    scheduleBrowserTimeout(callback, delay) { timers.push({ callback, delay }); return timers.length; },
    clearBrowserTimeout(id) { if (timers[id - 1]) timers[id - 1].cleared = true; },
    requestLibraryChangeViewRefresh(revision, ratedAlbumKeys) {
      calls.viewRefreshes += 1;
      calls.viewRefreshRevisions.push(revision);
      calls.ratedAlbumKeys.push([...ratedAlbumKeys].sort());
    },
    refreshSavedLists: (mode, changed) => { calls.savedLists.push([mode, changed && [...changed]]); },
    refreshAlbumsAfterCoverSave: async (albumKeys) => { calls.coverSaves.push([...albumKeys].sort()); },
    followEditsQueueSoundReleases: async (states) => { calls.soundReleases.push([...states].map(([key, became]) => [key, became]).sort()); },
    refreshEditsQueueAfterChange: async () => { calls.soundReleases.push('read again'); },
    loadCustomCollectionArtwork: async (name) => { calls.artwork.push(name); },
    loadUtilityLoops: async (force, options) => { calls.loops += 1; calls.loopLoads.push({ force, ...options }); },
    loadUtilityLibrarySettings: async () => { calls.settings += 1; },
    serializeLibrarySettingsDraft: (value) => JSON.stringify(value),
  };
  if (channel) {
    context.BroadcastChannel = class {
      constructor(name) { this.name = name; this.listeners = []; channels.push(this); }
      addEventListener(_type, listener) { this.listeners.push(listener); }
      postMessage(message) { calls.posted.push(message); }
      receive(message) { this.listeners.forEach((listener) => listener({ data: message })); }
    };
  }
  if (locks === 'granted') {
    context.navigator.locks = { request: (_name, callback) => { callback(); return new Promise(() => {}); } };
  } else if (locks === 'held-elsewhere') {
    context.navigator.locks = { request: () => new Promise(() => {}) };
  }
  let now = 10000;
  context.Date = { now: () => now };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  const runTimers = () => {
    const due = timers.filter((timer) => !timer.cleared && !timer.ran);
    due.forEach((timer) => { timer.ran = true; timer.callback(); });
    return due.map((timer) => timer.delay);
  };
  const advance = (ms) => { now += ms; };
  return { context, calls, timers, channels, runTimers, advance };
}

test('the lock holder streams from the bootstrap revision and shares each event with sibling tabs', () => {
  const { context, calls, runTimers } = load();

  context.startLibraryLiveEvents(41);
  const [source] = FakeEventSource.instances;
  source.emit('change', { kinds: ['inventory'], refs: {} }, '42');
  source.emit('change', { kinds: ['covers'], refs: {} }, '43');

  assert.equal(source.url, '/api/live/library-events?since=41');
  assert.deepEqual(calls.posted.map((message) => message.revision), ['42', '43']);
  assert.deepEqual(runTimers(), [150]);
  assert.equal(calls.viewRefreshes, 1, 'events inside the window share one refresh');
  assert.equal(vm.runInContext('libraryLiveEvents.cursor', context), 43);
});

test('a tab without the lock opens no stream and applies the events its sibling shares', () => {
  const { context, calls, channels, runTimers } = load({ locks: 'held-elsewhere' });

  context.startLibraryLiveEvents(7);
  channels[0].receive({ type: 'change', revision: '9', kinds: ['ratings'], refs: { album_keys: ['a'] } });
  runTimers();

  assert.equal(FakeEventSource.instances.length, 0);
  assert.equal(calls.viewRefreshes, 1);
  assert.equal(vm.runInContext('libraryLiveEvents.cursor', context), 9, 'a later lock holder resumes after the shared revision');
});

test('events wait while this tab has its own write in flight', () => {
  const { context, calls, runTimers } = load();
  context.startLibraryLiveEvents(1);
  context.window.albumHavenWritesInFlight = 1;

  FakeEventSource.instances[0].emit('change', { kinds: ['inventory'], refs: {} }, '2');
  assert.deepEqual(runTimers(), [150]);
  assert.equal(calls.viewRefreshes, 0);

  context.window.albumHavenWritesInFlight = 0;
  assert.deepEqual(runTimers(), [300]);
  assert.equal(calls.viewRefreshes, 1);
});

test('each change kind goes to the owner of the surface that shows it', () => {
  const { context, calls, runTimers } = load();
  context.startLibraryLiveEvents(1);
  context.state.ui.nonAlbumCollectionName = 'Open';
  context.state.utility.loopsLoaded = true;
  const source = FakeEventSource.instances[0];

  source.emit('change', { kinds: ['collections'], refs: { collection_names: ['Night', 'Elsewhere'] } }, '2');
  source.emit('change', { kinds: ['loops'], refs: {} }, '3');
  source.emit('change', { kinds: ['appearance'], refs: {} }, '4');
  source.emit('change', { kinds: ['library_settings'], refs: {} }, '5');
  source.emit('change', { kinds: ['playlist.updated'], refs: { saved_lists: ['p1'] } }, '6');
  runTimers();

  assert.equal(calls.viewRefreshes, 0, 'none of these needs the gallery refetched');
  assert.deepEqual(calls.savedLists, [['playlists', ['p1']]]);
  assert.deepEqual(calls.artwork, ['Night'], 'only artwork this tab has loaded or shows');
  assert.equal(calls.loops, 1);
  assert.deepEqual(calls.loopLoads, [{ force: true, background: true }], 'the open Loops list keeps its view');
  assert.equal(calls.appearance, 1);
  assert.equal(calls.appearanceOptions?.background, true, 'never disables the open editor');
  assert.equal(calls.settings, 1);
});

test('what becomes of an approved release found by sound goes to the Edits Queue alone, by its album, the newest word last', () => {
  const { context, calls, runTimers } = load();
  context.startLibraryLiveEvents(1);
  const source = FakeEventSource.instances[0];
  const tell = (refs, revision) => source.emit('change', { kinds: ['sound_releases'], refs }, String(revision));

  tell({ sound_release_saving_album_keys: ['a'] }, 2);
  tell({ sound_release_saving_album_keys: ['b'] }, 3);
  tell({ sound_release_album_keys: ['a'] }, 4);
  tell({ sound_release_held_album_keys: ['c'] }, 5);
  runTimers();
  source.emit('change', { kinds: ['loops'], refs: {} }, '6');
  runTimers();
  assert.deepEqual(calls.soundReleases, [[['a', 'left'], ['b', 'saving'], ['c', 'held']]], 'together, and once');
  assert.equal(calls.viewRefreshes, 0, 'no other view is read again');

  tell({ bulk: ['sound_releases'] }, 7);
  runTimers();
  source.emit('resync', {}, '8');
  runTimers();
  assert.deepEqual(calls.soundReleases.slice(1), ['read again', 'read again'], 'no album named: the queue is read again');
});

test('unsaved Appearance and Library settings edits are never replaced', () => {
  const { context, calls, runTimers } = load();
  context.startLibraryLiveEvents(1);
  context.window.AlbumHavenAppearance.instance.controller.dirty = true;
  context.state.utility.librarySettings.draft = { a: 2 };

  FakeEventSource.instances[0].emit('change', { kinds: ['appearance', 'library_settings'], refs: {} }, '2');
  runTimers();

  assert.equal(calls.appearance, 0);
  assert.equal(calls.settings, 0);
});

test('a resync refreshes every surface and an unknown kind still refreshes the view', () => {
  const { context, calls, runTimers, advance } = load();
  context.startLibraryLiveEvents(1);
  context.state.utility.loopsLoaded = true;

  FakeEventSource.instances[0].emit('resync', { head: 90 }, '90');
  runTimers();
  assert.equal(calls.viewRefreshes, 1);
  assert.deepEqual(calls.artwork, ['Night', 'Day']);
  assert.deepEqual(calls.savedLists, [['playlists', null], ['album-tops', null]]);
  assert.equal(calls.loops, 1);
  assert.equal(vm.runInContext('libraryLiveEvents.cursor', context), 90);

  advance(1000);
  FakeEventSource.instances[0].emit('change', { kinds: ['something_new'], refs: {} }, '91');
  runTimers();
  assert.equal(calls.viewRefreshes, 2);
});

test('a refused stream retries later from the newest revision; lost access stops it', () => {
  const { context, timers } = load();
  context.startLibraryLiveEvents(5);
  const first = FakeEventSource.instances[0];
  first.emit('change', { kinds: ['inventory'], refs: {} }, '6');

  first.readyState = FakeEventSource.CLOSED;
  first.emit('error');
  const retry = timers.find((timer) => timer.delay === 30000);
  retry.callback();
  assert.equal(FakeEventSource.instances[1].url, '/api/live/library-events?since=6');

  FakeEventSource.instances[1].emit('unauthorized');
  assert.equal(FakeEventSource.instances[1].readyState, FakeEventSource.CLOSED);
});

test('readers without library access or EventSource never connect', () => {
  const denied = load({ allows: false });
  denied.context.startLibraryLiveEvents(1);
  assert.equal(FakeEventSource.instances.length, 0);

  const legacy = load({ locks: 'none', channel: false });
  legacy.context.startLibraryLiveEvents(null);
  assert.equal(FakeEventSource.instances[0].url, '/api/live/library-events', 'without a cursor the server follows from its current head');
});

// Owner 2026-11-22: "merged two albums. In another tab I checked - still two album cards were shown".
// Their stream was open through a tunnel and never delivered the notice; the status check got through.
test('a change the stream never delivered is caught up from the status check', () => {
  const { context, calls, runTimers } = load();
  context.startLibraryLiveEvents(9);

  context.observeLibraryLiveEventsHead(10);
  runTimers();
  assert.equal(calls.viewRefreshes, 0, 'one check only leads a notice still on its way');

  context.observeLibraryLiveEventsHead(10);
  runTimers();
  assert.equal(calls.viewRefreshes, 1);
  assert.equal(vm.runInContext('libraryLiveEvents.cursor', context), 10);

  context.observeLibraryLiveEventsHead(10);
  context.observeLibraryLiveEventsHead(10);
  runTimers();
  assert.equal(calls.viewRefreshes, 1, 'caught up once');
});

test('a tab without the stream catches up by itself', () => {
  const { context, calls, runTimers } = load({ locks: 'held-elsewhere' });
  context.startLibraryLiveEvents(9);
  context.observeLibraryLiveEventsHead(10);
  context.observeLibraryLiveEventsHead(11);
  runTimers();
  assert.equal(calls.viewRefreshes, 1);
});

test('a status check adds no refresh when the stream delivers, or before live updates start', () => {
  const { context, calls, runTimers } = load();
  context.observeLibraryLiveEventsHead(5);
  context.observeLibraryLiveEventsHead(5);
  runTimers();
  assert.equal(calls.viewRefreshes, 0);

  context.startLibraryLiveEvents(9);
  context.observeLibraryLiveEventsHead(10);
  FakeEventSource.instances[0].emit('change', { kinds: ['loops'], refs: {} }, '10');
  context.observeLibraryLiveEventsHead(10);
  context.observeLibraryLiveEventsHead(null);
  runTimers();
  assert.equal(calls.viewRefreshes, 0);
});

test('every status poll hands the newest change to live updates', () => {
  const poll = fs.readFileSync(path.join(path.dirname(sourcePath), 'gallery-refresh-and-status.js'), 'utf8');
  assert.match(poll, /observeLibraryLiveEventsHead\(data\.live_events_head\)/);
});

test('a burst of changes refreshes the view at most once a second', () => {
  const { context, calls, runTimers, advance } = load();
  context.startLibraryLiveEvents(1);
  const source = FakeEventSource.instances[0];

  source.emit('change', { kinds: ['inventory'], refs: {} }, '2');
  runTimers();
  advance(200);
  source.emit('change', { kinds: ['inventory'], refs: {} }, '3');
  assert.deepEqual(runTimers(), [150]);
  assert.equal(calls.viewRefreshes, 1, 'the second change waits for the interval');

  advance(800);
  assert.deepEqual(runTimers(), [800]);
  assert.equal(calls.viewRefreshes, 2, 'the deferred change is not lost');
});

test('an inventory change keeps album details fetched at or after the revision it names', () => {
  // FTC-TAGS-009/020 (888fe247b for the status poll): this tab's own save announces its revision, so details
  // the page fetched after the save survive the refresh it triggers.
  const { context, calls, runTimers, advance } = load();
  context.startLibraryLiveEvents(1);
  const source = FakeEventSource.instances[0];

  source.emit('change', { kinds: ['inventory'], refs: { inventory_revisions: ['9', '10'] } }, '2');
  source.emit('change', { kinds: ['inventory', 'loops'], refs: { inventory_revisions: ['8'] } }, '3');
  runTimers();
  assert.deepEqual(calls.viewRefreshRevisions, [10], 'the newest named revision, compared as a number');

  advance(200);
  source.emit('change', { kinds: ['inventory'], refs: { inventory_revisions: ['11'] } }, '4');
  runTimers();
  advance(800);
  runTimers();
  assert.deepEqual(calls.viewRefreshRevisions, [10, 11], 'a throttled change keeps its revision');

  for (const [kinds, refs] of [
    [['inventory'], {}],
    [['inventory'], { bulk: ['inventory'] }],
    [['inventory', 'track_preferences'], { inventory_revisions: ['12'], track_refs: ['t'] }],
  ]) {
    advance(1000);
    source.emit('change', { kinds, refs }, '5');
    runTimers();
  }
  advance(1000);
  source.emit('resync', { head: 90 }, '90');
  runTimers();
  assert.deepEqual(calls.viewRefreshRevisions.slice(2), [Infinity, Infinity, Infinity, Infinity],
    'a change naming no inventory revision, another kind or a resync drops every cached album');
});

test('a ratings change drops only the albums it names, old and new keys of a re-keyed album', () => {
  // A tag save that renames an album moves its ratings: the save's own events name its revision and both keys.
  const { context, calls, runTimers, advance } = load();
  context.startLibraryLiveEvents(1);
  const source = FakeEventSource.instances[0];

  source.emit('change', { kinds: ['inventory'], refs: { inventory_revisions: ['20'] } }, '2');
  source.emit('change', { kinds: ['ratings'], refs: { album_keys: ['new-key', 'old-key'] } }, '3');
  runTimers();
  assert.deepEqual(calls.viewRefreshRevisions, [20]);
  assert.deepEqual(calls.ratedAlbumKeys, [['new-key', 'old-key']]);

  advance(1000);
  source.emit('change', { kinds: ['ratings'], refs: { album_keys: ['other'] } }, '4');
  runTimers();
  assert.deepEqual(calls.viewRefreshRevisions.slice(1), [0], 'a ratings change alone drops no other album');
  assert.deepEqual(calls.ratedAlbumKeys.slice(1), [['other']]);

  advance(200);
  source.emit('change', { kinds: ['ratings'], refs: { album_keys: ['later'] } }, '5');
  runTimers();
  advance(800);
  runTimers();
  assert.deepEqual(calls.ratedAlbumKeys.slice(2), [['later']], 'a throttled ratings change keeps its albums');

  advance(1000);
  source.emit('change', { kinds: ['ratings'], refs: { bulk: ['ratings'] } }, '6');
  runTimers();
  assert.deepEqual(calls.viewRefreshRevisions.slice(3), [Infinity], 'a bulk ratings change drops every album');
});

// Bounded-interaction contracts: the real live-event code at a small and a
// production-calibration burst, with every owner it reaches counted.
function loadCounted(options) {
  const { countedCollection, createInteractionCounter } = require('../helpers/bounded-interaction-counter');
  const counter = createInteractionCounter();
  const harness = load(options);
  const { context } = harness;
  context.EventSource = class extends FakeEventSource {
    constructor(url) { super(url); counter.count('requests'); }
    addEventListener(type, listener) { counter.count('listeners'); super.addEventListener(type, listener); }
  };
  const schedule = context.scheduleBrowserTimeout;
  context.scheduleBrowserTimeout = (callback, delay) => { counter.count('timers'); return schedule(callback, delay); };
  const counted = (fn) => (...args) => { counter.count('requests'); return fn(...args); };
  for (const name of ['requestLibraryChangeViewRefresh', 'loadCustomCollectionArtwork', 'loadUtilityLoops', 'loadUtilityLibrarySettings']) {
    context[name] = counted(context[name]);
  }
  // Each change names its collection and a loaded one; the arrays it carries are counted.
  const change = (index) => ({
    kinds: countedCollection(['inventory', 'collections'], counter),
    refs: { collection_names: countedCollection([`Collection ${index}`, 'Night'], counter) },
  });
  return { ...harness, counter, change };
}

test('bounded interaction: a sibling tab message after a burst of queued changes reschedules one flush that refreshes once', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const lastMessage = async (events) => {
    const { context, calls, channels, counter, change, runTimers } = loadCounted({ locks: 'held-elsewhere' });
    context.startLibraryLiveEvents(1);
    for (let index = 0; index < events - 1; index += 1) {
      channels[0].receive({ type: 'change', revision: String(index + 2), ...change(index) });
    }
    const counts = await counter.measure(() => {
      channels[0].receive({ type: 'change', revision: String(events + 1), ...change(events) });
      runTimers();
    });
    assert.equal(calls.viewRefreshes, 1, 'the whole burst shares one view refresh');
    assert.deepEqual(calls.artwork, ['Night'], 'only the loaded collection artwork reloads');
    assert.equal(vm.runInContext('libraryLiveEvents.cursor', context), events + 1);
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/library-live-events.js#startLibraryLiveEvents',
    small: 20,
    large: 14000,
    run: lastMessage,
    budgets: { itemsVisited: 4, timers: 1, requests: 2, listeners: 0 },
    growth: { metric: 'requests', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

test('bounded interaction: a coalesced flush after a burst of stream changes reloads one artwork and one throttled view refresh', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const flush = async (events) => {
    const { context, calls, counter, change, runTimers, advance } = loadCounted();
    context.startLibraryLiveEvents(1);
    const [source] = FakeEventSource.instances;
    source.emit('change', { kinds: ['inventory'], refs: {} }, '2');
    runTimers();
    for (let index = 0; index < events; index += 1) {
      const message = change(index);
      source.emit('change', { kinds: [...message.kinds], refs: { collection_names: [...message.refs.collection_names] } }, String(index + 3));
    }
    const counts = await counter.measure(() => {
      // Inside the one-second window the view refresh waits once; the artwork owner runs now.
      runTimers();
      advance(1000);
      runTimers();
    });
    assert.equal(calls.viewRefreshes, 2, 'the burst adds one refresh to the first change');
    assert.deepEqual(calls.artwork, ['Night']);
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/library-live-events.js#scheduleLibraryLiveEventsFlush',
    small: 20,
    large: 14000,
    run: flush,
    budgets: { itemsVisited: 0, timers: 1, requests: 2, listeners: 0 },
    growth: { metric: 'requests', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

test('bounded interaction: a refused stream after many failed reconnects schedules one retry that opens one stream', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter');
  const refusal = () => {
    const source = FakeEventSource.instances.at(-1);
    source.readyState = FakeEventSource.CLOSED;
    source.emit('error');
  };
  const reconnect = async (failures) => {
    const { context, counter, runTimers } = loadCounted();
    context.startLibraryLiveEvents(5);
    for (let index = 0; index < failures; index += 1) { refusal(); runTimers(); }
    const counts = await counter.measure(() => { refusal(); runTimers(); });
    assert.equal(FakeEventSource.instances.length, failures + 2);
    assert.equal(FakeEventSource.instances.at(-1).url, '/api/live/library-events?since=5');
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/library-live-events.js#openLibraryLiveEventsSource',
    small: 3,
    large: 1000,
    run: reconnect,
    budgets: { timers: 1, requests: 1, listeners: 4, itemsVisited: 0 },
    growth: { metric: 'timers', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

const coverSave = (...keys) => ({ kinds: ['covers'], refs: { cover_album_keys: keys } });

test('a cover save that names its album reads that album alone, here and in a sibling tab', () => {
  const holder = load();
  holder.context.startLibraryLiveEvents(1);
  FakeEventSource.instances[0].emit('change', coverSave('saved'), '2');
  holder.runTimers();
  assert.deepEqual([holder.calls.coverSaves, holder.calls.viewRefreshes], [[['saved']], 0]);

  const sibling = load({ locks: 'held-elsewhere' });
  sibling.context.startLibraryLiveEvents(1);
  sibling.channels[0].receive(holder.calls.posted[0]);
  sibling.runTimers();
  assert.deepEqual([sibling.calls.coverSaves, sibling.calls.viewRefreshes], [[['saved']], 0]);
});

for (const [name, events] of [
  ['a cover change that names no album', [{ kinds: ['covers'], refs: {} }]],
  ['a bulk cover change', [{ kinds: ['covers'], refs: { cover_album_keys: ['saved'], bulk: ['covers'] } }]],
  ['a named and an unnamed cover change together', [coverSave('saved'), { kinds: ['covers'], refs: {} }]],
  ['a cover save with a second kind in its event', [{ kinds: ['covers', 'inventory'], refs: { cover_album_keys: ['saved'], inventory_revisions: ['9'] } }]],
  ['a cover save and a rating in one window', [coverSave('saved'), { kinds: ['ratings'], refs: { album_keys: ['rated'] } }]],
]) {
  test(`${name} loads the whole view, every kept album with it`, () => {
    const { context, calls, runTimers } = load();
    context.startLibraryLiveEvents(1);
    events.forEach((event, index) => FakeEventSource.instances[0].emit('change', event, String(index + 2)));
    runTimers();
    assert.deepEqual(calls.coverSaves, []);
    assert.deepEqual([calls.viewRefreshes, calls.viewRefreshRevisions], [1, [Infinity]]);
  });
}

test('cover saves one after another are read at most once a second, together', () => {
  const { context, calls, runTimers, advance } = load();
  context.startLibraryLiveEvents(1);
  const [source] = FakeEventSource.instances;
  source.emit('change', coverSave('first'), '2');
  runTimers();
  source.emit('change', coverSave('second'), '3');
  runTimers();
  source.emit('change', coverSave('third'), '4');
  runTimers();
  assert.deepEqual(calls.coverSaves, [['first']]);
  advance(1000);
  runTimers();
  assert.deepEqual(calls.coverSaves, [['first'], ['second', 'third']]);
  assert.equal(calls.viewRefreshes, 0);
});

test('the page counts the changes that may concern a cover, and none while no stream or no server head exists', () => {
  const { context } = load();
  assert.equal(context.liveCoverChangesSeen(41), null, 'not started');

  context.startLibraryLiveEvents(41);
  const [source] = FakeEventSource.instances;
  assert.equal(context.liveCoverChangesSeen(41), 0);
  source.emit('change', { kinds: ['ratings'], refs: { album_keys: ['a'] } }, '42');
  assert.equal(context.liveCoverChangesSeen(42), 0);
  source.emit('change', { kinds: ['covers'], refs: { cover_album_keys: ['a'] } }, '43');
  source.emit('change', { kinds: ['covers'], refs: {} }, '44');
  source.emit('resync', {}, '45');
  assert.equal(context.liveCoverChangesSeen(45), 3);
  assert.equal(context.liveCoverChangesSeen(null), null, 'the server has no stream');
});
