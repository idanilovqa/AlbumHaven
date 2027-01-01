const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');

function loadTrackTable() {
  const context = {
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'),
    encodeURIComponent,
    ButtonComponent: require(path.join(repoRoot, 'music_app', 'static', 'js', 'button-component.js')),
    // player-and-waveform.js owns the runtime formatter.
    formatTrackDuration: (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`,
  };
  vm.createContext(context);
  for (const filename of ['alert-components.js', 'compact-data-table.js', 'player-track-source.js', 'album-track-table.js']) {
    vm.runInContext(
      fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', filename), 'utf8'),
      context,
    );
  }
  return context;
}

function createSelectionHarness(context) {
  const listeners = new Map();
  const documentListeners = new Map();
  const scrollListeners = new Map();
  const timers = new Map();
  let nextTimer = 1;
  context.scheduleBrowserTimeout = (callback, delay) => {
    const id = nextTimer++;
    timers.set(id, { callback, delay });
    return id;
  };
  context.clearBrowserTimeout = (id) => timers.delete(id);
  const classList = () => {
    const values = new Set();
    return {
      add: value => values.add(value),
      remove: value => values.delete(value),
      contains: value => values.has(value),
    };
  };
  const rows = ['one', 'two', 'three', 'four'].map((path) => ({
    dataset: { trackRowPath: path },
    classList: classList(),
    attributes: {},
    setAttribute(name, value) { this.attributes[name] = String(value); },
    removeAttribute(name) { delete this.attributes[name]; },
    closest(selector) {
      return selector === '[data-track-row-path]' ? this : null;
    },
  }));
  const scrollTarget = {
    scrollTop: 0,
    scrollLeft: 0,
    addEventListener(type, handler) { scrollListeners.set(type, handler); },
    removeEventListener(type) { scrollListeners.delete(type); },
  };
  context.document = {
    addEventListener(type, handler) { documentListeners.set(type, handler); },
    removeEventListener(type) { documentListeners.delete(type); },
  };
  let queryCount = 0;
  const root = {
    addEventListener(type, handler) { listeners.set(type, handler); },
    removeEventListener(type) { listeners.delete(type); },
    querySelectorAll() { queryCount += 1; return rows; },
    closest() { return scrollTarget; },
  };
  const dispatch = (type, row, overrides = {}) => listeners.get(type)?.({
    target: row,
    pointerId: 1,
    pointerType: 'mouse',
    button: 0,
    clientX: 0,
    clientY: 0,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    preventDefault() {},
    stopImmediatePropagation() {},
    ...overrides,
  });
  const dispatchDocument = (type, overrides = {}) => documentListeners.get(type)?.({
    target: { closest: () => null },
    pointerId: 1,
    pointerType: 'mouse',
    button: 0,
    buttons: 0,
    clientX: 0,
    clientY: 0,
    ...overrides,
  });
  const runTimers = (delay) => {
    [...timers].forEach(([id, timer]) => {
      if (timer.delay !== delay) return;
      timers.delete(id);
      timer.callback();
    });
  };
  return {
    root, rows, scrollTarget, scrollListeners, listeners, documentListeners,
    dispatch, dispatchDocument, runTimers, queryCount: () => queryCount,
  };
}

test('a play button carries the track reference the server gave, so a press can name the song by it', () => {
  const context = loadTrackTable();

  assert.match(context.buildAlbumTrackPlayButtonHtml({ path: 'one.flac', trackId: 'TrackReference00000001' }),
    / data-track-id="TrackReference00000001" /);
  assert.match(context.buildAlbumTrackPlayButtonHtml({ path: 'one.flac' }), / data-track-id="" /);
  // A format or cover the server did not name adds nothing to the row.
  assert.doesNotMatch(context.buildAlbumTrackPlayButtonHtml({ path: 'one.flac' }), /data-track-(?:format|cover)/);
  assert.match(context.buildAlbumTrackPlayButtonHtml({ path: 'one.flac', fileFormat: 'flac', coverRef: 'c1' }), / data-track-format="flac"[^>]* data-track-cover="c1"/);
});

test('a play button carries the rate the scan read, so a press opens its stream at it the first time', () => {
  const context = loadTrackTable();

  assert.match(context.buildAlbumTrackPlayButtonHtml({ path: 'sea.mp3', sampleRate: 44_100 }),
    / data-track-sample-rate="44100"/);
  assert.doesNotMatch(context.buildAlbumTrackPlayButtonHtml({ path: 'sea.mp3' }), /data-track-sample-rate/);
});

test('AlbumTrackTable changes only the inner Play and Pause glyphs to centered shared SVGs', () => {
  const context = loadTrackTable();
  const idle = context.buildAlbumTrackPlayButtonHtml({ path: 'idle.flac', title: 'Idle' });
  const playing = context.buildAlbumTrackPlayButtonHtml({ path: 'playing.flac', title: 'Playing', isPlaying: true });

  assert.match(idle, /^<button class="play-track-button album-track-table__play"[^>]*type="button" aria-label="Play track"><svg class="ui-icon album-track-table__play-icon ui-icon--play"/);
  assert.match(playing, /^<button class="play-track-button album-track-table__play"[^>]*type="button" aria-label="Pause track"><svg class="ui-icon album-track-table__play-icon ui-icon--pause"/);
  assert.doesNotMatch(idle, /&#x25B6;|&#x23F8;/);
  assert.doesNotMatch(playing, /&#x25B6;|&#x23F8;/);
  assert.match(idle, /aria-hidden="true" focusable="false"/);
  assert.match(playing, /aria-hidden="true" focusable="false"/);
  const buttonCss = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'button-component.css'), 'utf8');
  assert.match(buttonCss, /\.ui-icon\s*\{[^}]*width:\s*1em[^}]*height:\s*1em[^}]*display:\s*block/s);
  assert.match(buttonCss, /\.ui-icon--play,[\s\S]*\.ui-icon--pause[^{]*\{[^}]*fill:\s*currentColor[^}]*stroke:\s*none/s);
});

test('AlbumTrackTable composes CompactDataTable compact rows and preserves playback hooks', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{
      discNumber: 1,
      discLabel: 'CD 1',
      tracks: [{ path: 'C:/Music/song.flac', title: 'Mystery Train', trackNumber: 3, duration: '6:52', isPlaying: true }],
    }],
    multiDisc: false,
    totalLength: '1h 17m 13s',
    playingAnimation: true,
  });

  assert.match(html, /data-cdt-density="compact"/);
  assert.match(html, /class="[^"]*album-track-table__row--playing/);
  assert.match(html, /class="play-track-button/);
  assert.match(html, /data-track-row-path="C:\/Music\/song\.flac"/);
  assert.match(html, /Mystery Train/);
  assert.match(html, /6:52/);
  assert.doesNotMatch(html, />Tracks</);
  assert.doesNotMatch(html, /album-track-table__disc-heading/);
  assert.match(html, /class="album-track-table__total"/);
});

test('the names after "feat." are the featured artists, up to a " / " or " • " join; nothing else is marked', () => {
  const context = loadTrackTable();
  const line = (credit) => context.buildAlbumTrackCreditHtml(credit).match(/^<span class="album-track-table__secondary"[^>]*><span>([\s\S]*)<\/span><\/span>$/)[1];
  const guest = (names) => `<span class="album-track-table__credit-guest">${names}</span>`;
  // Loose Tracks' line ends in the year, which is no guest.
  assert.equal(line('Лесной Маяк feat. K.R.V. • 1998'), `Лесной Маяк feat. ${guest('K.R.V.')} • 1998`);
  assert.equal(line('A feat. B / feat. C'), `A feat. ${guest('B')} / feat. ${guest('C')}`);
  assert.equal(line('Remixer / feat. Ada North, Ben Sol'), `Remixer / feat. ${guest('Ada North, Ben Sol')}`);
  assert.equal(line('feat. B &amp; C'.replace('&amp;', '&')), `feat. ${guest('B &amp; C')}`);
  assert.equal(line('Defeat. Later'), 'Defeat. Later');
  assert.equal(line('Velvet Harbor • 2001'), 'Velvet Harbor • 2001');
});

test('a title in another script shows its Latin form after a dot, dimmed; a title without one shows none (1A)', () => {
  const context = loadTrackTable();
  const title = (track) => context.buildAlbumTrackTableRow(track).cells.title.content;

  // Its language (D2 row 21) lets Settings "Exclude languages" hide it at once.
  assert.equal(title({ path: 'a.flac', title: '夜明け', titleTransliteration: 'Yoake', titleTransliterationLanguage: 'jpn', secondaryArtist: '星門' }),
    '<span class="album-track-table__title" data-hover-label="夜明け">夜明け<span class="album-track-table__transliteration" data-latin-language="jpn">'
    + '<span aria-hidden="true">•</span>Yoake</span><span class="album-track-table__secondary" data-hover-label="星門"><span>星門</span></span></span>');
  assert.equal(title({ path: 'b.flac', title: 'Kiss', titleTransliteration: '  ' }),
    '<span class="album-track-table__title" data-hover-label="Kiss">Kiss</span>');
  assert.match(title({ path: 'c.flac', title: 'x', titleTransliteration: '<b>' }), /•<\/span>&lt;b&gt;<\/span>/);
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'), 'utf8');
  assert.match(css, /\.album-track-table__transliteration\s*\{\s*color:\s*var\(--appearance-muted, var\(--muted\)\);\s*\}/);
});

test('a covered track names the original band right after its title, dimmed, before its Latin form', () => {
  const context = loadTrackTable();
  const title = (track) => context.buildAlbumTrackTableRow(track).cells.title.content;

  assert.equal(title({ path: 'a.flac', title: 'Steel Gate', coverOfArtist: 'Ironvale', titleTransliteration: 'Yoake' }),
    '<span class="album-track-table__title" data-hover-label="Steel Gate">Steel Gate<span class="album-track-table__cover-of"> (Ironvale cover)</span>'
    + '<span class="album-track-table__transliteration" data-latin-language=""><span aria-hidden="true">•</span>Yoake</span></span>');
  assert.equal(title({ path: 'b.flac', title: 'Own Song', coverOfArtist: '  ' }),
    '<span class="album-track-table__title" data-hover-label="Own Song">Own Song</span>');
  assert.match(title({ path: 'c.flac', title: 'x', coverOfArtist: '<b>' }), /\(&lt;b&gt; cover\)/);
  // Only a covered row's line may wrap on a phone.
  assert.match(context.buildAlbumTrackTableRow({ title: 'x', coverOfArtist: 'Ironvale' }).className, /__row--covered/);
  assert.doesNotMatch(context.buildAlbumTrackTableRow({ title: 'x' }).className, /--covered/);
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'), 'utf8');
  assert.match(css, /\.album-track-table__cover-of\s*\{[^}]*color:\s*var\(--appearance-muted, var\(--muted\)\);/);
});

test('AlbumTrackTable renders shared loading rows with the real table geometry', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{ discLabel: 'Loading', loadingRows: 4 }],
    showPath: true,
    collapsibleGroups: true,
    ariaLabel: 'Loading loose tracks',
  });

  assert.match(html, /aria-busy="true"/);
  assert.equal((html.match(/album-track-table__row--skeleton/g) || []).length, 4);
  assert.match(html, /album-track-table__skeleton--heading/);
  assert.match(html, /data-cdt-column="path"/);
  assert.doesNotMatch(html, />Loading<\/summary>/);
});

test('A disc with a subtitle is a CD, rendered with the normal disc heading', () => {
  // Owner 2026-11-15: CD names (e.g. Alien's two soundtrack discs) display as CDs, like main; named sections are different.
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [
      { discNumber: 1, discLabel: 'CD 1 • The Complete Original Score', tracks: [{ path: 'one.flac', title: 'One' }] },
      { discNumber: 2, discLabel: 'CD 2 • The Original 1979 Soundtrack Album', tracks: [{ path: 'two.flac', title: 'Two' }] },
    ],
  });
  assert.doesNotMatch(html, /album-track-table__disc--named/);
  assert.match(html, /album-track-table__disc-heading">CD 1 • The Complete Original Score<\/h4>/);
  assert.match(html, /album-track-table__disc-heading">CD 2 • The Original 1979 Soundtrack Album<\/h4>/);
});

test('AlbumTrackTable uses an opaque member identity without inventing another table', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{ tracks: [{
      media_ref: 'opaque-resume-token',
      playback_ref: 'opaque-playback-ref',
      playback_ref_expires_at: '2099-01-01T00:00:00Z',
      title: 'Path-free song',
    }] }],
  });

  assert.match(html, /data-track-row-path="opaque-resume-token"/);
  assert.match(html, /data-media-ref="opaque-resume-token"/);
  assert.match(html, /data-playback-ref="opaque-playback-ref"/);
  assert.match(html, /data-playback-ref-expires-at="2099-01-01T00:00:00Z"/);
  assert.match(html, /data-src="\/track\?ref=opaque-resume-token"/);
  assert.doesNotMatch(html, /data-cdt-column="path"/);
});

test('AlbumTrackTable carries opaque CUE identity through the shared play button', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{ tracks: [{ cue_segment_ref: 'cue:logical-track', title: 'Logical CUE track' }] }],
  });

  assert.match(html, /data-track-row-path="cue:logical-track"/);
  assert.match(html, /data-cue-segment-ref="cue:logical-track"/);
  assert.match(html, /data-src="\/track\?cue=cue%3Alogical-track"/);
  assert.doesNotMatch(html, /data-cdt-column="path"/);
});

test('AlbumTrackTable reserves a headerless problem column immediately before Length', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{
      discNumber: 1,
      tracks: [
        { path: 'problem.flac', title: 'Problem Track', trackNumber: 1, duration: '4:05', isProblematic: true },
        { path: 'clean.flac', title: 'Clean Track', trackNumber: 2, duration: '3:22' },
      ],
    }],
  });

  assert.match(html, /--cdt-columns: var\(--album-track-table-columns\)/);
  assert.match(html, /<div class="album-track-table" data-track-problem-column /);
  assert.doesNotMatch(html, /data-cdt-column="play"/);
  assert.match(html, /data-cdt-column="title"[^>]*>Track<\/div><div data-cdt-column="problem" data-cdt-action aria-hidden="true"><\/div><div role="columnheader" data-cdt-column="duration"/);
  assert.match(html, /data-cdt-column="title"[^>]*><span[^>]*>Problem Track<\/span><\/div><div role="cell" data-cdt-column="problem" data-cdt-action><button class="track-problem-link"/);
  assert.match(html, /data-cdt-column="problem" data-cdt-action><button[\s\S]*data-open-track-problematic="1"[\s\S]*aria-label="Open this track in Problematic Files">!<\/button><\/div><div role="cell" data-cdt-column="duration"/);
  assert.match(html, /data-cdt-row-key="clean\.flac"[\s\S]*data-cdt-column="problem" data-cdt-action><\/div><div role="cell" data-cdt-column="duration"/);
});

test('AlbumTrackTable names the track problem on the Problematic Files icon', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{
      discNumber: 1,
      tracks: [{
        path: 'problem.flac', title: 'Problem Track', trackNumber: 1, duration: '4:05',
        isProblematic: true, problemReasons: ['Year mismatch', 'Missing album artist'],
      }],
    }],
  });

  // The hover names the problems; the accessible name stays the stable action name.
  const title = 'Year mismatch, Missing album artist. Open this track in Problematic Files';
  assert.match(html, new RegExp(`class="track-problem-link"[^>]*title="${title}"[^>]*aria-label="Open this track in Problematic Files"`));
});

test('AlbumTrackTable links a track with an outside copy to the Problematic Files entry of that copy', () => {
  // Owner (2026-11-24): the album's own track shows the icon, and it leads to the copy's entry.
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{
      discNumber: 1,
      tracks: [{
        path: 'Album/01.flac', title: 'Copied Song', trackNumber: 1, duration: '3:00',
        isProblematic: true, problemReasons: ['Duplicate track outside album folder'],
        problemTrackPath: 'Copied songs/1-01.flac',
      }],
    }],
  });

  assert.match(html, /class="track-problem-link"[^>]*data-track-path="Copied songs\/1-01\.flac"/);
});

test('AlbumTrackTable Loose Tracks variant inserts File path and drops the unused problem slot', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    showPath: true,
    forceGroupLabels: true,
    ariaLabel: 'Loose tracks',
    groups: [{
      discLabel: 'Non-album rarity',
      tracks: [{
        path: 'C:/Music/Artist/Rare.flac',
        title: 'Rare Song',
        secondaryArtist: 'Guest Artist',
        displayPath: 'Artist/Rare.flac',
        trackNumber: 1,
        duration: '4:05',
      }],
    }],
    totalLength: '4:05',
  });

  assert.match(html, /<div class="album-track-table" data-track-path-column data-playing-animation/);
  assert.doesNotMatch(html, /data-cdt-column="problem"/, 'no listed track is problematic, so its space goes to other columns');
  assert.match(html, /aria-label="Loose tracks — Non-album rarity"/);
  assert.match(html, /album-track-table__disc-heading[^>]*>Non-album rarity<\/h4>/);
  assert.match(html, /data-cdt-column="number"[^>]*>#<[\s\S]*data-cdt-column="title"[^>]*>Track<[\s\S]*data-cdt-column="path"[^>]*>File path<\/div><div role="columnheader" data-cdt-column="duration"[^>]*>Length/);
  assert.match(html, /class="album-track-table__secondary" data-hover-label="Guest Artist"><span>Guest Artist<\/span>/);
  assert.match(html, /data-cdt-column="path"[^>]*><span class="album-track-table__path" title="Artist\/Rare\.flac">Artist\/Rare\.flac<\/span>/);
  assert.match(html, /data-cdt-column="path"[^>]*><span class="album-track-table__path"[^<]*<\/span><\/div><div role="cell" data-cdt-column="duration"/);
  assert.ok(html.includes('<div class="album-track-table__total"><div class="album-track-table__aggregate-total">Total Length: 4:05</div></div>'), 'one Total Length summary closes the loose-track table');
});

test('AlbumTrackTable composes caller-owned optional columns and a narrow title supplement', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{ tracks: [{ path: 'track.flac', title: 'Track', rating: 4, plays: 23 }] }],
    optionalColumns: [
      {
        key: 'rating', label: 'Rating', width: '72px', visibility: 'desktop',
        cell: track => `<span class="test-rating">${track.rating}/5</span>`,
      },
      {
        key: 'plays', label: 'Plays', width: '48px',
        cell: track => `<span class="test-plays">${track.plays}</span>`,
      },
    ],
    mobile: 'grouped',
    mobileColumns: '36px minmax(0, 1fr) 48px minmax(54px, auto)',
    mobileTitleSupplement: track => `<span class="test-mobile-meta">${track.rating}/5</span>`,
  });

  assert.match(html, /--cdt-columns: 36px minmax\(0, 1fr\) 72px 48px minmax\(54px, auto\)/, 'no listed track is problematic, so no Problem slot');
  assert.match(html, /--cdt-mobile-columns: 36px minmax\(0, 1fr\) 48px minmax\(54px, auto\)/);
  assert.match(html, /data-cdt-mobile="grouped"/);
  assert.match(html, /data-cdt-column="rating" data-cdt-visibility="desktop"/);
  assert.match(html, /class="test-rating">4\/5/);
  assert.match(html, /class="test-plays">23/);
  assert.match(html, /album-track-table__mobile-meta[^>]*><span class="test-mobile-meta">4\/5/);
});

test('TrackSelectionController supports desktop range drag and additive taps', () => {
  const context = loadTrackTable();
  const harness = createSelectionHarness(context);
  const changes = [];
  const controller = new context.TrackSelectionController(harness.root, {
    onChange: paths => changes.push([...paths]),
  });

  harness.dispatch('pointerdown', harness.rows[0]);
  harness.dispatch('pointermove', harness.rows[2], { clientY: 40 });
  harness.dispatch('pointerup', harness.rows[2], { clientY: 40 });
  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['one', 'two', 'three']);

  harness.dispatch('pointerdown', harness.rows[3], { ctrlKey: true });
  harness.dispatch('pointerup', harness.rows[3], { ctrlKey: true });
  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['one', 'two', 'three', 'four']);
  assert.deepEqual(changes.at(-1), ['one', 'two', 'three', 'four']);
  let doubleClickPrevented = false;
  let doubleClickStopped = false;
  harness.dispatch('dblclick', harness.rows[1], {
    preventDefault: () => { doubleClickPrevented = true; },
    stopImmediatePropagation: () => { doubleClickStopped = true; },
  });
  assert.equal(doubleClickPrevented, true);
  assert.equal(doubleClickStopped, true);
  for (const row of harness.rows) {
    assert.equal(row.classList.contains('album-track-table__row--selected'), true);
    assert.equal(row.attributes['aria-selected'], 'true');
  }
});

// A windowed list mounts only the rows near the screen: a range is every listed row between its ends all the same.
test('a range takes every listed row between its ends, mounted or not, by Shift-click, Shift-Space and drag', () => {
  const listed = ['zero', 'one', 'a', 'two', 'b', 'c', 'three', 'four', 'last'];
  const start = () => {
    const context = loadTrackTable();
    const harness = createSelectionHarness(context);
    let reads = 0;
    const order = [...listed];
    const controller = new context.TrackSelectionController(harness.root, { rowOrder: () => { reads += 1; return [...order]; } });
    const click = (row, options = {}) => { harness.dispatch('pointerdown', row, options); harness.dispatch('pointerup', row, options); };
    return { harness, order, controller, click, reads: () => reads, selected: () => Array.from(controller.getSelectedPaths()).sort((a, b) => listed.indexOf(a) - listed.indexOf(b)) };
  };

  const clicked = start();
  clicked.click(clicked.harness.rows[0], { ctrlKey: true });
  assert.equal(clicked.reads(), 0, 'a single row needs no order');
  clicked.click(clicked.harness.rows[2], { shiftKey: true });
  assert.deepEqual(clicked.selected(), ['one', 'a', 'two', 'b', 'c', 'three']);
  assert.equal(clicked.reads(), 1);
  // The first click's row may have left the window since.
  clicked.harness.rows.splice(0, 2);
  clicked.controller.refreshRows();
  clicked.click(clicked.harness.rows[1], { shiftKey: true });
  assert.deepEqual(clicked.selected(), ['one', 'a', 'two', 'b', 'c', 'three', 'four']);

  const upward = start();
  upward.click(upward.harness.rows[2], { ctrlKey: true });
  upward.harness.dispatch('keydown', upward.harness.rows[1], { key: ' ', shiftKey: true });
  assert.deepEqual(upward.selected(), ['two', 'b', 'c', 'three']);

  // A drag that turns back gives up what it left; a page that arrives meanwhile moves nothing it holds.
  const dragged = start();
  dragged.harness.dispatch('pointerdown', dragged.harness.rows[0]);
  dragged.harness.dispatch('pointermove', dragged.harness.rows[3]);
  assert.deepEqual(dragged.selected(), ['one', 'a', 'two', 'b', 'c', 'three', 'four']);
  dragged.order.unshift('new');
  dragged.controller.refreshRows();
  dragged.harness.dispatch('pointermove', dragged.harness.rows[1]);
  dragged.harness.dispatch('pointerup', dragged.harness.rows[1]);
  assert.deepEqual(dragged.selected(), ['one', 'a', 'two']);
  assert.equal(dragged.reads(), 1, 'one read a drag, not one a crossed row');
});

test('TrackSelectionController caches rows, suppresses native drag selection, and clears in one action', () => {
  const context = loadTrackTable();
  const harness = createSelectionHarness(context);
  let pointerDownPrevented = 0;
  const controller = new context.TrackSelectionController(harness.root);

  harness.dispatch('pointerdown', harness.rows[0], { preventDefault: () => { pointerDownPrevented += 1; } });
  harness.dispatch('pointermove', harness.rows[3], { clientY: 60 });
  harness.dispatch('pointerup', harness.rows[3], { clientY: 60 });

  assert.equal(pointerDownPrevented, 1);
  assert.equal(harness.queryCount(), 1, 'drag selection must not rescan rendered rows');
  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['one', 'two', 'three', 'four']);
  controller.clear();
  assert.deepEqual(Array.from(controller.getSelectedPaths()), []);
  assert.equal(harness.queryCount(), 1, 'clear must reuse the cached row index');
});

test('Space on a row at work neither selects it nor scrolls the page, and Escape on it clears the selection', () => {
  const context = loadTrackTable();
  const harness = createSelectionHarness(context);
  const controller = new context.TrackSelectionController(harness.root);
  let kept = 0;
  const press = (row, key) => harness.dispatch('keydown', row, { key, preventDefault: () => { kept += 1; } });
  press(harness.rows[0], ' ');
  assert.deepEqual([Array.from(controller.getSelectedPaths()), kept], [['one'], 1]);
  const { getAttribute } = harness.rows[1];
  harness.rows[1].getAttribute = name => (name === 'aria-busy' ? 'true' : getAttribute?.call(harness.rows[1], name));
  press(harness.rows[1], ' ');
  assert.deepEqual([Array.from(controller.getSelectedPaths()), kept], [['one'], 2]);
  press(harness.rows[1], 'Escape');
  assert.deepEqual([Array.from(controller.getSelectedPaths()), kept], [[], 3]);
});

test('TrackSelectionController ends drag when the pointer is released outside the table', () => {
  const context = loadTrackTable();
  const harness = createSelectionHarness(context);
  const controller = new context.TrackSelectionController(harness.root);

  harness.dispatch('pointerdown', harness.rows[0], { buttons: 1 });
  harness.dispatch('pointermove', harness.rows[1], { buttons: 1, clientY: 20 });
  harness.dispatchDocument('pointerup');
  harness.dispatch('pointermove', harness.rows[3], { buttons: 0, clientY: 60 });

  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['one', 'two']);
  assert.equal(controller.gesture, null);
  assert.equal(harness.queryCount(), 1, 'outside release must not rescan rendered rows');
});

test('TrackSelectionController stops a stale drag when pointer movement reports no pressed button', () => {
  const context = loadTrackTable();
  const harness = createSelectionHarness(context);
  const controller = new context.TrackSelectionController(harness.root);

  harness.dispatch('pointerdown', harness.rows[0], { buttons: 1 });
  harness.dispatch('pointermove', harness.rows[1], { buttons: 1, clientY: 20 });
  harness.dispatch('pointermove', harness.rows[2], { buttons: 0, clientY: 40 });
  harness.dispatch('pointermove', harness.rows[3], { buttons: 0, clientY: 60 });

  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['one', 'two']);
  assert.equal(controller.gesture, null);
  assert.equal(harness.queryCount(), 1, 'buttonless recovery must not rescan rendered rows');
});

test('TrackSelectionController deselects an already-selected drag range without rescanning every row', () => {
  const context = loadTrackTable();
  const harness = createSelectionHarness(context);
  const changes = [];
  const counts = [];
  const controller = new context.TrackSelectionController(harness.root, {
    onChange: paths => changes.push([...paths]),
    onCountChange: count => counts.push(count),
  });

  harness.dispatch('pointerdown', harness.rows[0]);
  harness.dispatch('pointermove', harness.rows[2], { clientY: 40 });
  harness.dispatch('pointerup', harness.rows[2], { clientY: 40 });
  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['one', 'two', 'three']);

  let pathReads = 0;
  const pathForRow = controller.pathForRow.bind(controller);
  controller.pathForRow = row => { pathReads += 1; return pathForRow(row); };
  harness.dispatch('pointerdown', harness.rows[0]);
  harness.dispatch('pointermove', harness.rows[1], { clientY: 20 });
  assert.equal(changes.length, 1, 'pointer movement must not rebuild the selected-path result');
  harness.dispatch('pointerup', harness.rows[1], { clientY: 20 });

  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['three']);
  assert.deepEqual(changes.at(-1), ['three']);
  assert.equal(counts.at(-1), 1);
  assert.ok(pathReads <= 3, `drag update read ${pathReads} row paths instead of using the cached index`);
  assert.equal(harness.queryCount(), 1);
});

test('TrackSelectionController requires a stationary 550 ms touch hold and cleans up', () => {
  const context = loadTrackTable();
  const harness = createSelectionHarness(context);
  const changes = [];
  const controller = new context.TrackSelectionController(harness.root, {
    onChange: paths => changes.push([...paths]),
  });

  harness.dispatch('pointerdown', harness.rows[0], { pointerType: 'touch' });
  harness.scrollTarget.scrollTop = 12;
  harness.scrollListeners.get('scroll')();
  harness.runTimers(550);
  assert.deepEqual(Array.from(controller.getSelectedPaths()), []);

  harness.scrollTarget.scrollTop = 0;
  harness.dispatch('pointerdown', harness.rows[0], { pointerType: 'touch' });
  harness.runTimers(550);
  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['one']);

  harness.dispatch('pointermove', harness.rows[2], {
    pointerType: 'touch', clientX: 0, clientY: 40,
  });
  harness.dispatch('pointerup', harness.rows[2], {
    pointerType: 'touch', clientX: 0, clientY: 40,
  });
  assert.deepEqual(
    Array.from(controller.getSelectedPaths()),
    ['one', 'two', 'three'],
    'dragging after the hold extends the touch selection range',
  );

  harness.dispatch('pointerdown', harness.rows[3], { pointerType: 'touch' });
  harness.dispatch('pointerup', harness.rows[3], { pointerType: 'touch' });
  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['one', 'two', 'three', 'four']);

  harness.dispatch('pointerdown', harness.rows[1], { pointerType: 'touch' });
  harness.dispatch('pointercancel', harness.rows[1], { pointerType: 'touch' });
  harness.runTimers(550);
  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['one', 'two', 'three', 'four']);

  controller.destroy();
  assert.deepEqual(changes.at(-1), []);
  assert.equal(harness.listeners.size, 0);
  assert.equal(harness.documentListeners.size, 0);
  assert.equal(harness.scrollListeners.size, 0);
  for (const row of harness.rows) {
    assert.equal(row.classList.contains('album-track-table__row--selected'), false);
    assert.equal(row.attributes['aria-selected'], undefined);
  }
});

test('AlbumTrackTable splits a main disc and bonus disc into separate tables and heads both', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [
      { discNumber: 1, discLabel: 'CD 1', isBonus: false, tracks: [{ path: 'one', title: 'One', trackNumber: 1, duration: '3:01', isSearchMatch: true }] },
      { discNumber: 2, discLabel: 'Bonus Disc', isBonus: true, tracks: [{ path: 'two', title: 'Two', trackNumber: 1, duration: '2:02' }] },
    ],
    multiDisc: true,
  });
  assert.equal((html.match(/class="compact-data-table"/g) || []).length, 2);
  assert.equal((html.match(/class="compact-data-table-header"/g) || []).length, 1);
  assert.match(html, /<section class="album-track-table__disc"><h4 class="album-track-table__disc-heading">CD 1<\/h4>[\s\S]*One[\s\S]*<\/section><section class="album-track-table__disc">[\s\S]*album-track-table__disc-heading[^>]*>Bonus Disc<\/h4>[\s\S]*Two[\s\S]*<\/section>/);
  assert.match(html, /data-cdt-headers="visible"[\s\S]*data-cdt-headers="absent"/);
  assert.match(html, /album-track-table__row--search-match/);
});

test('AlbumTrackTable shows a matched title whole and escaped, without marks', () => {
  const html = loadTrackTable().buildAlbumTrackTableHtml({
    groups: [{ tracks: [
      { path: 'one', title: 'Alas de Sal', trackNumber: 1, isSearchMatch: true, titleHighlightRanges: [[8, 11]] },
      { path: 'two', title: '<Spark>', trackNumber: 2 },
    ] }],
  });
  assert.match(html, /album-track-table__title" data-hover-label="[^"]*">Alas de Sal/);
  assert.match(html, /album-track-table__title" data-hover-label="[^"]*">&lt;Spark&gt;/);
});

test('AlbumTrackTable closes the main discs with their total and ends bonus discs with bonus and album totals', () => {
  const html = loadTrackTable().buildAlbumTrackTableHtml({
    groups: [
      { discNumber: 1, discLabel: 'CD 1', isBonus: false, tracks: [{ path: 'main-1', title: 'Main 1' }] },
      { discNumber: 2, discLabel: 'CD 2', isBonus: false, tracks: [{ path: 'main-2', title: 'Main 2' }] },
      { discNumber: 3, discLabel: 'Bonus Disc', isBonus: true, tracks: [{ path: 'bonus', title: 'Bonus' }] },
    ],
    totalLength: '25m 30s', mainLength: '3:00', bonusLength: '22:30',
  });
  const main = html.indexOf('Total Main Album Length');
  const bonusHeading = html.indexOf('>Bonus Disc</h4>');
  const bonus = html.indexOf('Bonus Disc Length');
  const total = html.indexOf('>Total Length:');
  assert.ok(html.indexOf('Main 2') < main && main < bonusHeading, 'the main total follows the last main disc (Testimony: after disc 2)');
  assert.ok(bonusHeading < bonus && bonus < total, 'the bonus length precedes the album Total Length');
  assert.ok(html.includes('class="album-track-table__main-total">Total Main Album Length: 3:00</div>'));
  assert.ok(html.includes('class="album-track-table__bonus-total">Bonus Disc Length: 22:30</div>'));
  assert.ok(html.includes('class="album-track-table__aggregate-total">Total Length: 25m 30s</div>'));
  assert.equal((html.match(/class="album-track-table__total"/g) || []).length, 2);
  assert.match(html, /<section class="album-track-table__disc">[\s\S]*Main 2[\s\S]*<\/section><section class="album-track-table__disc"><div class="album-track-table__total">[\s\S]*album-track-table__main-total[\s\S]*<\/section><section class="album-track-table__disc"><h4/);
  assert.equal((html.match(/class="compact-data-table-header"/g) || []).length, 1);
});

test('AlbumTrackTable names the bonus length after a numbered bonus CD', () => {
  const html = loadTrackTable().buildAlbumTrackTableHtml({
    groups: [
      { discNumber: 1, isBonus: false, tracks: [{ path: 'main', title: 'Main' }] },
      { discNumber: 3, discLabel: 'CD 3', isBonus: true, tracks: [{ path: 'bonus', title: 'Bonus' }] },
    ],
    totalLength: '50m', mainLength: '40:00', bonusLength: '10:00',
  });
  assert.match(html, /album-track-table__bonus-total">CD 3 Length: 10:00</);
});

test('AlbumTrackTable labels every main disc outside its separately framed table', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [
      { discNumber: 1, discLabel: 'CD 1', isBonus: false, tracks: [{ path: 'one', title: 'One' }] },
      { discNumber: 2, discLabel: 'CD 2', isBonus: false, tracks: [{ path: 'two', title: 'Two' }] },
    ],
    multiDisc: true,
    totalLength: '42:00',
  });

  assert.match(html, /album-track-table__frame/);
  assert.equal((html.match(/class="compact-data-table"/g) || []).length, 2);
  assert.equal((html.match(/class="compact-data-table-header"/g) || []).length, 1);
  assert.match(html, /<section class="album-track-table__disc">\s*<h4[^>]*>CD 1<\/h4>\s*<div class="compact-data-table"/);
  assert.match(html, /<section class="album-track-table__disc">\s*<h4[^>]*>CD 2<\/h4>\s*<div class="compact-data-table"/);
  assert.match(html, /CD 1[\s\S]*One[\s\S]*CD 2[\s\S]*Two[\s\S]*album-track-table__total/);
});

test('playing spectra share the exact row outline path at opposite offsets and footer has no left edge', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'),
    'utf8',
  );
  assert.match(css, /conic-gradient\(/);
  assert.match(css, /0\.5turn/);
  assert.match(css, /mask:[^;]*linear-gradient/s);
  assert.match(css, /animation:\s*album-track-perimeter-spectrum var\(--album-track-playing-period\) linear infinite/);
  // The spectrum turns by transform (compositor), never by an animated custom property (main thread).
  assert.match(css, /@keyframes album-track-perimeter-spectrum \{ from \{ rotate: 0turn; \} to \{ rotate: 1turn; \} \}/);
  assert.doesNotMatch(css, /@property --album-track-spectrum/);
  assert.match(css, /\.album-track-table__row--playing\s*\{[^}]*outline:/s);
  assert.match(css, /\.album-track-table__spectrum::before/);
  assert.match(css, /\.album-track-table__spectrum::after/);
  assert.match(css, /--album-track-spectrum-offset:\s*0\.5turn/);
  assert.match(css, /\.album-track-table__total\s*\{[^}]*border-left:\s*0[^}]*border-top:\s*0/s);
  assert.match(css, /linear-gradient\(to left/);
  // Stacked totals: square upper corner, and each bottom line longer than the one above.
  assert.match(css, /__disc:has\(\+ \.album-track-table__total\) > \.album-track-table__total \{ min-width: min\(44%, 320px\); border-radius: 0; \}/);
  assert.match(css, /__disc:has\(\+ \.album-track-table__total\) \+ \.album-track-table__total \{ min-width: min\(64%, 460px\); \}/);
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
});

test('collapsing any loose-track section also collapses the aggregate length', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'),
    'utf8',
  );
  assert.match(
    css,
    /\.album-track-table--collapsed-disc \.album-track-table__total\s*\{[^}]*display:\s*none/s,
  );
  // INT-034: a :has() over [open] restyled all ~5k Loose Tracks rows per toggle.
  assert.doesNotMatch(css, /:has\([^)]*\[open\]/);
});

test('the final table right outline fades into the footer without a corner glow layer', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'),
    'utf8',
  );
  assert.match(
    css,
    /\.album-track-table__frame:has\(\.album-track-table__total\)[^{]*\.album-track-table__disc:is\(:last-of-type, :has\(> \.album-track-table__total\)\) \.compact-data-table\s*\{[^}]*border-bottom-right-radius:\s*0/s,
  );
  assert.match(css, /\.album-track-table__total\s*\{[^}]*margin:\s*-1px 0 0 auto/s);
  assert.match(css, /\.album-track-table__total::before\s*\{[^}]*border-right:\s*1px solid color-mix\(in srgb, var\(--album-track-accent\) 75%, transparent\)/s);
  assert.match(css, /\.album-track-table__total::before\s*\{[^}]*background:\s*linear-gradient\(to left,/s);
  assert.match(css, /\.album-track-table__total\s*\{[^}]*border-right:\s*1px solid transparent/s);
  assert.doesNotMatch(css.match(/\.album-track-table__total\s*\{[^}]*\}/s)[0], /mask-image:/);
  assert.match(
    css,
    /\.album-track-table__frame:has\(\.album-track-table__total\)[^{]*\.album-track-table__disc:is\(:last-of-type, :has\(> \.album-track-table__total\)\) \.compact-data-table::after\s*\{[^}]*position:\s*absolute[^}]*right:\s*-1px[^}]*bottom:\s*-1px[^}]*width:\s*1px[^}]*background:\s*linear-gradient\(to bottom,\s*transparent[\s\S]*var\(--album-track-accent\) 75%/s,
  );
  assert.doesNotMatch(css, /\.album-track-table__total::after/);
});

test('AlbumTrackTable uses theme text tokens, plain durations, and a subtly dissolved spectrum', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'),
    'utf8',
  );
  assert.match(css, /\.album-track-table \.compact-data-table(?:,[^{]+)?\s*\{[^}]*color:\s*var\(--appearance-ink,\s*var\(--text\)\)/s);
  assert.match(css, /\.album-track-table \[role="columnheader"\][^}]*color:\s*var\(--appearance-muted,\s*var\(--muted\)\)/s);
  assert.match(css, /\.album-track-table \.track-duration\s*\{[^}]*margin-left:\s*0[^}]*color:\s*var\(--appearance-ink,\s*var\(--text\)\)/s);
  assert.match(css, /\.album-track-table__spectrum::after\s*\{[^}]*opacity:\s*\.84/s);
});

test('a paused current track keeps a dim, still highlight and its play button', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'),
    'utf8',
  );
  const paused = css.match(/\.album-track-table__row--current:not\(\.album-track-table__row--playing\)\s*\{([^}]*)\}/s);
  assert.ok(paused, 'the paused current row has its own highlight');
  assert.match(paused[1], /outline:\s*1px solid color-mix\(in srgb, var\(--album-track-accent\) 50%/);
  assert.match(paused[1], /background:\s*color-mix\(in srgb, var\(--album-track-accent\) 8%/);
  assert.doesNotMatch(paused[1], /animation|box-shadow/, 'only the playing row glows and moves');
  assert.match(css, /:is\(.*\.album-track-table__row--current\) \.album-track-table__play \{ opacity: 1; \}/);
});

test('play activation is transient and live playback refresh can own the component state classes', () => {
  const context = loadTrackTable();
  assert.equal(typeof context.triggerAlbumTrackPlayActivation, 'function');
  const classes = new Set(['album-track-table__row']);
  const row = {
    dataset: {},
    classList: { toggle: (name, active) => (active ? classes.add(name) : classes.delete(name)) },
    getAttribute: () => 'song.flac',
    querySelector: () => null,
  };
  const page = { querySelectorAll: selector => (selector.includes('[data-track-row-path="song.flac"]') ? [row] : []) };
  context.syncAlbumTrackTablePlayback(page, { trackPath: 'song.flac', playing: true, currentTime: '0:01 / 3:00' });
  assert.deepEqual([...classes].sort(), [
    'album-track-table__row', 'album-track-table__row--animated', 'album-track-table__row--current',
    'album-track-table__row--playing', 'is-current', 'is-playing',
  ]);
  context.syncAlbumTrackTablePlayback(page, { trackPath: 'song.flac', playing: true, currentTime: '0:02 / 3:00', animated: false });
  assert.equal(classes.has('album-track-table__row--animated'), false);
});

test('per-track Play hover uses the main player Play color without affecting disabled controls', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'),
    'utf8',
  );

  assert.match(
    css,
    /--album-track-play-hover:\s*var\(--appearance-play,\s*var\(--appearance-player-accent,\s*var\(--album-track-accent\)\)\)/,
  );
  assert.match(
    css,
    /\.album-track-table__play:hover:not\(:disabled\)\s*\{[^}]*outline:\s*2px solid var\(--album-track-play-hover\)[^}]*outline-offset:\s*2px/s,
  );
});

test('track number shares one cell with its original animated play control', () => {
  const row = loadTrackTable().buildAlbumTrackTableRow({path:'song',trackNumber:7});
  assert.equal(row.cells.play, undefined);
  assert.match(row.cells.number.content, /album-track-table__number">7</);
  assert.match(row.cells.number.content, /play-track-button/);
});

test('row double-click clears its word highlight and starts playback without toggling playing tracks', () => {
  const context = loadTrackTable();
  let plays = 0;
  let cleared = 0;
  const textNode = {};
  const selection = {anchorNode:textNode, focusNode:textNode, removeAllRanges(){cleared++;}};
  const row = {
    dataset:{trackPlaying:''},
    ownerDocument:{getSelection:()=>selection},
    contains:node=>node===textNode,
    querySelector:()=>({click(){plays++;}}),
  };
  const event = {target:{closest:()=>null}, currentTarget:row, preventDefault(){}};
  context.handleAlbumTrackRowDoubleClick(event);
  assert.equal(plays,1);
  assert.equal(cleared,1);
  row.dataset.trackPlaying='true';
  context.handleAlbumTrackRowDoubleClick(event);
  assert.equal(plays,1);
  assert.equal(cleared,2);
  selection.anchorNode={};
  context.handleAlbumTrackRowDoubleClick(event);
  assert.equal(cleared,2);
  row.dataset.trackPlaying='';
  event.target.closest=()=>({});
  context.handleAlbumTrackRowDoubleClick(event);
  assert.equal(plays,1);
  assert.equal(cleared,2);
});

test('AlbumTrackTable column priority keeps #, Track and Length on narrow tables and yields File path first', () => {
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'), 'utf8');
  assert.match(css, /\.album-track-table\s*\{\s*container-type:\s*inline-size/);
  const narrow = css.slice(css.indexOf('@container (max-width: 520px)'));
  assert.match(narrow, /\[data-cdt-column="path"\]\s*\{\s*display:\s*none/);
  assert.match(narrow, /--album-track-table-columns:\s*36px minmax\(0, 1fr\) minmax\(54px, auto\)/);
  assert.match(narrow, /\[data-track-problem-column\][^{]*\{\s*--album-track-table-columns:\s*36px minmax\(0, 1fr\) 20px minmax\(54px, auto\)/);
});

test('AlbumTrackTable gives each disc its own length and one Total Length when a later disc is named (Kultivator)', () => {
  const html = loadTrackTable().buildAlbumTrackTableHtml({
    groups: [
      { discNumber: 1, discLabel: 'CD 1', isBonus: false, lengthDisplay: '48:10', tracks: [{ path: 'd1', title: 'Höga Hästar' }] },
      { discNumber: 2, discLabel: 'CD 2 • Waiting Paths', discSubtitle: 'Waiting Paths', isBonus: false, lengthDisplay: '17:05', tracks: [{ path: 'd2', title: 'Waiting Paths' }] },
    ],
    perDiscLengths: true, totalLength: '1h 5m', mainLength: '1:05:15',
  });
  const first = html.indexOf('CD 1 Length: 48:10');
  const secondHeading = html.indexOf('>CD 2 • Waiting Paths</h4>');
  const second = html.indexOf('CD 2 • Waiting Paths Length: 17:05');
  const total = html.indexOf('>Total Length: 1h 5m');
  assert.ok(html.indexOf('Höga Hästar') < first && first < secondHeading, 'disc 1 closes with its own length');
  assert.ok(secondHeading < second && second < total, 'disc 2 closes with its own length before the album total');
  assert.doesNotMatch(html, /Total Main Album Length/);
  assert.equal((html.match(/class="album-track-table__total"/g) || []).length, 3);
});

test('Loose Tracks credit motion reads every row before writing and pans only visible rows', () => {
  const log = [];
  const rows = Array.from({ length: 4 }, (_, index) => {
    const classes = new Set();
    const properties = new Map();
    const text = { get scrollWidth() { log.push(`read-text-${index}`); return 300; } };
    return {
      index,
      properties,
      firstElementChild: text,
      style: {
        setProperty(name, value) { log.push(`write-${index}`); properties.set(name, value); },
        removeProperty(name) { log.push(`write-${index}`); properties.delete(name); },
      },
      get clientWidth() { log.push(`read-row-${index}`); return 100; },
      classList: {
        toggle(name, force) { log.push(`write-${index}`); if (force) classes.add(name); else classes.delete(name); },
        remove(name) { classes.delete(name); },
        contains: (name) => classes.has(name),
      },
    };
  });
  let frameCallback = null;
  let intersect = null;
  const context = {
    window: { matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }) },
    document: {},
    requestAnimationFrame: (callback) => { frameCallback = callback; return 1; },
    cancelAnimationFrame() {},
    ResizeObserver: class { observe() {} disconnect() {} },
    IntersectionObserver: class {
      constructor(callback) { intersect = callback; }
      observe() {}
      disconnect() {}
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'running-line.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'album-track-table.js'), 'utf8'), context);
  context.syncAlbumTrackCreditMotion({ querySelectorAll: () => rows });
  intersect([{ target: rows[0], isIntersecting: true }, { target: rows[2], isIntersecting: true }]);
  log.length = 0;
  frameCallback();

  const firstWrite = log.findIndex((entry) => entry.startsWith('write-'));
  const lastRead = log.map((entry) => entry.startsWith('read-')).lastIndexOf(true);
  assert.ok(firstWrite > lastRead, `layout reads interleaved with class writes: ${log.join(', ')}`);
  assert.deepEqual(rows.map((row) => row.classList.contains('is-credit-overflowing')), [true, false, true, false]);
  assert.ok(!log.includes('read-row-1') && !log.includes('read-row-3'), 'off-screen rows must not be measured');
  // The pan's keyframes and duration read these: without them the credit never moves.
  // 200 px of overflow at 12 px/s moving over 70% of the pass.
  assert.deepEqual(rows.map((row) => Object.fromEntries(row.properties)), [
    { '--running-line-distance': '200px', '--running-line-duration': '23810ms' },
    {},
    { '--running-line-distance': '200px', '--running-line-duration': '23810ms' },
    {},
  ]);
});

function loadTrackTableWithRating() {
  const context = loadTrackTable();
  vm.runInContext(
    fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'gallery-main-components.js'), 'utf8'),
    context,
  );
  return context;
}

function discHeaders(html) {
  return [...html.matchAll(/<div class="album-track-table__disc-header">([\s\S]*?)<\/div><\/div><\/div>/g)].map((match) => match[1]);
}

test('AlbumTrackTable shows a later disc rating on its heading only when both are rated and they differ', () => {
  const context = loadTrackTableWithRating();
  const track = (name) => ({ path: `C:/Music/${name}.flac`, title: name, trackNumber: 1, duration: '3:00' });
  const render = (discRating, albumRating, { firstDiscRating = null, secondLabel = 'CD 2', isBonus = false } = {}) => (
    context.buildAlbumTrackTableHtml({
      albumRating,
      groups: [
        { discNumber: 1, discLabel: 'CD 1', tracks: [track('main')], discRating: firstDiscRating },
        { discNumber: 2, discLabel: secondLabel, isBonus, tracks: [track('second')], discRating },
      ],
      multiDisc: true,
    })
  );

  // The Pineapple Thief "All the Wars": album 5, disc 2 tagged "2/2" and rated 8.
  const rated = discHeaders(render(8, 5));
  assert.equal(rated.length, 1);
  assert.match(rated[0], /^<h4 class="album-track-table__disc-heading">CD 2<\/h4><div class="rating-row/);
  assert.match(rated[0], /class="rating-row album-track-table__disc-rating" data-rating-value="8"/);
  assert.match(rated[0], /aria-label="Disc rating 8\/10"/);
  assert.equal((rated[0].match(/class="star filled"/g) || []).length, 8);
  assert.match(rated[0], /<div class="rating-text">8\/10$/);
  assert.equal(discHeaders(render(9, 5, { secondLabel: 'Bonus CD', isBonus: true })).length, 1);

  for (const [discRating, albumRating, options] of [
    [5, 5, {}],
    [null, 5, {}],
    [0, 5, {}],
    [11, 5, {}],
    [8, null, {}],
    [8, 0, {}],
    [null, 5, { firstDiscRating: 8 }],
  ]) {
    const html = render(discRating, albumRating, options);
    assert.doesNotMatch(html, /album-track-table__disc-rating/, `no disc rating for ${discRating}/${albumRating}/${JSON.stringify(options)}`);
  }
});

// Tracklist sub-sections (MusicBrainz Delivery 2, S8; visuals approved in
// mrb-album-details-features v001 section A).
const VELMORA_MAIN = [
  ['At the Quiet Shoals', 238], ["Night's Lantern", 401], ['Unmoored', 323], ['Where Pale Lanterns Sleep', 350],
  ["Reckoning – Harbour of the Night's Ember", 308], ['Thorns of Amber Dusk', 375], ['Tidewalker', 360],
  ['No Lamps Burn in Breathless Fog', 279],
];
const VELMORA_SECTION = [
  ['Where Pale Lanterns Sleep (demo version)', 301], ['Elsabet Morrow', 263], ['Anti Tide', 233],
  ['Feathers Drift', 200], ['Son of the Morning Tide', 269],
];

function velmoraTracks() {
  return [...VELMORA_MAIN, ...VELMORA_SECTION].map(([title, seconds], index) => ({
    path: `velmora-${index + 1}`,
    title,
    trackNumber: index + 1,
    durationSeconds: seconds,
    duration: `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`,
    section: index >= 8 ? 'Where Pale Lanterns Sleep' : '',
  }));
}

// A sub-section inside a disc is a shaded heading row in the one continuous
// table, like a named section, never a break that looks like another CD, and it has no length line.
test('a sub-section is a shaded heading row inside the one continuous table, with no length line of its own', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{ discNumber: 1, discLabel: 'CD 1', isBonus: false, tracks: velmoraTracks() }],
    multiDisc: false,
    mainLength: '1h 5m',
    totalLength: '1h 5m',
  });

  assert.equal(html.match(/class="compact-data-table"/g).length, 1, 'one table: the sub-section never breaks it');
  assert.doesNotMatch(html, /<h4 class="album-track-table__disc-heading">/);
  assert.doesNotMatch(html, /section-total|Where Pale Lanterns Sleep Length/);
  assert.equal(html.match(/album-track-table__section-row"/g).length, 1, 'one heading where the section starts');
  assert.match(html, new RegExp([
    'No Lamps Burn in Breathless Fog',
    'album-track-table__section-row"[^>]*aria-label="Where Pale Lanterns Sleep"',
    'Where Pale Lanterns Sleep<span class="album-track-table__title-note"> \\(demo version\\)</span>',
    'Son of the Morning Tide',
  ].join('[\\s\\S]*')));
  const numbers = [...html.matchAll(/album-track-table__number">(\d+)</g)].map((match) => Number(match[1]));
  assert.deepEqual(numbers, Array.from({ length: 13 }, (_, index) => index + 1));
  assert.equal(html.match(/album-track-table__total"/g).length, 1, 'the album totals alone close the table');
});

test('a sub-section split across render batches keeps one heading at its first row', () => {
  const context = loadTrackTable();
  const { bodies, container, runFrames } = createProgressiveHarness(context);
  const tracks = Array.from({ length: 12 }, (_, i) => ({
    path: `/m/${i}.flac`, title: `T${i + 1}`, section: i >= 4 && i < 9 ? 'Kestova Suite' : (i >= 9 ? 'Cendrel Suite' : ''),
  }));
  context.renderAlbumTrackTableProgressively(container, { groups: [{ tracks }], idPrefix: 'parts' }, { initialRows: 6, batchRows: 3 });
  runFrames();
  const html = container.innerHTML + bodies.get('#parts-tracks-1 .compact-data-table-body').appended.join('');
  const headings = [...html.matchAll(/section-row"[^>]*aria-label="([^"]+)"/g)].map((match) => match[1]);
  assert.deepEqual(headings, ['Kestova Suite', 'Cendrel Suite']);
  assert.ok(html.indexOf('aria-label="Cendrel Suite"') < html.indexOf('>T10<'));
});

test('a real CD 2 stays "CD 2 • Name" and tracks without a section add no length lines', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [
      { discNumber: 1, discLabel: 'CD 1', tracks: [{ path: 'one', title: 'One', durationSeconds: 60 }] },
      { discNumber: 2, discLabel: 'CD 2 • Alien Live', tracks: [{ path: 'two', title: 'Two', durationSeconds: 60 }] },
    ],
    multiDisc: true,
    totalLength: '2:00',
  });
  assert.match(html, /<h4 class="album-track-table__disc-heading">CD 2 • Alien Live<\/h4>/);
  assert.doesNotMatch(html, /section-total|main-total/);
  assert.equal(html.match(/album-track-table__total"/g).length, 1);
});

test('a disc length line closes its rows like the album total does, and no sub-section rule remains', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'),
    'utf8',
  );
  assert.match(css, /\.album-track-table__disc \.compact-data-table:has\(\+ \.album-track-table__total\),\s*\.album-track-table__frame:has/);
  assert.doesNotMatch(css, /\.album-track-table__total \+ \.album-track-table__disc-heading/);
});

function createProgressiveHarness(context) {
  const frames = [];
  context.scheduleBrowserAnimationFrame = (callback) => frames.push(callback);
  const bodies = new Map();
  const container = {
    innerHTML: '',
    querySelector(selector) {
      if (!bodies.has(selector)) bodies.set(selector, { appended: [], insertAdjacentHTML(_where, html) { this.appended.push(html); } });
      return bodies.get(selector);
    },
  };
  const runFrames = () => { while (frames.length) frames.shift()(); };
  return { frames, bodies, container, runFrames };
}

const rowCount = html => (String(html).match(/data-cdt-row-key=/g) || []).length;

test('large track tables paint a first screen of rows, then append the rest in per-frame batches', () => {
  // Owner CHAT-39: 815 Loose Tracks rendered at once froze the page for 5.4-5.8 s on a phone-speed CPU.
  const context = loadTrackTable();
  const { frames, bodies, container, runFrames } = createProgressiveHarness(context);
  const track = (n) => ({ path: `/music/${n}.flac`, title: `Song ${n}`, duration: '3:00' });
  const groups = [
    { discLabel: 'Interviews', tracks: Array.from({ length: 50 }, (_, i) => track(i + 1)) },
    { discLabel: 'Other', tracks: Array.from({ length: 100 }, (_, i) => track(i + 51)) },
  ];
  const batches = [];

  context.renderAlbumTrackTableProgressively(container, { groups, idPrefix: 'loose-track-table', forceGroupLabels: true }, {
    initialRows: 60, batchRows: 40, onBatch: ({ complete }) => batches.push([rowCount(bodies.get('#loose-track-table-tracks-2 .compact-data-table-body').appended.join('')), complete]),
  });

  assert.equal(rowCount(container.innerHTML), 60, 'the first paint holds only the first screen of rows');
  assert.match(container.innerHTML, /Song 60</);
  assert.doesNotMatch(container.innerHTML, /Song 61</);
  assert.equal(frames.length, 1, 'the remainder waits for the next frame');
  runFrames();
  const appended = bodies.get('#loose-track-table-tracks-2 .compact-data-table-body').appended;
  assert.deepEqual(appended.map(rowCount), [40, 40, 10]);
  assert.deepEqual(batches, [[40, false], [80, false], [90, true]], 'only the last batch reports completion');
  assert.match(appended[0], /album-track-table__number">11</, 'appended rows keep their position in the group');
  assert.match(appended[2], /Song 150</);
  assert.equal(bodies.has('#loose-track-table-tracks-1 .compact-data-table-body'), false, 'complete groups are not touched');
});

test('a newer render into the same container cancels the pending batches of the previous one', () => {
  const context = loadTrackTable();
  const { bodies, container, runFrames } = createProgressiveHarness(context);
  const tracks = Array.from({ length: 30 }, (_, i) => ({ path: `/m/${i}.flac`, title: `T${i}` }));
  context.renderAlbumTrackTableProgressively(container, { groups: [{ tracks }], idPrefix: 'first' }, { initialRows: 10, batchRows: 10 });
  context.renderAlbumTrackTableProgressively(container, { groups: [{ tracks: tracks.slice(0, 5) }], idPrefix: 'second' }, { initialRows: 10 });
  runFrames();
  assert.equal(bodies.has('#first-tracks-1 .compact-data-table-body'), false);
  assert.equal(rowCount(container.innerHTML), 5);
});

test('small track tables render completely in one pass', () => {
  const context = loadTrackTable();
  const { frames, container } = createProgressiveHarness(context);
  const tracks = Array.from({ length: 12 }, (_, i) => ({ path: `/m/${i}.flac`, title: `T${i}` }));
  context.renderAlbumTrackTableProgressively(container, { groups: [{ tracks }] }, { initialRows: 60 });
  assert.equal(rowCount(container.innerHTML), 12);
  assert.equal(frames.length, 0);
});

test('the shared track table owns the Album Details type scale on every surface', () => {
  // Owner FIX-TABLE-01: a Custom Collection table rendered at 16px because only Album Details' list set 0.8rem.
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'),
    'utf8',
  );
  const rule = css.match(/^\.album-track-table\s*\{([^}]*)\}/m)?.[1] || '';
  assert.match(rule, /font-size:\s*0\.8rem/);
  assert.match(rule, /line-height:\s*1\.3/);
});

test('no track table marks part of its text for a search (owner 2026-11-22)', () => {
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'), 'utf8');
  const table = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'album-track-table.js'), 'utf8');
  assert.doesNotMatch(css, /search-match-highlight/);
  assert.doesNotMatch(table, /titleHighlightRanges|buildHighlightedTextHtml/);
});

test('cover badges, their captions and the searching tree read as the owner asked (owner 2026-11-22)', () => {
  const read = (...parts) => fs.readFileSync(path.join(repoRoot, 'music_app', 'static', ...parts), 'utf8').replace(/\r\n/g, '\n');
  const badge = read('css', 'runtime', 'cover-lookup-modal.css')
    .match(/^\.cover-source-badge__mark,\n\.cover-source-badge__mark :is\(svg, img\) \{([^}]*)\}/m);
  assert.match(badge[1], /width: 18px;\s*height: 18px/);
  assert.match(read('css', 'app-chrome.css'), /is-search-loading \.library-navigation-body::after \{\s*content: 'Searching…'/);
  // Centred over the tree's column: its start follows the mode rail, 0 while the rail is hidden (owner 2026-12-07).
  assert.match(read('css', 'app-chrome.css'), /is-search-loading \.library-navigation-body::after \{\s*content: 'Searching…'; position: absolute; inset: 0 0 0 var\(--library-tree-column-start\);/);
  assert.match(read('css', 'app-chrome.css'), /is-library-mode-rail-hidden \.library-navigation-body \{[^}]*grid-template-columns: 0 minmax\(0, 1fr\); gap: 0; --library-tree-column-start: 0px;/);
  const appearance = read('js', 'appearance-backgrounds.js');
  assert.match(appearance, /'Loaded from Deezer'/);
  assert.match(appearance, /'Local cover downloaded from Deezer'/);
  const icon = read('js', 'runtime', 'cover-lookup-modal-and-drawer.js').match(/icon: '\/static\/images\/icons\/(deezer-[^']+)'/)[1];
  assert.equal(icon, 'deezer-icon-color-144.png');
  assert.ok(fs.existsSync(path.join(repoRoot, 'music_app', 'static', 'images', 'icons', icon)));
});

test('TrackSelectionController selects a mouse-held row without movement (owner 2026-11-21)', () => {
  const context = loadTrackTable();
  const harness = createSelectionHarness(context);
  const controller = new context.TrackSelectionController(harness.root, {});

  harness.dispatch('pointerdown', harness.rows[1]);
  harness.runTimers(549);
  assert.deepEqual(Array.from(controller.getSelectedPaths()), [], 'a short press is still a click');
  harness.dispatch('pointerup', harness.rows[1]);
  assert.deepEqual(Array.from(controller.getSelectedPaths()), []);

  harness.dispatch('pointerdown', harness.rows[1]);
  harness.runTimers(550);
  harness.dispatch('pointerup', harness.rows[1]);
  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['two'], 'holding still selects the row');

  harness.dispatch('pointerdown', harness.rows[3], { shiftKey: true });
  harness.runTimers(550);
  harness.dispatch('pointerup', harness.rows[3], { shiftKey: true });
  assert.deepEqual(Array.from(controller.getSelectedPaths()), ['two', 'three', 'four'], 'shift still selects a range');
});

test('every track table marks a matching row, never its letters (owner 2026-11-22)', () => {
  const read = name => fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', name), 'utf8');
  const albumDetails = read('tag-editor-and-optimistic-updates.js');
  const highlightPass = albumDetails.slice(albumDetails.indexOf('function refreshAlbumTrackSearchHighlights'),
    albumDetails.indexOf('function buildTrackListHtml'));
  assert.match(highlightPass, /row\.classList\.add\('album-track-table__row--search-match'\)/);
  assert.doesNotMatch(highlightPass, /buildHighlightedTextHtml/);
  const trackList = albumDetails.slice(albumDetails.indexOf('function buildTrackListHtml'));
  assert.match(trackList, /isSearchMatch: discMatchesSearch \|\| rowMatchesSearch\(displayTitle, secondaryArtist\)/);
  assert.match(highlightPass, /track\?\.secondary_artist/, 'the server is asked about the shown artist too');
  // A row is looked up by the text it shows: a correction shown in place of a tag is asked about as well.
  assert.match(highlightPass, /track\?\.display_title/, 'the server is asked about a corrected title');
  assert.match(highlightPass, /track\?\.display_artist/, 'the server is asked about a corrected artist');
  assert.match(trackList, /!trackRow && taggedSecondary && track\.display_artist/,
    "the server's row holds a corrected artist's line; only a track without that row shows the artist itself");
  assert.match(highlightPass, /album-track-table__secondary/, 'a row on screen is tinted by its shown artist too');
  assert.doesNotMatch(trackList.slice(0, trackList.indexOf('isSearchMatch')), /titleHighlightRanges/);
  assert.match(read('modal-and-overlay-helpers.js'), /isSearchMatch/, 'Loose Tracks and collections tint the row too');
});

test('AlbumTrackTable shows _ when a track has no number, never its row position (owner, 11-17 and 11-24)', () => {
  const context = loadTrackTable();
  const numbered = context.buildAlbumTrackTableRow({ path: 'a.mp3', title: 'A', trackNumber: 7 }, 0);
  for (const absent of ['', '  ', null, undefined]) {
    const unnumbered = context.buildAlbumTrackTableRow({ path: 'b.mp3', title: 'B', trackNumber: absent }, 6);
    assert.match(unnumbered.cells.number.content, /album-track-table__number">_</);
  }
  const rawUnnumbered = context.buildAlbumTrackTableRow({ path: 'c.mp3', title: 'C', track_number: '' }, 6);
  assert.match(rawUnnumbered.cells.number.content, /album-track-table__number">_</);
  assert.match(numbered.cells.number.content, /album-track-table__number">7</);
});

test('bounded interaction: re-rendering a track table keeps two credit observers and one motion listener at any row count', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const rerenders = async (rowCount) => {
    const counter = createInteractionCounter();
    const observerClass = () => class {
      constructor() { counter.count('observers'); }
      observe() {}
      disconnect() { counter.count('observers', -1); }
    };
    const context = {
      window: {
        matchMedia: () => ({
          matches: false,
          addEventListener() { counter.count('listeners'); },
          removeEventListener() { counter.count('listeners', -1); },
        }),
      },
      document: {},
      requestAnimationFrame: () => 1,
      cancelAnimationFrame() {},
      ResizeObserver: observerClass(),
      IntersectionObserver: observerClass(),
    };
    vm.createContext(context);
    for (const filename of ['running-line.js', 'player-track-source.js', 'album-track-table.js']) {
      vm.runInContext(fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', filename), 'utf8'), context);
    }
    const rows = Array.from({ length: rowCount }, () => ({
      firstElementChild: { scrollWidth: 300 },
      clientWidth: 100,
      classList: { toggle() {}, remove() {} },
      style: { removeProperty() {} },
    }));
    const root = { querySelectorAll: () => rows };
    return counter.measure(() => {
      // Every re-render of the same table first disposes the observers and listener of the last one.
      for (let render = 0; render < 3; render += 1) context.syncAlbumTrackCreditMotion(root);
    });
  };
  await measureScalePair({
    id: 'js:runtime/album-track-table.js#syncAlbumTrackCreditMotion',
    small: 20,
    large: 2000,
    run: rerenders,
    budgets: { observers: 2, listeners: 1 },
    growth: { metric: 'observers', largeMinusSmallMax: 0 },
  });
});

// Loose Tracks can hold thousands of rows; a drag or a stale-drag recovery works only on the rows it crosses.
test('bounded interaction: a ten-row drag selection and its buttonless recovery touch only the crossed rows at any row count', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const drag = async (rowCount) => {
    const context = loadTrackTable();
    const counter = createInteractionCounter();
    const listeners = new Map();
    context.scheduleBrowserTimeout = () => { counter.count('timers'); return 1; };
    context.clearBrowserTimeout = () => {};
    context.document = { addEventListener() {}, removeEventListener() {} };
    const rows = Array.from({ length: rowCount }, (_, index) => ({
      dataset: { trackRowPath: `/loose/${index}.flac` },
      classList: { add: () => counter.count('domMutations'), remove: () => counter.count('domMutations') },
      setAttribute: () => counter.count('domMutations'),
      removeAttribute: () => counter.count('domMutations'),
      closest(selector) { return selector === '[data-track-row-path]' ? this : null; },
    }));
    const scrollTarget = {
      scrollTop: 0,
      scrollLeft: 0,
      addEventListener(type, handler) { listeners.set(`scroll-target:${type}`, handler); },
      removeEventListener() {},
    };
    const root = {
      addEventListener(type, handler) { listeners.set(type, handler); },
      removeEventListener() {},
      querySelectorAll: () => { counter.count('domQueries'); return rows; },
      closest: () => scrollTarget,
    };
    const controller = new context.TrackSelectionController(root, {
      onChange: (paths) => { counter.count('outputEmissions'); counter.count('itemsVisited', paths.length); },
      onCountChange: () => counter.count('outputEmissions'),
    });
    controller.pathList = countedCollection(controller.pathList, counter);
    // Near the end of the table, so every crossed row exists at the small cardinality too.
    const start = rowCount - 15;
    const event = (row, overrides = {}) => ({
      target: rows[row], pointerId: 1, pointerType: 'mouse', button: 0, buttons: 1, clientX: 0, clientY: row,
      preventDefault() {}, stopImmediatePropagation() {}, ...overrides,
    });
    const counts = await counter.measure(() => {
      listeners.get('pointerdown')(event(start));
      for (let row = start + 1; row <= start + 10; row += 1) {
        listeners.get('pointermove')(event(row));
        scrollTarget.scrollTop += 1;
        listeners.get('scroll-target:scroll')();
      }
      // The pointer was released outside the window: the next move reports no pressed button.
      listeners.get('pointermove')(event(start + 11, { buttons: 0 }));
    });
    assert.equal(controller.gesture, null, 'the buttonless move ends the drag');
    assert.equal(controller.getSelectedPaths().length, 11, 'the drag selected its start row and the ten rows it crossed');
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/album-track-table.js#TrackSelectionController.constructor',
    small: 20,
    large: 5000,
    run: drag,
    budgets: { itemsVisited: 22, domMutations: 22, domQueries: 0, outputEmissions: 11, timers: 1 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

test('bounded interaction: each progressive track-table frame appends one batch of rows at any table size', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const firstAppendedFrame = async (trackCount) => {
    const context = loadTrackTable();
    const counter = createInteractionCounter();
    const frames = [];
    context.scheduleBrowserAnimationFrame = (callback) => { counter.count('animationFrames'); frames.push(callback); return frames.length; };
    const body = {
      insertAdjacentHTML(_where, html) { counter.count('domMutations'); counter.count('markupBytes', html.length); },
    };
    const container = {
      innerHTML: '',
      querySelector: () => { counter.count('domQueries'); return body; },
    };
    const tracks = countedCollection(
      Array.from({ length: trackCount }, (_, index) => ({ path: `/loose/${index}.flac`, title: `Song ${index}`, duration: '3:00' })),
      counter,
    );
    context.renderAlbumTrackTableProgressively(container, { groups: [{ tracks }], idPrefix: 'loose-track-table' }, {
      onBatch: () => counter.count('outputEmissions'),
    });
    assert.equal(frames.length, 1, 'the rows after the first screen wait for the next frame');
    const counts = await counter.measure(() => frames.shift()());
    assert.equal(frames.length, 1, 'the frame schedules the next batch');
    return counts;
  };
  const { small, large } = await measureScalePair({
    id: 'js:runtime/album-track-table.js#appendBatch',
    small: 100,
    large: 5000,
    run: firstAppendedFrame,
    budgets: { itemsVisited: 48, domQueries: 1, domMutations: 1, markupBytes: 64000, animationFrames: 1, outputEmissions: 1 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

// A track's guest shows as "feat. X" under its title, and each
// credited name with a gallery in the library is a plain-text link to it; a name not in the library is text with a
// tooltip. The joins stay text.
test('AlbumTrackTable links each credited name under the title to its gallery, the rest stays text', () => {
  const context = loadTrackTableWithRating();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{ discNumber: 1, tracks: [{
      path: 'C:/Music/One.flac', title: 'Signal', trackNumber: 1, duration: '3:00',
      secondaryArtist: 'Remixer One / feat. Ada North, Ben Sol',
      secondaryCredit: [
        { name: 'Remixer One', join: ' / ', artist: null },
        { lead: 'feat. ', name: 'Ada North', join: ', ', artist: 'Ada North' },
        { name: 'Ben Sol', join: '', artist: 'Ben Sol (UK)' },
      ],
    }] }],
  });
  const line = html.match(/<span class="album-track-table__secondary"[^>]*><span>([\s\S]*?)<\/span><\/span><\/span><\/div>/)?.[1] || '';
  const text = line.replace(/<span class="ui-button__content">([^<]*)<\/span>/g, '$1');
  // The featured artists (after "feat.", up to a " / " join) are marked and their links underlined; the joins stay
  // outside the mark.
  assert.match(text, /^<span title="Not in your library">Remixer One<\/span> \/ feat\. <span class="album-track-table__credit-guest"><button[^>]*ui-text-link ui-text-link--underlined[^>]*data-open-artist="Ada North"[^>]*>Ada North<\/button><\/span>, <span class="album-track-table__credit-guest"><button[^>]*ui-text-link ui-text-link--underlined[^>]*data-open-artist="Ben Sol \(UK\)"[^>]*>Ben Sol<\/button><\/span>$/);
  assert.doesNotMatch(text.split(' / ')[0], /credit-guest|--underlined/);
  assert.match(html, /album-track-table__row--secondary/);
  // MusicBrainz's "A feat. B": the join before the guest names it; a later " / " ends the guests.
  const mb = context.buildAlbumTrackCreditHtml('Aster Lane feat. Mira Vale / Remixer One', [
    { name: 'Aster Lane', join: ' feat. ', artist: 'Aster Lane' },
    { name: 'Mira Vale', join: ' / ', artist: null },
    { name: 'Remixer One', join: '', artist: 'Remixer One' },
  ]).replace(/<span class="ui-button__content">([^<]*)<\/span>/g, '$1');
  assert.match(mb, /<button[^>]*class="[^"]*ui-text-link"[^>]*>Aster Lane<\/button> feat\. <span class="album-track-table__credit-guest"><span title="Not in your library">Mira Vale<\/span><\/span> \/ <button[^>]*class="[^"]*ui-text-link"[^>]*>Remixer One<\/button>/);
});

test('AlbumTrackTable shows a credit without parts as the text it was', () => {
  const context = loadTrackTableWithRating();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{ discNumber: 1, tracks: [{ path: 'C:/Music/One.flac', title: 'Signal', trackNumber: 1, duration: '3:00',
      secondaryArtist: 'feat. Ada North' }] }],
  });
  assert.match(html, /<span class="album-track-table__secondary" data-hover-label="feat\. Ada North"><span>feat\. <span class="album-track-table__credit-guest">Ada North<\/span><\/span><\/span>/);
  assert.doesNotMatch(html, /data-open-artist/);
});

test('a track whose title is empty or only question marks shows "[unknown]"; a title of its own shows as it is', () => {
  const context = loadTrackTable();
  const titleOf = (title) => {
    const html = context.buildAlbumTrackTableHtml({
      groups: [{ discNumber: 1, tracks: [{ path: 'C:/Music/09.mp3', title, trackNumber: 9, duration: '4:41' }] }],
      multiDisc: false,
    });
    return html.match(/<span class="album-track-table__title"[^>]*>([^<]*)/)[1];
  };
  assert.equal(titleOf('?'), '[unknown]');
  assert.equal(titleOf(' ?? '), '[unknown]');
  assert.equal(titleOf(''), '[unknown]');
  assert.equal(titleOf('Why?'), 'Why?');
});

test('rows written after render keep a shown title when a row carries none, and show "[unknown]" for an unreadable one', () => {
  const context = loadTrackTable();
  const rowFor = (shown) => {
    const text = { nodeType: 3, nodeValue: shown };
    const title = { firstChild: text, querySelector: () => null, insertAdjacentHTML() {} };
    const row = { getAttribute: () => 'C:/Music/09.mp3', querySelector: () => title, classList: { add() {} } };
    return { row, text };
  };
  const kept = rowFor('Harbour Song');
  context.applyAlbumTrackRows({ querySelectorAll: () => [kept.row] }, [{ path: 'C:/Music/09.mp3' }]);
  assert.equal(kept.text.nodeValue, 'Harbour Song');
  const unreadable = rowFor('?');
  context.applyAlbumTrackRows({ querySelectorAll: () => [unreadable.row] }, [{ path: 'C:/Music/09.mp3', title: '?' }]);
  assert.equal(unreadable.text.nodeValue, '[unknown]');
});

test('a local-only track kept in the album order shows a "Local only" StatusBadge with its tooltip beside its title', () => {
  const context = loadTrackTable();
  const row = (track) => context.buildAlbumTrackTableRow({ path: 'C:/Music/02.mp3', title: 'Salt Bell', trackNumber: 2,
    ...track }, 1, {});
  const title = (track) => row(track).cells.title.content;
  // The compact badge shares the title's text line, centred on it, before the transliteration and the lines below.
  assert.match(title({ localOnly: true, titleTransliteration: 'Saruto Beru', titleTranslation: 'Salt Bell (English)' }),
    /^<span class="album-track-table__title"><span class="album-track-table__title-line"><span class="album-track-table__title-text" data-hover-label>Salt Bell<\/span><span class="ui-status-badge ui-status-badge--neutral ui-status-badge--compact" title="Not on the MusicBrainz release.">Local only<\/span><\/span><span class="album-track-table__transliteration"/);
  assert.match(title({}), /^<span class="album-track-table__title" data-hover-label="Salt Bell">Salt Bell</);
  assert.doesNotMatch(title({}), /Local only|title-line/);
});

test('a row whose title shares its line with a badge still takes a renamed title', () => {
  const context = loadTrackTable();
  const text = { nodeType: 3, nodeValue: 'Salt Bell' };
  const line = { firstChild: text };
  const title = { firstChild: line, querySelector: (selector) => (selector === '.album-track-table__title-text' ? line : null),
    insertAdjacentHTML() {} };
  const row = { getAttribute: () => 'C:/Music/02.mp3', querySelector: () => title, classList: { add() {} } };
  context.applyAlbumTrackRows({ querySelectorAll: () => [row] }, [{ path: 'C:/Music/02.mp3', title: 'Salt Bells' }]);
  assert.equal(text.nodeValue, 'Salt Bells');
});

test('bonus tracks from an edition only Discogs names link it on Discogs', () => {
  const context = loadTrackTable();
  const tracks = [
    { path: 'a', title: 'Harbour Lights', trackNumber: 1 },
    { path: 'b', title: 'Night Ferry', trackNumber: 2, section: 'BONUS FROM ANOTHER EDITION', editionDiscogsReleaseId: '602' },
  ];
  const html = context.buildAlbumTrackTableHtml({ groups: [{ discNumber: 1, tracks }], multiDisc: false });
  assert.match(html, /section-title">BONUS FROM ANOTHER EDITION<\/span><a class="ui-external-link ui-external-link--discogs ui-external-link--icon-only" href="https:\/\/www\.discogs\.com\/release\/602"/);
  assert.match(html, /aria-label="Open this edition on Discogs"/);
});

test('bonus tracks from another edition sit under one heading per edition, the heading linking it on MusicBrainz', () => {
  const context = loadTrackTable();
  const BONUS = 'BONUS FROM ANOTHER EDITION';
  const first = '00000000-0000-4000-8000-0000000000c4';
  const second = '00000000-0000-4000-8000-0000000000c5';
  const tracks = [
    { path: 'a', title: 'Harbour Lights', trackNumber: 1 },
    { path: 'b', title: 'Night Ferry', trackNumber: 2, section: BONUS, editionReleaseMbid: first },
    { path: 'c', title: 'Salt Bells', trackNumber: 3, section: BONUS, editionReleaseMbid: first },
    { path: 'd', title: 'Glass Tide', trackNumber: 4, section: BONUS, editionReleaseMbid: second },
  ];
  const html = context.buildAlbumTrackTableHtml({ groups: [{ discNumber: 1, tracks }], multiDisc: false });
  const headings = [...html.matchAll(/album-track-table__section-row"[^>]*>([\s\S]*?)<\/span>(<a [^>]*>)?/g)];
  assert.equal(headings.length, 2, 'one heading per edition');
  for (const [index, mbid] of [first, second].entries()) {
    const heading = html.split('album-track-table__section-row"')[index + 1].split('data-track-row-path')[0];
    assert.match(heading, new RegExp(`section-title">${BONUS}</span><a class="ui-external-link ui-external-link--musicbrainz ui-external-link--icon-only" href="https://musicbrainz.org/release/${mbid}"`));
    assert.match(heading, /aria-label="Open this edition on MusicBrainz"/);
  }
  assert.ok(html.indexOf(second) > html.indexOf('>Salt Bells<') && html.indexOf(second) < html.indexOf('>Glass Tide<'));
  // The songs carry no badge of their own.
  const row = JSON.stringify(context.buildAlbumTrackTableRow({ ...tracks[1] }, 1, {}));
  assert.doesNotMatch(row, /ui-external-link|title-line/);
  // A section split across render batches keeps one heading per edition.
  const { bodies, container, runFrames } = createProgressiveHarness(context);
  context.renderAlbumTrackTableProgressively(container, { groups: [{ tracks }], idPrefix: 'bonus' }, { initialRows: 2, batchRows: 1 });
  runFrames();
  const progressive = container.innerHTML + bodies.get('#bonus-tracks-1 .compact-data-table-body').appended.join('');
  assert.equal(progressive.match(/album-track-table__section-row"/g).length, 2);
});

test('a set on the album\'s Discogs release is headed EXTRA - [the cover\'s Discogs badge] (its title), the badge in place of the word', () => {
  const context = loadTrackTable();
  context.URL = URL;
  vm.runInContext(fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'album-details-components.js'), 'utf8'), context);
  const section = 'EXTRA - Discogs (Live at Lantern Hall)';
  const tracks = [
    { path: 'a', title: 'Harbour Lights', trackNumber: 1 },
    { path: 'b', title: 'Night Ferry', trackNumber: 2, section, editionDiscogsReleaseId: '900006' },
    { path: 'c', title: 'Salt Bells', trackNumber: 3, section, editionDiscogsReleaseId: '900006' },
  ];
  const html = context.buildAlbumTrackTableHtml({ groups: [{ discNumber: 1, tracks }], multiDisc: false });
  assert.equal(html.match(/album-track-table__section-row"/g).length, 1, 'one heading for the set');
  const heading = html.split('album-track-table__section-row"')[1].split('data-track-row-path')[0];
  // The badge the album art shows (icon and "Discogs"), opening the release in a new tab.
  const badge = context.buildAlbumServiceLinkHtml({ provider: 'discogs', url: 'https://www.discogs.com/release/900006' });
  assert.match(badge, /^<a class="ui-external-link ui-external-link--discogs" href="https:\/\/www\.discogs\.com\/release\/900006" target="_blank" rel="noopener noreferrer"[^>]*><span class="ui-external-link__icon"/);
  assert.ok(heading.includes(`<span class="album-track-table__section-heading"><span class="album-track-table__section-title">EXTRA -</span>${badge}<span class="album-track-table__section-title">(Live at Lantern Hall)</span></span>`));
  assert.equal(heading.match(/>Discogs</g).length, 1, 'the badge\'s label only: no word Discogs of its own, no second badge');
  assert.doesNotMatch(JSON.stringify(context.buildAlbumTrackTableRow({ ...tracks[1] }, 1, {})), /ui-external-link/);
  // No stored title: "EXTRA - [badge]".
  const untitled = context.buildAlbumTrackTableHtml({ groups: [{ discNumber: 1, tracks: [
    { ...tracks[1], section: 'EXTRA - Discogs' }] }], multiDisc: false });
  assert.ok(untitled.includes(`<span class="album-track-table__section-title">EXTRA -</span>${badge}</span>`));
});

test('a title in another script shows its translation as a dimmed line of its own under it, apart from the credit line', () => {
  const context = loadTrackTable();
  const row = (track) => context.buildAlbumTrackTableRow({ path: 'C:/Music/01.mp3', title: '森の歌', trackNumber: 1,
    titleTransliteration: 'Mori no Uta', ...track }, 0, {});
  const html = JSON.stringify(row({ titleTranslation: 'Song of the Forest', secondaryArtist: 'Guest Voice' }));
  assert.match(html, /Mori no Uta<\/span><span class=\\"album-track-table__translation\\" data-hover-label>Song of the Forest<\/span><span class=\\"album-track-table__secondary\\"/);
  assert.match(JSON.stringify(row({ titleTranslation: 'Song of the Forest' })), /album-track-table__row--translated/);
  assert.doesNotMatch(JSON.stringify(row({})), /album-track-table__translation|row--translated/);
  // A machine's translation says that it is one; any other does not.
  assert.match(JSON.stringify(row({ titleTranslation: 'Song of the Forest', titleTranslationByMachine: true })),
    /data-machine-translation>Song of the Forest \(machine translation\)<\/span>/);
  assert.doesNotMatch(html, /machine translation/);
});

test('a credit line is dimmed, its artist names and "feat." alike, and a featured artist is underlined, in every track table and at every width', () => {
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'), 'utf8');
  // Top-level rules only: the emphasis is not a narrow-screen exception.
  const topLevel = css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/@media[^{]*\{(?:[^{}]*\{[^}]*\})*[^{}]*\}/g, '');
  const rule = (selector) => [...topLevel.matchAll(/([^{}]+)\{([^}]*)\}/g)]
    .filter(([, selectors]) => selectors.split(',').some((item) => item.trim() === selector)).map(([, , body]) => body).join(';');
  assert.match(rule('.album-track-table__secondary'), /color:\s*var\(--appearance-muted, var\(--muted\)\)/);
  // Nothing on the line, at any width or density, gives the names the text colour or a heavier weight.
  for (const [, selectors, body] of css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (!/album-track-table__(secondary|credit-guest)/.test(selectors)) continue;
    assert.doesNotMatch(body, /font-weight|--appearance-ink|--text\b/, selectors.trim());
  }
  // A featured artist is told apart by an underline alone.
  assert.match(rule('.album-track-table__credit-guest'), /text-decoration-line:\s*underline/);
});

