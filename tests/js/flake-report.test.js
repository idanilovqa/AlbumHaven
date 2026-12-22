const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');
const zlib = require('node:zlib');

const repoRoot = path.resolve(__dirname, '..', '..');
const scriptPath = path.join(repoRoot, 'scripts', 'ci', 'flake-report.cjs');
const {
  buildHistory,
  buildReport,
  collectRunResults,
  readZipEntries,
  toMarkdown,
} = require(scriptPath);

// Writes a zip with deflated entries (CRC is not checked by the reader).
function zip(entries) {
  const locals = [];
  const directory = [];
  let offset = 0;
  for (const [name, text] of Object.entries(entries)) {
    const nameBuffer = Buffer.from(name);
    const data = zlib.deflateRawSync(Buffer.from(text));
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(8, 8);
    local.writeUInt32LE(data.length, 18);
    local.writeUInt32LE(Buffer.byteLength(text), 22);
    local.writeUInt16LE(nameBuffer.length, 26);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50, 0);
    central.writeUInt16LE(8, 10);
    central.writeUInt32LE(data.length, 20);
    central.writeUInt32LE(Buffer.byteLength(text), 24);
    central.writeUInt16LE(nameBuffer.length, 28);
    central.writeUInt32LE(offset, 42);
    locals.push(local, nameBuffer, data);
    directory.push(central, nameBuffer);
    offset += local.length + nameBuffer.length + data.length;
  }
  const directoryBuffer = Buffer.concat(directory);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(Object.keys(entries).length, 8);
  end.writeUInt16LE(Object.keys(entries).length, 10);
  end.writeUInt32LE(directoryBuffer.length, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, directoryBuffer, end]);
}

function blob(tests) {
  const events = [
    { method: 'onBlobReportMetadata', params: { version: 2 } },
    {
      method: 'onProject',
      params: {
        project: {
          suites: [{
            title: 'albumTagRename.spec.js',
            entries: [{
              title: 'Rename',
              entries: tests.map(({ id, title }) => ({ testId: id, title })),
            }],
          }],
        },
      },
    },
    ...tests.map(({ id, status, message, retry = 0 }) => ({
      method: 'onTestEnd',
      params: {
        test: { testId: id, expectedStatus: 'passed' },
        result: {
          status,
          retry,
          errors: message
            ? [{ message: `Error: \u001b[2mexpect(\u001b[22mlocator).toBeHidden() failed\n\nLocator:  ${message}\n` }]
            : [],
        },
      },
    })),
  ];
  return zip({ 'report.jsonl': events.map((event) => JSON.stringify(event)).join('\n') });
}

function junit(cases) {
  const body = cases.map(({ name, failure, skipped }) => {
    const inner = failure
      ? `<failure message="${failure}">trace</failure>`
      : skipped ? '<skipped message="skip"/>' : '';
    return `<testcase classname="tests.py.test_save" name="${name}" time="0.1">${inner}</testcase>`;
  }).join('');
  return `<?xml version="1.0"?><testsuites><testsuite name="pytest">${body}</testsuite></testsuites>`;
}

function write(root, relativePath, content) {
  const filePath = path.join(root, relativePath);
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, content);
}

function writePerformance(root, artifact, target, outcome, transcript) {
  write(root, `${artifact}/policy-result.json`, JSON.stringify({
    target,
    finalStatus: outcome,
    attemptRecords: [{
      outcome,
      failureCategory: outcome === 'passed' ? null : 'test-failure',
      metricsPath: 'history/runs/1/metrics.json',
    }],
  }));
  write(root, `${artifact}/history/runs/1/metrics.json`, JSON.stringify({
    status: outcome,
    caseId: 'FTC-PERF-001',
    title: 'typo artist reconciles',
    stepTranscript: transcript,
  }));
}

const RENAME = 'playwright: albumTagRename.spec.js › Rename › renames the album';
const TYPO = 'performance: synthetic-production-library';
const TYPO_TEST = 'playwright: editTagsPostEditPerformance.spec.js › FTC-TAGS-026P recovery › typo artist reconciles';

