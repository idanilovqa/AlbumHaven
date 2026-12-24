const { test, expect } = require('./sdk');

// Recorded UI regressions (P9-COMPSDK-004), one case per entry of sdk/regressions.json. Each asserts what its fix
// restored and runs twice: on today's code, where it passes, and served the app's files with its bug back in, where
// it must fail on the entry's `failure` message. A crash or an unrelated failure never counts as a catch.
const catalog = require('./sdk/regressions.json');

function regression(title, run) {
  test(title, run);
  const entry = catalog.find(({ id }) => title.startsWith(`${id} `));
  test.describe(() => {
    test.use({ mountRegression: entry.id });
    test(`${entry.id} fails with its bug back in`, async ({ mount }) => {
      const views = [];
      const failure = await run({ mount: async (...args) => { views.push(await mount(...args)); return views.at(-1); } })
        .then(() => 'the test passed', error => String(error.message));
      // What else the bug breaks is not this test's subject.
      for (const view of views) await view.takeProblems();
      expect(failure).toContain(entry.failure);
    });
  });
}

const art = color => `/__component-sdk/art/${color}`;
const inside = (outer, inner) => inner.left >= outer.left - 0.5 && inner.right <= outer.right + 0.5
  && inner.top >= outer.top - 0.5 && inner.bottom <= outer.bottom + 0.5;
// Whether a click at the element's centre would hit it.
const paintedAtCentre = locator => locator.evaluate((element) => {
  const box = element.getBoundingClientRect();
  return box.width > 0 && element.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
});
const TRANSPARENT = /rgba\(\d+, \d+, \d+, 0\)|transparent/;

regression('HR-01 a dismissible alert keeps its close X inside it', async ({ mount }) => {
  const { page, root, geometry } = await mount('SmallAlert');
  await root.evaluate((element) => {
    element.innerHTML = window.buildSmallAlertHtml({ message: 'Cover Look Up was interrupted.', severity: 'warning', dismiss: { ariaLabel: 'Dismiss notice' } });
  });
  const alert = page.getByRole('status', { name: 'Cover Look Up was interrupted.' });
  const close = page.getByRole('button', { name: 'Dismiss notice' });
  expect(await paintedAtCentre(close), 'close X while the alert is collapsed').toBe(false);
  await page.keyboard.press('Tab');
  await expect(alert).toBeFocused();
  await expect.poll(async () => inside(await geometry.rect(alert), await geometry.rect(close)), { message: 'close X inside the expanded alert' }).toBe(true);
  await expect.poll(() => paintedAtCentre(close), { message: 'close X painted while the alert is expanded' }).toBe(true);
  await page.keyboard.press('Tab');
  await expect(close).toBeFocused();
});

regression('HR-02 an artist rail waiting for results has nothing to scroll', async ({ mount }) => {
  const { page, root } = await mount('NavigationTree', { backend: b => b.get('/api/account/appearance/selection-accent').json({}) });
  await root.evaluate((element) => {
    const items = Array.from({ length: 80 }, (_, index) => ({ label: `Artist ${index + 1}`, key: `artist:${index + 1}`, count: index + 1 }));
    element.innerHTML = `<nav aria-label="Artists" style="height:240px;overflow-y:auto"><div class="artist-list navigation-tree">${window.NavigationTree.renderItems(items)}</div></nav>`;
  });
  const rail = page.getByRole('navigation', { name: 'Artists' });
  const setPending = pending => rail.evaluate((element, value) => window.NavigationTree.setPending(element.querySelector('.navigation-tree'), value), pending);
  await rail.evaluate((element) => { element.scrollTop = 600; });
  await expect(page.getByRole('link', { name: /^Artist 1\b/ })).not.toBeInViewport();
  await setPending(true);
  expect(await rail.evaluate(element => ({ top: element.scrollTop, overflow: element.scrollHeight - element.clientHeight })),
    'the pending rail has no stale scroll height or position').toEqual({ top: 0, overflow: 0 });
  await setPending(false);
  await expect(page.getByRole('link', { name: /^Artist 1\b/ })).toBeInViewport();
});

