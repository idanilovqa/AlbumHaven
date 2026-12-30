const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { playerCoverAddressSource } = require('../helpers/player-cover-address.js');
const vm = require('node:vm');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'player-loop-playback.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');

test('player glyph preserves the mounted SVG across audio ticks despite browser serialization', () => {
  const { context } = loadHelper();
  const button = new FakeElement({ attributes: { 'aria-label': 'Pause' }, disabled: true });
  let writes = 0, rendered = '';
  Object.defineProperty(button, 'innerHTML', {
    get: () => rendered,
    set(value) { writes++; rendered = value.replace(/<path ([^>]+)\/>/g, '<path $1></path>'); },
  });
  const renderer = context.window.ButtonComponent;
  context.renderGlobalPlayerPlayGlyph(button, false);
  assert.notEqual(rendered, renderer.renderIconSvg('pause', { className: 'player-transport-icon' }));
  assert.equal(rendered, renderer.renderIconSvg('pause', { className: 'player-transport-icon' }).replace('/></svg>', '></path></svg>'));
  for (let tick = 0; tick < 60; tick++) context.renderGlobalPlayerPlayGlyph(button, false);
  assert.equal(writes, 1);
  assert.equal(button.getAttribute('data-player-glyph'), 'pause');
  context.renderGlobalPlayerPlayGlyph(button, true);
  assert.equal(writes, 2);
  assert.equal(button.getAttribute('data-player-glyph'), 'play');
  assert.equal(rendered, renderer.renderIconSvg('play', { className: 'player-transport-icon' }).replace('/></svg>', '></path></svg>'));
  context.renderGlobalPlayerPlayGlyph(button, true);
  assert.equal(writes, 2);
  context.renderGlobalPlayerPlayGlyph(button, false);
  assert.equal(writes, 3);
  assert.equal(button.getAttribute('aria-label'), 'Pause');
  assert.equal(button.disabled, true);
});

class FakeElement {
  constructor(options = {}) {
    this.tagName = options.tagName || 'DIV';
    this.disabled = Boolean(options.disabled);
    this.hidden = Boolean(options.hidden);
    this.type = options.type || '';
    this.value = options.value || '';
    this.isContentEditable = Boolean(options.isContentEditable);
    this.closestSelector = options.closestSelector || '';
    this.focusCalls = [];
    this.dataset = { ...(options.dataset || {}) };
    this.attributes = { ...(options.attributes || {}) };
    const classes = new Set(options.classNames || []);
    this.classList = {
      add: (...names) => names.forEach((name) => classes.add(name)),
      remove: (...names) => names.forEach((name) => classes.delete(name)),
      contains: (name) => classes.has(name),
      toggle: (name, force) => {
        const enabled = force === undefined ? !classes.has(name) : Boolean(force);
        if (enabled) classes.add(name);
        else classes.delete(name);
        return enabled;
      },
    };
    this.listeners = new Map();
    this.parentElement = options.parentElement || null;
    this.rectangle = {
      width: 640,
      height: 88,
      ...(options.rectangle || {}),
    };
  }

  getAttribute(name) {
    if (name === 'type') return this.type;
    return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : '';
  }

  setAttribute(name, value) {
    this.attributes[name] = value;
  }

  closest(selector) {
    return selector === this.closestSelector ? this : null;
  }

  focus(options = {}) {
    this.focusCalls.push(options);
  }

  getBoundingClientRect() {
    return { ...this.rectangle };
  }

  addEventListener(name, handler) {
    const handlers = this.listeners.get(name) || [];
    handlers.push(handler);
    this.listeners.set(name, handlers);
  }

  dispatch(name, event = {}) {
    const handlers = this.listeners.get(name) || [];
    handlers.forEach((handler) => handler(event));
  }
}

class FakeAudioElement extends FakeElement {
  constructor(options = {}) {
    super({
      tagName: 'AUDIO',
      dataset: options.dataset,
      attributes: {
        src: options.src || '',
        ...(options.attributes || {}),
      },
    });
    this.currentTime = Number(options.currentTime) || 0;
    this.duration = Number(options.duration) || 0;
    this.paused = Object.prototype.hasOwnProperty.call(options, 'paused') ? Boolean(options.paused) : true;
    this.ended = Boolean(options.ended);
    this.preload = options.preload || 'none';
    this.autoplay = Boolean(options.autoplay);
    this.playCalls = 0;
    this.pauseCalls = 0;
  }

  play() {
    this.playCalls += 1;
    this.paused = false;
    this.ended = false;
    this.dispatch('play');
    return Promise.resolve();
  }

  pause() {
    this.pauseCalls += 1;
    this.paused = true;
    this.dispatch('pause');
  }
}

function loadHelper(overrides = {}) {
  const audio = overrides.audio || new FakeAudioElement({
    currentTime: 0,
    duration: 60,
    src: '/track?path=song.flac',
  });
  const timeline = overrides.timeline || new FakeElement({
    tagName: 'INPUT',
    type: 'range',
  });
  const playButton = overrides.playButton || new FakeElement({
    tagName: 'BUTTON',
  });
  const player = overrides.player || new FakeElement({
    tagName: 'DIV',
  });
  const context = {
    HTMLElement: FakeElement,
    performance: { now: () => 0 },
    __ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__: { bootstrap: { coverCacheToken: 'start' } },
    state: {
      coverRefreshTokens: {},
      player: {
        current: { src: '/track?path=song.flac' },
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: {
          renderToken: 0,
        },
      },
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      currentTime: Number(audio.currentTime) || 0,
      duration: Number(audio.duration) || 0,
      paused: Boolean(audio.paused),
      ended: Boolean(audio.ended),
      src: typeof audio.getAttribute === 'function' ? String(audio.getAttribute('src') || '') : '/track?path=song.flac',
    }),
    getPlayerElements: () => ({
      player,
      timeline,
      play: playButton,
    }),
    getComputedStyle: (element) => ({
      display: element.hidden ? 'none' : 'grid',
      opacity: '1',
      visibility: 'visible',
    }),
    closeListenSegment: () => {},
    markListenSessionPaused: () => {},
    maybeScrobbleListenSession: async () => {},
    resumeListenSessionPlayback: async () => null,
    pauseStreamingPlayback: () => {
      audio.pauseCalls += 1;
      audio.paused = true;
    },
    resumeStreamingPlayback: () => {
      audio.playCalls += 1;
      audio.paused = false;
      audio.ended = false;
      return Promise.resolve(true);
    },
    seekStreamingPlayback: (seconds) => {
      audio.currentTime = Number(seconds) || 0;
      return Promise.resolve();
    },
    updatePlayerUi: () => {},
    persistPlayerState: () => {},
    maybeSendNowPlaying: async () => {},
    finalizeListenSession: async () => {},
    showToast: () => {},
    loopEditSessionExpiryController: {
      start: () => {},
      renewAfterBoundaryEdit: () => false,
      noteUntouchedWholeRangeWrap: () => false,
      stop: () => false,
      has: () => false,
    },
    showLoopNameDialog: async () => null,
    showBrowserPrompt: () => {
      throw new Error('saveCurrentLoop must use the app-owned loop-name dialog');
    },
    buildUtilityLoopGroupKey: () => '',
    renderUtilityModalContent: () => {},
    getPlayerDuration: () => Number(audio.duration) || 0,
    formatLoopTime: (value) => String(value),
    getTimelineSecondsFromClientX: () => 0,
    getTrackIdentity: () => '',
    clearWaveformCanvas: () => {},
    resolveAlbumForPlayerTrack: () => null,
    openTrackModal: () => {},
    parseLoopTime: (value) => Number(value),
    setAlbumPlaybackQueue: () => {},
    updateLoopInputsFromState: () => {},
    updateWaveformAppearance: () => {},
    refreshTrackModalPlaybackState: () => {},
    refreshNonAlbumModalPlaybackState: () => {},
    getNextQueuedTrack: () => null,
    restorePlayerState: () => {},
    document: overrides.document || {
      querySelectorAll: () => [],
      addEventListener: () => {},
    },
    window: {
      ButtonComponent: require('../../../music_app/static/js/button-component.js'),
      addEventListener: () => {},
    },
    fetch: async () => ({
      ok: true,
      json: async () => ({ ok: true }),
    }),
    console,
    setTimeout,
    clearTimeout,
  };
  Object.assign(context, overrides, {
    audio,
    player,
    timeline,
    playButton,
  });
  vm.createContext(context);
  vm.runInContext(playerCoverAddressSource, context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return { context, audio, timeline, playButton };
}

test('never-played player hides its timestamp until a track is available', () => {
  const playerMarkup = fs.readFileSync(
    path.join(__dirname, '..', '..', '..', 'music_app', 'templates', 'index.html'),
    'utf8',
  );
  assert.match(playerMarkup, /<div class="player-time" id="player-time" hidden>0:00 \/ 0:00<\/div>/);
  const timelineWrap = new FakeElement();
  const timeline = new FakeElement({ tagName: 'INPUT', type: 'range', parentElement: timelineWrap });
  const time = new FakeElement({ hidden: false });
  const play = new FakeElement({ tagName: 'BUTTON' });
  const player = new FakeElement();
  const state = {
    player: {
      current: null,
      loopActive: false,
      loopStart: 0,
      loopEnd: 30,
      saveBusy: false,
      waveform: { renderToken: 0 },
    },
    utility: {},
  };
  const { context } = loadHelper({
    state,
    timeline,
    playButton: play,
    player,
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 0, duration: 0, paused: true, ended: false, src: '',
    }),
    getPlayerElements: () => ({ player, timeline, time, play }),
  });

  context.updatePlayerUi();
  assert.equal(time.hidden, true);
  assert.equal(timelineWrap.classList.contains('is-idle'), true);

  state.player.current = { src: '/track?path=song.flac', title: 'Song' };
  context.getPlayerPlaybackSnapshot = () => ({
    currentTime: 3, duration: 60, paused: true, ended: false, src: '/track?path=song.flac',
  });
  context.updatePlayerUi();
  assert.equal(time.hidden, false);
  assert.equal(time.textContent, '3 / 60');
});

// Mockup playback-elsewhere-status v003: "Playing in another tab" sits over the
// dimmed player, and Play stays pressable above the dimming: it takes playback over here.
// Without takeover Play stays locked, and the overlay still says where it plays: only Play here
// depends on takeover.
test('where playback cannot be taken over, the overlay shows and Play stays locked', () => {
  const player = new FakeElement();
  const elsewhere = new FakeElement();
  const timeline = new FakeElement({ tagName: 'INPUT', type: 'range', parentElement: new FakeElement() });
  const time = new FakeElement();
  const play = new FakeElement({ tagName: 'BUTTON' });
  const { context } = loadHelper({
    getPlayerElements: () => ({ player, elsewhere, timeline, time, play, title: new FakeElement(), albumLink: new FakeElement() }),
    isPlaybackLockedByAnotherTab: () => true,
    canTakePlaybackOverHere: () => false,
    getPlaybackOwnershipState: () => ({ blockedReason: 'playing_in_another_tab' }),
    getMirroredPlaybackTrack: () => ({ artist: 'Artist', title: 'Song', album: 'Album' }),
  });

  context.updatePlayerUi();

  assert.equal(elsewhere.hidden, false);
  assert.equal(player.classList.contains('is-playing-elsewhere'), true);
  assert.equal(play.disabled, true);
  assert.equal(play.getAttribute('aria-label'), 'Playback locked in another tab');
  assert.equal(play.title, '');
  assert.equal(time.hidden, true, 'the small text never stands in for the overlay');
});

test('playback on another device shows the elsewhere overlay over the player and keeps Play pressable', () => {
  const player = new FakeElement();
  const elsewhere = new FakeElement();
  const timelineWrap = new FakeElement();
  const timeline = new FakeElement({ tagName: 'INPUT', type: 'range', parentElement: timelineWrap });
  const time = new FakeElement();
  const play = new FakeElement({ tagName: 'BUTTON' });
  const title = new FakeElement();
  const albumLink = new FakeElement();
  let blockedReason = 'playing_in_another_tab';
  const { context } = loadHelper({
    getPlayerElements: () => ({ player, elsewhere, timeline, time, play, title, albumLink }),
    isPlaybackLockedByAnotherTab: () => true,
    getPlaybackOwnershipState: () => ({ blockedReason }),
    getMirroredPlaybackTrack: () => ({ artist: 'Artist', title: 'Song', album: 'Album' }),
  });

  context.updatePlayerUi();

  assert.equal(elsewhere.hidden, false);
  assert.equal(player.classList.contains('is-playing-elsewhere'), true);
  assert.equal(timelineWrap.classList.contains('is-idle'), false,
    'the empty-player label must not cover the other device\'s song');
  assert.equal(title.textContent, 'Artist - Song /', 'the other device\'s song stays under the dimming');
  assert.equal(albumLink.textContent, 'Album');
  assert.equal(time.hidden, true, 'the overlay carries the status');
  assert.equal(play.disabled, false);
  assert.equal(play.getAttribute('aria-label'), 'Play here');
  assert.equal(play.title, 'Play in this tab instead', 'hovering Play says what it does');
  assert.equal(timeline.disabled, true);

  context.state.player.loopActive = true;
  context.updatePlayerUi();
  assert.equal(elsewhere.hidden, false, 'the overlay takes precedence over the local loop range');

  blockedReason = 'playback_unavailable';
  context.updatePlayerUi();
  assert.equal(elsewhere.hidden, true, 'unavailable playback is not playback elsewhere');
  assert.equal(player.classList.contains('is-playing-elsewhere'), false);
  assert.equal(play.title, '', 'only playback elsewhere offers to play here instead');
  assert.equal(time.textContent, 'Playback unavailable');
  assert.equal(play.disabled, true);

  context.isPlaybackLockedByAnotherTab = () => false;
  context.state.player.loopStart = 10;
  context.state.player.loopEnd = 20;
  context.updatePlayerUi();
  assert.equal(elsewhere.hidden, true);
  assert.equal(time.textContent, '10 - 20');
});

// Owner 2026-12-09: a song whose file was removed cannot start. The player's own message says so (the
// overlay label "Playing in another tab" and "Nothing is playing" use), with no waveform box and Play
// disabled; picking a playable song returns everything to normal.
test('a song the server found no file for shows "Playback unavailable for this track", no waveform and a disabled Play', () => {
  const player = new FakeElement();
  const label = new FakeElement();
  const elsewhere = new FakeElement({ hidden: true });
  elsewhere.querySelector = (selector) => (selector === '.player-elsewhere-label' ? label : null);
  const timelineWrap = new FakeElement();
  const timeline = new FakeElement({ tagName: 'INPUT', type: 'range', parentElement: timelineWrap });
  const time = new FakeElement();
  const play = new FakeElement({ tagName: 'BUTTON' });
  const title = new FakeElement();
  const compactSnapshots = [];
  const { context } = loadHelper({
    getPlayerElements: () => ({ player, elsewhere, timeline, time, play, title, albumLink: new FakeElement() }),
    getPlayerPlaybackSnapshot: () => ({ currentTime: 0, duration: 0, paused: true, ended: false, src: '/track?path=gone.mp3', mode: 'starting' }),
    syncCompactPlayerUi: (snapshot) => compactSnapshots.push(snapshot),
  });
  const gone = { src: '/track?path=gone.mp3', path: 'C:/Music/gone.mp3', title: 'Gone', artist: 'A' };
  context.state.player.current = gone;
  context.state.player.unplayableTrackPath = gone.path;

  context.updatePlayerUi();

  assert.equal(elsewhere.hidden, false);
  assert.equal(label.textContent, 'Playback unavailable for this track');
  assert.equal(player.classList.contains('is-track-unplayable'), true, 'the class hides the waveform box');
  assert.equal(player.classList.contains('is-playing-elsewhere'), false);
  assert.equal(title.textContent, 'A - Gone', 'the song it is about stays named under the message');
  assert.equal(play.disabled, true);
  assert.equal(play.getAttribute('aria-label'), 'Playback unavailable for this track');
  assert.equal(timeline.disabled, true);
  assert.equal(time.hidden, true, 'the message is not repeated as time text');
  assert.equal(compactSnapshots.at(-1).trackUnplayable, true);

  const playable = { src: '/track?path=ok.mp3', path: 'C:/Music/ok.mp3', title: 'Ok', artist: 'A' };
  context.state.player.current = playable;
  context.getPlayerPlaybackSnapshot = () => ({ currentTime: 1, duration: 60, paused: false, ended: false, src: playable.src });
  context.updatePlayerUi();

  assert.equal(elsewhere.hidden, true);
  assert.equal(player.classList.contains('is-track-unplayable'), false);
  assert.equal(play.disabled, false);
  assert.equal(play.getAttribute('aria-label'), 'Pause');
  assert.equal(timeline.disabled, false);
  assert.equal(time.hidden, false);
  assert.equal(compactSnapshots.at(-1).trackUnplayable, false);
});

// Pressing another song while one plays keeps the player's title, time, cover and waveform until the
// pressed song sounds, then they change together. For every song, playing or paused. The pressed row
// shows the press at once: rows read the selection, and that is unchanged.
for (const paused of [false, true]) {
  test(`a press keeps the player's title, time and cover on the ${paused ? 'paused' : 'playing'} song until the pressed song sounds`, async () => {
    const oldTrack = { src: '/track?path=old.flac', path: 'C:/Music/old.flac', title: 'Old', artist: 'A', coverRef: 'old.jpg' };
    const newTrack = {
      src: '/track?path=new.flac', path: 'C:/Music/new.flac', title: 'New', artist: 'A', coverRef: 'new.jpg', durationSeconds: 180,
    };
    const title = new FakeElement();
    const time = new FakeElement();
    const timeline = new FakeElement();
    const coverButton = new FakeElement();
    coverButton.style = { backgroundImage: '' };
    class LoadedImage {
      set src(value) {
        this.loaded = value;
        this.onload?.();
      }
    }
    const snapshot = { currentTime: 75, duration: 200, paused, ended: false, src: oldTrack.src, mode: paused ? 'paused' : 'playing' };
    let finishStart;
    const { context } = loadHelper({
      Image: LoadedImage,
      getPlayerElements: () => ({ title, time, timeline, coverButton }),
      getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
      canStartPlaybackInThisTab: () => true,
      startStreamingTrack: () => new Promise((resolve) => { finishStart = resolve; }),
    });
    const shown = () => ({ title: title.textContent, time: time.textContent, cover: coverButton.style.backgroundImage });
    context.state.player.current = oldTrack;
    context.updatePlayerUi();
    const before = shown();
    assert.deepEqual(before, { title: 'A - Old', time: '75 / 200', cover: 'url("/cover/old.jpg?size=480&v=process-start")' });

    const playing = context.playTrackFromPayload(newTrack);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(context.state.player.selectedTrack, newTrack, 'the pressed row shows the press at once');
    assert.deepEqual(shown(), before, 'the press itself leaves the player as it was');

    // The engine starts the pressed song: its clock at its start, nothing of it heard yet.
    Object.assign(snapshot, { currentTime: 0, duration: 180, paused: false, src: newTrack.src, mode: 'starting' });
    context.updatePlayerUi();
    assert.deepEqual(shown(), before, 'never the pressed song\'s start under the old title');
    assert.equal(timeline.value, '75', 'the seek bar stays where the shown song was');

    finishStart({ role: 'current', streamId: 2, generation: 2, track: newTrack });
    await playing;
    assert.equal(context.state.player.current, newTrack);
    assert.deepEqual(shown(), before, 'a start that returns has not sounded');

    // Its first frame sounds: everything changes in that one redraw.
    Object.assign(snapshot, { currentTime: 1, mode: 'playing' });
    await context.handleStreamingPlaybackFirstFrame({ generation: 2, streamId: 2, trackPath: newTrack.path });
    assert.deepEqual(shown(), { title: 'A - New', time: '1 / 180', cover: 'url("/cover/new.jpg?size=480&v=process-start")' });
  });
}

// Neither player shows its cover larger than 70 px: the original made the page wait for its decode.
test('the wide player loads the small cover, and a just-saved cover at its new address', () => {
  const requested = [];
  class RecordedImage {
    set src(value) { requested.push(value); this.onload?.(); }
  }
  const coverButton = new FakeElement();
  coverButton.style = { backgroundImage: '' };
  const { context } = loadHelper({ Image: RecordedImage, getPlayerElements: () => ({ coverButton }) });
  const show = (coverRef, song) => {
    context.renderGlobalPlayerCover({ coverButton }, { path: `C:/Music/${song}.flac`, coverRef });
    return coverButton.style.backgroundImage;
  };

  assert.equal(show('Album (Live)/front "1".jpg', 'one'),
    'url("/cover/Album%20(Live)%2Ffront%20%221%22.jpg?size=480&v=process-start")');
  context.state.coverRefreshTokens['saved.jpg'] = 'rev-2';
  assert.equal(show('saved.jpg', 'two'), 'url("/cover/saved.jpg?size=480&v=rev-2")');
  assert.equal(show('', 'three'), '');
  assert.deepEqual(requested, [
    '/cover/Album%20(Live)%2Ffront%20%221%22.jpg?size=480&v=process-start', '/cover/saved.jpg?size=480&v=rev-2',
  ]);
});

test('the player asks for the picture the gallery holds, and keeps it while the gallery moves on', () => {
  const requested = [];
  class RecordedImage {
    set src(value) { requested.push(value); this.onload?.(); }
  }
  const coverButton = new FakeElement();
  coverButton.style = { backgroundImage: '' };
  const { context } = loadHelper({ Image: RecordedImage });
  const revision = 'a'.repeat(64);
  const track = { path: 'C:/Music/one.flac', coverRef: 'front.jpg' };
  const draw = (shown = track) => context.renderGlobalPlayerCover({ coverButton }, shown);
  context.state.player.playbackQueue = { albumRef: 'album-one' };
  context.state.gallery = { albumIndex: new Map([['album-one', { cover_ref: 'front.jpg', cover_revision: revision }]]) };

  draw();
  context.state.gallery.albumIndex = new Map();
  draw();
  assert.deepEqual(requested, [`/cover/front.jpg?size=480&v=${revision}`], 'the gallery\'s address, asked for once');
  assert.equal(context.playerCoverUrl(track), requested[0], 'the compact player shows the same one');

  // The next song drawn before it sounds, then this one again: its address has not changed.
  assert.match(context.playerCoverUrl({ path: 'C:/Music/next.flac', coverRef: 'next.jpg' }), /^\/cover\/next\.jpg/);
  assert.equal(context.playerCoverUrl(track), requested[0]);

  // A save under the same reference while the song plays.
  context.state.coverRefreshTokens['front.jpg'] = 'saved';
  draw();
  assert.equal(coverButton.style.backgroundImage, 'url("/cover/front.jpg?size=480&v=saved")');

  // A song whose own cover is not its album's never takes the album's revision.
  context.state.gallery.albumIndex = new Map([['album-one', { cover_ref: 'front.jpg', cover_revision: revision }]]);
  draw({ path: 'C:/Music/two.flac', coverRef: 'own.jpg' });
  assert.equal(coverButton.style.backgroundImage, 'url("/cover/own.jpg?size=480&v=process-start")');
});

test('a song restored before the gallery takes the gallery\'s picture once it is there, without a blank between', () => {
  const probes = [];
  class PendingImage {
    set src(value) { this.address = value; probes.push(this); }
  }
  const coverButton = new FakeElement();
  coverButton.style = { backgroundImage: '' };
  const { context } = loadHelper({ Image: PendingImage });
  const draw = (track) => context.renderGlobalPlayerCover({ coverButton }, track);
  const track = { path: 'C:/Music/one.flac', coverRef: 'front.jpg' };
  const revision = 'b'.repeat(64);
  const first = 'url("/cover/front.jpg?size=480&v=process-start")';
  context.state.player.playbackQueue = { albumRef: 'album-one' };
  context.state.gallery = { albumIndex: new Map() };

  draw(track);
  probes[0].onload();
  assert.equal(coverButton.style.backgroundImage, first);
  context.state.gallery.albumIndex.set('album-one', { cover_ref: 'front.jpg', cover_revision: revision });
  draw(track);
  assert.equal(coverButton.style.backgroundImage, first, 'the shown picture stays until the new one has loaded');
  probes[1].onload();
  assert.equal(coverButton.style.backgroundImage, `url("/cover/front.jpg?size=480&v=${revision}")`);

  // A changed address that does not load leaves the picture that is there.
  const shown = coverButton.style.backgroundImage;
  context.state.coverRefreshTokens['front.jpg'] = 'saved';
  draw(track);
  probes[2].onerror();
  assert.equal(coverButton.style.backgroundImage, shown);

  // The song started again after its album's cover was deleted.
  draw({ ...track, coverRef: '' });
  assert.equal(coverButton.style.backgroundImage, '', 'a deleted cover does not stay');

  draw(track);
  probes[3].onload();
  draw({ path: 'C:/Music/two.flac', coverRef: 'two.jpg' });
  assert.equal(coverButton.style.backgroundImage, '', 'another song never shows this one\'s picture');
  probes[4].onerror();
  assert.equal(coverButton.style.backgroundImage, '');

  draw(null);
  assert.equal(coverButton.classList.contains('is-idle-placeholder'), true);
  probes[4].onload();
  assert.equal(coverButton.style.backgroundImage, '', 'a late picture never appears on the idle player');
});

