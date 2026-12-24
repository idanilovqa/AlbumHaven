const { test, expect } = require('./sdk');

const ACCENT = 'rgb(96, 165, 250)';

// Owner (round 13): one shared spinner, built from the loading pages' spinner; every surface keeps the look it had.
// Sizes are the rendered box, strokes included (the app sizes every box border-box), measured before the refactor.
// Each spinner is the one its surface draws: in the page's own markup, or by its runtime renderer.
const USES = [
  {
    name: 'loading page', spinner: '#library-loader .library-loader-spinner',
    box: 28, stroke: 3, track: 'rgba(156, 163, 175, 0.22)', color: ACCENT, duration: '0.8s',
  },
  {
    name: 'Album Details loading row', spinner: '.track-modal-loading-row .library-loader-spinner',
    box: 24, stroke: 3, track: 'rgba(156, 163, 175, 0.22)', color: ACCENT, duration: '0.8s',
  },
  {
    name: 'status indicator (busy)', spinner: '#scan-indicator .status-spinner',
    box: 16, stroke: 2, track: 'rgba(156, 163, 175, 0.28)', color: ACCENT, duration: '0.8s',
  },
  {
    name: 'repair progress', spinner: '.repair-progress-spinner',
    box: 48, stroke: 4, track: 'rgba(156, 163, 175, 0.25)', color: ACCENT, duration: '0.8s', bottomMargin: '16px',
  },
  {
    name: 'Problematic Files pending', spinner: '.problematic-mutation-spinner',
    box: 26, stroke: 3, track: 'rgba(255, 255, 255, 0.2)', color: 'rgb(96, 165, 250)', duration: '0.8s',
  },
  {
    name: 'image lightbox', spinner: '.image-lightbox-loading-spinner',
    box: 44, stroke: 3, track: 'rgba(148, 163, 184, 0.24)', color: ACCENT, duration: '0.72s',
    glow: 'rgba(96, 165, 250, 0.16) 0px 0px 24px 0px', reducedTrack: 'rgba(148, 163, 184, 0.34)',
  },
  {
    name: 'notification card opening', spinner: '.cover-lookup-task-cover-busy .ui-spinner',
    box: 22, stroke: 3, track: 'rgba(156, 163, 175, 0.22)', color: ACCENT, duration: '0.8s',
  },
];

async function render(mount, { reducedMotion = false } = {}) {
  const { page } = await mount('Spinner', {
    fixture: 'Spinner/surfaces', modules: ['js/runtime/bootstrap-event-handlers.js'],
    browserContext: { reducedMotion: reducedMotion ? 'reduce' : 'no-preference' },
  });
  await page.evaluate(() => {
    for (const id of ['library-loader', 'repair-progress-overlay', 'image-lightbox', 'image-lightbox-loading', 'utility-modal', 'track-modal']) {
      document.getElementById(id).hidden = false;
    }
    document.getElementById('scan-indicator').className += ' is-busy';
    renderTrackModalLoadingState({ key: 'artist::album', name: 'Album', album_artist: 'Artist' });
    mountProblematicMutationOverlay(document.getElementById('utility-problematic-detail'));
    const card = document.createElement('button');
    card.innerHTML = '<span class="cover-lookup-task-cover"></span>';
    document.querySelector('[data-component-root]').append(card);
    showCoverLookupTaskOpening(card);
  });
  const rendered = [];
  for (const { name, spinner } of USES) {
    const found = page.locator(spinner);
    await expect(found, name).toHaveCount(1);
    rendered.push(await found.evaluate((element) => {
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
  return { page, rendered };
}

test('every waiting surface draws the one shared spinner with the look it had', async ({ mount }) => {
  const { rendered } = await render(mount);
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

test('with reduced motion every shared spinner stands still', async ({ mount }) => {
  const { rendered } = await render(mount, { reducedMotion: true });
  rendered.forEach((spinner, index) => {
    expect(spinner.animation, USES[index].name).toBe('none');
    if (USES[index].reducedTrack) expect(spinner.track, USES[index].name).toBe(USES[index].reducedTrack);
  });
});

test('the five page-local spinner definitions are gone', async ({ mount }) => {
  const { page } = await render(mount);
  // Every style rule of the page, inside media queries too, that names one of the five.
  const definitions = await page.evaluate(() => {
    const local = /\.(library-loader-spinner|status-spinner|repair-progress-spinner|problematic-mutation-spinner|image-lightbox-loading-spinner)\b/;
    const selectors = rules => [...rules].flatMap(rule => [rule.selectorText || '', ...(rule.cssRules ? selectors(rule.cssRules) : [])]);
    const all = [...document.styleSheets].flatMap(sheet => selectors(sheet.cssRules));
    return { shared: all.filter(selector => /\.ui-spinner\b/.test(selector)).length, local: all.filter(selector => local.test(selector)) };
  });
  expect(definitions.shared, 'the shared spinner is styled').toBeGreaterThan(0);
  expect(definitions.local, 'only the shared spinner styles a spinner').toEqual([]);
});
