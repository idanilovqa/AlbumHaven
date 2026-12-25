const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const modulePath = path.join(
  __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'player-waveform-peaks.js',
);
const moduleSource = fs.existsSync(modulePath) ? fs.readFileSync(modulePath, 'utf8') : '';

function loadPeaksRuntime(fetchImpl, overrides = {}) {
  assert.notEqual(moduleSource, '', 'player-waveform-peaks.js must provide the bounded peak loader');
  const context = {
    AbortController,
    Map,
    TextDecoder,
    setTimeout: overrides.setTimeout || setTimeout,
    URLSearchParams,
    console,
    fetch: fetchImpl,
    state: {
      player: {
        streaming: { generation: 7 },
        waveform: { renderToken: 0 },
      },
    },
  };
  vm.createContext(context);
  vm.runInContext(moduleSource, context, { filename: modulePath });
  assert.equal(typeof context.loadWaveformPeaks, 'function');
  return context;
}

function peakPayload(seed, sampleCount = 280) {
  return {
    sampleCount,
    left: Array.from({ length: sampleCount }, () => seed),
    right: Array.from({ length: sampleCount }, () => seed / 2),
  };
}

test('loadWaveformPeaks accepts the higher-detail player waveform density', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url) => {
    requests.push(String(url));
    return { ok: true, json: async () => peakPayload(0.5, 720) };
  });

  const peaks = await context.loadWaveformPeaks('C:/Music/Album/01.flac', 720, 7);

  assert.equal(peaks.sampleCount, 720);
  assert.equal(peaks.left.length, 720);
  assert.match(requests[0], /bins=720/);
});

test('a waveform for a song the player holds by reference is asked for by that reference', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url) => {
    requests.push(String(url));
    return { ok: true, json: async () => peakPayload(0.5) };
  });
  context.state.player.current = { path: 'C:/Music/Album/01.flac', trackId: 'TrackReference00000001' };

  await context.loadWaveformPeaks('C:/Music/Album/01.flac', 280, 7);

  assert.match(requests[0], /[?&]track=TrackReference00000001(&|$)/);
  assert.doesNotMatch(requests[0], /path=/);
});

test('loadWaveformPeaks requests 280 compact bins by raw path and generation', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url, options) => {
    requests.push({ url: String(url), options });
    return { ok: true, json: async () => peakPayload(0.25) };
  });

  const peaks = await context.loadWaveformPeaks('C:/Music/Album/01.flac', 280, 7);

  assert.equal(peaks.sampleCount, 280);
  assert.equal(peaks.left.length, 280);
  assert.equal(peaks.right.length, 280);
  assert.equal(requests.length, 1);
  assert.match(requests[0].url, /^\/playback\/waveform\?/);
  assert.match(requests[0].url, /bins=280/);
  assert.match(decodeURIComponent(requests[0].url), /path=C%3A|C:\/Music\/Album\/01\.flac/);
  assert.ok(requests[0].options.signal instanceof AbortSignal);
});

test('loadWaveformPeaks uses a bounded reference instead of an opaque member identity', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url) => {
    requests.push(String(url));
    return { ok: true, json: async () => peakPayload(0.25) };
  });

  context.state.player.current = { path: 'opaque-resume-token', playbackRef: 'opaque-playback-ref' };

  const peaks = await context.loadWaveformPeaks('opaque-resume-token', 280, 7);

  assert.equal(peaks.sampleCount, 280);
  const query = new URL(`http://album-haven.test${requests[0]}`).searchParams;
  assert.equal(query.get('playbackRef'), 'opaque-playback-ref');
  assert.equal(query.has('path'), false);
});

test('loadPlayingWaveformPeaks uses a bounded reference instead of an opaque member identity', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url) => {
    requests.push(String(url));
    return { ok: true, status: 200, json: async () => peakPayload(0.25, 720) };
  });
  context.state.player.current = { path: 'opaque-resume-token', playbackRef: 'opaque-playback-ref' };

  const peaks = await context.loadPlayingWaveformPeaks('opaque-resume-token', 7);

  assert.equal(peaks.sampleCount, 720);
  const query = new URL(`http://album-haven.test${requests[0]}`).searchParams;
  assert.equal(query.get('playbackRef'), 'opaque-playback-ref');
  assert.equal(query.get('priority'), 'current');
  assert.equal(query.has('path'), false);
  assert.equal(query.has('track'), false);
});