// A switch that hands over at a boundary: the playing song sounds on after the press returns, and its
// time keeps running under its own title until the pressed song takes over.
test('while the playing song still sounds after a switch returns, the player runs on with it', () => {
  const oldTrack = { src: '/track?path=old.flac', path: 'C:/Music/old.flac', title: 'Old', artist: 'A' };
  const newTrack = { src: '/track?path=new.flac', path: 'C:/Music/new.flac', title: 'New', artist: 'A', durationSeconds: 180 };
  const title = new FakeElement();
  const time = new FakeElement();
  const snapshot = { currentTime: 75, duration: 200, paused: false, ended: false, src: oldTrack.src, mode: 'playing' };
  const { context } = loadHelper({
    getPlayerElements: () => ({ title, time }),
    getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
  });
  context.state.player.current = oldTrack;
  context.updatePlayerUi();

  context.state.player.current = newTrack;
  snapshot.currentTime = 77;
  context.updatePlayerUi();
  assert.equal(title.textContent, 'A - Old');
  assert.equal(time.textContent, '77 / 200');

  Object.assign(snapshot, { currentTime: 0, duration: 180, src: newTrack.src });
  context.updatePlayerUi();
  assert.equal(title.textContent, 'A - New');
  assert.equal(time.textContent, '0 / 180');
});

test('playback held by another tab or lost to the server disables the scissors for this tab', () => {
  const updates = [];
  const loopActions = { _loopActionController: { update: next => updates.push({ ...next }) } };
  const play = new FakeElement({ tagName: 'BUTTON' });
  const { context } = loadHelper({
    getPlayerElements: () => ({ play, loopActions }),
    isPlaybackLockedByAnotherTab: () => true,
    getMirroredPlaybackTrack: () => ({ artist: 'Artist', title: 'Song', album: 'Album' }),
    getPlayerPlaybackSnapshot: () => ({ currentTime: 3, duration: 60, paused: true, ended: false, src: '/track?path=song.flac' }),
  });
  context.state.player.current = { src: '/track?path=song.flac', path: 'C:/Music/song.flac' };

  context.updatePlayerUi();
  assert.equal(updates.at(-1).enabled, false, 'a locked player cannot cut a loop, so its scissors stay folded');

  context.isPlaybackLockedByAnotherTab = () => false;
  context.updatePlayerUi();
  assert.equal(updates.at(-1).enabled, true);
});

test('lease loss renders unavailable status instead of claiming another tab owns playback', () => {
  const timelineWrap = new FakeElement();
  const timeline = new FakeElement({ tagName: 'INPUT', type: 'range', parentElement: timelineWrap });
  const time = new FakeElement();
  const play = new FakeElement({ tagName: 'BUTTON' });
  const player = new FakeElement();
  const { context } = loadHelper({
    getPlayerElements: () => ({ player, timeline, time, play }),
    stopStreamingPlayback: async () => {},
    clearTimeout: () => {},
  });
  const ownershipPath = path.join(path.dirname(helperPath), 'playback-ownership-helpers.js');
  vm.runInContext(fs.readFileSync(ownershipPath, 'utf8'), context, { filename: ownershipPath });
  context.losePlaybackOwnership();
  assert.match(time.textContent, /unavailable/i);
  assert.doesNotMatch(play.getAttribute('aria-label'), /another tab/i);
  assert.doesNotMatch(timelineWrap.getAttribute('data-idle-label'), /another tab/i);
  assert.equal(play.disabled, true, 'unavailable playback must not become authorized by a label change');
});

test('visible play control and global Space dispatch pause and resume through the streaming engine', async () => {
  const calls = [];
  const snapshot = {
    currentTime: 12,
    duration: 60,
    paused: false,
    ended: false,
    src: '/track?path=song.flac',
  };
  const audio = new FakeAudioElement({ paused: false, src: '/track?path=song.flac' });
  const { context, playButton, player } = (() => {
    const loaded = loadHelper({
      audio,
      getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
      pauseStreamingPlayback: () => { calls.push('pause'); snapshot.paused = true; },
      resumeStreamingPlayback: () => { calls.push('resume'); snapshot.paused = false; },
      canStartPlaybackInThisTab: () => true,
    });
    return { ...loaded, player: loaded.context.player };
  })();
  context.attachPlayerEvents();

  playButton.dispatch('click');
  assert.deepEqual(calls, ['pause']);
  assert.equal(audio.pauseCalls, 0);
  context.handlePlayerKeyboardPlayback({
    key: ' ', code: 'Space', target: player, defaultPrevented: false,
    isComposing: false, repeat: false, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false,
    preventDefault() {}, stopPropagation() {},
  });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), ['pause', 'resume']);
  assert.equal(audio.playCalls, 0);
});

test('pause silences streaming before pending listen effects finish', async () => {
  let finishEffects;
  const effects = new Promise((resolve) => { finishEffects = resolve; });
  const calls = [];
  const snapshot = { currentTime: 12, duration: 60, paused: false, ended: false,
    src: '/track?path=song.flac' };
  const { context, playButton } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
    pauseStreamingPlayback: () => { calls.push('pause'); snapshot.paused = true; },
    maybeScrobbleListenSession: () => { calls.push('effects'); return effects; },
    releasePlaybackOwnership: async () => { calls.push('release'); },
  });
  context.attachPlayerEvents();
  playButton.dispatch('click');
  assert.equal(snapshot.paused, true);
  assert.deepEqual(calls, ['pause']);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(calls, ['pause', 'effects']);
  finishEffects();
  await new Promise((resolve) => setImmediate(resolve));
  // Its listen writes done, the pause gives the claim back: another device may start.
  assert.deepEqual(calls, ['pause', 'effects', 'release']);
});

test('streaming position updates the facade at the bounded callback cadence', async () => {
  const track = {
    src: '/track?path=song.flac',
    path: 'C:/Music/song.flac',
    title: 'Song',
  };
  const session = { duration_seconds: 0 };
  const scrobbles = [];
  let uiUpdates = 0;
  const { context } = loadHelper({
    state: {
      player: {
        current: track,
        listenSession: session,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 12.5,
      duration: 60,
      paused: false,
      ended: false,
      src: track.src,
    }),
  });
  context.maybeScrobbleListenSession = async (activeSession) => scrobbles.push(activeSession);
  context.updatePlayerUi = () => { uiUpdates += 1; };

  await context.handleStreamingPlaybackPosition({
    generation: 3,
    streamId: 9,
    trackPath: track.path,
    timelineFrame: 600_000,
    currentTime: 12.5,
  });

  assert.equal(session.duration_seconds, 60);
  assert.deepEqual(scrobbles, [session]);
  assert.equal(uiUpdates, 1);
});

test('streaming pause and resume drive listen, now-playing, ownership, and UI effects', async () => {
  const track = {
    src: '/track?path=song.flac',
    path: 'C:/Music/song.flac',
    title: 'Song',
  };
  const pausedSession = { id: 'paused-session' };
  const resumedSession = { id: 'resumed-session' };
  const snapshot = {
    currentTime: 12,
    duration: 60,
    paused: false,
    ended: false,
    src: track.src,
  };
  const closedSegments = [];
  const pausedOffsets = [];
  const scrobbles = [];
  const ownershipClaims = [];
  const ownershipReleases = [];
  const listenResumes = [];
  const nowPlaying = [];
  let uiUpdates = 0;
  const { context } = loadHelper({
    state: {
      player: {
        current: track,
        listenSession: pausedSession,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
    pauseStreamingPlayback: async () => { snapshot.paused = true; },
    resumeStreamingPlayback: async () => { snapshot.paused = false; snapshot.ended = false; return true; },
    canStartPlaybackInThisTab: (activeTrack) => { ownershipClaims.push(activeTrack); return true; },
    releasePlaybackOwnership: (status, activeTrack) => ownershipReleases.push({ status, track: activeTrack }),
  });
  context.closeListenSegment = () => closedSegments.push('closed');
  context.markListenSessionPaused = (offset) => pausedOffsets.push(offset);
  context.maybeScrobbleListenSession = async (session) => scrobbles.push(session);
  context.resumeListenSessionPlayback = async (activeTrack, startSeconds) => {
    listenResumes.push({ track: activeTrack, startSeconds });
    return resumedSession;
  };
  context.maybeSendNowPlaying = async (activeTrack, session) => nowPlaying.push({ track: activeTrack, session });
  context.updatePlayerUi = () => { uiUpdates += 1; };

  assert.equal(context.togglePlayerPlayback({ focusTimelineOnResume: false }), true);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(closedSegments, ['closed']);
  assert.deepEqual(pausedOffsets, [12]);
  assert.deepEqual(scrobbles, [pausedSession]);
  assert.deepEqual(ownershipReleases, [{ status: 'paused', track }]);
  assert.equal(uiUpdates, 2, 'once as the music stops, once its listen writes settle');

  assert.equal(context.togglePlayerPlayback({ focusTimelineOnResume: false }), true);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(ownershipClaims, [track]);
  assert.deepEqual(listenResumes, [{ track, startSeconds: 12 }]);
  assert.deepEqual(nowPlaying, [{ track, session: resumedSession }]);
  assert.equal(uiUpdates, 3);
});

test('global-player handoff shares its pending pause until streaming ownership is released', async () => {
  const snapshot = {
    currentTime: 12,
    duration: 60,
    paused: false,
    ended: false,
    src: '/track?path=song.flac',
  };
  let resolvePause;
  let pauseCalls = 0;
  const pendingPause = new Promise((resolve) => {
    resolvePause = resolve;
  });
  const { context } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
    pauseStreamingPlayback: () => {
      pauseCalls += 1;
      snapshot.paused = true;
      return pendingPause;
    },
  });

  const firstHandoff = context.pausePlayerPlaybackForHandoff({ ...snapshot, paused: false });
  const secondHandoff = context.pausePlayerPlaybackForHandoff({ ...snapshot, paused: true });

  assert.equal(secondHandoff, firstHandoff);
  assert.equal(pauseCalls, 1);
  resolvePause();
  assert.equal(await firstHandoff, true);
  assert.equal(await secondHandoff, true);
  assert.equal(await context.pausePlayerPlaybackForHandoff({ ...snapshot, paused: true }), false);
});

for (const transition of ['resume', 'new-track']) {
  test(`${transition} supersedes an old pending pause so the next pause silences immediately`, async () => {
    let resolveEffects;
    const pendingEffects = new Promise((resolve) => { resolveEffects = resolve; });
    const oldTrack = {
      src: '/track?path=old.flac', path: 'C:/Music/old.flac', title: 'Old',
    };
    const newTrack = {
      src: '/track?path=new.flac', path: 'C:/Music/new.flac', title: 'New',
    };
    const ownership = { requestVersion: 1 };
    const snapshot = {
      currentTime: 12, duration: 60, paused: false, ended: false, src: oldTrack.src,
    };
    let pauseCalls = 0;
    const { context } = loadHelper({
      state: {
        player: {
          current: oldTrack, listenSession: { id: 'old-session' }, loopActive: false,
          loopStart: 0, loopEnd: 30, saveBusy: false, waveform: { renderToken: 0 },
        },
        utility: {
          loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
          selectedLoopDetailMode: '', activeTab: '',
        },
      },
      getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
      getPlaybackOwnershipState: () => ownership,
      pauseStreamingPlayback: async () => {
        pauseCalls += 1;
        snapshot.paused = true;
      },
      persistPausedListenSession: () => pendingEffects,
      maybeScrobbleListenSession: async () => false,
      releasePlaybackOwnership: async () => true,
      canStartPlaybackInThisTab: async () => {
        ownership.requestVersion += 1;
        return true;
      },
      resumeStreamingPlayback: async () => {
        snapshot.paused = false;
        return true;
      },
      startStreamingTrack: async () => {
        snapshot.paused = false;
        snapshot.src = newTrack.src;
        return { role: 'current', streamId: 2, generation: 2 };
      },
    });

    const firstPause = context.pausePlayerPlaybackForHandoff({ ...snapshot });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(pauseCalls, 1);

    if (transition === 'resume') {
      assert.equal(context.togglePlayerPlayback({ focusTimelineOnResume: false }), true);
      await new Promise((resolve) => setImmediate(resolve));
    } else {
      assert.equal(await context.playTrackFromPayload(newTrack), true);
    }

    const secondPause = context.pausePlayerPlaybackForHandoff({ ...snapshot, paused: false });
    assert.notEqual(secondPause, firstPause, 'the new playback generation owns a fresh pause');
    assert.equal(pauseCalls, 2, 'every audible pause request silences the engine immediately');

    resolveEffects();
    assert.equal(await firstPause, true);
    assert.equal(await secondPause, true);
  });
}

test('pause awaiting an old scrobble cannot checkpoint a newer playing session', async () => {
  let finishScrobble;
  const pendingScrobble = new Promise(resolve => { finishScrobble = resolve; });
  const ownership = { requestVersion: 1 };
  const checkpoints = [];
  const releases = [];
  const { context } = loadHelper({
    getPlaybackOwnershipState: () => ownership,
    getPlayerPlaybackSnapshot: () => ({ currentTime: 30, duration: 120, paused: false }),
    pauseStreamingPlayback: async () => true,
    maybeScrobbleListenSession: () => pendingScrobble,
    persistPausedListenSession: async session => { checkpoints.push(session); return true; },
    releasePlaybackOwnership: async (...args) => { releases.push(args); },
  });
  context.state.player.listenSession = { id: 'old-session' };
  const pause = context.pausePlayerPlaybackForHandoff();
  await new Promise(resolve => setImmediate(resolve));
  ownership.requestVersion += 1;
  context.state.player.current = { path: 'new.flac', src: '/track?path=new.flac' };
  const playingSession = { id: 'new-session', segmentActive: true };
  context.state.player.listenSession = playingSession;
  finishScrobble(true);
  await pause;
  assert.deepEqual(checkpoints, [], 'an old scrobble response must not finalize the new audible listen as paused');
  assert.deepEqual(releases, []);
  assert.strictEqual(context.state.player.listenSession, playingSession);
});

// Offline, Pause silenced the music but the button kept showing
// Pause while the listen checkpoint and the claim give-back waited on the network.
test('pause shows Play at once while its listen checkpoint and claim give-back wait on the network', async () => {
  let finish;
  const pending = { promise: new Promise((resolve) => { finish = resolve; }), resolve: (value) => finish(value) };
  const snapshot = { currentTime: 40, duration: 300, paused: false, ended: false, src: '/track?path=song.flac' };
  const { context, playButton } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
    pauseStreamingPlayback: () => { snapshot.paused = true; },
    persistPausedListenSession: () => pending.promise,
    releasePlaybackOwnership: async () => true,
  });
  context.updatePlayerUi = () => { context.renderGlobalPlayerPlayGlyph(playButton, snapshot.paused); };
  context.attachPlayerEvents();
  context.updatePlayerUi();
  assert.equal(playButton.getAttribute('data-player-glyph'), 'pause');
  playButton.dispatch('click');
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(playButton.getAttribute('data-player-glyph'), 'play');
  pending.resolve(true);
});

// Offline, the checkpoint's lost request showed "Listening history could not be
// saved". With no answer the listen stays open and is saved with the next checkpoint instead.
for (const failure of ['network', 'abort']) {
  test(`pause checkpoint with no answer (${failure}) keeps the listen and shows no alert`, async () => {
    const warnings = [];
    const releases = [];
    const session = { id: 'offline-session' };
    const ownership = { requestVersion: 1 };
    const { context } = loadHelper({
      getPlaybackOwnershipState: () => ownership,
      getPlayerPlaybackSnapshot: () => ({ currentTime: 40, duration: 300, paused: false }),
      pauseStreamingPlayback: async () => true,
      persistPausedListenSession: async () => {
        throw failure === 'network' ? new TypeError('Failed to fetch')
          : Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' });
      },
      showToast: (...args) => { warnings.push(args); },
      releasePlaybackOwnership: async (...args) => { releases.push(args); return true; },
    });
    context.state.player.listenSession = session;
    assert.equal(await context.pausePlayerPlaybackForHandoff(), false);
    assert.deepEqual(warnings, []);
    // Paused, it gives the claim back all the same: the give-back is sent again until answered.
    assert.equal(releases.length, 1);
    assert.strictEqual(context.state.player.listenSession, session);
  });
}

for (const outcome of ['failure', 'nothing-to-save', 'superseded-failure']) {
  test(`pause checkpoint ${outcome} reports only a current genuine save failure`, async () => {
    const ownership = { requestVersion: 1 };
    const warnings = [];
    const releases = [];
    const session = { id: 'paused-session' };
    const { context } = loadHelper({
      getPlaybackOwnershipState: () => ownership,
      getPlayerPlaybackSnapshot: () => ({ currentTime: 30, duration: 120, paused: false }),
      pauseStreamingPlayback: async () => true,
      maybeScrobbleListenSession: async () => false,
      persistPausedListenSession: async () => {
        if (outcome === 'nothing-to-save') return false;
        if (outcome === 'superseded-failure') ownership.requestVersion += 1;
        throw Object.assign(new Error('checkpoint rejected'), { status: 400 });
      },
      showToast: (...args) => { warnings.push(args); },
      releasePlaybackOwnership: async (...args) => { releases.push(args); return true; },
    });
    context.state.player.listenSession = session;
    const result = await context.pausePlayerPlaybackForHandoff();
    assert.equal(warnings.length, outcome === 'failure' ? 1 : 0);
    if (outcome === 'failure') {
      assert.equal(result, false, 'failed persistence must not report successful save');
      assert.equal(warnings[0][1], 'error');
      assert.equal(warnings[0][2], 4200);
    }
    assert.equal(releases.length, outcome === 'superseded-failure' ? 0 : 1,
      'a failed save must not retain the playback lease indefinitely');
    assert.strictEqual(context.state.player.listenSession, session);
  });
}

test('an old pause completion cannot release a newer playback claim', async () => {
  let resolveEffects;
  const pendingEffects = new Promise((resolve) => { resolveEffects = resolve; });
  const oldTrack = {
    src: '/track?path=old.flac', path: 'C:/Music/old.flac', title: 'Old',
  };
  const newTrack = {
    src: '/track?path=new.flac', path: 'C:/Music/new.flac', title: 'New',
  };
  const ownership = { requestVersion: 1 };
  const releases = [];
  const { context } = loadHelper({
    state: {
      player: {
        current: oldTrack, listenSession: { id: 'old-session' }, loopActive: false,
        loopStart: 0, loopEnd: 30, saveBusy: false, waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    getPlaybackOwnershipState: () => ownership,
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 12, duration: 60, paused: false, ended: false, src: oldTrack.src,
    }),
    pauseStreamingPlayback: async () => true,
    persistPausedListenSession: () => pendingEffects,
    maybeScrobbleListenSession: async () => false,
    releasePlaybackOwnership: async (status, track) => { releases.push({ status, track }); },
  });

  const oldPause = context.pausePlayerPlaybackForHandoff();
  await new Promise((resolve) => setImmediate(resolve));
  ownership.requestVersion += 1;
  context.state.player.current = newTrack;
  resolveEffects();
  assert.equal(await oldPause, true);
  assert.deepEqual(releases, [], 'stale pause completion must retain the newer claim');
});

for (const pendingStage of ['claim', 'stream']) {
test(`pause supersedes an earlier pending selection before its ${pendingStage} completes`, async () => {
  let finishClaim;
  let finishEffects;
  const pendingClaim = new Promise((resolve) => { finishClaim = resolve; });
  const pendingEffects = new Promise((resolve) => { finishEffects = resolve; });
  const oldTrack = { src: '/track?path=old.flac', path: 'C:/Music/old.flac', title: 'Old' };
  const newTrack = { src: '/track?path=new.flac', path: 'C:/Music/new.flac', title: 'New' };
  const ownership = { requestVersion: 1, activeClaim: { claimToken: 'shared-token' } };
  const snapshot = { currentTime: 12, duration: 60, paused: false, ended: false, src: oldTrack.src };
  const starts = [];
  const releases = [];
  let pauses = 0;
  const { context } = loadHelper({
    state: { player: { current: oldTrack, listenSession: { id: 'old-session' }, loopActive: false,
      loopStart: 0, loopEnd: 30, saveBusy: false, waveform: { renderToken: 0 } },
    utility: { loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
      selectedLoopDetailMode: '', activeTab: '' } },
    getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
    getPlaybackOwnershipState: () => ownership,
    holdsPlaybackClaim: () => Boolean(ownership.activeClaim),
    canStartPlaybackInThisTab: async () => {
      ownership.requestVersion += 1;
      return pendingStage === 'claim' ? pendingClaim : true;
    },
    pauseStreamingPlayback: () => { pauses += 1; snapshot.paused = true; },
    maybeScrobbleListenSession: async () => false,
    persistPausedListenSession: () => pendingEffects,
    releasePlaybackOwnership: async (status, track) => {
      releases.push({ status, path: track.path }); ownership.activeClaim = null; return true;
    },
    startStreamingTrack: async (track) => {
      starts.push(track.path); snapshot.paused = false; snapshot.src = track.src;
      if (pendingStage === 'stream') await pendingClaim;
      return { generation: 2, streamId: 2 };
    },
  });
  const selection = context.playTrackFromPayload(newTrack);
  assert.equal(ownership.requestVersion, 2);
  if (pendingStage === 'stream') await new Promise((resolve) => setImmediate(resolve));
  const pause = context.pausePlayerPlaybackForHandoff();
  assert.equal(pauses, 1);
  assert.equal(snapshot.paused, true, 'Pause must silence the currently audible track immediately');
  await new Promise((resolve) => setImmediate(resolve));
  finishClaim(true);
  const selected = await selection;
  finishEffects();
  await pause;
  assert.equal(selected, false, 'an earlier selection cannot override a later Pause');
  // The stream starts while the claim is asked for (instant start); the later Pause still wins.
  assert.deepEqual(starts, [newTrack.path]);
  assert.equal(snapshot.paused, true, 'no audio may remain after the claim is released');
  assert.equal(context.state.player.current.path, oldTrack.path);
  assert.equal(ownership.activeClaim, null);
  assert.deepEqual(releases, [{ status: 'paused', path: oldTrack.path }]);
});
}

test('streaming terminal ended finalizes and releases ownership exactly once', async () => {
  const track = {
    src: '/track?path=song.flac',
    path: 'C:/Music/song.flac',
    title: 'Song',
  };
  const session = { id: 'terminal-session' };
  const finalizations = [];
  const releases = [];
  let uiUpdates = 0;
  const { context } = loadHelper({
    state: {
      player: {
        current: track,
        listenSession: session,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 42,
      duration: 42,
      paused: true,
      ended: true,
      src: track.src,
    }),
    releasePlaybackOwnership: (status, activeTrack) => releases.push({ status, track: activeTrack }),
  });
  context.finalizeListenSession = async (reason, payload) => finalizations.push({ reason, payload });
  context.updatePlayerUi = () => { uiUpdates += 1; };
  const event = {
    generation: 3,
    streamId: 9,
    trackPath: track.path,
    timelineFrame: 2_016_000,
    currentTime: 42,
  };

  await context.handleStreamingPlaybackEnded(event);
  await context.handleStreamingPlaybackEnded(event);

  assert.deepEqual(JSON.parse(JSON.stringify(finalizations)), [{
    reason: 'ended',
    payload: {
      session,
      currentTime: 42,
      duration: 42,
      finishedFully: true,
    },
  }]);
  assert.deepEqual(releases, [{ status: 'stopped', track }]);
  assert.equal(uiUpdates, 1);
});

