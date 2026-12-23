const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Owner rules 2026-12-09 for the first artbox's Cover Look Up: a long press numbers a cover or, with no other number
// left, makes it the one checkmark; a click is never lost or turned into a long press, even on a busy main thread.
const root = path.join(__dirname, '..', '..');
const CHECKMARK = '✓';

async function loadCoverLookupGallery(page, ids) {
  await page.setContent(`<!doctype html><html><body style="margin:0">
    <section id="cover-lookup-modal"><div id="cover-lookup-modal-body" style="width:460px"></div></section>
  </body></html>`);
  for (const file of ['runtime/base-layout.css', 'runtime/cover-lookup-modal.css', 'runtime/cover-lookup-drawer-and-related.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ content: `
    var state = { coverLookup: { tasks: [], modal: {
      possibleMatches: [], album: null, orderedCoverSelections: [], candidateGeneration: 'search-1',
    } } };
    function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'); }
  ` });
  await page.addScriptTag({ path: path.join(root, 'music_app/static/js/runtime/cover-lookup-modal-and-drawer.js') });
  await page.evaluate((candidateIds) => {
    // The utility click handler's order: a long press's own click first, then the card's selection.
    document.addEventListener('click', (event) => {
      const card = event.target.closest('[data-cover-selection-key]');
      if (card && consumeCoverLookupHeldSelectionClick(card)) return;
      const remote = event.target.closest('[data-select-remote-cover]');
      if (remote) selectRemoteCoverFromLookup(remote.getAttribute('data-select-remote-cover'));
    });
    const candidates = candidateIds.map((id) => ({
      id, url: `https://images.example/${id}.jpg`, source: 'discogs', lookup_group: 'services',
    }));
    state.coverLookup.modal.possibleMatches = candidates;
    replaceCoverLookupModalMarkup(document.getElementById('cover-lookup-modal-body'), `
      <section class="cover-lookup-section cover-lookup-results">
        <div class="cover-lookup-gallery" style="display:grid;grid-template-columns:repeat(4,110px)">
          ${candidates.map((candidate) => buildCoverLookupCard(candidate, 'remote', true)).join('')}
        </div>
      </section>`);
    bindCoverLookupOrderedSelectionHold(document.getElementById('cover-lookup-modal'));
  }, ids);
  return Object.fromEntries(ids.map((id) => [id, page.locator(`[data-select-remote-cover="${id}"]`)]));
}

async function press(page, card, { holdMs = 0 } = {}) {
  const box = await card.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 3);
  await page.mouse.down();
  if (holdMs) await page.waitForTimeout(holdMs);
  await page.mouse.up();
}

const selection = (page) => page.evaluate(() => ({
  numbered: Boolean(state.coverLookup.modal.orderedSelectionMode),
  keys: state.coverLookup.modal.orderedCoverSelections.map((entry) => entry.key),
  active: Array.from(document.querySelectorAll('.cover-lookup-art-card.is-active'), (card) => [
    card.getAttribute('data-select-remote-cover'),
    card.querySelector('.cover-lookup-art-check')?.textContent || '',
  ]),
}));

test('long-pressing the only number left checkmarks that cover, never the first card', async ({ page }) => {
  const cards = await loadCoverLookupGallery(page, ['first', 'second', 'third', 'fourth']);
  await press(page, cards.third);
  await press(page, cards.third, { holdMs: 800 });
  await press(page, cards.first);
  expect(await selection(page)).toEqual({
    numbered: true, keys: ['remote:third', 'remote:first'], active: [['first', '2'], ['third', '1']],
  });
  await press(page, cards.first);
  await press(page, cards.third, { holdMs: 800 });
  expect(await selection(page)).toEqual({ numbered: false, keys: ['remote:third'], active: [['third', CHECKMARK]] });
  expect(await page.evaluate(() => state.coverLookup.modal.selectedRemoteId)).toBe('third');
});

test('every long-press rule, on the first card too', async ({ page }) => {
  const cards = await loadCoverLookupGallery(page, ['first', 'second', 'third']);
  // No cover selected: the pressed cover is #1.
  await press(page, cards.first, { holdMs: 800 });
  expect(await selection(page)).toEqual({ numbered: true, keys: ['remote:first'], active: [['first', '1']] });
  // Only the pressed cover numbered: it is the checkmark.
  await press(page, cards.first, { holdMs: 800 });
  expect(await selection(page)).toEqual({ numbered: false, keys: ['remote:first'], active: [['first', CHECKMARK]] });
  // Its own checkmark: it is #1 again.
  await press(page, cards.first, { holdMs: 800 });
  expect(await selection(page)).toEqual({ numbered: true, keys: ['remote:first'], active: [['first', '1']] });
  // No number left: the pressed cover is the checkmark.
  await press(page, cards.first);
  expect(await selection(page)).toEqual({ numbered: true, keys: [], active: [] });
  await press(page, cards.second, { holdMs: 800 });
  expect(await selection(page)).toEqual({ numbered: false, keys: ['remote:second'], active: [['second', CHECKMARK]] });
  // Another cover's checkmark: the pressed cover is #1 alone.
  await press(page, cards.third, { holdMs: 800 });
  expect(await selection(page)).toEqual({ numbered: true, keys: ['remote:third'], active: [['third', '1']] });
});