test('loadSavedLoopWaveformPeaks requests bounded server peaks by loop id without fetching media', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url, options) => {
    requests.push({ url: String(url), options });
    return { ok: true, json: async () => peakPayload(0.4) };
  });

  assert.equal(typeof context.loadSavedLoopWaveformPeaks, 'function');
  const peaks = await context.loadSavedLoopWaveformPeaks('saved-loop-42');

  assert.equal(peaks.sampleCount, 280);
  assert.equal(requests.length, 1);
  assert.match(requests[0].url, /^\/playback\/waveform\?/);
  assert.match(requests[0].url, /loop_id=saved-loop-42/);
  assert.doesNotMatch(requests[0].url, /\/loops\/media\//);
  assert.ok(requests[0].options.signal instanceof AbortSignal);
});

test('saved-loop waveform retries a repaired media reference after a 404', async () => {
  let requests = 0;
  const context = loadPeaksRuntime(async () => {
    requests += 1;
    if (requests === 1) return { ok: false, status: 404 };
    return { ok: true, status: 200, json: async () => peakPayload(0.4) };
  });

  assert.equal(await context.loadSavedLoopWaveformPeaks('repaired-loop'), null);
  const recovered = await context.loadSavedLoopWaveformPeaks('repaired-loop');
  assert.equal(recovered.left[0], 0.4);
  assert.equal(recovered.right[0], 0.2);
  assert.strictEqual(await context.loadSavedLoopWaveformPeaks('repaired-loop'), recovered);
  assert.equal(requests, 2, 'failed media lookup must not poison the saved-loop cache');
});

test('saved-loop peaks use the bounded busy schedule and cache a successful loop identity', async () => {
  const attempts = new Map();
  const delays = [];
  const context = loadPeaksRuntime(async (url) => {
    const identity = new URL(`http://album-haven.test${url}`).searchParams.get('loop_id');
    const attempt = (attempts.get(identity) || 0) + 1;
    attempts.set(identity, attempt);
    if (identity === 'always-busy' || (identity === 'eventually-cached' && attempt < 3)) {
      return { ok: false, status: 429 };
    }
    return { ok: true, status: 200, json: async () => peakPayload(0.6) };
  }, {
    setTimeout(callback, delay) {
      delays.push(delay);
      callback();
      return delays.length;
    },
  });

  assert.equal(await context.loadSavedLoopWaveformPeaks('always-busy'), null);
  assert.equal(attempts.get('always-busy'), 6, 'five bounded retries follow the initial request');
  assert.deepEqual(delays, [50, 100, 200, 400, 800]);

  const first = await context.loadSavedLoopWaveformPeaks('eventually-cached');
  const repeated = await context.loadSavedLoopWaveformPeaks('eventually-cached');
  assert.strictEqual(repeated, first, 'the retained small identity cache reuses the peak payload');
  assert.equal(attempts.get('eventually-cached'), 3, 'a cache hit must not issue another fetch');
  assert.deepEqual(delays, [50, 100, 200, 400, 800, 50, 100]);
});

test('saved-loop peaks persist beyond four entries and deleted identities are released', async () => {
  let requests = 0;
  const context = loadPeaksRuntime(async () => {
    requests += 1;
    return { ok: true, json: async () => peakPayload(0.4) };
  });
  const ids = Array.from({ length: 12 }, (_, index) => `loop-${index}`);
  const first = await Promise.all(ids.map(id => context.loadSavedLoopWaveformPeaks(id)));
  for (const [index, id] of ids.entries()) {
    assert.strictEqual(context.getCachedSavedLoopWaveformPeaks(id), first[index]);
    assert.strictEqual(await context.loadSavedLoopWaveformPeaks(id), first[index]);
  }
  assert.equal(requests, ids.length);
  context.retainSavedLoopWaveformPeaks(ids.slice(1));
  assert.equal(context.getCachedSavedLoopWaveformPeaks(ids[0]), null);
  assert.strictEqual(context.getCachedSavedLoopWaveformPeaks(ids[1]), first[1]);
  context.retainSavedLoopWaveformPeaks([]);
  assert.equal(vm.runInContext('savedLoopWaveformPeakCache.size', context), 0);
});

