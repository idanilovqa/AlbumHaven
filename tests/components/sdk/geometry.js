const { expect } = require('@playwright/test');

// Lays out for real, so a component mounted with `clock` must be brought to rest before it is measured.
async function realFrames(page, count = 2) {
  await page.evaluate(async (frames) => {
    for (let index = 0; index < frames; index += 1) await new Promise(resolve => { requestAnimationFrame(resolve); });
  }, count);
}

class Geometry {
  // `nextFrames(n)` advances the page n frames on whichever clock the mount uses.
  constructor(page, nextFrames) { this.page = page; this.nextFrames = nextFrames; }

  // Device-pixel aware: edges a half device pixel apart read as the same edge.
  rect(locator) {
    return locator.evaluate((element) => {
      const box = element.getBoundingClientRect();
      const snap = value => Math.round(value * devicePixelRatio) / devicePixelRatio;
      const [left, top, right, bottom] = [box.left, box.top, box.right, box.bottom].map(snap);
      return { left, top, right, bottom, width: right - left, height: bottom - top };
    });
  }

  // Scrolls the element's own scroller and resolves with its resting offset.
  async scrollTo(locator, { block = 'start' } = {}) {
    await locator.evaluate((element, value) => element.scrollIntoView({ block: value, inline: 'nearest', behavior: 'instant' }), block);
    const read = () => locator.evaluate((element) => {
      let scroller = element.parentElement;
      while (scroller && !(scroller.scrollHeight > scroller.clientHeight
        && /auto|scroll|overlay/.test(getComputedStyle(scroller).overflowY))) scroller = scroller.parentElement;
      return (scroller || document.scrollingElement).scrollTop;
    });
    let offset = await read();
    for (let still = 0; still < 2;) {
      await this.nextFrames(1);
      const next = await read();
      still = next === offset ? still + 1 : 0;
      offset = next;
    }
    return offset;
  }

  // Samples a grid over the target; every point must hit the target, or something listed in `by`.
  async expectUnobscured(target, { by = [], points = 5 } = {}) {
    const allowed = await Promise.all(by.map(locator => locator.elementHandle()));
    const result = await target.evaluate((element, { allowed: ignored, points: count }) => {
      const box = element.getBoundingClientRect();
      const covers = new Map();
      let covered = 0;
      for (let row = 0; row < count; row += 1) {
        for (let column = 0; column < count; column += 1) {
          const x = box.left + (box.width * (column + 0.5)) / count;
          const y = box.top + (box.height * (row + 0.5)) / count;
          const inside = x >= 0 && y >= 0 && x < innerWidth && y < innerHeight;
          const hit = document.elementsFromPoint(x, y).find(item => !ignored.some(host => host.contains(item)));
          if (inside && hit && element.contains(hit)) continue;
          covered += 1;
          const name = !inside ? 'outside the viewport'
            : !hit ? 'nothing painted' : `${hit.tagName.toLowerCase()}${hit.id ? `#${hit.id}` : ''}${[...hit.classList].map(item => `.${item}`).join('')}`;
          covers.set(name, (covers.get(name) || 0) + 1);
        }
      }
      return { fraction: covered / (count * count), covers: [...covers.keys()], empty: !box.width || !box.height };
    }, { allowed, points });
    expect(result.empty, 'the target has a box').toBe(false);
    expect(result.fraction, `covered or outside: ${result.covers.join(', ')}`).toBe(0);
  }

  // The target's first line and top edge are inside the scroller's content box, below anything `under` pins there.
  async expectNoClippedLeading(target, scroller, { under = null } = {}) {
    const [targetTop, contentTop, contentBottom] = await Promise.all([
      target.evaluate((element) => {
        const range = document.createRange();
        range.selectNodeContents(element);
        const lines = [...range.getClientRects()].filter(line => line.height > 0);
        return Math.min(element.getBoundingClientRect().top, ...lines.slice(0, 1).map(line => line.top));
      }),
      scroller.evaluate((element) => {
        const isPage = element === document.scrollingElement || element === document.body;
        return isPage ? 0 : element.getBoundingClientRect().top + element.clientTop;
      }),
      scroller.evaluate(element => (element === document.scrollingElement || element === document.body
        ? innerHeight : element.getBoundingClientRect().top + element.clientTop + element.clientHeight)),
    ]);
    const top = under ? Math.max(contentTop, (await this.rect(under)).bottom) : contentTop;
    expect(targetTop, 'the target starts inside the visible content').toBeGreaterThanOrEqual(top - 0.5);
    expect(targetTop, 'the target starts above the end of the visible content').toBeLessThan(contentBottom);
  }

  // The panel sits on `edge` of its trigger, `gap` px away, and stays inside the viewport. A continuous outline also
  // needs the two boxes to share part of that edge.
  async expectAnchored(trigger, panel, { edge = 'bottom', gap = 0, tolerance = 1, continuousOutline = false } = {}) {
    const [from, to] = [await this.rect(trigger), await this.rect(panel)];
    const distance = { bottom: to.top - from.bottom, top: from.top - to.bottom, right: to.left - from.right, left: from.left - to.right }[edge];
    expect(Math.abs(distance - gap), `the panel is ${distance}px from the trigger's ${edge} edge, not ${gap}px`).toBeLessThanOrEqual(tolerance);
    const size = this.page.viewportSize();
    expect(to.left, 'the panel stays inside the left edge').toBeGreaterThanOrEqual(0);
    expect(to.top, 'the panel stays inside the top edge').toBeGreaterThanOrEqual(0);
    expect(to.right, 'the panel stays inside the right edge').toBeLessThanOrEqual(size.width);
    expect(to.bottom, 'the panel stays inside the bottom edge').toBeLessThanOrEqual(size.height);
    if (continuousOutline) {
      const [near, far] = ['bottom', 'top'].includes(edge) ? ['left', 'right'] : ['top', 'bottom'];
      expect(Math.min(from[far], to[far]) - Math.max(from[near], to[near]), 'the panel and trigger share an edge').toBeGreaterThan(0);
    }
  }

