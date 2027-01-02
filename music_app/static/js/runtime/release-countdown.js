/* Release countdown: one engine draws the eight countdown styles, on a card of an upcoming album
   added to the library and in the date headers of the Home release tabs. */
const RELEASE_COUNTDOWN_STYLES = Object.freeze({
  o1: 'Original futuristic', f2: 'Dot matrix', f3: 'Rings', c3: 'Parchment',
  r1: 'Glow tubes', r3: 'Dashboard drums', o3: 'Original retro', n1: 'Neo',
});
const RELEASE_COUNTDOWN_POSITIONS = Object.freeze({ under: 'Under the cover', bottom: 'Bottom of the card', over: 'Over the cover' });
const RELEASE_COUNTDOWN_DEFAULT_STYLE = 'r3';
const RELEASE_COUNTDOWN_DEFAULT_POSITION = 'over';
const RELEASE_COUNTDOWN_UNITS = Object.freeze(['days', 'hours', 'min']);
const RELEASE_COUNTDOWN_UNIT_SPANS = Object.freeze({ days: 30, hours: 24, min: 60 });
const RELEASE_COUNTDOWN_MINUTE_MS = 60000;

// Digit strokes (glow tubes), dot-matrix digits (5 x 7) and seven-segment polygons with the segments each digit lights.
const RELEASE_COUNTDOWN_STROKES = Object.freeze({ 0: 'M2 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0z', 1: 'M3 4.2L5.6 2V14', 2: 'M2 5a3 3 0 0 1 6 0c0 2.2-1.4 3.6-6 9h6.2', 3: 'M2 2h6L4.8 6.6a3.6 3.6 0 1 1-2.9 5.6', 4: 'M6.6 14V2L2 10.5h6.8', 5: 'M7.6 2H3L2.6 7.2a3.5 3.5 0 1 1-.7 5.2', 6: 'M7 2C4 4 2 7 2 10.8a3 3 0 1 0 3-3.2c-1.6 0-2.7 1-3 2.4', 7: 'M2 2h6L4 14', 8: 'M5 7.6a2.8 2.8 0 1 1 0-5.6a2.8 2.8 0 1 1 0 5.6a3.2 3.2 0 1 1 0 6.4a3.2 3.2 0 1 1 0-6.4', 9: 'M3 14C6 12 8 9 8 5.2a3 3 0 1 0-3 3.2c1.6 0 2.7-1 3-2.4' });
const RELEASE_COUNTDOWN_DOTS = Object.freeze({ 0: '01110100011001110101110011000101110', 1: '00100011000010000100001000010001110', 2: '01110100010000100010001000100011111', 3: '11111000100010000010000011000101110', 4: '00010001100101010010111110001000010', 5: '11111100001111000001000011000101110', 6: '00110010001000011110100011000101110', 7: '11111000010001000100010000100001000', 8: '01110100011000101110100011000101110', 9: '01110100011000101111000010001001100' });
const RELEASE_COUNTDOWN_SEGMENTS = Object.freeze({ a: '3,0 21,0 18,4 6,4', b: '22,1 22,19 18,16 18,5', c: '22,21 22,39 18,35 18,24', d: '3,40 21,40 18,36 6,36', e: '2,21 2,39 6,35 6,24', f: '2,1 2,19 6,16 6,5', g: '3,20 6,18 18,18 21,20 18,22 6,22' });
const RELEASE_COUNTDOWN_SEGMENTS_ON = Object.freeze(['abcdef', 'bc', 'abdeg', 'abcdg', 'bcfg', 'acdfg', 'acdefg', 'abc', 'abcdefg', 'abcdfg']);
const RELEASE_COUNTDOWN_GLYPHS = 'ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾅﾆﾇﾈﾊﾋﾎﾏﾐﾑﾒﾓﾔﾕﾗﾘﾜ012345789Z:=*+';