test('a newer generation aborts and suppresses a stale peak result', async () => {
  const pending = [];
  const context = loadPeaksRuntime((url, options) => new Promise((resolve) => {
    pending.push({ url: String(url), options, resolve });
  }));

  const stale = context.loadWaveformPeaks('C:/Music/old.flac', 280, 7);
  context.state.player.streaming.generation = 8;
  const current = context.loadWaveformPeaks('C:/Music/current.flac', 280, 8);
  assert.equal(pending[0].options.signal.aborted, true);
  pending[1].resolve({ ok: true, json: async () => peakPayload(0.5) });
  pending[0].resolve({ ok: true, json: async () => peakPayload(0.1) });

  assert.equal(await stale, null);
  assert.equal((await current).left[0], 0.5);
});

test('cancelWaveformPeakLoads aborts and evicts same-generation work so the identity can retry', async () => {
  const pending = [];
  const context = loadPeaksRuntime((url, options) => new Promise((resolve) => {
    pending.push({ url: String(url), options, resolve });
  }));
  assert.equal(typeof context.cancelWaveformPeakLoads, 'function');

  const first = context.loadWaveformPeaks('C:/Music/retry.flac', 280, 7);
  assert.equal(pending.length, 1);
  context.cancelWaveformPeakLoads(7);
  assert.equal(pending[0].options.signal.aborted, true);
  pending[0].resolve({ ok: true, json: async () => peakPayload(0.1) });
  assert.equal(await first, null, 'a cancelled request must not publish a stale result');

  const retry = context.loadWaveformPeaks('C:/Music/retry.flac', 280, 7);
  assert.equal(pending.length, 2, 'cancellation must evict the in-flight identity');
  assert.equal(pending[1].options.signal.aborted, false);
  pending[1].resolve({ ok: true, json: async () => peakPayload(0.75) });
  assert.equal((await retry).left[0], 0.75);
});

test('foreground view work suspends optional peaks and resumes the current waveform after navigation', async () => {
  const pending = [];
  const context = loadPeaksRuntime((url, options) => new Promise((resolve) => {
    pending.push({ url: String(url), options, resolve });
  }));
  context.state.player.current = { path: 'C:/Music/current.flac' };
  context.state.player.waveform.compactPeaks = null;
  context.updateWaveformAppearance = async () => {};

  const initial = context.loadWaveformPeaks('C:/Music/current.flac', 280, 7);
  const suspension = context.suspendPlayerWaveformPeakLoadsForForegroundView();

  assert.equal(pending[0].options.signal.aborted, true);
  pending[0].resolve({ ok: true, json: async () => peakPayload(0.1) });
  assert.equal(await initial, null);

  const resumed = context.resumePlayerWaveformPeakLoadsAfterForegroundView(suspension);
  assert.equal(pending.length, 2, 'foreground completion retries the still-current optional waveform');
  assert.equal(pending[1].options.signal.aborted, false);
  pending[1].resolve({ ok: true, json: async () => peakPayload(0.75, 720) });

  assert.equal((await resumed).left[0], 0.75);
  assert.equal(context.state.player.waveform.compactPeaks.path, 'C:/Music/current.flac');
});

test('foreground waveform resume keeps an opaque member identity behind its bounded reference', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url) => {
    requests.push(String(url));
    return { ok: true, json: async () => peakPayload(0.75, 720) };
  });
  context.state.player.current = {
    path: 'opaque-resume-token',
    playbackRef: 'opaque-playback-ref',
  };
  context.updateWaveformAppearance = async () => {};

  const suspension = context.suspendPlayerWaveformPeakLoadsForForegroundView();
  await context.resumePlayerWaveformPeakLoadsAfterForegroundView(suspension);

  const query = new URL(`http://album-haven.test${requests[0]}`).searchParams;
  assert.equal(query.get('playbackRef'), 'opaque-playback-ref');
  assert.equal(query.has('path'), false);
});

test('foreground suspension prevents a new optional waveform request until navigation resumes', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url) => {
    requests.push(String(url));
    return { ok: true, json: async () => peakPayload(0.65, 720) };
  });
  context.state.player.current = { path: 'C:/Music/current.flac' };
  context.state.player.waveform.compactPeaks = null;
  context.updateWaveformAppearance = async () => {};

  const suspension = context.suspendPlayerWaveformPeakLoadsForForegroundView();
  assert.equal(
    await context.loadWaveformPeaks('C:/Music/current.flac', 280, 7),
    null,
  );
  assert.deepEqual(requests, [], 'search intent must not admit new waveform extraction work');

  const resumed = await context.resumePlayerWaveformPeakLoadsAfterForegroundView(suspension);
  assert.equal(resumed.left[0], 0.65);
  assert.equal(requests.length, 1, 'the current waveform retries only after foreground completion');
});

