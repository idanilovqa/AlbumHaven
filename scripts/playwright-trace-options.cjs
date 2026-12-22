// Performance configs keep a lean trace of a failing run and never retry: a retry would
// re-measure, and the performance runner owns its own attempt policy.
const PERFORMANCE_FAILURE_TRACE = Object.freeze({
  mode: 'retain-on-failure',
  screenshots: false,
  snapshots: false,
  sources: true,
});

// Other configs record no trace while a test passes. A failed test runs once more with a
// trace, and failOnFlakyTests keeps a pass on that retry a failure, so a retry only buys
// the trace and never a pass. The functional shard runner retries outside Playwright
// instead (validate-functional-shards.cjs reruns a failed case from restored state with
// --retries=0), so its rerun sets ALBUM_HAVEN_E2E_TRACE_RERUN and traces its one attempt
// in the same shape, keeping each timed spec's lean trace below.
const FAILURE_ONLY_CAPTURE = Object.freeze({ retries: 1, failOnFlakyTests: true });
const FAILURE_ONLY_TRACE = process.env.ALBUM_HAVEN_E2E_TRACE_RERUN === '1' ? 'on' : 'on-first-retry';

// Functional specs that assert a timing over Playwright actions: the trace recorder copies the whole page before
// each action on the page's own thread, which was most of a slow album open (FTC-GALLERY-RESTORE-001). Their
// failure retry keeps actions, network, console and the screencast, without the page copies.
const TIMED_FUNCTIONAL_FAILURE_TRACE = Object.freeze({
  mode: FAILURE_ONLY_TRACE,
  screenshots: true,
  snapshots: false,
  sources: true,
});

module.exports = {
  FAILURE_ONLY_CAPTURE,
  FAILURE_ONLY_TRACE,
  PERFORMANCE_FAILURE_TRACE,
  TIMED_FUNCTIONAL_FAILURE_TRACE,
};
