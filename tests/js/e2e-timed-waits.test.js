'use strict';
// A wait that looks in steps ends a clock up to a step late, so the time read is partly the test's own. Every file the
// measured specs can reach takes its waits from the two clock helpers, which look once per frame while a clock runs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const root = path.resolve(__dirname, '../..');
const MEASURED = ['syntheticLargeLibrary', 'utilityProblematicFiles', 'scanPerformance', 'performance'];
const OWNERS = new Set(['tests/e2e/helpers/clockExpect.js', 'tests/e2e/helpers/clockScope.js']);

// A sleeping loop outside a clock, by file: how many, and what they wait for.
const PLAIN_SLEEPS = {
  'tests/e2e/helpers/gaplessPlaybackHelpers.js': [1, 'the audio renderer reports its own times'],
  'tests/e2e/helpers/looseTracksPreparation.js': [1, 'samples the status'],
  'tests/e2e/helpers/managedAppLifecycle.js': [1, 'starts and stops the app'],
  'tests/e2e/helpers/ownedChromeLaunch.cjs': [1, 'ends the browser'],
  'tests/e2e/helpers/programTimes.js': [1, 'gives up on a reader that does not answer, before and after the case'],
  'tests/e2e/helpers/realAppBenchmarkHelpers.js': [1, 'the warm-up before a measure'],
  'tests/e2e/helpers/scanPerformanceHelpers.js': [1, 'reads a half-written last sample again'],
  'tests/e2e/helpers/startupRelationProjectionReadiness.js': [1, 'the server is prepared before a measure'],
  'tests/e2e/poms/scanPage.js': [1, 'keeps a page recorder running after the action'],
  'tests/e2e/support/performanceFixtures.js': [1, 'the fixture is in the library before a measure'],
  'tests/e2e/syntheticLargeLibrary/coldStartFirstPage.spec.js': [1, 'samples the status'],
  'tests/e2e/syntheticLargeLibrary/galleryNativeResponseOverlap.spec.js': [1, 'places a gesture; nothing is timed'],
  'tests/e2e/syntheticLargeLibrary/gallerySourceSwitch.spec.js': [1, 'a diagnostic beside the measure'],
};

// A time read by hand that no clock covers, by file and variable.
const PLAIN_TIMES = {
  'artistFamilyResponsiveness.spec.js': { searchSubmittedAt: 'not covered yet: its search waits still look every 25 ms' },
  'artistTreeScrollNavigation.spec.js': { continuationStartedAt: 'starts at a request; its clock starts at the page wait' },
  'coldStartFirstPage.spec.js': { startedAt: 'the second one only stamps status samples' },
  'editTagsApiConsecutivePerformance.spec.js': { startedAt: 'the first one times one request' },
  'editTagsPostEditPerformance.spec.js': { startedAt: 'the first one times one request' },
  'longSessionGalleryMemory.spec.js': {
    startedAt: 'an unmeasured load', firstVisibleDecodedStartedAt: 'the page asks its own frames; the browser\'s paint time is judged',
  },
  'notificationHistoryPerformance.spec.js': { notificationCoverLookupStartedAt: 'read inside a measured action' },
  'searchShownGalleryClock.js': { readAt: 'runs in the page, once per frame: what the page\'s own clock spends on reading' },
};

const lineOf = (source, index) => source.slice(0, index).split('\n').length;