function fixtureRun() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'flake-report-'));
  write(root, 'functional-blob-metadata-mutations-1/wave-01.zip', blob([
    { id: 'a', title: 'renames the album', status: 'failed', message: "locator('#repair-alert')" },
    { id: 'b', title: 'keeps the destination', status: 'passed' },
  ]));
  // Rerun attempt 2: the same test passes unchanged.
  write(root, 'functional-blob-metadata-mutations-2/wave-01.zip', blob([
    { id: 'a', title: 'renames the album', status: 'passed' },
  ]));
  write(root, 'foundation-versions-python-windows-1-1/pytest-results.xml', junit([
    { name: 'test_saves', failure: 'AssertionError: 1 != 2 &amp; more' },
    { name: 'test_passes' },
    { name: 'test_skipped', skipped: true },
  ]));
  writePerformance(root, 'performance-result-synthetic-production-library-1', 'synthetic-production-library', 'failed', [
    '[TEST] typo artist reconciles',
    '  [PASS] Open the artist (120 ms)',
    '  [FAIL] Correct the final typo artist and reconcile to its destination (15012 ms)',
  ]);
  write(root, 'performance-result-synthetic-production-library-1/attempt-1/typo/error-context.md', [
    '# Test info', '',
    '- Name: editTagsPostEditPerformance.spec.js >> FTC-TAGS-026P recovery >> typo artist reconciles',
    '- Location: tests/e2e/editTagsPostEditPerformance.spec.js:169:3', '',
    '# Error details', '', '```', 'TimeoutError: page.waitForResponse: Timeout 15000ms exceeded.', '```', '',
  ].join('\n'));
  write(root, 'performance-result-synthetic-production-library-1/attempt-1/typo/trace.zip', 'not read');
  write(root, 'foundation-versions-python-windows-1-1/pytest-collection.txt', 'not a report');
  return root;
}

test('reads zip entries the way Playwright blob reports store them', () => {
  const entries = readZipEntries(zip({ 'report.jsonl': 'line one\nline two', 'other.txt': 'x' }));
  assert.equal(entries.get('report.jsonl').toString('utf8'), 'line one\nline two');
  assert.equal(entries.get('other.txt').toString('utf8'), 'x');
});

test('collects exact identities and outcomes from blob, JUnit and performance reports', () => {
  const { results, unreadable } = collectRunResults(fixtureRun());
  assert.deepEqual(unreadable, []);
  const failed = results.filter((result) => result.status === 'failed');
  assert.deepEqual(failed.map((result) => [result.identity, result.attempt]).sort(), [
    [TYPO, 1],
    [TYPO_TEST, 1],
    [RENAME, 1],
    ['pytest: tests.py.test_save::test_saves', 1],
  ].sort());
  assert.equal(
    failed.find((result) => result.identity === RENAME).errorSignature,
    "Error: expect(locator).toBeHidden() failed Locator:  locator('#repair-alert')",
  );
  assert.equal(
    failed.find((result) => result.identity === TYPO).errorSignature,
    'Correct the final typo artist and reconcile to its destination — test-failure',
  );
  assert.equal(
    failed.find((result) => result.identity === TYPO_TEST).errorSignature,
    'TimeoutError: page.waitForResponse: Timeout 15000ms exceeded.',
  );
  assert.equal(
    failed.find((result) => result.identity.startsWith('pytest')).errorSignature,
    'AssertionError: 1 != 2 & more',
  );
  assert.equal(results.find((result) => result.identity.endsWith('test_skipped')).status, 'skipped');
});