  async expectSticky(header, scroller, { distance = 200 } = {}) {
    const before = await this.rect(header);
    const moved = await scroller.evaluate((element, by) => { const start = element.scrollTop; element.scrollTop += by; return element.scrollTop - start; }, distance);
    expect(moved, 'the scroller scrolled').toBeGreaterThan(0);
    await this.nextFrames(2);
    const after = await this.rect(header);
    expect(Math.abs(after.top - before.top), 'the header stays pinned').toBeLessThanOrEqual(1);
  }

  // The mounted item keys of a virtualized list and the space it reserves around them.
  virtualWindow(scroller, { items, key }) {
    return scroller.evaluate((element, selectors) => {
      const mounted = [...element.querySelectorAll(selectors.items)];
      const top = element.getBoundingClientRect().top - element.scrollTop;
      const first = mounted[0]?.getBoundingClientRect();
      const last = mounted.at(-1)?.getBoundingClientRect();
      return {
        keys: mounted.map(item => item.getAttribute(selectors.key)),
        before: first ? Math.round(first.top - top) : 0,
        after: last ? Math.round(element.scrollHeight - (last.bottom - top)) : element.scrollHeight,
        scrollHeight: element.scrollHeight,
      };
    }, { items, key });
  }

  lineCount(locator) {
    return locator.evaluate((element) => {
      const range = document.createRange();
      range.selectNodeContents(element);
      const bottoms = [];
      for (const line of [...range.getClientRects()].filter(box => box.width && box.height).sort((a, b) => a.top - b.top)) {
        // A box that overlaps the last line by half its height is on that line.
        if (!bottoms.length || line.top + line.height / 2 > bottoms.at(-1)) bottoms.push(line.bottom);
      }
      return bottoms.length;
    });
  }

  async expectLines(locator, count) { expect(await this.lineCount(locator), 'rendered text lines').toBe(count); }

  #overflow(locator) {
    return locator.evaluate(element => ({
      hidden: element.scrollWidth > element.clientWidth || element.scrollHeight > element.clientHeight + 1,
      ellipsis: getComputedStyle(element).textOverflow === 'ellipsis' || getComputedStyle(element).webkitLineClamp !== 'none',
    }));
  }

  async expectTruncated(locator) {
    expect(await this.#overflow(locator), 'the text is cut with an ellipsis').toEqual({ hidden: true, ellipsis: true });
  }

  async expectNotTruncated(locator) { expect((await this.#overflow(locator)).hidden, 'all the text shows').toBe(false); }

  // Nothing under root reaches past root's right or left edge, except inside its own horizontal scrollers.
  async expectNoHorizontalOverflow(root) {
    const spills = await root.evaluate((element) => {
      const bounds = getComputedStyle(element).display === 'contents'
        ? { left: 0, right: document.documentElement.clientWidth } : element.getBoundingClientRect();
      const clipped = (node) => {
        for (let parent = node.parentElement; parent && parent !== element.parentElement; parent = parent.parentElement) {
          if (getComputedStyle(parent).overflowX !== 'visible') return true;
        }
        return false;
      };
      return [...element.querySelectorAll('*')].filter((node) => {
        const box = node.getBoundingClientRect();
        return box.width && box.height && (box.right > bounds.right + 0.5 || box.left < bounds.left - 0.5) && !clipped(node);
      }).map(node => `${node.tagName.toLowerCase()}.${[...node.classList].join('.')}`);
    });
    expect(spills, 'elements past the horizontal edge').toEqual([]);
  }

  // Reads the element on every frame while `action` runs and for `frames` more; it may not move past `threshold` px.
  async expectStableDuring(locator, action, { frames = 10, threshold = 0.5 } = {}) {
    const element = await locator.elementHandle();
    await element.evaluate((node) => {
      const samples = [];
      const read = () => {
        const box = node.getBoundingClientRect();
        samples.push([box.left, box.top]);
        sampler.frame = requestAnimationFrame(read);
      };
      const sampler = { samples, frame: 0 };
      window.__componentSampler = sampler;
      read();
    });
    await action();
    await this.nextFrames(frames);
    const drift = await this.page.evaluate(() => {
      const { samples, frame } = window.__componentSampler;
      cancelAnimationFrame(frame);
      delete window.__componentSampler;
      const [left, top] = samples[0];
      return { frames: samples.length, distance: Math.max(...samples.map(([x, y]) => Math.max(Math.abs(x - left), Math.abs(y - top)))) };
    });
    expect(drift.frames, 'frames observed').toBeGreaterThan(1);
    expect(drift.distance, `movement over ${drift.frames} frames`).toBeLessThanOrEqual(threshold);
  }
}

module.exports = { Geometry, realFrames };
