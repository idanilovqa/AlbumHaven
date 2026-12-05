(() => {
  const root = document.querySelector('[data-startup-progress]');
  if (!root) return;
  const bar = root.querySelector('[role="progressbar"]');
  const meter = root.querySelector('[data-startup-meter]');
  const percentLabel = root.querySelector('[data-startup-percent]');
  const error = root.querySelector('[data-startup-error]');
  const previousInert = new Map();
  // A load always starts with only the bar (owner 2026-12-05): a failure message kept by an earlier load, or by
  // a saved copy of the page, never shows beside a running bar.
  const showOnlyTheBar = () => {
    if (error) error.hidden = true;
    if (meter) meter.hidden = false;
  };
  showOnlyTheBar();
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
    showOnlyTheBar();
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
    fail() {
      if (completed || root.hidden) return;
      completed = true;
      error.hidden = false;
      meter.hidden = true;
      root.querySelector('[data-startup-retry]').focus();
    },
    reset() {
      completed = false; targetPercent = 0;
      if (animationFrame) window.cancelAnimationFrame(animationFrame);
      animationFrame = 0;
      animationStartedAt = null;
      animationStartPercent = 0;
      driftStartedAt = null;
      completionRenderedAt = null;
      lastFrameTime = 0;
      render(0); error.hidden = true; meter.hidden = false; hide();
    },
  };
  root.querySelector('[data-startup-retry]').addEventListener('click', () => window.location.reload());
  document.addEventListener('error', event => {
    if (event.target?.tagName === 'SCRIPT' && /(?:runtime-bundle|app)\.js(?:[?]|$)/.test(event.target.src || '')) {
      window.AlbumHavenStartupProgress.fail();
    }
  }, true);
  window.addEventListener('error', () => window.AlbumHavenStartupProgress.fail());
  // The server paints the document's starting stage (sign-in 0, app 50), so the
  // first frame already shows it and progress only moves forward from there.
  const initialPercent = Number(root.dataset.startupProgress) || 0;
  if (initialPercent > 0) {
    targetPercent = initialPercent;
    render(initialPercent);
    show(initialPercent);
  }
})();