regression('HR-03 a long track credit pans to its end', async ({ mount }) => {
  const { page, root } = await mount('AlbumTrackTable', { browserContext: { reducedMotion: 'no-preference' } });
  await root.evaluate((element) => {
    element.innerHTML = window.buildAlbumTrackTableHtml({ groups: [{ tracks: [
      { title: 'Track with guests', secondaryArtist: 'Featured guest artist and orchestra with a very long complete credit '.repeat(5).trim(), duration: '3:42' },
    ] }] });
    window.syncAlbumTrackCreditMotion(element);
  });
  const credit = page.locator('.album-track-table__secondary');
  await expect(credit).toHaveClass(/is-credit-overflowing/);
  // At the end of the pan the credit's last word lines up with the column's right edge.
  const boxes = await credit.evaluate(async (node) => {
    const [animation] = node.firstElementChild.getAnimations();
    if (!animation) return null;
    animation.pause();
    animation.currentTime = animation.effect.getComputedTiming().duration * 0.9;
    await new Promise(requestAnimationFrame);
    return { outer: node.getBoundingClientRect().toJSON(), inner: node.firstElementChild.getBoundingClientRect().toJSON() };
  });
  expect(boxes, 'the credit has a running pan').not.toBeNull();
  expect(boxes.inner.left).toBeLessThan(boxes.outer.left);
  expect(Math.abs(boxes.inner.right - boxes.outer.right)).toBeLessThanOrEqual(1);
});

regression('HR-04 a bare close button never fades its outline in from the text color', async ({ mount }) => {
  const { page, root } = await mount('ActionButton', { browserContext: { reducedMotion: 'no-preference' } });
  await root.evaluate((element) => {
    element.innerHTML = window.ButtonComponent.renderActionButton({ icon: 'close', presentation: 'bare', ariaLabel: 'Close notice' });
  });
  const close = page.getByRole('button', { name: 'Close notice' });
  // A focus transition starts from the unfocused color: transparent, never the icon's text color.
  expect(await close.evaluate(element => getComputedStyle(element).outlineColor), 'unfocused outline colour').toMatch(TRANSPARENT);
  await page.keyboard.press('Tab');
  await expect(close).toBeFocused();
});

regression('HR-05 credits that arrive after the rows move no row', async ({ mount }) => {
  const { page, root, geometry } = await mount('AlbumTrackTable');
  const tracks = [['one', 'feat. The Long Credit Orchestra'], ['two', 'feat. Kim'], ['three', null]];
  await root.evaluate((element, names) => {
    element.innerHTML = window.buildAlbumTrackTableHtml({ groups: [{ tracks: names.map(name => ({ path: `${name}.flac`, title: name, duration: '3:42' })) }] });
  }, tracks.map(([name]) => name));
  const rows = page.locator('[data-track-row-path]');
  await geometry.expectStableDuring(rows.last(), () => root.evaluate((element, credited) => {
    window.applyAlbumTrackRows(element, credited.map(([name, credit]) => ({ path: `${name}.flac`, title: name, secondary_artist: credit })));
  }, tracks));
  await expect(rows.first().locator('.album-track-table__secondary')).toHaveText('feat. The Long Credit Orchestra');
});

regression('HR-06 the phone\'s idle player label is centred beside Play', async ({ mount }) => {
  const { page, geometry } = await mount('CompactPlayer', { fixture: 'CompactPlayer/page', viewport: 'phone', allowedActions: ['library.media.read'] });
  await page.evaluate(() => updatePlayerUi());
  const label = page.locator('.player-elsewhere-label');
  await expect(label).toHaveText('Nothing is playing');
  const [text, play, player] = [await geometry.rect(label), await geometry.rect(page.locator('#player-play')), await geometry.rect(page.locator('.global-player'))];
  expect(text.right, 'the label stays clear of Play').toBeLessThanOrEqual(play.left);
  const free = (player.left + play.left) / 2;
  expect(Math.abs((text.left + text.right) / 2 - free), 'the label is centred beside Play').toBeLessThanOrEqual(8);
});

