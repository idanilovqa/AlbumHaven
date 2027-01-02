/* Home owns its GalleryBar and both tab rows as one composite page; home-releases.js fills its sections.
   Owner (2026-12-26): Home is the root page on every layout, phone and web. */
let mobileHomeBarPosition = null;
function shouldShowMobileHome() {
  const address = new URL(window.location.href);
  // On web the Library has its own address (/albums, or the older ?surface=albums); only the root is Home.
  const libraryAddress = address.pathname === '/albums' || address.searchParams.get('surface') === 'albums';
  if (libraryAddress && !usesMobilePageLayout()) return false;
  return address.searchParams.get('all_artists') !== '1'
    && !state.ui?.pendingViewTransition
    && !state.view.all_artists_active && !String(state.view.query || '').trim() && !String(state.view.selected_artist || '').trim()
    && state.view?.shell_layout?.slots?.main_content?.content_kind !== 'discovery_center_page'
    && (typeof resolveViewSurface !== 'function' || resolveViewSurface(state.view) !== 'playlists');
}
function renderMobileHome() {
  const host = document.getElementById('mobile-home');
  if (!host || !shouldShowMobileHome() || host.dataset.homeMounted === 'true') return;
  // Owner (2026-12-29): Recent is its list alone; its period stands in the header and no Top lists follow it.
  host.innerHTML = '<div id="mobile-home-recent" role="tabpanel" aria-labelledby="mobile-recents-navigation-recent">' + buildHomeRecentListHtml() + '</div>' + buildHomeReleasePanelsHtml();
  host.dataset.homeMounted = 'true';
}
function syncMobileHome() {
  const host = document.getElementById('mobile-home');
  if (!host) return;
  const show = shouldShowMobileHome();
  if (show) renderMobileHome();
  const changed = host.hidden === show;
  host.hidden = !show;
  if (typeof syncHomeReleases === 'function') syncHomeReleases(host, show);
  document.getElementById('shell-main-surface')?.classList.toggle('has-mobile-home', show);
  const bar = document.querySelector('[data-gallery-bar-instance="gallery"]');
  if (bar) {
    if (!mobileHomeBarPosition) { mobileHomeBarPosition = document.createComment('GalleryBar position'); bar.before(mobileHomeBarPosition); }
    if (show && bar.parentElement !== host) host.prepend(bar);
    else if (!show && bar.parentNode !== mobileHomeBarPosition.parentNode) mobileHomeBarPosition.after(bar);
    let tabs = bar.querySelector('.gallery-bar__home-tabs');
    if (show && !tabs) {
      tabs = document.createElement('div');
      tabs.className = 'gallery-bar__home-tabs';
      tabs.innerHTML = buildInPageTabsHtml({ id: 'mobile-recents-navigation', label: 'Home sections', selectedKey: 'recent', tabs: homeSectionTabs() });
      // Owner (2026-12-28): adding a site is a "+" icon at the end of the tabs, without text.
      tabs.insertAdjacentHTML('beforeend', buildHomeSectionControlsHtml());
      if (homeReleasesAllowed('read')) tabs.insertAdjacentHTML('beforeend', buildAddReleaseSiteButtonHtml('home-add-site'));
      const period = document.createElement('div');
      period.className = 'gallery-bar__home-period';
      period.innerHTML = buildHomeRecentPeriodHtml();
      bar.append(period, tabs);
      mountInPageTabs(tabs.querySelector('[role="tablist"]'));
      host.setAttribute('aria-label', 'Home');
    }
    if (tabs) tabs.hidden = !show;
    const period = bar.querySelector('.gallery-bar__home-period');
    if (period) period.hidden = !show;
    const actions = bar.querySelector('.gallery-bar__actions');
    if (actions) actions.hidden = show;
    if (show) {
      bar.hidden = false;
      const name = bar.querySelector('[data-gallery-context-name]');
      const summary = bar.querySelector('[data-gallery-context-summary]');
      const metadata = bar.querySelector('[data-gallery-context-metadata]');
      if (name) name.textContent = host.dataset.accountName || 'My music';
      if (summary) syncHomeSummary();
      if (metadata) {
        metadata.hidden = true;
        metadata.innerHTML = '';
      }
      // Owner (11-09): Home names the account, not an artist, so the previous artist's "i" never stays beside it.
      bar.querySelector('[data-artist-info-trigger]')?.remove();
      // The header holds its controls only now: they are fitted to it.
      keepHomeSearchInView();
      // A section chosen from outside Home (a notification) is the tab shown.
      if (typeof syncHomeSectionTab === 'function') syncHomeSectionTab();
    }
  }
  if (!show) showMobileGalleryPinchHint();
  // The Artists tree marks no row while Home is the page (owner, 2026-12-29).
  if (changed && typeof renderSidebar === 'function') renderSidebar();
}
