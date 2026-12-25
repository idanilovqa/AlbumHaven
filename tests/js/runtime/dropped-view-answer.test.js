const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const { createGalleryRefreshContext, useRealViewUrls } = require('../helpers/gallery-refresh-context');

// A tree click's view answer is dropped when a cover or a tag edit changed the page while it loaded
// (gallery-refresh-and-status.js: "A response dispatched before a tag edit must not replace its optimistic view").
// The dropped answer is right to drop; what the person is left with is not: the artist they clicked is marked in
// the tree and named in the address, and the gallery is the one they left, or an empty one. Nothing asks again.
//
// The clicked view is asked once more, for the page as it is now. Where that is not possible (a tag edit still being
// saved, a second drop, a tag save that takes the view while it loads) the page the person left is put back, so
// tree, address and gallery always agree and the page's own refreshes are not held.

const runtimeDir = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');
const TREE = [{ artist: 'Neal Morse', count: 1 }, { artist: 'Broadcast', count: 1 }, { artist: 'Stereolab', count: 1 }];
const albumsOf = (artist, key = `${artist}-album`) => [{ artist, albums: [{ key, name: key }] }];
const answerFor = (artist, key) => ({
  query: '', selected_artist: artist, all_artists_active: false, related_artists: [],
  primary_artist_groups: albumsOf(artist, key), family_artist_groups: [], artist_groups: albumsOf(artist, key),
  artist_count: 1, album_count: 1, payload_tier: 'full',
});
const ALL_ARTISTS = {
  query: '', selected_artist: '', all_artists_active: true, related_artists: [],
  primary_artist_groups: [], family_artist_groups: [], artist_groups: albumsOf('Neal Morse'),
  artists_sidebar: TREE, show_all_artists_sidebar_link: true, artist_count: 3, album_count: 1, payload_tier: 'full',
};
// An artist shown with its family: a click on an artist outside it empties the gallery for the load.
const FAMILY_ARTIST = {
  ...ALL_ARTISTS, selected_artist: 'Neal Morse', all_artists_active: false, related_artists: ['The Neal Morse Band'],
  primary_artist_groups: albumsOf('Neal Morse'), family_artist_groups: albumsOf('The Neal Morse Band'),
  artist_groups: [...albumsOf('Neal Morse'), ...albumsOf('The Neal Morse Band')],
};

// The real click handler, view apply and refresh runtime on one page state; each request waits for its answer.
function openGallery(shownView) {
  const fixture = createGalleryRefreshContext();
  const { context } = fixture;
  useRealViewUrls(context);
  context.state.gallery = {
    mainGalleryVisibleCategories: ['main_library', 'hoard', 'new_arrivals'],
    reusableSelectedArtistBrowseViews: {},
    reusableSelectedArtistBrowseViewOrder: [],
  };
  context.appBootstrap = { getInitialView: () => ({}), getBootstrap: () => ({}) };
  for (const name of ['response-state-helpers.js', 'bootstrap-gallery-event-handlers.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtimeDir, name), 'utf8'), context, { filename: path.join(runtimeDir, name) });
  }
  const address = [];
  Object.assign(context, {
    hideVersionContextMenu() {},
    closeArtistsDrawer() {},
    resetGalleryMainStateForPrimaryArtist: mainState => ({ ...mainState }),
    // The tree lists the pinned copy while there is one, the view's own tree otherwise.
    resolveSidebarArtists: (view, override) => override || view.artists_sidebar || [],
    pushBrowserViewState(view) { address.push(String(view?.selected_artist || '')); },
    replaceBrowserViewState(view) { address.push(String(view?.selected_artist || '')); },
  });
  context.state.view = { ...context.state.view, ...JSON.parse(JSON.stringify(shownView)) };
  address.push(String(shownView.selected_artist || ''));

  const rows = new Map();
  const sidebarList = {
    albumHavenSidebarArtistsSource: context.state.view.artists_sidebar,
    albumHavenSidebarShowAllArtists: true,
    albumHavenActiveSidebarLink: null,
  };
  const row = (artist) => {
    if (!rows.has(artist)) {
      rows.set(artist, {
        classList: { add() {}, remove() {} },
        getAttribute: name => (name === 'data-sidebar-artist' ? artist : null),
        setAttribute() {},
        removeAttribute() {},
        closest: selector => (selector === '#sidebar-list' ? sidebarList : null),
      });
    }
    return rows.get(artist);
  };
  const settle = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise(setImmediate); };
  return {
    ...fixture,
    settle,
    clickArtist(artist) {
      return context.handleSidebarArtistSelectionClick({
        target: { closest: selector => (selector === '[data-sidebar-artist]' ? row(artist) : null) },
        preventDefault() {},
      });
    },
    artistRequests: () => fixture.pendingRequests.map(request => (
      new URL(request.url, 'http://localhost').searchParams.get('artist'))),
    // What the person has in front of them once the page is still.
    seen() {
      const view = context.state.view;
      return {
        // The tree marks the pending choice while there is one, the view's artist otherwise (renderSidebar).
        treeRow: String(context.state.ui.pendingSidebarSelectedArtist || view.selected_artist || ''),
        address: address.at(-1),
        galleryArtist: String(view.selected_artist || ''),
        galleryAlbums: Array.from(view.artist_groups || []).flatMap(group => Array.from(group.albums || [], album => album.key)),
        loading: Boolean(context.state.busy || context.state.ui.pendingViewTransition),
        // While true, the page's own refreshes after a scan, a cover run or a save are held back.
        refreshesHeld: context.hasPendingSidebarNavigation(),
      };
    },
  };
}