function normalizeReleaseCountdownStyle(value) {
  return Object.hasOwn(RELEASE_COUNTDOWN_STYLES, String(value)) ? String(value) : RELEASE_COUNTDOWN_DEFAULT_STYLE;
}
function normalizeReleaseCountdownPosition(value) {
  return Object.hasOwn(RELEASE_COUNTDOWN_POSITIONS, String(value)) ? String(value) : RELEASE_COUNTDOWN_DEFAULT_POSITION;
}
// The saved Appearance choice, which the appearance owner writes on the document element.
function readReleaseCountdownPreference() {
  // A layout preference of this kind of device (client-device-preferences.js), chosen in Settings, Appearance, Album page.
  const saved = typeof window === 'undefined' ? null : window.AlbumHavenDevicePreferences?.read?.('releaseCountdown', null);
  return { style: normalizeReleaseCountdownStyle(saved?.style), position: normalizeReleaseCountdownPosition(saved?.position) };
}

// A release date ("YYYY-MM-DD", "YYYY-MM" or "YYYY") as the local midnight that starts it; NaN when it is no date.
function releaseDateLocalMidnight(value) {
  const match = /^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$/.exec(String(value || '').trim());
  if (!match) return NaN;
  const [year, month, day] = [Number(match[1]), Number(match[2] || 1), Number(match[3] || 1)];
  const date = new Date(year, month - 1, day);
  return date.getFullYear() === year && date.getMonth() === month - 1 && date.getDate() === day ? date.getTime() : NaN;
}

// Whole days, hours and minutes left until the release moment. A started minute counts whole, so the
// counter reaches zero exactly at the release moment; no seconds are shown.
function releaseCountdownParts(targetMs, nowMs) {
  const minutes = Math.max(0, Math.ceil((Number(targetMs) - Number(nowMs)) / RELEASE_COUNTDOWN_MINUTE_MS)) || 0;
  return { days: Math.floor(minutes / 1440), hours: Math.floor((minutes % 1440) / 60), min: minutes % 60, out: minutes === 0 };
}

// The blocks of a date header: the month as text, then day, a comma and the year as separate blocks.
// A date known only to its month or year leaves out what it does not know.
function releaseDateHeaderParts(value, precision = 'day') {
  const time = releaseDateLocalMidnight(value);
  if (!Number.isFinite(time)) return null;
  const date = new Date(time);
  const known = ['day', 'month', 'year'].includes(precision) ? precision : 'day';
  const year = String(date.getFullYear());
  const month = known === 'year' ? '' : date.toLocaleDateString('en-US', { month: 'long' });
  const day = known === 'day' ? String(date.getDate()).padStart(2, '0') : '';
  const label = known === 'year' ? year
    : date.toLocaleDateString('en-US', known === 'month' ? { month: 'long', year: 'numeric' } : { month: 'long', day: 'numeric', year: 'numeric' });
  return { month, day, comma: Boolean(day), year, label };
}

// Parchment digits sit on torn sheets, one fixed outline per digit (seeded, so every page draws the same sheets).
let releaseCountdownLeafPaths = null;
function releaseCountdownLeafPath(digit) {
  if (!releaseCountdownLeafPaths) {
    let seed = 7;
    const random = () => (seed = seed * 16807 % 2147483647) / 2147483647;
    const steps = (from, to, count) => Array.from({ length: count }, (_unused, index) => from + (to - from) * index / count);
    releaseCountdownLeafPaths = Array.from({ length: 10 }, () => {
      const points = [], wave = random() * 6, jitter = () => (random() - .5) * 1.5;
      steps(2, 27, 10).forEach(x => points.push([x, 2.2 + Math.sin(x / 5 + wave) * .8 + jitter()]));
      steps(2, 39, 14).forEach(y => points.push([27 + Math.sin(y / 7 + wave) * .7 + jitter(), y]));
      steps(27, 2, 10).forEach(x => points.push([x, 38.6 + Math.sin(x / 6 - wave) * .9 + jitter()]));
      steps(39, 2, 14).forEach(y => points.push([2 + Math.sin(y / 8 - wave) * .7 + jitter(), y]));
      return `M${points.map(point => point.map(value => value.toFixed(1)).join(' ')).join('L')}Z`;
    });
  }
  return releaseCountdownLeafPaths[Number(digit) % 10];
}
function releaseCountdownLeafHtml(digit) {
  const path = releaseCountdownLeafPath(digit);
  return `<svg class="rc-sheet" viewBox="0 0 29 41" preserveAspectRatio="none"><path fill="url(#rc-pg)" filter="url(#rc-pf)" d="${path}"/><path fill="url(#rc-pe)" stroke="#6b421a" stroke-opacity=".55" stroke-width=".7" d="${path}"/></svg><b>${digit}</b>`;
}
function releaseCountdownStrokeHtml(digit) {
  const path = RELEASE_COUNTDOWN_STROKES[digit];
  return `<svg class="rc-svg" viewBox="0 0 10 16" aria-hidden="true"><path class="rc-ghost" d="${RELEASE_COUNTDOWN_STROKES[8]}"/><path class="rc-glow" pathLength="1" d="${path}"/><path class="rc-core" pathLength="1" d="${path}"/></svg>`;
}
// What a face shows for one character in the styles that swap whole faces.
function releaseCountdownFaceHtml(style, character) {
  if (style === 'c3') return releaseCountdownLeafHtml(character);
  if (style === 'r1') return releaseCountdownStrokeHtml(character);
  return String(character);
}
function releaseCountdownGlyph() {
  return RELEASE_COUNTDOWN_GLYPHS[Math.floor(Math.random() * RELEASE_COUNTDOWN_GLYPHS.length)];
}