test('peak cache retains at most current plus next identities keyed by raw path and generation', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url) => {
    requests.push(String(url));
    return { ok: true, json: async () => peakPayload(requests.length / 10) };
  });

  await context.loadWaveformPeaks('C:/Music/a.flac', 280, 7);
  await context.loadWaveformPeaks('C:/Music/a.flac', 280, 7);
  assert.equal(requests.length, 1, 'a repeated current identity must hit the cache');
  await context.loadWaveformPeaks('C:/Music/b.flac', 280, 7);
  await context.loadWaveformPeaks('C:/Music/b.flac', 280, 7);
  assert.equal(requests.length, 2, 'a repeated next identity must hit the cache');
  await context.loadWaveformPeaks('C:/Music/c.flac', 280, 7);
  assert.equal(requests.length, 3);
  await context.loadWaveformPeaks('C:/Music/b.flac', 280, 7);
  assert.equal(requests.length, 3, 'the recently retained identity must survive max-two eviction');
  await context.loadWaveformPeaks('C:/Music/a.flac', 280, 7);
  assert.equal(requests.length, 4, 'the evicted first identity must be fetched again');

  context.state.player.streaming.generation = 8;
  await context.loadWaveformPeaks('C:/Music/a.flac', 280, 8);
  assert.equal(requests.length, 5, 'the same raw path in a new generation is a distinct identity');
});

test('malformed or out-of-domain compact peak payloads are rejected nonfatally', async () => {
  const malformedPayloads = [
    { sampleCount: 280, left: null, right: Array(280).fill(0.5) },
    { sampleCount: 279, left: Array(280).fill(0.5), right: Array(280).fill(0.5) },
    { sampleCount: 280, left: Array(279).fill(0.5), right: Array(280).fill(0.5) },
    { sampleCount: 280, left: Array(280).fill(-0.01), right: Array(280).fill(0.5) },
    { sampleCount: 280, left: Array(280).fill(0.5), right: Array(280).fill(1.01) },
    { sampleCount: 280, left: Array(280).fill(Number.NaN), right: Array(280).fill(0.5) },
  ];

  for (const [index, payload] of malformedPayloads.entries()) {
    const context = loadPeaksRuntime(async () => ({ ok: true, json: async () => payload }));
    assert.equal(
      await context.loadWaveformPeaks(`C:/Music/malformed-${index}.flac`, 280, 7),
      null,
      `malformed payload ${index} must remain optional and never enter the peak cache`,
    );
  }
});

test('optional waveform failure is nonfatal and leaves playback generation untouched', async () => {
  const context = loadPeaksRuntime(async () => { throw new Error('peak service unavailable'); });
  assert.equal(await context.loadWaveformPeaks('C:/Music/a.flac', 280, 7), null);
  assert.equal(context.state.player.streaming.generation, 7);
});

test('a transient busy response retries within the same identity until backend cleanup releases admission', async () => {
  let attempts = 0;
  const context = loadPeaksRuntime(async () => {
    attempts += 1;
    if (attempts < 3) return { ok: false, status: 429 };
    return { ok: true, status: 200, json: async () => peakPayload(0.375) };
  });

  const peaks = await context.loadWaveformPeaks('C:/Music/promoted-next.flac', 280, 7);

  assert.equal(attempts, 3);
  assert.equal(peaks.left[0], 0.375);
});

test('a displayed saved loop keeps waiting while the other loops are being built', async () => {
  let attempts = 0;
  const delays = [];
  const context = loadPeaksRuntime(async () => {
    attempts += 1;
    if (attempts <= 8) return { ok: false, status: 429 };
    return { ok: true, status: 200, json: async () => peakPayload(0.4) };
  }, {
    setTimeout(callback, delay) {
      delays.push(delay);
      callback();
      return delays.length;
    },
  });

  const peaks = await context.loadSavedLoopWaveformPeaks('fifth-loop', () => true);

  assert.equal(peaks?.left[0], 0.4, 'four builds ahead of it must not leave a displayed loop blank');
  assert.deepEqual(delays, [50, 100, 200, 400, 800, 2000, 2000, 2000]);
});