const BROADCAST_SHOWN = {
  treeRow: 'Broadcast',
  address: 'Broadcast',
  galleryArtist: 'Broadcast',
  galleryAlbums: ['Broadcast-album'],
  loading: false,
  refreshesHeld: false,
};

const ALL_ARTISTS_SHOWN = {
  ...BROADCAST_SHOWN, treeRow: '', address: '', galleryArtist: '', galleryAlbums: ['Neal Morse-album'],
};
const FAMILY_SHOWN = {
  ...BROADCAST_SHOWN, treeRow: 'Neal Morse', address: 'Neal Morse', galleryArtist: 'Neal Morse',
  galleryAlbums: ['Neal Morse-album', 'The Neal Morse Band-album'],
};

// The page changes under the load: a cover is published or a tag edit shown before the answer arrives.
const moveRevision = (context, revision) => {
  context.state.ui[revision] = Number(context.state.ui[revision] || 0) + 1;
};

// Answers the click's first request after the page changed, then every request asked again, as the server would.
async function dropFirstAnswer(gallery, artist, revision = 'albumCoverMutationRevision') {
  moveRevision(gallery.context, revision);
  gallery.pendingRequests[0].resolveWith(answerFor(artist, `${artist}-before-change`));
  await gallery.settle();
  for (let index = 1; index < gallery.pendingRequests.length && index < 6; index += 1) {
    gallery.pendingRequests[index].resolveWith(answerFor(artist));
    await gallery.settle();
  }
}

test('a tree click answered normally shows the clicked artist in the tree, the address and the gallery', async () => {
  const gallery = openGallery(ALL_ARTISTS);
  gallery.clickArtist('Broadcast');
  gallery.pendingRequests[0].resolveWith(answerFor('Broadcast'));
  await gallery.settle();

  assert.deepEqual(gallery.seen(), BROADCAST_SHOWN);
  assert.deepEqual(gallery.artistRequests(), ['Broadcast']);
});

for (const revision of ['albumCoverMutationRevision', 'tagEditOptimisticMutationRevision']) {
  test(`from All Artists, a clicked artist whose answer is dropped for ${revision} is asked once more and shown`, async () => {
    const gallery = openGallery(ALL_ARTISTS);
    gallery.clickArtist('Broadcast');
    await dropFirstAnswer(gallery, 'Broadcast', revision);

    assert.deepEqual(gallery.seen(), BROADCAST_SHOWN);
    assert.deepEqual(gallery.artistRequests(), ['Broadcast', 'Broadcast']);
  });
}

test('from an artist with a family, an unrelated clicked artist whose answer is dropped is asked once more and shown', async () => {
  const gallery = openGallery(FAMILY_ARTIST);
  gallery.clickArtist('Broadcast');
  await dropFirstAnswer(gallery, 'Broadcast');

  assert.deepEqual(gallery.seen(), BROADCAST_SHOWN);
  assert.deepEqual(gallery.artistRequests(), ['Broadcast', 'Broadcast']);
});