// Owner report 2026-12-09 ("clicking into another cover does not select it from the first try"): a long press
// released outside its card makes no click on the card, so nothing may be left waiting to swallow the next one.
test('a long press released outside its card leaves the next click on that card acting', async ({ page }) => {
  const cards = await loadCoverLookupGallery(page, ['first', 'second', 'third']);
  await press(page, cards.second);
  expect(await selection(page)).toEqual({ numbered: false, keys: ['remote:second'], active: [['second', CHECKMARK]] });

  const box = await cards.second.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 3);
  await page.mouse.down();
  await expect(cards.second.locator('.cover-lookup-art-check')).toHaveText('1');
  await page.mouse.move(box.x + box.width / 2, box.y + box.height + 120, { steps: 5 });
  await page.mouse.up();
  expect(await selection(page)).toEqual({ numbered: true, keys: ['remote:second'], active: [['second', '1']] });

  // One click on that card acts: it unselects #1.
  await press(page, cards.second);
  expect(await selection(page)).toEqual({ numbered: true, keys: [], active: [] });
});

// A hardware event's timeStamp is when the hand acted, not when the busy page got to it. Chromium stamps input
// injected by Playwright when the renderer takes it, so these cases build the events in the page: an event's
// timeStamp is the moment it was created, and it is dispatched once the page is free again.
function pressWhileBusy(page, id, { releaseAfterMs, busyMs, dispatchAtMs }) {
  return page.evaluate(({ candidateId, release, busy, dispatchAt }) => new Promise((resolve) => {
    const card = document.querySelector(`[data-select-remote-cover="${candidateId}"]`);
    const box = card.getBoundingClientRect();
    const init = {
      bubbles: true, cancelable: true, button: 0, isPrimary: true, pointerId: 7,
      clientX: box.x + box.width / 2, clientY: box.y + box.height / 3,
    };
    const pressedAt = performance.now();
    card.dispatchEvent(new PointerEvent('pointerdown', init));
    let up = null;
    setTimeout(() => {
      while (performance.now() < pressedAt + busy) {
        if (!up && performance.now() >= pressedAt + release) up = new PointerEvent('pointerup', init);
      }
    }, 0);
    setTimeout(() => {
      card.dispatchEvent(up);
      card.dispatchEvent(new MouseEvent('click', init));
      resolve();
    }, dispatchAt);
  }), { candidateId: id, release: releaseAfterMs, busy: busyMs, dispatchAt: dispatchAtMs });
}

// Owner report 2026-12-09: under CPU load a click sometimes took several tries. The hold timer ran before the quick
// release was handled, so the click became a long press and its click was swallowed.
test('a quick click handled after a busy main thread is still a click', async ({ page }) => {
  const cards = await loadCoverLookupGallery(page, ['first', 'second', 'third']);
  await press(page, cards.second);
  // Released after 50 ms; the page is busy for 900 ms, and the hold timer runs before the release is handled.
  await pressWhileBusy(page, 'third', { releaseAfterMs: 50, busyMs: 900, dispatchAtMs: 700 });
  expect(await selection(page)).toEqual({ numbered: false, keys: ['remote:third'], active: [['third', CHECKMARK]] });
});

test('a quick click on the checkmarked cover handled after a busy main thread unticks it', async ({ page }) => {
  const cards = await loadCoverLookupGallery(page, ['first', 'second', 'third']);
  await press(page, cards.second);
  await pressWhileBusy(page, 'second', { releaseAfterMs: 50, busyMs: 900, dispatchAtMs: 700 });
  expect(await selection(page)).toEqual({ numbered: false, keys: [], active: [] });
});

test('a long press whose hold timer a busy main thread starved still numbers the cover', async ({ page }) => {
  const cards = await loadCoverLookupGallery(page, ['first', 'second', 'third']);
  await press(page, cards.second);
  // Released after 700 ms, handled before the starved hold timer runs.
  await pressWhileBusy(page, 'third', { releaseAfterMs: 700, busyMs: 900, dispatchAtMs: 0 });
  expect(await selection(page)).toEqual({ numbered: true, keys: ['remote:third'], active: [['third', '1']] });
});
