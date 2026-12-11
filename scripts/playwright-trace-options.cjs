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
// the trace and never a pass.
const FAILURE_ONLY_CAPTURE = Object.freeze({ retries: 1, failOnFlakyTests: true });
const FAILURE_ONLY_TRACE = 'on-first-retry';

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
