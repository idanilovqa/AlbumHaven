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
// The first two tests state what the person should see instead. THEY FAIL until the app asks once more for the
// clicked view after such a drop. The rest hold what a cure must keep, and pass today.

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

    // Today: the tree and the address name Broadcast over the All Artists gallery, and nothing asks again.
    assert.deepEqual(gallery.seen(), BROADCAST_SHOWN);
    assert.deepEqual(gallery.artistRequests(), ['Broadcast', 'Broadcast']);
  });
}

test('from an artist with a family, an unrelated clicked artist whose answer is dropped is asked once more and shown', async () => {
  const gallery = openGallery(FAMILY_ARTIST);
  gallery.clickArtist('Broadcast');
  await dropFirstAnswer(gallery, 'Broadcast');

  // Today: Broadcast is selected everywhere over a gallery with no albums.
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
});

test('a clicked artist dropped over a tag edit still being saved is not asked again', async () => {
  const gallery = openGallery(ALL_ARTISTS);
  gallery.context.hasPendingTagEditViewMutations = () => true;
  gallery.clickArtist('Broadcast');
  await dropFirstAnswer(gallery, 'Broadcast', 'tagEditOptimisticMutationRevision');

  assert.deepEqual(gallery.artistRequests(), ['Broadcast']);
  assert.equal(gallery.seen().galleryAlbums.includes('Broadcast-before-change'), false);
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
