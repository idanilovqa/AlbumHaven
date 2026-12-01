import { expect } from '@playwright/test';
import { decodePng, parseCssRgb } from './pngPixels.js';

// Reads an open trigger/panel pair's painted outline from a device-pixel screenshot
// of the real application. The outline is the accent line runtime/trigger-anchor.css
// draws around the trigger and down the panel side(s) it shares with the trigger.
// Ported from tests/components/anchorJoinMeasure.js: the same rows, edges and
// tolerances, read from the production page instead of a hand-built harness.

async function settle(anchor, surface) {
  // parity-check: allow-read-only-measurement-evaluate -- wait for the open ring's cap transition and the panel's slide to finish
  await anchor.evaluate((element, panel) => Promise.all([
    ...(element.closest('.ui-dropdown-control') || element).getAnimations({ subtree: true }),
    ...panel.getAnimations({ subtree: true }),
  ].filter(animation => Number.isFinite(animation.effect?.getComputedTiming().endTime))
    // A transition replaced by a newer one settles with it.
    .map(animation => animation.finished.then(() => 'finished', () => 'replaced'))), await surface.elementHandle());
}

async function readPair(anchor, surface) {
  // parity-check: allow-read-only-measurement-evaluate -- read the painted trigger and panel boxes and their computed colours
  return anchor.evaluate((element, panel) => {
    const visual = element.closest('.ui-dropdown-control') || element;
    const box = node => {
      const rect = node.getBoundingClientRect();
      return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
    };
    const visualStyle = getComputedStyle(visual);
    const panelStyle = getComputedStyle(panel);
    const below = panel.getBoundingClientRect().top >= visual.getBoundingClientRect().bottom - 2;
    const joinRadius = style => (below
      ? { left: style.borderBottomLeftRadius, right: style.borderBottomRightRadius }
      : { left: style.borderTopLeftRadius, right: style.borderTopRightRadius });
    return {
      viewportWidth: window.innerWidth,
      trigger: box(visual),
      panel: box(panel),
      open: visual.classList.contains('trigger-anchor-open'),
      // The open ring's fill starts at its cap, which is the accent while the trigger is open.
      accent: getComputedStyle(visual, '::after').backgroundImage.match(/rgba?\([^)]*\)|color\(srgb [^)]*\)/u)?.[0] || '',
      fill: panelStyle.backgroundColor,
      triggerJoinRadius: [visualStyle, getComputedStyle(visual, '::after'), getComputedStyle(visual, '::before')].map(joinRadius),
      panelJoinRadius: below
        ? { left: panelStyle.borderTopLeftRadius, right: panelStyle.borderTopRightRadius }
        : { left: panelStyle.borderBottomLeftRadius, right: panelStyle.borderBottomRightRadius },
    };
  }, await surface.elementHandle());
}

