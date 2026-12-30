const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// The cover a lookup notification shows is the cover its Look Up gallery marks with the green suggestion
// glow, also when a local cover is present and selected and the providers return the same art.
const root = path.join(__dirname, '..', '..');
const runtime = (name) => path.join(root, 'music_app', 'static', 'js', name);
const styles = (name) => path.join(root, 'music_app', 'static', 'css', name);

const dronesMatches = [
  { id: 'deezer-1800', source: 'deezer', art_kind: 'cover', url: 'https://images.example/drones-deezer.jpg', width: 1800, height: 1800 },
  { id: 'ytm-2400', source: 'youtube_music', art_kind: 'cover', url: 'https://images.example/drones-ytm.jpg', width: 2400, height: 2400 },
  { id: 'apple-2400', source: 'apple_music', art_kind: 'cover', url: 'https://images.example/drones-apple.jpg', width: 2400, height: 2400 },
  { id: 'booklet', source: 'discogs', art_kind: 'other', url: 'https://images.example/drones-booklet.jpg', width: 600, height: 285 },
];

async function openNotificationThenLookup(page, { bestCandidateId, snapshot, matches = dronesMatches, task = {}, coverCheck = null }) {
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.setContent(`<!doctype html><html><body>
    <button id="cover-lookup-drawer-button"></button>
    <span id="cover-lookup-drawer-badge"></span>
    <section id="cover-lookup-drawer"><button id="cover-lookup-drawer-clear"></button>
      <div id="cover-lookup-drawer-body"></div></section>
    <div class="cover-lookup-gallery" id="gallery" style="display:flex;flex-wrap:wrap;gap:24px;padding:24px"></div>
  </body></html>`);
  await page.addStyleTag({ path: styles('button-component.css') });
  await page.addStyleTag({ path: styles('runtime/cover-lookup-drawer-and-related.css') });
  await page.addStyleTag({ path: styles('runtime/cover-lookup-modal.css') });
  await page.evaluate(({ matches, bestCandidateId: best, task }) => {
    window.state = {
      coverLookup: {
        drawerOpen: true,
        modal: { pastedImages: [], localCovers: [], otherArt: [], album: null },
        tasks: [{
          id: 'drones-lookup', status: 'completed', artist: 'Muse', album: 'Drones', year: 2015,
          progress: 100, notification_action_taken: false, best_candidate_id: best, possible_matches: matches,
          search_generation: 'drones-search', candidate_updated_at: '2026-11-18T21:12:47.628306+00:00', ...task,
        }],
      },
    };
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;')
      .replaceAll('<', '&lt;').replaceAll('>', '&gt;');
    window.buildCoverUrl = (coverPath) => `/cover?path=${encodeURIComponent(coverPath)}`;
    window.formatCoverLookupTaskElapsedLabel = () => '';
  }, { matches, bestCandidateId, task });
  await page.addScriptTag({ path: runtime('button-component.js') });
  await page.addScriptTag({ path: runtime('runtime/alert-components.js') });
  await page.addScriptTag({ path: runtime('runtime/cover-lookup-modal-and-drawer.js') });

  return page.evaluate(({ snapshot: candidateSnapshot, coverCheck }) => {
    renderCoverLookupDrawer();
    const thumbnail = document.querySelector('#cover-lookup-drawer-body .cover-lookup-task-cover');
    const label = document.querySelector('#cover-lookup-drawer-body .cover-lookup-task-status-label');
    const labelIsWhole = label.scrollWidth <= label.clientWidth;
    const shownKey = new URL(thumbnail.getAttribute('data-gallery-cover-src'), 'http://component.test').searchParams.get('key');

    const task = state.coverLookup.tasks[0];
    const local = { candidate_cover_ref: 'C:/Fixture/Drones/cover.jpg', is_active: true, width: 1000, height: 1000 };
    Object.assign(state.coverLookup.modal, {
      taskId: task.id,
      album: { key: 'muse::drones', name: 'Drones', cover_ref: local.candidate_cover_ref, cover_selection_origin: 'automatic' },
      localCovers: [local], activeLocalSelectionRef: local.candidate_cover_ref,
      selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '', coverCheck,
    });
    applyCoverLookupCandidateSource(getCoverLookupCandidateSource(task, candidateSnapshot));
    document.getElementById('gallery').innerHTML = buildCoverLookupCard(local, 'local')
      + state.coverLookup.modal.possibleMatches.map((match) => buildCoverLookupCard(match, 'remote')).join('');
    const cards = [...document.querySelectorAll('#gallery [data-select-remote-cover]')].map((card) => {
      const style = getComputedStyle(card);
      return {
        id: card.getAttribute('data-select-remote-cover'),
        suggested: card.classList.contains('is-suggested'),
        animation: style.animationName,
        outline: style.outlineColor,
      };
    });
    const localCard = document.querySelector('#gallery .cover-lookup-art-card:not([data-select-remote-cover])');
    return {
      shownKey, labelIsWhole, cards, localSelected: Boolean(localCard?.classList.contains('is-active')),
      notification: document.querySelector('#cover-lookup-drawer-body .cover-lookup-task-card').innerText,
    };
  }, { snapshot, coverCheck });
}

