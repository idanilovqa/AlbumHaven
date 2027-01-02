(() => {
  const root = document.querySelector('[data-startup-progress]');
  if (!root) return;
  const bar = root.querySelector('[role="progressbar"]');
  const meter = root.querySelector('[data-startup-meter]');
  const percentLabel = root.querySelector('[data-startup-percent]');
  const error = root.querySelector('[data-startup-error]');
  const heading = root.querySelector('[data-startup-heading]');
  const previousInert = new Map();
  // A load always starts with only the bar (owner 2026-12-05): a failure message kept by an earlier load, or by
  // a saved copy of the page, never shows beside a running bar.
  const showOnlyTheBar = () => {
    if (error) error.hidden = true;
    if (heading) heading.hidden = false;
    if (meter) meter.hidden = false;
  };
  showOnlyTheBar();
  // A load that keeps progressing, or whose server keeps answering however slowly, shows only the bar
  // (owner 2026-12-06: "no reload or unable to read library messages when progress bar is normally
  // loading"). A failure message shows only under the app's reachability rule
  // (pending-projection-fetch.js): the device offline, or the server refused, a gateway failure, or no
  // answer for NO_ANSWER_MS confirmed by a second check. A failed step on an answering server is asked
  // again, after a wait that grows to RETRY_MAX_MS; a step with no progress for NO_ANSWER_MS checks the
  // server the same way. Once the server answers again, the failed step is asked again.
  const NO_ANSWER_MS = 10000;
  const CONFIRM_CHECK_MS = 2000;
  const CONFIRM_GAP_MS = 750;
  const RETRY_FIRST_MS = 2000;
  const RETRY_MAX_MS = 30000;
  // A report that the app's code failed to run is believed only once the load then makes no progress
  // for two liveness windows, each ending with the server answering (owner 2026-12-09: a load that goes
  // on, and a server restarting, never show "Unable to load the library").
  const BROKEN_STALL_MS = 2 * NO_ANSWER_MS;
  // The app itself can't load (owner 2026-12-22): "Can't connect to the server" with Retry, the words of
  // the Android app's own screen (RecoveryPanel). Offline names the device's network as the reason.
  const failures = {
    offline: {
      title: "Can't connect to the server",
      message: "You're offline. Album Haven opens on its own as soon as you're connected again.",
      action: 'Retry',
    },
    server: {
      title: "Can't connect to the server",
      message: 'Album Haven opens on its own as soon as it can.',
      action: 'Retry',
    },
    broken: { title: 'Just a sec', message: 'Unable to load the library. Reload and try again.', action: 'Reload' },
  };
  // Timers come from the page (absent in a bare script host, where nothing is scheduled).
  const setTimer = (task, ms) => (typeof window.setTimeout === 'function' ? window.setTimeout(task, ms) : 0);
  const clearTimer = (id) => { if (id && typeof window.clearTimeout === 'function') window.clearTimeout(id); };
  const reloadPage = () => window.location.reload();
  const isOffline = () => window.navigator?.onLine === false;
  const wait = ms => new Promise((resolve) => { if (!setTimer(resolve, ms)) resolve(); });
  // The check on its way, and whether Retry asked for a fresh one in its place.
  let activeCheck = null;
  let askedAgain = false;
  const checkServer = async (limitMs) => {
    if (isOffline()) return 'down';
    if (typeof window.fetch !== 'function') return 'reachable';
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    activeCheck = controller;
    let timedOut = false;
    const giveUp = setTimer(() => { timedOut = true; controller?.abort(); }, limitMs);
    try {
      const response = await window.fetch('/health', {
        cache: 'no-store', headers: { Accept: 'application/json' }, signal: controller?.signal,
      });
      const status = response?.status;
      const gateway = status === 502 || status === 504 || (status >= 520 && status <= 530)
        || (status === 503 && /^text\//i.test(response.headers?.get?.('Content-Type') || ''));
      return gateway ? 'down' : 'reachable';
    } catch (_error) {
      return timedOut ? 'silent' : 'down';
    } finally {
      activeCheck = null;
      clearTimer(giveUp);
    }
  };
  const serverUnreachable = async () => {
    askedAgain = false;
    for (let check = 0; check < 2; check += 1) {
      if (check > 0) await wait(CONFIRM_GAP_MS);
      if (await checkServer(check === 0 ? NO_ANSWER_MS : CONFIRM_CHECK_MS) === 'reachable') return false;
      if (askedAgain) {
        askedAgain = false;
        check = -1;
      }
    }
    return true;
  };
  // failure: '' while only the bar shows, else the key of the message showing.
  let failure = '';
  let pendingRetry = null;
  let retryDelayMs = 0;
  let retryTimer = 0;
  let livenessTimer = 0;
  let lastProgressAt = 0;
  let checking = false;
  let brokenReported = false;
  let retryPressed = false;
  // The pressed record's turn, while it lasts.
  let recordTurn = null;
  // Offline and an unreachable server resume by themselves once it answers; Retry only asks sooner.
  // A broken load does not, so it offers Reload.
  const showFailure = (kind) => {
    failure = kind;
    const words = failures[kind];
    root.querySelector('[data-startup-error-title]').textContent = words.title;
    root.querySelector('[data-startup-error-message]').textContent = words.message;
    root.querySelector('[data-startup-retry-label]').textContent = words.action;
    heading.hidden = true;
    error.hidden = false;
    meter.hidden = true;
    // Its button is the only way on, or was just pressed and hidden while the server was asked.
    if (kind === 'broken' || retryPressed) root.querySelector('[data-startup-retry]').focus();
    retryPressed = false;
  };
  // One turn of the record as the answer to a press. It is as long as a refused server takes to be confirmed,
  // so that message comes without the bar showing in between.
  const turnRecord = () => {
    const record = root.querySelector('[data-startup-retry] .ui-icon--record');
    if (reducedMotion || !record?.animate) return;
    recordTurn = record.animate(
      [{ rotate: '0deg' }, { scale: 1.2, offset: 0.25 }, { scale: 1.2, offset: 0.75 }, { rotate: '360deg' }],
      { duration: 900, easing: 'ease-in-out' },
    ).finished.catch(() => {}).then(() => { recordTurn = null; });
  };
  const showTheBarAfterTheTurn = () => {
    if (!recordTurn) { showOnlyTheBar(); return; }
    // Unless the answer, a message again, came first.
    void recordTurn.then(() => { if (!failure || retryPressed) showOnlyTheBar(); });
  };
  const runRetry = () => {
    clearTimer(retryTimer);
    retryTimer = 0;
    const retry = pendingRetry;
    pendingRetry = null;
    if (completed) return;
    lastProgressAt = Date.now();
    if (retry) retry();
    else reloadPage();
  };
  const recover = () => {
    if (!failure || failure === 'broken' || completed) return;
    failure = '';
    retryPressed = false;
    showTheBarAfterTheTurn();
    retryDelayMs = 0;
    runRetry();
  };
  // Decides what a failed step, or a step with no progress, means: offline or a confirmed unreachable
  // server shows its message; an answering server keeps the bar and asks the step again.
  const judge = async () => {
    if (checking || completed) return;
    if (isOffline()) { showFailure('offline'); return; }
    checking = true;
    let unreachable = false;
    try {
      unreachable = await serverUnreachable();
    } finally {
      checking = false;
    }
    if (completed) return;
    if (isOffline()) showFailure('offline');
    else if (unreachable) showFailure('server');
    else if (failure) recover();
    else if (brokenReported) {
      if (Date.now() - lastProgressAt >= BROKEN_STALL_MS) showFailure('broken');
    } else if (pendingRetry && !retryTimer) {
      retryDelayMs = Math.min(RETRY_MAX_MS, retryDelayMs ? retryDelayMs * 2 : RETRY_FIRST_MS);
      retryTimer = setTimer(runRetry, retryDelayMs);
    }
  };
  // Asks the server now, in place of a check already on its way.
  const askAtOnce = () => {
    if (!checking) {
      void judge();
      return;
    }
    askedAgain = true;
    activeCheck?.abort();
  };
  // Retry asks the server at once; the record's turn, then the bar, answer the press. The page is never loaded
  // again while the server is silent; the failed step goes on once it answers (recover).
  const retryNow = async () => {
    if (!failure || recordTurn) return;
    turnRecord();
    if (failure === 'broken') {
      reloadPage();
      return;
    }
    retryPressed = true;
    showTheBarAfterTheTurn();
    if (isOffline()) await wait(CONFIRM_GAP_MS);
    if (failure) askAtOnce();
  };
  const watchLiveness = () => {
    clearTimer(livenessTimer);
    livenessTimer = 0;
    if (completed || root.hidden) return;
    livenessTimer = setTimer(() => {
      livenessTimer = 0;
      if (completed || root.hidden) return;
      if (failure || Date.now() - lastProgressAt >= NO_ANSWER_MS) {
        void judge().finally(watchLiveness);
      } else {
        watchLiveness();
      }
    }, NO_ANSWER_MS);
  };
  // The network being back says nothing about the server: the load goes on once it answers.
  window.addEventListener('online', () => { if (failure === 'offline') askAtOnce(); });
  let completed = false;
  let percent = 0;
  let targetPercent = 0;
  let animationFrame = 0;
  let animationStartedAt = null;
  let animationStartPercent = 0;
  let driftStartedAt = null;
  let completionRenderedAt = null;
  let lastFrameTime = 0;
  const animationDurationMs = 700;
  const driftIntervalMs = 500;
  const completionHoldMs = 200;
  const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true;
  // A page the device copy answered (instant return, app-copy-worker.js) is the saved app shown at
  // once: it finishes without the bar's closing ease, as reduced motion does.
  const fromDeviceCopy = document.querySelector('meta[name="album-haven-app-copy"]')?.getAttribute?.('content') === 'cache';
  const markFirstVisibleFeedback = () => {
    const queue = Array.isArray(window.__ALBUM_HAVEN_STARTUP_MARKS__)
      ? window.__ALBUM_HAVEN_STARTUP_MARKS__
      : [];
    if (queue.some((entry) => entry?.name === 'startup_ui_feedback_visible')) return;
    queue.push({
      name: 'startup_ui_feedback_visible',
      atMs: Number(window.performance?.now?.() ?? Date.now()),
      detail: {},
    });
    window.__ALBUM_HAVEN_STARTUP_MARKS__ = queue;
  };
  const releasePage = () => {
    previousInert.forEach((value, element) => { element.inert = value; });
    previousInert.clear();
  };
  const hide = () => {
    root.hidden = true;
    delete root.dataset.startupFinishing;
    releasePage();
  };
  const render = value => {
    percent = value;
    const roundedPercent = Math.round(value);
    bar.setAttribute('aria-valuenow', String(roundedPercent));
    root.querySelector('.progress-fill').style.width = `${value.toFixed(3)}%`;
    percentLabel.textContent = `${roundedPercent}%`;
  };
  const finishHide = () => window.requestAnimationFrame(() => window.requestAnimationFrame(hide));
  const animate = timestamp => {
    animationFrame = 0;
    const frameTime = Number.isFinite(timestamp) ? timestamp : lastFrameTime + animationDurationMs;
    lastFrameTime = frameTime;
    if (animationStartedAt === null) animationStartedAt = frameTime;
    if (percent < targetPercent) {
      const elapsed = Math.min(1, (frameTime - animationStartedAt) / animationDurationMs);
      const eased = 1 - ((1 - elapsed) ** 3);
      render(animationStartPercent + ((targetPercent - animationStartPercent) * eased));
    }
    if (!completed && targetPercent >= 50 && targetPercent < 95) {
      if (driftStartedAt === null) driftStartedAt = frameTime;
      const increments = Math.floor((frameTime - driftStartedAt) / driftIntervalMs);
      if (increments > 0) {
        targetPercent = Math.min(95, targetPercent + increments);
        animationStartPercent = percent;
        animationStartedAt = frameTime;
        driftStartedAt += increments * driftIntervalMs;
      }
    }
    if (percent < targetPercent || (!completed && targetPercent < 95)) {
      animationFrame = window.requestAnimationFrame(animate);
    } else if (completed && percent === 100) {
      if (completionRenderedAt === null) completionRenderedAt = frameTime;
      if (frameTime - completionRenderedAt < completionHoldMs) {
        animationFrame = window.requestAnimationFrame(animate);
      } else {
        finishHide();
      }
    }
  };
  const show = value => {
    const next = Math.max(0, Math.min(100, Math.round(Number(value) || 0)));
    if (completed || next < targetPercent) return;
    targetPercent = next;
    animationStartPercent = percent;
    animationStartedAt = null;
    driftStartedAt = null;
    root.hidden = false;
    failure = '';
    retryPressed = false;
    brokenReported = false;
    showOnlyTheBar();
    lastProgressAt = Date.now();
    if (!livenessTimer) watchLiveness();
    markFirstVisibleFeedback();
    for (const element of document.body.children) {
      if (element === root) continue;
      if (!previousInert.has(element)) previousInert.set(element, element.inert);
      element.inert = true;
    }
    if (reducedMotion) {
      render(next);
      return;
    }
    if (!animationFrame) animationFrame = window.requestAnimationFrame(animate);
  };
  window.AlbumHavenStartupProgress = {
    show,
    finish() {
      if (completed) return;
      completed = true;
      failure = '';
      brokenReported = false;
      showOnlyTheBar();
      clearTimer(retryTimer);
      clearTimer(livenessTimer);
      retryTimer = 0;
      livenessTimer = 0;
      pendingRetry = null;
      targetPercent = 100;
      animationStartPercent = percent;
      animationStartedAt = null;
      driftStartedAt = null;
      completionRenderedAt = null;
      lastFrameTime = 0;
      // The app is ready: the page takes input now; the bar finishes on top without blocking it.
      root.dataset.startupFinishing = '';
      releasePage();
      if (reducedMotion || fromDeviceCopy) {
        if (animationFrame) window.cancelAnimationFrame(animationFrame);
        animationFrame = 0;
        render(100);
        finishHide();
      } else if (!animationFrame) {
        animationFrame = window.requestAnimationFrame(animate);
      }
    },
    // A loading step failed. `retry` asks it again (default: reload the page); `serverUnreachable` says
    // the step's own request already confirmed the server unreachable; `broken` reports that the app's
    // code may not have run: only the bar shows until the load stalls for BROKEN_STALL_MS on an
    // answering server, and any later progress clears it. Returns once the outcome is decided.
    fail({ retry = null, serverUnreachable: confirmed = false, broken = false } = {}) {
      if (completed || root.hidden) return Promise.resolve();
      if (broken) {
        brokenReported = true;
        if (!livenessTimer) watchLiveness();
        return Promise.resolve();
      }
      if (typeof retry === 'function') pendingRetry = retry;
      if (isOffline()) {
        showFailure('offline');
        return Promise.resolve();
      }
      if (confirmed) {
        showFailure('server');
        return Promise.resolve();
      }
      return judge();
    },
    reset() {
      completed = false; targetPercent = 0;
      failure = ''; pendingRetry = null; retryDelayMs = 0; brokenReported = false; retryPressed = false;
      clearTimer(retryTimer);
      clearTimer(livenessTimer);
      retryTimer = 0;
      livenessTimer = 0;
      if (animationFrame) window.cancelAnimationFrame(animationFrame);
      animationFrame = 0;
      animationStartedAt = null;
      animationStartPercent = 0;
      driftStartedAt = null;
      completionRenderedAt = null;
      lastFrameTime = 0;
      render(0); showOnlyTheBar(); hide();
    },
  };
  root.querySelector('[data-startup-retry]').addEventListener('click', () => { void retryNow(); });
  // The app's script not arriving is a failed step (asked again by reloading); any other script error
  // is not a loading failure and leaves the bar running (owner 2026-12-06).
  document.addEventListener('error', event => {
    if (event.target?.tagName === 'SCRIPT' && /(?:runtime-bundle|app)\.js(?:[?]|$)/.test(event.target.src || '')) {
      void window.AlbumHavenStartupProgress.fail();
    }
  }, true);
  // The server paints the document's starting stage (sign-in 0, app 50), so the
  // first frame already shows it and progress only moves forward from there.
  const initialPercent = Number(root.dataset.startupProgress) || 0;
  if (initialPercent > 0) {
    targetPercent = initialPercent;
    render(initialPercent);
    show(initialPercent);
  }
})();
