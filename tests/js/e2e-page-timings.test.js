const test = require('node:test');
const assert = require('node:assert/strict');

// FTC-SETTINGS-NAV-002 (PR Gates run 51662938559): the Admin page took 2020 ms to open with a silent server, and
// nothing kept said which request or task took the time.
const ORIGIN = 'http://localhost:5000';
const CLOCK_ZERO = Date.UTC(2026, 11, 24, 21, 0, 20);
const slowOpen = () => ({
  timeOrigin: CLOCK_ZERO,
  now: 5700,
  resources: [
    { name: `${ORIGIN}/static/css/app.css?v=s3cret-value`, initiatorType: 'link', startTime: 120.4, duration: 31.6, requestStart: 125, responseStart: 150 },
    { name: `${ORIGIN}/admin/members?token=s3cret-value&q=Private`, initiatorType: 'fetch', startTime: 3682, duration: 1958, requestStart: 3700, responseStart: 5600 },
    { name: 'https://provider.example/cover.jpg', initiatorType: 'img', startTime: 4000, duration: 80, requestStart: 0, responseStart: 0 },
    { name: 'blob:http://localhost:5000/1f0c', initiatorType: 'img', startTime: 4100, duration: 2, requestStart: 0, responseStart: 0 },
  ],
  longTasks: [{ startTime: 3700, duration: 1900 }],
});
function standIn(timings) {
  const attached = new Map();
  const page = { reads: 0, evaluate: async () => { page.reads += 1; if (timings instanceof Error) throw timings; return timings; } };
  const testInfo = { attach: async (name, { body, contentType }) => { attached.set(name, { body: String(body), contentType }); } };
  return { page, testInfo, attached };
}
const helper = () => import('../e2e/helpers/pageTimings.js');

test('page timings name each request and long task by wall clock, without query values', async () => {
  const { attachPageTimings } = await helper();
  const { page, testInfo, attached } = standIn(slowOpen());
  await attachPageTimings(testInfo, page, 'admin-open');
  assert.equal(page.reads, 1);
  assert.deepEqual([...attached.keys()], ['admin-open-page-timings.txt']);
  assert.equal(attached.get('admin-open-page-timings.txt').contentType, 'text/plain');
  assert.equal(attached.get('admin-open-page-timings.txt').body, [
    'Read at 2026-12-24T21:00:25.700Z. Each line: start, duration, what.',
    'Requests: 4',
    '2026-12-24T21:00:20.120Z 32 ms (answer began after 25 ms) link http://localhost:5000/static/css/app.css?v',
    '2026-12-24T21:00:23.682Z 1958 ms (answer began after 1900 ms) fetch http://localhost:5000/admin/members?token&q',
    '2026-12-24T21:00:24.000Z 80 ms (answer time not exposed) img https://provider.example/cover.jpg',
    '2026-12-24T21:00:24.100Z 2 ms (answer time not exposed) img blob:',
    'Long tasks: 1',
    '2026-12-24T21:00:23.700Z 1900 ms long task',
  ].join('\n'));
});

test('page timings say when the record may be full and when the browser reports no long tasks', async () => {
  const { attachPageTimings } = await helper();
  const full = slowOpen();
  full.longTasks = null;
  full.resources = Array.from({ length: 250 }, (_, index) => ({
    name: `${ORIGIN}/cover/${index}`, initiatorType: 'img', startTime: index, duration: 1, requestStart: index, responseStart: index,
  }));
  const { page, testInfo, attached } = standIn(full);
  await attachPageTimings(testInfo, page, 'admin-open');
  const text = attached.get('admin-open-page-timings.txt').body;
  assert.match(text, /^Requests: 250 \(the page records 250 unless told otherwise: later requests may be missing\)$/m);
  assert.match(text, /^Long tasks: not reported by this browser$/m);
});

test('a page that cannot be read says why and never hides the failure being reported', async () => {
  const { attachPageTimings } = await helper();
  const { page, testInfo, attached } = standIn(new Error('page crashed'));
  await attachPageTimings(testInfo, page, 'admin-open');
  assert.deepEqual([...attached], [['admin-open-page-timings-error.txt', { body: 'Failed to read page timings: page crashed', contentType: 'text/plain' }]]);
});

