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
  for (const filename of ['compact-data-table.js', 'album-track-table.js']) {
    vm.runInContext(
      fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', filename), 'utf8'),
      context,
    );
  }
  return context;
}

test('a play button carries the track reference the server gave, so a press can name the song by it', () => {
  const context = loadTrackTable();

  assert.match(context.buildAlbumTrackPlayButtonHtml({ path: 'one.flac', trackId: 'TrackReference00000001' }),
    / data-track-id="TrackReference00000001" /);
  assert.match(context.buildAlbumTrackPlayButtonHtml({ path: 'one.flac' }), / data-track-id="" /);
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

test('a title in another script shows its Latin form after a dot, dimmed; a title without one shows none (1A)', () => {
  const context = loadTrackTable();
  const title = (track) => context.buildAlbumTrackTableRow(track).cells.title.content;

  assert.equal(title({ path: 'a.flac', title: '夜明け', titleTransliteration: 'Yoake', secondaryArtist: '星門' }),
    '<span class="album-track-table__title">夜明け<span class="album-track-table__transliteration">'
    + '<span aria-hidden="true">•</span>Yoake</span><span class="album-track-table__secondary" title="星門"><span>星門</span></span></span>');
  assert.equal(title({ path: 'b.flac', title: 'Kiss', titleTransliteration: '  ' }),
    '<span class="album-track-table__title">Kiss</span>');
  assert.match(title({ path: 'c.flac', title: 'x', titleTransliteration: '<b>' }), /•<\/span>&lt;b&gt;<\/span>/);
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'), 'utf8');
  assert.match(css, /\.album-track-table__transliteration\s*\{\s*color:\s*var\(--appearance-muted, var\(--muted\)\);\s*\}/);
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
  assert.match(html, /class="album-track-table__secondary" title="Guest Artist"><span>Guest Artist<\/span>/);
  assert.match(html, /data-cdt-column="path"[^>]*><span class="album-track-table__path" title="Artist\/Rare\.flac">Artist\/Rare\.flac<\/span>/);
  assert.match(html, /data-cdt-column="path"[^>]*><span class="album-track-table__path"[^<]*<\/span><\/div><div role="cell" data-cdt-column="duration"/);
  assert.ok(html.includes('<div class="album-track-table__total"><div class="album-track-table__aggregate-total">Total Length: 4:05</div></div>'), 'one Total Length summary closes the loose-track table');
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
const DISSECTION_MAIN = [
  ['At the Fathomless Depths', 238], ["Night's Blood", 401], ['Unhallowed', 323], ['Where Dead Angels Lie', 350],
  ["Retribution – Storm of the Light's Bane", 308], ['Thorns of Crimson Death', 375], ['Soulreaper', 360],
  ['No Dreams Breed in Breathless Sleep', 279],
];
const DISSECTION_SECTION = [
  ['Where Dead Angels Lie (demo version)', 301], ['Elisabeth Bathori', 263], ['Anti Christ', 233],
  ['Feathers Fell', 200], ['Son of the Mourning', 269],
];

function dissectionTracks() {
  return [...DISSECTION_MAIN, ...DISSECTION_SECTION].map(([title, seconds], index) => ({
    path: `dissection-${index + 1}`,
    title,
    trackNumber: index + 1,
    durationSeconds: seconds,
    duration: `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`,
    section: index >= 8 ? 'Where Dead Angels Lie' : '',
  }));
}

test('a sub-section is a disc heading between rows of one disc, with its own and the main length (Dissection)', () => {
  const context = loadTrackTable();
  const html = context.buildAlbumTrackTableHtml({
    groups: [{ discNumber: 1, discLabel: 'CD 1', isBonus: false, tracks: dissectionTracks() }],
    multiDisc: false,
    totalLength: '1h 5m',
  });

  // One disc; the heading uses the disc-heading element and names the section alone.
  assert.equal(html.match(/<section class="album-track-table__disc">/g).length, 1);
  assert.equal(html.match(/<h4 class="album-track-table__disc-heading">/g).length, 1);
  assert.match(html, /<h4 class="album-track-table__disc-heading">Where Dead Angels Lie<\/h4>/);
  assert.doesNotMatch(html, /disc-heading">CD|namedSection|album-track-table__disc--named/);
  // Track 8, the main length, the heading, tracks 9-13, the section length, then the total.
  assert.match(html, new RegExp([
    'No Dreams Breed in Breathless Sleep',
    '<div class="album-track-table__total"><div class="album-track-table__main-total">Total Main Album Length: 43:54</div></div>',
    '<h4 class="album-track-table__disc-heading">Where Dead Angels Lie</h4><div class="compact-data-table" id="album-track-table-tracks-1-2"[^>]*aria-label="Album tracks — Where Dead Angels Lie"',
    'Where Dead Angels Lie \\(demo version\\)',
    'Son of the Mourning',
    '</section><div class="album-track-table__total"><div class="album-track-table__section-total">Where Dead Angels Lie Length: 21:06</div><div class="album-track-table__aggregate-total">Total Length: 1h 5m</div></div>',
  ].join('[\\s\\S]*')));
  // Numbering continues across the heading, and only the first table has a column header.
  const numbers = [...html.matchAll(/album-track-table__number">(\d+)</g)].map((match) => Number(match[1]));
  assert.deepEqual(numbers, Array.from({ length: 13 }, (_, index) => index + 1));
  assert.equal(html.match(/compact-data-table-header/g).length, 1);
  assert.equal(html.match(/Total Main Album Length/g).length, 1);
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

test('a sub-section length line closes its rows like the album total does', () => {
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'album-track-table.css'),
    'utf8',
  );
  assert.match(css, /\.album-track-table__disc \.compact-data-table:has\(\+ \.album-track-table__total\),\s*\.album-track-table__frame:has/);
  assert.match(css, /\.album-track-table__total \+ \.album-track-table__disc-heading\s*\{[^}]*margin-top:\s*14px/);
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
    for (const filename of ['running-line.js', 'album-track-table.js']) {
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
