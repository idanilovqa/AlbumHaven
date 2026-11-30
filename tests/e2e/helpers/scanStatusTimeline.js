import { authenticatedPageGet } from './authenticatedPageRequest.js';

// Read-only diagnostics: which scan stage a timed interaction overlapped. Samples GET /status (what the
// app's own status poll reads) until stopped and keeps only the scan fields.
export function startScanStatusTimeline(page, { intervalMs = 100 } = {}) {
  const startedAt = Date.now();
  const samples = [];
  let running = true;
  const loop = (async () => {
    while (running) {
      const requestedAt = Date.now() - startedAt;
      try {
        const response = await authenticatedPageGet(page, '/status');
        const status = response.ok() ? await response.json() : {};
        samples.push({
          atMs: requestedAt,
          answeredMs: Date.now() - startedAt - requestedAt,
          inProgress: Boolean(status.scan_in_progress),
          phase: status.scan_phase,
          processed: status.scan_processed,
          total: status.scan_total,
          elapsedSeconds: status.scan_elapsed_seconds,
          stageElapsedSeconds: status.scan_stage_elapsed_seconds,
        });
      } catch (error) {
        samples.push({ atMs: requestedAt, error: String(error?.message || error).slice(0, 200) });
      }
      await new Promise((resolve) => setTimeout(resolve, intervalMs));
    }
  })();
  return {
    startedAt,
    async stop() {
      running = false;
      await loop;
      return samples;
    },
  };
}
