// The player's one playback-engine contract. Two engines implement it: the browser's
// AudioWorklet engine (player-streaming-engine.js) and Android's native engine behind the shell
// bridge (android-bridge-client.js). Player code calls only the functions below; nothing else asks
// which platform it runs on.
//
// Each engine also answers two policy questions for the ownership and listen helpers:
// `holdsOwnClaim` (it acquires, renews and releases the server playback claim itself) and
// `recordsListens` (it sends every listen write itself).

const BROWSER_PLAYBACK_ENGINE = Object.freeze({
  id: 'browser',
  holdsOwnClaim: false,
  recordsListens: false,
  claimClientId: () => '',
  ownsPlayback: () => false,
  adopt: () => null,
  start: (track, options) => startBrowserStreamingTrack(track, options),
  pause: () => pauseBrowserStreaming(),
  resume: (expectedStartRequestId, onPlaybackStarted, expectedCurrentRole, onFirstSound) =>
    resumeBrowserStreaming(expectedStartRequestId, onPlaybackStarted, expectedCurrentRole, onFirstSound),
  seek: seconds => seekBrowserStreaming(seconds),
  continuity: (track, options) => scheduleBrowserStreamingContinuity(track, options),
  setLoop: (active, startSeconds, endSeconds) => setBrowserStreamingLoop(active, startSeconds, endSeconds),
  stop: (reason, options) => stopBrowserStreaming(reason, options),
  snapshot: () => getBrowserStreamingSnapshot(),
  opened: () => browserStreamingOpened(),
  fail: (source, event, reason) => failBrowserStreaming(source, event, reason),
});

const ANDROID_NATIVE_PLAYBACK_ENGINE = Object.freeze({
  id: 'android-native',
  holdsOwnClaim: true,
  recordsListens: true,
  claimClientId: () => getAndroidNativePlaybackClientId(),
  takesOver: () => hasAndroidCapability(ANDROID_NATIVE_TAKEOVER_CAPABILITY),
  ownsPlayback: () => isAndroidNativePlaybackOwner(),
  adopt: persistedState => attachAndroidNativePlayback(persistedState),
  start: (track, { startSeconds = 0, autoplay = true, takeover = false } = {}) =>
    startAndroidNativePlaybackTrack(track, { startSeconds, autoplay, takeover }),
  pause: () => pauseAndroidNativePlayback(),
  resume: (_expectedStartRequestId, onPlaybackStarted) => resumeAndroidNativePlayback(onPlaybackStarted),
  seek: seconds => seekAndroidNativePlayback(seconds),
  continuity: (track, options) => scheduleAndroidNativeContinuity(track, options),
  setLoop: active => setAndroidNativeLoop(active),
  stop: (reason, options) => stopAndroidNativePlayback(reason, options),
  snapshot: () => getAndroidNativePlaybackSnapshot(),
  opened: () => androidNativePlaybackOpened(),
  fail: (source, event, reason) => failAndroidNativeEngine(source, event, reason),
});

function isInsideAndroidShell() {
  return typeof isAndroidShell === 'function' && isAndroidShell();
}

// The engine playing now: Android's once its handshake negotiated native playback.
function currentPlaybackEngine() {
  return typeof isAndroidNativePlayback === 'function' && isAndroidNativePlayback()
    ? ANDROID_NATIVE_PLAYBACK_ENGINE : BROWSER_PLAYBACK_ENGINE;
}

// Inside the APK only the bridge handshake says which engine plays: the promise to wait for it, or
// null elsewhere, so a browser never waits a turn it did not need.
function playbackEngineHandshake() {
  return isInsideAndroidShell() ? connectAndroidBridge() : null;
}

// A reloaded document re-attaches to playback its engine kept going; null when there is none.
function adoptEnginePlayback(persistedState) {
  return isInsideAndroidShell() ? ANDROID_NATIVE_PLAYBACK_ENGINE.adopt(persistedState) : null;
}

// A new start decides its engine, waiting for the handshake only inside the APK.
async function startStreamingTrack(track, options = {}) {
  const nativeRoute = typeof androidNativePlaybackRoute === 'function' ? androidNativePlaybackRoute() : null;
  const engine = nativeRoute && await nativeRoute ? ANDROID_NATIVE_PLAYBACK_ENGINE : BROWSER_PLAYBACK_ENGINE;
  return engine.start(track, options);
}

function pauseStreamingPlayback() {
  return currentPlaybackEngine().pause();
}

// [onFirstSound]: the browser engine calls it once, on the resumed song's first audible frame.
function resumeStreamingPlayback(
  expectedStartRequestId = null, onPlaybackStarted = null, expectedCurrentRole = null, onFirstSound = null,
) {
  return currentPlaybackEngine().resume(expectedStartRequestId, onPlaybackStarted, expectedCurrentRole, onFirstSound);
}

function seekStreamingPlayback(seconds) {
  return currentPlaybackEngine().seek(seconds);
}

// A CUE track's `cue:` path names no file: a queued one gets its segment reference before its continuity
// opens (opened by the path, the server closed the socket and the playing CUE track stopped). Without a
// reference there is no continuity; the track asks again when it is played.
function scheduleStreamingContinuity(track, options = {}) {
  if (typeof cueTrackNeedsPlaybackRef === 'function' && cueTrackNeedsPlaybackRef(track)) {
    return attachCuePlaybackRef(track).then(() => currentPlaybackEngine().continuity(track, options), () => null);
  }
  return currentPlaybackEngine().continuity(track, options);
}

function setStreamingLoop(active, startSeconds = 0, endSeconds = 0) {
  return currentPlaybackEngine().setLoop(active, startSeconds, endSeconds);
}

function stopStreamingPlayback(reason = 'stopped', options = {}) {
  return currentPlaybackEngine().stop(reason, options);
}

// False while the player's song has no stream to resume: a Play then starts it afresh.
function streamingPlaybackOpened() {
  return currentPlaybackEngine().opened();
}

function getStreamingPlaybackSnapshot() {
  return currentPlaybackEngine().snapshot();
}

function failStreamingEngine(source, event, reason) {
  return currentPlaybackEngine().fail(source, event, reason);
}