test('line 1 holds the title and its transliteration at every width; the translation and the credit follow it', () => {
  const context = loadTrackTable();
  const title = context.buildAlbumTrackTableRow({ path: 'a.flac', title: '森の歌', titleTransliteration: 'Mori no Uta',
    titleTranslation: 'Song of the Forest', secondaryArtist: 'feat. Guest Voice' }).cells.title.content;
  // The title text, then its Latin form after the dot, before either line below.
  assert.match(title, /^<span class="album-track-table__title" data-hover-label="[^"]*">森の歌<span class="album-track-table__transliteration"[^>]*><span aria-hidden="true">•<\/span>Mori no Uta<\/span><span class="album-track-table__translation" data-hover-label>Song of the Forest<\/span><span class="album-track-table__secondary"/);
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, '');
  // No rule, at any width, puts the Latin form on a line of its own or drops its dot (Settings "Exclude languages"
  // alone hides the whole form).
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(([, selectors]) =>
    selectors.includes('album-track-table__transliteration') && !selectors.includes('data-excluded-latin-languages'));
  assert.ok(rules.length);
  for (const [, selectors, body] of rules) {
    assert.doesNotMatch(body, /display:\s*(block|flex|grid|none)/, selectors.trim());
  }
  assert.doesNotMatch(css, /album-track-table__transliteration::(before|after)/);
  // A phone lets that line wrap where it runs out of room, and the row grows to hold it.
  const phone = [...css.matchAll(/@media \(max-width: 900px\) \{((?:[^{}]*\{[^}]*\})*)[^{}]*\}/g)]
    .map(([, body]) => body).join('\n');
  assert.match(phone, /\.album-track-table__row--latin \.album-track-table__title \{[^}]*white-space: normal;/);
  assert.match(phone, /\.album-track-table__row--latin \[data-cdt-column="title"\] \{ max-block-size: none; \}/);
  // The line never breaks between the title and the dot, so the wrap cannot leave the Latin form a line of its own.
  assert.match(phone, /\.album-track-table__transliteration > \[aria-hidden="true"\]::before \{ content: '\\2060'; \}/);
});