test('names failing tests seen failing on other branches and tests that passed on a rerun', () => {
  const history = {
    schemaVersion: 1,
    tests: {
      [TYPO]: [
        { runId: 11, branch: 'feature/a', date: '2026-12-01' },
        { runId: 12, branch: 'feature/b', date: '2026-12-02' },
        { runId: 13, branch: 'mine', date: '2026-12-03' },
      ],
    },
  };
  const report = buildReport(collectRunResults(fixtureRun()), history, { runId: '99', branch: 'mine' });
  assert.equal(report.failing.length, 4);
  assert.equal(report.failing[0].identity, TYPO);
  assert.deepEqual(report.failing[0].otherBranches, ['feature/a', 'feature/b']);
  assert.equal(report.failing[0].seenFailing.length, 2);
  const rename = report.failing.find((entry) => entry.identity === RENAME);
  assert.equal(rename.passedInLaterAttempt, true);
  assert.deepEqual(rename.otherBranches, []);
  const pytest = report.failing.find((entry) => entry.identity.startsWith('pytest'));
  assert.equal(pytest.passedInLaterAttempt, false);
});

test('a functional rerun blob reaches the report beside its failed attempt, and a rerun pass is flaky', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'flake-report-rerun-'));
  // The shard runner's failed attempt and its rerun from restored state (validate-functional-shards.cjs).
  write(root, 'functional-blob-functional-4-1/wave-01-03-playwright-config-js.zip', blob([
    { id: 'a', title: 'renames the album', status: 'failed', message: "locator('#a')" },
    { id: 'b', title: 'keeps the destination', status: 'failed', message: "locator('#b')" },
  ]));
  write(root, 'functional-blob-functional-4-1/wave-01-03-playwright-config-js-retry.zip', blob([
    { id: 'a', title: 'renames the album', status: 'passed' },
    { id: 'b', title: 'keeps the destination', status: 'failed', message: "locator('#b')" },
  ]));
  // Playwright's own retry inside one blob counts the same way.
  write(root, 'functional-blob-functional-5-1/wave-01-01-playwright-config-js.zip', blob([
    { id: 'c', title: 'reorders the tracks', status: 'failed', message: "locator('#c')" },
    { id: 'c', title: 'reorders the tracks', status: 'passed', retry: 1 },
  ]));
  const collected = collectRunResults(root);
  const rename = 'playwright: albumTagRename.spec.js › Rename › renames the album';
  assert.deepEqual(collected.results.filter((result) => result.identity === rename)
    .map((result) => [result.status, result.retry, result.attempt]).sort(), [['failed', 0, 1], ['passed', 1, 1]]);
  const report = buildReport(collected, { tests: {} }, { runId: '99', branch: 'mine' });
  const byTitle = (title) => report.failing.filter((entry) => entry.identity.endsWith(title));
  assert.deepEqual(byTitle('renames the album').map((entry) => [entry.passedOnRetry, entry.passedInLaterAttempt]), [[true, false]]);
  assert.deepEqual(byTitle('keeps the destination').map((entry) => entry.passedOnRetry), [false]);
  assert.deepEqual(byTitle('reorders the tracks').map((entry) => entry.passedOnRetry), [true]);
  const markdown = toMarkdown(report);
  assert.match(markdown, /3 failing, 2 seen failing elsewhere or passing on a rerun or retry/u);
  assert.match(markdown, /\| playwright: albumTagRename\.spec\.js › Rename › renames the album \| 1 \| none \| no \| yes \|/u);
  assert.match(markdown, /\| playwright: albumTagRename\.spec\.js › Rename › keeps the destination \| 1 \| none \| no \| no \|/u);
});