test('the answer sent before the page changed is never shown, whatever is asked afterwards', async () => {
  for (const shownView of [ALL_ARTISTS, FAMILY_ARTIST]) {
    const gallery = openGallery(shownView);
    gallery.clickArtist('Broadcast');
    await dropFirstAnswer(gallery, 'Broadcast');

    assert.equal(gallery.seen().galleryAlbums.includes('Broadcast-before-change'), false);
  }
});

test('a click overtaken by a newer click is not asked again, with or without a page change between them', async () => {
  for (const changeBetweenClicks of [false, true]) {
    const gallery = openGallery(ALL_ARTISTS);
    gallery.clickArtist('Broadcast');
    if (changeBetweenClicks) moveRevision(gallery.context, 'albumCoverMutationRevision');
    gallery.clickArtist('Stereolab');
    await gallery.settle();
    gallery.pendingRequests[1].resolveWith(answerFor('Stereolab'));
    await gallery.settle();

    assert.deepEqual(gallery.artistRequests(), ['Broadcast', 'Stereolab']);
    assert.equal(gallery.pendingRequests[0].options.signal.aborted, true);
    assert.deepEqual(gallery.seen(), {
      ...BROADCAST_SHOWN, treeRow: 'Stereolab', address: 'Stereolab', galleryArtist: 'Stereolab', galleryAlbums: ['Stereolab-album'],
    });
  }
});

test('a page that changes again while the clicked view is asked once more is not asked a third time', async () => {
  const gallery = openGallery(ALL_ARTISTS);
  gallery.clickArtist('Broadcast');
  moveRevision(gallery.context, 'albumCoverMutationRevision');
  gallery.pendingRequests[0].resolveWith(answerFor('Broadcast', 'Broadcast-before-change'));
  await gallery.settle();
  for (let index = 1; index < gallery.pendingRequests.length && index < 6; index += 1) {
    moveRevision(gallery.context, 'albumCoverMutationRevision');
    gallery.pendingRequests[index].resolveWith(answerFor('Broadcast', 'Broadcast-before-second-change'));
    await gallery.settle();
  }

  assert.ok(gallery.pendingRequests.length <= 2, `asked ${gallery.pendingRequests.length} times`);
  assert.equal(gallery.seen().loading, false);
  assert.equal(gallery.seen().galleryAlbums.some(key => key.startsWith('Broadcast-before')), false);
  // Neither answer can be shown, so the page the person left is the whole page again.
  assert.deepEqual(gallery.artistRequests(), ['Broadcast', 'Broadcast']);
  assert.deepEqual(gallery.seen(), ALL_ARTISTS_SHOWN);
  assert.equal(gallery.calls.showToast.length, 0);
});

test('from an artist with a family, a clicked artist dropped twice puts back the family the person left', async () => {
  const gallery = openGallery(FAMILY_ARTIST);
  gallery.clickArtist('Broadcast');
  moveRevision(gallery.context, 'albumCoverMutationRevision');
  gallery.pendingRequests[0].resolveWith(answerFor('Broadcast', 'Broadcast-before-change'));
  await gallery.settle();
  moveRevision(gallery.context, 'albumCoverMutationRevision');
  gallery.pendingRequests[1].resolveWith(answerFor('Broadcast', 'Broadcast-before-second-change'));
  await gallery.settle();

  assert.deepEqual(gallery.artistRequests(), ['Broadcast', 'Broadcast']);
  assert.deepEqual(gallery.seen(), FAMILY_SHOWN);
});

test('a clicked artist that fails to load when asked once more puts back the page it left and says so', async () => {
  const gallery = openGallery(FAMILY_ARTIST);
  gallery.clickArtist('Broadcast');
  moveRevision(gallery.context, 'albumCoverMutationRevision');
  gallery.pendingRequests[0].resolveWith(answerFor('Broadcast', 'Broadcast-before-change'));
  await gallery.settle();
  gallery.pendingRequests[1].rejectWith(new Error('The server answered with an error.'));
  await gallery.settle();

  assert.deepEqual(gallery.seen(), FAMILY_SHOWN);
  assert.deepEqual(gallery.calls.showToast.map(toast => toast.message), ['This artist could not be loaded. Try again.']);
});

