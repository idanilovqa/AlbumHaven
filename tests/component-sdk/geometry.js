// Geometry, scroll and stability assertions on real layout. Each takes Playwright locators and
// fails with the measured numbers, so a seeded defect names what moved and by how much.
const { expect } = require('@playwright/test');

const rect = (locator) => locator.evaluate((element) => {
  const { left, top, right, bottom, width, height } = element.getBoundingClientRect();
  return { left, top, right, bottom, width, height };
});

// Scrolls a scroll container (not the window) to the given offsets and returns where it landed.
const scrollTo = (container, { top, left } = {}) => container.evaluate((element, target) => {
  element.scrollTo({ ...target, behavior: 'instant' });
  return { top: element.scrollTop, left: element.scrollLeft };
}, { top, left });

// Probe points across the element's middle row and column (hit testing follows border-radius, so
// corners are not probed) all hit the element itself or its descendants.
async function expectUnobscured(locator) {
  const blockers = await locator.evaluate((element) => {
    const box = element.getBoundingClientRect();
    const fractions = [0.05, 0.25, 0.5, 0.75, 0.95];
    const middle = [(box.left + box.right) / 2, (box.top + box.bottom) / 2];
    const points = [
      ...fractions.map((fraction) => [box.left + box.width * fraction, middle[1]]),
      ...fractions.map((fraction) => [middle[0], box.top + box.height * fraction]),
    ];
    return points.map(([x, y]) => [x, y, document.elementFromPoint(x, y)])
      .filter(([, , hit]) => !hit || !(hit === element || element.contains(hit)))
      .map(([x, y, hit]) => `(${Math.round(x)}, ${Math.round(y)}) shows ${window.componentSdk.describe(hit)}`);
  });
  expect(blockers, 'every probe point of the element is the element itself').toEqual([]);
}

// The element's leading edges sit inside the container's content box: nothing is clipped at its start.
async function expectNoClippedLeading(locator, container, { tolerance = 0.5 } = {}) {
  const [inner, outer] = await Promise.all([rect(locator), container.evaluate((element) => {
    const box = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return {
      left: box.left + element.clientLeft + parseFloat(style.paddingLeft),
      top: box.top + element.clientTop + parseFloat(style.paddingTop),
    };
  })]);
  expect(inner.left, 'leading (left) edge is inside the container content box').toBeGreaterThanOrEqual(outer.left - tolerance);
  expect(inner.top, 'leading (top) edge is inside the container content box').toBeGreaterThanOrEqual(outer.top - tolerance);
}

// The panel opens from the trigger's edge: touching it, and overlapping it along that edge.
async function expectAnchored(trigger, panel, { edge = 'bottom', tolerance = 1 } = {}) {
  const [from, to] = await Promise.all([rect(trigger), rect(panel)]);
  const opposite = { bottom: 'top', top: 'bottom', left: 'right', right: 'left' }[edge];
  expect(Math.abs(to[opposite] - from[edge]), `panel ${opposite} meets trigger ${edge}`).toBeLessThanOrEqual(tolerance);
  const [start, end] = edge === 'bottom' || edge === 'top' ? ['left', 'right'] : ['top', 'bottom'];
  expect(Math.min(from[end], to[end]) - Math.max(from[start], to[start]), 'panel overlaps the trigger along the shared edge').toBeGreaterThan(0);
}

// How many rendered lines the element's text takes, counted from its text's line boxes.
const lineCount = (locator) => locator.evaluate((element) => {
  const range = document.createRange();
  range.selectNodeContents(element);
  const tops = [...range.getClientRects()].filter((box) => box.width > 0).map((box) => Math.round(box.top));
  return new Set(tops).size;
});

async function expectLines(locator, count) {
  expect(await lineCount(locator), 'rendered text lines').toBe(count);
}

async function expectTruncated(locator, truncated = true) {
  const overflow = await locator.evaluate((element) => element.scrollWidth - element.clientWidth);
  if (truncated) expect(overflow, 'content is wider than its box and cut off').toBeGreaterThan(0);
  else expect(overflow, 'content fits its box without truncation').toBeLessThanOrEqual(0);
}

// Nothing inside the scope (the whole page by default) reaches past the viewport's right edge.
// Content a component's own ancestor clips or scrolls is judged by that ancestor's box; the page's
// html and body never excuse it, since content they clip is simply cut off.
async function expectNoHorizontalOverflow(page, scope = page.locator('html')) {
  const overflowing = await scope.evaluate((root) => {
    const limit = document.documentElement.clientWidth;
    const clippedByAncestor = (element) => {
      for (let parent = element.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
        if (getComputedStyle(parent).overflowX !== 'visible') return true;
      }
      return false;
    };
    return [root, ...root.querySelectorAll('*')]
      .filter((element) => element.getClientRects().length && element.getBoundingClientRect().right > limit + 0.5)
      .filter((element) => !clippedByAncestor(element))
      .map((element) => `${window.componentSdk.describe(element)} ends at ${Math.round(element.getBoundingClientRect().right)} > ${limit}`);
  });
  expect(overflowing, 'elements past the viewport width').toEqual([]);
}

// Samples the element's box every animation frame from before `action` starts until `settle`
// frames after it ends; any change is reported. On a page with an installed clock, advance it in `action`.
async function expectStableDuring(locator, action, { settle = 5 } = {}) {
  const sampler = await locator.evaluateHandle((element) => {
    const boxes = new Set();
    let frame = null;
    const sample = () => {
      const { left, top, width, height } = element.getBoundingClientRect();
      boxes.add(`${left},${top} ${width}x${height}`);
      frame = requestAnimationFrame(sample);
    };
    sample();
    return {
      stop: (count) => new Promise((resolve) => {
        const countdown = (left) => {
          if (left) return requestAnimationFrame(() => countdown(left - 1));
          cancelAnimationFrame(frame);
          return resolve([...boxes]);
        };
        countdown(count);
      }),
    };
  });
  await action();
  expect(await sampler.evaluate((handle, count) => handle.stop(count), settle), 'distinct element boxes while the action ran').toHaveLength(1);
}

module.exports = {
  expectAnchored,
  expectLines,
  expectNoClippedLeading,
  expectNoHorizontalOverflow,
  expectStableDuring,
  expectTruncated,
  expectUnobscured,
  rect,
  scrollTo,
};
