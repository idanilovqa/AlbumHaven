const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const sourcePath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'preview-move-attention.js');

function load() {
  const slot = { innerHTML: '', hidden: true };
  const calls = { toasts: [], drawerRenders: 0 };
  const context = vm.createContext({
    document: { getElementById: (id) => (id === 'preview-move-attention' ? slot : null) },
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'),
    showToast: (message, variant, duration) => calls.toasts.push([message, variant, duration]),
    renderCoverLookupDrawer: () => { calls.drawerRenders += 1; },
    setTimeout: () => 0,
  });
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  return { context, slot, calls };
}

const failedMove = (overrides = {}) => ({
  operation_id: 'op-1', operation_state: 'completed_with_failures', requested_mode: 'custom',
  requested_root: 'C:\Previews', completed_count: 14162, failed_count: 148, failure_reason: 'the file was not found', ...overrides,
});

// Owner (11-10): "that needs to also come as notification in notification panel. Say whatever is called the
// action failed. Your attention is needed. Clicking in the notification will lead the user to that server setting
// page." And "when it finished and hang show the alert to user (pop up alert) so user pays attention."
test('a move with failed files shows a notification that opens Server settings and one pop-up', () => {
  const { context, slot, calls } = load();

  context.applyPreviewMoveAttention(failedMove());

  assert.equal(slot.hidden, false);
  assert.match(slot.innerHTML, /<a class="cover-lookup-task-open" href="\/admin\/server" data-preview-move-attention/);
  assert.match(slot.innerHTML, /cover-lookup-task-card is-failed/);
  assert.match(slot.innerHTML, /cover-lookup-task-title">Move album previews failed</);
  // Owner (2026-12-05): "Move albums preview failed. Your attention needed" - "what is it?". It says why and what to do.
  assert.match(slot.innerHTML, /cover-lookup-task-byline">148 files failed: the file was not found</);
  assert.match(slot.innerHTML, /is-failed">Retry in Server settings</);
  assert.match(slot.innerHTML, /aria-label="Move album previews failed\. 148 files could not be moved to the new previews folder \(the file was not found\)\. The switch to the new folder happens after they are retried\. Open Settings › Server and choose Retry failed files\."/);
  assert.equal(context.getPreviewMoveAttentionCount(), 1, 'it counts in the panel badge');
  assert.deepEqual(calls.toasts, [[
    'Move album previews failed. 148 files could not be moved to the new previews folder (the file was not found). '
      + 'The switch to the new folder happens after they are retried. Open Settings › Server and choose Retry failed files.',
    'error', 8000,
  ]]);

  context.applyPreviewMoveAttention(failedMove());
  assert.equal(calls.toasts.length, 1, 'one pop-up per problem, not per poll');
});

test('a canceled move needs attention and a finished one clears the notice', () => {
  const { context, slot } = load();
  const canceled = context.getPreviewMoveAttention(failedMove({ operation_state: 'canceled', failed_count: 0 }));
  assert.equal(canceled.detail, 'The move was canceled');
  assert.equal(canceled.action, 'Open Settings › Server and choose Resume move.');
  assert.equal(context.getPreviewMoveAttention(failedMove({ operation_id: 'op-3', failed_count: 1, failure_reason: null })).detail,
    '1 file failed: an unexpected error');

  context.applyPreviewMoveAttention(failedMove());
  context.applyPreviewMoveAttention({ operation_id: 'op-1', operation_state: 'completed', requested_mode: null, failed_count: 0 });
  assert.equal(slot.hidden, true);
  assert.equal(slot.innerHTML, '');
  assert.equal(context.getPreviewMoveAttentionCount(), 0);
});

test('a running move that makes no progress for five minutes has stalled', () => {
  const { context, calls } = load();
  const running = { operation_id: 'op-2', operation_state: 'running', requested_mode: 'custom', completed_count: 50, failed_count: 0 };
  const start = 1_000_000;

  assert.equal(context.applyPreviewMoveAttention(running, start), null);
  assert.equal(context.applyPreviewMoveAttention(running, start + 4 * 60 * 1000), null, 'four minutes is not a stall');
  assert.equal(context.applyPreviewMoveAttention({ ...running, completed_count: 60 }, start + 5 * 60 * 1000), null, 'progress resets the clock');
  assert.equal(context.applyPreviewMoveAttention({ ...running, completed_count: 60 }, start + 10 * 60 * 1000).detail, 'No progress for 5 minutes');
  assert.equal(calls.toasts.length, 1);
});

// A recorded failure on a server whose relocation is switched off is nothing the library owner can act on (Retry would
// not run), so it raises no notice and no pop-up; it still shows on Settings › Server for diagnostics.
test('a failed, canceled or stalled move raises nothing while relocation is disabled', () => {
  const { context, slot, calls } = load();
  const disabled = { relocation_enabled: false };

  assert.equal(context.applyPreviewMoveAttention(failedMove(disabled)), null);
  assert.equal(context.applyPreviewMoveAttention(failedMove({ ...disabled, operation_state: 'canceled', failed_count: 0 })), null);
  const running = { ...disabled, operation_id: 'op-2', operation_state: 'running', requested_mode: 'custom', completed_count: 5 };
  assert.equal(context.applyPreviewMoveAttention(running, 0), null);
  assert.equal(context.applyPreviewMoveAttention(running, 60 * 60 * 1000), null, 'a move nothing runs is not a stall');
  assert.equal(slot.hidden, true);
  assert.equal(slot.innerHTML, '');
  assert.equal(context.getPreviewMoveAttentionCount(), 0);
  assert.deepEqual(calls.toasts, []);

  // Relocation switched back on: the same failure needs the library owner again.
  assert.equal(context.applyPreviewMoveAttention(failedMove({ relocation_enabled: true })).detail,
    '148 files failed: the file was not found');
  assert.equal(calls.toasts.length, 1);
});

test('bounded interaction: a preview move poll sends one request, renders the notifications once and arms one timer', async () => {
  const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');
  await measureInteractionContract('js:runtime/preview-move-attention.js#refreshPreviewMoveAttention', {
    // However many polls ran before: each poll is one request, one drawer render and one next timer.
    setup: async (earlierPolls) => {
      const capture = createRequestCapture(() => jsonResponse(failedMove({ failed_count: 3 })));
      const timers = [];
      const slot = { innerHTML: '', hidden: true };
      let renders = 0;
      const context = vm.createContext({
        document: { getElementById: (id) => (id === 'preview-move-attention' ? slot : null) },
        escapeHtml: (value) => String(value ?? ''),
        showToast: () => {},
        renderCoverLookupDrawer: () => { renders += 1; },
        fetch: capture.fetch,
        setTimeout: (callback) => timers.push(callback),
      });
      vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
      for (let poll = 0; poll < earlierPolls; poll += 1) await context.refreshPreviewMoveAttention();
      return { context, capture, timers, renders: () => renders };
    },
    act: async ({ context, capture, timers, renders }) => {
      const sent = capture.requests.length;
      const armed = timers.length;
      const rendered = renders();
      await context.refreshPreviewMoveAttention();
      return {
        requests: capture.requests.slice(sent),
        metrics: { timers: timers.length - armed, renderCommits: renders() - rendered },
      };
    },
  });
});
