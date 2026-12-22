// A performance spec's own long timeout covers runs on slower machines and real libraries.
// On hosted runners the performance shard sets the timeout measured for the target
// (tests/ci/performance-test-timeouts.json), and the spec yields to it so a hung test
// fails fast. A timeout is not a performance budget.
export function performanceTestTimeout(specTimeoutMs, env = process.env) {
  const measuredTimeoutMs = Number(env.PLAYWRIGHT_PERFORMANCE_MEASURED_TIMEOUT_MS);
  return Number.isInteger(measuredTimeoutMs) && measuredTimeoutMs > 0 ? measuredTimeoutMs : specTimeoutMs;
}