// Gradients and the paper filter the Rings and Parchment styles paint with, and Neo's falling-code tiles:
// added to the page once, when a countdown or styled date is first drawn.
let releaseCountdownAssetsReady = false;
function ensureReleaseCountdownAssets() {
  if (releaseCountdownAssetsReady || typeof document === 'undefined' || !document.body) return;
  releaseCountdownAssetsReady = true;
  document.body.insertAdjacentHTML('beforeend', `<svg class="release-countdown-defs" width="0" height="0" aria-hidden="true" focusable="false"><defs><linearGradient id="rc-gr" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#5cf2ff"/><stop offset="1" stop-color="#a06bff"/></linearGradient>
<linearGradient id="rc-pg" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#efdfb8"/><stop offset=".5" stop-color="#e3cb97"/><stop offset="1" stop-color="#d2b278"/></linearGradient>
<radialGradient id="rc-pe" cx=".45" cy=".42" r=".72"><stop stop-color="#fff6dc" stop-opacity=".3"/><stop offset=".55" stop-color="#fff6dc" stop-opacity="0"/><stop offset="1" stop-color="#5a3010" stop-opacity=".62"/></radialGradient>
<filter id="rc-pf" x="-3%" y="-10%" width="106%" height="120%"><feTurbulence type="fractalNoise" baseFrequency=".09" numOctaves="3" seed="5" result="n"/><feDisplacementMap in="SourceGraphic" in2="n" scale="2" result="d"/><feTurbulence type="fractalNoise" baseFrequency=".035 .11" numOctaves="4" seed="11"/><feColorMatrix values="0 0 0 0 .45  0 0 0 0 .28  0 0 0 0 .1  0 0 0 1.7 -.72" result="t"/><feComposite in="t" in2="d" operator="in" result="tt"/><feMerge><feMergeNode in="d"/><feMergeNode in="tt"/></feMerge></filter></defs></svg>`);
}
let releaseCountdownRainReady = false;
function ensureReleaseCountdownRain() {
  if (releaseCountdownRainReady || typeof document === 'undefined') return;
  releaseCountdownRainReady = true;
  const tile = (width, height, step, dim) => {
    const canvas = document.createElement('canvas');
    canvas.width = width * 2; canvas.height = height * 2;
    const context = canvas.getContext?.('2d');
    if (!context) return 'none';
    context.scale(2, 2);
    context.font = '700 7px "MS Gothic",Consolas,monospace';
    context.textAlign = 'center';
    for (let x = step / 2; x < width; x += step) {
      const start = Math.random() * height, length = 5 + Math.floor(Math.random() * 5), brightness = (.45 + Math.random() * .55) * dim;
      for (let index = 0; index < length; index += 1) {
        context.fillStyle = index === length - 1 ? `rgba(190,255,205,${brightness})` : `rgba(31,212,90,${brightness * (index + 1) / length})`;
        const y = (start + index * 7.5) % height;
        context.fillText(releaseCountdownGlyph(), x, y < 7 ? y + 7 : y);
      }
    }
    return `url(${canvas.toDataURL()})`;
  };
  document.documentElement.style.setProperty('--rc-rain1', tile(180, 120, 9, .8));
  document.documentElement.style.setProperty('--rc-rain2', tile(210, 120, 15, .5));
}

