// The fake backend sits below the real session-csrf-fetch.js, so its retries and headers are real.
const { test, expect } = require('../index.js');

const fetchJson = (page, url, init) => page.evaluate(async ([target, options]) => {
  const response = await fetch(target, options);
  return { status: response.status, json: await response.json() };
}, [url, init]);

test('a write refused for a stale CSRF token is retried once with the session token', async ({ mount, backend, page }) => {
  backend.on('POST', '/api/albums/7/tags',
    { status: 403, json: { detail: 'CSRF validation failed.' } },
    { json: { saved: true } });
  await mount('Button', { csrfToken: 'session-token' });

  expect(await fetchJson(page, '/api/albums/7/tags', { method: 'POST', body: JSON.stringify({ title: 'New' }) })).toEqual({ status: 200, json: { saved: true } });
  const writes = backend.calls('POST', '/api/albums/7/tags');
  expect(writes.map((call) => call.headers['x-album-haven-csrf'])).toEqual(['session-token', 'session-token']);
  expect(writes[1].json).toEqual({ title: 'New' });
});

test('a read that fails to connect is retried once, and a held answer arrives only when released', async ({ mount, backend, page }) => {
  const gate = backend.hold();
  backend.on('GET', '/api/library/summary', backend.fail(), gate);
  await mount('Button');

  const pending = fetchJson(page, '/api/library/summary');
  await gate.arrived;
  expect(backend.calls('GET', '/api/library/summary')).toHaveLength(2);
  gate.release({ json: { albums: 12 } });
  expect(await pending).toEqual({ status: 200, json: { albums: 12 } });
});

test('timers and animation frames advance only with the installed clock', async ({ mount, page }) => {
  await mount('Button', { clock: new Date('2026-01-02T03:04:05Z') });
  await page.evaluate(() => {
    window.ticks = { frames: 0, timeout: false };
    const frame = () => { window.ticks.frames += 1; requestAnimationFrame(frame); };
    requestAnimationFrame(frame);
    setTimeout(() => { window.ticks.timeout = true; }, 1000);
  });

  expect(await page.evaluate(() => [new Date().toISOString(), window.ticks])).toEqual(['2026-01-02T03:04:05.000Z', { frames: 0, timeout: false }]);
  await page.clock.runFor(999);
  const early = await page.evaluate(() => ({ ...window.ticks }));
  expect(early.timeout).toBe(false);
  expect(early.frames, 'about one frame per 16 ms of clock time').toBeGreaterThan(55);
  await page.clock.runFor(1);
  expect(await page.evaluate(() => [new Date().toISOString(), window.ticks.timeout])).toEqual(['2026-01-02T03:04:06.000Z', true]);
});

test('scripted sockets and beacons are answered and recorded', async ({ mount, backend, page }) => {
  backend
    .socket('/ws/playback', (socket) => socket.onMessage((message) => socket.send(`echo:${message}`)))
    .on('POST', '/api/telemetry', { status: 204, body: '' });
  await mount('Button');

  const echoed = await page.evaluate(() => new Promise((resolve) => {
    const socket = new WebSocket(`ws://${location.host}/ws/playback`);
    socket.onopen = () => socket.send('ping');
    socket.onmessage = (event) => resolve(event.data);
  }));
  expect(echoed).toBe('echo:ping');

  expect(await page.evaluate(() => navigator.sendBeacon('/api/telemetry', JSON.stringify({ event: 'play' })))).toBe(true);
  await expect.poll(() => backend.calls('POST', '/api/telemetry').map((call) => call.json)).toEqual([{ event: 'play' }]);
});