const green = 'rgb(82, 215, 170)';

test('the lookup glows on the cover its notification shows while a local cover stays selected', async ({ page }) => {
  // The task names no best candidate (lookups stored before tasks carried one); the older snapshot does.
  const result = await openNotificationThenLookup(page, {
    bestCandidateId: '',
    snapshot: {
      search_generation: 'drones-search', status: 'completed', updated_at: '2026-11-18T21:12:47.039810+00:00',
      best_candidate_id: 'apple-2400', candidates: dronesMatches,
    },
  });

  expect(result.shownKey).toBe('deezer-1800');
  expect(result.localSelected).toBe(true);
  expect(result.cards.filter((card) => card.suggested).map((card) => card.id)).toEqual([result.shownKey]);
  const shown = result.cards.find((card) => card.id === result.shownKey);
  expect(shown.animation).toBe('cover-lookup-suggested-pulse');
  expect(shown.outline).toBe(green);
});

test('the lookup glows on the named best cover its notification shows among duplicate provider covers', async ({ page }) => {
  const result = await openNotificationThenLookup(page, { bestCandidateId: 'apple-2400', snapshot: null });

  expect(result.shownKey).toBe('apple-2400');
  expect(result.localSelected).toBe(true);
  expect(result.cards.filter((card) => card.suggested).map((card) => card.id)).toEqual(['apple-2400']);
  const shown = result.cards.find((card) => card.id === 'apple-2400');
  expect(shown.animation).toBe('cover-lookup-suggested-pulse');
  expect(shown.outline).toBe(green);
});

// The cover check's word on a cover the user chose: the notification names the problem, and Look Up marks the cover
// suggested in its place, which may be smaller than the wrong one.
for (const scheme of ['dark', 'light']) {
  for (const [device, width] of [['PC', 1280], ['phone', 390]]) {
    test(`a chosen cover that looks wrong is told and its smaller replacement glows (${scheme}, ${device})`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await page.emulateMedia({ colorScheme: scheme });
      const own = { ...dronesMatches[0], id: 'release:own', source: 'cover_art_archive', url: 'https://images.example/drones-own.jpg', width: 700, height: 700 };
      const result = await openNotificationThenLookup(page, {
        bestCandidateId: own.id, matches: [own],
        snapshot: {
          search_generation: 'drones-search', status: 'completed', updated_at: '2026-11-18T21:12:47.628306+00:00',
          best_candidate_id: own.id, candidates: [...dronesMatches, own],
        },
        task: { candidate_updated_at: undefined, current_cover_preview_url: '/cover?key=present-cover', result_kind: 'wrong-cover', message: 'It names another artist.', current_cover_width: 1000, current_cover_height: 1000 },
        coverCheck: { state: 'chosen', suggested_id: own.id, looks_wrong: 'It names another artist.' },
      });

      expect(result.notification).toContain('This cover looks wrong');
      expect(result.notification).toContain('Drones');
      expect(result.notification).toContain('Another cover is suggested');
      expect(result.notification).not.toContain('covers found');
      expect(result.labelIsWhole).toBe(true);
      // The picture beside "looks wrong" is the cover the album has now.
      expect(result.shownKey).toBe('present-cover');
      expect(result.localSelected).toBe(true);
      // Every cover found for the album is there, not only the one the notification names.
      expect(result.cards.map((card) => card.id)).toEqual(expect.arrayContaining(['deezer-1800', 'apple-2400', own.id]));
      const suggested = result.cards.filter((card) => card.suggested);
      expect(suggested.map((card) => [card.id, card.animation, card.outline])).toEqual([[own.id, 'cover-lookup-suggested-pulse', green]]);
    });
  }
}