test('the table header carries the album\'s Problematic Files "!" on its right, naming its labels; none without labels', () => {
  const context = loadTrackTable();
  const groups = [{ tracks: [{ path: 'C:/Music/Album/01.flac', title: 'One', trackNumber: 1, duration: '3:00' }] }];
  const html = context.buildAlbumTrackTableHtml({ groups,
    albumProblem: { reasons: ['Discogs: Missing the album', 'MBID: Album <not> found'], trackPath: 'C:/Music/Album/01.flac' } });
  const header = /<div class="album-track-table__header"><span class="album-track-table__header-actions">(.*?)<\/span><\/div><div class="album-track-table__frame">/s.exec(html);
  assert.ok(header, html.slice(0, 600));
  // The very "!" a track row carries: same class, same opener, the album's first track as its target.
  assert.match(header[1], /^<button class="track-problem-link" type="button" data-open-track-problematic="1" data-track-path="C:\/Music\/Album\/01\.flac"/);
  assert.match(header[1], /title="Discogs: Missing the album, MBID: Album &lt;not&gt; found\. Open this album in Problematic Files"/);
  assert.match(header[1], /aria-label="Open this album in Problematic Files: Discogs: Missing the album, MBID: Album &lt;not&gt; found"/);
  for (const albumProblem of [undefined, null, { reasons: [], trackPath: 'C:/Music/Album/01.flac' }, { reasons: ['Missing year'], trackPath: '' }]) {
    assert.doesNotMatch(context.buildAlbumTrackTableHtml({ groups, albumProblem }), /album-track-table__header/);
  }
});

