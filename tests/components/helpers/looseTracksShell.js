const path = require('node:path');

// The real Loose Tracks owner (openNonAlbumModal / closeNonAlbumModal) inside the real mobile page outlet and the
// desktop dialog, with the library-wide list given as `tracks`. `beforeLoad` runs in the page before its scripts.
const staticRoot = path.resolve(__dirname, '../../../music_app/static');

async function mountLooseTracksShell(page, tracks, { beforeLoad = null } = {}) {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  if (beforeLoad) await page.addInitScript(beforeLoad);
  await page.goto('about:blank');
  await page.setContent(`<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
    <div class="shell-layout">
      <aside class="sidebar shell-navigation-rail" id="shell-navigation-rail" data-library-navigation-mode="artists">
        <div id="artist-tree-expanded"><div class="mobile-artists-mode" role="group" aria-label="Library navigation">
          <button type="button" data-navigation-mode="artists" aria-pressed="true">Artists</button>
          <button type="button" data-navigation-mode="collections" aria-pressed="false">Loose Tracks</button>
        </div>
        <h2 id="navigation-tree-heading">Artists</h2>
        <div id="sidebar-collections" hidden></div><div id="sidebar-list"><a data-sidebar-all-artists="1" href="#">All artists</a></div></div>
      </aside>
      <main id="shell-main-surface">
        <div id="mobile-page-header" hidden><button id="mobile-back-button" data-mobile-back="1" hidden></button>
          <button id="mobile-page-library-button" hidden></button><h1 id="mobile-page-title"></h1><p id="mobile-page-summary"></p>
          <div id="mobile-settings-actions" hidden></div><button id="mobile-settings-button" hidden></button></div>
        <div class="mobile-page-outlet" id="mobile-page-outlet" hidden></div>
        <button id="mobile-library-button"></button>
        <div id="albums-scroll"></div>
      </main>
    </div>
    <div class="non-album-modal" id="non-album-modal" hidden>
      <div class="non-album-modal-dialog" role="dialog" aria-modal="true">
        <div class="non-album-modal-header gallery-bar page-gallery-bar" id="non-album-modal-header"></div>
        <div class="non-album-modal-table-wrap" data-window-focus tabindex="-1"><div class="non-album-modal-table" id="non-album-modal-table"></div></div>
      </div>
    </div></body></html>`);
  for (const file of ['base.css', 'app-chrome.css', 'button-component.css', 'mobile-layout.css', 'gallery-main.css',
    'runtime/base-layout.css', 'runtime/running-line.css', 'runtime/compact-data-table.css', 'runtime/album-track-table.css',
    'runtime/album-details-components.css', 'runtime/non-album-and-player.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  }
  await page.evaluate((tracks) => {
    window.state = {
      view: {
        visible_library_categories: ['main_library'], gallery_scope: 'all', query: '',
        library_non_album_tracks: tracks,
      },
      ui: {}, status: { inventory_mutation_revision: 7 }, player: { current: null }, utility: { activeTab: 'appearance' },
      gallery: {}, coverLookup: {},
    };
    Object.assign(window, {
      buildUrl: () => '/', getAlbumRequestKey: () => '', closeArtistsDrawer() {}, closeGalleryMainSurface() {},
      renderSidebar() {}, attachSharedPlayer() {}, syncMobileAlbumHeader() {}, syncMobileLoopHeader() {},
      buildProblematicAlbumTrackPathIndex: () => new Map(), getPlayerPlaybackSnapshot: () => ({ paused: true, ended: false }),
      matchesAlbumTrackSearch: () => false, formatTrackDuration: () => '3:00', formatAlbumDuration: () => '150 hours',
      handleGalleryBootstrapPopState() {}, updateGalleryMainChrome() {}, galleryMainSurfaceController: null,
    });
  }, tracks);
  for (const file of ['button-component.js']) await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  for (const file of ['browser-scheduling-helpers.js', 'markup-format-helpers.js', 'running-line.js', 'compact-data-table.js',
    'player-track-source.js', 'album-track-table.js', 'gallery-main-components.js', 'album-details-components.js', 'browser-dialog-helpers.js', 'modal-and-overlay-helpers.js', 'mobile-navigation.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', file) });
  }
  await page.evaluate(() => {
    state.view.library_non_album_tracks_hydrated_scope = getLibraryNonAlbumScopeKey(state.view);
    // The library history owner numbers entries, so leaving a page goes back instead of stacking entries.
    let position = 0;
    history.replaceState({ albumHavenNavigationPosition: position }, '');
    window.AlbumHavenSettingsNavigation = { instance: { pushLibraryHistory(url, snapshot) {
      position = (history.state?.albumHavenNavigationPosition ?? position) + 1;
      history.pushState({ ...snapshot, albumHavenNavigationPosition: position }, '', url);
    } } };
    window.addEventListener('popstate', () => handleMobilePagePopState());
    // initMobileNavigation's layout owner: crossing the phone breakpoint moves the open page between outlets.
    window.matchMedia('(max-width: 900px)').addEventListener('change', () => syncMobilePageShell());
    // The app's delegated gallery click owner: the mode buttons open or leave library-wide Loose Tracks.
    document.addEventListener('click', (event) => {
      const mode = event.target.closest('[data-navigation-mode]');
      if (!mode) return;
      if (mode.dataset.navigationMode === 'collections') openNonAlbumModal({ libraryWide: true });
      else if (document.getElementById('non-album-modal').hidden === false) closeNonAlbumModal();
    });
  });
  return errors;
}

module.exports = { mountLooseTracksShell };
