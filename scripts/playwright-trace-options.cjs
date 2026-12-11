const PERFORMANCE_FAILURE_TRACE = Object.freeze({
  mode: 'retain-on-failure',
  screenshots: false,
  snapshots: false,
  sources: true,
});

// Functional specs that assert a timing over Playwright actions: the trace recorder copies the whole page before
// each action on the page's own thread, which was most of a slow album open (FTC-GALLERY-RESTORE-001). A failure
// keeps actions, network, console and the screencast, without the page copies.
const TIMED_FUNCTIONAL_FAILURE_TRACE = Object.freeze({
  mode: 'retain-on-failure',
  screenshots: true,
  snapshots: false,
  sources: true,
});

module.exports = { PERFORMANCE_FAILURE_TRACE, TIMED_FUNCTIONAL_FAILURE_TRACE };