test('ended hands the queue to a track that needs another sample rate', async () => {
  const track = { path: '/music/a.mp3', title: 'A' };
  const nextTrack = { path: '/music/b.flac', title: 'B' };
  const { context } = loadHelper({
    state: { player: { current: track, listenSession: null, loopActive: false } },
    getPlayerPlaybackSnapshot: () => ({ currentTime: 42, duration: 42 }),
    releasePlaybackOwnership: () => {},
  });
  const played = [];
  context.finalizeListenSession = async () => {};
  context.updatePlayerUi = () => {};
  context.peekNextQueuedTrack = () => nextTrack;
  context.getNextQueuedTrack = () => nextTrack;
  context.playTrackFromPayload = async (queued, options) => played.push({ queued, options });

  await context.handleStreamingPlaybackEnded({
    generation: 3, streamId: 9, trackPath: track.path, currentTime: 42,
    startNextTrackPath: nextTrack.path,
  });

  assert.deepEqual(JSON.parse(JSON.stringify(played)), [
    { queued: nextTrack, options: {
      allowSuspendedAutoplayFallback: true, restartReason: 'next song could not continue the last one',
    } },
  ]);
});

test('play command after terminal EOS opens a fresh generation at frame zero before requesting resume', async () => {
  const track = {
    src: '/track?path=song.flac',
    path: 'C:/Music/song.flac',
    title: 'Song',
  };
  const calls = [];
  const { context } = loadHelper({
    state: {
      player: {
        current: track,
        listenSession: null,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 42,
      duration: 42,
      paused: true,
      ended: true,
      src: track.src,
    }),
    canStartPlaybackInThisTab: () => true,
    seekStreamingPlayback: async (seconds) => { calls.push(['seek', seconds]); },
    resumeStreamingPlayback: async () => { calls.push(['resume']); return true; },
  });

  assert.equal(context.togglePlayerPlayback({ focusTimelineOnResume: false }), true);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(calls, [['seek', 0], ['resume']]);
});

for (const [title, moveFocus, focusesTimeline] of [
  ['a resume that sounds after focus moved elsewhere leaves that focus alone', true, false],
  ['a resume that sounds with focus still where the press was focuses the timeline', false, true],
]) {
  test(title, async () => {
    const body = new FakeElement({ tagName: 'BODY' });
    const elsewhere = new FakeElement({ tagName: 'BUTTON' });
    const playButton = new FakeElement({ tagName: 'BUTTON' });
    const timeline = new FakeElement({ tagName: 'INPUT', type: 'range' });
    const document = { activeElement: playButton, body, querySelectorAll: () => [], addEventListener: () => {} };
    let sound;
    const { context } = loadHelper({
      document,
      playButton,
      timeline,
      audio: new FakeAudioElement({ src: '/track?path=song.flac', duration: 60, currentTime: 5 }),
      canStartPlaybackInThisTab: () => true,
      // The sound starts later than the press: the user may have moved on meanwhile.
      resumeStreamingPlayback: () => new Promise((resolve) => { sound = resolve; }),
    });

    assert.equal(context.togglePlayerPlayback(), true);
    await new Promise((resolve) => setImmediate(resolve));
    if (moveFocus) document.activeElement = elsewhere;
    sound(true);
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(timeline.focusCalls.length, focusesTimeline ? 1 : 0);
  });
}

test('timeline input, keyboard seek, and drag release each issue one streaming seek', () => {
  const seeks = [];
  const documentListeners = new Map();
  const document = {
    activeElement: null,
    querySelectorAll: () => [],
    addEventListener(name, handler) {
      const handlers = documentListeners.get(name) || [];
      handlers.push(handler);
      documentListeners.set(name, handlers);
    },
    dispatch(name, event = {}) {
      for (const handler of documentListeners.get(name) || []) handler(event);
    },
  };
  const timelineParent = new FakeElement();
  const timeline = new FakeElement({ tagName: 'INPUT', type: 'range' });
  timeline.parentElement = timelineParent;
  const progress = new Map();
  timeline.style = { setProperty: (name, value) => progress.set(name, value) };
  const { context } = loadHelper({
    document,
    timeline,
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 20, duration: 60, paused: false, ended: false, src: '/track?path=song.flac',
    }),
    seekStreamingPlayback: (seconds) => { seeks.push(seconds); },
  });
  timeline.rectangle = { ...timeline.rectangle, left: 0, width: 60 };
  timelineParent.rectangle = { ...timelineParent.rectangle, left: 0, width: 60 };
  context.attachPlayerEvents();
  timeline.value = '30';

  timeline.dispatch('input');
  assert.deepEqual(seeks, [30]);
  context.handlePlayerTimelineKeydown({
    key: 'ArrowLeft', defaultPrevented: false, altKey: false, ctrlKey: false, metaKey: false,
    shiftKey: false, preventDefault() {}, stopPropagation() {},
  });
  assert.deepEqual(seeks, [30, 19]);

  timelineParent.dispatch('pointerdown', {
    target: timeline, clientX: 40, preventDefault() {},
  });
  timeline.value = '45';
  timeline.dispatch('input');
  document.dispatch('pointermove', { clientX: 45 });
  timeline.value = '50';
  timeline.dispatch('input');
  document.dispatch('pointermove', { clientX: 50 });
  assert.equal(progress.get('--player-seek-progress'), `${50 / 60 * 100}%`,
    'thin seek progress must follow the pointer without waiting for an audio tick');
  timeline.value = '47';
  timeline.dispatch('input');
  assert.deepEqual(seeks, [30, 19], 'drag previews must not restart the decoder');
  context.updatePlayerUi();
  assert.equal(
    timeline.value,
    '50',
    'the native range value must not pull the wrapper-owned drag cursor backward',
  );
  document.dispatch('pointerup', { clientX: 50 });
  assert.deepEqual(seeks, [30, 19, 50], 'drag release performs exactly one seek at the final offset');
  timelineParent.dispatch('pointerdown', { clientX: 35, preventDefault() {} });
  document.dispatch('pointercancel');
  assert.equal(context.state.player.timelineDragging, false);
  assert.equal(context.state.player.timelineDragPreviewSeconds, null);
  assert.deepEqual(seeks, [30, 19, 50], 'cancelled touch must not seek');
});

test('pause and seek rejections are observed by the streaming diagnostics boundary', async () => {
  const observed = [];
  const rejection = new Error('streaming control failed');
  const snapshot = {
    currentTime: 20, duration: 60, paused: false, ended: false, src: '/track?path=song.flac',
  };
  const { context, playButton, timeline } = loadHelper({
    getPlayerPlaybackSnapshot: () => snapshot,
    pauseStreamingPlayback: () => Promise.reject(rejection),
    resumeStreamingPlayback: () => Promise.resolve(true),
    seekStreamingPlayback: () => Promise.reject(rejection),
    observeStreamingFacadeCallback: (result, source) => {
      observed.push({ result, source });
      void result.catch(() => {});
    },
  });
  context.attachPlayerEvents();

  playButton.dispatch('click');
  timeline.value = '30';
  timeline.dispatch('input');
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(observed.map(({ source }) => source), [
    'pause-control-error',
    'seek-control-error',
  ]);
  assert.ok(observed.every(({ result }) => result && typeof result.then === 'function'));
});

test('playTrackFromPayload claims ownership and dispatches streaming start without assigning native src', async () => {
  const nativeSrcAssignments = [];
  const audio = new FakeAudioElement({ src: '' });
  const originalSetAttribute = audio.setAttribute.bind(audio);
  audio.setAttribute = (name, value) => {
    if (name === 'src') nativeSrcAssignments.push(String(value));
    originalSetAttribute(name, value);
  };
  const ownershipClaims = [];
  const streamingStarts = [];
  const { context } = loadHelper({
    audio,
    canStartPlaybackInThisTab(track) {
      ownershipClaims.push(track);
      return true;
    },
    async startStreamingTrack(track, options) {
      streamingStarts.push({ track, options });
    },
  });
  const track = {
    path: 'C:\\Music\\Streaming.flac',
    src: '/track?path=Streaming.flac',
    title: 'Streaming',
    durationSeconds: 42,
  };

  await context.playTrackFromPayload(track, { autoplay: true });

  assert.deepEqual(ownershipClaims, [track]);
  assert.equal(streamingStarts.length, 1);
  assert.strictEqual(streamingStarts[0].track, track);
  assert.deepEqual(nativeSrcAssignments, []);
});

// A first press while another client's claim was held started the song and
// stopped it 6 ms later on the refusal. With another client known to play, the press waits for the
// answer: refused, nothing starts (the overlay shows Play here); granted (the holder went silent), it plays.
for (const granted of [false, true]) {
  test(`with another client known to play, a press ${granted ? 'that the server grants plays after the answer' : 'that the server refuses starts nothing'}`, async () => {
    const order = [];
    let answer;
    const { context } = loadHelper({
      isPlaybackLockedByAnotherTab: () => true,
      canStartPlaybackInThisTab: () => new Promise((resolve) => { answer = resolve; }),
      async startStreamingTrack(track) { order.push('start'); return { track }; },
    });
    const track = { path: 'C:\Music\Pressed.flac', src: '/track?path=Pressed.flac', title: 'Pressed', durationSeconds: 42 };

    const press = context.playTrackFromPayload(track, { autoplay: true });
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(order, [], 'nothing starts before the server answers');
    order.push('answer');
    answer(granted);
    await press;
    assert.deepEqual(order, granted ? ['answer', 'start'] : ['answer']);
  });
}

test('BFCache resume uses consumed ownership once and opens one listen at the saved offset', async () => {
  const streamingStarts = [];
  const listenStarts = [];
  let owned = true;
  const { context } = loadHelper({
    isActivePlaybackOwner: () => owned,
    canStartPlaybackInThisTab: () => assert.fail('consumed ownership must not issue a second claim'),
    async startStreamingTrack(track, options) {
      streamingStarts.push({ track, options });
    },
    resumeListenSessionPlayback(track, startSeconds) {
      listenStarts.push({ track, startSeconds });
      return Promise.resolve(null);
    },
  });
  const track = {
    path: 'C:/Music/restored.flac',
    src: '/track?path=restored.flac',
    title: 'Restored',
    artist: 'Artist',
    album: 'Album',
  };
  context.state.player.current = track;

  assert.equal(await context.resumePlayerPlaybackFromPageCache({ currentTime: 37.25 }), true);
  assert.equal(streamingStarts.length, 1);
  assert.strictEqual(streamingStarts[0].track, track);
  assert.equal(streamingStarts[0].options.startSeconds, 37.25);
  assert.equal(streamingStarts[0].options.autoplay, true);
  assert.equal(listenStarts.length, 1);
  assert.strictEqual(listenStarts[0].track, track);
  assert.equal(listenStarts[0].startSeconds, 37.25);

  owned = false;
  assert.equal(await context.resumePlayerPlaybackFromPageCache({ currentTime: 41 }), false);
  assert.equal(streamingStarts.length, 1);
  assert.equal(listenStarts.length, 1);
});

test('without a claim a press loads its stream silently while the server is asked', async () => {
  let resolveClaim;
  const claim = new Promise((resolve) => { resolveClaim = resolve; });
  const streamingStarts = [];
  let pauses = 0;
  const { context } = loadHelper({
    canStartPlaybackInThisTab: () => claim,
    startStreamingTrack: async (track) => { streamingStarts.push(track); },
    pauseStreamingPlayback: () => { pauses += 1; },
  });

  const pendingStart = context.playTrackFromPayload({
    path: 'C:/Music/awaited.flac', src: '/track?path=awaited.flac', title: 'Awaited',
  }, { autoplay: true });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(streamingStarts.length, 1, 'loading; the audio thread holds it until the grant');

  resolveClaim(true);
  assert.equal(await pendingStart, true);
  assert.equal(streamingStarts.length, 1);
  assert.equal(pauses, 0);
});

test('CUE playback waits for its segment reference before opening the shared stream', async () => {
  let resolveClaim;
  const claim = new Promise((resolve) => { resolveClaim = resolve; });
  const streamingStarts = [];
  const listenStarts = [];
  const ownership = { activeClaim: null };
  const { context } = loadHelper({
    canStartPlaybackInThisTab: () => claim,
    getPlaybackOwnershipState: () => ownership,
    startStreamingTrack: async (track) => { streamingStarts.push(track); },
    resumeListenSessionPlayback: (track) => {
      listenStarts.push(track);
      return Promise.resolve(null);
    },
  });
  const track = {
    path: 'cue:logical-track',
    cueSegmentRef: 'cue:logical-track',
    src: '/track?cue=cue%3Alogical-track',
    title: 'Logical CUE track',
  };

  const pendingStart = context.playTrackFromPayload(track, { autoplay: true });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(streamingStarts, []);

  ownership.activeClaim = { track: { playbackRef: 'cue-playback-ref' } };
  resolveClaim(true);

  assert.equal(await pendingStart, true);
  assert.equal(streamingStarts[0].playbackRef, 'cue-playback-ref');
  assert.equal(listenStarts[0].playbackRef, 'cue-playback-ref');
});

// FTC-PLAYER-031: in the browser the stream of a removed file starts loading while its claim is asked, and may
// fail, hang or never return. The claim's 404 decides: the press goes no further, and the pressed song becomes
// the player's, which says it cannot play it.
test('a pressed song the server found no file for becomes the unplayable song of the player, whatever its stream does', async () => {
  const gone = { path: 'C:/Music/gone.mp3', src: '/track?path=gone.mp3', title: 'Gone' };
  let finishStart;
  const { context } = loadHelper({
    getPlaybackOwnershipState: () => ({ activeClaim: null }),
    canStartPlaybackInThisTab: () => new Promise(() => {}),
    startStreamingTrack: () => new Promise((resolve) => { finishStart = resolve; }),
  });

  const pressed = context.playTrackFromPayload(gone, { autoplay: true });
  await new Promise((resolve) => setImmediate(resolve));
  context.showUnplayablePlayerTrack(gone);

  assert.equal(context.state.player.current, gone);
  assert.equal(context.state.player.selectedTrack, null);
  assert.equal(context.resolvePlayerUiStatus(context.getPlayerPlaybackSnapshot()).trackUnplayable, true);
  finishStart(null);
  assert.equal(await pressed, false, 'the press ends quietly: the player already says why');
  assert.equal(context.state.player.current, gone);
});

test('an app with its own claim starts nothing before the server answers, as its sound cannot be held', async () => {
  let resolveClaim;
  const claim = new Promise((resolve) => { resolveClaim = resolve; });
  const streamingStarts = [];
  const { context } = loadHelper({
    loadsSilentlyWhileAsking: () => false,
    canStartPlaybackInThisTab: () => claim,
    startStreamingTrack: async (track) => { streamingStarts.push(track); },
  });

  const pendingStart = context.playTrackFromPayload({
    path: 'C:/Music/native.flac', src: '/track?path=native.flac', title: 'Native',
  }, { autoplay: true });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(streamingStarts.length, 0);

  resolveClaim(false);
  assert.equal(await pendingStart, false);
  assert.equal(streamingStarts.length, 0);
});

test('a refused claim stops the stream it loaded silently and no longer shows it as pressed', async () => {
  const streamingStarts = [];
  let pauses = 0;
  const { context } = loadHelper({
    canStartPlaybackInThisTab: async () => false,
    startStreamingTrack: async (track) => { streamingStarts.push(track); },
    pauseStreamingPlayback: () => { pauses += 1; },
  });

  assert.equal(await context.playTrackFromPayload({
    path: 'C:/Music/refused.flac', src: '/track?path=refused.flac', title: 'Refused',
  }, { autoplay: true }), false);
  assert.deepEqual([streamingStarts.length, pauses], [1, 1]);
  assert.equal(context.state.player.selectedTrack ?? null, null);
});

test('a tab that holds the claim switches songs without waiting for the renewal', async () => {
  let resolveClaim;
  const claim = new Promise((resolve) => { resolveClaim = resolve; });
  const streamingStarts = [];
  const { context } = loadHelper({
    holdsPlaybackClaim: () => true,
    canStartPlaybackInThisTab: () => claim,
    startStreamingTrack: async (track) => { streamingStarts.push(track); },
  });

  const pendingStart = context.playTrackFromPayload({
    path: 'C:/Music/switched.flac', src: '/track?path=switched.flac', title: 'Switched',
  }, { autoplay: true });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(streamingStarts.length, 1, 'nobody else can have started: instant');
  resolveClaim(true);
  assert.equal(await pendingStart, true);
});

test('different-track selection cancels optional waveform work before awaiting ownership', async () => {
  let resolveClaim;
  const claim = new Promise((resolve) => { resolveClaim = resolve; });
  const current = { path: 'C:/Music/current.flac', src: '/track?path=current.flac' };
  const events = [];
  const { context } = loadHelper({
    state: {
      player: {
        current,
        streaming: { generation: 7 },
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    cancelStreamingWaveformGeneration: (generation) => events.push(`cancel:${generation}`),
    canStartPlaybackInThisTab: () => { events.push('claim'); return claim; },
    startStreamingTrack: async () => { events.push('stream'); },
    pauseStreamingPlayback: () => { events.push('pause'); },
  });

  const pendingStart = context.playTrackFromPayload({
    path: 'C:/Music/next.flac', src: '/track?path=next.flac', title: 'Next',
  });

  assert.deepEqual(events.slice(0, 2), ['cancel:7', 'claim']);
  resolveClaim(false);
  assert.equal(await pendingStart, false);
  assert.deepEqual(events, ['cancel:7', 'claim', 'stream', 'pause'], 'loaded silently, refused, paused');
});

test('same-track and malformed selections do not cancel current waveform work', async () => {
  const current = { path: 'C:/Music/current.flac', src: '/track?path=current.flac' };
  const cancellations = [];
  const starts = [];
  const { context } = loadHelper({
    state: {
      player: {
        current,
        streaming: { generation: 7 },
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    cancelStreamingWaveformGeneration: (generation) => cancellations.push(generation),
    canStartPlaybackInThisTab: () => true,
    startStreamingTrack: async (track) => { starts.push(track); },
  });

  assert.equal(await context.playTrackFromPayload(current), true);
  assert.equal(await context.playTrackFromPayload({ path: '', src: '' }), false);
  assert.deepEqual(cancellations, []);
  assert.deepEqual(starts, [current]);
});

test('resume prepares its sound inside the press while the server is asked, and resumes only once', async () => {
  let resolveClaim;
  const claim = new Promise((resolve) => { resolveClaim = resolve; });
  let resumeCalls = 0;
  const { context } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 12, duration: 60, paused: true, ended: false, src: '/track?path=song.flac',
    }),
    canStartPlaybackInThisTab: () => claim,
    resumeStreamingPlayback: async () => { resumeCalls += 1; return true; },
  });

  assert.equal(context.togglePlayerPlayback({ focusTimelineOnResume: false }), true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(resumeCalls, 1, 'the audio thread holds it until the grant');

  resolveClaim(true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(resumeCalls, 1);
});

test('an app with its own claim resumes only once the server answers', async () => {
  let resumeCalls = 0;
  const { context } = loadHelper({
    loadsSilentlyWhileAsking: () => false,
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 12, duration: 60, paused: true, ended: false, src: '/track?path=song.flac',
    }),
    canStartPlaybackInThisTab: async () => false,
    resumeStreamingPlayback: async () => { resumeCalls += 1; return true; },
  });

  context.togglePlayerPlayback({ focusTimelineOnResume: false });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(resumeCalls, 0);
});

test('a refused resume is paused again', async () => {
  let resumeCalls = 0;
  let pauses = 0;
  const { context } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 12, duration: 60, paused: true, ended: false, src: '/track?path=song.flac',
    }),
    canStartPlaybackInThisTab: async () => false,
    resumeStreamingPlayback: async () => { resumeCalls += 1; return true; },
    pauseStreamingPlayback: () => { pauses += 1; },
  });

  context.togglePlayerPlayback({ focusTimelineOnResume: false });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual([resumeCalls, pauses], [1, 1]);
});

test('pause keeps the claim through its listen effects, then gives it back', async () => {
  let resolveEffects;
  const pendingEffects = new Promise((resolve) => { resolveEffects = resolve; });
  const order = [];
  const { context } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 12, duration: 60, paused: false, ended: false, src: '/track?path=song.flac',
    }),
    pauseStreamingPlayback: async () => { order.push('audio-stopped'); },
    persistPausedListenSession: async () => {
      order.push('listen-effects-started');
      await pendingEffects;
      order.push('listen-effects-finished');
    },
    releasePlaybackOwnership: async () => { order.push('claim-released'); },
  });

  const pause = context.pausePlayerPlaybackForHandoff();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(order, ['audio-stopped', 'listen-effects-started']);
  resolveEffects();
  assert.equal(await pause, true);
  assert.deepEqual(order, [
    'audio-stopped',
    'listen-effects-started',
    'listen-effects-finished',
    'claim-released',
  ]);
});

test('terminal playback finalizes listen effects before releasing ownership', async () => {
  const order = [];
  const track = { path: 'C:/Music/song.flac', src: '/track?path=song.flac' };
  const { context } = loadHelper({
    state: {
      player: {
        current: track,
        listenSession: { id: 'listen-session' },
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {},
    },
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 60, duration: 60, paused: true, ended: true, src: track.src,
    }),
    finalizeListenSession: async () => { order.push('listen-finalized'); },
    releasePlaybackOwnership: async () => { order.push('claim-released'); },
  });

  await context.handleStreamingPlaybackEnded({
    generation: 1,
    streamId: 1,
    trackPath: track.path,
    currentTime: 60,
  });

  assert.deepEqual(order, ['listen-finalized', 'claim-released']);
});

test('ownership denial leaves streaming, current track, and native src untouched', async () => {
  const current = { path: 'C:\\Music\\Current.flac', title: 'Current' };
  const audio = new FakeAudioElement({ src: '' });
  const nativeSrcAssignments = [];
  const originalSetAttribute = audio.setAttribute.bind(audio);
  audio.setAttribute = (name, value) => {
    if (name === 'src') nativeSrcAssignments.push(String(value));
    originalSetAttribute(name, value);
  };
  let streamingStarts = 0;
  const { context } = loadHelper({
    audio,
    state: {
      player: { current, loopActive: false, loopStart: 0, loopEnd: 30, waveform: { renderToken: 0 } },
      utility: { loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '', selectedLoopDetailMode: '', activeTab: '' },
    },
    canStartPlaybackInThisTab: () => false,
    async startStreamingTrack() {
      streamingStarts += 1;
    },
  });

  await context.playTrackFromPayload({
    path: 'C:\\Music\\Denied.flac', src: '/track?path=Denied.flac', title: 'Denied',
  });

  assert.equal(streamingStarts, 0);
  assert.strictEqual(context.state.player.current, current);
  assert.deepEqual(nativeSrcAssignments, []);
});

test('streaming start rejection stays inspectable and never falls back to native src', async () => {
  const audio = new FakeAudioElement({ src: '' });
  const nativeSrcAssignments = [];
  const originalSetAttribute = audio.setAttribute.bind(audio);
  audio.setAttribute = (name, value) => {
    if (name === 'src') nativeSrcAssignments.push(String(value));
    originalSetAttribute(name, value);
  };
  const failure = new Error('streaming transport rejected');
  const { context } = loadHelper({
    audio,
    canStartPlaybackInThisTab: () => true,
    startStreamingTrack: async () => { throw failure; },
  });

  await assert.rejects(
    context.playTrackFromPayload({
      path: 'C:\\Music\\Rejected.flac', src: '/track?path=Rejected.flac', title: 'Rejected',
    }),
    (error) => error === failure,
  );
  assert.deepEqual(nativeSrcAssignments, []);
});

test('an expired opaque track waits for its refreshed playback reference before streaming', async () => {
  const ownership = { activeClaim: null };
  const streamed = [];
  const track = {
    path: 'opaque-resume-token',
    mediaRef: 'opaque-resume-token',
    playbackRef: 'expired-playback-ref',
    playbackRefExpiresAt: '2000-01-01T00:00:00Z',
    src: '/playback/artwork/opaque-resume-token',
    title: 'Member track',
  };
  const { context } = loadHelper({
    getPlaybackOwnershipState: () => ownership,
    async canStartPlaybackInThisTab() {
      ownership.activeClaim = {
        track: { playbackRef: 'refreshed-playback-ref' },
      };
      return true;
    },
    async startStreamingTrack(streamTrack) {
      streamed.push(streamTrack);
      return { role: 'current', streamId: 1, generation: 1, track: streamTrack };
    },
  });

  assert.equal(await context.playTrackFromPayload(track), true);
  assert.equal(streamed.length, 1);
  assert.equal(streamed[0].playbackRef, 'refreshed-playback-ref');
  assert.equal(track.playbackRef, 'expired-playback-ref');
});

