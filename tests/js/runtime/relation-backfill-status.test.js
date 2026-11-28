// Owner (11-28): the automatic artist-relations setup (the one-time compatibility backfill) shows its progress
// only on the Library status page, in that page's existing "Refresh artist relations" stage and progress lines.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const runtimeDir = path.join(__dirname, '../../../music_app/static/js/runtime');

function loadStatusPage() {
  const context = vm.createContext({
    appBootstrap: { getInitialView: () => ({}) },
    window: { location: { href: 'http://localhost/', origin: 'http://localhost' } },
  });
  for (const name of ['loader-status-helpers.js', 'core-state-and-helpers.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtimeDir, name), 'utf8'), context);
  }
  return context;
}

const running = { relation_projection: { backfill: {
  state: 'running', phase: 'Building legacy relations', step: 3, steps: 6, elapsed_ms: 3570,
} } };

test('the status page lists the running relations setup with its phase and percent', () => {
  const context = loadStatusPage();
  const lines = context.buildLoaderStatusLines(running, { scanPageVisible: true });
  const line = lines.find(item => item.title === 'Preparing artist relationships');
  assert.ok(line, JSON.stringify(lines));
  assert.equal(line.detail, 'Building legacy relations · 33% (step 3 of 6)');
});

test('the relations stage of the status page is current while the setup runs', () => {
  const context = loadStatusPage();
  const states = context.resolveLibraryScanPhaseStates(running);
  assert.equal(states.relations, 'current');
  assert.equal(context.relationBackfillStageDetail(running), 'Building legacy relations · 33%');
});

test('nothing about the setup shows anywhere but the status page, or once it is not running', () => {
  const context = loadStatusPage();
  const gallery = context.buildLoaderStatusLines(running, { scanPageVisible: false });
  assert.equal(gallery.some(item => item.title === 'Preparing artist relationships'), false);
  for (const state of ['completed', 'parked', 'cancelled']) {
    const settled = { relation_projection: { backfill: { ...running.relation_projection.backfill, state } } };
    assert.equal(context.buildLoaderStatusLines(settled, { scanPageVisible: true })
      .some(item => item.title === 'Preparing artist relationships'), false);
    assert.notEqual(context.resolveLibraryScanPhaseStates(settled).relations, 'current');
  }
  assert.equal(context.resolveLibraryScanPhaseStates({}).relations, 'future');
});