test('a clicked artist dropped over a tag edit still being saved is not asked again', async () => {
  const gallery = openGallery(ALL_ARTISTS);
  gallery.context.hasPendingTagEditViewMutations = () => true;
  gallery.clickArtist('Broadcast');
  await dropFirstAnswer(gallery, 'Broadcast', 'tagEditOptimisticMutationRevision');

  assert.deepEqual(gallery.artistRequests(), ['Broadcast']);
  assert.equal(gallery.seen().galleryAlbums.includes('Broadcast-before-change'), false);
  assert.deepEqual(gallery.seen(), ALL_ARTISTS_SHOWN);
  assert.equal(gallery.calls.showToast.length, 0);
});

test('a refresh of the view on screen that is dropped is not asked again', async () => {
  for (const options of [{}, { preserveScroll: true, backgroundRefresh: true }]) {
    const gallery = openGallery({ ...ALL_ARTISTS, ...answerFor('Broadcast') });
    const refresh = gallery.context.fetchAndRender('/view-data?surface=albums&artist=Broadcast', false, options);
    await dropFirstAnswer(gallery, 'Broadcast');

    assert.equal(await refresh, false);
    assert.equal(gallery.pendingRequests.length, 1);
    assert.deepEqual(gallery.seen(), BROADCAST_SHOWN);
  }
});

// A tag save claims the view when it is submitted (claimLocalViewStateNavigation, tag-editor-and-optimistic-
// updates.js): the click's request is aborted, not answered and dropped. The save's edit is shown at once, and
// when the save is done it asks again for the view on screen (utility-list-builders.js, saveTaskRefreshView).
function submitTagSave(gallery) {
  // The claim as the save's submit makes it (held to the source by the last test of this file).
  gallery.context.claimLocalViewStateNavigation({ restoreInterruptedNavigation: true });
  moveRevision(gallery.context, 'tagEditOptimisticMutationRevision');
}

async function saveTagsDuringLoad(gallery) {
  const { context } = gallery;
  submitTagSave(gallery);
  await gallery.settle();
  const before = gallery.pendingRequests.length;
  // The save task waits for a request in flight, then refreshes the view the page shows, without a history entry.
  const refresh = context.fetchAndRender(context.buildApiUrl(context.viewForSearchRefresh(context.state.view)), false, {
    preserveScroll: true,
  });
  await gallery.settle();
  for (let index = before; index < gallery.pendingRequests.length && index < before + 4; index += 1) {
    const artist = new URL(gallery.pendingRequests[index].url, 'http://localhost').searchParams.get('artist') || '';
    gallery.pendingRequests[index].resolveWith(artist ? answerFor(artist) : JSON.parse(JSON.stringify(ALL_ARTISTS)));
    await gallery.settle();
  }
  await refresh;
  await gallery.settle();
}

for (const [name, shownView] of [['All Artists', ALL_ARTISTS], ['an artist with a family', FAMILY_ARTIST]]) {
  test(`from ${name}, a clicked artist whose request a tag save aborts leaves tree, address and gallery agreeing`, async () => {
    const gallery = openGallery(shownView);
    gallery.clickArtist('Broadcast');
    await saveTagsDuringLoad(gallery);

    const seen = gallery.seen();
    assert.equal(gallery.pendingRequests[0].options.signal.aborted, true, 'the save aborted the click');
    // Either artist is a whole page; a mix of two is not.
    assert.deepEqual(
      { treeRow: seen.treeRow, address: seen.address, loading: seen.loading, refreshesHeld: seen.refreshesHeld },
      { treeRow: seen.galleryArtist, address: seen.galleryArtist, loading: false, refreshesHeld: false },
      JSON.stringify(seen),
    );
    assert.deepEqual(seen.galleryAlbums, seen.galleryArtist ? [`${seen.galleryArtist}-album`] : ['Neal Morse-album']);
  });

  // The save refreshes the view only while it still holds the edited album or the save still owns the view, so
  // the page must already agree when the save takes it, whether or not a refresh follows.
  test(`from ${name}, a tag save that takes the view while a clicked artist loads puts back the page on screen at once`, async () => {
    const gallery = openGallery(shownView);
    gallery.clickArtist('Broadcast');
    assert.equal(gallery.seen().loading, true);
    submitTagSave(gallery);

    const loaderDraws = gallery.calls.renderLibraryLoader.length;
    // The aborted request is still unwinding; everything the person sees is already the page on screen.
    assert.deepEqual(
      { ...gallery.seen(), loading: false },
      shownView === ALL_ARTISTS ? ALL_ARTISTS_SHOWN : FAMILY_SHOWN,
    );
    assert.equal(gallery.context.state.ui.pendingViewTransition, false);
    await gallery.settle();
    assert.deepEqual(gallery.seen(), shownView === ALL_ARTISTS ? ALL_ARTISTS_SHOWN : FAMILY_SHOWN);
    assert.deepEqual(gallery.artistRequests(), ['Broadcast']);
    assert.equal(gallery.pendingRequests[0].options.signal.aborted, true);
    assert.equal(gallery.calls.showToast.length, 0);
    assert.equal(gallery.calls.renderLibraryLoader.length, loaderDraws, 'nothing is drawn again after the claim');
  });
}