test('a stale rapid-selection start completion cannot replace the newer streaming track', async () => {
  const createDeferred = () => {
    let resolve;
    const promise = new Promise((nextResolve) => { resolve = nextResolve; });
    return { promise, resolve };
  };
  const firstStart = createDeferred();
  const secondStart = createDeferred();
  const starts = [firstStart, secondStart];
  const audio = new FakeAudioElement({ src: '' });
  const nativeSrcAssignments = [];
  const originalSetAttribute = audio.setAttribute.bind(audio);
  audio.setAttribute = (name, value) => {
    if (name === 'src') nativeSrcAssignments.push(String(value));
    originalSetAttribute(name, value);
  };
  const listenTracks = [];
  const nowPlayingTracks = [];
  const uiCurrentPaths = [];
  let startIndex = 0;
  const { context } = loadHelper({
    audio,
    canStartPlaybackInThisTab: () => true,
    startStreamingTrack: () => starts[startIndex++].promise,
    resumeListenSessionPlayback: async (track) => {
      listenTracks.push(track);
      return { track };
    },
    maybeSendNowPlaying: async (track) => {
      nowPlayingTracks.push(track);
    },
  });
  context.updatePlayerUi = () => {
    uiCurrentPaths.push(String(context.state.player.current?.path || ''));
  };
  const olderTrack = {
    path: 'C:\\Music\\Older.flac', src: '/track?path=Older.flac', title: 'Older',
  };
  const newerTrack = {
    path: 'C:\\Music\\Newer.flac', src: '/track?path=Newer.flac', title: 'Newer',
  };

  const olderResult = context.playTrackFromPayload(olderTrack);
  await new Promise((resolve) => setImmediate(resolve));
  const newerResult = context.playTrackFromPayload(newerTrack);
  secondStart.resolve({ role: 'current', streamId: 2, generation: 2 });
  await newerResult;
  firstStart.resolve({ role: 'current', streamId: 1, generation: 1 });
  await olderResult;
  await new Promise((resolve) => setImmediate(resolve));

  assert.strictEqual(context.state.player.current, newerTrack);
  assert.deepEqual(listenTracks, [newerTrack]);
  assert.deepEqual(nowPlayingTracks, [newerTrack]);
  assert.equal(uiCurrentPaths.length, 2);
  assert.equal(uiCurrentPaths.every((path) => path === newerTrack.path), true);
  assert.deepEqual(nativeSrcAssignments, []);
  assert.equal(audio.playCalls, 0);
});

test('playTrackFromPayload reconciles a promoted-current notification exactly once before continuity scheduling', async () => {
  const outgoing = {
    path: 'C:\\Music\\Outgoing.flac', src: '/track?path=Outgoing.flac', title: 'Outgoing',
  };
  const replacement = {
    path: 'C:\\Music\\Replacement.flac', src: '/track?path=Replacement.flac', title: 'Replacement',
  };
  const adjacent = {
    path: 'C:\\Music\\Adjacent.flac', src: '/track?path=Adjacent.flac', title: 'Adjacent',
  };
  const audio = new FakeAudioElement({ paused: false, src: '' });
  const starts = [];
  const scheduled = [];
  const listenTracks = [];
  const nowPlayingTracks = [];
  const uiCurrentPaths = [];
  const promotedCurrent = {
    role: 'current', generation: 4, streamId: 12, track: replacement, firstFrameNotified: true,
  };
  const { context } = loadHelper({
    audio,
    state: {
      player: { current: outgoing, loopActive: false, loopStart: 0, loopEnd: 30, waveform: { renderToken: 0 } },
      utility: { loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '', selectedLoopDetailMode: '', activeTab: '' },
    },
    canStartPlaybackInThisTab: () => true,
    async startStreamingTrack(track, options) {
      starts.push({ track, options });
      return promotedCurrent;
    },
    peekNextQueuedTrack: () => adjacent,
    async scheduleStreamingContinuity(track) {
      scheduled.push(track);
    },
    async resumeListenSessionPlayback(track) {
      listenTracks.push(track);
      return { track };
    },
    async maybeSendNowPlaying(track) {
      nowPlayingTracks.push(track);
    },
  });
  context.updatePlayerUi = () => {
    uiCurrentPaths.push(String(context.state.player.current?.path || ''));
  };
  const repeatedFirstFrame = {
    generation: promotedCurrent.generation,
    streamId: promotedCurrent.streamId,
    trackPath: replacement.path,
  };

  await context.playTrackFromPayload(replacement, { autoplay: true });
  assert.deepEqual(
    scheduled,
    [adjacent],
    'selected-track synchronization reconciles the replacement first frame',
  );
  await context.handleStreamingPlaybackFirstFrame(repeatedFirstFrame);
  await context.handleStreamingPlaybackFirstFrame(repeatedFirstFrame);
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(starts.length, 1, 'reconciliation never reopens the already-current stream');
  assert.strictEqual(starts[0].track, replacement);
  assert.deepEqual(scheduled, [adjacent], 'the promoted current prepares its adjacent queued-next once');
  assert.deepEqual(listenTracks, [replacement]);
  assert.deepEqual(nowPlayingTracks, [replacement]);
  // Made current, its first frame (the player changes to it as it sounds), and the press's end; the
  // repeated first frames redraw nothing.
  assert.deepEqual(uiCurrentPaths, [replacement.path, replacement.path, replacement.path]);
  assert.equal(audio.playCalls, 0, 'reconciliation never returns to native audio playback');
});

test('streaming first-frame scheduling peeks exactly one queued track', async () => {
  const nextTrack = { path: 'C:\\Music\\Next.flac', durationSeconds: 30 };
  let peekCalls = 0;
  const scheduled = [];
  const { context } = loadHelper({
    peekNextQueuedTrack() {
      peekCalls += 1;
      return nextTrack;
    },
    async scheduleStreamingContinuity(track) {
      scheduled.push(track);
    },
  });

  await context.handleStreamingPlaybackFirstFrame({ generation: 1, streamId: 7 });

  assert.equal(peekCalls, 1);
  assert.deepEqual(scheduled, [nextTrack]);
});

test('a first-frame schedule that never settles stops holding its stream, so a later first frame schedules again', async () => {
  const nextTrack = { path: 'C:\\Music\\Next.flac', durationSeconds: 30 };
  const timers = [];
  const scheduled = [];
  const { context } = loadHelper({
    peekNextQueuedTrack: () => nextTrack,
    setTimeout: (callback, delay, ...args) => timers.push({ fire: () => callback(...args), delay }),
    clearTimeout: () => {},
    scheduleStreamingContinuity(track) {
      scheduled.push(track);
      return scheduled.length === 1 ? new Promise(() => {}) : Promise.resolve();
    },
  });
  const firstFrame = { generation: 1, streamId: 7 };

  const stuck = context.handleStreamingPlaybackFirstFrame(firstFrame);
  await new Promise(setImmediate);
  assert.equal(await Promise.race([context.handleStreamingPlaybackFirstFrame(firstFrame).then(() => 'settled'),
    new Promise(resolve => setImmediate(resolve, 'held'))]), 'held', 'before the deadline the stream stays pending');
  timers[0].fire();
  await stuck;

  await context.handleStreamingPlaybackFirstFrame(firstFrame);
  await context.handleStreamingPlaybackFirstFrame(firstFrame);

  assert.deepEqual(timers.map(({ delay }) => delay), [2000, 2000]);
  assert.deepEqual(scheduled, [nextTrack, nextTrack],
    'the stuck schedule is retried once, and the settled retry ends further scheduling');
});

test('natural queued-next scheduling carries the queue owner consecutive-album qualification', async () => {
  const outgoing = { path: 'C:\\Music\\Album\\01.flac', durationSeconds: 30 };
  const incoming = { path: 'C:\\Music\\Album\\02.flac', durationSeconds: 30 };
  const third = { path: 'C:\\Music\\Other\\01.flac', durationSeconds: 30 };
  const queue = [incoming, third];
  const scheduled = [];
  const { context } = loadHelper({
    state: {
      player: { current: outgoing, loopActive: false, loopStart: 0, loopEnd: 30, waveform: { renderToken: 0 } },
      utility: { loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '', selectedLoopDetailMode: '', activeTab: '' },
    },
    peekNextQueuedTrack: () => queue[0] || null,
    getNextQueuedTrack: () => queue.shift() || null,
    isConsecutiveAlbumSuccessor: (track) => track === incoming,
    async scheduleStreamingContinuity(track, options) {
      scheduled.push({ path: track.path, options: { ...options } });
    },
  });

  await context.handleStreamingPlaybackFirstFrame({ generation: 1, streamId: 7, trackPath: outgoing.path });
  await context.handleStreamingPlaybackBoundary({
    generation: 1, outgoingStreamId: 7, incomingStreamId: 8,
    outgoingTrackPath: outgoing.path, incomingTrackPath: incoming.path,
  });

  assert.deepEqual(scheduled, [
    { path: incoming.path, options: { kind: 'queued-next', startSeconds: 0, consecutiveAlbumBoundary: true } },
    { path: third.path, options: { kind: 'queued-next', startSeconds: 0, consecutiveAlbumBoundary: false } },
  ]);
});

test('changing tracks clears an outgoing timeline drag preview', () => {
  const { context } = loadHelper();
  context.state.player.timelineDragging = true;
  context.state.player.timelineDragPreviewSeconds = 210;
  context.setCurrentPlayerTrack({ path: 'next.flac', durationSeconds: 300 });
  assert.equal(context.state.player.timelineDragging, false);
  assert.equal(context.state.player.timelineDragPreviewSeconds, null);
});

// The waveform loader names the song by the playback reference the current track carries
// (player-waveform-peaks.js), so the track must be current with its reference when it is asked.
test('changing to an opaque member track asks its waveform while the track and its reference are current', () => {
  const asked = [];
  let context;
  ({ context } = loadHelper({
    loadPlayingWaveformPeaks: (identity) => {
      asked.push({ identity, playbackRef: context.state.player.current?.playbackRef });
    },
  }));
  context.state.player.streaming = { generation: 7 };
  const track = {
    path: 'opaque-resume-token',
    mediaRef: 'opaque-resume-token',
    playbackRef: 'opaque-playback-ref',
    durationSeconds: 300,
  };

  context.setCurrentPlayerTrack(track, { persist: false });

  assert.deepEqual(asked, [{ identity: track.path, playbackRef: track.playbackRef }]);
});

test('streaming boundary consumes the queued track exactly once', async () => {
  const nextTrack = { path: 'C:\\Music\\Next.flac', durationSeconds: 30 };
  let consumeCalls = 0;
  const { context } = loadHelper({
    getNextQueuedTrack() {
      consumeCalls += 1;
      return nextTrack;
    },
  });

  await context.handleStreamingPlaybackBoundary({
    generation: 1,
    outgoingStreamId: 7,
    incomingStreamId: 8,
  });

  assert.equal(consumeCalls, 1);
});

test('duplicate streaming boundary notification is an idempotent queue no-op', async () => {
  const outgoing = { path: 'C:\\Music\\Outgoing.flac', durationSeconds: 30 };
  const incoming = { path: 'C:\\Music\\Incoming.flac', durationSeconds: 30 };
  let consumeCalls = 0;
  const { context } = loadHelper({
    state: {
      player: { current: outgoing, loopActive: false, loopStart: 0, loopEnd: 30, waveform: { renderToken: 0 } },
      utility: { loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '', selectedLoopDetailMode: '', activeTab: '' },
    },
    peekNextQueuedTrack: () => incoming,
    getNextQueuedTrack() { consumeCalls += 1; return incoming; },
  });
  const boundary = {
    generation: 7, outgoingStreamId: 41, incomingStreamId: 42,
    outgoingTrackPath: outgoing.path, incomingTrackPath: incoming.path, renderedFrame: 1440000,
  };

  await context.handleStreamingPlaybackBoundary(boundary);
  await context.handleStreamingPlaybackBoundary(boundary);

  assert.equal(consumeCalls, 1);
  assert.strictEqual(context.state.player.current, incoming);
});

test('queued boundary hands off listen side effects exactly once at the processor offset', async () => {
  const outgoing = { path: 'C:\\Music\\Outgoing.flac', src: '/track?path=outgoing.flac', durationSeconds: 31 };
  const incoming = { path: 'C:\\Music\\Incoming.flac', src: '/track?path=incoming.flac', durationSeconds: 30 };
  const outgoingSession = { track: outgoing, completionState: '', segmentActive: true };
  const incomingSession = { track: incoming, completionState: '', segmentActive: true };
  const exactOutgoingSnapshot = {
    currentTime: 30.625,
    duration: 31,
    paused: false,
    ended: false,
    src: outgoing.src,
    mode: 'streaming',
  };
  let consumeCalls = 0;
  const finalizations = [];
  const listenStarts = [];
  const nowPlaying = [];
  const { context } = loadHelper({
    state: {
      player: {
        current: outgoing,
        listenSession: outgoingSession,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    getTrackIdentity: (track) => `${String(track?.path || '')}::${String(track?.src || '')}`,
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 0.125,
      duration: incoming.durationSeconds,
      paused: false,
      ended: false,
      src: incoming.src,
      mode: 'streaming',
    }),
    peekNextQueuedTrack: () => incoming,
    getNextQueuedTrack() {
      consumeCalls += 1;
      return incoming;
    },
    finalizeListenSession: async (reason, options) => {
      finalizations.push({ reason, options });
      if (context.state.player.listenSession === options.session) {
        context.state.player.listenSession = null;
      }
    },
    resumeListenSessionPlayback: async (track, startSeconds) => {
      listenStarts.push({ track, startSeconds });
      context.state.player.listenSession = incomingSession;
      return incomingSession;
    },
    maybeSendNowPlaying: async (track, session) => {
      nowPlaying.push({ track, session });
    },
  });
  context.attachPlayerEvents();
  const boundary = {
    generation: 7,
    outgoingStreamId: 41,
    incomingStreamId: 42,
    outgoingTrackPath: outgoing.path,
    incomingTrackPath: incoming.path,
    outgoingPlaybackSnapshot: exactOutgoingSnapshot,
  };

  await context.handleStreamingPlaybackBoundary(boundary);
  await context.handleStreamingPlaybackBoundary(boundary);
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(consumeCalls, 1);
  assert.equal(finalizations.length, 1);
  assert.equal(finalizations[0].reason, 'ended');
  assert.strictEqual(finalizations[0].options.session, outgoingSession);
  assert.equal(finalizations[0].options.currentTime, exactOutgoingSnapshot.currentTime);
  assert.equal(finalizations[0].options.duration, exactOutgoingSnapshot.duration);
  assert.equal(finalizations[0].options.finishedFully, true);
  assert.deepEqual(listenStarts, [{ track: incoming, startSeconds: 0 }]);
  assert.deepEqual(nowPlaying, [{ track: incoming, session: incomingSession }]);
  assert.strictEqual(context.state.player.current, incoming);
});

test('queue mutation invalidates the prepared incoming identity before boundary consumption', async () => {
  const outgoing = { path: 'C:\\Music\\Outgoing.flac' };
  const prepared = { path: 'C:\\Music\\Prepared.flac' };
  const reordered = { path: 'C:\\Music\\Reordered.flac' };
  let next = prepared;
  let consumeCalls = 0;
  const { context } = loadHelper({
    state: {
      player: { current: outgoing, loopActive: false, loopStart: 0, loopEnd: 30, waveform: { renderToken: 0 } },
      utility: { loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '', selectedLoopDetailMode: '', activeTab: '' },
    },
    peekNextQueuedTrack: () => next,
    getNextQueuedTrack() { consumeCalls += 1; return next; },
  });
  await context.handleStreamingPlaybackFirstFrame({ generation: 9, streamId: 51 });
  next = reordered;

  await assert.rejects(context.handleStreamingPlaybackBoundary({
    generation: 9, outgoingStreamId: 51, incomingStreamId: 52,
    outgoingTrackPath: outgoing.path, incomingTrackPath: prepared.path,
  }), /identity|mismatch/i);
  assert.equal(consumeCalls, 0);
  assert.strictEqual(context.state.player.current, outgoing);
});

test('enabling and disabling an A/B loop swaps one continuity role then restores queued-next', async () => {
  const current = { path: 'C:\\Music\\Current.flac', durationSeconds: 30 };
  const queued = { path: 'C:\\Music\\Queued.flac', durationSeconds: 30 };
  const scheduled = [];
  const loopMessages = [];
  const { context, audio } = loadHelper({
    audio: new FakeAudioElement({ currentTime: 12, duration: 30, paused: false }),
    state: {
      player: { current, loopActive: false, loopStart: 10, loopEnd: 14, waveform: { renderToken: 0 } },
      utility: { loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '', selectedLoopDetailMode: '', activeTab: '' },
    },
    getPlayerPlaybackSnapshot: () => ({ currentTime: 12, duration: 30, paused: false, ended: false, src: current.path }),
    peekNextQueuedTrack: () => queued,
    scheduleStreamingContinuity: async (track, options) => { scheduled.push({ track, options }); },
    setStreamingLoop: (...args) => { loopMessages.push(args); },
  });
  context.state.player.loopStart = 10;
  context.state.player.loopEnd = 14;

  context.setLoopActive(true);
  await new Promise((resolve) => setImmediate(resolve));
  context.setLoopBoundary('start', 10);
  context.setLoopBoundary('end', 14);
  context.setLoopActive(false);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(scheduled.map(({ track, options }) => ({
    path: track.path,
    options: { ...options },
  })), [
    { path: current.path, options: { kind: 'whole-track-repeat', startSeconds: 0, endSeconds: 30 } },
    { path: current.path, options: { kind: 'short-loop', startSeconds: 10, endSeconds: 14 } },
    { path: queued.path, options: { kind: 'queued-next', startSeconds: 0, consecutiveAlbumBoundary: false } },
  ]);
  assert.deepEqual(loopMessages, [[false, 10, 14]], 'the engine schedule owns active loop configuration');
  assert.equal(audio.playCalls, 0, 'bottom-player loops never return to native playback');
});

test('enabling the untouched full-track range prepares whole-track repeat from frame zero', async () => {
  const current = { path: 'C:\\Music\\Repeat.flac', durationSeconds: 30 };
  const scheduled = [];
  const { context } = loadHelper({
    audio: new FakeAudioElement({ currentTime: 12, duration: 30, paused: false }),
    state: {
      player: { current, loopActive: false, loopStart: 0, loopEnd: 30, waveform: { renderToken: 0 } },
      utility: { loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '', selectedLoopDetailMode: '', activeTab: '' },
    },
    getPlayerPlaybackSnapshot: () => ({ currentTime: 12, duration: 30, paused: false, ended: false, src: current.path }),
    scheduleStreamingContinuity: async (track, options) => { scheduled.push({ track, options }); },
  });

  context.setLoopActive(true);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(scheduled.map(({ track, options }) => ({ path: track.path, options: { ...options } })), [{
    path: current.path,
    options: { kind: 'whole-track-repeat', startSeconds: 0, endSeconds: 30 },
  }]);
});

