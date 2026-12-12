const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'album-details-components.js'), 'utf8');

function node(extra = {}) {
  const listeners = {};
  const self = {
    classList: { set: new Set(), add(...names) { names.forEach(name => this.set.add(name)); }, remove(name) { this.set.delete(name); }, contains(name) { return this.set.has(name); } },
    attributes: {},
    style: { setProperty() {}, removeProperty() {} },
    children: [],
    setAttribute(name, value) { this.attributes[name] = value; },
    getAttribute(name) { return this.attributes[name] ?? null; },
    append(child) { this.children.push(child); child.parentElement = self; },
    remove() { if (self.parentElement) self.parentElement.children = self.parentElement.children.filter(c => c !== self); self.parentElement = null; },
    addEventListener(type, listener) { listeners[type] = listener; },
    fire(type) { listeners[type]?.(); },
    animate() { return { finished: new Promise(() => {}) }; },
    cloneNode: () => node(),
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 100 }),
    computed: { transform: 'none', width: '100px', height: '100px', boxSizing: 'border-box' },
    querySelector: () => null,
    querySelectorAll: () => [],
    ...extra,
  };
  return self;
}

test('the rising cover shows its decoded rear picture until its own image arrives, over 1100ms', () => {
  // Owner 2026-11-17: "When covers change in 3-covers artbox, the cover that appears from underneath is
  // absent" and "The animation is too fast on changing covers, slow it down a bit".
  const timings = [];
  const context = { console, window: { matchMedia: () => ({ matches: false }) }, getComputedStyle: element => element.computed };
  vm.createContext(context);
  vm.runInContext(source, context);

  const rearImage = node({ complete: true, naturalWidth: 480 });
  const oldRear = node({ querySelector: () => rearImage });
  oldRear.setAttribute('data-album-details-cover-index', '1');
  oldRear.classList.add('is-top');
  const oldFront = node({ cloneNode: () => node() });
  const oldStack = node({
    querySelector: selector => (selector === '.album-details-cover-stack__front' ? oldFront : (selector.includes('"1"') ? oldRear : null)),
    querySelectorAll: () => [oldRear],
  });
  oldStack.setAttribute('data-album-details-cover-active-index', '0');
  const previous = context.captureAlbumDetailsCoverStack(oldStack);

  const visual = node();
  const risingImage = node({ complete: false, naturalWidth: 0 });
  visual.append(risingImage);
  const newFront = node({ querySelector: () => risingImage, animate(frames, timing) { timings.push(timing.duration); return { finished: new Promise(() => {}) }; } });
  const stack = node({
    querySelector: selector => (selector === '.album-details-cover-stack__front' ? newFront : null),
    animate: () => ({ finished: new Promise(() => {}) }),
  });
  stack.setAttribute('data-album-details-cover-active-index', '1');

  assert.equal(context.animateAlbumDetailsCoverShuffle(previous, stack, 1), true);
  assert.ok(visual.children.includes(rearImage), 'the decoded rear picture stands in');
  assert.equal(rearImage.classList.contains('album-details-cover-stack__stand-in'), true);
  assert.deepEqual(timings, [1100]);
  risingImage.fire('load');
  assert.equal(visual.children.includes(rearImage), false, 'the real cover takes over once loaded');
});

test('Album Details shows the previews the gallery already loaded, never a separate full-size download', () => {
  // Owner 2026-11-17: "that 3 cover artbox should have really loaded all the previews while it was at gallery
  // ... there were supposed to be no black absent covers".
  const context = { console };
  vm.createContext(context);
  vm.runInContext(source, context);
  assert.equal(context.albumDetailsCoverPreviewUrl({ imageUrl: '/cover?selection_id=a' }), '/cover?selection_id=a&size=480');
  const tagEditor = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'tag-editor-and-optimistic-updates.js'), 'utf8');
  assert.match(tagEditor, /const coverSrc = shuffledRearImage\s*\? shuffledRearImage\.getAttribute\('src'\)\s*: activeSelectedCover\?\.imageUrl && !\(selectedCoverIndex === 0 && albumHasDisplayCover\(album\)\)\s*\? albumDetailsCoverPreviewUrl\(activeSelectedCover\)\s*: buildAlbumDisplayCoverUrl\(album\);/);
  // Owner 2026-11-18: a cover brought forward reuses the decoded rear picture; it is never fetched again.
  assert.match(tagEditor, /const reusableCoverImage = shuffledRearImage \|\|/);
});