test('a busy saved-loop wait ends once no caller still shows that loop', async () => {
  let attempts = 0;
  let shownInList = true;
  let shownInEditor = true;
  const context = loadPeaksRuntime(async () => {
    attempts += 1;
    if (attempts === 7) shownInList = false;
    if (attempts === 10) shownInEditor = false;
    return { ok: false, status: 429 };
  }, {
    setTimeout(callback) {
      queueMicrotask(callback);
      return 1;
    },
  });

  const list = context.loadSavedLoopWaveformPeaks('shared-loop', () => shownInList);
  const editor = context.loadSavedLoopWaveformPeaks('shared-loop', () => shownInEditor);

  assert.deepEqual(await Promise.all([list, editor]), [null, null]);
  assert.equal(attempts, 10, 'the shared wait lasts as long as any caller shows the loop, and no longer');
});

test('the current track keeps waiting out a long busy build instead of dropping its waveform', async () => {
  let attempts = 0;
  const delays = [];
  const context = loadPeaksRuntime(async () => {
    attempts += 1;
    if (attempts <= 12) return { ok: false, status: 429 };
    return { ok: true, status: 200, json: async () => peakPayload(0.5, 720) };
  }, {
    setTimeout(callback, delay) {
      delays.push(delay);
      callback();
      return delays.length;
    },
  });

  const peaks = await context.loadWaveformPeaks('C:/Music/long-build-elsewhere.flac', 720, 7);

  assert.equal(peaks?.left[0], 0.5, 'another track\'s slow build must not cost this track its waveform');
  assert.equal(attempts, 13);
  assert.deepEqual(delays, [50, 100, 200, 400, 800, 2000, 2000, 2000, 2000, 2000, 2000, 2000]);
});

test('a busy wait ends as soon as the track changes', async () => {
  let attempts = 0;
  const context = loadPeaksRuntime(async () => {
    attempts += 1;
    if (attempts === 8) context.state.player.streaming.generation = 8;
    return { ok: false, status: 429 };
  }, {
    setTimeout(callback) {
      callback();
      return 1;
    },
  });

  assert.equal(await context.loadWaveformPeaks('C:/Music/skipped.flac', 720, 7), null);
  assert.equal(attempts, 8, 'no further request once the player moved to another track');
});

test('non-ok, invalid, and rejected requests are evicted so the same identity can retry', async (t) => {
  const failures = [
    { name: 'non-ok response', response: { ok: false } },
    { name: 'invalid payload', response: { ok: true, json: async () => ({ sampleCount: 280 }) } },
    { name: 'rejected request', error: new Error('temporary admission failure') },
  ];

  for (const failure of failures) {
    await t.test(failure.name, async () => {
      let attempts = 0;
      const context = loadPeaksRuntime(async () => {
        attempts += 1;
        if (attempts === 1) {
          if (failure.error) throw failure.error;
          return failure.response;
        }
        return { ok: true, json: async () => peakPayload(0.625) };
      });

      assert.equal(await context.loadWaveformPeaks('C:/Music/retry.flac', 280, 7), null);
      assert.equal((await context.loadWaveformPeaks('C:/Music/retry.flac', 280, 7)).left[0], 0.625);
      assert.equal(attempts, 2, 'an optional transient failure must not poison the identity cache');
    });
  }
});

test('only the playing song asks the server for current priority', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url) => {
    requests.push(new URL(String(url), 'http://album-haven.test'));
    return { ok: true, json: async () => peakPayload(0.5, 720) };
  });

  await context.loadWaveformPeaks('C:/Music/playing.flac', 720, 7, { current: true });
  await context.loadWaveformPeaks('C:/Music/queued-next.flac', 720, 7);

  assert.equal(requests[0].searchParams.get('priority'), 'current');
  assert.equal(requests[1].searchParams.has('priority'), false, 'a prefetch must yield on the server');
});

function streamedResponse(lines, splitAt = 37) {
  const bytes = new TextEncoder().encode(lines.map((line) => `${JSON.stringify(line)}\n`).join(''));
  const pieces = [];
  for (let index = 0; index < bytes.length; index += splitAt) pieces.push(bytes.slice(index, index + splitAt));
  return {
    ok: true,
    status: 200,
    headers: { get: (name) => (name.toLowerCase() === 'content-type' ? 'application/x-ndjson' : null) },
    body: {
      getReader: () => ({
        read: async () => (pieces.length
          ? { value: pieces.shift(), done: false }
          : { value: undefined, done: true }),
      }),
    },
  };
}