// A countdown to `targetMs`, drawn as a bar of a card. drawReleaseCountdowns fills in its digits.
function buildReleaseCountdownHtml(style, targetMs) {
  const key = normalizeReleaseCountdownStyle(style);
  const units = RELEASE_COUNTDOWN_UNITS.map(unit => `<div class="rc-unit" data-rc-unit="${unit}"><div class="rc-digits"></div>${key === 'o1' ? `<div class="rc-gauge">${'<i></i>'.repeat(8)}</div>` : ''}<div class="rc-label">${unit}</div></div>`).join('');
  return `<span class="release-countdown rc-bar rc-${key}" data-release-countdown="${key}" data-release-countdown-target="${Number(targetMs) || 0}"><span class="rc-sr"></span><div class="rc-window"><div class="rc-fx" aria-hidden="true"></div><div class="rc-units" aria-hidden="true">${units}</div><div class="rc-now">Out now</div></div></span>`;
}

// A date in the countdown's style: the month as styled text, then day, comma and year as blocks (pills in Rings).
function buildReleaseDateHeaderHtml(style, value, precision = 'day') {
  const key = normalizeReleaseCountdownStyle(style);
  const parts = releaseDateHeaderParts(value, precision);
  if (!parts) return '';
  const block = (text, modifier = '') => `<span class="rc-unit${modifier ? ` ${modifier}` : ''}" data-rc-unit="days" data-rc-text="${escapeHtml(text)}" aria-hidden="true">${key === 'f3'
    ? `<span class="rc-pill">${escapeHtml(/^\d+$/.test(text) ? String(Number(text)) : text)}</span>` : '<span class="rc-digits"></span>'}</span>`;
  return `<span class="release-countdown release-date rc-${key}" data-release-date-style="${key}"><span class="rc-sr">${escapeHtml(parts.label)}</span>${parts.month ? `<span class="release-date__month" aria-hidden="true">${escapeHtml(parts.month)}</span>` : ''}${parts.day ? block(parts.day, 'rc-day') : ''}${parts.comma ? block(',', 'rc-comma') : ''}${block(parts.year)}</span>`;
}

