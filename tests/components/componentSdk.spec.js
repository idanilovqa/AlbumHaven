const { test, expect, json, csrfRejected } = require('./sdk');

// The component SDK's own contract: what a mounted component runs on, and that each check can fail.
const fetchJson = (page, url, init) => page.evaluate(([target, options]) => fetch(target, options).then(reply => reply.json()), [url, init]);
const draw = (view, html) => view.root.evaluate((element, markup) => { element.innerHTML = markup; }, html);

test('a mount draws its theme, width and pinned font @matrix', async ({ mount, mountTheme, mountViewport }) => {
  const { page, geometry } = await mount('SearchInput', { fixture: 'SearchInput/filled' });
  // The app marks a chosen palette only: its default look is dark and has no mode.
  expect(await page.locator('html').getAttribute('data-appearance-mode')).toBe(mountTheme === 'light' ? 'light' : null);
  const surface = await page.locator('body').evaluate(body => getComputedStyle(body).backgroundColor.match(/[\d.]+/g).slice(0, 3).map(Number));
  const brightness = surface.reduce((sum, channel) => sum + channel, 0) / 3;
  if (mountTheme === 'light') expect(brightness).toBeGreaterThan(180);
  else expect(brightness).toBeLessThan(60);
  expect(page.viewportSize().width).toBe(mountViewport === 'phone' ? 390 : 1280);
  const input = page.getByRole('searchbox', { name: 'Search music' });
  await expect(input).toHaveValue('transatlantic');
  // The component's own script ran on the server's markup.
  await expect(page.getByRole('button', { name: 'Clear search' })).toBeVisible();
  await geometry.expectNoHorizontalOverflow(page.locator('.search-input-wrap'));
  // The page's system-ui text has the width of the pinned font, whatever the machine has installed.
  const widths = await page.evaluate(() => ['"Segoe UI"', getComputedStyle(document.body).fontFamily].map((family) => {
    const context = document.createElement('canvas').getContext('2d');
    context.font = `16px ${family}`;
    return context.measureText('Transatlantic 0123456789').width;
  }));
  expect(widths[1]).toBe(widths[0]);
  // Its glyph advances in Roboto-Regular.ttf, less the kerning of "Tr".
  expect(widths[0]).toBeCloseTo(186.6, 0);
});

test("the app's fetch wrapper sends the session token and retries a refused write once", async ({ mount }) => {
  const { page, backend } = await mount('Button', {
    fixture: 'Button/save', csrfToken: 'token-1',
    backend: b => b.post('/save').sequence([csrfRejected(), json({ saved: true })]),
  });
  expect(await fetchJson(page, '/save', { method: 'POST', body: JSON.stringify({ title: 'A' }) })).toEqual({ saved: true });
  const calls = await backend.calls('POST', '/save');
  expect(calls).toHaveLength(2);
  for (const call of calls) expect(call).toMatchObject({ body: { title: 'A' }, headers: { 'x-album-haven-csrf': 'token-1' } });
});

test('replies land in the order the spec chooses, and a cancelled request stays cancelled', async ({ mount }) => {
  const { page, backend } = await mount('Button', { fixture: 'Button/save' });
  const first = backend.get('/search', { q: 'a' }).hold();
  const second = backend.get('/search', { q: 'ab' }).hold();
  await first.arrived(0);
  await page.evaluate(() => {
    window.landed = [];
    window.cancel = new AbortController();
    const search = (q, signal) => fetch(`/search?q=${q}`, { signal }).then(reply => reply.json())
      .then(reply => window.landed.push(reply.q), error => window.landed.push(error.name));
    search('a'); search('ab'); search('ab', window.cancel.signal);
  });
  await second.arrived(2);
  await second.resolve(json({ q: 'ab' }));
  await first.resolve(json({ q: 'a' }));
  await expect.poll(() => page.evaluate(() => window.landed)).toEqual(['ab', 'a']);
  await page.evaluate(() => window.cancel.abort());
  await second.resolve(json({ q: 'late' }));
  await expect.poll(() => page.evaluate(() => window.landed)).toEqual(['ab', 'a', 'AbortError']);
});