test('the playing song draws its waveform as it streams in, then keeps the complete one', async () => {
  const requests = [];
  const drawn = [];
  const context = loadPeaksRuntime(async (url) => {
    requests.push(new URL(String(url), 'http://album-haven.test'));
    return streamedResponse([
      { ...peakPayload(0.25, 720), complete: false },
      { ...peakPayload(0.5, 720), complete: false },
      { ...peakPayload(0.75, 720), complete: true },
    ]);
  });
  context.state.player.current = { path: 'C:/Music/playing.mp3' };
  context.state.player.waveform.compactPeaks = null;
  context.updateWaveformAppearance = async () => {
    drawn.push(context.state.player.waveform.compactPeaks.data.left[0]);
  };

  const peaks = await context.loadWaveformPeaks('C:/Music/playing.mp3', 720, 7, { current: true });

  assert.equal(requests[0].searchParams.get('progressive'), '1');
  assert.deepEqual(drawn, [0.25, 0.5], 'each partial waveform is drawn as it arrives');
  assert.equal(context.state.player.waveform.compactPeaks.partial, true);
  assert.equal(peaks.left[0], 0.75, 'the complete waveform is the result');
});

test('a streamed busy answer is retried like a 429', async () => {
  let attempts = 0;
  const context = loadPeaksRuntime(async () => {
    attempts += 1;
    return attempts === 1
      ? streamedResponse([{ error: 'waveform peak build was stopped' }])
      : { ok: true, status: 200, json: async () => peakPayload(0.5, 720) };
  }, {
    setTimeout(callback) {
      callback();
      return 1;
    },
  });
  context.state.player.current = { path: 'C:/Music/playing.mp3' };

  const peaks = await context.loadWaveformPeaks('C:/Music/playing.mp3', 720, 7, { current: true });

  assert.equal(attempts, 2);
  assert.equal(peaks.left[0], 0.5);
});

test('a partial waveform never replaces a finished one or shows for another song', async () => {
  const finished = { sampleCount: 720, left: [1], right: [1] };
  const context = loadPeaksRuntime(async () => streamedResponse([
    { ...peakPayload(0.25, 720), complete: false },
    { ...peakPayload(0.75, 720), complete: true },
  ]));
  context.updateWaveformAppearance = async () => {};
  context.state.player.current = { path: 'C:/Music/seeked.mp3' };
  context.state.player.waveform.compactPeaks = { path: 'C:/Music/seeked.mp3', generation: 6, data: finished };

  await context.loadWaveformPeaks('C:/Music/seeked.mp3', 720, 7, { current: true });
  assert.equal(context.state.player.waveform.compactPeaks.data, finished);

  context.state.player.current = { path: 'C:/Music/skipped-to.mp3' };
  context.state.player.waveform.compactPeaks = null;
  await context.loadWaveformPeaks('C:/Music/earlier.mp3', 720, 7, { current: true });
  assert.equal(context.state.player.waveform.compactPeaks, null);
});

test('a prefetch still building is replaced at current priority once its song plays', async () => {
  const pending = [];
  const context = loadPeaksRuntime((url, options) => new Promise((resolve) => {
    pending.push({ url: new URL(String(url), 'http://album-haven.test'), options, resolve });
  }));

  const prefetch = context.loadWaveformPeaks('C:/Music/next.flac', 720, 7);
  const repeatedPrefetch = context.loadWaveformPeaks('C:/Music/next.flac', 720, 7);
  assert.equal(pending.length, 1, 'a repeated prefetch shares the request in flight');
  const playing = context.loadWaveformPeaks('C:/Music/next.flac', 720, 7, { current: true });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(pending.length, 2);
  assert.equal(pending[0].options.signal.aborted, true, 'the low-priority request is withdrawn');
  assert.equal(pending[1].url.searchParams.get('priority'), 'current');
  assert.equal(pending[1].options.signal.aborted, false);
  pending[0].resolve({ ok: true, json: async () => peakPayload(0.125, 720) });
  pending[1].resolve({ ok: true, json: async () => peakPayload(0.75, 720) });

  assert.equal(await prefetch, null);
  assert.equal(await repeatedPrefetch, null);
  assert.equal((await playing).left[0], 0.75);
  assert.equal(
    (await context.loadWaveformPeaks('C:/Music/next.flac', 720, 7, { current: true })).left[0],
    0.75,
  );
  assert.equal(pending.length, 2, 'the current peaks stay cached');
});