// Shows `character` in one cell, in the style's own way of changing a digit.
function putReleaseCountdownCharacter(cell, character, style, unit, amount) {
  const previous = cell.dataset.rcValue;
  if (previous === character) return;
  cell.dataset.rcValue = character;
  if (style === 'f2') {
    if (!cell.firstChild) {
      cell.innerHTML = `<svg class="rc-svg" viewBox="0 0 10 14">${Array.from({ length: 35 }, (_unused, index) => {
        const delay = (index % 5 + Math.floor(index / 5)) * 28;
        return `<circle cx="${index % 5 * 2 + 1}" cy="${Math.floor(index / 5) * 2 + 1}" r=".8" style="transition-delay:${delay}ms;animation-delay:${delay}ms"/>`;
      }).join('')}</svg>`;
    }
    cell.querySelectorAll('circle').forEach((circle, index) => {
      const on = RELEASE_COUNTDOWN_DOTS[character]?.[index] === '1', was = circle.classList.contains('is-on');
      circle.classList.remove('is-hot');
      if (previous != null && on !== was) { void circle.getBoundingClientRect(); circle.classList.add('is-hot'); }
      circle.classList.toggle('is-on', on);
    });
    return;
  }
  if (style === 'o1') {
    if (!cell.firstChild) {
      cell.innerHTML = `<svg class="rc-svg" viewBox="0 0 24 40">${Object.keys(RELEASE_COUNTDOWN_SEGMENTS).map(segment => `<polygon data-rc-segment="${segment}" points="${RELEASE_COUNTDOWN_SEGMENTS[segment]}"/>`).join('')}</svg>`;
    }
    const svg = cell.firstChild;
    svg.querySelectorAll('polygon').forEach(polygon => polygon.classList.toggle('is-on', (RELEASE_COUNTDOWN_SEGMENTS_ON[character] || '').includes(polygon.dataset.rcSegment)));
    if (previous != null) { svg.classList.remove('is-hit'); void svg.getBoundingClientRect(); svg.classList.add('is-hit'); }
    return;
  }
  if (style === 'n1') {
    if (!cell.firstChild) cell.innerHTML = '<span class="rc-face"></span>';
    const face = cell.firstChild;
    if (previous == null || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) { face.textContent = character; return; }
    let turns = 0;
    face.classList.add('is-scramble');
    const step = () => {
      if (cell.dataset.rcValue !== character || !cell.isConnected) return;
      if (++turns > 10) { face.textContent = character; face.classList.remove('is-scramble'); return; }
      face.textContent = releaseCountdownGlyph();
      setTimeout(step, 55);
    };
    step();
    return;
  }
  if (style === 'o3') {
    const half = (className, value) => `<span class="rc-half ${className}"><b>${escapeHtml(value)}</b></span>`;
    const settled = half('rc-top', character) + half('rc-bottom', character);
    cell.innerHTML = previous == null ? settled
      : half('rc-top', character) + half('rc-bottom', previous) + half('rc-top rc-flip-top', previous) + half('rc-bottom rc-flip-bottom', character);
    if (previous != null) setTimeout(() => { if (cell.dataset.rcValue === character) cell.innerHTML = settled; }, 700);
    return;
  }
  if (style === 'f3') {
    if (!cell.querySelector('svg')) cell.insertAdjacentHTML('afterbegin', '<svg class="rc-ring" viewBox="0 0 36 36"><circle cx="18" cy="18" r="16"/><circle class="rc-arc" cx="18" cy="18" r="16" pathLength="100" stroke-dasharray="100 100"/></svg>');
    cell.querySelector('.rc-arc').style.strokeDashoffset = 100 - Math.min(100, amount / RELEASE_COUNTDOWN_UNIT_SPANS[unit] * 100);
  }
  const shown = cell.querySelector('.rc-face:not(.is-old)');
  cell.insertAdjacentHTML('beforeend', `<span class="rc-face${shown ? ' is-new' : ''}">${releaseCountdownFaceHtml(style, character)}</span>`);
  if (shown) {
    shown.classList.remove('is-new');
    shown.classList.add('is-old');
    setTimeout(() => shown.remove(), style === 'c3' ? 740 : 980);
  }
}

// The comma block of a date header, drawn from the style's own parts.
function drawReleaseDateComma(cell, style) {
  const svg = cell.querySelector('svg.rc-svg');
  if (style === 'o1' && svg) {
    svg.querySelectorAll('.is-on').forEach(polygon => polygon.classList.remove('is-on'));
    const mark = document.createElementNS('http://www.w3.org/2000/svg', 'polygon');
    mark.setAttribute('points', '9,30 15,30 15,36 11,42 8,42 10,36 9,36');
    mark.setAttribute('class', 'is-on');
    svg.appendChild(mark);
  } else if (style === 'f2' && svg) {
    svg.querySelectorAll('circle').forEach((circle) => {
      const x = Number(circle.getAttribute('cx')), y = Number(circle.getAttribute('cy'));
      circle.classList.toggle('is-on', (x === 5 && (y === 9 || y === 11)) || (x === 3 && y === 13));
    });
  } else if (style === 'r1' && svg) {
    const stroke = 'M5.4 10.6v1.9l-1.6 2.6';
    svg.querySelector('.rc-glow')?.setAttribute('d', stroke);
    svg.querySelector('.rc-core')?.setAttribute('d', '');
    svg.querySelector('.rc-ghost')?.setAttribute('d', stroke);
  } else {
    cell.querySelectorAll('b, .rc-face').forEach((element) => { if (!element.children.length) element.textContent = ','; });
  }
}

