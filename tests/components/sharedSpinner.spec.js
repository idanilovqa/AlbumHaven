const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const root = path.join(__dirname, '..', '..', 'music_app');
const css = file => path.join(root, 'static', 'css', file);
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const ACCENT = 'rgb(96, 165, 250)';

// The spinner's class list exactly as each surface renders it, read from its template or runtime renderer.
function classFrom(source, pattern) {
  const match = source.match(pattern);
  if (!match) throw new Error(`spinner markup not found: ${pattern}`);
  return match[1];
}

const index = read('templates/index.html');
const overlays = read('templates/partials/overlay-shells.html');
const trackModal = read('static/js/runtime/track-modal-lightbox-helpers.js');
const utilities = read('static/js/runtime/utility-renderers-and-actions.js');
const coverLookup = read('static/js/runtime/cover-lookup-modal-and-drawer.js');

// Owner (round 13): one shared spinner, built from the loading pages' spinner; every surface keeps the look it had.
// Sizes are the rendered box, strokes included (the app sizes every box border-box), measured before the refactor.
const USES = [
  {
    name: 'loading page', tag: 'div', host: '<div class="library-loader">%s</div>',
    classes: classFrom(index, /<div class="([^"]*library-loader-spinner[^"]*)"/),
    box: 28, stroke: 3, track: 'rgba(156, 163, 175, 0.22)', color: ACCENT, duration: '0.8s',
  },
  {
    name: 'Album Details loading row', host: '<ul class="track-modal-list"><li class="track-modal-loading-row">%s</li></ul>',
    classes: classFrom(trackModal, /<span class="([^"]*library-loader-spinner[^"]*)"/),
    box: 24, stroke: 3, track: 'rgba(156, 163, 175, 0.22)', color: ACCENT, duration: '0.8s',
  },
  {
    name: 'status indicator (busy)', host: '<button class="status-indicator is-busy">%s</button>',
    classes: classFrom(index, /<span class="([^"]*status-spinner[^"]*)"/),
    box: 16, stroke: 2, track: 'rgba(156, 163, 175, 0.28)', color: ACCENT, duration: '0.8s',
  },
  {
    name: 'repair progress', tag: 'div', host: '<div class="repair-progress-card">%s</div>',
    classes: classFrom(overlays, /<div class="([^"]*repair-progress-spinner[^"]*)"/),
    box: 48, stroke: 4, track: 'rgba(156, 163, 175, 0.25)', color: ACCENT, duration: '0.8s', bottomMargin: '16px',
  },
  {
    name: 'Problematic Files pending', host: '<div class="problematic-mutation-overlay">%s</div>',
    classes: classFrom(utilities, /<span class="([^"]*problematic-mutation-spinner[^"]*)"/),
    box: 26, stroke: 3, track: 'rgba(255, 255, 255, 0.2)', color: 'rgb(96, 165, 250)', duration: '0.8s',
  },
  {
    name: 'image lightbox', host: '<div class="image-lightbox-loading">%s</div>',
    classes: classFrom(overlays, /<span class="([^"]*image-lightbox-loading-spinner[^"]*)"/),
    box: 44, stroke: 3, track: 'rgba(148, 163, 184, 0.24)', color: ACCENT, duration: '0.72s',
    glow: 'rgba(96, 165, 250, 0.16) 0px 0px 24px 0px', reducedTrack: 'rgba(148, 163, 184, 0.34)',
  },
  {
    name: 'notification card opening', host: '<span class="cover-lookup-task-cover-busy">%s</span>',
    classes: classFrom(coverLookup, /<span class="([^"]*ui-spinner[^"]*)" role="status"/),
    box: 22, stroke: 3, track: 'rgba(156, 163, 175, 0.22)', color: ACCENT, duration: '0.8s',
  },
];

async function render(page, { reducedMotion = false } = {}) {
  await page.emulateMedia({ reducedMotion: reducedMotion ? 'reduce' : 'no-preference' });
  await page.setContent(`<!doctype html><html><head><style>:root { --accent: ${ACCENT}; }</style></head><body>${
    USES.map((use, index) => `<section data-use="${index}">${use.host.replace('%s', `<${use.tag || 'span'} class="${use.classes}" data-spinner></${use.tag || 'span'}>`)}</section>`).join('')
  }</body></html>`);
  for (const file of ['runtime/base-layout.css', 'runtime/cover-lookup-drawer-and-related.css',
    'runtime/track-modal-and-lightbox.css', 'runtime/utilities.css']) {
    await page.addStyleTag({ path: css(file) });
  }
  return page.evaluate(() => [...document.querySelectorAll('[data-spinner]')].map((element) => {
    const style = getComputedStyle(element);
    // The layout box: a spinning element's bounding rectangle grows with its rotation.
    const box = { width: element.offsetWidth, height: element.offsetHeight };
    return {
      shared: element.classList.contains('ui-spinner'),
      width: Math.round(box.width), height: Math.round(box.height),
      stroke: parseFloat(style.borderRightWidth), topStroke: parseFloat(style.borderTopWidth),
      track: style.borderRightColor, color: style.borderTopColor, radius: style.borderTopLeftRadius,
      animation: style.animationName, duration: style.animationDuration,
      timing: style.animationTimingFunction, iterations: style.animationIterationCount,
      glow: style.boxShadow, bottomMargin: style.marginBottom,
      centered: style.marginLeft === style.marginRight && parseFloat(style.marginLeft) > 0,
    };
  }));
}

test('every waiting surface draws the one shared spinner with the look it had', async ({ page }) => {
  const rendered = await render(page);
  rendered.forEach((spinner, index) => {
    const use = USES[index];
    expect(spinner.shared, `${use.name} uses the shared spinner`).toBe(true);
    expect({ ...spinner, shared: undefined }, use.name).toMatchObject({
      width: use.box, height: use.box, stroke: use.stroke, topStroke: use.stroke,
      track: use.track, color: use.color, animation: 'ui-spinner-spin', duration: use.duration,
      timing: 'linear', iterations: 'infinite', glow: use.glow || 'none',
      ...(use.bottomMargin ? { bottomMargin: use.bottomMargin, centered: true } : {}),
    });
    expect(parseFloat(spinner.radius)).toBeGreaterThanOrEqual(use.box / 2 - use.stroke);
  });
});

test('with reduced motion every shared spinner stands still', async ({ page }) => {
  const rendered = await render(page, { reducedMotion: true });
  rendered.forEach((spinner, index) => {
    expect(spinner.animation, USES[index].name).toBe('none');
    if (USES[index].reducedTrack) expect(spinner.track, USES[index].name).toBe(USES[index].reducedTrack);
  });
});

test('the five page-local spinner definitions are gone', () => {
  const styles = ['runtime/base-layout.css', 'runtime/cover-lookup-drawer-and-related.css',
    'runtime/track-modal-and-lightbox.css', 'runtime/utilities.css']
    .map(file => fs.readFileSync(css(file), 'utf8')).join('\n');
  for (const local of ['library-loader-spinner', 'status-spinner', 'repair-progress-spinner',
    'problematic-mutation-spinner', 'image-lightbox-loading-spinner']) {
    expect(styles, `.${local} is styled only by the shared spinner`).not.toMatch(new RegExp(String.raw`\.${local}\b`));
  }
});