test('a generation change aborts every request of the previous generation', async () => {
  const pending = [];
  const context = loadPeaksRuntime((url, options) => new Promise((resolve) => {
    pending.push({ options, resolve });
  }));

  void context.loadWaveformPeaks('C:/Music/playing.flac', 720, 7, { current: true });
  void context.loadWaveformPeaks('C:/Music/next.flac', 720, 7);
  context.state.player.streaming.generation = 8;
  void context.loadWaveformPeaks('C:/Music/new.flac', 720, 8, { current: true });

  assert.deepEqual(pending.map(({ options }) => options.signal.aborted), [true, true, false]);
});

test('boundary promotion upgrades the incoming prefetch to current priority', async () => {
  const pending = [];
  const context = loadPeaksRuntime((url, options) => new Promise((resolve) => {
    pending.push({ url: new URL(String(url), 'http://album-haven.test'), options, resolve });
  }));
  context.state.player.waveform.compactPeaks = null;

  const prefetch = context.loadWaveformPeaks('C:/Music/incoming.flac', 720, 7);
  const promotion = context.promoteWaveformPeaks(
    'C:/Music/outgoing.flac',
    'C:/Music/incoming.flac',
    7,
  );
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(pending.length, 2);
  assert.equal(pending[0].options.signal.aborted, true);
  assert.equal(pending[1].url.searchParams.get('priority'), 'current');
  pending[0].resolve({ ok: true, json: async () => peakPayload(0.125, 720) });
  pending[1].resolve({ ok: true, json: async () => peakPayload(0.625, 720) });
  const promoted = await promotion;

  assert.equal(await prefetch, null);
  assert.equal(promoted.left[0], 0.625);
  assert.equal(context.state.player.waveform.compactPeaks.path, 'C:/Music/incoming.flac');
  assert.equal(context.state.player.waveform.compactPeaks.data, promoted);
});

test('boundary promotion publishes prefetched current peaks and evicts the completed source', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url) => {
    requests.push(String(url));
    return { ok: true, json: async () => peakPayload(requests.length / 10, 720) };
  });
  context.state.player.waveform.compactPeaks = null;

  await context.loadWaveformPeaks('C:/Music/outgoing.flac', 720, 7);
  await context.loadWaveformPeaks('C:/Music/incoming.flac', 720, 7);
  const promoted = await context.promoteWaveformPeaks(
    'C:/Music/outgoing.flac',
    'C:/Music/incoming.flac',
    7,
  );

  assert.equal(promoted.left[0], 0.2);
  assert.equal(context.state.player.waveform.compactPeaks.path, 'C:/Music/incoming.flac');
  assert.equal(context.state.player.waveform.compactPeaks.generation, 7);
  assert.equal(context.state.player.waveform.compactPeaks.data, promoted);
  await context.loadWaveformPeaks('C:/Music/incoming.flac', 720, 7);
  assert.equal(requests.length, 2, 'the promoted current peaks remain cached');
  await context.loadWaveformPeaks('C:/Music/outgoing.flac', 720, 7);
  assert.equal(requests.length, 3, 'the completed source is evicted at promotion');
  await context.loadWaveformPeaks('C:/Music/next.flac', 720, 7);
  await context.loadWaveformPeaks('C:/Music/incoming.flac', 720, 7);
  assert.equal(requests.length, 4, 'the cache remains bounded to promoted current plus next');
});

test('boundary promotion retries a cancelled incoming preload with a fresh controller and publishes it', async () => {
  const pending = [];
  const context = loadPeaksRuntime((url, options) => new Promise((resolve) => {
    pending.push({ url: String(url), options, resolve });
  }));
  context.state.player.waveform.compactPeaks = null;

  const cancelledPreload = context.loadWaveformPeaks('C:/Music/incoming.flac', 720, 7);
  assert.equal(pending.length, 1);
  context.cancelWaveformPeakLoads(7);
  assert.equal(pending[0].options.signal.aborted, true);
  pending[0].resolve({ ok: true, json: async () => peakPayload(0.125, 720) });
  assert.equal(await cancelledPreload, null);

  const promotion = context.promoteWaveformPeaks(
    'C:/Music/outgoing.flac',
    'C:/Music/incoming.flac',
    7,
  );

  assert.equal(pending.length, 2, 'promotion must retry the now-current missing identity once');
  assert.equal(pending[1].options.signal.aborted, false);
  pending[1].resolve({ ok: true, json: async () => peakPayload(0.75, 720) });
  const promoted = await promotion;

  assert.equal(promoted.left[0], 0.75);
  assert.equal(context.state.player.waveform.compactPeaks.path, 'C:/Music/incoming.flac');
  assert.equal(context.state.player.waveform.compactPeaks.generation, 7);
  assert.equal(context.state.player.waveform.compactPeaks.data, promoted);
});

