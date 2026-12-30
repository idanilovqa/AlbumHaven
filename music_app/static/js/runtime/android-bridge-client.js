// Web side of Android bridge v1. `AlbumHavenBridge` exists only inside the APK,
// injected by the shell for its exact allowed origins.
//
// The bridge policy. `protocolMin`-`protocolMax` keeps the latest and the immediately previous
// stable shell protocol (tests/fixtures/android-bridge/stable-shells.json). `capabilities` names
// every shell capability this site reads. `optional`: without it the feature hides or fails closed.
// `required`: the site cannot run without it, so the shell refuses the handshake and shows its
// Update required screen. scripts/ci/android-release-compatibility.cjs reads the JSON between the
// two markers as data, without running this file, to order web releases after the APKs they need.
const ANDROID_BRIDGE_POLICY = /* android-bridge-policy */ {
  "protocolMin": 1,
  "protocolMax": 1,
  "capabilities": {
    "playback.native.v1": "optional",
    "playback.webview.v1": "optional",
    "playback.queue.v1": "optional",
    "playback.loops.v2": "optional",
    "playback.media_session.v1": "optional",
    "playback.resumption.v1": "optional",
    "playback.album_details.v1": "optional",
    "playback.takeover.v1": "optional",
    "sandbox.select.v1": "optional",
    "updates.manual.v1": "optional",
    "updates.choose.v1": "optional",
    "downloads.link.v1": "optional",
    "files.save.v1": "optional",
    "app.copy.v1": "optional"
  }
} /* end android-bridge-policy */;
const ANDROID_BRIDGE_PROTOCOL_MIN = ANDROID_BRIDGE_POLICY.protocolMin;
const ANDROID_BRIDGE_PROTOCOL_MAX = ANDROID_BRIDGE_POLICY.protocolMax;
const ANDROID_BRIDGE_CAPABILITY_USE = Object.freeze({ ...ANDROID_BRIDGE_POLICY.capabilities });
const ANDROID_BRIDGE_TIMEOUT_MS = 15000;
const ANDROID_REQUIRED_CAPABILITIES = Object.keys(ANDROID_BRIDGE_CAPABILITY_USE)
  .filter(capability => ANDROID_BRIDGE_CAPABILITY_USE[capability] === 'required').sort();

// `updateRequired` is set when the shell cannot run this site: no shared protocol or a missing
// required capability. Every bridge feature then stays off, as it does with no shell at all.
// `commands` answers what the shell asks of this page, by command name.
const androidBridge = {
  info: null, pending: new Map(), connection: null, events: new Map(), commands: new Map(), updateRequired: false,
};

// The shell injects a plain script object with `postMessage`; capability-ui.js, which every page
// loads before this bundle, owns that test.
function isAndroidShell() {
  return typeof window !== 'undefined' && window.AlbumHavenCapabilities?.isAndroidShell() === true;
}

function hasAndroidCapability(capability) {
  return Boolean(androidBridge.info?.capabilities?.includes(capability));
}

function isAndroidUpdateRequired() {
  return androidBridge.updateRequired;
}

// Fails closed: the APK stays silent until its shell negotiates an audio path,
// either native audio or the interim web player inside the WebView.
function isAndroidPlaybackUnavailable() {
  return isAndroidShell() && !hasAndroidCapability('playback.native.v1')
    && !hasAndroidCapability('playback.webview.v1');
}

