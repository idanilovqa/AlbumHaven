const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Undo from Log History of an Edits Queue write: assessed once on select, then undone (asking first when something
// changed since), refused with its reason, or shown Undone. Fictional sample entries only.
const dir = path.resolve(__dirname, '../../../music_app/static/js/runtime');
const tagWrite = { id: 'e41', action: 'MusicBrainz tags written', source: 'musicbrainz', undo_ref: 'tags:41', timestamp: '2026-12-21T10:21:00Z' };
const moveWrite = { id: 'e39', action: 'MusicBrainz files moved', source: 'musicbrainz', undo_ref: 'steps:7,8', timestamp: '2026-12-21T10:19:00Z' };
const split = { id: 'e38', action: 'MusicBrainz file split', source: 'musicbrainz', timestamp: '2026-12-21T10:18:00Z' };

const wholeWrite = { id: 'e50', action: 'MusicBrainz changes written', source: 'musicbrainz', undo_ref: 'run:77', timestamp: '2026-12-21T10:22:00Z' };

function setup({ assess = {}, undo = [] } = {}) {
  const timers = [];
  const calls = [], dialogs = [], toasts = [], queueRefreshes = [];
  let html = '', slot = '';
  const answers = [...undo];
  // What the server's journal is at, and what happens while an undo is asked for or the list is read.
  const server = { revision: '1:7:0', onUndo: null, onList: null };
  const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
  const context = vm.createContext({ setTimeout: (run, pause) => { timers.push({ run, pause }); return timers.length; },
    clearTimeout: id => { if (timers[id - 1]) timers[id - 1].run = null; }, Date, Intl, URLSearchParams, console, encodeURIComponent,
    state: { utility: { activeTab: 'log-history', logHistory: [] } },
    escapeHtml: value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'),
    formatLogHistoryTimestamp: value => String(value || ''),
    window: {},
    fetch: async (url, options = {}) => {
      calls.push({ url, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : null });
      if (url.startsWith('/utilities/log-history')) {
        const id = new URLSearchParams(url.split('?')[1]).get('event_ids');
        const items = [tagWrite, moveWrite, split, wholeWrite].filter(item => !id || item.id === id);
        if (!id) await server.onList?.();
        return reply(200, { ok: true, items, snapshot: 's', revision: server.revision, allowed_actions: { 'library.logs.read': true } });
      }
      if (options.method === 'POST') { await server.onUndo?.(); const [status, body] = answers.shift(); return reply(status, body); }
      const ref = new URLSearchParams(url.split('?')[1]).get('undo_ref');
      const queued = assess[ref];
      const [status, body] = (Array.isArray(queued?.[0]) ? queued.shift() : queued) || [200, null];
      return reply(status, body);
    },
    showAppFormDialog: async options => { dialogs.push(options); return context.answerDialog; },
    answerDialog: true,
    showToast: (message, tone) => toasts.push([message, tone]),
    refreshEditsQueueAfterChange: () => queueRefreshes.push('queue'),
    // The entry's Undo alone is repainted while it counts.
    getUtilityModalElements: () => ({ overlay: { hidden: false }, detail: { querySelector: selector => (selector === '[data-log-history-undo]'
      ? { set innerHTML(markup) { html = html.replace(slot, () => markup); slot = markup; } } : null) } }),
  });
  vm.runInContext(fs.readFileSync(path.resolve(dir, '../button-component.js'), 'utf8'), context);
  for (const name of ['alert-components', 'utility-log-history-query', 'utility-log-history-ui']) {
    vm.runInContext(fs.readFileSync(path.join(dir, `${name}.js`), 'utf8'), context);
  }
  context.renderUtilityLogHistory = () => {
    const value = context.getUtilityLogHistoryController().getState();
    html = context.buildUtilityLogHistoryConsole(value);
    slot = context.buildHistoryUndo(value.items.find(item => item.id === value.selectedEventId));
  };
  const undoCalls = () => calls.filter(call => call.url.startsWith('/api/musicbrainz/corrections/history/undo'));
  // The status read names a newer journal, as for any activity.
  const status = revision => context.getUtilityLogHistoryController().markStale(revision);
  return { context, calls, timers, server, status, undoCalls, dialogs, toasts, queueRefreshes, html: () => html,
    select: async id => { await context.selectUtilityLogHistoryEvent(id); await new Promise(done => setImmediate(done)); },
    click: () => context.handleUtilityLogHistoryAction('undo-write') };
}

const undoButton = html => html.match(/<button[^>]*data-log-history-action="undo-write"[^>]*>/)?.[0] || '';

test('a selected write is assessed once and shows a hollow small Undo, the height of the Undone badge', async () => {
  const h = setup({ assess: { 'tags:41': [200, { state: 'ready', questions: [] }] } });
  await h.select('e41');
  assert.deepEqual(h.undoCalls().map(call => [call.method, call.url]),
    [['GET', '/api/musicbrainz/corrections/history/undo?undo_ref=tags%3A41']]);
  const button = undoButton(h.html());
  assert.match(button, /ui-button--secondary/);
  assert.match(button, /ui-button--quiet/);
  assert.match(button, /ui-button--small/);
  assert.match(button, /aria-label="Undo this write"/);
  assert.match(h.html(), /<svg class="ui-icon ui-button__icon"[^>]*>.*?<\/svg>Undo<\/span>/, 'its pictogram says what it takes back');
  assert.doesNotMatch(button, /disabled/);
  assert.doesNotMatch(button, /ui-button--primary/);
  // Selecting it again, or another entry and back, never asks the server again.
  await h.context.selectUtilityLogHistoryEvent('e41');
  await h.select('e39');
  await h.select('e41');
  assert.deepEqual(h.undoCalls().map(call => call.url.split('=')[1]), ['tags%3A41', 'steps%3A7%2C8']);
});

test('nothing changed since: Undo puts it back at once, then shows Undone and refreshes the list and the queue', async () => {
  const h = setup({ assess: { 'tags:41': [200, { state: 'ready', questions: [] }] }, undo: [[200, { undone: true }]] });
  await h.select('e41');
  const before = h.calls.length;
  await h.click();
  assert.equal(h.dialogs.length, 0);
  assert.deepEqual(h.undoCalls().at(-1), { url: '/api/musicbrainz/corrections/history/undo', method: 'POST', body: { undo_ref: 'tags:41' } });
  assert.match(h.html(), /<span class="ui-status-badge ui-status-badge--neutral ui-status-badge--small">Undone<\/span>/);
  assert.equal(undoButton(h.html()), '');
  // One navigation read brings in the undo's own entry; the Edits Queue reads its rows again.
  assert.deepEqual(h.calls.slice(before + 1).map(call => call.url.split('?')[0]), ['/utilities/log-history']);
  assert.deepEqual(h.queueRefreshes, ['queue']);
});

test('changed since: one question lists each change, and Undo sends its answer', async () => {
  const questions = [{ label: '01.flac', message: "01 - Lantern Song.flac: Title was changed to 'Lantern <Live>' after this. Put back 'Lantern Sng'?" },
    { label: '02.flac', message: '02 - Low Tide.flac is no longer in the library, so its tags stay as they are.' }];
  const h = setup({ assess: { 'tags:41': [200, { state: 'ready', questions, token: 'a'.repeat(64) }] }, undo: [[200, { undone: true }]] });
  await h.select('e41');
  await h.click();
  assert.equal(h.dialogs.length, 1);
  const [dialog] = h.dialogs;
  assert.equal(dialog.title, 'Put back these tags?');
  assert.equal(dialog.submitLabel, 'Undo');
  assert.equal(dialog.buttonSize, 'small');
  assert.equal(dialog.submitVariant, undefined);
  assert.match(dialog.contentHtml, /Title was changed to 'Lantern &lt;Live&gt;' after this/);
  assert.match(dialog.contentHtml, /02 - Low Tide\.flac is no longer in the library/);
  assert.deepEqual(h.undoCalls().at(-1).body, { undo_ref: 'tags:41', confirm: 'a'.repeat(64) });
  assert.match(h.html(), />Undone</);
});

test('Cancel in the question undoes nothing', async () => {
  const h = setup({ assess: { 'steps:7,8': [200, { state: 'ready', questions: [{ label: 'a', message: 'Moved again.' }], token: 'b'.repeat(64) }] } });
  await h.select('e39');
  h.context.answerDialog = null;
  await h.click();
  assert.equal(h.dialogs[0].title, 'Undo this write?');
  assert.equal(h.undoCalls().filter(call => call.method === 'POST').length, 0);
  assert.doesNotMatch(undoButton(h.html()), /disabled/);
});

test('values that changed between the question and the click are asked again, with what they are now', async () => {
  const h = setup({ assess: { 'tags:41': [200, { state: 'ready', questions: [{ label: 'a', message: 'First.' }], token: 'c'.repeat(64) }] },
    undo: [[200, { ask: { state: 'ready', questions: [{ label: 'a', message: 'Changed again.' }], token: 'd'.repeat(64) } }], [200, { undone: true }]] });
  await h.select('e41');
  await h.click();
  assert.deepEqual(h.dialogs.map(dialog => /<p>([^<]*)<\/p>/.exec(dialog.contentHtml)[1]), ['First.', 'Changed again.']);
  assert.deepEqual(h.undoCalls().filter(call => call.method === 'POST').map(call => call.body.confirm), ['c'.repeat(64), 'd'.repeat(64)]);
  assert.match(h.html(), />Undone</);
});

test('refused: Undo stays disabled with the exact reason beside it, and a click sends nothing', async () => {
  const reason = 'Another file is already named 01 - Glass Stairwell.flac, so nothing was moved back.';
  const h = setup({ assess: { 'steps:7,8': [200, { state: 'refused', reason }] } });
  await h.select('e39');
  assert.match(undoButton(h.html()), /disabled/);
  assert.match(h.html(), /on-page-alert--info" role="status"/);
  assert.ok(h.html().includes(reason));
  await h.click();
  assert.equal(h.undoCalls().filter(call => call.method === 'POST').length, 0);
});

test('a refused write is assessed again each time it is selected: once its reason is gone, Undo is ready', async () => {
  const reason = 'Another file is already named 01 - Glass Stairwell.flac, so nothing was moved back.';
  const assess = { 'steps:7,8': [200, { state: 'refused', reason }] };
  const h = setup({ assess });
  await h.select('e39');
  assert.match(undoButton(h.html()), /disabled/);
  // The other file is renamed: the next selection asks again, and Undo can be clicked.
  assess['steps:7,8'] = [200, { state: 'ready', questions: [] }];
  await h.select('e41');
  await h.select('e39');
  assert.doesNotMatch(undoButton(h.html()), /disabled/);
  assert.ok(!h.html().includes(reason));
  // Ready now: selected again, it is not asked about again.
  await h.select('e41');
  await h.select('e39');
  assert.deepEqual(h.undoCalls().map(call => call.url.split('=')[1]),
    ['steps%3A7%2C8', 'tags%3A41', 'steps%3A7%2C8']);
});

test('refused at the click (409): the reason replaces the Undo', async () => {
  const h = setup({ assess: { 'tags:41': [200, { state: 'ready', questions: [] }] },
    undo: [[409, { detail: '01 - Lantern Song.flac is no longer in the library, so no tags were put back.' }]] });
  await h.select('e41');
  await h.click();
  assert.match(undoButton(h.html()), /disabled/);
  assert.ok(h.html().includes('so no tags were put back.'));
  assert.deepEqual(h.queueRefreshes, []);
});

test('without permission the reason is shown; an account that may not read it sees no Undo at all', async () => {
  const h = setup({ assess: { 'tags:41': [200, { state: 'refused', reason: 'Writing files is not allowed here.' }], 'steps:7,8': [403, { detail: 'Forbidden' }] } });
  await h.select('e41');
  assert.match(undoButton(h.html()), /disabled/);
  assert.ok(h.html().includes('Writing files is not allowed here.'));
  await h.select('e39');
  assert.equal(undoButton(h.html()), '');
  assert.doesNotMatch(h.html(), /on-page-alert/);
});

test('already undone shows Undone; a split and a write with no record show nothing, and a split is never asked about', async () => {
  const h = setup({ assess: { 'tags:41': [200, { state: 'undone' }], 'steps:7,8': [200, null] } });
  await h.select('e41');
  assert.match(h.html(), />Undone</);
  assert.equal(undoButton(h.html()), '');
  await h.select('e39');
  assert.equal(undoButton(h.html()), '');
  await h.select('e38');
  assert.equal(undoButton(h.html()), '');
  assert.equal(h.undoCalls().length, 2);
});

test('a failed request keeps the Undo as it was and says so', async () => {
  const h = setup({ assess: { 'tags:41': [200, { state: 'ready', questions: [] }] }, undo: [[500, { detail: 'The write could not be undone.' }]] });
  await h.select('e41');
  await h.click();
  assert.doesNotMatch(undoButton(h.html()), /disabled/);
  assert.deepEqual(h.toasts, [['The write could not be undone.', 'error']]);
});

test('Cancel on a question asked again leaves Undo ready, as before the click', async () => {
  const h = setup({ assess: { 'tags:41': [200, { state: 'ready', questions: [] }] },
    undo: [[200, { ask: { state: 'ready', questions: [{ label: 'a', message: 'Changed again.' }], token: 'e'.repeat(64) } }]] });
  await h.select('e41');
  h.context.answerDialog = null;
  await h.click();
  assert.equal(h.dialogs.length, 1);
  assert.equal(h.undoCalls().filter(call => call.method === 'POST').length, 1);
  assert.doesNotMatch(undoButton(h.html()), /disabled/);
});

test('a whole write: Undo counts what went back, one read at a time, and ends as Undone with what stayed', async () => {
  const note = "339 changes put back. Not put back: Harbor Lights, 01.flac: the title was changed to 'Lantern' afterwards.";
  const h = setup({ assess: { 'run:77': [[200, { state: 'ready', questions: [] }], [200, { state: 'undoing', done: 120, total: 345, waits: 'Files are being written.' }],
    [200, { state: 'undone', note }]] }, undo: [[200, { state: 'undoing', done: 0, total: 345 }]] });
  await h.select('e50');
  assert.doesNotMatch(undoButton(h.html()), /disabled/);
  await h.click();
  assert.equal(h.dialogs.length, 0, 'nothing is asked first');
  assert.deepEqual(h.undoCalls().at(-1).body, { undo_ref: 'run:77' });
  assert.match(h.html(), /Undoing… 0 of 345/);
  assert.match(undoButton(h.html()), /disabled/);

  assert.deepEqual(h.timers.map(timer => timer.pause), [2000]);
  await h.timers[0].run();
  assert.match(h.html(), /Undoing… 120 of 345/);
  assert.match(undoButton(h.html()), /ui-button--progress[^>]*--ui-button-progress:34\.8%/, 'the button fills with its count');
  assert.match(h.html(), /Files are being written\./, 'it says why it stands still');
  assert.equal(h.timers.length, 2, 'the next read waits for this one');
  assert.deepEqual(h.queueRefreshes, []);
  await h.timers[1].run();
  assert.match(h.html(), /ui-status-badge--small">Undone</);
  assert.doesNotMatch(h.html(), /Files are being written/);
  assert.match(h.html(), /339 changes put back\. Not put back: Harbor Lights/);
  assert.equal(undoButton(h.html()), '');
  assert.equal(h.timers.length, 2, 'it is read no more');
  assert.deepEqual(h.queueRefreshes, ['queue']);
});

const newActivity = /New activity is available/;

test('an Undo is no news to refresh for: its own entries are listed, and only activity from elsewhere still says so', async () => {
  const h = setup({ assess: { 'tags:41': [200, { state: 'ready', questions: [] }] }, undo: [[200, { undone: true }]] });
  await h.select('e41');
  h.server.onUndo = () => { assert.match(undoButton(h.html()), /ui-button--progress[^>]*aria-busy="true"/, 'one write has no count: it spins'); h.server.revision = '1:9:0'; h.status('1:8:0'); assert.doesNotMatch(h.html(), newActivity, 'while it runs'); };
  h.server.onList = () => { h.status('1:9:0'); assert.match(h.html(), />Undone</); assert.doesNotMatch(h.html(), newActivity, 'while its entries are read'); };
  await h.click();
  assert.match(h.html(), />Undone</);
  assert.doesNotMatch(h.html(), newActivity, 'once they are listed');
  h.status('1:9:0');
  h.status('1:8:0');
  assert.doesNotMatch(h.html(), newActivity, 'a status read from before the list was read');
  h.status('1:10:0');
  assert.match(h.html(), newActivity, 'something else was recorded');
});

test('a whole write going back is no news either, however often it records', async () => {
  const h = setup({ assess: { 'run:77': [[200, { state: 'ready', questions: [] }], [200, { state: 'undoing', done: 120, total: 345 }],
    [200, { state: 'undone' }]] }, undo: [[200, { state: 'undoing', done: 0, total: 345 }]] });
  await h.select('e50');
  await h.click();
  h.status('1:20:0');
  assert.match(h.html(), /Undoing… 0 of 345/);
  assert.doesNotMatch(h.html(), newActivity);
  await h.timers[0].run();
  h.server.revision = '1:40:0';
  await h.timers[1].run();
  assert.match(h.html(), />Undone</);
  assert.doesNotMatch(h.html(), newActivity);
  h.status('1:41:0');
  assert.match(h.html(), newActivity);
});

test('entries of an Undo that could not be listed are still told, and so are they beside a console that lacks them', async () => {
  const h = setup({ assess: { 'tags:41': [200, { state: 'ready', questions: [] }] }, undo: [[200, { undone: true }]] });
  await h.select('e41');
  h.server.onList = () => { h.status('1:9:0'); throw new Error('offline'); };
  await h.click();
  assert.match(h.html(), />Undone</);
  assert.match(h.html(), newActivity);
  h.server.onList = null;
  const controller = h.context.getUtilityLogHistoryController();
  await h.context.selectUtilityLogHistoryEvent('recent');
  assert.doesNotMatch(h.html(), newActivity);
  h.server.revision = '1:12:0';
  h.status('1:12:0');
  await controller.refreshNavigation({ holdsNew: true });
  assert.match(h.html(), newActivity, 'the recent entries on screen were read before it');
});

test('a whole write that is going back is followed only while its entry is on screen, and read again when it is selected', async () => {
  const going = [200, { state: 'undoing', done: 12, total: 40 }];
  const h = setup({ assess: { 'run:77': [going, going] } });
  await h.select('e50');
  assert.match(h.html(), /Undoing… 12 of 40/);
  await h.select('e39');
  const before = h.undoCalls().length;
  await h.timers[0].run();
  assert.equal(h.undoCalls().length, before, 'another entry is on screen: no read');
  assert.equal(h.timers.length, 1);
  await h.select('e50');
  assert.match(h.html(), /Undoing… 12 of 40/);
  assert.equal(h.timers.length, 2);
});

test('bounded interaction: a read of a whole write going back is one request and one timer, and repaints only its Undo, however many entries are listed', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  await measureScalePair({
    id: 'js:runtime/utility-log-history-ui.js#followHistoryUndo',
    small: 1,
    large: 500,
    run: async (listed) => {
      const counter = createInteractionCounter();
      const going = done => [200, { state: 'undoing', done, total: listed }];
      const h = setup({ assess: { 'run:77': [going(0), going(1)] } });
      h.context.state.utility.logHistory = Array.from({ length: listed }, (_unused, index) => ({ ...tagWrite, id: `l${index}` }));
      await h.select('e50');
      assert.equal(h.timers.length, 1, 'one read is due while it goes back');
      h.context.renderUtilityLogHistory = () => counter.count('renderCommits');
      h.context.getUtilityModalElements = () => ({ overlay: { hidden: false }, detail: { querySelector: selector => {
        counter.count('domQueries');
        return selector === '[data-log-history-undo]'
          ? { set innerHTML(markup) {
            assert.match(markup, new RegExp(`Undoing… 1 of ${listed}`));
            counter.count('domMutations');
            counter.count('markupBytes', markup.length);
          } } : null;
      } } });
      const sent = h.calls.length;
      return counter.measure(async () => {
        await h.timers[0].run();
        counter.count('requests', h.calls.length - sent);
        counter.count('timers', h.timers.length - 1);
      });
    },
    budgets: { requests: 1, timers: 1, renderCommits: 0, domMutations: 1, domQueries: 1, markupBytes: 600 },
    growth: { metric: 'markupBytes', largeMinusSmallMax: 8 },
  });
});
