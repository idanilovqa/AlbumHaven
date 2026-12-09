'use strict';

// Compatible performance targets that share one Playwright invocation, and so one managed app start
// (P9-PERFTEST-006, P9-PERFTEST-007). Every member is warm or has no fresh-app requirement and writes no
// product state the next member reads (P9-CI-011 preparation audit). Playwright runs test files in name
// order, so each list is that execution order; the shard keeps the members consecutive in it.
// The playback pair (P9-PERFTEST-010) is not here: name order would run gapless-playback before
// playback-start, whose first plays must stay cold.

const fs = require('node:fs');
const path = require('node:path');

const SHARED_APP_BATCHES = Object.freeze({
  'large-library-browse': Object.freeze([
    'all-artists',
    'app-open-all-artists',
    'root-album-browse',
    'paired-search-calibration',
    'utility-rules',
  ]),
  // artist-tree-scroll-navigation stays last: it leaves the mobile layout preference changed.
  'production-library-browse': Object.freeze([
    'search-all-artists',
    'artist-family',
    'artist-tree-scroll-navigation',
  ]),
});

function targetName(target) {
  return target.aliasNames[0];
}

function sharedAppBatchOf(name) {
  return Object.keys(SHARED_APP_BATCHES).find((batch) => SHARED_APP_BATCHES[batch].includes(name)) || null;
}

// The names must be members of one batch, in its order (a focused run may select a subset).
function assertSharedAppBatchOrder(names) {
  const batch = sharedAppBatchOf(names[0]);
  const members = batch ? SHARED_APP_BATCHES[batch] : [];
  const ordered = members.filter((name) => names.includes(name));
  if (names.length < 2 || !batch || ordered.length !== names.length || ordered.some((name, i) => name !== names[i])) {
    throw new Error(
      `Targets ${names.join(', ')} do not form a shared-app batch in its order. `
      + `Batches: ${Object.entries(SHARED_APP_BATCHES).map(([key, list]) => `${key}=${list.join(',')}`).join('; ')}.`,
    );
  }
  return batch;
}

function assertSharedAppBatch(targets) {
  const batch = assertSharedAppBatchOrder(targets.map(targetName));
  const [first] = targets;
  const identity = (target) => JSON.stringify([
    target.kind, target.fixtureProfile, target.fixtureMode,
    Object.entries(target.env || {}).sort(([left], [right]) => left.localeCompare(right)),
  ]);
  for (const target of targets) {
    if (target.kind !== 'synthetic' || target.fixtureState || identity(target) !== identity(first)) {
      throw new Error(`${targetName(target)} cannot share an app with ${targetName(first)}.`);
    }
  }
  return batch;
}

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

// One grep that selects exactly each member's own cases: its grep, or its single case id.
function sharedAppBatchGrep(targets) {
  return targets.map((target) => {
    const grep = String(target.grep || '').trim() || escapeRegExp(String(target.casePattern || '').trim());
    if (!grep) throw new Error(`${targetName(target)} needs a grep or case id to join a shared-app batch.`);
    return `(?:${grep})`;
  }).join('|');
}

function sharedAppBatchSpecPaths(targets) {
  return [...new Set(targets.map((target) => target.specPath))];
}

function reportTestTitle(suiteTitles, spec) {
  return [...suiteTitles, spec.title].filter(Boolean).join(' > ');
}

// The batch's Playwright JSON report narrowed to one member's tests, with its counts recomputed, so the
// member's report.json carries only its own results and timing attachments.
function filterJsonReportForTarget(report, matchesTitle) {
  const stats = { expected: 0, unexpected: 0, skipped: 0, flaky: 0 };
  const filterSuite = (suite, suiteTitles) => {
    const titles = suite.title && !/\.spec\.[cm]?js$/u.test(suite.title) ? [...suiteTitles, suite.title] : suiteTitles;
    const specs = (suite.specs || []).filter((spec) => matchesTitle(reportTestTitle(titles, spec)));
    for (const spec of specs) {
      for (const test of spec.tests || []) {
        if (Object.hasOwn(stats, test.status)) stats[test.status] += 1;
      }
    }
    const suites = (suite.suites || []).map((child) => filterSuite(child, titles)).filter(Boolean);
    return specs.length || suites.length ? { ...suite, specs, suites } : null;
  };
  const suites = (report?.suites || []).map((suite) => filterSuite(suite, [])).filter(Boolean);
  return { ...report, suites, stats: { ...(report?.stats || {}), ...stats } };
}

// Moves each member's retained history (history/<reportId>) from the batch root into its own target root.
function relocateTargetHistory(batchHistoryRoot, targetRoot, reportId) {
  if (!reportId) return;
  const source = path.join(batchHistoryRoot, reportId);
  if (!fs.existsSync(source)) return;
  const destination = path.join(targetRoot, 'history', reportId);
  fs.mkdirSync(path.dirname(destination), { recursive: true });
  fs.renameSync(source, destination);
}

// A shard's run units, in its order: consecutive members of one batch, in the batch's order, share a unit;
// every other target is its own unit.
function planSharedAppUnits(names) {
  const units = [];
  for (const name of names) {
    const unit = units.at(-1);
    const batch = sharedAppBatchOf(name);
    const members = batch ? SHARED_APP_BATCHES[batch] : [];
    const joins = unit && sharedAppBatchOf(unit[0]) === batch
      && members.indexOf(name) > members.indexOf(unit.at(-1));
    if (joins) unit.push(name);
    else units.push([name]);
  }
  return units;
}

module.exports = {
  SHARED_APP_BATCHES,
  assertSharedAppBatch,
  planSharedAppUnits,
  filterJsonReportForTarget,
  relocateTargetHistory,
  sharedAppBatchGrep,
  sharedAppBatchOf,
  sharedAppBatchSpecPaths,
};

// run-performance-shard.ps1 plans its units with `--plan=<comma-separated targets>`: one unit per line.
if (require.main === module) {
  const plan = process.argv.slice(2).find((argument) => argument.startsWith('--plan='));
  if (!plan) {
    console.error('Usage: node scripts/performance-shared-app-batch.cjs --plan=<comma-separated targets>');
    process.exit(1);
  }
  try {
    const names = plan.slice('--plan='.length).split(',').map((name) => name.trim()).filter(Boolean);
    for (const unit of planSharedAppUnits(names)) console.log(unit.join(','));
  } catch (error) {
    console.error(error.message);
    process.exit(1);
  }
}