test('a view taken while a transition is pending has its loading state taken off the page in the same step', async () => {
  for (const restoreInterruptedNavigation of [false, true]) {
    const gallery = openGallery(ALL_ARTISTS);
    gallery.clickArtist('Broadcast');
    assert.equal(gallery.calls.renderLibraryLoader.at(-1).transition_in_progress, true);
    const draws = gallery.calls.renderLibraryLoader.length;

    gallery.context.claimLocalViewStateNavigation({ restoreInterruptedNavigation });

    assert.equal(gallery.context.state.ui.pendingViewTransition, false);
    assert.equal(gallery.calls.renderLibraryLoader.length, draws + 1, 'the loader is drawn once, without the transition');
    // It is drawn from the library's status, which names no transition.
    assert.notEqual(gallery.calls.renderLibraryLoader.at(-1)?.transition_in_progress, true);
  }
  // No transition pending: nothing is drawn.
  const idle = openGallery(ALL_ARTISTS);
  idle.context.claimLocalViewStateNavigation();
  assert.equal(idle.calls.renderLibraryLoader.length, 0);
});

test('a newer navigation that takes the view does not put back the page of the click it replaces', async () => {
  const gallery = openGallery(ALL_ARTISTS);
  gallery.clickArtist('Broadcast');
  gallery.context.claimLocalViewStateNavigation();
  await gallery.settle();

  // The claimant brings its own tree row and address; the click's are left for it to replace.
  assert.equal(gallery.seen().treeRow, 'Broadcast');
  assert.equal(gallery.seen().address, 'Broadcast');
});

test('a click aborted by a newer click is not asked again once the newer one is shown', async () => {
  const gallery = openGallery(ALL_ARTISTS);
  gallery.clickArtist('Broadcast');
  gallery.clickArtist('Stereolab');
  await gallery.settle();
  assert.equal(gallery.pendingRequests[0].options.signal.aborted, true);
  gallery.pendingRequests[1].resolveWith(answerFor('Stereolab'));
  await gallery.settle();
  // A page change after the newer view is shown reopens nothing.
  moveRevision(gallery.context, 'albumCoverMutationRevision');
  await gallery.settle();

  assert.deepEqual(gallery.artistRequests(), ['Broadcast', 'Stereolab']);
  assert.deepEqual(gallery.seen(), {
    ...BROADCAST_SHOWN, treeRow: 'Stereolab', address: 'Stereolab', galleryArtist: 'Stereolab', galleryAlbums: ['Stereolab-album'],
  });
});

// A CUE-sheet edit is shown without taking the view: the page is drawn again from the edited albums while the
// click's request is still out, and its answer is then dropped over the edit still being saved.
function showEditWhileLoading(gallery, editedGroups) {
  const { context } = gallery;
  context.hasPendingTagEditViewMutations = () => true;
  moveRevision(context, 'tagEditOptimisticMutationRevision');
  context.mergeViewPayload(editedGroups ? { artist_groups: editedGroups } : {}, { trackSidebarReveal: false });
}