test('streaming boundary schedules the third track while optional waveform promotion remains unresolved', async () => {
  const outgoing = { path: 'C:\\Music\\Outgoing.flac', durationSeconds: 30 };
  const incoming = { path: 'C:\\Music\\Incoming.flac', durationSeconds: 30 };
  const third = { path: 'C:\\Music\\Third.flac', durationSeconds: 30 };
  const queue = [incoming, third];
  let consumeCalls = 0;
  let rejectPromotion;
  let promotionSettled = false;
  let boundarySettled = false;
  const promotionCalls = [];
  const scheduled = [];
  const warnings = [];
  const promotion = new Promise((resolve, reject) => {
    rejectPromotion = reject;
  });
  void promotion.then(
    () => { promotionSettled = true; },
    () => { promotionSettled = true; },
  );
  const { context } = loadHelper({
    state: {
      player: {
        current: outgoing,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        waveform: { renderToken: 0, compactPeaks: null },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    peekNextQueuedTrack: () => queue[0] || null,
    getNextQueuedTrack: () => {
      consumeCalls += 1;
      return queue.shift() || null;
    },
    getPlayerPlaybackSnapshot: () => ({
      generation: 7, currentTime: 0, duration: 30, paused: false, ended: false, src: incoming.src || '',
    }),
    promoteWaveformPeaks: (...args) => {
      promotionCalls.push(args);
      return promotion;
    },
    scheduleStreamingContinuity: async (track) => { scheduled.push(track); },
    console: {
      ...console,
      warn: (...args) => { warnings.push(args); },
    },
  });

  const boundary = {
    generation: 7,
    outgoingStreamId: 41,
    incomingStreamId: 42,
    outgoingTrackPath: outgoing.path,
    incomingTrackPath: incoming.path,
  };
  const firstBoundary = context.handleStreamingPlaybackBoundary(boundary);
  void firstBoundary.then(() => { boundarySettled = true; });
  await context.handleStreamingPlaybackBoundary(boundary);
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(promotionSettled, false, 'optional peak promotion remains unresolved');
  assert.equal(boundarySettled, true, 'boundary bookkeeping never awaits optional peak promotion');
  assert.equal(consumeCalls, 1, 'duplicate boundary notification consumes the incoming track once');
  assert.strictEqual(context.state.player.current, incoming);
  assert.deepEqual(scheduled, [third], 'the newly adjacent third track is prepared immediately');
  assert.deepEqual(promotionCalls, [[outgoing.path, incoming.path, 7]]);

  const rejection = new Error('optional compact peaks failed');
  rejectPromotion(rejection);
  await firstBoundary;
  await new Promise((resolve) => setImmediate(resolve));
  await context.handleStreamingPlaybackBoundary(boundary);

  assert.equal(warnings.length, 1, 'optional peak rejection is observed once as a warning');
  assert.match(String(warnings[0][0]), /optional peak promotion failed/i);
  assert.strictEqual(warnings[0][1], rejection);
  assert.equal(consumeCalls, 1, 'settled duplicate boundary remains an exact no-op');
  assert.deepEqual(scheduled, [third], 'settled duplicate boundary does not prepare continuity twice');
  assert.deepEqual(promotionCalls, [[outgoing.path, incoming.path, 7]]);
});

test('streaming boundary identity mismatch fails without consuming or changing current track', async () => {
  const current = { path: 'C:\\Music\\Current.flac', title: 'Current' };
  let consumeCalls = 0;
  const { context } = loadHelper({
    state: {
      player: { current, loopActive: false, loopStart: 0, loopEnd: 30, waveform: { renderToken: 0 } },
      utility: { loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '', selectedLoopDetailMode: '', activeTab: '' },
    },
    getNextQueuedTrack() {
      consumeCalls += 1;
      return { path: 'C:\\Music\\Expected.flac' };
    },
  });

  await assert.rejects(
    context.handleStreamingPlaybackBoundary({
      generation: 1,
      outgoingStreamId: 7,
      incomingStreamId: 8,
      outgoingTrackPath: 'C:\\Music\\Wrong.flac',
      incomingTrackPath: 'C:\\Music\\Unexpected.flac',
    }),
    /identity|mismatch/i,
  );
  assert.equal(consumeCalls, 0);
  assert.strictEqual(context.state.player.current, current);
});

{
  const loopStartInput = new FakeElement({
    tagName: 'INPUT',
    type: 'text',
    value: '12.5',
  });
  const loopEndInput = new FakeElement({
    tagName: 'INPUT',
    type: 'text',
    value: 'stale',
  });
  const document = {
    activeElement: loopStartInput,
    querySelectorAll: () => [],
    addEventListener: () => {},
  };
  const { context, audio, timeline, playButton } = loadHelper({
    document,
    state: {
      player: {
        current: { src: '/track?path=song.flac' },
        loopActive: true,
        loopStart: 10,
        loopEnd: 20,
        saveBusy: false,
        waveform: {
          renderToken: 0,
        },
      },
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
    getPlayerElements: () => ({
      audio,
      timeline,
      play: playButton,
      loopStartInput,
      loopEndInput,
    }),
  });

  context.attachPlayerEvents();
  context.updateLoopInputsFromState();

  assert.equal(loopStartInput.value, '12.5');
  assert.equal(loopEndInput.value, '20');

  loopStartInput.dispatch('change');

  assert.equal(context.state.player.loopStart, 12.5);
  assert.equal(context.state.player.loopEnd, 20);
}

{
  const { context, audio } = loadHelper({
    state: {
      player: {
        current: { src: '/track?path=song.flac' },
        loopActive: true,
        loopStart: 10,
        loopEnd: 20,
        saveBusy: false,
      },
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
    audio: {
      currentTime: 20,
      duration: 60,
    },
  });
  let prevented = false;
  let stopped = false;

  context.handlePlayerTimelineKeydown({
    key: 'ArrowLeft',
    defaultPrevented: false,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    preventDefault() {
      prevented = true;
    },
    stopPropagation() {
      stopped = true;
    },
  });

  assert.equal(prevented, true);
  assert.equal(stopped, true);
  assert.equal(audio.currentTime, 19);
}

{
  const { context, audio } = loadHelper({
    audio: {
      currentTime: 12,
      duration: 60,
    },
  });

  context.handlePlayerTimelineKeydown({
    key: 'ArrowRight',
    defaultPrevented: false,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: true,
    preventDefault() {},
    stopPropagation() {},
  });

  assert.equal(audio.currentTime, 17);
}

{
  const { context, audio } = loadHelper({
    audio: {
      currentTime: 12,
      duration: 60,
    },
  });
  let prevented = false;

  context.handlePlayerTimelineKeydown({
    key: 'ArrowRight',
    defaultPrevented: false,
    altKey: true,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    preventDefault() {
      prevented = true;
    },
    stopPropagation() {},
  });

  assert.equal(prevented, false);
  assert.equal(audio.currentTime, 12);
}

test('server ownership denial pauses the held resume and reports the block', async () => {
  const calls = { showToast: [] };
  const audio = new FakeAudioElement({ paused: true, src: '/track?path=song.flac', duration: 60 });
  const playButton = new FakeElement({ tagName: 'BUTTON' });
  const { context } = loadHelper({
    audio,
    playButton,
    canStartPlaybackInThisTab: async () => {
      calls.showToast.push(['Playback is active in another tab.', 'error', 2800]);
      return false;
    },
  });

  context.attachPlayerEvents();
  playButton.dispatch('click');
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(audio.pauseCalls, 1);
  assert.equal(audio.paused, true);
  assert.deepEqual(calls.showToast, [['Playback is active in another tab.', 'error', 2800]]);
});

{
  const target = new FakeElement({
    tagName: 'BUTTON',
    closestSelector: '.global-player',
  });
  const { context, audio, timeline } = loadHelper({
    audio: {
      currentTime: 20,
      duration: 60,
    },
  });
  let prevented = false;

  context.handlePlayerKeyboardSeek({
    key: 'ArrowLeft',
    target,
    defaultPrevented: false,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    preventDefault() {
      prevented = true;
    },
    stopPropagation() {},
  });

  assert.equal(prevented, true);
  assert.equal(audio.currentTime, 19);
  assert.deepEqual(JSON.parse(JSON.stringify(timeline.focusCalls)), [{ preventScroll: true }]);
}

{
  const target = new FakeElement({
    tagName: 'INPUT',
    type: 'text',
    closestSelector: '.global-player',
  });
  const { context, audio, timeline } = loadHelper({
    audio: {
      currentTime: 20,
      duration: 60,
    },
  });

  context.handlePlayerKeyboardSeek({
    key: 'ArrowLeft',
    target,
    defaultPrevented: false,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    preventDefault() {},
    stopPropagation() {},
  });

  assert.equal(audio.currentTime, 20);
  assert.equal(timeline.focusCalls.length, 0);
}

{
  const audio = new FakeAudioElement({
    currentTime: 57,
    duration: 60,
    paused: true,
    src: '/track?path=song.flac',
  });
  const { context } = loadHelper({
    audio,
    state: {
      player: {
        current: { src: '/track?path=song.flac' },
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: {
          renderToken: 0,
        },
      },
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
  });

  context.setLoopActive(true);

  assert.equal(context.state.player.loopActive, true);
  assert.equal(audio.currentTime, 57, 'streaming loop setup does not seek the legacy audio element');
  assert.equal(context.state.player.loopEnd, 60);
}

test('shared player activation carries path-free reference attributes into playback ownership', async () => {
  const button = new FakeElement({
    tagName: 'BUTTON',
    attributes: {
      'data-src': '/track?ref=opaque-resume-token',
      'data-track-path': 'opaque-resume-token',
      'data-media-ref': 'opaque-resume-token',
      'data-playback-ref': 'opaque-playback-ref',
      'data-playback-ref-expires-at': '2099-01-01T00:00:00Z',
      'data-track-title': 'Path-free song',
      'data-track-artist': 'Artist',
    },
  });
  const document = {
    getElementById(id) { return id === 'track-modal' ? { hidden: true } : null; },
  };
  const { context } = loadHelper({
    document,
    state: {
      player: { current: null, playbackQueue: null },
      utility: {},
    },
  });
  let observed = null;
  context.playTrackFromPayload = async (track) => { observed = track; };

  context.activateSharedTrackButton(button);
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(observed.mediaRef, 'opaque-resume-token');
  assert.equal(observed.playbackRef, 'opaque-playback-ref');
  assert.equal(observed.playbackRefExpiresAt, '2099-01-01T00:00:00Z');
});

test('shared player click awaits accepted streaming-start command before current-track and now-playing effects', async () => {
  const rawTitle = 'Track Two (feat. Guest Singer)';
  const trackPath = 'C:/Music/Artist Alpha/Album Alpha/02 Track.flac';
  const source = `/track?path=${encodeURIComponent(trackPath)}`;
  const playTrackButton = new FakeElement({
    tagName: 'BUTTON',
    attributes: {
      'data-src': source,
      'data-track-path': trackPath,
      'data-track-title': rawTitle,
      'data-track-artist': 'Solo Voice',
      'data-track-album-artist': 'Various Artists',
      'data-track-album': 'Album Alpha',
      'data-track-cover': '',
    },
  });
  const nowPlayingTracks = [];
  const streamingStarts = [];
  const audio = new FakeAudioElement({ src: '' });
  const document = {
    querySelectorAll(selector) {
      return selector === '.play-track-button' ? [playTrackButton] : [];
    },
    getElementById(id) {
      return id === 'track-modal' ? { hidden: true } : null;
    },
    addEventListener() {},
  };
  const { context } = loadHelper({
    audio,
    document,
    state: {
      player: {
        current: null,
        playbackQueue: null,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
    maybeSendNowPlaying: async (track) => {
      nowPlayingTracks.push(track);
    },
    async startStreamingTrack(track) {
      streamingStarts.push(track);
      return { role: 'current', streamId: 7, generation: 1 };
    },
    resumeListenSessionPlayback: () => ({
      then(callback) {
        callback({ started_at: '2026-05-19T00:00:00Z' });
        return Promise.resolve();
      },
    }),
  });

  context.attachPlayerEvents();
  context.attachSharedPlayer();
  playTrackButton.dispatch('click');
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(streamingStarts.length, 1);
  assert.equal(streamingStarts[0].path, trackPath);
  assert.equal(context.state.player.current.title, rawTitle);
  assert.equal(context.state.player.current.artist, 'Solo Voice');
  assert.equal(context.state.player.current.albumArtist, 'Various Artists');
  assert.equal(nowPlayingTracks.length, 1);
  assert.equal(nowPlayingTracks[0].title, rawTitle);
});

{
  const audio = new FakeAudioElement({
    currentTime: 20,
    duration: 60,
    paused: false,
    src: '/track?path=song.flac',
  });
  const { context } = loadHelper({
    audio,
    state: {
      player: {
        current: { src: '/track?path=song.flac' },
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: {
          renderToken: 0,
        },
      },
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
  });

  context.setLoopActive(true);

  assert.equal(audio.currentTime, 20);
}

{
  const currentTrack = {
    src: '/track?path=song1.flac',
    path: 'C:/Music/song1.flac',
    title: 'Song 1',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
  };
  const nextTrack = {
    src: '/track?path=song2.flac',
    path: 'C:/Music/song2.flac',
    title: 'Song 2',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
  };
  const finalTrack = {
    src: '/track?path=song3.flac',
    path: 'C:/Music/song3.flac',
    title: 'Song 3',
    artist: 'Artist',
    album: 'Album',
    coverRef: '',
  };
  const audio = new FakeAudioElement({
    currentTime: 41,
    duration: 42,
    paused: true,
    src: currentTrack.src,
  });
  const nativeSrcAssignments = [];
  const originalSetAttribute = audio.setAttribute.bind(audio);
  audio.setAttribute = (name, value) => {
    if (name === 'src') nativeSrcAssignments.push(String(value));
    originalSetAttribute(name, value);
  };
  const finalizeCalls = [];
  const resumeCalls = [];
  let queueConsumeCalls = 0;
  const { context, playButton } = loadHelper({
    audio,
    state: {
      player: {
        current: currentTrack,
        playbackQueue: {
          tracks: [currentTrack, nextTrack, finalTrack],
          currentIndex: 0,
        },
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: {
          renderToken: 0,
        },
      },
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
    resumeListenSessionPlayback: async (track) => {
      resumeCalls.push(track);
      return { started_at: '2026-05-19T00:00:00Z' };
    },
    finalizeListenSession: async (reason, payload) => {
      finalizeCalls.push([reason, payload]);
    },
    getPlayerPlaybackSnapshot: () => ({
      mode: 'playing',
      currentTime: 41,
      duration: 42,
      paused: false,
      ended: false,
      src: currentTrack.src,
      readyState: 4,
    }),
    getNextQueuedTrack: () => {
      queueConsumeCalls += 1;
      const queue = context.state.player.playbackQueue;
      if (!queue || !Array.isArray(queue.tracks)) return null;
      const nextIndex = Number(queue.currentIndex) + 1;
      if (nextIndex >= queue.tracks.length) return null;
      queue.currentIndex = nextIndex;
      return queue.tracks[nextIndex];
    },
  });

  context.attachPlayerEvents();

  playButton.dispatch('click');
  assert.equal(audio.pauseCalls, 1);
  assert.equal(audio.paused, true);
  assert.deepEqual(resumeCalls, []);

  assert.equal(finalizeCalls.length, 0, 'a stale native ended event must not finalize streaming playback');
  assert.equal(queueConsumeCalls, 0, 'a stale native ended event must not consume the streaming queue');
  assert.strictEqual(context.state.player.current, currentTrack);
  assert.equal(context.state.player.playbackQueue.currentIndex, 0);
  assert.deepEqual(nativeSrcAssignments, []);
  assert.equal(audio.getAttribute('src'), currentTrack.src);
  assert.equal(audio.playCalls, 0);
  assert.deepEqual(resumeCalls, []);
}

test('queued album track click dispatches streaming start without touching native audio', async () => {
  const trackPath = 'C:/Music/Artist/Album/01 Long Song.mp3';
  const trackSource = `/track?path=${encodeURIComponent(trackPath)}`;
  const selectedTrack = {
    src: trackSource,
    path: trackPath,
    title: 'Long Song',
    artist: 'Artist',
    albumArtist: 'Artist',
    album: 'Album',
    coverRef: '',
    durationSeconds: 245,
  };
  const queuedTrack = {
    src: '/track?path=C%3A%2FMusic%2FArtist%2FAlbum%2F02%20Next%20Song.mp3',
    path: 'C:/Music/Artist/Album/02 Next Song.mp3',
    title: 'Next Song',
    artist: 'Artist',
    albumArtist: 'Artist',
    album: 'Album',
    coverRef: '',
  };
  const playTrackButton = new FakeElement({
    tagName: 'BUTTON',
    attributes: {
      'data-src': selectedTrack.src,
      'data-track-path': selectedTrack.path,
      'data-track-title': selectedTrack.title,
      'data-track-artist': selectedTrack.artist,
      'data-track-album-artist': selectedTrack.albumArtist,
      'data-track-album': selectedTrack.album,
      'data-track-cover': selectedTrack.coverRef,
      'data-track-duration-seconds': String(selectedTrack.durationSeconds),
    },
  });
  const audio = new FakeAudioElement({ src: '' });
  const nativeSrcAssignments = [];
  const originalSetAttribute = audio.setAttribute.bind(audio);
  audio.setAttribute = (name, value) => {
    if (name === 'src') nativeSrcAssignments.push(String(value));
    originalSetAttribute(name, value);
  };
  const streamingStarts = [];
  const album = { title: 'Album' };
  const document = {
    querySelectorAll(selector) {
      return selector === '.play-track-button' ? [playTrackButton] : [];
    },
    getElementById(id) {
      return id === 'track-modal' ? { hidden: false } : null;
    },
    addEventListener() {},
  };
  let context;
  ({ context } = loadHelper({
    audio,
    document,
    state: {
      player: {
        current: null,
        playbackQueue: null,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      modalReleases: [album],
      modalReleaseIndex: 0,
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
    setAlbumPlaybackQueue: () => {
      context.state.player.playbackQueue = {
        tracks: [selectedTrack, queuedTrack],
        currentIndex: 0,
      };
    },
    async startStreamingTrack(track) {
      streamingStarts.push(track);
      return { role: 'current', streamId: 11, generation: 2 };
    },
  }));

  context.attachSharedPlayer();
  playTrackButton.dispatch('click');
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(streamingStarts.length, 1);
  assert.equal(streamingStarts[0].path, selectedTrack.path);
  assert.equal(streamingStarts[0].durationSeconds, selectedTrack.durationSeconds);
  assert.equal(audio.playCalls, 0);
  assert.deepEqual(nativeSrcAssignments, []);
  assert.equal(audio.getAttribute('src'), '');
  assert.equal(audio.paused, true);
  assert.equal(context.state.player.current.path, selectedTrack.path);
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.player.playbackQueue)), {
    tracks: [selectedTrack, queuedTrack],
    currentIndex: 0,
  });
});

test('album-row click awaits prepared-start acceptance before installing one first-frame continuity queue', async () => {
  const selectedTrack = {
    src: '/track?path=C%3A%2FMusic%2FArtist%2FAlbum%2F07%20Selected.mp3',
    path: 'C:/Music/Artist/Album/07 Selected.mp3',
    title: 'Selected',
    artist: 'Artist',
    albumArtist: 'Artist',
    album: 'Album',
    coverRef: '',
    durationSeconds: 60,
  };
  const queuedTrack = {
    src: '/track?path=C%3A%2FMusic%2FArtist%2FAlbum%2F08%20Queued.mp3',
    path: 'C:/Music/Artist/Album/08 Queued.mp3',
    title: 'Queued',
    artist: 'Artist',
    albumArtist: 'Artist',
    album: 'Album',
    coverRef: '',
    durationSeconds: 60,
  };
  const album = { title: 'Album' };
  const exactQueue = {
    tracks: [selectedTrack, queuedTrack],
    currentIndex: 0,
  };
  const playTrackButton = new FakeElement({
    tagName: 'BUTTON',
    attributes: {
      'data-src': selectedTrack.src,
      'data-track-path': selectedTrack.path,
      'data-track-title': selectedTrack.title,
      'data-track-artist': selectedTrack.artist,
      'data-track-album-artist': selectedTrack.albumArtist,
      'data-track-album': selectedTrack.album,
      'data-track-cover': selectedTrack.coverRef,
      'data-track-duration-seconds': String(selectedTrack.durationSeconds),
    },
  });
  const document = {
    querySelectorAll(selector) {
      return selector === '.play-track-button' ? [playTrackButton] : [];
    },
    getElementById(id) {
      return id === 'track-modal' ? { hidden: false } : null;
    },
    addEventListener() {},
  };
  const callOrder = [];
  let playbackStartCalls = 0;
  let queueInstallCalls = 0;
  let lifecycleCalls = 0;
  let continuityCalls = 0;
  let pauseCalls = 0;
  let resolvePreparedStart;
  const preparedStart = new Promise((resolve) => {
    resolvePreparedStart = resolve;
  });
  let context;
  ({ context } = loadHelper({
    document,
    state: {
      player: {
        current: null,
        playbackQueue: null,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      modalReleases: [album],
      modalReleaseIndex: 0,
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 0.05,
      duration: selectedTrack.durationSeconds,
      paused: false,
      ended: false,
      src: String(context?.state.player.current?.src || ''),
    }),
    setAlbumPlaybackQueue(receivedAlbum, startingTrackPath) {
      callOrder.push('queue-install');
      queueInstallCalls += 1;
      assert.strictEqual(receivedAlbum, album);
      assert.equal(startingTrackPath, selectedTrack.path);
      context.state.player.playbackQueue = exactQueue;
    },
    async startStreamingTrack(track) {
      callOrder.push('streaming-start');
      playbackStartCalls += 1;
      await preparedStart;
      return {
        role: 'continuity',
        generation: 3,
        streamId: 21,
        track,
        firstFrameNotified: true,
      };
    },
    peekNextQueuedTrack() {
      callOrder.push('first-frame-peek');
      assert.strictEqual(context.state.player.playbackQueue, exactQueue);
      return queuedTrack;
    },
    scheduleStreamingContinuity(track) {
      callOrder.push('continuity-schedule');
      continuityCalls += 1;
      assert.strictEqual(track, queuedTrack);
      return Promise.resolve({ role: 'continuity', streamId: 22 });
    },
    resumeListenSessionPlayback: async () => {
      callOrder.push('lifecycle-start');
      lifecycleCalls += 1;
      return null;
    },
    pauseStreamingPlayback: () => {
      callOrder.push('current-track-toggle');
      pauseCalls += 1;
    },
  }));
  const productionPlayTrackFromPayload = context.playTrackFromPayload;
  context.playTrackFromPayload = (...args) => {
    callOrder.push('play-track-from-payload');
    return productionPlayTrackFromPayload(...args);
  };

  context.attachSharedPlayer();
  playTrackButton.dispatch('click');

  assert.deepEqual(callOrder, [
    'play-track-from-payload',
    'streaming-start',
    'queue-install',
  ]);
  assert.strictEqual(context.state.player.playbackQueue, exactQueue);
  assert.equal(playbackStartCalls, 1);
  assert.equal(queueInstallCalls, 1);
  assert.equal(lifecycleCalls, 0);
  assert.equal(continuityCalls, 0);

  resolvePreparedStart();
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));

  assert.ok(callOrder.indexOf('queue-install') < callOrder.indexOf('first-frame-peek'));
  assert.equal(playbackStartCalls, 1);
  assert.equal(queueInstallCalls, 1);
  assert.equal(lifecycleCalls, 1);
  assert.equal(continuityCalls, 1);

  playTrackButton.dispatch('click');
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(pauseCalls, 1);
  assert.equal(playbackStartCalls, 1);
  assert.equal(queueInstallCalls, 1);
  assert.equal(lifecycleCalls, 1);
  assert.equal(continuityCalls, 1);
  assert.equal(callOrder.at(-1), 'current-track-toggle');
});

test('plain Space intercepts only when foreground playback handles it', async () => {
  const audio = new FakeAudioElement({
    currentTime: 12,
    duration: 60,
    paused: false,
    src: '/track?path=song.flac',
  });
  const { context } = loadHelper({ audio });
  const outsidePlayer = new FakeElement({ tagName: 'DIV' });
  const createSpaceEvent = (target, overrides = {}) => {
    const observed = { prevented: 0, stopped: 0 };
    return {
      event: {
        key: ' ',
        code: 'Space',
        target,
        defaultPrevented: false,
        altKey: false,
        ctrlKey: false,
        metaKey: false,
        shiftKey: false,
        repeat: false,
        preventDefault() {
          observed.prevented += 1;
        },
        stopPropagation() {
          observed.stopped += 1;
        },
        ...overrides,
      },
      observed,
    };
  };

  assert.equal(
    typeof context.handlePlayerKeyboardPlayback,
    'function',
    'player runtime must expose one app-global Space keyboard playback handler',
  );
  const pauseShortcut = createSpaceEvent(outsidePlayer);
  assert.equal(context.handlePlayerKeyboardPlayback(pauseShortcut.event), true);
  assert.equal(audio.pauseCalls, 1);
  assert.equal(audio.playCalls, 0);
  assert.equal(audio.paused, true);
  assert.deepEqual(pauseShortcut.observed, { prevented: 1, stopped: 1 });

  const resumeShortcut = createSpaceEvent(outsidePlayer);
  assert.equal(context.handlePlayerKeyboardPlayback(resumeShortcut.event), true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(audio.pauseCalls, 1);
  assert.equal(audio.playCalls, 1);
  assert.equal(audio.paused, false);
  assert.deepEqual(resumeShortcut.observed, { prevented: 1, stopped: 1 });

  const legacySpacebarShortcut = createSpaceEvent(outsidePlayer, { key: 'Spacebar', code: '' });
  assert.equal(context.handlePlayerKeyboardPlayback(legacySpacebarShortcut.event), true);
  assert.equal(audio.pauseCalls, 2);
  assert.equal(audio.paused, true);
  assert.deepEqual(legacySpacebarShortcut.observed, { prevented: 1, stopped: 1 });

  const codeOnlySpaceShortcut = createSpaceEvent(outsidePlayer, { key: 'Unidentified', code: 'Space' });
  assert.equal(context.handlePlayerKeyboardPlayback(codeOnlySpaceShortcut.event), true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(audio.playCalls, 2);
  assert.equal(audio.paused, false);
  assert.deepEqual(codeOnlySpaceShortcut.observed, { prevented: 1, stopped: 1 });

  const playerTimelineShortcut = createSpaceEvent(new FakeElement({
    tagName: 'INPUT',
    type: 'range',
    attributes: { id: 'player-timeline' },
  }));
  assert.equal(context.handlePlayerKeyboardPlayback(playerTimelineShortcut.event), true);
  assert.equal(audio.pauseCalls, 3);
  assert.equal(audio.paused, true);
  assert.deepEqual(playerTimelineShortcut.observed, { prevented: 1, stopped: 1 });

  const resumeBeforeIgnoredEvents = createSpaceEvent(outsidePlayer);
  assert.equal(context.handlePlayerKeyboardPlayback(resumeBeforeIgnoredEvents.event), true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(audio.playCalls, 3);
  assert.equal(audio.paused, false);

  const blockedAudio = new FakeAudioElement({
    currentTime: 12,
    duration: 60,
    paused: true,
    src: '/track?path=blocked.flac',
  });
  const { context: blockedContext } = loadHelper({
    audio: blockedAudio,
    canStartPlaybackInThisTab: () => false,
  });
  const ownershipDeniedShortcut = createSpaceEvent(new FakeElement({ tagName: 'A' }));
  // The refusal comes after the press: Space is taken, and what resumed silently is paused again.
  assert.equal(blockedContext.handlePlayerKeyboardPlayback(ownershipDeniedShortcut.event), true);
  assert.deepEqual(ownershipDeniedShortcut.observed, { prevented: 1, stopped: 1 });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual([blockedAudio.playCalls, blockedAudio.pauseCalls], [1, 1]);
  assert.equal(blockedAudio.paused, true);

  const noTrackAudio = new FakeAudioElement({ paused: true, src: '' });
  const { context: noTrackContext } = loadHelper({
    audio: noTrackAudio,
    state: {
      player: { current: null },
      utility: {},
    },
  });
  const noTrackShortcut = createSpaceEvent(new FakeElement({ tagName: 'BUTTON' }));
  const noTrackHandled = noTrackContext.handlePlayerKeyboardPlayback(noTrackShortcut.event);
  assert.equal(noTrackAudio.pauseCalls, 0);
  assert.equal(noTrackAudio.playCalls, 0);

  const hiddenPlayer = new FakeElement({
    hidden: true,
    rectangle: { width: 0, height: 0 },
  });
  const {
    context: hiddenPlayerContext,
    audio: hiddenPlayerAudio,
  } = loadHelper({ player: hiddenPlayer });
  const hiddenPlayerShortcut = createSpaceEvent(new FakeElement({ tagName: 'INPUT', type: 'checkbox' }));
  const hiddenPlayerHandled = hiddenPlayerContext.handlePlayerKeyboardPlayback(
    hiddenPlayerShortcut.event,
  );
  assert.equal(hiddenPlayerAudio.pauseCalls, 0);
  assert.equal(hiddenPlayerAudio.playCalls, 0);

  const ignoredEvents = [
    createSpaceEvent(outsidePlayer, { defaultPrevented: true }),
    createSpaceEvent(outsidePlayer, { isComposing: true }),
    createSpaceEvent(outsidePlayer, { repeat: true }),
    createSpaceEvent(outsidePlayer, { altKey: true }),
    createSpaceEvent(outsidePlayer, { ctrlKey: true }),
    createSpaceEvent(outsidePlayer, { metaKey: true }),
    createSpaceEvent(outsidePlayer, { shiftKey: true }),
    createSpaceEvent(new FakeElement({ tagName: 'INPUT', type: 'text' })),
    createSpaceEvent(new FakeElement({ tagName: 'TEXTAREA' })),
    createSpaceEvent(new FakeElement({ tagName: 'DIV', isContentEditable: true })),
  ];
  ignoredEvents.forEach(({ event, observed }) => {
    assert.equal(context.handlePlayerKeyboardPlayback(event), false);
    assert.deepEqual(observed, { prevented: 0, stopped: 0 });
  });
  assert.equal(audio.pauseCalls, 3);
  assert.equal(audio.playCalls, 3);
  assert.equal(audio.paused, false);

  const interceptedControlEvents = [
    createSpaceEvent(new FakeElement({ tagName: 'INPUT', type: 'checkbox' })),
    createSpaceEvent(new FakeElement({ tagName: 'INPUT', type: 'radio' })),
    createSpaceEvent(new FakeElement({ tagName: 'INPUT', type: 'range' })),
    createSpaceEvent(new FakeElement({ tagName: 'BUTTON' })),
    createSpaceEvent(new FakeElement({ tagName: 'SELECT' })),
    createSpaceEvent(new FakeElement({ tagName: 'A' })),
    createSpaceEvent(new FakeElement({ tagName: 'DIV', attributes: { role: 'button' } })),
    createSpaceEvent(new FakeElement({ tagName: 'DIV', attributes: { role: 'slider' } })),
  ];
  const controlInterceptionResults = [];
  for (const { event, observed } of interceptedControlEvents) {
    const playbackCallsBefore = audio.pauseCalls + audio.playCalls;
    const handled = context.handlePlayerKeyboardPlayback(event);
    await new Promise((resolve) => setImmediate(resolve));
    controlInterceptionResults.push({
      handled,
      observed,
      playbackDelta: (audio.pauseCalls + audio.playCalls) - playbackCallsBefore,
    });
  }
  assert.deepEqual({
    noTrack: {
      handled: noTrackHandled,
      observed: noTrackShortcut.observed,
    },
    hiddenPlayer: {
      handled: hiddenPlayerHandled,
      observed: hiddenPlayerShortcut.observed,
    },
    controls: controlInterceptionResults,
  }, {
    noTrack: {
      handled: false,
      observed: { prevented: 0, stopped: 0 },
    },
    hiddenPlayer: {
      handled: false,
      observed: { prevented: 0, stopped: 0 },
    },
    controls: interceptedControlEvents.map(() => ({
      handled: true,
      observed: { prevented: 1, stopped: 1 },
      playbackDelta: 1,
    })),
  });
});

test('keyboard Space preserves the focused control after the resume request resolves', async () => {
  const audio = new FakeAudioElement({
    currentTime: 12,
    duration: 60,
    paused: true,
    src: '/track?path=song.flac',
  });
  const timeline = new FakeElement({ tagName: 'INPUT', type: 'range' });
  const focusedRange = new FakeElement({ tagName: 'INPUT', type: 'range' });
  const { context } = loadHelper({ audio, timeline });

  assert.equal(context.handlePlayerKeyboardPlayback({
    key: ' ',
    code: 'Space',
    target: focusedRange,
    defaultPrevented: false,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    repeat: false,
    preventDefault() {},
    stopPropagation() {},
  }), true);
  await Promise.resolve();

  assert.equal(audio.playCalls, 1);
  assert.equal(timeline.focusCalls.length, 0);
});

test('global Space delegates to an owned Utility loop before toggling player audio', () => {
  const audio = new FakeAudioElement({
    currentTime: 12,
    duration: 60,
    paused: false,
    src: '/track?path=song.flac',
  });
  let loopDelegations = 0;
  const { context } = loadHelper({
    audio,
    handleUtilityLoopSpacePlayback() {
      loopDelegations += 1;
      return true;
    },
  });
  let prevented = 0;
  let stopped = 0;

  assert.equal(context.handlePlayerKeyboardPlayback({
    key: ' ',
    code: 'Space',
    target: new FakeElement({ tagName: 'DIV' }),
    defaultPrevented: false,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    repeat: false,
    preventDefault() { prevented += 1; },
    stopPropagation() { stopped += 1; },
  }), true);
  assert.equal(loopDelegations, 1);
  assert.equal(audio.pauseCalls, 0);
  assert.equal(audio.playCalls, 0);
  assert.equal(audio.paused, false);
  assert.equal(prevented, 1);
  assert.equal(stopped, 1);
});

test('visible player play-control focuses the timeline after the resume request resolves', async () => {
  const audio = new FakeAudioElement({
    currentTime: 12,
    duration: 60,
    paused: true,
    src: '/track?path=song.flac',
  });
  const timeline = new FakeElement({ tagName: 'INPUT', type: 'range' });
  const { context, playButton } = loadHelper({ audio, timeline });

  context.attachPlayerEvents();
  playButton.dispatch('click', {
    type: 'click',
    focusTimelineOnResume: false,
  });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(audio.playCalls, 1);
  assert.equal(timeline.focusCalls.length, 1);
});

test('global-player pointerdown clears saved-loop Space ownership', () => {
  const { context } = loadHelper({
    clearUtilityLoopSpaceOwner() {
      context.state.utility.loopSpaceOwnerId = '';
    },
  });
  context.state.utility.loopSpaceOwnerId = 'loop-1';
  context.attachPlayerEvents();

  context.player.dispatch('pointerdown', { target: context.player });

  assert.equal(context.state.utility.loopSpaceOwnerId, '');
});

test('global-player focusin clears saved-loop Space ownership', () => {
  const { context } = loadHelper({
    clearUtilityLoopSpaceOwner() {
      context.state.utility.loopSpaceOwnerId = '';
    },
  });
  context.state.utility.loopSpaceOwnerId = 'loop-1';
  context.attachPlayerEvents();

  context.player.dispatch('focusin', { target: context.player });

  assert.equal(context.state.utility.loopSpaceOwnerId, '');
});

test('interactions outside the global player preserve saved-loop Space ownership', () => {
  const outsideSurface = new FakeElement();
  const loopsSurface = new FakeElement();
  const documentListeners = new Map();
  const document = {
    querySelectorAll: () => [],
    addEventListener(name, handler) {
      const handlers = documentListeners.get(name) || [];
      handlers.push(handler);
      documentListeners.set(name, handlers);
    },
    dispatch(name, event) {
      for (const handler of documentListeners.get(name) || []) handler(event);
    },
  };
  const { context } = loadHelper({
    document,
    clearUtilityLoopSpaceOwner() {
      context.state.utility.loopSpaceOwnerId = '';
    },
  });
  context.state.utility.loopSpaceOwnerId = 'loop-1';
  context.attachPlayerEvents();

  document.dispatch('pointerdown', { target: outsideSurface });
  document.dispatch('focusin', { target: loopsSurface });

  assert.equal(context.state.utility.loopSpaceOwnerId, 'loop-1');
});

test('the global Space playback listener is registered in capture phase', () => {
  const keydownRegistrations = [];
  const document = {
    querySelectorAll: () => [],
    addEventListener(name, handler, options) {
      if (name === 'keydown') keydownRegistrations.push({ handler, options });
    },
  };
  const { context } = loadHelper({ document });

  context.attachPlayerEvents();

  const playbackRegistration = keydownRegistrations.find(
    ({ handler }) => handler === context.handlePlayerKeyboardPlayback,
  );
  assert.ok(playbackRegistration, 'attachPlayerEvents must register the global Space playback handler');
  assert.ok(
    playbackRegistration.options === true || playbackRegistration.options?.capture === true,
    'the global Space playback handler must run in capture phase',
  );
});

async function verifySaveCurrentLoopUsesAppDialog() {
  {
    let resolveDialog;
    const dialogPending = new Promise((resolve) => {
      resolveDialog = resolve;
    });
    const dialogCalls = [];
    const fetchCalls = [];
    const { context } = loadHelper({
      showLoopNameDialog: () => {
        dialogCalls.push('open');
        return dialogPending;
      },
      fetch: async (url, options) => {
        fetchCalls.push([url, options]);
        return {
          ok: true,
          json: async () => ({
            ok: true,
            loop: { id: 'loop-1', name: 'Rapid Loop' },
          }),
        };
      },
      state: {
        player: {
          current: { src: '/track?path=song.flac', path: 'C:/Music/song.flac' },
          loopActive: true,
          loopStart: 10,
          loopEnd: 20,
          saveBusy: false,
          waveform: { renderToken: 0 },
        },
        utility: {
          loops: [],
          loopsLoaded: false,
          selectedLoopId: '',
          selectedLoopGroupKey: '',
          selectedLoopDetailMode: '',
          activeTab: '',
        },
      },
    });

    const firstSave = context.saveCurrentLoop();
    const secondSave = context.saveCurrentLoop();

    assert.deepEqual(dialogCalls, ['open']);
    assert.equal(fetchCalls.length, 0);
    assert.equal(context.state.player.saveBusy, true);

    resolveDialog('  Rapid Loop  ');
    await Promise.all([firstSave, secondSave]);

    assert.deepEqual(dialogCalls, ['open']);
    assert.equal(fetchCalls.length, 1);
    assert.equal(JSON.parse(fetchCalls[0][1].body).name, 'Rapid Loop');
    assert.equal(context.state.player.saveBusy, false);
  }

  {
    let resolveDialog;
    const dialogPending = new Promise((resolve) => {
      resolveDialog = resolve;
    });
    let dialogCalls = 0;
    let fetchCalls = 0;
    const { context } = loadHelper({
      showLoopNameDialog: () => {
        dialogCalls += 1;
        return dialogPending;
      },
      fetch: async () => {
        fetchCalls += 1;
        throw new Error('cancelled naming must not create a loop');
      },
      state: {
        player: {
          current: { src: '/track?path=song.flac', path: 'C:/Music/song.flac' },
          loopActive: true,
          loopStart: 10,
          loopEnd: 20,
          saveBusy: false,
          waveform: { renderToken: 0 },
        },
        utility: {
          loops: [],
          loopsLoaded: false,
          selectedLoopId: '',
          selectedLoopGroupKey: '',
          selectedLoopDetailMode: '',
          activeTab: '',
        },
      },
    });

    const cancelledSave = context.saveCurrentLoop();
    assert.equal(context.state.player.saveBusy, true);
    resolveDialog(null);
    await cancelledSave;

    assert.equal(dialogCalls, 1);
    assert.equal(fetchCalls, 0);
    assert.equal(context.state.player.saveBusy, false);
  }

  {
    const fetchCalls = [];
    const dialogCalls = [];
    const renderCalls = [];
    const warmupLoop = {
      id: 'loop-1', name: 'Warmup Loop', artist: 'Artist', title: 'Song', album: 'Album', duration_seconds: 8,
    };
    const transitionLoop = {
      id: 'loop-2', name: 'Transition Loop', artist: 'Artist', title: 'Song', album: 'Album', duration_seconds: 10,
    };
    const responseLoops = [warmupLoop, transitionLoop];
    const { context } = loadHelper({
      showLoopNameDialog: async () => {
        dialogCalls.push('open');
        return '  Transition Loop  ';
      },
      fetch: async (url, options) => {
        fetchCalls.push([url, options]);
        return {
          ok: true,
          json: async () => ({
            ok: true,
            loop: transitionLoop,
            loops: responseLoops,
          }),
        };
      },
      buildUtilityLoopGroupKey: (loop) => [loop.artist, loop.title, loop.album]
        .map((value) => String(value || '').toLowerCase())
        .join('::'),
      renderUtilityModalContent: () => {
        renderCalls.push({
          loopIds: Array.from(context.state.utility.loops || [], (loop) => String(loop.id || '')),
          selectedLoopId: context.state.utility.selectedLoopId,
          selectedLoopGroupKey: context.state.utility.selectedLoopGroupKey,
          selectedLoopDetailMode: context.state.utility.selectedLoopDetailMode,
        });
      },
      state: {
        player: {
          current: {
            src: '/track?path=song.flac',
            path: 'C:/Music/song.flac',
            title: 'Song',
            artist: 'Artist',
            album: 'Album',
            coverRef: '',
          },
          loopActive: true,
          loopStart: 10,
          loopEnd: 20,
          saveBusy: false,
          waveform: { renderToken: 0 },
        },
        utility: {
          loops: [],
          loopsLoaded: false,
          selectedLoopId: '',
          selectedLoopGroupKey: '',
          selectedLoopDetailMode: '',
          activeTab: 'loops',
        },
      },
    });

    await context.saveCurrentLoop();

    assert.deepEqual(dialogCalls, ['open']);
    assert.equal(fetchCalls.length, 1);
    assert.equal(fetchCalls[0][0], '/loops/create');
    assert.equal(fetchCalls[0][1].method, 'POST');
    assert.equal(JSON.parse(fetchCalls[0][1].body).name, 'Transition Loop');
    assert.deepEqual(
      Array.from(context.state.utility.loops, (loop) => loop.id),
      ['loop-1', 'loop-2'],
      'the server response order is retained',
    );
    assert.equal(context.state.utility.selectedLoopId, 'loop-2');
    assert.equal(context.state.utility.selectedLoopGroupKey, 'artist::song::album');
    assert.equal(context.state.utility.selectedLoopDetailMode, 'group');
    assert.deepEqual(renderCalls, [{
      loopIds: ['loop-1', 'loop-2'],
      selectedLoopId: 'loop-2',
      selectedLoopGroupKey: 'artist::song::album',
      selectedLoopDetailMode: 'group',
    }], 'the complete selected group is established before the single render');
  }

  {
    let fetchCalls = 0;
    const { context } = loadHelper({
      showLoopNameDialog: async () => null,
      fetch: async () => {
        fetchCalls += 1;
        throw new Error('cancelled naming must not create a loop');
      },
      state: {
        player: {
          current: { src: '/track?path=song.flac', path: 'C:/Music/song.flac' },
          loopActive: true,
          loopStart: 10,
          loopEnd: 20,
          saveBusy: false,
          waveform: { renderToken: 0 },
        },
        utility: {
          loops: [],
          loopsLoaded: false,
          selectedLoopId: '',
          selectedLoopGroupKey: '',
          selectedLoopDetailMode: '',
          activeTab: '',
        },
      },
    });

    await context.saveCurrentLoop();

    assert.equal(fetchCalls, 0);
    assert.equal(context.state.player.saveBusy, false);
  }
}

verifySaveCurrentLoopUsesAppDialog().catch((error) => {
  process.nextTick(() => {
    throw error;
  });
});

test('successful loop save refreshes scissors after clearing the busy state', async () => {
  const uiStates = [];
  const loopActions = {
    _loopActionController: {
      update(nextState) {
        uiStates.push({ ...nextState });
      },
    },
  };
  const { context } = loadHelper({
    showLoopNameDialog: async () => 'Saved Loop',
    fetch: async () => ({
      ok: true,
      json: async () => ({ ok: true, loop: { id: 'loop-1', name: 'Saved Loop' } }),
    }),
    getPlayerElements: () => ({ loopActions }),
    state: {
      player: {
        current: { src: '/track?path=song.flac', path: 'C:/Music/song.flac' },
        loopActive: true,
        loopStart: 10,
        loopEnd: 20,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
  });

  await context.saveCurrentLoop();

  assert.deepEqual(uiStates.at(-1), { enabled: true, canCreate: false, contextKey: 'C:/Music/song.flac', active: false, busy: false });
  assert.ok(context.state.player.current, 'the loaded track remains available for another loop');
});

test('Enter opens loop naming from active edit mode without creating the loop', async () => {
  const dialogCalls = [];
  const fetchCalls = [];
  const { context, player } = loadHelper({
    showLoopNameDialog: async () => {
      dialogCalls.push('open');
      return null;
    },
    fetch: async (...args) => {
      fetchCalls.push(args);
      return { ok: true, json: async () => ({ ok: true }) };
    },
    state: {
      player: {
        current: { src: '/track?path=song.flac', path: 'C:/Music/song.flac' },
        loopActive: true,
        loopStart: 10,
        loopEnd: 20,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [],
        loopsLoaded: false,
        selectedLoopId: '',
        selectedLoopGroupKey: '',
        selectedLoopDetailMode: '',
        activeTab: '',
      },
    },
  });
  let prevented = 0;
  let stopped = 0;

  const handled = context.handlePlayerLoopEditKeydown({
    key: 'Enter',
    target: player,
    defaultPrevented: false,
    isComposing: false,
    repeat: false,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    preventDefault() { prevented += 1; },
    stopPropagation() { stopped += 1; },
  });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(handled, true);
  assert.deepEqual(dialogCalls, ['open']);
  assert.equal(fetchCalls.length, 0);
  assert.equal(prevented, 1);
  assert.equal(stopped, 1);
});

test('bottom player mounts shared scissors and range controllers instead of the Loop popup', () => {
  const playerMarkup = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'templates', 'index.html',
  ), 'utf8');
  const playbackControlMacro = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'templates', 'partials', 'playback-control-cluster.html',
  ), 'utf8');
  const elementLookupSource = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'player-and-waveform.js',
  ), 'utf8');

  assert.match(`${playerMarkup}\n${playbackControlMacro}`, /data-loop-action-owner="\{\{ owner_id \}\}"/);
  assert.match(playerMarkup, /playback_control_cluster\('expanded-player', owner_id='global-player'\)/);
  assert.match(playerMarkup, /data-loop-range-owner="global-player"/);
  assert.doesNotMatch(playerMarkup, /id="player-loop-button"|id="loop-popup"/);
  assert.match(helperSource, /mountLoopEditActionControl\s*\(/);
  assert.match(helperSource, /createLoopRangeController\s*\(/);
  assert.doesNotMatch(elementLookupSource, /getElementById\(['"](?:player-loop-button|loop-popup)['"]\)/);
  assert.doesNotMatch(helperSource, /getElementById\(['"](?:player-loop-button|loop-popup)['"]\)/);
});

test('bottom-player shared range previews cheaply and commits streaming state only on release', () => {
  assert.match(helperSource, /onRangePreview\s*:\s*[^]*loopStart[^]*loopEnd/);
  assert.match(helperSource, /onRangeCommit\s*:\s*[^]*scheduleActiveStreamingLoop\s*\(/);
  assert.match(helperSource, /onSeek\s*:\s*\(seconds\)\s*=>\s*setPlayerPlaybackHead\(seconds,\s*\{\s*clampToLoop:\s*false\s*\}\)/);
  assert.match(helperSource, /onCancel\s*:\s*[^]*(?:setLoopActive\(false\)|exit[^\n]*Loop)/i);
  assert.match(helperSource, /onCreate\s*:\s*saveCurrentLoop/);
  assert.doesNotMatch(
    helperSource,
    /onRangePreview\s*:\s*[^}]*scheduleActiveStreamingLoop\s*\(/,
    'pointer-move preview must not schedule a streaming-loop commit',
  );
});

test('bottom-player loop editor uses the shared expiry session and only automatic expiry pauses playback', () => {
  const calls = [];
  const seeks = [];
  let expiryCallback = null;
  let rangeOptions = null;
  const controller = {
    start(options) {
      calls.push(['start', options.ownerId]);
      expiryCallback = options.onExpire;
    },
    renewAfterBoundaryEdit(ownerId) {
      calls.push(['renew', ownerId]);
      return true;
    },
    noteUntouchedWholeRangeWrap: () => false,
    stop(ownerId) {
      calls.push(['stop', ownerId]);
      return true;
    },
    has: () => false,
  };
  let pauses = 0;
  const { context } = loadHelper({
    loopEditSessionExpiryController: controller,
    pauseStreamingPlayback() {
      pauses += 1;
    },
    seekStreamingPlayback(seconds) {
      seeks.push(seconds);
      return Promise.resolve();
    },
    createLoopRangeController(options) {
      rangeOptions = options;
      return {};
    },
  });

  context.setLoopActive(true);
  context.getGlobalPlayerLoopControlOptions().mountRange(new FakeElement());
  assert.deepEqual(calls, [['start', 'global-player']]);

  rangeOptions.onRangeInteractionStart('end');
  rangeOptions.onRangePreview({ startSeconds: 1, endSeconds: 5 });
  rangeOptions.onRangeCommit({ startSeconds: 1, endSeconds: 5 });
  rangeOptions.onSeek(8);
  assert.deepEqual(seeks, [8], 'waveform seeking may audition a position outside the selected loop');
  assert.deepEqual(calls, [
    ['start', 'global-player'],
    ['start', 'global-player'],
    ['renew', 'global-player'],
    ['renew', 'global-player'],
    ['renew', 'global-player'],
  ]);

  const bootstrapSource = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'bootstrap-init.js',
  ), 'utf8');
  assert.match(
    bootstrapSource,
    /reconcileLoopEditSessionExpiry\(event\)[^]*closest\?\.\('\[data-loop-range-handle\]'\)/,
    'capture-phase reconciliation must let an active loop control renew before checking expiry',
  );

  context.setLoopActive(false);
  assert.equal(pauses, 0, 'manual cancellation keeps playback running');
  assert.deepEqual(calls.at(-1), ['stop', 'global-player']);

  context.setLoopActive(true);
  expiryCallback({ ownerId: 'global-player', reason: 'inactive' });
  assert.equal(context.state.player.loopActive, false);
  assert.equal(pauses, 1, 'automatic expiry pauses the bottom player');
  assert.deepEqual(calls.at(-1), ['stop', 'global-player']);
});

test('bottom-player reports only whole-track repeat boundaries to the shared expiry session', async () => {
  const wraps = [];
  const track = { path: 'C:/Music/song.flac', src: '/track?path=song.flac', durationSeconds: 60 };
  const { context } = loadHelper({
    state: {
      player: {
        current: track,
        loopActive: true,
        loopStart: 0,
        loopEnd: 60,
        loopEditDurationSeconds: 60,
        waveform: { renderToken: 0 },
      },
      utility: { loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '', selectedLoopDetailMode: '', activeTab: '' },
    },
    loopEditSessionExpiryController: {
      start: () => {}, renewAfterBoundaryEdit: () => false, stop: () => false, has: () => true,
      noteUntouchedWholeRangeWrap(ownerId) { wraps.push(ownerId); return true; },
    },
  });

  await context.handleStreamingPlaybackBoundary({
    generation: 2,
    outgoingStreamId: 10,
    incomingStreamId: 11,
    outgoingTrackPath: track.path,
    incomingTrackPath: track.path,
    continuityKind: 'whole-track-repeat',
  });
  await context.handleStreamingPlaybackBoundary({
    generation: 2,
    outgoingStreamId: 11,
    incomingStreamId: 12,
    outgoingTrackPath: track.path,
    incomingTrackPath: track.path,
    continuityKind: 'short-loop',
  });

  assert.deepEqual(wraps, ['global-player']);
});

test('bottom-player integration leaves selection geometry exclusively to the shared range controller', () => {
  const updateStart = helperSource.indexOf('function updateLoopInputsFromState');
  const updateEnd = helperSource.indexOf('\nfunction ', updateStart + 1);
  const updateSource = helperSource.slice(updateStart, updateEnd);

  assert.ok(updateStart >= 0, 'the player loop-state renderer must exist');
  assert.doesNotMatch(
    updateSource,
    /loopRegion\.style\.(?:left|right|width)|loopRegion\.style\.setProperty\s*\(/,
    'the integration must not calculate selection geometry beside createLoopRangeController',
  );
  assert.match(updateSource, /_loopRangeController\?\.render\s*\(/);
});

test('bottom-player loop range freezes the current-role playback duration for one edit session', () => {
  const currentTrack = {
    src: '/track?path=fake-loop-source.wav',
    path: 'C:/Music/Fake Loop Source.wav',
    title: 'Fake Loop Source',
    durationSeconds: 181,
  };
  let playbackDuration = 14;
  let rangeOptions = null;
  const { context } = loadHelper({
    state: {
      player: {
        current: currentTrack,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 0.4,
      duration: playbackDuration,
      paused: false,
      ended: false,
      src: currentTrack.src,
    }),
    createLoopRangeController: (options) => {
      rangeOptions = options;
      return {};
    },
  });

  context.setLoopActive(true);
  context.getGlobalPlayerLoopControlOptions().mountRange(new FakeElement());
  playbackDuration = 181;

  assert.equal(rangeOptions.getDuration(), 14);
  rangeOptions.onRangePreview({ startSeconds: 1, endSeconds: 5 });
  rangeOptions.onRangeCommit({ startSeconds: 1, endSeconds: 5 });
  assert.equal(context.state.player.loopStart, 1);
  assert.equal(context.state.player.loopEnd, 5);
});

test('bottom-player loop activation waits for the real full-track duration instead of inventing 30 seconds', () => {
  const currentTrack = {
    src: '/track?path=metadata-pending.wav',
    path: 'C:/Music/Metadata Pending.wav',
    title: 'Metadata Pending',
    durationSeconds: 0,
  };
  let playbackDuration = 0;
  let rangeOptions = null;
  const toasts = [];
  const { context } = loadHelper({
    state: {
      player: {
        current: currentTrack,
        loopActive: false,
        loopStart: 0,
        loopEnd: 30,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 0,
      duration: playbackDuration,
      paused: false,
      ended: false,
      src: currentTrack.src,
    }),
    createLoopRangeController: (options) => {
      rangeOptions = options;
      return {};
    },
    showToast: (...args) => toasts.push(args),
  });

  context.setLoopActive(true);
  assert.equal(context.state.player.loopActive, false);
  assert.equal(context.state.player.loopEditDurationSeconds || 0, 0);
  assert.equal(context.state.player.loopEnd, 30);
  assert.deepEqual(toasts, [['Wait for the full track to finish loading before editing a loop.', 'error', 2600]]);

  playbackDuration = 181;
  context.setLoopActive(true);
  context.getGlobalPlayerLoopControlOptions().mountRange(new FakeElement());
  assert.equal(context.state.player.loopActive, true);
  assert.equal(currentTrack.durationSeconds, 181, 'real streaming metadata heals a legacy restored track');
  assert.equal(rangeOptions.getDuration(), 181);
  assert.equal(context.state.player.loopEditDurationSeconds, 181);
  assert.equal(context.state.player.loopEnd, 181);
});

test('an atomic current-track identity change exits and resets the active loop editor', () => {
  const trackA = {
    src: '/track?path=track-a.wav', path: 'C:/Music/Track A.wav', durationSeconds: 14,
  };
  const trackB = {
    src: '/track?path=track-b.wav', path: 'C:/Music/Track B.wav', durationSeconds: 181,
  };
  const { context } = loadHelper({
    state: {
      player: {
        current: trackA,
        loopActive: true,
        loopStart: 1,
        loopEnd: 5,
        saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    getTrackIdentity: (track) => String(track?.path || ''),
  });

  context.setCurrentPlayerTrack(trackB, { persist: false });

  assert.strictEqual(context.state.player.current, trackB);
  assert.equal(context.state.player.loopActive, false);
  assert.equal(context.state.player.loopStart, 0);
  assert.equal(context.state.player.loopEnd, 30);
});

test('bottom-player cancel and Escape restore ordinary playback time while saves stay deduplicated', () => {
  assert.match(helperSource, /Escape/);
  assert.match(helperSource, /state\.player\.saveBusy/);
  assert.match(helperSource, /if\s*\(state\.player\.saveBusy\)\s*return/);
  assert.match(helperSource, /\/loops\/create/);
  assert.match(helperSource, /els\.time[^]*(?:loopStart|formatLoopTime)[^]*(?:loopEnd|formatLoopTime)/);
});

test('bottom-player scissors availability follows the real playback facade without a parallel audio seam', () => {
  assert.match(
    helperSource,
    /Boolean\(getPlayerPlaybackSnapshot\(\)\.src\s*\|\|\s*state\.player\.current\?\.src\)/,
  );
  assert.match(helperSource, /mountLoopEditActionControl\s*\(\s*\{[^]*enabled\s*:/);
  assert.match(helperSource, /_loopActionController\?\.update\(\s*\{[^]*enabled\s*:/);
  assert.doesNotMatch(helperSource, /state\.player\.audio/);
});

test('bottom player owns one runtime-built pod and one visible time output', () => {
  const playerMarkup = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'templates', 'index.html',
  ), 'utf8');
  const playbackControlMacro = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'templates', 'partials', 'playback-control-cluster.html',
  ), 'utf8');
  assert.equal((playerMarkup.match(/id="player-time"/g) || []).length, 1);
  assert.doesNotMatch(playerMarkup, /data-loop-range-time=/);
  assert.match(
    `${playerMarkup}\n${playbackControlMacro}`,
    /<span class="loop-play-control-actions player-loop-actions"[^>]*data-loop-action-mount="\{\{ owner_id \}\}"[^>]*>\s*<\/span>/,
  );
  assert.doesNotMatch(`${playerMarkup}\n${playbackControlMacro}`, /data-loop-action-owner="\{\{ owner_id \}\}"[^]*data-loop-action="enter"/);
  assert.match(helperSource, /buildLoopEditActionControl\s*\([^]*ownerId:\s*['"]global-player['"]/);
});

test('bottom-player edit mode preserves the stereo waveform and visible playhead layer', () => {
  const css = fs.readFileSync(path.join(
    __dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'non-album-and-player.css',
  ), 'utf8');
  assert.doesNotMatch(helperSource, /drawCombinedLoopWaveform\s*\(/);
  assert.doesNotMatch(css, /\.player-timeline-wrap\.is-waveform(?:\.is-looping)?\s+\.player-timeline\s*\{[^}]*opacity:\s*0\.0[0-9]/s);
  assert.match(css, /\.player-timeline-wrap\s*>\s*\.loop-range-surface\s+\.loop-range-selection\s*\{[^}]*(?:inset-block:\s*-\d+(?:\.\d+)?px|top:\s*(-?\d+(?:\.\d+)?px)[^}]*bottom:\s*\1)/s);
  assert.match(helperSource, /drawWaveformOnCanvas\s*\([^]*compactPeaks[^]*(?:currentTime|progress)/);
});

for (const action of ['cancel', 'create', 'play']) {
  test(`main player ${action}: Enter activates the button, Space plays or pauses`, () => {
    const { context, audio } = loadHelper({ audio: new FakeAudioElement({ paused: false, src: '/track?path=song.flac' }) });
    context.state.player.loopActive = true;
    let saves = 0;
    context.saveCurrentLoop = () => { saves += 1; };
    const target = new FakeElement({ tagName: 'BUTTON', attributes: { 'data-loop-action': action } });
    let prevented = 0;
    const press = key => ({ key, target, preventDefault() { prevented += 1; } });
    assert.equal(context.handlePlayerLoopEditKeydown(press('Enter')), false);
    assert.equal(prevented, 0);
    assert.equal(audio.pauseCalls + audio.playCalls, 0);
    assert.equal(context.handlePlayerKeyboardPlayback(press(' ')), true);
    assert.equal(prevented, 1);
    assert.equal(audio.pauseCalls, 1);
    assert.equal(saves, 0);
  });
}

for (const deleteAllowed of [true, false]) {
  test(`main save before first Settings open loads authoritative loop permissions (delete ${deleteAllowed})`, async () => {
    const requests = [];
    const saved = { id: 'created', name: 'Created loop' };
    const older = { id: 'older', name: 'Other song loop' };
    const { context } = loadHelper({
      showLoopNameDialog: async () => 'Created loop',
      fetch: async url => {
        requests.push(url);
        return { ok: true, json: async () => url === '/loops/create'
          ? { ok: true, loop: saved, loops: [saved] }
          : { ok: true, loops: [older, saved], allowed_actions: { 'library.loops.read': true, 'library.loops.create': true, 'library.loops.delete': deleteAllowed } } };
      },
    });
    context.state.player.loopActive = true;
    context.state.utility.loopsLoaded = false;
    context.state.utility.allowedActions = {};
    vm.runInContext(fs.readFileSync(path.join(path.dirname(helperPath), 'utility-loaders-and-cover-lookup.js'), 'utf8'), context);
    context.buildUtilityLoopGroupKey = loop => loop.id === 'created' ? 'saved-song' : 'other-song';
    context.groupUtilityLoops = loops => loops.map(loop => ({ key: context.buildUtilityLoopGroupKey(loop), loops: [loop] }));
    context.collapseAllUtilityLoopGroups = () => {};
    await context.saveCurrentLoop();
    assert.equal(context.state.utility.allowedActions['library.loops.delete'], undefined, 'the mutation response must not invent grants');
    context.state.utility.activeTab = 'loops';
    await context.loadUtilityLoops();
    assert.deepEqual(requests, ['/loops/create', '/utilities/loops']);
    assert.equal(context.state.utility.allowedActions['library.loops.delete'], deleteAllowed);
    assert.equal(context.state.utility.selectedLoopGroupKey, 'saved-song');
    assert.equal(context.state.utility.selectedLoopId, 'created');
    await context.loadUtilityLoops();
    assert.deepEqual(requests, ['/loops/create', '/utilities/loops'], 'an established grant or denial projection may reuse the cache');
  });
}

function loadCapabilityTrackRow(actions) {
  const effects = [];
  const button = new FakeElement({ tagName: 'BUTTON', classNames: ['album-track-table__play'], attributes: {
    'data-src': '/track?path=song.flac', 'data-track-path': 'song.flac', 'data-track-title': 'Song',
  } });
  const row = new FakeElement();
  const album = { name: 'Album' };
  const document = {
    readyState: 'loading', addEventListener() {}, getSelection: () => null,
    querySelectorAll: selector => selector === '.play-track-button' ? [button] : [],
    getElementById: id => id === 'capability-bootstrap' ? { textContent: JSON.stringify({
      allowed_actions: actions, denied_selectors: ['.play-track-button', '.global-player'],
    }) } : id === 'track-modal' ? { hidden: false } : null,
  };
  row.ownerDocument = document;
  row.querySelector = () => button;
  button.closest = selector => selector === '.album-track-table__row' ? row : null;
  button.click = () => button.dispatch('click', { isTrusted: false });
  const { context, audio, timeline } = loadHelper({ document,
    canStartPlaybackInThisTab: () => { effects.push('ownership'); return true; },
    startStreamingTrack: async () => { effects.push('stream'); return { role: 'current' }; },
    setAlbumPlaybackQueue: () => { effects.push('queue'); context.state.player.playbackQueue = { tracks: ['song.flac'] }; },
  });
  context.state.player.current = { path: 'song.flac', src: '/track?path=song.flac' };
  context.state.player.playbackQueue = { tracks: ['retained.flac'] };
  context.state.modalReleases = [album];
  context.state.modalReleaseIndex = 0;
  context.window.document = document;
  if (actions !== undefined) vm.runInContext(fs.readFileSync(path.join(__dirname,
    '../../../music_app/static/js/capability-ui.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(__dirname,
    '../../../music_app/static/js/runtime/album-track-table.js'), 'utf8'), context);
  context.usesMobilePageLayout = () => true;
  const readPlayback = context.getPlayerPlaybackSnapshot;
  context.getPlayerPlaybackSnapshot = () => { effects.push('snapshot'); return readPlayback(); };
  const animate = context.triggerAlbumTrackPlayActivation;
  context.triggerAlbumTrackPlayActivation = target => { effects.push('animation'); animate(target); };
  context.updatePlayerUi = () => effects.push('render');
  context.attachSharedPlayer();
  const click = detail => row.dispatch('click', {
    detail, target: { closest: () => null }, currentTarget: row, preventDefault() {},
  });
  return { context, effects, audio, timeline, click, button };
}

for (const actions of [{ 'library.media.read': false }, {}]) {
  test(`denied mobile track clicks and direct restart have no playback effects (${Object.keys(actions).length ? 'denied' : 'missing grant'})`, async () => {
    const f = loadCapabilityTrackRow(actions);
    const before = JSON.stringify(f.context.state.player);
    const queue = f.context.state.player.playbackQueue;
    f.click(1);
    f.click(2);
    f.context.activateSharedTrackButton(f.button, { restart: true, focusTimeline: true });
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(f.effects, []);
    assert.equal(JSON.stringify(f.context.state.player), before);
    assert.strictEqual(f.context.state.player.playbackQueue, queue);
    assert.equal(f.audio.playCalls, 0);
    assert.deepEqual(f.timeline.focusCalls, []);
  });
}

test('a track started from Loose Tracks remembers that collection as its player origin', async () => {
  const f = loadCapabilityTrackRow(undefined);
  const looseTracksModal = {};
  f.button.closest = selector => (selector === '#non-album-modal' ? looseTracksModal : null);
  f.context.state.ui = { ...(f.context.state.ui || {}), nonAlbumLibraryWide: true };
  f.context.state.player.current = null;
  f.context.activateSharedTrackButton(f.button, { restart: true });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(JSON.parse(JSON.stringify(f.context.state.player.current.looseTracksOrigin)), { libraryWide: true });
});

for (const actions of [{ 'library.media.read': true }, undefined]) {
  test(`mobile track click resumes and double-tap restarts through shared playback (${actions ? 'allowed' : 'legacy'})`, async () => {
    const f = loadCapabilityTrackRow(actions);
    f.click(1);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(f.audio.playCalls, 1, 'ordinary click resumes the loaded current track');
    assert.equal(f.effects.includes('stream'), false);
    f.click(2);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(f.effects.filter(effect => effect === 'stream').length, 1);
    assert.equal(f.effects.filter(effect => effect === 'queue').length, 1);
    assert.ok(f.effects.includes('ownership'));
    assert.equal(f.context.state.player.current.path, 'song.flac');
    assert.deepEqual(f.context.state.player.playbackQueue, { tracks: ['song.flac'] });
    assert.deepEqual(f.timeline.focusCalls, [], 'row activation must not steal timeline focus');
  });
}

test('thin mobile Play hit area yields horizontal playhead drag but preserves taps and vertical intent', () => {
  const seeks = [];
  const listeners = new Map();
  const document = { activeElement: null, querySelectorAll: () => [],
    addEventListener(name, handler) { const entries = listeners.get(name) || []; entries.push(handler); listeners.set(name, entries); },
    dispatch(name, event = {}) { for (const handler of listeners.get(name) || []) handler(event); },
  };
  const { context, timeline, playButton } = loadHelper({ document,
    getTrackIdentity: track => track?.src || '',
    getPlayerPlaybackSnapshot: () => ({ currentTime: 54, duration: 60, paused: false, ended: false, src: '/track?path=song.flac' }),
    seekStreamingPlayback: seconds => seeks.push(seconds),
  });
  context.window.innerWidth = 390;
  context.player.setAttribute('data-player-seekbar-presentation', 'thin');
  timeline.rectangle = { left: 0, top: 70, width: 390, height: 24 };
  timeline.value = '54';
  timeline.parentElement = new FakeElement();
  context.attachPlayerEvents();
  playButton.closest = () => playButton;
  const down = () => { timeline.value = '54'; context.player.dispatch('pointerdown', { pointerId: 7, isPrimary: true, button: 0, clientX: 350, clientY: 76, target: playButton, preventDefault() { throw new Error('Pointer down must preserve taps'); } }); };
  down();
  assert.notEqual(context.state.player.timelineDragging, true);
  document.dispatch('pointermove', { pointerId: 7, clientX: 315, clientY: 77, preventDefault() {} });
  assert.equal(context.state.player.timelineDragging, true);
  context.player.dispatch('pointerdown', { pointerId: 8, isPrimary: false });
  timeline.parentElement.dispatch('pointerdown', { pointerId: 8, clientX: 10, preventDefault() { throw new Error('Second finger must not start native timeline drag'); } });
  assert.deepEqual(seeks, []);
  document.dispatch('pointerup', { pointerId: 7 });
  assert.equal(seeks.length, 1);
  let suppressed = false;
  context.player.dispatch('click', { pointerId: 7, preventDefault() { suppressed = true; }, stopImmediatePropagation() {} });
  assert.equal(suppressed, true);
  down();
  document.dispatch('pointerup', { pointerId: 7 });
  suppressed = false;
  context.player.dispatch('click', { pointerId: 7, preventDefault() { suppressed = true; }, stopImmediatePropagation() {} });
  assert.equal(suppressed, false);
  down();
  document.dispatch('pointermove', { pointerId: 7, clientX: 352, clientY: 99, preventDefault() { throw new Error('Vertical movement belongs to browser'); } });
  document.dispatch('pointerup', { pointerId: 7 });
  assert.equal(seeks.length, 1);
  down();
  document.dispatch('pointermove', { pointerId: 8, clientX: 315, clientY: 77 });
  assert.notEqual(context.state.player.timelineDragging, true, 'other fingers cannot claim the gesture');
  document.dispatch('pointermove', { pointerId: 7, clientX: 315, clientY: 77, preventDefault() {} });
  document.dispatch('pointercancel', { pointerId: 7 });
  assert.equal(context.state.player.timelineDragging, false);
  assert.equal(seeks.length, 1, 'cancel never commits a seek');
  down();
  document.dispatch('pointermove', { pointerId: 7, clientX: 315, clientY: 77, preventDefault() {} });
  context.state.player.current = { src: '/track?path=next.flac' };
  document.dispatch('pointerup', { pointerId: 7 });
  assert.equal(context.state.player.timelineDragging, false);
  assert.equal(seeks.length, 1, 'release cannot seek a replacement track');
  down();
  document.dispatch('pointermove', { pointerId: 7, clientX: 315, clientY: 77, preventDefault() {} });
  context.state.player.current = { ...context.state.player.current, title: 'Hydrated title' };
  document.dispatch('pointerup', { pointerId: 7 });
  assert.equal(seeks.length, 2, 'same-track metadata hydration preserves the gesture');
});

// At 4x CPU the stream's start ran in the press's own task, ahead of the
// frame that shows the pressed song. The press paints first; the stream starts after that frame, and
// at once in a hidden tab, where no frame comes.
test('a pressed song paints before its stream starts, and a hidden tab starts at once', async () => {
  for (const hidden of [false, true]) {
    const frames = [];
    const starts = [];
    const title = new FakeElement();
    const { context } = loadHelper({
      document: { hidden, querySelectorAll: () => [], addEventListener: () => {} },
      requestAnimationFrame: (callback) => frames.push(callback),
      setTimeout: (callback, delay) => (delay ? 0 : setImmediate(callback)),
      clearTimeout: () => {},
      getPlayerElements: () => ({ title }),
      canStartPlaybackInThisTab: () => true,
      startStreamingTrack: (track) => { starts.push(track.path); return new Promise(() => {}); },
    });
    context.state.player.current = { src: 'old', path: 'old.flac', title: 'Old', artist: 'A' };
    context.state.player.streaming = { context: { state: 'running' } };
    void context.playTrackFromPayload({ src: 'new', path: 'new.flac', title: 'New', artist: 'A' });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(context.state.player.selectedTrack?.path, 'new.flac', 'the press shows on its row');
    if (hidden) {
      assert.deepEqual(frames, [], 'no frame is waited for in a hidden tab');
      assert.deepEqual(starts, ['new.flac']);
      continue;
    }
    assert.deepEqual(starts, [], 'nothing starts before the frame that shows the press');
    assert.equal(frames.length, 1);
    frames.shift()();
    await new Promise((resolve) => setImmediate(resolve));
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(starts, ['new.flac'], 'the stream starts right after that frame');
  }
});

test('a press whose audio is not yet running starts in the press itself, where the browser allows sound', async () => {
  const starts = [];
  const frames = [];
  const { context } = loadHelper({
    document: { hidden: false, querySelectorAll: () => [], addEventListener: () => {} },
    requestAnimationFrame: (callback) => frames.push(callback),
    setTimeout: () => 0,
    clearTimeout: () => {},
    getPlayerElements: () => ({ title: new FakeElement() }),
    canStartPlaybackInThisTab: () => true,
    startStreamingTrack: (track) => { starts.push(track.path); return new Promise(() => {}); },
  });
  context.state.player.current = null;
  context.state.player.streaming = { context: null };
  void context.playTrackFromPayload({ src: 'first', path: 'first.flac', title: 'First', artist: 'A' });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(frames, [], 'no frame is waited for');
  assert.deepEqual(starts, ['first.flac']);
});

test('a seek, a loop seek and a first frame each tell the claim where the song is now', async () => {
  let published = 0;
  const track = { src: '/track?path=song.flac', path: 'song.flac', title: 'Song', artist: 'A' };
  const { context } = loadHelper({
    publishPlaybackPositionSoon: () => { published += 1; },
    seekStreamingPlayback: () => null,
    closeListenSegment: () => {},
    resumeListenSessionPlayback: async () => null,
    getPlayerPlaybackSnapshot: () => ({ currentTime: 5, duration: 200, paused: false, ended: false, src: track.src }),
  });
  context.state.player.current = track;
  context.setPlayerPlaybackHead(90);
  assert.equal(published, 1, 'seek');
  context.state.player.loopActive = true;
  context.setPlayerPlaybackHead(20);
  assert.equal(published, 2, 'a loop seek, once');
  context.state.player.loopActive = false;
  await context.handleStreamingPlaybackFirstFrame({ generation: 7, streamId: 3, trackPath: track.path });
  assert.equal(published, 3, 'first frame');
});

test('a gapless move to the next song tells the claim at once, not at the next renewal', async () => {
  let published = 0;
  const next = { src: '/track?path=2.flac', path: '2.flac', title: 'Two', artist: 'A' };
  const { context } = loadHelper({
    publishPlaybackPositionSoon: () => { published += 1; },
    peekNextQueuedTrack: () => (published ? null : next),
    getNextQueuedTrack: () => next,
    scheduleStreamingContinuity: async () => null,
    finalizeListenSession: async () => null,
    resumeListenSessionPlayback: async () => null,
    getPlayerPlaybackSnapshot: () => ({ currentTime: 0, duration: 100, paused: false, ended: false, src: next.src }),
  });
  context.state.player.current = { src: '/track?path=1.flac', path: '1.flac', title: 'One', artist: 'A' };
  await context.handleStreamingPlaybackBoundary({ generation: 1, outgoingStreamId: 1, incomingStreamId: 2,
    outgoingTrackPath: '1.flac', incomingTrackPath: '2.flac', continuityKind: 'queued-next' });
  assert.equal(published, 1);
});

// A renewal names the selected song while a switch is pending, so a switch that Pause ends must end
// the selection too: after Resume every renewal would claim a song that never played.
test('a Pause during a switch ends the pending selection', async () => {
  const old = { src: '/track?path=old.flac', path: 'old.flac', title: 'Old', artist: 'A' };
  const next = { src: '/track?path=next.flac', path: 'next.flac', title: 'Next', artist: 'A' };
  let finishStart;
  let paused = false;
  const { context } = loadHelper({
    getPlayerElements: () => ({ title: new FakeElement() }),
    getPlayerPlaybackSnapshot: () => ({ currentTime: 12, duration: 200, paused, ended: false, src: old.src }),
    canStartPlaybackInThisTab: () => true,
    startStreamingTrack: () => new Promise((resolve) => { finishStart = resolve; }),
    pauseStreamingPlayback: () => { paused = true; },
    closeListenSegment: () => {},
    markListenSessionPaused: () => {},
    maybeScrobbleListenSession: async () => false,
    persistPausedListenSession: async () => {},
    releasePlaybackOwnership: async () => true,
  });
  context.state.player.current = old;
  const switching = context.playTrackFromPayload(next);
  await new Promise((resolve) => setImmediate(resolve));
  const pause = context.pausePlayerPlaybackForHandoff();
  finishStart({ generation: 2, streamId: 2, track: next });
  await switching;
  await pause;
  assert.equal(context.state.player.selectedTrack, null);
});

test('a Resume during a switch from a paused song ends the pending selection', async () => {
  const old = { src: '/track?path=old.flac', path: 'old.flac', title: 'Old', artist: 'A' };
  const { context } = loadHelper({
    getPlayerElements: () => ({ title: new FakeElement() }),
    getPlayerPlaybackSnapshot: () => ({ currentTime: 12, duration: 200, paused: true, ended: false, mode: 'paused', src: old.src }),
    canStartPlaybackInThisTab: () => true,
    startStreamingTrack: () => new Promise(() => {}),
    pauseStreamingPlayback: () => {},
    resumeStreamingPlayback: async () => false,
  });
  context.state.player.current = old;
  void context.playTrackFromPayload({ src: '/track?path=next.flac', path: 'next.flac', title: 'Next', artist: 'A' });
  await new Promise((resolve) => setImmediate(resolve));
  context.togglePlayerPlayback({ focusTimelineOnResume: false });
  assert.equal(context.state.player.selectedTrack, null);
});

test('cancelling a pending selection keeps its stream from starting after a handover stopped the tab', async () => {
  const frames = [];
  const starts = [];
  const { context } = loadHelper({
    document: { hidden: false, querySelectorAll: () => [], addEventListener: () => {} },
    requestAnimationFrame: (callback) => frames.push(callback),
    setTimeout: (callback, delay) => (delay ? 0 : setImmediate(callback)),
    clearTimeout: () => {},
    getPlayerElements: () => ({ title: new FakeElement() }),
    canStartPlaybackInThisTab: () => true,
    startStreamingTrack: async (track) => { starts.push(track.path); return { generation: 2, streamId: 2, track }; },
  });
  context.state.player.current = { src: 'old', path: 'old.flac', title: 'Old', artist: 'A' };
  context.state.player.streaming = { context: { state: 'running' } };
  const switching = context.playTrackFromPayload({ src: 'new', path: 'new.flac', title: 'New', artist: 'A' });
  await new Promise((resolve) => setImmediate(resolve));
  context.cancelPendingPlayerSelection();
  frames.shift()();
  assert.equal(await switching, false);
  assert.deepEqual(starts, []);
  assert.equal(context.state.player.selectedTrack, null);
});

test('a refused press that superseded a pending switch leaves no pending selection behind', async () => {
  let refuse = false;
  const { context } = loadHelper({
    getPlayerElements: () => ({ title: new FakeElement() }),
    getPlayerPlaybackSnapshot: () => ({ currentTime: 12, duration: 200, paused: false, ended: false, src: 'old' }),
    canStartPlaybackInThisTab: () => !refuse,
    startStreamingTrack: () => new Promise(() => {}),
  });
  context.state.player.current = { src: 'old', path: 'old.flac', title: 'Old', artist: 'A' };
  void context.playTrackFromPayload({ src: 'b', path: 'b.flac', title: 'B', artist: 'A' });
  await new Promise((resolve) => setImmediate(resolve));
  refuse = true;
  assert.equal(await context.playTrackFromPayload({ src: 'c', path: 'c.flac', title: 'C', artist: 'A' }), false);
  assert.equal(context.state.player.selectedTrack, null);
});

test('a clicked track shows as playing before streaming starts', async () => {
  let finishStart;
  const shown = [];
  const { context } = loadHelper({
    state: { player: { current: { path: 'old.flac' }, selectedTrack: null, loopActive: false } },
    getPlayerPlaybackSnapshot: () => ({ currentTime: 3, duration: 42 }),
    startStreamingTrack: () => new Promise((resolve) => { finishStart = resolve; }),
    getPlayerElements: () => ({}),
    refreshTrackModalPlaybackState: () => shown.push(context.state.player.selectedTrack?.path || ''),
    refreshNonAlbumModalPlaybackState: () => {},
  });

  const playing = context.playTrackFromPayload({ path: 'new.flac', src: 'new' });

  assert.deepEqual(shown, ['new.flac'], 'the row updates before the switch completes');
  finishStart(null);
  await assert.rejects(playing, /did not start/);
  assert.equal(context.state.player.selectedTrack, null, 'a failed switch shows the real track again');
});

test('an ended song frees playback only after its last audio has left the output', async () => {
  const order = [];
  const track = { path: 'C:/Music/last.flac', src: '/track?path=last.flac' };
  const { context } = loadHelper({
    drainStreamingOutput: async () => { order.push('drained'); },
    releasePlaybackOwnership: async () => { order.push('claim-released'); },
  });
  context.state.player.current = track;

  await context.handleStreamingPlaybackEnded({ generation: 1, streamId: 9, trackPath: track.path, currentTime: 60 });

  assert.deepEqual(order, ['drained', 'claim-released']);
});

test('Play during a press that still waits shows the song it resumes, not the waiting one', async () => {
  const { context } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({
      currentTime: 12, duration: 60, paused: true, ended: false, src: '/track?path=song.flac',
    }),
    canStartPlaybackInThisTab: () => new Promise(() => {}),
    startStreamingTrack: () => new Promise(() => {}),
  });
  void context.playTrackFromPayload({ path: 'C:/Music/waiting.flac', src: '/track?path=waiting.flac', title: 'Waiting' });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(context.state.player.selectedTrack?.title, 'Waiting');

  context.togglePlayerPlayback({ focusTimelineOnResume: false });

  assert.equal(context.state.player.selectedTrack ?? null, null);
});

for (const how of ['could not open', 'lost its socket']) {
  test(`an outage start whose silent stream ${how} starts by itself once the server answers`, async () => {
    let resolveClaim;
    const claim = new Promise((resolve) => { resolveClaim = resolve; });
    let mode = 'paused';
    const starts = [];
    const { context } = loadHelper({
      getPlayerPlaybackSnapshot: () => ({ mode, currentTime: 0, duration: 60, paused: true, ended: false, src: '' }),
      canStartPlaybackInThisTab: () => claim,
      startStreamingTrack: async (track, options) => {
        starts.push(options.startSeconds);
        if (starts.length > 1) { mode = 'playing'; return { track }; }
        mode = 'error';
        if (how === 'could not open') throw new Error('no network');
        return { track };
      },
    });

    const pressed = context.playTrackFromPayload({ path: 'C:/Music/outage.flac', src: '/track?path=outage.flac',
      title: 'Outage' }, { autoplay: true, startSeconds: 42 });
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(starts, [42]);

    resolveClaim(true);

    assert.equal(await pressed, true);
    assert.deepEqual(starts, [42, 42]);
  });
}

test('an outage resume whose stream died starts at its place once the server answers', async () => {
  let resolveClaim;
  const claim = new Promise((resolve) => { resolveClaim = resolve; });
  let mode = 'paused';
  const starts = [];
  const { context } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({ mode, currentTime: 12, duration: 60, paused: true, ended: false,
      src: '/track?path=song.flac' }),
    canStartPlaybackInThisTab: () => claim,
    resumeStreamingPlayback: async () => { mode = 'error'; return false; },
    startStreamingTrack: async (track, options) => { starts.push(options.startSeconds); return { track }; },
  });

  context.togglePlayerPlayback({ focusTimelineOnResume: false });
  await new Promise((resolve) => setImmediate(resolve));
  resolveClaim(true);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(starts, [12]);
});

test('an app start that failed after its answer is not started a second time', async () => {
  let starts = 0;
  const { context } = loadHelper({
    loadsSilentlyWhileAsking: () => false,
    getPlayerPlaybackSnapshot: () => ({ mode: 'error', currentTime: 0, duration: 60, paused: true, ended: false, src: '' }),
    canStartPlaybackInThisTab: async () => true,
    startStreamingTrack: async (track) => { starts += 1; return { track }; },
  });

  await context.playTrackFromPayload({ path: 'C:/Music/app.flac', src: '/track?path=app.flac', title: 'App' });

  assert.equal(starts, 1);
});

// Global player with an album queue playing, `loopCount` saved loops loaded,
// and the real persistence, waveform, and saved-loop refresh collaborators.
function loadCountedPlayer(counter, loopCount) {
  const { countedCollection } = require('../helpers/bounded-interaction-counter.js');
  const runtimeDir = path.dirname(helperPath);
  const documentListeners = new Map();
  const document = {
    activeElement: null,
    documentElement: new FakeElement(),
    querySelector: () => { counter.count('domQueries'); return null; },
    querySelectorAll: () => { counter.count('domQueries'); return []; },
    getElementById: () => null,
    addEventListener(name, handler) {
      const handlers = documentListeners.get(name) || [];
      handlers.push(handler);
      documentListeners.set(name, handlers);
    },
    dispatch(name, event = {}) {
      for (const handler of documentListeners.get(name) || []) handler(event);
    },
  };
  const timelineParent = new FakeElement();
  const timeline = new FakeElement({ tagName: 'INPUT', type: 'range', parentElement: timelineParent, rectangle: { left: 0, width: 600 } });
  timeline.style = { setProperty: () => counter.count('domMutations') };
  const time = new FakeElement();
  const queueTracks = countedCollection(Array.from({ length: 12 }, (_value, index) => ({
    src: `/track?path=album/${index}.flac`, path: `album/${index}.flac`, title: `Track ${index}`, artist: 'Artist', album: 'Album',
  })), counter);
  const currentTrack = queueTracks[3];
  const loops = countedCollection(Array.from({ length: loopCount }, (_value, index) => ({ id: `loop-${index}` })), counter);
  const playerElements = { player: new FakeElement(), timeline, time };
  const { context, audio } = loadHelper({
    document,
    timeline,
    getPlayerDuration: () => 300,
    getTimelineSecondsFromClientX: clientX => clientX / 2,
    seekStreamingPlayback: (seconds) => { audio.currentTime = seconds; },
    setLocalStorageItem: () => counter.count('outputEmissions'),
    removeLocalStorageItem: () => {},
    getLocalStorageItem: () => null,
    PLAYER_STATE_STORAGE_KEY: 'albumhaven.playerState.v1',
    window: {
      ButtonComponent: require('../../../music_app/static/js/button-component.js'),
      innerWidth: 1280,
      addEventListener: () => {},
    },
  });
  for (const name of ['player-state-persistence-helpers.js', 'player-and-waveform.js', 'player-waveform-peaks.js', 'utility-loop-playback.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtimeDir, name), 'utf8'), context, { filename: name });
  }
  // The streaming engine and mounted player chrome stay injected seams.
  context.getPlayerElements = () => playerElements;
  context.getPlayerPlaybackSnapshot = () => ({
    currentTime: Number(audio.currentTime) || 0, duration: 300, paused: false, ended: false, src: currentTrack.src,
  });
  Object.assign(context.state.player, {
    current: currentTrack,
    playbackQueue: { tracks: queueTracks, currentIndex: 3 },
    appearance: { seekbarMode: 'default' },
  });
  Object.assign(context.state.utility, { loops, loopsLoaded: true, loopEditors: {} });
  context.attachPlayerEvents();
  return { context, document, timeline, timelineParent, time };
}

test('bounded interaction: global seekbar drag and input stay album-bounded with 1,000 saved loops', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  // Both hot events measure under the entry's registered budgets; a drag move
  // additionally proves it visits, queries, and persists nothing.
  for (const [event, dragMoveLimits] of [
    ['pointermove', { itemsVisited: 0, domQueries: 0, outputEmissions: 0 }],
    ['input', null],
  ]) {
    const run = async (cardinality) => {
      const counter = createInteractionCounter();
      const player = loadCountedPlayer(counter, cardinality);
      player.context.updatePlayerUi();
      if (event === 'pointermove') {
        player.timelineParent.dispatch('pointerdown', { target: player.timeline, clientX: 100, preventDefault() {} });
      }
      const work = await counter.measure(() => {
        for (let step = 1; step <= 10; step += 1) {
          if (event === 'pointermove') player.document.dispatch('pointermove', { clientX: 100 + step * 20, preventDefault() {} });
          else {
            player.timeline.value = String(step * 10);
            player.timeline.dispatch('input');
          }
        }
      });
      assert.equal(player.time.textContent, event === 'pointermove' ? '2:30 / 5:00' : '1:40 / 5:00');
      return work;
    };
    const results = await measureScalePair({
      id: 'js:runtime/player-loop-playback.js#attachPlayerEvents',
      small: 20,
      large: 1000,
      run,
      budgets: { itemsVisited: 120, domQueries: 10, domMutations: 10, outputEmissions: 10 },
      growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
    });
    for (const [metric, limit] of Object.entries(dragMoveLimits || {})) {
      for (const work of [results.small, results.large]) assert.ok(work[metric] <= limit, `${event} ${metric}=${work[metric]} exceeds ${limit}`);
    }
  }
});

test('bounded interaction: mobile player metadata motion measures its three rows after 1,000 track changes', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const { createCountedDom } = require('../helpers/counted-dom.js');
  const run = async (trackChanges) => {
    const counter = createInteractionCounter();
    const { CountedElement, createElement } = createCountedDom(counter);
    const ownerDocument = { createElement: tag => Object.assign(createElement(tag), { scrollWidth: 240 }) };
    const row = () => {
      const element = new CountedElement('SPAN', { ownerDocument, clientWidth: 100 });
      element.removeAttribute = name => { delete element.attributes[name]; };
      element.querySelector = selector => {
        counter.count('domQueries');
        return element.children.find(child => child.getAttribute(selector.slice(1, -1)) !== null) || null;
      };
      Object.defineProperty(element, 'textContent', {
        get: () => element.text,
        set(value) { counter.count('domMutations'); element.children = []; element.text = String(value); },
      });
      return element;
    };
    const els = { artist: row(), title: row(), albumLink: row() };
    const frames = [];
    const listeners = new Map();
    let observed = null;
    const { context } = loadHelper({
      usesMobilePageLayout: () => true,
      resolveRunningLineMotion: ({ scrollWidth, clientWidth }) => {
        counter.count('itemsVisited');
        return { overflowing: scrollWidth > clientWidth, distance: scrollWidth - clientWidth, durationMs: 4200 };
      },
      applyRunningLineMotion: (element, motion) => {
        element.style?.setProperty?.('--running-line-distance', `${motion.distance}px`);
        element.style?.setProperty?.('--running-line-duration', `${motion.durationMs}ms`);
      },
      clearRunningLineMotion: (element) => {
        element.style?.removeProperty?.('--running-line-distance');
        element.style?.removeProperty?.('--running-line-duration');
      },
      ResizeObserver: class {
        constructor(callback) { counter.count('observers'); observed = callback; }
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    });
    Object.assign(context.window, {
      addEventListener: (name, listener) => { counter.count('listeners'); listeners.set(name, listener); },
      removeEventListener() {},
      requestAnimationFrame: (callback) => { counter.count('animationFrames'); frames.push(callback); return frames.length; },
      cancelAnimationFrame() {},
    });
    const flushFrames = () => frames.splice(0).forEach(callback => callback());
    for (let change = 0; change < trackChanges; change += 1) {
      context.renderGlobalPlayerMetadata(els, { artist: `Artist ${change}`, title: `Title ${change}`, album: `Album ${change}` });
      flushFrames();
    }
    const work = await counter.measure(() => {
      for (let step = 0; step < 10; step += 1) {
        listeners.get('resize')();
        flushFrames();
        observed([]);
        flushFrames();
      }
    });
    assert.ok(els.title.classes.has('is-metadata-overflowing'));
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/player-loop-playback.js#syncGlobalPlayerMetadataMotion',
    small: 10,
    large: 1000,
    run,
    budgets: { itemsVisited: 60, domMutations: 180, animationFrames: 20, observers: 0, listeners: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('playing a stopped restored CUE track gets its segment reference before the stream opens', async () => {
  const track = { src: '/track?cue=cue%3Atwo', path: 'cue:two', cueSegmentRef: 'cue:two', title: 'Two' };
  const calls = [];
  const { context } = loadHelper({
    state: {
      player: {
        current: track, listenSession: null, loopActive: false, loopStart: 0, loopEnd: 30, saveBusy: false,
        waveform: { renderToken: 0 },
      },
      utility: {
        loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
        selectedLoopDetailMode: '', activeTab: '',
      },
    },
    getPlayerPlaybackSnapshot: () => ({ currentTime: 0, paused: true, ended: false, mode: 'stopped', src: track.src }),
    canStartPlaybackInThisTab: () => true,
    resumeStreamingPlayback: async () => true,
    startStreamingTrack: async (started) => { calls.push(['stream', started.playbackRef]); return { generation: 1 }; },
  });
  context.cueTrackNeedsPlaybackRef = (current) => !current.playbackRef;
  context.attachCuePlaybackRef = async (current) => { calls.push(['refs']); current.playbackRef = 'segment-ref'; };
  context.beginStreamingPlayerListenSession = () => {};
  context.updatePlayerUi = () => {};

  assert.equal(context.togglePlayerPlayback({ focusTimelineOnResume: false }), true);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(calls, [['refs'], ['stream', 'segment-ref']]);
});

// A reloaded page restores its song paused, and that open waits on its reference, decoders and rate. A Play
// before it opened has no stream to resume: a resume there showed Pause and stayed silent (hosted
// FTC-PLAYER-031). The song starts afresh at its saved place, also while the claim is still being asked. The
// engine reads 0 until that open, so the place is the one the restore kept (hosted FTC-PLAYER-038 heard 0.06 s).
for (const [title, claim] of [
  ['Play before a restored song opened starts it at its saved place', true],
  ['Play before a restored song opened starts it once the claim is granted, without an early resume', null],
]) {
  test(title, async () => {
    const track = { src: '/track?cue=cue%3Afour', path: 'cue:four', cueSegmentRef: 'cue:four', title: 'Four' };
    const calls = [];
    const { context } = loadHelper({
      state: {
        player: {
          current: track, listenSession: null, loopActive: false, loopStart: 0, loopEnd: 30, saveBusy: false,
          waveform: { renderToken: 0 }, restoredPlace: { path: 'cue:four', seconds: 3.5 },
        },
        utility: {
          loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
          selectedLoopDetailMode: '', activeTab: '',
        },
      },
      getPlayerPlaybackSnapshot: () => ({ currentTime: 0, paused: true, ended: false, mode: 'prepared', src: track.src }),
      canStartPlaybackInThisTab: () => (claim === true ? true : Promise.resolve(true)),
      resumeStreamingPlayback: async () => { calls.push(['resume']); return true; },
      startStreamingTrack: async (started, options) => {
        calls.push(['stream', started.playbackRef, options.startSeconds]);
        return { generation: 2 };
      },
    });
    context.streamingPlaybackOpened = () => false;
    context.loadsSilentlyWhileAsking = () => true;
    context.cueTrackNeedsPlaybackRef = (current) => !current.playbackRef;
    context.attachCuePlaybackRef = async (current) => { calls.push(['refs']); current.playbackRef = 'segment-ref'; };
    context.beginStreamingPlayerListenSession = () => {};
    context.updatePlayerUi = () => {};

    assert.equal(context.togglePlayerPlayback({ focusTimelineOnResume: false }), true);
    for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));

    assert.deepEqual(calls, [['refs'], ['stream', 'segment-ref', 3.5]]);
    assert.equal(context.state.player.restoredPlace, null);
  });
}

// While that Play waits for the server, the restored stream may open (and the restore forget the place), the user may
// seek, or pick another song. The listen starts where the song does: one begun at 0 names seconds nobody heard and
// is not taken as going on with the listen the reload cut.
for (const [title, meanwhile, started] of [
  ['the restored song opens: the saved place stays', (context) => { context.state.player.restoredPlace = null; }, ['cue:four', 103.5]],
  ['a seek wins over the saved place', (context) => { context.state.player.restoredPlace = null; context.setPlayerPlaybackHead(42); }, ['cue:four', 42]],
  ['a seek to the start wins too', (context) => { context.setPlayerPlaybackHead(0); }, ['cue:four', 0]],
  ['another song starts at its own beginning', (context) => {
    void context.playTrackFromPayload({ src: '/track?path=five.flac', path: 'five.flac', title: 'Five' }, { autoplay: true });
  }, ['five.flac', 0]],
]) {
  test(`Play before a restored song opened, and while it waits ${title}`, async () => {
    const track = { src: '/track?cue=cue%3Afour', path: 'cue:four', cueSegmentRef: 'cue:four', title: 'Four' };
    const starts = [];
    const listens = [];
    const { context } = loadHelper({
      state: {
        player: {
          current: track, listenSession: null, loopActive: false, loopStart: 0, loopEnd: 30, saveBusy: false,
          waveform: { renderToken: 0 }, restoredPlace: { path: 'cue:four', seconds: 103.5 },
        },
        utility: {
          loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
          selectedLoopDetailMode: '', activeTab: '',
        },
      },
      getPlayerPlaybackSnapshot: () => ({ currentTime: 0, paused: true, ended: false, mode: 'prepared', src: track.src }),
      canStartPlaybackInThisTab: () => true,
      resumeStreamingPlayback: async () => true,
      seekStreamingPlayback: () => null,
      closeListenSegment: () => {},
      startStreamingTrack: async (startedTrack, options) => {
        starts.push([startedTrack.path, options.startSeconds]);
        return { generation: 2, track: startedTrack };
      },
    });
    let answer;
    context.streamingPlaybackOpened = () => false;
    context.cueTrackNeedsPlaybackRef = (current) => !current.playbackRef;
    context.attachCuePlaybackRef = (current) => new Promise((resolve) => {
      answer = () => { current.playbackRef = 'segment-ref'; resolve(); };
    });
    context.beginStreamingPlayerListenSession = (listened, seconds) => { listens.push([listened.path, seconds]); };
    context.updatePlayerUi = () => {};
    context.setCurrentPlayerTrack = (current) => { context.state.player.current = current; };

    assert.equal(context.togglePlayerPlayback({ focusTimelineOnResume: false }), true);
    for (let turn = 0; turn < 3; turn += 1) await new Promise((resolve) => setImmediate(resolve));
    meanwhile(context);
    answer();
    for (let turn = 0; turn < 10; turn += 1) await new Promise((resolve) => setImmediate(resolve));

    assert.deepEqual(starts, [started]);
    assert.deepEqual(listens, [started]);
  });
}

// The reference request of the first Play fails: nothing opened, so the engine cannot take a seek. The next Play
// starts at the sought place, or at the saved one without a seek.
for (const [title, sought, expected] of [
  ['after a seek, starts at the sought place', 42, 42],
  ['starts at the saved place', null, 103.5],
]) {
  test(`A second Play of a restored song, its first having failed, ${title}`, async () => {
    const track = { src: '/track?cue=cue%3Afour', path: 'cue:four', cueSegmentRef: 'cue:four', title: 'Four' };
    const starts = [];
    let requests = 0;
    const { context } = loadHelper({
      state: {
        player: {
          current: track, listenSession: null, loopActive: false, loopStart: 0, loopEnd: 30, saveBusy: false,
          waveform: { renderToken: 0 }, restoredPlace: { path: 'cue:four', seconds: 103.5 },
        },
        utility: {
          loops: [], loopsLoaded: false, selectedLoopId: '', selectedLoopGroupKey: '',
          selectedLoopDetailMode: '', activeTab: '',
        },
      },
      getPlayerPlaybackSnapshot: () => ({ currentTime: 0, paused: true, ended: false, mode: 'prepared', src: track.src }),
      canStartPlaybackInThisTab: () => true,
      resumeStreamingPlayback: async () => true,
      seekStreamingPlayback: () => null,
      closeListenSegment: () => {},
      startStreamingTrack: async (_track, options) => { starts.push(options.startSeconds); return { generation: 2 }; },
    });
    context.streamingPlaybackOpened = () => false;
    context.cueTrackNeedsPlaybackRef = () => true;
    context.attachCuePlaybackRef = async () => { requests += 1; if (requests === 1) throw new Error('unanswered'); };
    context.beginStreamingPlayerListenSession = () => {};
    context.updatePlayerUi = () => {};
    const settle = async () => { for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve)); };

    context.togglePlayerPlayback({ focusTimelineOnResume: false });
    await settle();
    assert.deepEqual([requests, starts], [1, []]);
    if (sought !== null) context.setPlayerPlaybackHead(sought);
    context.togglePlayerPlayback({ focusTimelineOnResume: false });
    await settle();

    assert.deepEqual([requests, starts], [2, [expected]]);
  });
}

// A Play on the claim its pause kept sounds at once; only then does it tell the server it plays again, so
// other devices see it within one round trip and the request never delays the sound. "Sounds" is the
// resumed song's first audible rendered frame, which the engine reports, not the resume call returning.
test('a resume on the held claim sounds first, then sends its playing renewal without waiting for it', async () => {
  const order = [];
  let onFirstSound = null;
  const snapshot = { currentTime: 12, duration: 60, paused: true, ended: false, src: '/track?path=song.flac' };
  const { context } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
    pauseStreamingPlayback: async () => { snapshot.paused = true; },
    resumeStreamingPlayback: async (_startRequestId, _onStarted, _currentRole, firstSound) => {
      onFirstSound = firstSound;
      snapshot.paused = false;
      return true;
    },
    canStartPlaybackInThisTab: () => true,
    publishPlaybackPositionSoon: () => { order.push('playing renewal'); return new Promise(() => {}); },
  });
  context.state.player.current = { src: snapshot.src, path: 'C:/Music/song.flac', title: 'Song' };

  assert.equal(context.togglePlayerPlayback({ focusTimelineOnResume: false }), true);
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(order, [], 'resumed but not yet heard: no request');

  order.push('audible');
  onFirstSound();
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(order, ['audible', 'playing renewal']);
});

test('a resume that had to ask for the claim sends no extra renewal', async () => {
  const order = [];
  const snapshot = { currentTime: 12, duration: 60, paused: true, ended: false, src: '/track?path=song.flac' };
  const { context } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
    pauseStreamingPlayback: async () => { snapshot.paused = true; },
    resumeStreamingPlayback: async () => { order.push('audible'); snapshot.paused = false; return true; },
    canStartPlaybackInThisTab: async () => { order.push('claim asked'); return true; },
    publishPlaybackPositionSoon: () => { order.push('playing renewal'); },
  });
  context.state.player.current = { src: snapshot.src, path: 'C:/Music/song.flac', title: 'Song' };

  context.togglePlayerPlayback({ focusTimelineOnResume: false });
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setImmediate(resolve));

  assert.equal(order.includes('playing renewal'), false);
  assert.equal(order[0], 'claim asked');
});

test('pausing shows Play as soon as the sound stops, before the session and ownership round trips', async () => {
  const snapshot = {
    currentTime: 12, duration: 60, paused: false, ended: false, src: '/track?path=song.flac',
  };
  let finishSave;
  const pendingSave = new Promise((resolve) => { finishSave = resolve; });
  const { context, playButton } = loadHelper({
    getPlayerPlaybackSnapshot: () => ({ ...snapshot }),
    pauseStreamingPlayback: async () => { snapshot.paused = true; },
    maybeScrobbleListenSession: async () => false,
    persistPausedListenSession: () => pendingSave,
    releasePlaybackOwnership: async () => true,
  });
  context.state.player.listenSession = { id: 'session' };

  const pause = context.pausePlayerPlaybackForHandoff();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(playButton.getAttribute('aria-label'), 'Play',
    'the control must not keep saying Pause while the listen session is still saving');
  finishSave(true);
  assert.equal(await pause, true);
  assert.equal(playButton.getAttribute('aria-label'), 'Play');
});