// Album Details with an album cover and a second artbox, drawn by its real renderer.
async function openAlbumDetails(mount, { mainCovers, secondCovers, backend }) {
  const view = await mount('AlbumArtbox', { fixture: 'AlbumArtbox/album-details', modules: ['js/runtime/bootstrap-event-handlers.js'], backend });
  await view.page.evaluate(({ main, second }) => {
    const cover = color => `/__component-sdk/art/${color}`;
    const album = {
      key: 'artist::album', name: 'Album', album_artist: 'Artist', cover_preview_url: cover(main[0]), selected_covers_loaded: true,
      selected_covers: main.map(color => ({ selection_id: color, image_url: cover(color), preview_url: cover(color) })),
      additional_artworks: second.map((color, index) => ({ slot: 1, position: index + 1, source_kind: 'local', cover_ref: color })),
      tracks: [{ path: 'one.flac', title: 'One', duration: '3:00' }],
    };
    state.modalReleases = [album];
    state.modalReleaseIndex = 0;
    document.getElementById('track-modal').hidden = false;
    renderTrackModalRelease(album);
  }, { main: mainCovers, second: secondCovers });
  const shown = '#track-modal-cover > .track-modal-cover-shell';
  return { ...view, main: view.page.locator(`${shown}:not(.track-modal-additional-artbox)`), second: view.page.locator(`${shown}.track-modal-additional-artbox`) };
}

regression('HR-07 every artbox shows its front art at one size', async ({ mount }) => {
  const { main, second, geometry } = await openAlbumDetails(mount, { mainCovers: ['teal'], secondCovers: ['red', 'green', 'blue'] });
  const size = async artbox => { const { width, height } = await geometry.rect(artbox.locator('.album-details-cover-stack__front .album-artbox, .album-artbox').first()); return { width, height }; };
  await expect(second.locator('.album-details-cover-stack')).toHaveCount(1);
  const front = await size(main);
  expect(front.width).toBeGreaterThan(100);
  expect(await size(second), 'both artboxes show the same front square').toEqual(front);
});

regression('HR-08 a cleared search shows the loose track it found', async ({ mount }) => {
  const { page } = await mount('AlbumTrackTable', {
    // The page also asks for its list; here the rows are already known, so that answer never comes.
    fixture: 'AlbumTrackTable/loose-tracks', backend: b => b.get('/library/loose-tracks').hold(),
  });
  await page.evaluate(() => {
    const tracks = Array.from({ length: 90 }, (_, index) => ({ path: `loose-${index}.flac`, filename: `loose-${index}.flac`, title: `Loose ${index}`, artist: 'Artist', duration: '3:00' }));
    window.showLooseTracks = (query) => {
      state.view = { ...state.view, query };
      const shown = query ? tracks.filter(track => track.title === query) : tracks;
      libraryNonAlbumHydrationCache = { tracks: shown, listKey: getLibraryLooseTracksListKey() };
      state.view.library_non_album_tracks = shown;
      openNonAlbumModal({ libraryWide: true, syncNavigation: false });
    };
    showLooseTracks('Loose 70');
  });
  const found = page.locator('[data-track-row-path="loose-70.flac"]');
  await expect(found).toBeVisible();
  await page.evaluate(() => showLooseTracks(''));
  await expect(page.locator('[data-track-row-path]')).toHaveCount(90);
  await expect(found, 'the found track is in view').toBeInViewport();
});

regression('HR-09 the phone navigation rail takes at most three quarters of the screen', async ({ mount }) => {
  const { page, geometry } = await mount('NavigationTree', { fixture: 'NavigationTree/rail', viewport: 'phone' });
  const { width } = await geometry.rect(page.locator('#shell-navigation-rail'));
  expect(width).toBeGreaterThan(200);
  expect(width, 'the rail is at most 75% of the screen').toBeLessThanOrEqual(page.viewportSize().width * 0.75);
});

regression('HR-10 a drawer redraw keeps keyboard focus on the notification', async ({ mount }) => {
  const { page } = await mount('ActionButton', { fixture: 'ActionButton/cover-lookup', modules: ['js/runtime/cover-lookup-modal-and-drawer.js'] });
  await page.evaluate(() => {
    state.coverLookup.tasks = Array.from({ length: 24 }, (_, index) => ({
      id: `task-${index}`, status: 'completed', progress: 100, artist: 'Artist', album: `Album ${index}`, album_payload: { album_artist: 'Artist', name: `Album ${index}` },
    }));
    state.coverLookup.drawerOpen = true;
    renderCoverLookupDrawer();
  });
  const opener = page.locator('[data-open-cover-lookup-task="task-3"]').first();
  await opener.focus();
  await page.evaluate(() => {
    state.coverLookup.tasks = state.coverLookup.tasks.map(task => (task.id === 'task-3' ? { ...task, album: 'Renamed album' } : task));
    renderCoverLookupDrawer();
  });
  await expect(opener).toContainText('Renamed album');
  await expect(opener, 'the notification keeps keyboard focus').toBeFocused();
});