function createAndroidBridgeMessageId() {
  if (window.crypto?.randomUUID) return window.crypto.randomUUID();
  const hex = Array.from(window.crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-4${hex.slice(13, 16)}-8${hex.slice(17, 20)}-${hex.slice(20)}`;
}

function handleAndroidBridgeMessage(event) {
  let message;
  try {
    message = JSON.parse(event.data);
  } catch (_error) {
    return;
  }
  if (message?.type === 'event') {
    const handler = androidBridge.events.get(message.name);
    if (handler && message.payload && typeof message.payload === 'object') handler(message.payload);
    return;
  }
  if (message?.type === 'command') {
    const answer = androidBridge.commands.get(message.name);
    if (answer && message.payload && typeof message.payload === 'object') answerAndroidBridgeCommand(message, answer);
    return;
  }
  if (message?.type !== 'response') return;
  const pending = androidBridge.pending.get(message.id);
  if (!pending) return;
  androidBridge.pending.delete(message.id);
  clearTimeout(pending.timer);
  if (message.payload?.ok) {
    pending.resolve(message.payload);
  } else {
    pending.reject(Object.assign(new Error(message.payload?.error?.message || 'Android bridge request failed.'),
      { code: message.payload?.error?.code || 'unknown' }));
  }
}

// Replies to the shell's command with `answer`'s result, or with its error's code and message.
function answerAndroidBridgeCommand(message, answer) {
  const reply = payload => window.AlbumHavenBridge.postMessage(JSON.stringify({
    protocol: message.protocol, id: message.id, type: 'response', name: message.name, payload,
  }));
  Promise.resolve().then(() => answer(message.payload)).then(
    result => reply({ ok: true, ...result }),
    error => reply({ ok: false, error: { code: error?.code || 'failed', message: error?.message || 'Request failed.' } }),
  );
}

function sendAndroidBridgeCommand(name, payload = {}) {
  return new Promise((resolve, reject) => {
    const id = createAndroidBridgeMessageId();
    const timer = setTimeout(() => {
      androidBridge.pending.delete(id);
      reject(Object.assign(new Error('Android bridge timed out.'), { code: 'timeout' }));
    }, ANDROID_BRIDGE_TIMEOUT_MS);
    androidBridge.pending.set(id, { resolve, reject, timer });
    // Commands use the negotiated protocol; the handshake offers the newest this site speaks.
    window.AlbumHavenBridge.postMessage(JSON.stringify({
      protocol: androidBridge.info?.bridgeProtocol || ANDROID_BRIDGE_PROTOCOL_MAX, id, type: 'command', name, payload,
    }));
  });
}

// The native shell replaces a foregrounded document only when it cannot paint and report healthy.
// A page that paints is alive, also while it waits on a slow server ("Loading selection"): its
// requests give themselves up when the server stops answering (fetchGivingUpWhenUnreachable).
function acknowledgeAndroidForeground(token) {
  if (!isAndroidShell() || !Number.isSafeInteger(token) || token <= 0) return false;
  // The shell asks on every return, also one that never hid the page.
  resyncAndroidNativePlayback();
  const deadline = Date.now() + 4000;
  const afterPaint = () => requestAnimationFrame(() => requestAnimationFrame(() => {
    if (document.visibilityState !== 'hidden') {
      void sendAndroidBridgeCommand('shell.foregroundReady', { token }).catch(() => {});
    } else if (Date.now() < deadline) {
      setTimeout(afterPaint, 100);
    }
  }));
  afterPaint();
  return true;
}
window.AlbumHavenForegroundHealth = acknowledgeAndroidForeground;

// A shell that negotiated outside this site's range, or lacks a required capability, cannot run it.
// Current shells refuse such a handshake themselves; this also covers one that did not.
function canAndroidShellRunSite(info) {
  const protocol = info?.bridgeProtocol;
  return Number.isInteger(protocol) && protocol >= ANDROID_BRIDGE_PROTOCOL_MIN && protocol <= ANDROID_BRIDGE_PROTOCOL_MAX
    && Array.isArray(info.capabilities) && ANDROID_REQUIRED_CAPABILITIES.every(name => info.capabilities.includes(name));
}

function connectAndroidBridge() {
  if (!isAndroidShell()) return Promise.resolve(null);
  if (!androidBridge.connection) {
    window.AlbumHavenBridge.onmessage = handleAndroidBridgeMessage;
    androidBridge.connection = sendAndroidBridgeCommand('bridge.handshake', {
      protocolMin: ANDROID_BRIDGE_PROTOCOL_MIN, protocolMax: ANDROID_BRIDGE_PROTOCOL_MAX,
      requiredCapabilities: ANDROID_REQUIRED_CAPABILITIES,
    }).then((info) => {
      if (!canAndroidShellRunSite(info)) {
        androidBridge.updateRequired = true;
        return null;
      }
      androidBridge.info = info;
      if (isAndroidNativePlayback()) registerAndroidNativePlaybackEvents();
      if (hasAndroidCapability(ANDROID_DOWNLOAD_LINKS_CAPABILITY)) androidBridge.commands.set('downloads.link', answerAndroidDownloadLink);
      adoptAndroidAppCopy(info);
      // Settings (android-settings.js) takes the shell's update and sandbox state from every success.
      if (typeof adoptAndroidSettingsHandshake === 'function') adoptAndroidSettingsHandshake(info);
      return info;
    }, (error) => {
      androidBridge.updateRequired = error.code === 'incompatible_bridge' || error.code === 'update_required';
      // A shell that refused this site stays refused; a timeout or other failure is asked again.
      if (!androidBridge.updateRequired) androidBridge.connection = null;
      return null;
    });
  }
  return androidBridge.connection;
}

// ---- The app's copy of the last view (app.copy.v1) ----
// A shell that offers it skips its Connecting screen while this origin has a copy (app-copy.js
// keeps it). The page tells the shell whether one exists; the shell asks it to forget the copy
// before a sandbox switch, and says in the handshake when a switch happened while no page could.
const ANDROID_APP_COPY_CAPABILITY = 'app.copy.v1';

function adoptAndroidAppCopy(info) {
  const appCopy = window.AlbumHavenAppCopy;
  if (!appCopy) return;
  if (!hasAndroidCapability(ANDROID_APP_COPY_CAPABILITY)) {
    appCopy.adoptShell(null);
    return;
  }
  androidBridge.commands.set('copy.forget', () => appCopy.forget());
  appCopy.adoptShell({ forget: info.appCopy?.forget === true }, {
    report: stored => sendAndroidBridgeCommand('copy.state', { stored }),
  });
}

// ---- Cookie-less downloads (downloads.link.v1) ----
// The shell never hands the session to Android's Download Manager, which keeps its requests in its
// own database. For a same-origin download it asks this page for a link instead: the page requests
// one with its own session, and the server links only an allowlisted download this account may
// fetch, for five minutes. A refusal is the shell's "Download unavailable".
const ANDROID_DOWNLOAD_LINKS_CAPABILITY = 'downloads.link.v1';

async function answerAndroidDownloadLink({ path }) {
  const response = await fetch('/downloads/links', {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path }),
  });
  const link = response.ok ? await response.json() : null;
  if (typeof link?.url !== 'string') throw Object.assign(new Error('Download unavailable.'), { code: 'download_unavailable' });
  return { url: link.url };
}

// ---- Page-built files (files.save.v1) ----
// The Download Manager cannot fetch a page's `blob:` URLs either, so a shell that saves files gets
// the bytes in base64 chunks of one transfer, each inside the bridge's 64 KiB message limit, and
// writes them to Downloads. Browsers, and shells without the capability, keep the download anchor.
const ANDROID_FILES_CAPABILITY = 'files.save.v1';
const ANDROID_FILE_LIMIT_BYTES = 10 * 1024 * 1024;
const ANDROID_FILE_CHUNK_BYTES = 45 * 1024;

function androidBase64(bytes) {
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return window.btoa(binary);
}

// The browser reads a download's blob URL after the click returns, so a URL revoked in the same task
// can lose the download. Each page-built download keeps its URL until the next one replaces it.
let pageFileDownloadUrl = '';

async function downloadPageFile(filename, mimeType, text) {
  if (await connectAndroidBridge() && hasAndroidCapability(ANDROID_FILES_CAPABILITY)) {
    const bytes = new TextEncoder().encode(text);
    if (bytes.length > ANDROID_FILE_LIMIT_BYTES) throw new Error('Files over 10 MB cannot be saved in the Android app.');
    const transfer = createAndroidBridgeMessageId();
    for (let offset = 0; offset < bytes.length; offset += ANDROID_FILE_CHUNK_BYTES) {
      const data = androidBase64(bytes.subarray(offset, offset + ANDROID_FILE_CHUNK_BYTES));
      await sendAndroidBridgeCommand('files.save', { transfer, name: filename, mimeType, size: bytes.length, offset, data });
    }
    return;
  }
  if (pageFileDownloadUrl) URL.revokeObjectURL(pageFileDownloadUrl);
  pageFileDownloadUrl = URL.createObjectURL(new Blob([text], { type: mimeType }));
  const anchor = document.createElement('a');
  anchor.href = pageFileDownloadUrl;
  anchor.download = filename;
  anchor.hidden = true;
  document.body.appendChild(anchor);
  try {
    anchor.click();
  } finally {
    anchor.remove();
  }
}

// ---- Native playback (playback.native.v1) ----
// Inside an APK that negotiates native playback, the streaming facade routes every transport
// call here instead of starting AudioWorklet output. The web player keeps its queue and UI logic;
// Android owns the audible clock, the PCM socket, the server playback claim and every listen write
// (now-playing, scrobble, completion), so listening is recorded with or without this document.
const ANDROID_NATIVE_PLAYBACK_CAPABILITY = 'playback.native.v1';
// A queue replaced around the playing item (`keepCurrent`). Every v1 queue item names its album
// `queueGroup`, so groups need no capability.
const ANDROID_NATIVE_QUEUE_CAPABILITY = 'playback.queue.v1';
// `playback.setLoop` with the web's loop kind, and `playback.clearLoop`.
// Loop points travel in frames of the track at the sample rate Android reports for it.
const ANDROID_NATIVE_LOOPS_CAPABILITY = 'playback.loops.v2';
const ANDROID_NATIVE_QUEUE_LIMIT = 100;
const ANDROID_NATIVE_TEXT_LIMIT = 512;
const ANDROID_NATIVE_MESSAGE_BUDGET_BYTES = 60 * 1024;
const ANDROID_NATIVE_REFERENCE_CACHE_LIMIT = 512;
// A cached reference is reused only while it stays valid well past a long track.
const ANDROID_NATIVE_REFERENCE_REUSE_MARGIN_MS = 60 * 60 * 1000;
// The shell keeps playback in a media session that outlives the document (playback.media_session.v1).
const ANDROID_NATIVE_MEDIA_SESSION_CAPABILITY = 'playback.media_session.v1';
const ANDROID_NATIVE_ATTACHMENT_STORAGE_KEY = 'albumhaven.androidNativeQueue.v2';
// The shell persists each item's path-free resume token, so its media card can resume playback
// after the session, the process or the device restarted (playback.resumption.v1).
const ANDROID_NATIVE_RESUMPTION_CAPABILITY = 'playback.resumption.v1';
const ANDROID_NATIVE_ALBUM_DETAILS_CAPABILITY = 'playback.album_details.v1';
// `loadQueue` may carry `takeover`. A shell without it refuses that key, so its page never takes
// playback over: it fails closed before anything is asked of the server.
const ANDROID_NATIVE_TAKEOVER_CAPABILITY = 'playback.takeover.v1';
const ANDROID_NATIVE_RESUME_TOKEN = /^[A-Za-z0-9_.-]{1,512}$/;
const ANDROID_NATIVE_ATTACHABLE_STATES = new Set(['loading', 'buffering', 'playing', 'paused']);
// How long a seek outlasts positions Android sent before it took the seek, and how near the
// target a report must be to show Android has taken it.
const ANDROID_NATIVE_SEEK_HOLD_MS = 1500;
const ANDROID_NATIVE_SEEK_MATCH_SECONDS = 0.5;

const androidNativePlayback = {
  revision: 0,
  appliedRevision: 0,
  // Android may hold a queue this document sent or adopted, answered or superseded; only
  // `playback.stop` releases it.
  holdsQueue: false,
  // The unanswered start that replaces Android's current item; a pause supersedes it.
  startingRevision: 0,
  items: [],
  index: 0,
  generation: 0,
  streamId: 0,
  firstFrameNotified: false,
  referenceRetried: false,
  loopKind: null,
  // The loop the web asked for, in seconds, and the rate it was last sent at; Android counts loop
  // points in the current track's own frames, so a loop waits until that rate is known.
  loop: null,
  // The current item's sample rate, as Android last reported it; 0 until it knows.
  sampleRate: 0,
  mode: 'stopped',
  lastError: null,
  // `owned` follows Android's claim events; `ownerIntent` covers a start whose claim is pending.
  ownership: 'none',
  ownerIntent: false,
  // The seek whose target the seekbar holds until Android reports it (androidNativeReportedSeconds).
  seekHold: null,
  // The unanswered question of what Android plays now (resyncAndroidNativePlayback); 0 when none.
  resyncPending: 0,
  resyncSequence: 0,
  refs: new Map(),
  // Songs the applied queue was given without, by androidNativeReferenceIdentity.
  leftOut: new Set(),
  snapshot: { currentTime: 0, duration: 0, paused: true, ended: false, src: '', readyState: 0 },
};

function isAndroidNativePlayback() {
  return hasAndroidCapability(ANDROID_NATIVE_PLAYBACK_CAPABILITY);
}

// Null outside the APK, so ordinary browsers keep their synchronous start path unchanged.
function androidNativePlaybackRoute() {
  if (!isAndroidShell()) return null;
  return connectAndroidBridge().then(() => isAndroidNativePlayback());
}

// The native client owns the server claim; web ownership reads then report it as "here".
function getAndroidNativePlaybackClientId() {
  if (!isAndroidNativePlayback()) return '';
  const clientId = String(androidBridge.info?.playback?.clientId || '');
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(clientId) ? clientId : '';
}

// Opened: Android holds the song's queue, so a play resumes it.
function androidNativePlaybackOpened() {
  return androidNativePlayback.items.length > 0;
}

// The web's side-effect guard for native playback: Android owns, or is acquiring for, this start.
function isAndroidNativePlaybackOwner() {
  const native = androidNativePlayback;
  return isAndroidNativePlayback() && (native.ownership === 'owned' || native.ownerIntent);
}

function androidNativeText(value) {
  return String(value || '').replace(/[\u0000-\u001f]/g, ' ').slice(0, ANDROID_NATIVE_TEXT_LIMIT);
}

// The album queue `track` plays in, from its first track so Android's previous reaches what the
// web's previous does (`playCompactQueueOffset`), then the albums the web's own queue continues
// into (`resolveNextPlaybackContextQueue`), so Android plays album to album gaplessly. Each album is
// one `queueGroup`: Android's previous and next stay inside it, as the web's do.
function androidNativeQueueWindow(track) {
  let queue = state.player.playbackQueue;
  const tracks = (Array.isArray(queue?.tracks) ? queue.tracks : [])
    .filter(item => androidNativeReferenceIdentity(item));
  const start = tracks.findIndex(
    item => androidNativeReferenceIdentity(item) === androidNativeReferenceIdentity(track),
  );
  if (start < 0) return { items: [track], groups: [0], currentIndex: 0 };
  const following = tracks.slice(start + 1, start + ANDROID_NATIVE_QUEUE_LIMIT);
  // Following tracks keep their place first; earlier ones fill what the limit leaves.
  const earlier = tracks.slice(Math.max(0, start - (ANDROID_NATIVE_QUEUE_LIMIT - 1 - following.length)), start);
  // A track started from its row carries no album year; its queue entry does.
  const current = track.year || !tracks[start].year ? track : { ...track, year: tracks[start].year };
  const items = [...earlier, current, ...following];
  const groups = items.map(() => 0);
  const albums = new Set([String(queue?.albumRef || '')]);
  while (items.length < ANDROID_NATIVE_QUEUE_LIMIT && typeof resolveNextPlaybackContextQueue === 'function') {
    queue = resolveNextPlaybackContextQueue(queue);
    if (!queue || albums.has(String(queue.albumRef || ''))) break;
    albums.add(String(queue.albumRef || ''));
    const next = (Array.isArray(queue.tracks) ? queue.tracks : []).filter(item => (
      item?.path || item?.cueSegmentRef || item?.cue_segment_ref
    ))
      .slice(0, ANDROID_NATIVE_QUEUE_LIMIT - items.length);
    items.push(...next);
    groups.push(...next.map(() => albums.size - 1));
  }
  return { items, groups, currentIndex: earlier.length };
}

function cachedAndroidNativePlaybackRef(path) {
  const cached = androidNativePlayback.refs.get(path);
  return cached && cached.expiresAtMs - Date.now() > ANDROID_NATIVE_REFERENCE_REUSE_MARGIN_MS ? cached : null;
}

function androidNativeReferenceIdentity(item) {
  return String(item?.cueSegmentRef || item?.cue_segment_ref || item?.path || '');
}

// One bounded batch for the references not already held, immediately before the queue reaches
// Android; a partial batch never does. Each entry is `{ playbackRef, resumeToken }`, or null for a
// song that is gone (the server refuses a batch of nothing else with 404); the resume
// token is null when the server issued none. The server prepares the tracks in the order asked,
// so the one about to play goes first, then those after it, then those before.
async function requestAndroidNativePlaybackRefs(items, currentIndex = 0) {
  const refs = items.map(item => cachedAndroidNativePlaybackRef(androidNativeReferenceIdentity(item)));
  const missing = items.map((item, index) => ({ index, item, identity: androidNativeReferenceIdentity(item) }))
    .filter(({ index }) => !refs[index])
    .sort((a, b) => (a.index < currentIndex) - (b.index < currentIndex) || a.index - b.index);
  if (!missing.length) return refs;
  const tracks = missing.map(({ item }) => ({
    clientKey: createAndroidBridgeMessageId(),
    ...(item.cueSegmentRef || item.cue_segment_ref
      ? { cueSegmentRef: String(item.cueSegmentRef || item.cue_segment_ref) }
      : { path: String(item.path) }),
  }));
  const response = await fetch('/playback/refs', {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ protocol: 1, tracks }),
  });
  if (response.status === 404) return refs;
  if (!response.ok) throw new Error('Playback references are unavailable.');
  const result = await response.json();
  if (result?.protocol !== 1 || !Array.isArray(result.tracks) || result.tracks.length !== tracks.length) {
    throw new Error('Playback references are unavailable.');
  }
  const issuedRefs = tracks.map((track, index) => {
    const issued = result.tracks[index];
    if (issued?.clientKey === track.clientKey && issued.playbackRef === null) return null;
    if (issued?.clientKey !== track.clientKey || typeof issued.playbackRef !== 'string' || !issued.playbackRef) {
      throw new Error('Playback references are unavailable.');
    }
    const resumeToken = typeof issued.resumeToken === 'string' && ANDROID_NATIVE_RESUME_TOKEN.test(issued.resumeToken)
      ? issued.resumeToken : null;
    return { playbackRef: issued.playbackRef, resumeToken };
  });
  const expiresAtMs = Date.parse(result.expiresAt);
  missing.forEach(({ index, item, identity }, position) => {
    refs[index] = issuedRefs[position];
    if (!refs[index]) return;
    // The kept queue and player name songs by resume token (player-saved-tokens.js).
    if (typeof rememberPlaybackResumeToken === 'function') rememberPlaybackResumeToken(String(item.path), issuedRefs[position].resumeToken);
    if (!(expiresAtMs > Date.now())) return;
    const cache = androidNativePlayback.refs;
    cache.delete(identity);
    cache.set(identity, { ...issuedRefs[position], expiresAtMs });
    if (cache.size > ANDROID_NATIVE_REFERENCE_CACHE_LIMIT) cache.delete(cache.keys().next().value);
  });
  return refs;
}

// A song without a reference is gone or out of reach: Android gets the queue without it, while the page's
// queue keeps its place for the next start, which asks for it again.
function playableAndroidNativeQueueWindow({ items, groups, currentIndex }, refs) {
  const playable = items.map((_item, index) => index).filter(index => refs[index]);
  return {
    items: playable.map(index => items[index]),
    groups: playable.map(index => groups[index]),
    refs: playable.map(index => refs[index]),
    currentIndex: playable.indexOf(currentIndex),
    leftOut: new Set(items.filter((_item, index) => !refs[index]).map(androidNativeReferenceIdentity)),
  };
}

// The page's queue steps pass such a song too, so both agree on what comes next.
function isLeftOutOfAndroidNativeQueue(track) {
  return androidNativePlayback.leftOut.has(androidNativeReferenceIdentity(track));
}

function androidNativeQueueLeavesSongsOut() {
  return androidNativePlayback.leftOut.size > 0;
}

// The web's own track identity (`getTrackIdentity`, which decides "same track" for a listen),
// hashed to 64 opaque bits, so Android tells a refreshed reference from another track without a path.
function androidNativeListenKey(item) {
  const identity = getTrackIdentity(item);
  let high = 0xdeadbeef;
  let low = 0x41c6ce57;
  for (let index = 0; index < identity.length; index += 1) {
    const code = identity.charCodeAt(index);
    high = Math.imul(high ^ code, 2654435761);
    low = Math.imul(low ^ code, 1597334677);
  }
  high = Math.imul(high ^ (high >>> 16), 2246822507) ^ Math.imul(low ^ (low >>> 13), 3266489909);
  low = Math.imul(low ^ (low >>> 16), 2246822507) ^ Math.imul(high ^ (high >>> 13), 3266489909);
  return `lk1-${[high, low].map(half => (half >>> 0).toString(16).padStart(8, '0')).join('')}`;
}

// The window shrinks to the message budget from its front, then from its end, never past `currentIndex`.
function buildAndroidNativeQueuePayload(revision, queueWindow, refs, startSeconds, autoplay, keepCurrent = false) {
  const resumable = hasAndroidCapability(ANDROID_NATIVE_RESUMPTION_CAPABILITY);
  const albumDetails = hasAndroidCapability(ANDROID_NATIVE_ALBUM_DETAILS_CAPABILITY);
  const payload = {
    queueRevision: revision,
    items: queueWindow.items.map((item, index) => ({
      playbackRef: refs[index].playbackRef,
      listenKey: androidNativeListenKey(item),
      title: androidNativeText(item.title),
      artist: androidNativeText(item.artist),
      album: androidNativeText(item.album),
      // The track's cover, path-free, as the server resolves it for the resume token's track.
      artworkUrl: refs[index].resumeToken ? `/playback/artwork/${refs[index].resumeToken}` : null,
      durationMs: Math.max(0, Math.round((Number(item.durationSeconds) || 0) * 1000)),
      trackNumber: androidNativeText(item.trackNumber),
      queueGroup: queueWindow.groups[index],
      ...(resumable && refs[index].resumeToken ? { resumeToken: refs[index].resumeToken } : {}),
      ...(albumDetails && androidNativeText(item.year) ? { year: androidNativeText(item.year).slice(0, 32) } : {}),
    })),
    currentIndex: queueWindow.currentIndex,
    positionMs: Math.max(0, Math.round((Number(startSeconds) || 0) * 1000)),
    loop: null,
    autoplay: Boolean(autoplay),
    // The current item is the one Android already plays; only the queue around it changes.
    ...(keepCurrent ? { keepCurrent: true } : {}),
  };
  const encoder = new TextEncoder();
  let first = 0;
  while (payload.items.length > 1
      && encoder.encode(JSON.stringify(payload)).length > ANDROID_NATIVE_MESSAGE_BUDGET_BYTES) {
    if (payload.currentIndex > 0) {
      payload.items.shift();
      payload.currentIndex -= 1;
      first += 1;
    } else {
      payload.items.pop();
    }
  }
  return { payload, first };
}

function androidNativeCurrentRole() {
  const native = androidNativePlayback;
  return {
    track: native.items[native.index] || null,
    generation: native.generation,
    streamId: native.streamId,
    firstFrameNotified: native.firstFrameNotified,
  };
}

// A pressed song that is gone ends what played, and the player says so on it, as after a browser's refused claim.
function refuseGoneAndroidNativeTrack(track) {
  observeAndroidNativeFacade(stopAndroidNativePlayback('unplayable'), 'unplayable-stop-error');
  if (typeof showUnplayablePlayerTrack === 'function') showUnplayablePlayerTrack(track);
}

async function startAndroidNativePlaybackTrack(track, {
  startSeconds = 0, autoplay = true, referenceRetry = false, keepCurrent = false, takeover = false,
} = {}) {
  const native = androidNativePlayback;
  const revision = ++native.revision;
  native.startingRevision = keepCurrent ? 0 : revision;
  native.ownerIntent = Boolean(autoplay);
  let queueWindow = androidNativeQueueWindow(track);
  // A refused reference may be stale; the retry asks for fresh ones.
  if (referenceRetry) queueWindow.items.forEach(item => native.refs.delete(androidNativeReferenceIdentity(item)));
  let payload;
  let first;
  try {
    const refs = await requestAndroidNativePlaybackRefs(queueWindow.items, queueWindow.currentIndex);
    if (revision !== native.revision) return null;
    queueWindow = playableAndroidNativeQueueWindow(queueWindow, refs);
    if (queueWindow.currentIndex < 0) {
      if (autoplay && !keepCurrent) refuseGoneAndroidNativeTrack(track);
      throw new Error('Playback track is unavailable.');
    }
    // A pause or play while the references were fetched decides whether the kept item plays.
    if (keepCurrent) autoplay = !native.snapshot.paused;
    ({ payload, first } = buildAndroidNativeQueuePayload(revision, queueWindow, queueWindow.refs, startSeconds, autoplay, keepCurrent));
    // Play while another client plays: Android's claim replaces that client's (playback.claim.takeover).
    if (takeover && autoplay && hasAndroidCapability(ANDROID_NATIVE_TAKEOVER_CAPABILITY)) payload.takeover = true;
    native.holdsQueue = true;
    await sendAndroidBridgeCommand('playback.loadQueue', payload);
  } catch (error) {
    // Nothing Android plays came from this start, so it acquires nothing for it.
    if (revision === native.revision) native.ownerIntent = false;
    throw error;
  } finally {
    if (revision === native.revision) native.startingRevision = 0;
  }
  if (revision !== native.revision) return null;
  native.appliedRevision = revision;
  native.items = queueWindow.items.slice(first, first + payload.items.length);
  native.leftOut = queueWindow.leftOut;
  state.player.unplayableTrackPath = '';
  saveAndroidNativeAttachment(revision, native.items);
  native.index = payload.currentIndex;
  // Android keeps playing the same item, so its first frame and listen are not new.
  if (keepCurrent) {
    // No state of it follows, and Previous and Next depend on the songs left out.
    if (typeof updatePlayerUi === 'function') updatePlayerUi();
    return androidNativeCurrentRole();
  }
  native.generation += 1;
  native.streamId += 1;
  native.firstFrameNotified = false;
  native.loopKind = null;
  native.loop = null;
  native.sampleRate = 0;
  native.lastError = null;
  if (!referenceRetry) native.referenceRetried = false;
  Object.assign(native.snapshot, {
    currentTime: Math.max(0, Number(startSeconds) || 0),
    duration: Number(track.durationSeconds) || 0,
    paused: !autoplay,
    ended: false,
    src: track.src || '',
    readyState: 0,
  });
  native.mode = autoplay ? 'starting' : 'paused';
  return androidNativeCurrentRole();
}

function androidNativeStoredTrack(track) {
  return {
    src: String(track.src || ''),
    path: String(track.path || ''),
    ...(track.cueSegmentRef || track.cue_segment_ref
      ? { cueSegmentRef: String(track.cueSegmentRef || track.cue_segment_ref) }
      : {}),
    ...(track.trackId ? { trackId: String(track.trackId) } : {}),
    title: String(track.title || ''),
    artist: String(track.artist || ''),
    ...(track.albumArtist ? { albumArtist: String(track.albumArtist) } : {}),
    album: String(track.album || ''),
    ...(track.year ? { year: String(track.year) } : {}),
    coverRef: String(track.coverRef || ''),
    ...(track.trackNumber ? { trackNumber: String(track.trackNumber) } : {}),
    ...(Number(track.durationSeconds) > 0 ? { durationSeconds: Number(track.durationSeconds) } : {}),
  };
}

// The queue this document handed Android, kept beside the persisted player state so the next
// document of this origin can name the tracks Android is still playing.
// Each track is kept by its resume token, never its path; a queue with a track whose token is
// unknown is not kept, and no older queue stays in its place.
function saveAndroidNativeAttachment(revision, items) {
  if (!hasAndroidCapability(ANDROID_NATIVE_MEDIA_SESSION_CAPABILITY) || typeof setLocalStorageItem !== 'function') return;
  const tracks = items.map(androidNativeStoredTrack).map(savedPlayerTrack);
  if (!tracks.every(Boolean)) {
    if (typeof removeLocalStorageItem === 'function') removeLocalStorageItem(ANDROID_NATIVE_ATTACHMENT_STORAGE_KEY);
    return;
  }
  const account = typeof pageAccountKey === 'function' ? pageAccountKey() : '';
  setLocalStorageItem(ANDROID_NATIVE_ATTACHMENT_STORAGE_KEY, JSON.stringify({
    ...(account ? { account } : {}),
    clientId: getAndroidNativePlaybackClientId(),
    queueRevision: revision,
    tracks,
  }));
}

// Only the exact native client and revision that queue was applied as can be adopted; its tracks'
// paths come from the server (player-saved-tokens.js).
async function readAndroidNativeAttachment(live) {
  if (typeof getLocalStorageItem !== 'function') return null;
  let record = null;
  try {
    record = JSON.parse(getLocalStorageItem(ANDROID_NATIVE_ATTACHMENT_STORAGE_KEY) || 'null');
  } catch (_error) {
    return null;
  }
  // Another account's queue is never adopted.
  if ((record?.account || '') !== (typeof pageAccountKey === 'function' ? pageAccountKey() : '')) return null;
  const tracks = Array.isArray(record?.tracks) ? record.tracks : [];
  if (!live.clientId || record?.clientId !== live.clientId || record.queueRevision !== live.queueRevision) return null;
  if (!Number.isInteger(live.currentIndex) || !tracks[live.currentIndex]) return null;
  const inMemory = await playerTracksFromDevice(tracks).catch(() => null);
  return inMemory?.every(Boolean) ? inMemory : null;
}

// Null outside the APK, so ordinary browsers restore exactly as before.
function attachAndroidNativePlayback(persistedState = null) {
  if (!isAndroidShell()) return null;
  return connectAndroidBridge().then(() => adoptAndroidNativePlayback(persistedState));
}

// A reloaded document of the same origin takes over the queue Android kept playing instead of
// restarting it: the same tracks, item, position and revision. Android's listen continues.
async function adoptAndroidNativePlayback(persistedState) {
  const native = androidNativePlayback;
  const live = androidBridge.info?.playback;
  if (!hasAndroidCapability(ANDROID_NATIVE_MEDIA_SESSION_CAPABILITY) || native.revision !== 0
      || !ANDROID_NATIVE_ATTACHABLE_STATES.has(live?.state)) return false;
  const tracks = await readAndroidNativeAttachment(live);
  // A queue this document started while the paths were asked for wins.
  if (!tracks || native.revision !== 0) return false;
  const track = tracks[live.currentIndex];
  const playing = live.state !== 'paused';
  native.revision = live.queueRevision;
  native.appliedRevision = live.queueRevision;
  native.holdsQueue = true;
  native.items = tracks;
  native.index = live.currentIndex;
  native.generation += 1;
  native.streamId += 1;
  native.firstFrameNotified = live.state === 'playing';
  native.referenceRetried = false;
  native.loopKind = null;
  native.loop = null;
  native.sampleRate = 0;
  native.lastError = null;
  native.ownerIntent = playing;
  if (live.state === 'playing') native.ownership = 'owned';
  native.mode = { playing: 'playing', paused: 'paused', loading: 'starting', buffering: 'buffering' }[live.state];
  Object.assign(native.snapshot, {
    currentTime: androidNativeSecondsNow(live),
    duration: Number(track.durationSeconds) || Math.max(0, Number(live.durationMs) || 0) / 1000,
    paused: !playing,
    ended: false,
    src: track.src,
    readyState: live.state === 'playing' ? 4 : 0,
  });
  state.player.playbackQueue = null;
  const restoredQueue = persistedState && typeof restorePersistedPlaybackQueue === 'function'
    && restorePersistedPlaybackQueue(persistedState, track.path);
  if (!restoredQueue && typeof resolveAlbumForPlayerTrack === 'function' && typeof setAlbumPlaybackQueue === 'function') {
    const album = resolveAlbumForPlayerTrack(track);
    if (album) setAlbumPlaybackQueue(album, track.path);
  }
  if (!playing && typeof restTrackWaveform === 'function') restTrackWaveform(track.path);
  if (typeof setCurrentPlayerTrack === 'function') setCurrentPlayerTrack(track, { persist: false });
  // A reload restores loops inactive, so Android's loop ends with the old document.
  clearAndroidNativeLoop();
  notifyAndroidNativeWaveformReady();
  if (typeof updatePlayerUi === 'function') updatePlayerUi();
  if (typeof persistPlayerState === 'function') persistPlayerState(true);
  return true;
}

function sendAndroidNativeTransport(name, payload = {}) {
  if (!androidNativePlayback.appliedRevision) return Promise.resolve(false);
  const sent = sendAndroidBridgeCommand(name, payload).then(() => true);
  // The page's own command changes what plays: a state asked for before it is asked for again.
  if (androidNativePlayback.resyncPending) resyncAndroidNativePlayback();
  return sent;
}

// The sandbox app writes these lines to the phone's log, so a stop nobody asked for can be traced.
function traceAndroidPlaybackStop(action) {
  if (!hasAndroidCapability('sandbox.select.v1')) return;
  console.warn(`[playback-stop] ${action}\n${new Error().stack}`);
}

function pauseAndroidNativePlayback() {
  const native = androidNativePlayback;
  traceAndroidPlaybackStop('pause');
  // As the web engine's pause supersedes its pending start, a pause stops a pending switch, so
  // Android never plays the track the web does not show. The next play restarts the shown one.
  if (native.startingRevision && native.startingRevision === native.revision) {
    return stopAndroidNativePlayback('paused', { preserveSnapshot: true });
  }
  native.ownerIntent = false;
  native.snapshot.paused = true;
  if (native.mode !== 'error') native.mode = 'paused';
  if (native.followingSystemPause) return Promise.resolve();
  return sendAndroidNativeTransport('playback.pause').then(() => undefined);
}

async function resumeAndroidNativePlayback(onPlaybackStarted = null) {
  const native = androidNativePlayback;
  if (!native.items.length) return false;
  if (native.snapshot.paused === false) return true;
  native.ownerIntent = true;
  let resumed = false;
  try {
    resumed = await sendAndroidNativeTransport('playback.play', { queueRevision: native.appliedRevision });
  } finally {
    // A refused play acquires nothing.
    if (!resumed) native.ownerIntent = false;
  }
  if (!resumed) return false;
  native.snapshot.paused = false;
  native.snapshot.ended = false;
  native.mode = native.firstFrameNotified ? 'playing' : 'starting';
  if (typeof onPlaybackStarted === 'function') onPlaybackStarted();
  return true;
}

async function seekAndroidNativePlayback(seconds) {
  const native = androidNativePlayback;
  if (!native.items.length) return null;
  const startSeconds = Math.max(0, Number(seconds) || 0);
  native.snapshot.currentTime = startSeconds;
  native.snapshot.ended = false;
  native.seekHold = {
    seconds: startSeconds, streamId: native.streamId, untilMs: performance.now() + ANDROID_NATIVE_SEEK_HOLD_MS,
  };
  await sendAndroidNativeTransport('playback.seek', {
    queueRevision: native.appliedRevision, positionMs: Math.round(startSeconds * 1000),
  });
  return androidNativeCurrentRole();
}

async function scheduleAndroidNativeContinuity(track, options = {}) {
  const native = androidNativePlayback;
  const current = native.items[native.index];
  if (!current) return null;
  const kind = options.kind || 'queued-next';
  if (kind === 'queued-next') {
    if (String(native.items[native.index + 1]?.path || '') === String(track?.path || '')) {
      return androidNativeCurrentRole();
    }
    // The queue changed under Android; replace the queue around the playing item unless that cannot
    // help. A shell without queue replacement keeps its own queue.
    const queueWindow = androidNativeQueueWindow(current);
    const following = queueWindow.items.slice(queueWindow.currentIndex + 1)
      .find(item => !isLeftOutOfAndroidNativeQueue(item));
    if (!hasAndroidCapability(ANDROID_NATIVE_QUEUE_CAPABILITY)
        || String(following?.path || '') !== String(track?.path || '')) {
      return androidNativeCurrentRole();
    }
    return startAndroidNativePlaybackTrack(current, {
      startSeconds: native.snapshot.currentTime, autoplay: !native.snapshot.paused, keepCurrent: true,
    });
  }
  // Without native loops the loop stays off, as when the web cannot schedule one.
  if (!hasAndroidCapability(ANDROID_NATIVE_LOOPS_CAPABILITY)) return null;
  const startSeconds = Math.max(0, Number(options.startSeconds) || 0);
  const endSeconds = Math.max(0, Number(options.endSeconds) || 0);
  if (endSeconds <= startSeconds) return null;
  native.loopKind = kind;
  native.loop = { kind, startSeconds, endSeconds, sentRate: 0 };
  await sendAndroidNativeLoop();
  return androidNativeCurrentRole();
}

// Sends the loop in frames of the current track at its reported rate; until Android reports the
// rate, the loop waits and goes out with the first report.
async function sendAndroidNativeLoop() {
  const native = androidNativePlayback;
  const loop = native.loop;
  const sampleRate = native.sampleRate;
  if (!loop || !sampleRate || loop.sentRate === sampleRate) return;
  const startFrame = Math.round(loop.startSeconds * sampleRate);
  const endFrame = Math.round(loop.endSeconds * sampleRate);
  if (endFrame <= startFrame) return;
  loop.sentRate = sampleRate;
  // The web's kind decides retained replay exactly, as its worklet's `set-loop` does.
  await sendAndroidNativeTransport('playback.setLoop', {
    queueRevision: native.appliedRevision, startFrame, endFrame, sampleRate, kind: loop.kind,
  });
}

// Every snapshot names the current item's rate once Android knows it.
function noteAndroidNativeSampleRate(payload) {
  const native = androidNativePlayback;
  const rate = Number(payload?.sampleRate);
  native.sampleRate = Number.isInteger(rate) && rate > 0 ? rate : 0;
  if (native.loop && native.sampleRate && native.loop.sentRate !== native.sampleRate) {
    void sendAndroidNativeLoop().catch(() => {});
  }
}

function clearAndroidNativeLoop() {
  androidNativePlayback.loopKind = null;
  androidNativePlayback.loop = null;
  if (!hasAndroidCapability(ANDROID_NATIVE_LOOPS_CAPABILITY)) return;
  void sendAndroidNativeTransport('playback.clearLoop', {
    queueRevision: androidNativePlayback.appliedRevision,
  }).catch(() => {});
}

function setAndroidNativeLoop(active) {
  if (!active) clearAndroidNativeLoop();
  return true;
}

async function stopAndroidNativePlayback(reason = 'stopped', { preserveSnapshot = false, preserveError = false } = {}) {
  const native = androidNativePlayback;
  // A media session outlives the document: the next document of this origin re-attaches to it.
  if (reason === 'unload' && hasAndroidCapability(ANDROID_NATIVE_MEDIA_SESSION_CAPABILITY)) return;
  traceAndroidPlaybackStop(`stop ${reason}`);
  native.revision += 1;
  native.ownerIntent = false;
  native.items = [];
  native.index = 0;
  native.loopKind = null;
  native.loop = null;
  native.sampleRate = 0;
  if (!preserveError) {
    native.mode = 'stopped';
    native.lastError = null;
  }
  Object.assign(native.snapshot, {
    currentTime: preserveSnapshot ? native.snapshot.currentTime : 0,
    duration: preserveSnapshot ? native.snapshot.duration : 0,
    paused: true,
    ended: false,
    src: preserveSnapshot ? native.snapshot.src : '',
    readyState: 0,
  });
  // A load Android has been sent may already play, even unanswered or superseded; the shell
  // applies the stop after it.
  const stopped = native.holdsQueue ? sendAndroidBridgeCommand('playback.stop') : null;
  native.holdsQueue = false;
  // Android releases its claim with the stop; no event of the stopped queue applies any more.
  native.appliedRevision = 0;
  native.ownership = 'none';
  await stopped;
}

// The native engine's side of the player's `fail`: the queue stops and keeps the error to show.
function failAndroidNativeEngine(source, event, reason) {
  failAndroidNativePlayback(source, event?.error?.message || event?.message);
  void stopAndroidNativePlayback(reason, { preserveError: true }).catch(() => {});
}

function failAndroidNativePlayback(source, message) {
  const native = androidNativePlayback;
  native.mode = 'error';
  native.lastError = { source, message: String(message || `${source} failed`) };
  native.snapshot.paused = true;
}

function getAndroidNativePlaybackSnapshot() {
  const native = androidNativePlayback;
  return {
    ...native.snapshot,
    mode: native.mode,
    generation: native.generation,
    diagnostics: {
      native: true,
      queueRevision: native.appliedRevision,
      currentIndex: native.index,
      ...(native.lastError ? { lastError: { ...native.lastError } } : {}),
      bufferedFrames: { current: 0, continuity: 0 },
      inFlightFrames: { current: 0, continuity: 0 },
      activeRoles: [],
    },
  };
}

function observeAndroidNativeFacade(result, source) {
  if (typeof observeStreamingFacadeCallback === 'function') observeStreamingFacadeCallback(result, source);
}

function notifyAndroidNativeWaveformReady() {
  const native = androidNativePlayback;
  if (typeof handleStreamingPlaybackWaveformReady !== 'function') return;
  void Promise.resolve(handleStreamingPlaybackWaveformReady({
    generation: native.generation,
    currentPath: String(native.items[native.index]?.path || ''),
    continuityPath: String(native.items[native.index + 1]?.path || ''),
  })).catch(error => console.warn('[AlbumHaven][Waveform] Optional peak load failed.', error));
}

// Android's notification, lock screen, media buttons, Bluetooth and audio focus act on the native
// queue directly. The web then runs its own pause or resume path so its UI follows as after an
// on-page tap; Android has already applied the change and its listen writes.
function followAndroidNativeSystemState(payload) {
  const snapshot = androidNativePlayback.snapshot;
  const active = payload.state === 'playing' || payload.state === 'buffering' || payload.state === 'loading';
  if (payload.state === 'paused' && !snapshot.paused && typeof pausePlayerPlaybackForHandoff === 'function') {
    snapshot.currentTime = Math.max(0, Number(payload.positionMs) || 0) / 1000;
    // Android paused already, so no pause goes back: a pause from the page counts as the user's and
    // drops the resume Android holds for the end of a call.
    androidNativePlayback.followingSystemPause = true;
    try {
      void pausePlayerPlaybackForHandoff(getAndroidNativePlaybackSnapshot());
    } finally {
      androidNativePlayback.followingSystemPause = false;
    }
  } else if (active && snapshot.paused && typeof togglePlayerPlayback === 'function') {
    togglePlayerPlayback({ focusTimelineOnResume: false });
  }
}

// A skip from Android's controls: the web selects the item Android moved to as its own skip
// buttons would.
function followAndroidNativeSystemStep(payload) {
  const native = androidNativePlayback;
  const incoming = native.items[payload.currentIndex];
  if (!incoming || (payload.currentIndex === native.index
      && String(state.player.current?.path || '') === String(incoming.path || ''))) return;
  const previousPlaybackSnapshot = getAndroidNativePlaybackSnapshot();
  native.index = payload.currentIndex;
  native.streamId += 1;
  native.firstFrameNotified = false;
  Object.assign(native.snapshot, {
    currentTime: androidNativeSecondsNow(payload),
    duration: Number(incoming.durationSeconds) || 0,
    src: incoming.src || '',
    ended: false,
  });
  const queue = state.player.playbackQueue;
  if (payload.reason === 'next' && typeof peekNextQueuedTrack === 'function'
      && String(peekNextQueuedTrack()?.path || '') === String(incoming.path)) {
    getNextQueuedTrack();
  } else if (Array.isArray(queue?.tracks)) {
    const found = queue.tracks.findIndex(track => String(track?.path || '') === String(incoming.path));
    if (found >= 0) queue.currentIndex = found;
  }
  if (typeof setCurrentPlayerTrack === 'function') setCurrentPlayerTrack(incoming, { previousPlaybackSnapshot });
  notifyAndroidNativeWaveformReady();
  if (typeof updatePlayerUi === 'function') updatePlayerUi();
}

// The place Android plays at now. A slow phone handles an answer or an event a second or two after Android
// read its position; Android names that moment on the same phone's clock, and a playing song has gone on
// since. Never past the song's end, nor past the end of the loop it is in. The position stands as sent when
// an older app names no moment, and when the wait reads as impossible: the clock was set meanwhile.
const ANDROID_NATIVE_POSITION_MAX_WAIT_MS = 10_000;

function androidNativeSecondsNow(payload) {
  const native = androidNativePlayback;
  const read = Math.max(0, Number(payload.positionMs) || 0) / 1000;
  const readAtMs = Number(payload.positionAtMs) || 0;
  const waitedMs = Date.now() - readAtMs;
  if (payload.state !== 'playing' || !readAtMs
      || waitedMs < 0 || waitedMs > ANDROID_NATIVE_POSITION_MAX_WAIT_MS) return read;
  const loopEnd = native.loop && read <= native.loop.endSeconds ? native.loop.endSeconds : 0;
  const end = loopEnd || Math.max(0, Number(payload.durationMs) || 0) / 1000 || Infinity;
  return Math.max(read, Math.min(end, read + waitedMs / 1000));
}

// Android reports the seek target from the moment it takes a seek; a position it sent before that
// still names the old place and would pull the seekbar back, so it reads as the target.
function androidNativeReportedSeconds(payload) {
  const native = androidNativePlayback;
  const reported = androidNativeSecondsNow(payload);
  const hold = native.seekHold;
  if (!hold) return reported;
  if (hold.streamId !== native.streamId || performance.now() > hold.untilMs
      || Math.abs(reported - hold.seconds) < ANDROID_NATIVE_SEEK_MATCH_SECONDS) {
    native.seekHold = null;
    return reported;
  }
  return hold.seconds;
}

// The page shows another song than the item of the applied queue Android plays: an advance it
// missed, or one it heard without moving its player to the song. Every event names that item, so
// the page selects it. A song the page pressed itself and is still starting, or a queue Android has
// not applied yet, is left alone. Logged to the WebView console, so the device log names the cause.
function catchUpAndroidNativeItem(payload, cause) {
  const native = androidNativePlayback;
  const playing = native.items[payload.currentIndex];
  const shown = String(state.player.current?.path || '');
  if (!playing || payload.queueRevision !== native.appliedRevision || native.revision !== native.appliedRevision
      || !shown || shown === String(playing.path || '')
      || (typeof isPlayerStartPending === 'function' && isPlayerStartPending(shown))) return false;
  console.warn('[AlbumHaven][Android] The page follows the item Android plays.', {
    cause, queueRevision: payload.queueRevision, pageIndex: native.index, androidIndex: payload.currentIndex,
  });
  followAndroidNativeSystemStep(payload);
  return true;
}

// Owner report, 2026-12-23: after songs played with the app in the background, the returned page ran
// through every song and position since it left before it reached the one playing. Android's events
// wait while a hidden page does not run and all arrive, in order, once it does. So a return asks
// Android what plays now. The answer comes after every event Android sent before it: the songs,
// states and positions that arrive until then are old and are dropped, and the answer is applied as
// one state, as a change from Android's own controls would be. Ownership, errors and expired
// references are still heard. False when Android plays no queue of this page.
const ANDROID_NATIVE_RESYNC_DROPPED_EVENTS = new Set([
  'playback.state', 'playback.position', 'playback.currentItem', 'playback.loopWrapped',
]);

function resyncAndroidNativePlayback() {
  const native = androidNativePlayback;
  if (!isAndroidNativePlayback() || !native.appliedRevision) return false;
  native.resyncSequence += 1;
  const token = native.resyncSequence;
  native.resyncPending = token;
  sendAndroidBridgeCommand('playback.snapshot').then((payload) => {
    if (native.resyncPending !== token) return;
    native.resyncPending = 0;
    // A queue the page loaded or stopped meanwhile tells its own state.
    if (payload.queueRevision !== native.appliedRevision || native.revision !== native.appliedRevision) return;
    noteAndroidNativeSampleRate(payload);
    catchUpAndroidNativeItem(payload, 'return');
    handleAndroidNativeState({ ...payload, initiator: 'system' });
  }, () => {
    // Unanswered: the next events are heard again, and each names the item Android plays.
    if (native.resyncPending === token) native.resyncPending = 0;
  });
  return true;
}

function handleAndroidNativeState(payload) {
  const native = androidNativePlayback;
  const snapshot = native.snapshot;
  catchUpAndroidNativeItem(payload, 'state');
  if (payload.initiator === 'system') followAndroidNativeSystemState(payload);
  const trackPath = String(native.items[native.index]?.path || '');
  const nativeState = payload.state;
  snapshot.currentTime = androidNativeReportedSeconds(payload);
  // Android plays only while it holds the claim, and only with valid references.
  if (nativeState === 'playing') {
    native.ownership = 'owned';
    native.referenceRetried = false;
  } else if (nativeState !== 'buffering' && nativeState !== 'loading') native.ownerIntent = false;
  if (nativeState === 'playing' || nativeState === 'buffering' || nativeState === 'loading') {
    Object.assign(snapshot, { paused: false, ended: false });
    native.mode = nativeState === 'playing' ? 'playing' : nativeState === 'loading' ? 'starting' : 'buffering';
    if (nativeState === 'playing') snapshot.readyState = 4;
    if (nativeState === 'playing' && !native.firstFrameNotified && trackPath) {
      native.firstFrameNotified = true;
      if (typeof handleStreamingPlaybackFirstFrame === 'function') {
        observeAndroidNativeFacade(handleStreamingPlaybackFirstFrame({
          generation: native.generation, streamId: native.streamId, trackPath,
        }), 'first-frame-facade-error');
      }
      notifyAndroidNativeWaveformReady();
    }
  } else if (nativeState === 'ended') {
    Object.assign(snapshot, { paused: true, ended: true, readyState: 4 });
    native.mode = 'ended';
    const queuedBeyondWindow = native.index === native.items.length - 1 && typeof peekNextQueuedTrack === 'function'
      ? String(peekNextQueuedTrack()?.path || '') : '';
    if (typeof handleStreamingPlaybackEnded === 'function' && trackPath) {
      observeAndroidNativeFacade(handleStreamingPlaybackEnded({
        generation: native.generation, streamId: native.streamId, trackPath,
        timelineFrame: 0, currentTime: snapshot.currentTime,
        // The queue continues past the native window, so its next track starts anew.
        startNextTrackPath: queuedBeyondWindow,
      }), 'ended-facade-error');
    }
  } else {
    snapshot.paused = true;
    if (nativeState === 'error') native.mode = 'error';
    else if (native.mode !== 'error') native.mode = nativeState === 'idle' ? 'stopped' : 'paused';
  }
  if (typeof updatePlayerUi === 'function') updatePlayerUi();
}

function handleAndroidNativePosition(payload) {
  const native = androidNativePlayback;
  catchUpAndroidNativeItem(payload, 'position');
  const trackPath = String(native.items[native.index]?.path || '');
  native.snapshot.currentTime = androidNativeReportedSeconds(payload);
  // A hidden page draws nothing. An app that still sends positions while it is away leaves thousands
  // waiting for the return; redrawing the player for each held the returned page past the app's
  // watchdog, which loaded it again. The time is kept, and the return draws the state Android gives.
  if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
  if (typeof handleStreamingPlaybackPosition === 'function' && trackPath) {
    observeAndroidNativeFacade(handleStreamingPlaybackPosition({
      generation: native.generation, streamId: native.streamId, trackPath,
      timelineFrame: 0, currentTime: native.snapshot.currentTime,
    }), 'position-facade-error');
  } else if (typeof updatePlayerUi === 'function') {
    updatePlayerUi();
  }
}

function handleAndroidNativeCurrentItem(payload) {
  const native = androidNativePlayback;
  if (payload.initiator === 'system' && (payload.reason === 'next' || payload.reason === 'previous')) {
    followAndroidNativeSystemStep(payload);
    return;
  }
  // The web's own loads name items it already selected; only a natural advance is new. An advance
  // past the next item means the page missed one: it catches up to the item Android plays.
  if (payload.reason !== 'advance') return;
  if (payload.currentIndex !== native.index + 1) {
    catchUpAndroidNativeItem(payload, 'advance-skipped');
    return;
  }
  const outgoing = native.items[native.index];
  const incoming = native.items[payload.currentIndex];
  if (!outgoing || !incoming) return;
  const outgoingPlaybackSnapshot = {
    ...native.snapshot,
    currentTime: Number(outgoing.durationSeconds) || native.snapshot.currentTime,
    duration: Number(outgoing.durationSeconds) || 0,
    src: outgoing.src || '',
  };
  const outgoingStreamId = native.streamId;
  native.index = payload.currentIndex;
  native.streamId += 1;
  Object.assign(native.snapshot, {
    currentTime: androidNativeSecondsNow(payload),
    duration: Number(incoming.durationSeconds) || 0,
    src: incoming.src || '',
    ended: false,
  });
  if (typeof handleStreamingPlaybackBoundary === 'function') {
    observeAndroidNativeFacade(handleStreamingPlaybackBoundary({
      generation: native.generation,
      outgoingStreamId,
      incomingStreamId: native.streamId,
      outgoingTrackPath: String(outgoing.path || ''),
      incomingTrackPath: String(incoming.path || ''),
      outgoingPlaybackSnapshot,
      incomingListenSession: null,
      renderedFrame: 0,
      continuityKind: 'queued-next',
    }), 'boundary-facade-error');
  }
  // The boundary moves the player before its first wait; a player it left on the outgoing song
  // would ignore every later event of the incoming one.
  if (catchUpAndroidNativeItem(payload, 'advance-unshown')) return;
  notifyAndroidNativeWaveformReady();
}

function handleAndroidNativeLoopWrapped() {
  const native = androidNativePlayback;
  const trackPath = String(native.items[native.index]?.path || '');
  if (!native.loopKind || !trackPath || typeof handleStreamingPlaybackBoundary !== 'function') return;
  const outgoingStreamId = native.streamId;
  native.streamId += 1;
  observeAndroidNativeFacade(handleStreamingPlaybackBoundary({
    generation: native.generation, outgoingStreamId, incomingStreamId: native.streamId,
    outgoingTrackPath: trackPath, incomingTrackPath: trackPath, renderedFrame: 0,
    continuityKind: native.loopKind,
  }), 'boundary-facade-error');
}

function handleAndroidNativeOwnership(payload) {
  const native = androidNativePlayback;
  // Another client of this account took playback, as the browser engine hears on its socket: what plays is
  // read now, not at the next heartbeat. The native client's own claim is told by its own events.
  if (payload.ownership === 'claimed') {
    if (typeof handlePlaybackOwnershipEvent === 'function') void handlePlaybackOwnershipEvent();
    return;
  }
  native.ownership = payload.ownership === 'owned' ? 'owned' : 'none';
  if (payload.ownership === 'owned') {
    if (typeof clearBlockedPlaybackState === 'function') clearBlockedPlaybackState();
    return;
  }
  if (payload.ownership !== 'blocked' && payload.ownership !== 'lost') return;
  native.ownerIntent = false;
  // Another client holds the claim: the same blocked path as the web player's refused claim.
  if (typeof losePlaybackOwnership === 'function') losePlaybackOwnership('ownership-takeover');
  if (typeof handlePlaybackOwnershipEvent === 'function') void handlePlaybackOwnershipEvent();
  if (payload.ownership === 'blocked' && typeof notifyBlockedPlaybackStart === 'function') {
    notifyBlockedPlaybackStart();
  }
}

function handleAndroidNativeError(payload) {
  failAndroidNativePlayback('native', payload.error?.message);
  if (typeof updatePlayerUi === 'function') updatePlayerUi();
}

function handleAndroidNativeReferenceExpired() {
  const native = androidNativePlayback;
  const track = native.items[native.index];
  if (!track || native.referenceRetried) {
    failAndroidNativePlayback('reference', 'Playback reference expired.');
    if (typeof updatePlayerUi === 'function') updatePlayerUi();
    return;
  }
  // References last a day; one fresh batch recovers a long session at the heard position.
  native.referenceRetried = true;
  observeAndroidNativeFacade(startAndroidNativePlaybackTrack(track, {
    startSeconds: native.snapshot.currentTime, autoplay: true, referenceRetry: true,
  }), 'reference-refresh-error');
}

function registerAndroidNativePlaybackEvents() {
  const handlers = {
    'playback.state': handleAndroidNativeState,
    'playback.position': handleAndroidNativePosition,
    'playback.currentItem': handleAndroidNativeCurrentItem,
    'playback.loopWrapped': handleAndroidNativeLoopWrapped,
    'playback.ownership': handleAndroidNativeOwnership,
    'playback.error': handleAndroidNativeError,
    'playback.referenceExpired': handleAndroidNativeReferenceExpired,
  };
  for (const [name, handler] of Object.entries(handlers)) {
    androidBridge.events.set(name, (payload) => {
      // Events echo the applied revision so a replaced or stopped queue cannot overwrite newer state.
      const applied = androidNativePlayback.appliedRevision;
      if (!applied || payload.queueRevision !== applied) {
        // An item change the page cannot apply is what leaves its player behind Android's.
        if (applied && name === 'playback.currentItem') {
          console.warn('[AlbumHaven][Android] An item change of another queue revision was ignored.', {
            reason: payload.reason, queueRevision: payload.queueRevision, appliedRevision: applied,
          });
        }
        return;
      }
      // Sent before the state a return asked for, which replaces it (resyncAndroidNativePlayback).
      if (androidNativePlayback.resyncPending && ANDROID_NATIVE_RESYNC_DROPPED_EVENTS.has(name)) return;
      // A hidden page cannot tell a song or state change of now from one that waited while it did
      // not run, so it asks what plays now instead of applying the change: the first frame of a
      // return already shows the current song at its current time.
      if ((name === 'playback.state' || name === 'playback.currentItem')
          && typeof document !== 'undefined' && document.visibilityState === 'hidden'
          && resyncAndroidNativePlayback()) return;
      noteAndroidNativeSampleRate(payload);
      handler(payload);
    });
  }
}