test('from All Artists, a clicked artist dropped over an edit shown during the load keeps the edited page', async () => {
  const gallery = openGallery(ALL_ARTISTS);
  gallery.clickArtist('Broadcast');
  showEditWhileLoading(gallery, albumsOf('Neal Morse', 'Neal Morse-album-edited'));
  gallery.pendingRequests[0].resolveWith(answerFor('Broadcast', 'Broadcast-before-change'));
  await gallery.settle();

  assert.deepEqual(gallery.artistRequests(), ['Broadcast']);
  // The page on screen, with the edit, is the whole page: the tree and the address name it, not the click.
  assert.deepEqual(gallery.seen(), { ...ALL_ARTISTS_SHOWN, galleryAlbums: ['Neal Morse-album-edited'] });
  assert.equal(gallery.calls.showToast.length, 0);
});

test('from an artist with a family, a clicked artist dropped over an edit shown during the load never brings back the page from before the edit', async () => {
  const gallery = openGallery(FAMILY_ARTIST);
  gallery.clickArtist('Broadcast');
  showEditWhileLoading(gallery);
  gallery.pendingRequests[0].resolveWith(answerFor('Broadcast', 'Broadcast-before-change'));
  await gallery.settle();

  const seen = gallery.seen();
  assert.deepEqual(gallery.artistRequests(), ['Broadcast']);
  // The family as the click captured it is from before the edit: it is not shown again.
  assert.equal(seen.galleryAlbums.includes('Neal Morse-album'), false);
  assert.deepEqual(
    { treeRow: seen.treeRow, address: seen.address, loading: seen.loading, refreshesHeld: seen.refreshesHeld },
    { treeRow: seen.galleryArtist, address: seen.galleryArtist, loading: false, refreshesHeld: false },
  );
});

test('asking once more sends one view request and keeps the click\'s hold on cover loads until the repeat ends', async () => {
  const gallery = openGallery(ALL_ARTISTS);
  const covers = { held: [], released: [] };
  const waits = [];
  gallery.context.virtualGrid = {
    suspendSelectedArtistCoverLoadsForUserAction() { covers.held.push(covers.held.length + 1); return covers.held.length; },
    resumeSelectedArtistCoverLoadsAfterUserAction(token) { covers.released.push(token); },
  };
  gallery.context.scheduleBrowserTimeout = (callback) => { waits.push(callback); };
  // The click's own wait looks again after a short time while a request is out; each look is run here once.
  const lookAgain = () => waits.splice(0).forEach(callback => callback());

  gallery.clickArtist('Broadcast');
  moveRevision(gallery.context, 'albumCoverMutationRevision');
  gallery.pendingRequests[0].resolveWith(answerFor('Broadcast', 'Broadcast-before-change'));
  await gallery.settle();

  // The repeat is out: the gallery the person left is not told to load its covers meanwhile.
  assert.deepEqual(gallery.artistRequests(), ['Broadcast', 'Broadcast']);
  assert.deepEqual(covers, { held: [1], released: [] });
  lookAgain();
  assert.deepEqual(covers.released, [], 'still held while the repeat loads');

  gallery.pendingRequests[1].resolveWith(answerFor('Broadcast'));
  await gallery.settle();
  lookAgain();

  // One hold, released once, after the clicked gallery is on the page: each card is asked for by that gallery only.
  assert.deepEqual(covers, { held: [1], released: [1] });
  assert.deepEqual(gallery.seen(), BROADCAST_SHOWN);
  assert.equal(gallery.pendingRequests.length, 2);
  assert.ok(gallery.calls.fetchRequests.every(request => String(request.url).startsWith('/view-data')));
});

test('the tag save takes the view as something that is not a navigation, and only it does', () => {
  const claims = name => [...fs.readFileSync(path.join(runtimeDir, name), 'utf8')
    .matchAll(/claimLocalViewStateNavigation\(([^)]*)\);/g)].map(match => match[1]);
  const tagEditor = claims('tag-editor-and-optimistic-updates.js');
  assert.equal(tagEditor.filter(argument => argument === '{ restoreInterruptedNavigation: true }').length, 1);
  assert.equal(tagEditor.filter(argument => argument === '').length, tagEditor.length - 1);
  assert.deepEqual(claims('gallery-refresh-and-status.js'), ['', '', '']);
});
