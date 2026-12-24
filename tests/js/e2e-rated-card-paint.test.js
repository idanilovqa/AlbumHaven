const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// FTC-PHONE-FEEDBACK-037 (PR Gates run 51674354272): the rating's text was found in one step and read in the
// next, and its card was drawn again in between. The text read then had no card: "Cannot read properties of null
// (reading 'getBoundingClientRect')". Stand-in nodes with the few DOM calls the reads use.
class Node {
  constructor(className, { width = 0, attributes = {}, style = {} } = {}, children = []) {
    Object.assign(this, { className, width, attributes, style, parent: null, children: [] });
    this.replaceChildren(...children);
  }
  replaceChildren(...children) {
    for (const child of this.children) child.parent = null;
    this.children = children;
    for (const child of children) child.parent = this;
  }
  getAttribute(name) { return this.attributes[name] ?? null; }
  getBoundingClientRect() { return { width: this.width }; }
  closest(selector) {
    for (let node = this; node; node = node.parent) if (`.${node.className}` === selector) return node;
    return null;
  }
  querySelectorAll(selector) {
    return this.children.flatMap(child => [...(`.${child.className}` === selector ? [child] : []), ...child.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
}
const ratingRow = (value, ink) => new Node('rating-row', { attributes: { 'data-rating-value': String(value) } }, [
  new Node('rating-text', { width: 40, style: { color: ink, backgroundColor: 'rgb(0, 0, 0)' } }),
]);
const card = (...rows) => new Node('album-card', { width: 180 }, rows);
function withPageGlobals(run) {
  const before = globalThis.getComputedStyle;
  globalThis.getComputedStyle = node => node.style;
  try { return run(); } finally { globalThis.getComputedStyle = before; }
}
// The read as it was: one step on the rating's text, reaching up for its card.
const readFromRatingText = node => ({
  ink: getComputedStyle(node).color,
  background: getComputedStyle(node).backgroundColor,
  width: node.getBoundingClientRect().width,
  parent: node.closest('.album-card').getBoundingClientRect().width,
});

test('a rating found before its card is drawn again has no card to be read against', () => withPageGlobals(() => {
  const drawn = card(ratingRow(8, 'rgb(255, 255, 255)'));
  const found = drawn.querySelector('.rating-text');
  drawn.replaceChildren(ratingRow(8, 'rgb(255, 255, 255)'));
  assert.throws(() => readFromRatingText(found), /Cannot read properties of null \(reading 'getBoundingClientRect'\)/);
}));

test('the first rated card and its rating are read together, from the cards as they are drawn now', async () => {
  const { readFirstRatedCardPaint } = await import('../e2e/helpers/ratedCardPaint.js');
  withPageGlobals(() => {
    const unrated = card(ratingRow(0, 'rgb(1, 1, 1)'));
    const rated = card(ratingRow(0, 'rgb(2, 2, 2)'), ratingRow(8, 'rgb(255, 255, 255)'));
    const later = card(ratingRow(9, 'rgb(3, 3, 3)'));
    const cards = [unrated, card(), rated, later];
    const expected = { ink: 'rgb(255, 255, 255)', background: 'rgb(0, 0, 0)', width: 40, parent: 180 };
    assert.deepEqual(readFirstRatedCardPaint(cards), expected);
    // Drawn again between two reads: the next read starts from the cards again, so it has the new rating's card.
    rated.replaceChildren(ratingRow(8, 'rgb(255, 255, 255)'));
    assert.deepEqual(readFirstRatedCardPaint(cards), expected);
    assert.equal(readFirstRatedCardPaint([unrated, card()]), null, 'no rated card is said, not thrown');
  });
});

test('the phone rating check reads through the cards in one in-page step', () => {
  const source = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'poms', 'mobilePolishPage.js'), 'utf8');
  const check = source.slice(source.indexOf('async expectNumericRatings()'), source.indexOf('async expectChromeMenu('));
  assert.match(check, /this\.galleryCards\.evaluateAll\(readFirstRatedCardPaint\)/);
  assert.doesNotMatch(check, /closest\(/);
  for (const kept of [
    "await expect(rating.locator('.rating-text')).toBeVisible();",
    "await expect(rating.locator('.rating-text')).toHaveText(/^[1-9]0?\\/10$/);",
    "await expect(rating.locator('.stars')).not.toBeVisible();",
    'expect(paint.width).toBeLessThan(paint.parent);',
    'this.expectContrast([paint]);',
  ]) assert.ok(check.includes(kept), `kept: ${kept}`);
});