test('stale boundary promotion does not retry or abort the active generation controller', async () => {
  const requests = [];
  const pending = [];
  const context = loadPeaksRuntime((url, options) => {
    requests.push({ url: String(url), options });
    if (requests.length > 2) {
      return Promise.resolve({ ok: true, json: async () => peakPayload(0.875) });
    }
    return new Promise((resolve) => pending.push({ options, resolve }));
  });

  const cancelledPreload = context.loadWaveformPeaks('C:/Music/incoming.flac', 280, 7);
  context.cancelWaveformPeakLoads(7);
  pending[0].resolve({ ok: true, json: async () => peakPayload(0.125) });
  assert.equal(await cancelledPreload, null);

  context.state.player.streaming.generation = 8;
  const activeGenerationLoad = context.loadWaveformPeaks('C:/Music/current.flac', 280, 8);
  assert.equal(requests.length, 2);
  assert.equal(pending[1].options.signal.aborted, false);

  const stalePromotion = await context.promoteWaveformPeaks(
    'C:/Music/outgoing.flac',
    'C:/Music/incoming.flac',
    7,
  );

  assert.equal(stalePromotion, null);
  assert.equal(requests.length, 2, 'stale promotion must not launch an old-generation recovery');
  assert.equal(pending[1].options.signal.aborted, false);
  pending[1].resolve({ ok: true, json: async () => peakPayload(0.5) });
  assert.equal((await activeGenerationLoad).left[0], 0.5);
});

test('pressing Play asks for nothing until the playing generation takes its request over', async () => {
  const requests = [];
  const context = loadPeaksRuntime(async (url, options) => {
    requests.push({ url: String(url), options });
    return { ok: true, json: async () => peakPayload(0.5, 720) };
  });
  const track = 'C:/Music/Album/first-after-sign-in.flac';

  context.startSelectedTrackWaveformPeaks(track);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(requests.length, 0, 'the song is still starting: the server answers its open first');

  context.state.player.streaming.generation = 8;
  const peaks = await context.loadWaveformPeaks(track, 720, 8, { current: true });

  assert.equal(requests.length, 1, 'the playing generation asks once, for the pressed request');
  assert.match(requests[0].url, /priority=current/);
  assert.match(requests[0].url, /progressive=1/);
  assert.equal(peaks.left[0], 0.5);
});

test('pressing Play on another song drops the previous Play request before it is asked', async () => {
  const requests = [];
  const context = loadPeaksRuntime((url, options) => {
    requests.push({ url: String(url), options });
    return new Promise(() => {});
  });

  context.startSelectedTrackWaveformPeaks('C:/Music/Album/01.flac');
  context.startSelectedTrackWaveformPeaks('C:/Music/Album/01.flac');
  context.startSelectedTrackWaveformPeaks('C:/Music/Album/02.flac');
  void context.loadWaveformPeaks('C:/Music/Album/02.flac', 720, 0, { current: true });
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(requests.map(({ url }) => new URL(url, 'http://test').searchParams.get('path')), ['C:/Music/Album/02.flac']);
  assert.equal(requests[0].options.signal.aborted, false);
});

// The server's two answers for a song no waveform can be drawn for (a VBR MP3 without a Xing header, whose
// decoder output passes its bound): 422, or once a stream has begun a last line with neither peaks nor `error`.
test('a song the server can draw no waveform for is asked once and shows no peaks', async () => {
  const unavailable = [
    () => ({ ok: false, status: 422, json: async () => ({ error: 'Waveform unavailable' }) }),
    () => streamedResponse([{ ...peakPayload(0.25, 720), complete: false }, { unavailable: true }]),
  ];
  for (const answer of unavailable) {
    let attempts = 0;
    const context = loadPeaksRuntime(async () => {
      attempts += 1;
      return answer();
    }, {
      setTimeout(callback) {
        callback();
        return 1;
      },
    });
    context.state.player.current = { path: 'C:/Music/headerless-vbr.mp3' };
    context.updateWaveformAppearance = async () => {};

    assert.equal(await context.loadWaveformPeaks('C:/Music/headerless-vbr.mp3', 720, 7, { current: true }), null);
    assert.equal(attempts, 1, 'no waveform is an answer, not a busy server: it is not asked again');
  }
});