// Draws the blocks of every styled date under `root` that is not drawn yet.
function fillReleaseDateHeaders(root = document) {
  const blocks = root?.querySelectorAll?.('.release-date .rc-digits') || [];
  if (blocks.length) ensureReleaseCountdownAssets();
  blocks.forEach((digits) => {
    if (digits.children.length) return;
    const style = normalizeReleaseCountdownStyle(digits.closest('.release-date')?.dataset.releaseDateStyle);
    const unit = digits.parentElement;
    const comma = unit.classList.contains('rc-comma');
    const text = comma ? '0' : String(unit.dataset.rcText || '').replace(/\D/g, '');
    digits.innerHTML = Array.from(text, () => '<div class="rc-cell"></div>').join('');
    Array.from(text).forEach((character, index) => putReleaseCountdownCharacter(digits.children[index], character, style, 'days', Number(character) || 0));
    if (comma && digits.firstChild) drawReleaseDateComma(digits.firstChild, style);
  });
}

// Brings every countdown under `root` to `nowMs`.
function drawReleaseCountdowns(root = document, nowMs = Date.now()) {
  const countdowns = root?.querySelectorAll?.('.release-countdown[data-release-countdown]') || [];
  if (countdowns.length) ensureReleaseCountdownAssets();
  countdowns.forEach((countdown) => {
    const style = normalizeReleaseCountdownStyle(countdown.dataset.releaseCountdown);
    if (style === 'n1') ensureReleaseCountdownRain();
    const left = releaseCountdownParts(Number(countdown.dataset.releaseCountdownTarget), nowMs);
    countdown.classList.toggle('is-out', left.out);
    countdown.classList.toggle('is-long', left.days > 99);
    const label = left.out ? 'Out now' : `${left.days} days, ${left.hours} hours, ${left.min} minutes`;
    const reader = countdown.querySelector('.rc-sr');
    if (reader && reader.textContent !== label) reader.textContent = label;
    countdown.querySelectorAll('.rc-unit').forEach((unitElement) => {
      const unit = unitElement.dataset.rcUnit, amount = left[unit], text = String(amount).padStart(2, '0');
      const digits = unitElement.querySelector('.rc-digits');
      // Rings shows a unit as one number in its ring; every other style shows one cell per digit.
      const characters = style === 'f3' ? [text] : Array.from(text);
      while (digits.children.length < characters.length) digits.insertAdjacentHTML('afterbegin', '<div class="rc-cell"></div>');
      while (digits.children.length > characters.length) digits.firstElementChild.remove();
      characters.forEach((character, index) => putReleaseCountdownCharacter(digits.children[index], character, style, unit, amount));
      if (style === 'o1') {
        const filled = Math.min(8, Math.ceil(8 * amount / RELEASE_COUNTDOWN_UNIT_SPANS[unit]));
        unitElement.querySelectorAll('.rc-gauge i').forEach((bar, index) => { bar.className = index < filled ? (index === filled - 1 ? 'is-on is-last' : 'is-on') : ''; });
      }
    });
  });
}

// One timer for every countdown on the page: it draws now, then on each minute boundary, and stops with stopReleaseCountdownTimer.
let releaseCountdownTimer = 0;
let releaseCountdownTimerRoot = null;
function startReleaseCountdownTimer(root) {
  stopReleaseCountdownTimer();
  releaseCountdownTimerRoot = root || null;
  const tick = () => {
    const scope = releaseCountdownTimerRoot;
    if (!scope) return;
    drawReleaseCountdowns(scope);
    releaseCountdownTimer = setTimeout(tick, RELEASE_COUNTDOWN_MINUTE_MS - Date.now() % RELEASE_COUNTDOWN_MINUTE_MS + 20);
  };
  if (releaseCountdownTimerRoot) tick();
}
function stopReleaseCountdownTimer() {
  if (releaseCountdownTimer) clearTimeout(releaseCountdownTimer);
  releaseCountdownTimer = 0;
  releaseCountdownTimerRoot = null;
}
function releaseCountdownTimerRunning() {
  return Boolean(releaseCountdownTimerRoot);
}
