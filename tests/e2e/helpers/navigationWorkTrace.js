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
        return {
          requests: [...requests],
          mainThreadMs: Math.round((after.TaskDuration - before.TaskDuration) * 1000),
          nodes: after.Nodes,
          listeners: after.JSEventListeners,
        };
      } finally {
        await session.detach();
      }
    },
  };
}