// A computed colour as 0-255 channels: rgb() as is, color(srgb …) scaled from 0-1.
function colorChannels(value) {
  const srgb = /^color\(srgb ([\d.]+) ([\d.]+) ([\d.]+)/u.exec(value);
  return srgb ? srgb.slice(1, 4).map(channel => Math.round(Number(channel) * 255)) : parseCssRgb(value);
}

async function capture(page, anchor, surface, { hover } = {}) {
  if (hover) await hover.hover();
  else await page.mouse.move(1, 1);
  await settle(anchor, surface);
  const pair = await readPair(anchor, surface);
  const image = decodePng(await page.screenshot({ animations: 'disabled', scale: 'device' }));
  const scale = image.width / pair.viewportWidth;
  const near = (x, y, color, tolerance) => {
    if (x < 0 || y < 0 || x >= image.width || y >= image.height) return false;
    const offset = (y * image.width + x) * 4;
    return color.every((channel, index) => Math.abs(image.data[offset + index] - channel) <= tolerance);
  };
  return { ...pair, image, scale, near, px: value => Math.round(value * scale) };
}

// One continuous outline: each shared side has one outer edge from the trigger into the
// panel, no row of the outline is missing, and a wider panel's top line meets the trigger.
async function measureAnchorJoin(page, anchor, surface, options = {}) {
  const { trigger, panel, scale, near, px, open, ...colors } = await capture(page, anchor, surface, options);
  const accent = colorChannels(colors.accent);
  const fill = parseCssRgb(colors.fill);
  const isAccent = (x, y) => near(x, y, accent, 48);
  const isStroke = (x, y) => !near(x, y, fill, 12);
  const below = panel.top >= trigger.bottom - 2;
  const rows = (from, to) => {
    const list = [];
    for (let y = px(Math.min(from, to)); y <= px(Math.max(from, to)); y += 1) list.push(y);
    return list;
  };
  const triggerRows = below ? rows(trigger.top + 8, trigger.bottom - 2) : rows(trigger.top + 2, trigger.bottom - 8);
  const joinRows = below ? rows(trigger.bottom - 2, panel.top + 4) : rows(panel.bottom - 4, trigger.top + 2);
  const panelRows = below ? rows(panel.top + 1, panel.top + 4) : rows(panel.bottom - 4, panel.bottom - 1);
  const cornerRows = below ? rows(trigger.bottom - 2, panel.top) : rows(panel.bottom, trigger.top + 2);
  const outerEdge = (side, y) => {
    const center = px(trigger[side]);
    let found = null;
    for (let x = center - px(8); x <= center + px(8); x += 1) {
      if (!isAccent(x, y)) continue;
      if (side === 'left') { found = x; break; }
      found = x + 1;
    }
    return found === null ? null : found / scale;
  };
  const sides = Object.fromEntries(['left', 'right'].map(side => {
    const flush = Math.abs(panel[side] - trigger[side]) <= 4;
    const edgeRows = [...triggerRows, ...(flush ? joinRows : cornerRows)];
    const triggerEdges = triggerRows.map(y => outerEdge(side, y)).filter(value => value !== null);
    const panelEdges = flush ? panelRows.map(y => outerEdge(side, y)).filter(value => value !== null) : [];
    const all = [...triggerEdges, ...panelEdges];
    const outward = side === 'left' ? -1 : 1;
    const lineY = below ? panel.top : panel.bottom;
    return [side, {
      flush,
      missingRows: edgeRows.filter(y => outerEdge(side, y) === null).map(y => y / scale),
      step: all.length ? Math.max(...all) - Math.min(...all) : null,
      cornerGap: !flush && [2, 3, 4].some(dx => ![-2, -1, 0, 1].some(dy =>
        isStroke(px(trigger[side] + outward * dx), px(lineY) + dy))),
    }];
  }));
  const separatorRows = (below ? rows(trigger.bottom - 3, panel.top + 3) : rows(panel.bottom - 3, trigger.top + 3))
    .filter(y => {
      for (let x = px(trigger.left + 4); x <= px(trigger.right - 4); x += 1) if (isStroke(x, y)) return true;
      return false;
    }).map(y => y / scale);
  const capY = below ? trigger.top : trigger.bottom;
  const capGaps = [];
  for (let x = px(trigger.left + 10); x <= px(trigger.right - 10); x += 1) {
    if (![-3, -2, -1, 0, 1, 2, 3].some(dy => isAccent(x, px(capY) + dy))) capGaps.push(x / scale);
  }
  return { open, trigger, panel, sides, capGaps, separatorRows };
}

function expectContinuousJoin(result, { label }) {
  expect(result.open, `${label}: trigger shows the open ring`).toBe(true);
  for (const side of ['left', 'right']) {
    const measured = result.sides[side];
    expect(measured.missingRows, `${label}: ${side} outline has no missing rows`).toEqual([]);
    if (measured.flush) {
      expect(measured.step, `${label}: ${side} trigger and panel edges are one line (px)`).toBeLessThanOrEqual(0.5);
    } else {
      expect(measured.cornerGap, `${label}: ${side} corner joins the panel top line`).toBe(false);
    }
  }
  expect(result.capGaps, `${label}: trigger outline is closed across its far edge`).toEqual([]);
  expect(result.separatorRows, `${label}: no separator line between trigger and panel`).toEqual([]);
}

// Reads each joined corner. A side is flush (the panel continues the trigger's side
// line) or open (the panel's top line runs outward from the trigger's side line).
// With `hover`, the pointer stays on that element, as it does right after a click.
async function measureAnchorCorners(page, anchor, surface, options = {}) {
  const shot = await capture(page, anchor, surface, options);
  const { trigger, panel, scale, near, px } = shot;
  const accent = colorChannels(shot.accent);
  const interior = parseCssRgb(shot.fill);
  const isAccent = (x, y) => near(x, y, accent, 48);
  const run = (side, y) => {
    const outward = side === 'left' ? -1 : 1;
    const start = px(trigger[side]) + outward * px(6);
    let x = start;
    while (!isAccent(x, y) && Math.abs(x - start) < px(14)) x -= outward;
    if (!isAccent(x, y)) return null;
    let width = 0;
    while (isAccent(x - outward * width, y)) width += 1;
    return { outer: side === 'left' ? x : x + 1, width };
  };
  const below = panel.top >= trigger.bottom - 2;
  const step = below ? 1 : -1;
  const triggerY = px((trigger.top + trigger.bottom) / 2);
  const sides = Object.fromEntries(['left', 'right'].map(side => {
    const outward = side === 'left' ? -1 : 1;
    const line = run(side, triggerY);
    const flush = Math.abs(panel[side] - trigger[side]) <= 4;
    if (!line) return [side, { flush, triggerLine: null }];
    const outerColumn = side === 'left' ? line.outer : line.outer - 1;
    const innerColumn = outerColumn - outward * (line.width - 1);
    if (flush) {
      const mismatchedPanelRows = [];
      const edgeY = below ? panel.top : panel.bottom;
      for (let dy = 1; dy <= px(12); dy += 1) {
        const y = px(edgeY) + step * dy;
        const measured = run(side, y);
        if (!measured || measured.outer !== line.outer || measured.width !== line.width) {
          mismatchedPanelRows.push({ y: y / scale, ...measured });
        }
      }
      return [side, { flush, triggerLine: line, mismatchedPanelRows, panelEdgeOffset: (px(panel[side]) - line.outer) / scale }];
    }
    const column = outerColumn + outward * px(2);
    const lineRows = [];
    for (let y = px(below ? trigger.bottom - 4 : panel.bottom - 6); y <= px(below ? panel.top + 6 : trigger.top + 4); y += 1) {
      if (isAccent(column, y)) lineRows.push(y);
    }
    if (!lineRows.length) return [side, { flush, triggerLine: line, panelLineRows: 0 }];
    const lineNear = below ? Math.min(...lineRows) : Math.max(...lineRows);
    const lineFar = below ? Math.max(...lineRows) : Math.min(...lineRows);
    const sideLineOvershoot = [outerColumn, innerColumn].map(x => {
      let y = triggerY;
      while (isAccent(x, y + step)) y += step;
      return ((y - lineFar) * step) / scale;
    });
    const cornerHoles = [];
    for (let y = Math.min(lineNear, lineFar); y <= Math.max(lineNear, lineFar); y += 1) {
      for (let x = innerColumn; x !== outerColumn + outward * px(3); x += outward) {
        if (!isAccent(x, y)) cornerHoles.push([x / scale, y / scale]);
      }
    }
    const innerCornerNotches = [];
    for (let y = Math.min(lineNear, lineFar) - px(3); y <= Math.max(lineNear, lineFar) + px(3); y += 1) {
      for (let dx = 1; dx <= px(4); dx += 1) {
        const x = innerColumn - outward * dx;
        if (!near(x, y, interior, 12)) innerCornerNotches.push([x / scale, y / scale]);
      }
    }
    return [side, { flush, triggerLine: line, panelLineRows: lineRows.length, sideLineOvershoot, cornerHoles, innerCornerNotches }];
  }));
  const farEdgeOff = [];
  const farTop = below ? trigger.top : trigger.bottom - 2;
  for (let y = px(farTop); y < px(farTop + 2); y += 1) {
    for (let x = px(trigger.left + 10); x < px(trigger.right - 10); x += 1) {
      if (!near(x, y, accent, 24)) farEdgeOff.push([x / scale, y / scale]);
    }
  }
  const joinCornerStrays = [];
  const nearY = below ? trigger.bottom : trigger.top;
  for (const side of ['left', 'right']) {
    const inward = side === 'left' ? 1 : -1;
    const edge = px(trigger[side]) - (side === 'right' ? 1 : 0);
    for (let dy = 1; dy <= px(8); dy += 1) {
      const y = px(nearY) - (below ? dy : -dy + 1);
      for (let dx = 0; dx < px(8); dx += 1) {
        const x = edge + inward * dx;
        if (!isAccent(x, y) && !near(x, y, interior, 12)) joinCornerStrays.push([side, x / scale, y / scale]);
      }
    }
  }
  return {
    scale,
    sides,
    farEdgeOff,
    joinCornerStrays,
    triggerJoinRadius: shot.triggerJoinRadius,
    panelJoinRadius: shot.panelJoinRadius,
  };
}

// Every joined corner meets at a right angle with one line width on both sides. At a
// whole device-pixel ratio the line is exactly 2 CSS px; at a fractional ratio the
// rasterised width may round, but the panel's line keeps the trigger line's width.
function expectSquareCorners(result, { label }) {
  const square = { left: '0px', right: '0px' };
  const wholeScale = Number.isInteger(result.scale);
  for (const radius of result.triggerJoinRadius) expect(radius, `${label}: trigger corners at the join are square`).toEqual(square);
  expect(result.panelJoinRadius, `${label}: panel corners at the join are square`).toEqual(square);
  expect(result.farEdgeOff, `${label}: trigger ring's far edge keeps the open colour`).toEqual([]);
  expect(result.joinCornerStrays, `${label}: trigger corners at the join are only ring and interior`).toEqual([]);
  for (const side of ['left', 'right']) {
    const measured = result.sides[side];
    expect(measured.triggerLine, `${label}: ${side} trigger outline is painted`).not.toBeNull();
    if (wholeScale) expect(measured.triggerLine.width, `${label}: ${side} trigger outline is 2 px`).toBe(2 * result.scale);
    else expect([Math.floor(2 * result.scale), Math.ceil(2 * result.scale)], `${label}: ${side} trigger outline is 2 px`).toContain(measured.triggerLine.width);
    if (measured.flush) {
      expect(measured.mismatchedPanelRows, `${label}: ${side} panel side line keeps the trigger outline's edge and width`).toEqual([]);
      expect(Math.abs(measured.panelEdgeOffset), `${label}: ${side} panel edge is the outline's outer edge (px)`).toBeLessThanOrEqual(wholeScale ? 0 : 1 / result.scale);
    } else {
      if (wholeScale) expect(measured.panelLineRows, `${label}: ${side} panel top line is 2 px`).toBe(2 * result.scale);
      else expect(Math.abs(measured.panelLineRows - measured.triggerLine.width), `${label}: ${side} panel top line has the trigger line's width`).toBeLessThanOrEqual(0);
      expect(measured.sideLineOvershoot, `${label}: ${side} side line ends on the panel line's far edge (px)`).toEqual([0, 0]);
      expect(measured.cornerHoles, `${label}: ${side} outer corner is filled`).toEqual([]);
      expect(measured.innerCornerNotches, `${label}: ${side} inner corner has no notch or stub`).toEqual([]);
    }
  }
}

// One open dropdown: the continuous join with the pointer away, then the square corners
// with the pointer away and while it stays on the trigger (as right after the opening click).
export async function expectJoinedOutline(page, { name, trigger, surface }, label) {
  const tag = `${name} ${label}`;
  expectContinuousJoin(await measureAnchorJoin(page, trigger, surface), { label: tag });
  expectSquareCorners(await measureAnchorCorners(page, trigger, surface), { label: tag });
  expectSquareCorners(await measureAnchorCorners(page, trigger, surface, { hover: trigger }),
    { label: `${tag} with the pointer on the trigger` });
}