// Run 53194559757: one task of 1,502 ms held the page, and nothing kept said what it did.
test('page timings name the app\'s own script and the drawing inside a long frame, and no address', async () => {
  const { attachPageTimings } = await helper();
  const slow = slowOpen();
  slow.origin = ORIGIN;
  const script = {
    startTime: 3710, duration: 900, invokerType: 'resolve-promise', sourceURL: `${ORIGIN}/static/js/settings-navigation.js?v=s3cret-value`,
    sourceFunctionName: 'navigate', sourceCharPosition: 4210, forcedStyleAndLayoutDuration: 300,
  };
  slow.longFrames = [
    {
      startTime: 3700, duration: 1900, renderStart: 4700, styleAndLayoutStart: 4750,
      scripts: [
        script,
        { ...script, sourceFunctionName: '', sourceCharPosition: -1 },
        { ...script, sourceFunctionName: '"Private" https://x.test/?q=1' },
        { ...script, sourceURL: `${ORIGIN}/?q=Private` },
        { ...script, sourceURL: 'https://provider.example/widget.js?key=s3cret-value' },
        { ...script, sourceURL: '' },
      ],
    },
    { startTime: 5600, duration: 60, renderStart: 0, styleAndLayoutStart: 0, scripts: [] },
  ];
  const { page, testInfo, attached } = standIn(slow);
  const asked = [];
  const { evaluate } = page;
  page.evaluate = (read, argument) => { asked.push(argument); return evaluate(); };
  await attachPageTimings(testInfo, page, 'admin-open');
  assert.deepEqual(asked, [{ longFrames: true }]);
  const lines = attached.get('admin-open-page-timings.txt').body.split('\n');
  const at = '  2026-12-24T21:00:23.710Z 900 ms resolve-promise:';
  const forced = 'forced style and layout 300 ms';
  assert.deepEqual(lines.slice(lines.indexOf('Long frames: 2')), [
    'Long frames: 2',
    '2026-12-24T21:00:23.700Z 1900 ms long frame (drawing began after 1000 ms, its style and layout after 1050 ms)',
    `${at} navigate in settings-navigation.js at character 4210, ${forced}`,
    `${at} unnamed function in settings-navigation.js, ${forced}`,
    `${at} unnamed function in settings-navigation.js at character 4210, ${forced}`,
    `${at} a script outside the app's files, ${forced}`,
    `${at} a script outside the app's files, ${forced}`,
    `${at} a script without a file, ${forced}`,
    '2026-12-24T21:00:25.600Z 60 ms long frame (nothing drawn)',
  ]);
  assert.doesNotMatch(lines.join('\n'), /s3cret|Private/u);
});

test('page timings say when the browser reports no long frames', async () => {
  const { attachPageTimings } = await helper();
  const { page, testInfo, attached } = standIn({ ...slowOpen(), longFrames: null });
  await attachPageTimings(testInfo, page, 'admin-open');
  assert.match(attached.get('admin-open-page-timings.txt').body, /^Long frames: not reported by this browser$/m);
});

// The measuring points stay where they were: the page is read only after the budget or the title already failed.
test('FTC-SETTINGS-NAV-002 reads page timings only when its Admin open fails, after the measured interval', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const source = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'specs', 'phoneOwnerRegressions.functional.spec.js'), 'utf8');
  const step = source.slice(source.indexOf("'ADMIN-SLOW: the Admin page opens within budget'"), source.indexOf("'ADMIN-MENU-FIRST-TAP:"));
  const order = [
    'const recorder = await startFrameStateRecorder(page, settings.settingsProbes);',
    'await mobileLayout.adminLink.tap();',
    "await expect(settings.pageTitle).toHaveText('Users & access');",
    'const frames = await recorder.finish();',
    "expectTimingBudget(expect, shown.at, ADMIN_OPEN, 'FTC-SETTINGS-NAV-002 Admin page open');",
    '} catch (error) {',
    "await attachPageTimings(testInfo, page, 'ftc-settings-nav-002-admin-open');",
    'throw error;',
  ].map(line => step.indexOf(line));
  assert.ok(order.every(at => at >= 0), `every line is in the step: ${order}`);
  assert.deepEqual(order, [...order].sort((a, b) => a - b));
  assert.equal(step.split('attachPageTimings').length, 2, 'read in one place only');
});
