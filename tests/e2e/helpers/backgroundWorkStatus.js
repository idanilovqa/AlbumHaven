import { authenticatedPageGet } from './authenticatedPageRequest.js';

// Where background work runs, as GET /status reports it to a signed-in page: the mode, the worker processes
// that are up and ready, and the kinds of the jobs running now.
export async function readLiveBackgroundWork(page) {
  const response = await authenticatedPageGet(page, '/status');
  if (!response.ok()) throw new Error(`GET /status answered ${response.status()}.`);
  const background = (await response.json())?.background || {};
  return {
    mode: background.mode ?? null,
    readyWorkers: (background.workers || []).filter(
      (worker) => worker.mode === 'worker' && worker.ready && !worker.stopping && !worker.stale && !worker.unclean_stop_at,
    ).length,
    runningJobKinds: (background.jobs || []).filter((job) => job.state === 'running').map((job) => job.kind),
  };
}