// A laid-out cover: its untransformed box in the stack and the transform its stylesheet gives it.
function laidOutCover(className, index, box, { x = 0, y = 0, rotate = 0 } = {}) {
  const radians = rotate * Math.PI / 180;
  const [a, b, c, d] = [Math.cos(radians), Math.sin(radians), -Math.sin(radians), Math.cos(radians)];
  const cover = node({
    computed: {
      transform: rotate || x || y ? `matrix(${a}, ${b}, ${c}, ${d}, ${x}, ${y})` : 'none',
      width: `${box.width}px`,
      height: `${box.height}px`,
      boxSizing: 'border-box',
    },
    getBoundingClientRect() {
      const width = Math.abs(a) * box.width + Math.abs(c) * box.height;
      const height = Math.abs(b) * box.width + Math.abs(d) * box.height;
      const centerX = box.left + box.width / 2 + x;
      const centerY = box.top + box.height / 2 + y;
      return { left: centerX - width / 2, top: centerY - height / 2, width, height };
    },
    animate(frames, timing) { this.frames = frames; this.timing = timing; return { finished: new Promise(() => {}) }; },
    cloneNode: () => laidOutCover('album-details-cover-stack__front', index, box),
  });
  className.split(' ').forEach(name => cover.classList.add(name));
  if (index !== null) cover.setAttribute('data-album-details-cover-index', String(index));
  cover.box = box;
  cover.pose = { x, y, rotate };
  return cover;
}

// The settled 3-cover stack: the front fills the stack's content box, the rear cards peek out above and below.
function settledStack(activeIndex) {
  const front = laidOutCover('album-details-cover-stack__front', null, { left: 16, top: 112, width: 288, height: 288 });
  const rearIndices = [0, 1, 2].filter(index => index !== activeIndex);
  const rears = [
    laidOutCover('album-details-cover-stack__rear is-top', rearIndices[0], { left: 22, top: 102, width: 276, height: 276 }, { x: -8, y: -8, rotate: -1.8 }),
    laidOutCover('album-details-cover-stack__rear is-bottom', rearIndices[1], { left: 22, top: 134, width: 276, height: 276 }, { x: 8, y: 8, rotate: 1.8 }),
  ];
  const stack = node({
    querySelector(selector) {
      if (selector === '.album-details-cover-stack__front') return front;
      const index = /cover-index="(\d)"/.exec(selector)?.[1];
      return rears.find(rear => rear.getAttribute('data-album-details-cover-index') === index) || null;
    },
    querySelectorAll: () => rears,
    append(child) {
      // The leaving stand-in is positioned over the front cover's box.
      child.box = front.box;
      child.getBoundingClientRect = () => ({ left: front.box.left, top: front.box.top, width: 288, height: 288 });
      child.computed = { transform: 'none', width: '288px', height: '288px', boxSizing: 'border-box' };
      this.children.push(child);
    },
  });
  stack.setAttribute('data-album-details-cover-active-index', String(activeIndex));
  stack.covers = { front, rears };
  return stack;
}

// The four corners an animated pose draws a box at, in stack coordinates.
function drawnCorners(box, transform) {
  const [, x, y, rotate, scaleX, scaleY] = /translate\((.+)px, (.+)px\) rotate\((.+)deg\) scale\((.+), (.+)\)/.exec(transform).map(Number);
  return drawnBoxCorners(box, { x, y, rotate, scaleX, scaleY });
}