// With its bug back in, the step redraws the whole column. Since b7081cc5c a redraw with unchanged covers draws
// nothing, so today the bug shows as a step that does not happen, before the album cover is looked at.
regression('HR-11 stepping the second artbox leaves the album cover alone', async ({ mount }) => {
  const { page, main, second } = await openAlbumDetails(mount, { mainCovers: ['teal'], secondCovers: ['red', 'green', 'blue'] });
  const picture = main.locator('img').first();
  await second.scrollIntoViewIfNeeded();
  await expect.poll(() => page.locator('#track-modal-cover img').evaluateAll(images => images.filter(image => !image.complete || !image.naturalWidth).map(image => image.src)),
    { message: 'every cover is drawn' }).toEqual([]);
  await picture.evaluate((element) => { window.albumCover = element; });
  await second.locator('[data-album-details-cover-step="1"]').click();
  await expect(second.locator('.album-details-cover-stack'), 'the second artbox steps').toHaveAttribute('data-album-details-cover-active-index', '1');
  expect(await picture.evaluate(element => element === window.albumCover && element.isConnected), 'the album cover keeps its picture').toBe(true);
  await expect(picture).toHaveAttribute('src', art('teal'));
});

regression('HR-12 a long press marks the pressed cover', async ({ mount }) => {
  const { page } = await mount('ActionButton', { fixture: 'ActionButton/cover-lookup', modules: ['js/runtime/cover-lookup-modal-and-drawer.js', 'js/runtime/bootstrap-event-handlers.js'] });
  await page.evaluate(() => {
    const candidates = ['red', 'green', 'blue'].map(color => ({ id: color, url: `/__component-sdk/art/${color}`, source: 'discogs', lookup_group: 'services' }));
    Object.assign(state.coverLookup.modal, { possibleMatches: candidates, album: null, orderedCoverSelections: [], candidateGeneration: 'search-1' });
    const overlay = document.getElementById('cover-lookup-modal');
    overlay.hidden = false;
    replaceCoverLookupModalMarkup(document.getElementById('cover-lookup-modal-body'),
      `<section class="cover-lookup-section cover-lookup-results"><div class="cover-lookup-gallery">${candidates.map(candidate => buildCoverLookupCard(candidate, 'remote', true)).join('')}</div></section>`);
    bindCoverLookupOrderedSelectionHold(overlay);
  });
  const card = color => page.locator(`[data-select-remote-cover="${color}"]`);
  const press = async (color, holdMs = 0) => {
    const box = await card(color).boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 3);
    await page.mouse.down();
    if (holdMs) await page.waitForTimeout(holdMs);
    await page.mouse.up();
  };
  const marked = () => page.locator('.cover-lookup-art-card.is-active').evaluateAll(cards => cards.map(item => item.getAttribute('data-select-remote-cover')));
  await press('red');
  await press('red', 800);
  await press('red');
  await press('blue', 800);
  await expect.poll(marked, { message: 'the pressed cover is the one checkmark' }).toEqual(['blue']);
});

regression('HR-13 a cover save\'s answer keeps the second artbox', async ({ mount }) => {
  const { page, main, second } = await openAlbumDetails(mount, { mainCovers: ['teal'], secondCovers: ['red', 'green', 'blue'] });
  await expect(second).toHaveCount(1);
  // The save's answer names the album's new cover and, for some releases, carries neither its key nor its other art.
  await page.evaluate((cover) => {
    const saved = { key: 'album', name: 'Album', album_artist: 'Artist', cover_preview_url: cover, tracks: [{ path: 'one.flac', title: 'One' }] };
    refreshCoverLookupAlbumArtwork(state.modalReleases[0], [saved], {});
  }, art('purple'));
  await expect(page.locator('#track-modal')).toBeVisible();
  await expect(main).toHaveCount(1);
  await expect(second, 'the second artbox stays after the save').toHaveCount(1);
});
