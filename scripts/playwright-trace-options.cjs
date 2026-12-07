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

module.exports = { FAILURE_ONLY_CAPTURE, FAILURE_ONLY_TRACE, PERFORMANCE_FAILURE_TRACE };