function drawnBoxCorners(box, { x = 0, y = 0, rotate = 0, scaleX = 1, scaleY = 1 }) {
  const radians = rotate * Math.PI / 180;
  const centerX = box.left + box.width / 2;
  const centerY = box.top + box.height / 2;
  return [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([sx, sy]) => {
    const px = sx * box.width / 2 * scaleX;
    const py = sy * box.height / 2 * scaleY;
    return [centerX + x + px * Math.cos(radians) - py * Math.sin(radians), centerY + y + px * Math.sin(radians) + py * Math.cos(radians)];
  });
}

function assertSameCorners(actual, expected, label) {
  actual.forEach(([x, y], corner) => {
    assert.ok(Math.abs(x - expected[corner][0]) < 1e-6 && Math.abs(y - expected[corner][1]) < 1e-6, `${label} corner ${corner}: ${[x, y]} vs ${expected[corner]}`);
  });
}

for (const [from, to, direction] of [[0, 1, 1], [1, 2, 1], [2, 0, 1], [1, 0, -1], [0, 2, -1]]) {
  test(`the shuffle ${from} -> ${to} ends every cover on its settled box, pose and paint`, () => {
    // Owner 2026-12-05: "the cover that moves behind does not arrive at proper place ... it looks like all covers
    // jump slightly". The last keyframe of every animated cover is the settled stack's own geometry.
    const context = { console, window: { matchMedia: () => ({ matches: false }) }, getComputedStyle: element => element.computed };
    vm.createContext(context);
    vm.runInContext(source, context);
    const previous = context.captureAlbumDetailsCoverStack(settledStack(from));
    const stack = settledStack(to);
    assert.equal(context.animateAlbumDetailsCoverShuffle(previous, stack, direction), true);
    const { front, rears } = stack.covers;
    const ghost = stack.children.find(child => child.classList.contains('album-details-cover-stack__ghost'));
    const tucked = rears.find(rear => rear.getAttribute('data-album-details-cover-index') === String(from));
    const settledCorners = cover => drawnBoxCorners(cover.box, cover.pose);
    const last = cover => cover.frames.at(-1);

    // The rising cover ends on the front's place and the leaving cover's card on its rear place, at full opacity.
    // Neither has a final transform keyframe: the browser ends each on its own stylesheet transform, exactly.
    assert.equal('transform' in last(front), false);
    assert.equal('transform' in last(tucked), false);
    assert.equal(last(tucked).opacity, 1);
    assert.equal(last(tucked).filter, 'none', 'the rear card ends unfiltered, as it settles');
    assert.equal(last(tucked).zIndex, undefined, 'the rear card keeps its own paint order');
    // Its stand-in ends on the same place, unseen, and every frame of the two is drawn at the same corners.
    assertSameCorners(drawnCorners(ghost.box, last(ghost).transform), settledCorners(tucked), 'leaving end');
    const posed = cover => cover.frames.filter(frame => frame.transform);
    assert.deepEqual(posed(tucked).map(frame => frame.offset), posed(ghost).slice(0, -1).map(frame => frame.offset));
    posed(tucked).forEach((frame, index) => {
      assertSameCorners(drawnCorners(ghost.box, posed(ghost)[index].transform), drawnCorners(tucked.box, frame.transform), `leaving frame ${index}`);
    });
    assert.equal(last(ghost).opacity, 0);
    // Owner 2026-12-07 ("like it blinks"): the leaving cover never jumps paint layers. A copy over the stack follows
    // the same path and fades out while the cover tucks in, revealing the copy under the stack.
    const over = stack.children.find(child => child.classList.contains('is-over'));
    assert.ok(over?.classList.contains('album-details-cover-stack__ghost'));
    [ghost, over].forEach(copy => assert.ok(copy.frames.every(frame => !('zIndex' in frame))));
    assert.deepEqual(over.frames.map(frame => frame.transform), ghost.frames.filter(frame => frame.transform).map(frame => frame.transform));
    assert.ok(over.frames.find(frame => frame.opacity === 0).offset - over.frames.findLast(frame => frame.opacity === 1).offset > 0.1);
    // The card shows over its stand-in only near the end, after the stand-in has passed back from the track table.
    const shownFrom = tucked.frames.find(frame => frame.opacity > 0).offset;
    assert.ok(shownFrom > 0.9, `the card shows from ${shownFrom}`);
    assert.ok(ghost.frames.filter(frame => frame.offset < shownFrom).every(frame => frame.opacity === 1));
    // The first frames start from where the covers were drawn before the switch.
    assertSameCorners(drawnCorners(ghost.box, ghost.frames[0].transform), settledCorners(front), 'leaving start');
    const risingFrom = rears.find(rear => rear.classList.contains(previous.poses[String(to)]));
    assertSameCorners(drawnCorners(front.box, front.frames[0].transform), settledCorners(risingFrom), 'rising start');
    // A third cover that changes rear position ends on its new place.
    rears.filter(rear => rear !== tucked && rear.frames).forEach(rear => {
      assert.equal('transform' in last(rear), false, 'the third cover ends on its stylesheet transform');
    });
    // A shuffled stack never replays its entrance settle.
    assert.equal(stack.classList.contains('is-shuffled'), true);
  });
}