test('a version note at a title\'s end is drawn dimmed; the song\'s name and any other bracket are not', () => {
  const context = loadTrackTable();
  const parts = (title) => { const { name, note } = context.albumTrackTitleParts(title); return [name, note]; };
  assert.deepEqual(parts('Lantern (Confession Of A Keeper) (Instrumental)'), ['Lantern (Confession Of A Keeper)', ' (Instrumental)']);
  assert.deepEqual(parts('Paper Boats (Instrumental)'), ['Paper Boats', ' (Instrumental)']);
  // Never on a guess: an unknown bracket, a name that holds a version word, a phrase, a bare year, a part.
  for (const title of ['Glass (Confession Of A Keeper)', 'Night Ferry (Live and Let Die)', 'Harbour (In the Mix)', 'Harbour (With You)',
    'Harbour (2011)', 'Harbour (Part 2)', 'Semi-Live', '(Instrumental)']) assert.deepEqual(parts(title), [title, ''], title);
  for (const [title, name] of [['Live and Let Die (Demo)', 'Live and Let Die'], ['Harbour [Live]', 'Harbour'], ['Harbour - Live', 'Harbour'],
    ['Harbour - 2011 Remaster', 'Harbour'], ['Harbour (Live) [2011 Remaster]', 'Harbour'], ['Harbour (Live at Lantern Hall 1986)', 'Harbour'],
    ['Harbour (feat. Ada North)', 'Harbour'], ['Harbour (Radio Edit)', 'Harbour'], ['Harbour (Acoustic Version)', 'Harbour'],
    ['Harbour (Bonus Track)', 'Harbour']]) assert.deepEqual(parts(title), [name, title.slice(name.length)], title);
  // Every word that dims is one the matcher reads as a version word.
  const matcher = fs.readFileSync(path.join(repoRoot, 'music_app', 'services', 'track_identity.py'), 'utf8').match(/_VERSION = \(r"([^"]+)"\s+r"([^"]+)"\)/);
  const known = `${matcher[1]}${matcher[2]}`.split('|');
  assert.deepEqual([...vm.runInContext('ALBUM_TRACK_VERSION_WORDS', context)].filter((word) => !known.includes(word)), []);
  // The row: one run of text, the note in its own muted span; a renamed row is rewritten the same way.
  const title = context.buildAlbumTrackTableRow({ path: 'C:/Music/02.mp3', title: 'Lantern (Confession Of A Keeper) (Instrumental)', trackNumber: 2 }, 1, {}).cells.title.content;
  assert.match(title, /^<span class="album-track-table__title" data-hover-label="[^"]*">Lantern \(Confession Of A Keeper\)<span class="album-track-table__title-note"> \(Instrumental\)<\/span>/);
  assert.doesNotMatch(context.buildAlbumTrackTableRow({ path: 'C:/Music/03.mp3', title: 'Glass (Confession Of A Keeper)', trackNumber: 3 }, 2, {}).cells.title.content, /title-note/);
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'), 'utf8');
  assert.match(css, /\.album-track-table__title-note \{ color: var\(--appearance-muted, var\(--muted\)\); \}/);
  const note = { classList: { contains: () => true }, textContent: ' (Live)', removed: false, remove() { this.removed = true; } };
  const text = { nodeType: 3, nodeValue: 'Harbour', nextSibling: note };
  const shown = { firstChild: text, querySelector: () => null, insertAdjacentHTML() {} };
  assert.equal(context.albumTrackShownTitle(shown), 'Harbour (Live)');
  const row = { getAttribute: () => 'C:/Music/02.mp3', querySelector: () => shown, classList: { add() {} } };
  context.applyAlbumTrackRows({ querySelectorAll: () => [row] }, [{ path: 'C:/Music/02.mp3', title: 'Harbour (Demo)' }]);
  assert.deepEqual([text.nodeValue, note.textContent, note.removed], ['Harbour', ' (Demo)', false]);
  context.applyAlbumTrackRows({ querySelectorAll: () => [row] }, [{ path: 'C:/Music/02.mp3', title: 'Harbour (Part 2)' }]);
  assert.deepEqual([text.nodeValue, note.removed], ['Harbour (Part 2)', true]);
});