test('an unscripted request, a page error and a missing file each fail the mount', async ({ mount }) => {
  const { page, takeProblems } = await mount('Button', { fixture: 'Button/save', backend: b => b.get('/known').sequence([json({})]) });
  await page.evaluate(() => fetch('/known').then(() => fetch('/known?page=2')).catch(() => {}));
  await page.evaluate(() => { setTimeout(() => { throw new Error('component broke'); }); new Image().src = '/static/images/absent.png'; });
  const problems = [];
  await expect.poll(async () => {
    problems.push(...(await takeProblems()).map(problem => problem.split('\n')[0]));
    return [...problems].sort();
  }).toEqual(['404 for /static/images/absent.png', 'uncaught Error: component broke', 'unscripted request GET /known {"page":"2"}']);
});

test('time, timers and frames move only when the spec moves them', async ({ mount }) => {
  const { page, clock, backend } = await mount('Button', {
    fixture: 'Button/save', clock: true, backend: b => b.get('/slow').json({ ok: true }, { delayMs: 500 }),
  });
  await page.evaluate(() => {
    window.log = [];
    const start = performance.now();
    const stamp = name => () => window.log.push([name, Math.round(performance.now() - start)]);
    requestAnimationFrame(stamp('frame'));
    setTimeout(stamp('timer'), 1000);
    void fetch('/slow').then(stamp('reply'));
    window.started = Date.now();
  });
  await expect.poll(async () => (await backend.calls('GET', '/slow')).length).toBe(1);
  await new Promise(resolve => { setTimeout(resolve, 150); });
  expect(await page.evaluate(() => [window.log, Date.now() - window.started])).toEqual([[], 0]);
  await clock.frames(1);
  expect((await page.evaluate(() => window.log)).map(([name]) => name)).toEqual(['frame']);
  await clock.settle();
  const log = await page.evaluate(() => window.log);
  expect(log.map(([name]) => name)).toEqual(['frame', 'reply', 'timer']);
  expect(log[2][1]).toBe(1000);
  await page.evaluate(() => { const again = () => setTimeout(again, 100); again(); });
  await expect(clock.settle({ capMs: 1000 })).rejects.toThrow(/still pending after 1000 ms/);
});

