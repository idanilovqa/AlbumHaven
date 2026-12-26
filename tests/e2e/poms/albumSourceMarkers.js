import { expect } from '../helpers/clockExpect.js';
import { BasePage } from './basePage.js';

// Records the marker's painted width and colours on every animation frame until finished.
function recordMarkerFrames(marker) {
  const frames = [];
  let frame;
  const sample = () => {
    const style = getComputedStyle(marker);
    frames.push({ width: marker.getBoundingClientRect().width, background: style.backgroundColor, border: style.borderTopColor });
    frame = requestAnimationFrame(sample);
  };
  frame = requestAnimationFrame(sample);
  return { finish() { cancelAnimationFrame(frame); return frames; } };
}

// Hoard / New Arrivals source badges on a gallery card and the source markers on the
// album's artwork in Album Details (the shared SmallAlert), in the production page.
export class AlbumSourceMarkers extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.albumDetails = page.locator('#track-modal');
    this.detailsArt = page.locator('#track-modal-cover');
    // The artwork itself: the cover column also holds the service links below it.
    this.detailsArtwork = page.locator('#track-modal-cover .track-modal-cover-shell');
    this.detailsTrackTable = this.albumDetails.locator('.album-track-table').first();
    this.detailsHeading = this.albumDetails.locator('.album-details-header__primary').first();
  }

  card(album) {
    return this.page.locator('#artist-groups .album-card').filter({ hasText: album }).first();
  }

  cardArtbox(album) {
    return this.card(album).locator('.album-card__artbox-trigger');
  }

  // A card carries its badges twice, on the artwork (desktop) and in the details row (phone);
  // the layout displays one of them.
  cardBadge(album, category) {
    return this.card(album).locator(`.gallery-source-action--${category}`).filter({ visible: true });
  }

  detailsMarker(category) {
    return this.albumDetails.locator(`.album-details-source-marker--${category}`);
  }

  async readBadge(locator) {
    // parity-check: allow-read-only-measurement-evaluate -- read the badge's painted size, roundness, glyph and tone
    return locator.evaluate(node => {
      const style = getComputedStyle(node);
      const box = node.getBoundingClientRect();
      const svg = node.querySelector('svg');
      const glyph = svg.getBoundingClientRect();
      return {
        width: Math.round(box.width * 10) / 10,
        height: Math.round(box.height * 10) / 10,
        radius: style.borderTopLeftRadius,
        border: style.borderTopWidth,
        glyph: [Math.round(glyph.width * 10) / 10, Math.round(glyph.height * 10) / 10],
        stroke: getComputedStyle(svg).strokeWidth,
        classes: [...node.classList].filter(name => name.startsWith('small-alert')).sort(),
        colors: { border: style.borderTopColor, ink: style.color },
      };
    });
  }

  async readBox(locator) {
    // parity-check: allow-read-only-measurement-evaluate -- read a rendered box
    return locator.evaluate(node => {
      const { left, right, top, bottom, width, height } = node.getBoundingClientRect();
      return { left, right, top, bottom, width, height };
    });
  }

  async waitForTransitions(locator) {
    // parity-check: allow-read-only-measurement-evaluate -- wait for the marker's running transitions to finish
    await locator.evaluate(node => Promise.all(node.getAnimations({ subtree: true })
      .map(animation => animation.finished.then(() => 'finished', () => 'replaced'))));
  }

  async startFrames(marker) {
    // parity-check: allow-read-only-measurement-evaluate -- records the marker's rendered state on each frame; reads only
    const handle = await marker.evaluateHandle(recordMarkerFrames);
    return {
      async finish() {
        try {
          // parity-check: allow-read-only-measurement-evaluate -- stop the read-only frame recorder and return its samples
          return await handle.evaluate(observation => observation.finish());
        } finally { await handle.dispose(); }
      },
    };
  }
}

// Every frame of a hover transition: the width moves one way only through several in-between
// widths (no jump), and the marker never changes background or border colour (no grey flash).
export function expectSmoothResize(frames, { from, to, resting, label }) {
  const widths = frames.map(frame => frame.width);
  const direction = Math.sign(to - from);
  const steps = widths.slice(1).map((width, index) => (width - widths[index]) * direction);
  expect(steps.filter(step => step < -0.5), `${label}: the width never moves back (${widths.join(', ')})`).toEqual([]);
  const between = new Set(widths.filter(width => (width - from) * direction > 1 && (to - width) * direction > 1).map(Math.round));
  expect(between.size, `${label}: the width passes through in-between sizes (${widths.join(', ')})`).toBeGreaterThanOrEqual(3);
  expect(frames.filter(frame => frame.border !== resting.border), `${label}: the border keeps its source colour`).toEqual([]);
  expect(new Set(frames.map(frame => frame.background)).size, `${label}: the background never changes`).toBe(1);
}