test('after a cover switch every rear card keeps the decoded picture element its cover showed', () => {
  // Owner 2026-12-09: "after a movement of covers and covers settling into new places I see a blink on the front
  // cover, as it reloads". The rear cards were new images that loaded (or even fetched) their pictures again.
  const context = { console };
  vm.createContext(context);
  vm.runInContext(source, context);
  const removed = [];
  const picture = extra => node({ complete: true, naturalWidth: 480, removeAttribute(name) { removed.push(name); }, ...extra });
  const frontImage = picture({ alt: 'Album cover for Holy War' });
  const oldFront = node({ querySelector: selector => (selector.startsWith('.track-modal-cover-visual img') ? frontImage : null) });
  const oldRears = ['1', '2'].map((index) => {
    const image = picture();
    const rear = node({ image, querySelector: () => image });
    rear.setAttribute('data-album-details-cover-index', index);
    return rear;
  });
  const oldStack = node({
    querySelector: selector => (selector === '.album-details-cover-stack__front' ? oldFront : null),
    querySelectorAll: () => oldRears,
  });
  oldStack.setAttribute('data-album-details-cover-active-index', '0');
  const previous = context.captureAlbumDetailsCoverStack(oldStack);
  assert.equal(previous.frontImage, frontImage);

  // Next: cover 1 comes forward (it keeps its rear picture), 2 moves to the top, 0 tucks in at the bottom.
  const shown = {};
  const newRears = ['2', '0'].map((index) => {
    const fresh = node({ replaceWith(image) { shown[index] = image; } });
    const rear = node({ querySelector: () => fresh });
    rear.setAttribute('data-album-details-cover-index', index);
    return rear;
  });
  context.keepAlbumDetailsCoverStackPictures(previous, node({ querySelectorAll: () => newRears }));
  assert.equal(shown['0'], frontImage, 'the cover that left the front shows the very element the front showed');
  assert.equal(shown['2'], oldRears[1].image, 'the cover that changed rear place keeps its own element');
  assert.equal(frontImage.alt, '');
  assert.deepEqual(removed.slice(0, 3), ['onload', 'onerror', 'loading']);

  // A front picture that has not arrived is not kept: the rear card loads its own.
  const loading = context.captureAlbumDetailsCoverStack(node({
    querySelector: selector => (selector === '.album-details-cover-stack__front'
      ? node({ querySelector: () => node({ complete: false, naturalWidth: 0 }) }) : null),
    querySelectorAll: () => [],
  }));
  assert.equal(loading.frontImage, null);
});