function steppedWaits(file, source) {
  if (OWNERS.has(file)) return [];
  const found = [];
  const find = (pattern, words) => {
    for (const match of source.matchAll(pattern)) found.push(`${file}:${lineOf(source, match.index)} ${words}`);
  };
  if (file !== 'tests/e2e/support/baseFixtures.js') {
    find(/import\s*\{[^}]*\bexpect\b[^}]*\}\s*from '@playwright\/test'/gu, 'takes expect from Playwright, not from clockExpect.js');
  }
  find(/\.waitFor\(/gu, 'calls waitFor, not waitForState of clockScope.js');
  const sleeps = [...source.matchAll(/setTimeout\((?:resolve|r|done)\b/gu)];
  const [allowed] = PLAIN_SLEEPS[file] || [0];
  if (sleeps.length !== allowed) found.push(`${file} sleeps in ${sleeps.length} places, ${allowed} listed; a timed loop takes startLooks of clockScope.js`);
  return found;
}

function uncoveredTimes(name, source) {
  const marks = [...source.matchAll(/\bstartClock\(\)|await stopClock\(\)/gu)];
  return [...source.matchAll(/(\w+) = (?:performance|Date)\.now\(\)/gu)].filter((match) => {
    if (!new RegExp(`- ${match[1]}\\b`, 'u').test(source.slice(match.index))) return false;
    if (PLAIN_TIMES[name]?.[match[1]]) return false;
    return marks.filter((mark) => mark.index < match.index).at(-1)?.[0] !== 'startClock()';
  }).map((match) => `${name}:${lineOf(source, match.index)} times from ${match[1]} without startClock()`);
}

// A clock started while the one before it still runs has lost its stop.
function unstoppedClocks(name, source) {
  const marks = [...source.matchAll(/\bstartClock\(\)|await stopClock\(\)/gu)];
  const alone = marks.find((mark, index) => mark[0] !== (index % 2 ? 'await stopClock()' : 'startClock()'))
    ?? (marks.length % 2 ? marks.at(-1) : null);
  return alone ? [`${name}:${lineOf(source, alone.index)} ${alone[0]} has no partner`] : [];
}

function measuredSpecs() {
  return MEASURED.flatMap((folder) => fs.readdirSync(path.join(root, 'tests/e2e', folder))
    .filter((file) => file.endsWith('.js')).map((file) => path.join(root, 'tests/e2e', folder, file)));
}

function reachable(files) {
  const seen = new Set();
  const visit = (file) => {
    if (seen.has(file) || !fs.existsSync(file)) return;
    seen.add(file);
    for (const match of fs.readFileSync(file, 'utf8').matchAll(/from\s+'(\.[^']+)'|import\('(\.[^']+)'\)/gu)) {
      visit(path.resolve(path.dirname(file), match[1] || match[2]));
    }
  };
  files.forEach(visit);
  return [...seen].map((file) => path.relative(root, file).replaceAll('\\', '/')).filter((file) => file.startsWith('tests/e2e/'));
}

test('no file a measured spec reaches waits in steps, and every hand-read time runs in a clock', () => {
  const specs = measuredSpecs();
  const files = reachable(specs);
  assert.ok(specs.length > 30 && files.length > 100, `${specs.length} specs, ${files.length} files`);
  assert.deepEqual(files.flatMap((file) => steppedWaits(file, fs.readFileSync(path.join(root, file), 'utf8'))), []);
  assert.deepEqual(specs.flatMap((file) => uncoveredTimes(path.basename(file), fs.readFileSync(file, 'utf8'))), []);
  assert.deepEqual(specs.flatMap((file) => unstoppedClocks(path.basename(file), fs.readFileSync(file, 'utf8'))), []);
  assert.deepEqual(Object.keys(PLAIN_SLEEPS).filter((file) => !files.includes(file)), [], 'a listed file is no longer reached');
});

test('each stepped wait and each uncovered time is found', () => {
  const file = 'tests/e2e/actions/exampleActions.js';
  const count = (source) => steppedWaits(file, source).length;
  assert.equal(count("import { expect } from '@playwright/test';\n"), 1);
  assert.equal(count("import { expect } from '../helpers/clockExpect.js';\nawait waitForState(row);\n"), 0);
  assert.equal(count("await row\n  .waitFor({ state: 'visible' });\n"), 1);
  assert.equal(count('await new Promise((resolve) => setTimeout(resolve, 25));\n'), 1);
  const times = (source) => uncoveredTimes('example.spec.js', source).length;
  const read = 'const readyMs = performance.now() - from;\n';
  assert.equal(times(`const from = performance.now();\n${read}`), 1);
  assert.equal(times(`startClock();\nconst from = performance.now();\n${read}await stopClock();\n`), 0);
  assert.equal(times(`startClock();\nawait stopClock();\nconst from = Date.now();\n${read}`), 1);
  assert.equal(times('const from = performance.now();\n'), 0);
  const clocks = (source) => unstoppedClocks('example.spec.js', source).length;
  const [start, stop] = ['startClock();\n', 'await stopClock();\n'];
  assert.deepEqual([start + stop + start + stop, start + start + stop + stop, start, stop + start].map((source) => clocks(source) > 0), [false, true, true, true]);
});