// Cover Look Up opens on the suggested card, all of it clear of the header and the actions, from the notification as
// from the album. Without a suggestion it opens at the top: the reason, then LOCAL. One that arrives later is shown
// once, unless the user has scrolled.
const lookupModal = (() => {
  const primary = fs.readFileSync(path.join(root, 'music_app', 'templates', 'partials', 'primary-modals.html'), 'utf8');
  return primary.slice(primary.indexOf('  <div class="cover-lookup-modal" id="cover-lookup-modal"'),
    primary.indexOf('<div class="cover-lookup-delete-confirm-modal"')).replace(/{%[^]*?%}|{{[^]*?}}/g, '');
})();
const picture = '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="1000"><rect width="1000" height="1000" fill="#475"/></svg>';

for (const [device, width, height] of [['PC', 1280, 800], ['phone', 390, 844]]) {
  for (const [opening, { fromNotification = false, suggests = 'at once', scrolls = false }] of Object.entries({
    'on the suggested cover from the notification of a wrong cover': { fromNotification: true },
    'on the suggested cover from the album': {},
    'at the top without a suggestion': { suggests: 'never' },
    'at the top and shows a suggestion that arrives later': { suggests: 'later' },
    'at the top and leaves a user who scrolled in place': { suggests: 'later', scrolls: true },
  })) {
    test(`Cover Look Up opens ${opening} (${device})`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      const own = { ...dronesMatches[0], id: 'release:own', source: 'cover_art_archive', url: 'https://images.example/drones-own.jpg', width: 1200, height: 1200 };
      const album = { id: 41, album_id: 41, key: 'muse::drones', name: 'Drones', album_artist: 'Muse', year: 2015, cover_ref: 'present' };
      const task = {
        id: 'wrong', status: 'completed', result_kind: 'wrong-cover', message: 'It names another artist.', artist: 'Muse', album: 'Drones',
        album_payload: album, possible_matches: [own], best_candidate_id: own.id, search_generation: 'g', notification_action_taken: false,
      };
      const json = (route, body) => route.fulfill({ contentType: 'application/json', body: JSON.stringify(body) });
      await page.route('**/*', (route) => {
        const { pathname } = new URL(route.request().url());
        if (pathname === '/') return route.fulfill({ contentType: 'text/html', body: `<!doctype html><html><head><meta name="viewport" content="width=device-width"></head><body>${lookupModal}</body></html>` });
        if (pathname === '/utilities/cover-lookup/gallery') {
          return json(route, {
            ok: true, local_inventory_complete: true, local_inventory_available: true, other_art: [], task: suggests === 'at once' ? task : null,
            local_covers: [{ candidate_cover_ref: 'present', filename: 'cover.jpg', width: 1000, height: 1000, is_active: true }],
            candidate_snapshot: {
              search_generation: 'g', status: 'completed', revision: 1, updated_at: '2026-11-18T21:12:47.628306+00:00',
              best_candidate_id: suggests === 'at once' ? own.id : '', candidates: [...dronesMatches, own],
            },
            cover_check: { state: 'chosen', suggested_id: suggests === 'at once' ? own.id : '', looks_wrong: 'It names another artist.' },
          });
        }
        if (pathname.endsWith('/selected-covers')) return json(route, { ok: true, selected_covers: [], selected_covers_revision: 1 });
        if (route.request().resourceType() === 'image') return route.fulfill({ contentType: 'image/svg+xml', body: picture });
        return json(route, { ok: true, items: [] });
      });
      await page.goto('http://wrong-cover.test/');
      for (const file of ['runtime/base-layout.css', 'button-component.css', 'runtime/alert-components.css',
        'runtime/cover-lookup-modal.css', 'runtime/cover-lookup-drawer-and-related.css']) await page.addStyleTag({ path: styles(file) });
      await page.addScriptTag({ path: runtime('button-component.js') });
      await page.addScriptTag({ content: `
        window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;');
        window.buildCoverUrl = (ref) => '/cover?path=' + encodeURIComponent(ref);
        window.showToast = () => {};
        window.rememberConfirmedAlbumCoverSelection = () => {};
        window.buildTrackPathSignature = window.getAlbumPathSignature = (album) => String(album?.key || '');
        var state = { coverRefreshTokens: {}, coverLookup: { tasks: [], optimisticAlbumCovers: {}, modal: {
          pastedImages: [], manualImageAttachments: [], localCovers: [], otherArt: [], possibleMatches: [], album: null } } };` });
      for (const file of ['alert-components.js', 'modal-and-overlay-helpers.js', 'cover-lookup-notification-helpers.js',
        'cover-lookup-modal-and-drawer.js']) await page.addScriptTag({ path: runtime(`runtime/${file}`) });
      await page.evaluate(({ album, task, taskId }) => {
        state.coverLookup.tasks = taskId ? [task] : [];
        return openCoverLookupModal(album, taskId ? { taskId } : {});
      }, { album, task, taskId: fromNotification ? task.id : '' });

      const ownCard = page.locator('#cover-lookup-modal-body [data-select-remote-cover="release:own"]');
      await expect(ownCard).toHaveCount(1);
      const place = () => page.evaluate(() => {
        const body = document.getElementById('cover-lookup-modal-body');
        const card = body.querySelector('[data-select-remote-cover="release:own"]');
        const [area, box, reason, local] = [body, card, ...['.on-page-alert', '[data-select-local-cover]'].map((selector) => body.querySelector(selector))]
          .map((node) => node.getBoundingClientRect());
        const uncovered = [[box.left + 12, box.top + 12], [box.right - 12, box.top + 12], [box.left + 12, box.bottom - 12], [box.right - 12, box.bottom - 12]]
          .every(([x, y]) => card.contains(document.elementFromPoint(x, y)));
        return {
          scrollTop: Math.round(body.scrollTop),
          suggested: card.classList.contains('is-suggested'),
          whole: box.top >= area.top && box.bottom <= area.bottom && uncovered,
          topWhole: reason.top >= area.top && reason.bottom <= local.top && local.top < area.bottom,
        };
      });
      const renderAgain = () => page.evaluate(() => renderCoverLookupModal());
      if (suggests !== 'at once') {
        expect(await place()).toMatchObject({ scrollTop: 0, suggested: false, topWhole: true, whole: false });
        await renderAgain();
        expect(await place()).toMatchObject({ scrollTop: 0, topWhole: true });
        if (suggests === 'never') return;
        if (scrolls) await page.evaluate(() => { document.getElementById('cover-lookup-modal-body').scrollTop = 40; });
        await page.evaluate(() => { state.coverLookup.modal.suggestedRemoteId = 'release:own'; });
        await renderAgain();
      }
      const opened = await place();
      expect(opened.suggested).toBe(true);
      if (scrolls) {
        expect(opened.scrollTop).toBe(40);
        return;
      }
      expect(opened.whole).toBe(true);
      await expect.poll(() => ownCard.locator('img').first().evaluate((image) => image.complete && image.naturalWidth > 0)).toBe(true);
      // A later render, such as a poll's, leaves it there, and leaves a user who went back up there too.
      await renderAgain();
      expect(await place()).toEqual(opened);
      await page.evaluate(() => { document.getElementById('cover-lookup-modal-body').scrollTop = 0; });
      await renderAgain();
      expect(await place()).toMatchObject({ scrollTop: 0, topWhole: true });
    });
  }
}
