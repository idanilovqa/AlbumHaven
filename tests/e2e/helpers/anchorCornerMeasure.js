import { expect } from '@playwright/test';
import { waitForSettledMotion } from './settledMotion.js';

/**
 * Reads each joined corner of an open trigger/panel pair from a device-pixel screenshot of the running app
 * (the real-app counterpart of tests/components/anchorJoinMeasure.js). A side is flush (the panel continues
 * the trigger's side line) or open (the panel's top line runs outward from the trigger's side line).
 * Read-only: the screenshot is decoded on an offscreen canvas; nothing is added to or changed in the page.
 */
export async function measureAnchorCorners(page, anchor, surface) {
  await page.mouse.move(1, 1);
  // The cap colour animates back from the hover colour (220 ms): once the trigger is no longer hovered, that
  // transition and the panel's motion finish.
  // parity-check: allow-read-only-measurement-evaluate -- read whether the pointer still hovers the trigger
  await expect.poll(() => anchor.evaluate((element) => element.matches(':hover'))).toBe(false);
  await waitForSettledMotion(anchor);
  await waitForSettledMotion(surface);
  const screenshot = await page.screenshot({ animations: 'disabled', scale: 'device' });
  const anchorHandle = await anchor.elementHandle();
  const surfaceHandle = await surface.elementHandle();
  try {
    // parity-check: allow-read-only-measurement-evaluate -- decode the screenshot on an offscreen canvas and read the joined corners
    return await page.evaluate(async ({ base64, anchorElement, surfaceElement, dropdownSelector }) => {
      const bytes = Uint8Array.from(atob(base64), (character) => character.charCodeAt(0));
      const bitmap = await createImageBitmap(new Blob([bytes], { type: 'image/png' }));
      const context = new OffscreenCanvas(bitmap.width, bitmap.height).getContext('2d', { willReadFrequently: true });
      context.drawImage(bitmap, 0, 0);
      const image = { width: bitmap.width, height: bitmap.height };
      const data = context.getImageData(0, 0, image.width, image.height).data;
      // Computed colours arrive as rgb()/rgba(); the accent token is a hex colour.
      const rgb = (color) => {
        const text = String(color || '').trim();
        const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/iu.exec(text);
        if (hex) {
          const digits = hex[1].length === 3 ? [...hex[1]].map((digit) => digit + digit) : hex[1].match(/../gu);
          return digits.map((pair) => Number.parseInt(pair, 16));
        }
        const channels = /^rgba?\(([^)]+)\)$/iu.exec(text);
        if (channels) return channels[1].split(/[\s,/]+/u).slice(0, 3).map(Number);
        throw new Error(`Unsupported colour ${text}`);
      };
      const scale = image.width / window.innerWidth;
      const visual = anchorElement.closest(dropdownSelector) || anchorElement;
      const trigger = visual.getBoundingClientRect();
      const panel = surfaceElement.getBoundingClientRect();
      const accent = rgb(getComputedStyle(visual).getPropertyValue('--trigger-anchor-accent'));
      const interior = rgb(getComputedStyle(surfaceElement).backgroundColor);
      const near = (x, y, color, tolerance) => {
        if (x < 0 || y < 0 || x >= image.width || y >= image.height) return false;
        const offset = (y * image.width + x) * 4;
        return color.every((channel, index) => Math.abs(data[offset + index] - channel) <= tolerance);
      };
      const isAccent = (x, y) => near(x, y, accent, 48);
      const px = (value) => Math.round(value * scale);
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
      const measureSide = (side) => {
        const outward = side === 'left' ? -1 : 1;
        const line = run(side, triggerY);
        const flush = Math.abs(panel[side] - trigger[side]) <= 4;
        if (!line) return { flush, triggerLine: line };
        const outerColumn = side === 'left' ? line.outer : line.outer - 1;
        const innerColumn = outerColumn - outward * (line.width - 1);
        if (flush) {
          // Below the trigger the side line keeps the trigger's outer edge and width.
          const mismatchedPanelRows = [];
          const edgeY = below ? panel.top : panel.bottom;
          for (let dy = 1; dy <= px(12); dy += 1) {
            const y = px(edgeY) + step * dy;
            const measured = run(side, y);
            if (!measured || measured.outer !== line.outer || measured.width !== line.width) {
              mismatchedPanelRows.push({ y: y / scale, ...measured });
            }
          }
          return { flush, triggerLine: line, mismatchedPanelRows, panelEdgeOffset: (px(panel[side]) - line.outer) / scale };
        }
        // The panel's top line, read just outside the trigger where it is still solid accent.
        const column = outerColumn + outward * px(2);
        const lineRows = [];
        for (let y = px(below ? trigger.bottom - 4 : panel.bottom - 6); y <= px(below ? panel.top + 6 : trigger.top + 4); y += 1) {
          if (isAccent(column, y)) lineRows.push(y);
        }
        if (!lineRows.length) return { flush, triggerLine: line, panelLineRows: 0 };
        const lineNear = below ? Math.min(...lineRows) : Math.max(...lineRows);
        const lineFar = below ? Math.max(...lineRows) : Math.min(...lineRows);
        // The side line ends on the panel line's far edge: it neither stops short nor overshoots.
        const sideLineOvershoot = [outerColumn, innerColumn].map((x) => {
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
        return {
          flush, triggerLine: line, panelLineRows: lineRows.length, sideLineOvershoot, cornerHoles, innerCornerNotches,
        };
      };
      const joinRadius = (style) => (below
        ? { left: style.borderBottomLeftRadius, right: style.borderBottomRightRadius }
        : { left: style.borderTopLeftRadius, right: style.borderTopRightRadius });
      // The ring's far edge (away from the panel) keeps the open colour across its straight run.
      const farEdgeOff = [];
      const farTop = below ? trigger.top : trigger.bottom - 2;
      for (let y = px(farTop); y < px(farTop + 2); y += 1) {
        for (let x = px(trigger.left + 10); x < px(trigger.right - 10); x += 1) {
          if (!near(x, y, accent, 24)) farEdgeOff.push([x / scale, y / scale]);
        }
      }
      // Above the join, each trigger corner is its square ring and its interior: no grey or rounded border underneath.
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
      const panelStyle = getComputedStyle(surfaceElement);
      return {
        scale,
        sides: { left: measureSide('left'), right: measureSide('right') },
        farEdgeOff,
        joinCornerStrays,
        triggerJoinRadius: [undefined, '::after', '::before'].map((pseudo) => joinRadius(getComputedStyle(visual, pseudo))),
        panelJoinRadius: below
          ? { left: panelStyle.borderTopLeftRadius, right: panelStyle.borderTopRightRadius }
          : { left: panelStyle.borderBottomLeftRadius, right: panelStyle.borderBottomRightRadius },
      };
    }, {
      base64: screenshot.toString('base64'),
      anchorElement: anchorHandle,
      surfaceElement: surfaceHandle,
      dropdownSelector: '.ui-dropdown-control',
    });
  } finally {
    await anchorHandle.dispose();
    await surfaceHandle.dispose();
  }
}

/** Every joined corner meets at a right angle, with one 2 px line width on both sides and no grey or rounded bits. */
export function expectSquareCorners(expect, result, { label }) {
  const square = { left: '0px', right: '0px' };
  for (const radius of result.triggerJoinRadius) expect(radius, `${label}: trigger corners at the join are square`).toEqual(square);
  expect(result.panelJoinRadius, `${label}: panel corners at the join are square`).toEqual(square);
  expect(result.farEdgeOff, `${label}: trigger ring's far edge keeps the open colour`).toEqual([]);
  expect(result.joinCornerStrays, `${label}: trigger corners at the join are only ring and interior`).toEqual([]);
  for (const side of ['left', 'right']) {
    const measured = result.sides[side];
    expect(measured.triggerLine?.width, `${label}: ${side} trigger outline is 2 px`).toBe(2 * result.scale);
    if (measured.flush) {
      expect(measured.mismatchedPanelRows, `${label}: ${side} panel side line keeps the trigger outline's edge and width`).toEqual([]);
      expect(measured.panelEdgeOffset, `${label}: ${side} panel edge is the outline's outer edge (px)`).toBe(0);
    } else {
      expect(measured.panelLineRows, `${label}: ${side} panel top line is 2 px`).toBe(2 * result.scale);
      expect(measured.sideLineOvershoot, `${label}: ${side} side line ends on the panel line's far edge (px)`).toEqual([0, 0]);
      expect(measured.cornerHoles, `${label}: ${side} outer corner is filled`).toEqual([]);
      expect(measured.innerCornerNotches, `${label}: ${side} inner corner has no notch or stub`).toEqual([]);
    }
  }
}
