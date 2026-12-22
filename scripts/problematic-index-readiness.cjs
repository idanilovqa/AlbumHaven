// The one readiness rule for the Problematic Files index, shared by the managed runner's startup wait and the
// E2E action's wait: /status reports problematic_index_in_progress, and only an explicit false means ready.
function isProblematicIndexReady(status) {
  return status?.problematic_index_in_progress === false;
}

module.exports = { isProblematicIndexReady };