test('a hard-ceiling failure that passed on a recovery run is named, with every ceiling it broke', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'flake-report-recovery-'));
  const artifact = 'performance-result-cover-lookup-1';
  const attempt = (attemptNumber, outcome) => ({
    attemptNumber, outcome, failureCategory: outcome === 'passed' ? null : 'timing-hard-ceiling', metricsPath: `history/${attemptNumber}.json`,
  });
  const writePolicy = (finalStatus, attemptRecords) => write(root, `${artifact}/policy-result.json`, JSON.stringify({
    target: 'cover-lookup', finalStatus, recoveryUsed: true, attemptCount: attemptRecords.length, attemptRecords,
  }));
  for (const [number, actual] of [[1, 348.4], [2, 301]]) {
    write(root, `${artifact}/history/${number}.json`, JSON.stringify({ rawMetrics: { benchmarkValidation: { results: [
      { key: 'modalVisibleMs', actual: 130, hardCeiling: 1400, performanceStatus: 'target-met' },
      { key: 'reopenAllCardsShownMs', actual, hardCeiling: 300, performanceStatus: 'hard-fail' },
    ] } } }));
  }
  write(root, `${artifact}/attempt-1/case/error-context.md`, '- Name: coverLookup.spec.js >> opens\n');
  const read = () => buildReport(collectRunResults(root), { tests: {} }, { runId: '9', branch: 'mine' });

  writePolicy('passed', [attempt(1, 'hard-fail'), attempt(2, 'hard-fail'), attempt(3, 'passed')]);
  const recovered = read();
  assert.deepEqual(recovered.failing.map((entry) => [entry.identity, entry.passedOnRecovery]), [
    ['performance: cover-lookup', true], ['playwright: coverLookup.spec.js › opens', true],
  ]);
  const markdown = toMarkdown(recovered);
  assert.match(markdown, /that passed on a recovery run: 1\.\*\*/u);
  assert.match(markdown, /- cover-lookup \(attempt 1\): reopenAllCardsShownMs 348 ms over its 300 ms hard ceiling; then reopenAllCardsShownMs 301 ms/u);

  // A target its recovery runs did not save is an ordinary failure.
  writePolicy('failed', [attempt(1, 'hard-fail'), attempt(2, 'hard-fail')]);
  const failed = read();
  assert.deepEqual(failed.failing.map((entry) => entry.passedOnRecovery), [false, false]);
  assert.doesNotMatch(toMarkdown(failed), /passed on a recovery run/u);
});

test('writes the report files and the step summary without failing on test failures', () => {
  const root = fixtureRun();
  const output = fs.mkdtempSync(path.join(os.tmpdir(), 'flake-report-out-'));
  const historyPath = path.join(output, 'history.json');
  fs.writeFileSync(historyPath, JSON.stringify({ schemaVersion: 1, tests: { [TYPO]: [{ runId: 1, branch: 'other', date: '' }] } }));
  const summary = path.join(output, 'summary.md');
  const result = spawnSync(process.execPath, [
    scriptPath, `--artifacts=${root}`, `--history=${historyPath}`, `--output=${output}`,
    '--run-id=99', '--branch=mine', `--summary=${summary}`,
  ], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  const report = JSON.parse(fs.readFileSync(path.join(output, 'flake-report.json'), 'utf8'));
  assert.deepEqual(report.failing[0].otherBranches, ['other']);
  const markdown = fs.readFileSync(path.join(output, 'flake-report.md'), 'utf8');
  assert.match(markdown, /4 failing, 2 seen failing elsewhere or passing on a rerun/u);
  assert.match(markdown, /\| performance: synthetic-production-library \| 1 \| 1: other \| no \|/u);
  assert.equal(fs.readFileSync(summary, 'utf8'), markdown);
});

test('reports an unreadable report file instead of failing', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'flake-report-bad-'));
  write(root, 'functional-blob-x-1/broken.zip', 'not a zip');
  const report = buildReport(collectRunResults(root), { tests: {} }, { runId: '1', branch: 'b' });
  assert.deepEqual(report.failing, []);
  assert.equal(report.unreadable.length, 1);
  assert.match(report.unreadable[0].error, /not a zip archive/u);
});