test('every geometry check passes on a good layout and fails on a broken one', async ({ mount }) => {
  const view = await mount('Button', { fixture: 'Button/save', boot: false });
  const { page, geometry } = view;
  await draw(view, `
    <div id="scroller" style="position:absolute;left:0;top:0;width:300px;height:200px;overflow-y:auto">
      <div id="pinned" style="position:sticky;top:0;height:40px;background:#333">Head</div>
      ${Array.from({ length: 30 }, (_, index) => `<div class="row" data-key="${index}" style="height:30px">Row ${index}</div>`).join('')}
    </div>
    <button id="trigger" style="position:absolute;left:400px;top:50px;width:80px;height:30px">Menu</button>
    <div id="panel" style="position:absolute;left:400px;top:80px;width:160px;height:90px">Panel</div>
    <div id="loose" style="position:absolute;left:600px;top:95px;width:160px;height:90px">Loose</div>
    <p id="short" style="position:absolute;top:300px;width:300px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis">One line</p>
    <p id="long" style="position:absolute;top:340px;width:60px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis">One line that is far too long</p>
    <p id="wrapped" style="position:absolute;top:380px;width:60px">One line that wraps</p>
    <div id="box" style="position:absolute;top:500px;width:100px"><i style="display:block;width:150px;height:5px"></i></div>`);
  const at = selector => page.locator(selector);
  const row = at('[data-key="12"]');

  expect(await geometry.scrollTo(row)).toBe(400);
  // Scrolled to the very top, the row sits under the pinned header.
  await expect(geometry.expectUnobscured(row)).rejects.toThrow(/div#pinned/);
  await expect(geometry.expectNoClippedLeading(row, at('#scroller'), { under: at('#pinned') })).rejects.toThrow(/inside the visible content/);
  await geometry.scrollTo(row, { block: 'center' });
  await geometry.expectUnobscured(row);
  await geometry.expectNoClippedLeading(row, at('#scroller'), { under: at('#pinned') });

  await geometry.expectSticky(at('#pinned'), at('#scroller'), { distance: 60 });
  await expect(geometry.expectSticky(row, at('#scroller'), { distance: 60 })).rejects.toThrow(/stays pinned/);

  await geometry.expectAnchored(at('#trigger'), at('#panel'), { continuousOutline: true });
  await expect(geometry.expectAnchored(at('#trigger'), at('#loose'))).rejects.toThrow(/15px from the trigger's bottom edge/);
  await expect(geometry.expectAnchored(at('#trigger'), at('#loose'), { gap: 15, continuousOutline: true })).rejects.toThrow(/share an edge/);

  await geometry.expectNotTruncated(at('#short'));
  await geometry.expectTruncated(at('#long'));
  await expect(geometry.expectNotTruncated(at('#long'))).rejects.toThrow();
  await expect(geometry.expectTruncated(at('#short'))).rejects.toThrow();
  await geometry.expectLines(at('#short'), 1);
  await expect(geometry.expectLines(at('#wrapped'), 1)).rejects.toThrow(/rendered text lines/);

  await geometry.expectNoHorizontalOverflow(at('#scroller'));
  await expect(geometry.expectNoHorizontalOverflow(at('#box'))).rejects.toThrow(/horizontal edge/);

  const shift = top => at('#box').evaluate((element, value) => { element.style.top = value; }, top);
  await geometry.expectStableDuring(at('#box'), () => shift('500px'));
  await expect(geometry.expectStableDuring(at('#box'), () => shift('520px'))).rejects.toThrow(/movement/);

  await at('#scroller').evaluate((element) => { element.scrollTop = 0; element.querySelectorAll('.row').forEach((item, index) => { if (index > 4) item.remove(); }); element.insertAdjacentHTML('beforeend', '<div style="height:750px"></div>'); });
  expect(await geometry.virtualWindow(at('#scroller'), { items: '.row', key: 'data-key' }))
    .toEqual({ keys: ['0', '1', '2', '3', '4'], before: 40, after: 750, scrollHeight: 940 });
});

test('the focus checks report the order, a skipped control and a control without a focus cue', async ({ mount }) => {
  const view = await mount('Button', { fixture: 'Button/save' });
  await draw(view, '<button>One</button><button disabled>Off</button><button hidden>Gone</button><a href="#x">Two</a>');
  expect(await view.focus.tabOrder(view.root)).toEqual(['One', 'Two']);
  await view.focus.expectEveryVisibleControlReachable(view.root);
  await draw(view, '<button>One</button><button style="outline:none;box-shadow:none">Quiet</button>');
  await expect(view.focus.expectEveryVisibleControlReachable(view.root)).rejects.toThrow(/without showing it/);
  await draw(view, '<button>One</button><button onfocus="this.previousElementSibling.focus()">Trap</button>');
  await view.root.evaluate(element => element.lastElementChild.setAttribute('inert', ''));
  await expect(view.focus.expectEveryVisibleControlReachable(view.root)).rejects.toThrow(/does not reach/);
});

test('mounts share no storage, cookies or scripted replies', async ({ mount }) => {
  const first = await mount('Button', { fixture: 'Button/save', storage: { local: { seen: 'yes' } }, backend: b => b.get('/mine').json({ mine: true }) });
  await first.page.evaluate(() => { document.cookie = 'visited=1'; });
  const second = await mount('Button', { fixture: 'Button/save' });
  expect(await first.page.evaluate(() => [localStorage.getItem('seen'), document.cookie])).toEqual(['yes', 'visited=1']);
  expect(await second.page.evaluate(() => [localStorage.length, document.cookie])).toEqual([0, '']);
  await second.page.evaluate(() => fetch('/mine').catch(() => {}));
  expect(await second.takeProblems()).toEqual(['unscripted request GET /mine']);
});
