// A two-finger pinch on a phone's track table (Album Details, Loose Tracks) resizes every track table
// continuously, from today's size up to 1.6× (owner, 2026-12-06); titles end in an ellipsis as they grow.
// The size is one custom property on the document that the table's CSS zooms by, so a pinch frame writes
// one style and reads the position of the row under the fingers, whatever the table's length.
const ALBUM_TRACK_TABLE_SCALE_MAX = 1.6;

function clampAlbumTrackTableScale(value) {
  const scale = Number(value);
  return Number.isFinite(scale) ? Math.min(ALBUM_TRACK_TABLE_SCALE_MAX, Math.max(1, scale)) : 1;
}

function readAlbumTrackTableScale() {
  return clampAlbumTrackTableScale(Number(window.AlbumHavenDevicePreferences?.read('trackTableScalePercent', 100)) / 100);
}

function applyAlbumTrackTableScale(scale) {
  document.documentElement.style.setProperty('--album-track-table-scale', String(clampAlbumTrackTableScale(scale)));
}

function initAlbumTrackTableScale() {
  const outlet = document.getElementById('mobile-page-outlet');
  if (!outlet || outlet.dataset.trackTableScaleBound === 'true') return;
  outlet.dataset.trackTableScaleBound = 'true';
  applyAlbumTrackTableScale(readAlbumTrackTableScale());
  let gesture = null, frame = 0, suppressClickUntil = 0;
  const distance = touches => Math.hypot(touches[0].clientX - touches[1].clientX, touches[0].clientY - touches[1].clientY);
  const midpointY = touches => (touches[0].clientY + touches[1].clientY) / 2;
  // Keeps the row the pinch started on under the fingers while it grows or shrinks.
  const render = () => {
    frame = 0;
    if (!gesture) return;
    applyAlbumTrackTableScale(gesture.scale);
    const box = gesture.anchor.getBoundingClientRect();
    outlet.scrollTop += box.top - (gesture.y - gesture.anchorFraction * box.height);
  };
  const finish = (cancelled = false) => {
    const completed = gesture;
    if (!completed) return;
    gesture = null;
    cancelAnimationFrame(frame);
    frame = 0;
    suppressClickUntil = Date.now() + 450;
    const scale = cancelled ? completed.startScale : completed.scale;
    applyAlbumTrackTableScale(scale);
    if (!cancelled && scale !== completed.startScale) {
      window.AlbumHavenDevicePreferences?.write('trackTableScalePercent', Math.round(scale * 100));
    }
  };
  outlet.addEventListener('touchstart', event => {
    if (gesture) {
      if (event.touches.length !== 2) finish(true);
      return;
    }
    if (event.touches.length !== 2 || !usesMobilePageLayout()) return;
    const anchor = event.target?.closest?.('.album-track-table__row, .album-track-table');
    const span = distance(event.touches);
    if (!anchor || span < 24) return;
    const box = anchor.getBoundingClientRect();
    const y = midpointY(event.touches);
    const startScale = readAlbumTrackTableScale();
    gesture = { anchor, span, startScale, scale: startScale, y,
      anchorFraction: box.height ? Math.min(1, Math.max(0, (y - box.top) / box.height)) : 0 };
    if (event.cancelable) event.preventDefault();
  }, { passive: false });
  outlet.addEventListener('touchmove', event => {
    if (!gesture) return;
    if (event.touches.length !== 2) { finish(true); return; }
    if (event.cancelable) event.preventDefault();
    gesture.scale = clampAlbumTrackTableScale(gesture.startScale * (distance(event.touches) / gesture.span));
    gesture.y = midpointY(event.touches);
    if (!frame) frame = requestAnimationFrame(render);
  }, { passive: false });
  outlet.addEventListener('touchend', event => { if (event.touches.length < 2) finish(); }, { passive: true });
  outlet.addEventListener('touchcancel', () => finish(true), { passive: true });
  window.addEventListener('blur', () => finish(true));
  window.addEventListener('pagehide', () => finish(true));
  document.addEventListener('visibilitychange', () => { if (document.hidden) finish(true); });
  // Lifting two fingers off a row must not also play it.
  outlet.addEventListener('click', event => {
    if (Date.now() < suppressClickUntil) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
}