test('builds the history and a ranked inventory from many runs', () => {
  const artifacts = fs.mkdtempSync(path.join(os.tmpdir(), 'flake-history-'));
  const failingTypo = ['[FAIL] Correct the final typo artist and reconcile to its destination (15000 ms)'];
  writePerformance(artifacts, '101/performance-result-synthetic-production-library-1', 'synthetic-production-library', 'failed', failingTypo);
  writePerformance(artifacts, '102/performance-result-synthetic-production-library-1', 'synthetic-production-library', 'failed', failingTypo);
  write(artifacts, '102/foundation-versions-python-windows-1-1/pytest-results.xml', junit([{ name: 'test_saves', failure: 'boom' }]));
  write(artifacts, '103/foundation-versions-python-windows-1-1/pytest-results.xml', junit([{ name: 'test_saves', failure: 'boom' }]));
  write(artifacts, '999/foundation-versions-python-windows-1-1/pytest-results.xml', junit([{ name: 'test_unlisted', failure: 'x' }]));
  const runs = [
    { databaseId: 101, headBranch: 'feature/a', headSha: 'aaa', conclusion: 'failure', createdAt: '2026-12-01T00:00:00Z' },
    { databaseId: 102, headBranch: 'feature/b', headSha: 'bbb', conclusion: 'failure', createdAt: '2026-12-02T00:00:00Z' },
    { databaseId: 103, headBranch: 'feature/b', headSha: 'ccc', conclusion: 'failure', createdAt: '2026-12-03T00:00:00Z' },
    { databaseId: 104, headBranch: 'feature/a', headSha: 'aaa', conclusion: 'success', createdAt: '2026-12-04T00:00:00Z' },
  ];
  const { history, inventory } = buildHistory(artifacts, runs);
  assert.deepEqual(inventory.map((entry) => [entry.identity, entry.branches, entry.laterPassedUnchanged, entry.failures]), [
    [TYPO, 2, 1, 2],
    ['pytest: tests.py.test_save::test_saves', 1, 0, 2],
  ]);
  assert.deepEqual(history.tests[TYPO], [
    { runId: 102, branch: 'feature/b', date: '2026-12-02' },
    { runId: 101, branch: 'feature/a', date: '2026-12-01' },
  ]);
  assert.deepEqual(Object.keys(history.tests), [TYPO], 'a test failing on one branch alone stays out of the history');
  assert.equal(history.schemaVersion, 1);

  const runsPath = path.join(artifacts, 'runs.json');
  const historyPath = path.join(artifacts, 'history.json');
  fs.writeFileSync(runsPath, JSON.stringify(runs));
  const result = spawnSync(process.execPath, [
    scriptPath, '--build-history', `--artifacts=${artifacts}`, `--runs=${runsPath}`, `--history=${historyPath}`,
  ], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  const written = fs.readFileSync(historyPath, 'utf8');
  assert.deepEqual(JSON.parse(written), history);
  assert.equal(written.split('\n').filter((line) => line.includes('"runId"')).length, 1, 'one line per test');
});

test('Node and phone JUnit reports name each test by its file, as its own suite does', (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'flake-report-junit-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  write(root, 'node-tests-windows-2/node-tests-shared.xml', `<testsuites>
    <testcase classname="tests/js/a.test.js" name="parent &gt; child" time="0.1"><failure message="1 == 2&#10;more">stack</failure></testcase>
    <testcase classname="tests/js/a.test.js" name="other" time="0.1"/>
  </testsuites>`);
  write(root, 'mobile-results-1/mobile-feedback-results.xml', `<testsuites><testsuite name="ownerFeedback.spec.js">
    <testcase name="Drawer › FTC-X-001 opens" classname="ownerFeedback.spec.js" time="1"><failure message="locator timed out" type="FAILURE"><![CDATA[ trace ]]></failure></testcase>
  </testsuite></testsuites>`);
  const { results } = collectRunResults(root);
  assert.deepEqual(results.map(({ identity, status, errorSignature, attempt }) => [identity, status, errorSignature, attempt]), [
    ['playwright: ownerFeedback.spec.js › Drawer › FTC-X-001 opens', 'failed', 'locator timed out', 1],
    ['node: tests/js/a.test.js::parent > child', 'failed', '1 == 2', 2],
    ['node: tests/js/a.test.js::other', 'passed', '', 2],
  ]);
});
