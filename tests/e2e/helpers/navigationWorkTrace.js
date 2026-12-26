import { noteForcedCollectionEnd } from './interactionDisturbance.js';

/** Passively records the app requests and main-thread work that follow one navigation tap. */
export async function observeNavigationWork(page) {
  const session = await page.context().newCDPSession(page);
  await session.send('Performance.enable');
  const readMetrics = async () => Object.fromEntries(
    (await session.send('Performance.getMetrics')).metrics.map(({ name, value }) => [name, value]),
  );
  const requests = [];
  const onRequest = (request) => {
    if (!['fetch', 'xhr', 'document'].includes(request.resourceType())) return;
    const url = new URL(request.url());
    requests.push({ method: request.method(), path: url.pathname, url: `${url.pathname}${url.search}` });
  };
  const before = await readMetrics();
  page.on('request', onRequest);
  return {
    requests,
    async finish() {
      page.off('request', onRequest);
      try {
        const after = await readMetrics();
        // Nodes and listeners left behind, not garbage Chrome has yet to collect (owner-approved
        // 2026-11-30): collected after the task time is read, so the collection is not counted.
        await session.send('HeapProfiler.collectGarbage');
        noteForcedCollectionEnd();
        const retained = await readMetrics();
        return {
          requests: [...requests],
          mainThreadMs: Math.round((after.TaskDuration - before.TaskDuration) * 1000),
          nodes: retained.Nodes,
          listeners: retained.JSEventListeners,
        };
      } finally {
        await session.detach();
      }
    },
  };
}
