import { resolveTextBaselines } from '../helpers/textBaseline.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { BasePage } from './basePage.js';

export function classifyMountedFamilyGalleryContinuity(observation = {}) {
  const initialChildCount = Number(observation.initialChildCount || 0);
  const finalChildCount = Number(observation.finalChildCount || 0);
  return {
    galleryChildrenReplaced: Boolean(
      initialChildCount !== finalChildCount
      || !observation.finalUsesOnlyInitialChildren
    ),
    galleryCleared: Boolean(
      observation.removedAllInitialChildren
      || finalChildCount === 0
    ),
  };
}

export class NavigationPanel extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.sidebarArtists = page.locator(this.sidebarArtistSelector);
    this.allArtistsLink = page.locator(this.allArtistsSelector);
    this.allArtistsCount = page.locator(this.allArtistsCountSelector);
    this.activeSidebarLink = page.locator(this.activeSidebarLinkSelector);
    this.activeAllArtistsLink = page.locator(this.activeAllArtistsSelector);
    this.layoutPreferenceSync = page.locator('html');
    // One button; the Series tree names it for itself.
    this.artistTreeFoldButton = page.getByRole('button', { name: /^Collapse (?:Artist|Series) Tree$/u });
    this.artistTreeNavigationButton = page.getByRole('button', { name: 'Artist Tree', exact: true });
    this.artistRail = page.locator('#shell-navigation-rail');
    this.navigationTreeHeader = page.locator('#shell-navigation-rail .shell-navigation-rail-header');
    this.navigationTreeHeaderButtons = this.navigationTreeHeader.locator('button:visible');
    // The #159 merge kept the follow-on's side panel (43c09cd6c, 6de0470d4; owner 2026-12-06): Loose Tracks is the
    // All Loose Tracks row of the Custom Collections tree, so the side bar's way to it is the Custom Collections
    // view button (the view rail's when unfolded, the compact rail's when folded).
    this.looseTracksEntryPoints = page.locator('#shell-navigation-rail [data-open-non-album-tracks]:visible, #shell-navigation-rail [data-library-navigation-mode="custom-collections"]:visible');
    this.headerLooseTracksEntryPoints = this.navigationTreeHeader.locator('[data-open-non-album-tracks], [data-library-navigation-mode]');
    this.viewRailLooseTracksEntryPoint = page.locator('#shell-navigation-rail .library-navigation-mode-rail [data-library-navigation-mode="custom-collections"]');
    this.looseTracksSideBarButton = page.locator('#shell-navigation-compact').getByRole('button', { name: 'Custom Collections', exact: true });
    this.allLooseTracksTreeItem = page.locator('#sidebar-list[data-navigation-tree="custom-collections"] [data-open-loose-tracks]');
    this.artistsViewButton = page.locator('#shell-navigation-rail .library-navigation-mode-rail [data-library-navigation-mode="artists"]');
    this.seriesViewButton = page.locator('#shell-navigation-rail .library-navigation-mode-rail [data-library-navigation-mode="series"]');
    // The Series mode's rows (series, then Featured In), each a link to its series gallery.
    this.seriesTreeItems = page.locator('#sidebar-list[data-navigation-tree="series"] [data-sidebar-series]');
    // Every label of the Series tree in its order on screen: the series, the Featured In heading, then its lists.
    this.seriesTreeLabels = page.locator('#sidebar-list[data-navigation-tree="series"] .artist-name-label');
    this.seriesTreeFeaturedInHeading = page.locator('#sidebar-list[data-navigation-tree="series"] [data-series-tree-group="featured_in"]');
    // The menu a right-click on a series opens.
    this.seriesTreeMenu = page.locator('#artist-tree-context-menu');
    this.seriesTreeMenuItems = this.seriesTreeMenu.getByRole('button');
    this.mobileArtistTreeButton = page.locator('#mobile-library-button');
    this.sidebarList = page.locator(this.sidebarListSelector);
    // Main's separate collections tree is the one tree element showing Custom Collections.
    this.sidebarCollections = page.locator('#sidebar-list[data-navigation-tree="custom-collections"]');
    this.artistTreeModeButton = page.locator(this.artistTreeModeButtonSelector);
    this.libraryWideLooseTracksSideBarButton = page.locator(this.libraryWideLooseTracksSideBarButtonSelector);
    this.nonAlbumModalSubtitle = page.locator('#non-album-modal-subtitle');
    this.navigationTreeHeading = page.locator(this.navigationTreeHeadingSelector);
    this.selectedTreeRows = page.locator(
      '#sidebar-list [data-navigation-tree-item][aria-current], #sidebar-list .artist-link.active',
    );
    // One tree element shows Artists or Custom Collections (the #159 merge kept the follow-on's side panel).
    this.collectionTreeItems = page.locator('#sidebar-list[data-navigation-tree="custom-collections"] [data-navigation-tree-item]');
    this.activeSidebarArtist = this.sidebarList.locator('.artist-link.active[data-sidebar-artist]');
    this.appShell = page.locator('#app-shell');
    this.foldedAppShell = page.locator('#app-shell.is-artist-tree-folded');
    this.libraryViewsBar = this.artistRail.locator('.library-navigation-mode-rail');
    this.libraryViewsEdge = page.getByRole('button', { name: 'Show library views', exact: true });
    this.currentTreeItems = this.sidebarList.locator('[aria-current="true"]');
    this.activeOrCurrentTreeRows = this.sidebarList.locator('.artist-link.active, [aria-current="true"]');
  }

  // The kept side panel scrolls only its tree list under a fixed header (owner 2026-12-06), so the tree's scroll
  // geometry is the list's; the search-pending marker stays on the rail.
  async readArtistRailScrollGeometry() {
    // parity-check: allow-read-only-measurement-evaluate -- read the tree list's scroll geometry and the rail's search-pending marker
    return this.sidebarList.evaluate((node) => ({
      scrollTop: node.scrollTop, scrollHeight: node.scrollHeight, clientHeight: node.clientHeight,
      pending: Boolean(node.closest('#shell-navigation-rail')?.hasAttribute('data-search-pending')),
    }));
  }

  async readSidebarListLeft() {
    // parity-check: allow-read-only-measurement-evaluate -- read the tree's rendered left edge
    return this.sidebarList.evaluate((element) => element.getBoundingClientRect().left);
  }

  async readLibraryViewsEdgeWidths() {
    // parity-check: allow-read-only-measurement-evaluate -- read the edge's hit width and its visible mark width
    return this.libraryViewsEdge.evaluate((element) => ({
      hitWidth: element.getBoundingClientRect().width,
      markWidth: getComputedStyle(element, '::before').width,
    }));
  }

  async readLibraryViewsBarGeometry() {
    // parity-check: allow-read-only-measurement-evaluate -- measure the library views bar against the rail and tree
    return this.libraryViewsBar.evaluate((bar) => {
      const box = bar.getBoundingClientRect();
      const railBox = bar.closest('#shell-navigation-rail').getBoundingClientRect();
      const listBox = bar.closest('.library-navigation-body').querySelector('#sidebar-list').getBoundingClientRect();
      return {
        direction: getComputedStyle(bar).flexDirection,
        justify: getComputedStyle(bar).justifyContent,
        separatorImage: getComputedStyle(bar).backgroundImage,
        top: box.top,
        bottom: box.bottom,
        left: box.left,
        right: box.right,
        listBottom: listBox.bottom,
        railLeft: railBox.left,
        railRight: railBox.right,
        railBottom: railBox.bottom,
        railWidth: railBox.width,
      };
    });
  }

  // Diagnostic evidence for a tree that failed to reveal its active artist.
  async readActiveSelectionRevealGeometry() {
    // parity-check: allow-read-only-measurement-evaluate -- record the tree geometry behind a failed reveal
    return this.page.evaluate(() => {
      const list = document.getElementById('sidebar-list');
      const active = list?.querySelector('.artist-link.active');
      const rect = node => node?.getBoundingClientRect?.().toJSON?.() || null;
      return {
        active: active?.getAttribute('data-sidebar-artist') || '',
        activeRect: rect(active),
        listRect: rect(list),
        scrollTop: list?.scrollTop,
        scrollHeight: list?.scrollHeight,
        virtualWindow: list?.albumHavenSidebarVirtualWindow || null,
        sourceLength: list?.albumHavenSidebarArtistsSource?.length || 0,
        pendingReveal: state.ui?.pendingSidebarRevealArtist || '',
        railClass: document.querySelector('.shell-navigation-rail')?.className || '',
      };
    });
  }

  // Records the tree list's scroll geometry on every frame while the rail marks a search pending.
  async startArtistRailSearchScrollRecording() {
// parity-check: allow-read-only-measurement-evaluate -- records the tree list's scroll position and overflow on each frame the rail marks a search pending; reads only
    return this.sidebarList.evaluateHandle((node) => {
      const frames = [];
      let stopped = false;
      const rail = node.closest('#shell-navigation-rail');
      const read = () => {
        if (rail?.hasAttribute('data-search-pending')) {
          frames.push({ scrollTop: node.scrollTop, overflow: node.scrollHeight - node.clientHeight });
        }
        if (!stopped) requestAnimationFrame(read);
      };
      requestAnimationFrame(read);
      return { stop: () => { stopped = true; return frames; } };
    });
  }

  // The navigation-tree heading and Gallery title text baselines, read without touching the app DOM.
  async readTreeHeadingAndGalleryTitleBaselines() {
    // parity-check: allow-read-only-measurement-evaluate -- read each title's text top, font and text
    const runs = await this.page.evaluate((selectors) => [selectors.heading, selectors.galleryTitle].map((selector) => {
      const node = document.querySelector(selector);
      const textNode = [...node.childNodes].find((child) => child.nodeType === 3 && child.textContent.trim());
      const range = document.createRange();
      range.selectNodeContents(textNode);
      return { top: range.getBoundingClientRect().top, font: getComputedStyle(node).font, text: textNode.textContent };
    }), {
      heading: this.navigationTreeHeadingSelector,
      galleryTitle: '[data-gallery-bar-instance="gallery"] [data-gallery-context-name]',
    });
    const [heading, gallery] = await resolveTextBaselines(this.page, runs);
    return { heading, gallery };
  }

  get artistTreeModeButtonSelector() {
    return '#artist-tree-navigation-button';
  }

  get navigationTreeHeadingSelector() {
    return '#library-navigation-heading';
  }

  // The compact rail's Custom Collections button: pressed while a Loose Tracks page is the main panel.
  get libraryWideLooseTracksSideBarButtonSelector() {
    return '#shell-navigation-compact [data-library-navigation-mode="custom-collections"]';
  }

  sidebarArtistNamed(artist) {
    return this.page.locator(`${this.sidebarArtistSelector}[data-sidebar-artist=${JSON.stringify(artist)}]`);
  }

  async readLooseTracksSideBarButtonGeometry() {
    // parity-check: allow-read-only-measurement-evaluate -- read the folded side-bar button geometry and icon styling
    return this.page.evaluate((selectors) => {
      const box = (node) => node.getBoundingClientRect();
      const tree = box(document.querySelector(selectors.artistTreeModeButton));
      const loose = document.querySelector(selectors.looseTracksSideBarButton);
      const icon = loose.querySelector(selectors.icon);
      const iconBox = box(icon);
      const style = getComputedStyle(icon);
      return {
        below: box(loose).top >= tree.bottom, aligned: Math.abs(box(loose).left - tree.left) <= 1,
        iconWidth: iconBox.width, iconHeight: iconBox.height, shapes: icon.querySelectorAll(selectors.iconShapes).length,
        stroke: style.stroke, visible: style.visibility === 'visible' && Number(style.opacity) > 0,
      };
    }, {
      artistTreeModeButton: this.artistTreeModeButtonSelector,
      looseTracksSideBarButton: this.libraryWideLooseTracksSideBarButtonSelector,
      icon: 'svg',
      iconShapes: 'path, circle',
    });
  }

  // Records, on every animation frame, which artist-tree entries are visible and whether the
  // library loader shows, flagging frames after the search input receives Enter.
  async startSearchTreeFrameRecording(artists) {
// parity-check: allow-read-only-measurement-evaluate -- records which tracked artists the tree shows on each frame and when Enter was pressed; listens only
    return this.page.evaluateHandle(({ selectors, tracked }) => {
      const frames = [];
      let submitted = false;
      let stopped = false;
      const input = document.querySelector(selectors.searchInput);
      const onKeydown = (event) => { if (event.key === 'Enter') submitted = true; };
      input.addEventListener('keydown', onKeydown, { capture: true });
      const read = () => {
        const visible = [...document.querySelectorAll(selectors.sidebarArtist)]
          .filter((node) => node.checkVisibility?.({ visibilityProperty: true }))
          .map((node) => node.getAttribute('data-sidebar-artist'));
        const loader = document.querySelector(selectors.libraryLoader);
        const frame = { submitted, loading: Boolean(loader && !loader.hidden) };
        for (const [key, artist] of Object.entries(tracked)) frame[key] = visible.includes(artist);
        frames.push(frame);
        if (!stopped) requestAnimationFrame(read);
      };
      requestAnimationFrame(read);
      return { stop: () => { stopped = true; input.removeEventListener('keydown', onKeydown, { capture: true }); return frames; } };
    }, {
      selectors: {
        searchInput: '#search-input',
        sidebarArtist: this.sidebarArtistSelector,
        libraryLoader: this.libraryLoaderSelector,
      },
      tracked: artists,
    });
  }

  // Stops a frame recording started by startSearchTreeFrameRecording or startArtistRailSearchScrollRecording.
  async finishFrameRecording(recording) {
    // parity-check: allow-read-only-measurement-evaluate -- stop the read-only frame recorder and return its frames
    const frames = await recording.evaluate((observation) => observation.stop());
    await recording.dispose();
    return frames;
  }

  async readArtistTreeFoldState() {
    // parity-check: allow-read-only-measurement-evaluate -- read settled production shell geometry and accessibility state
    return this.page.locator('#app-shell').evaluate((shell) => {
      const rail = document.getElementById('shell-navigation-rail');
      const main = document.getElementById('shell-main-surface');
      return {
        folded: shell.classList.contains('is-artist-tree-folded'),
        transitioning: Boolean(rail?.classList.contains('is-transitioning')),
        mainWidth: main?.getBoundingClientRect().width || 0,
        railWidth: rail?.getBoundingClientRect().width || 0,
      };
    });
  }

  // Listens for the shell's next artist-tree-settled event, sent once a fold's edge has stopped and the gallery has
  // drawn its final layout. Start it before the toggle; waitForArtistTreeSettled returns the event's detail.
  async startArtistTreeSettledObservation() {
    // parity-check: allow-read-only-measurement-evaluate -- listen for the production settle event without touching application state
    return this.page.evaluateHandle(() => ({
      settled: new Promise((resolve) => {
        window.addEventListener('album-haven:artist-tree-settled', (event) => resolve(event.detail), { once: true });
      }),
    }));
  }

  async waitForArtistTreeSettled(observation) {
    // parity-check: allow-read-only-measurement-evaluate -- await the settle event observed above
    return observation.evaluate((handle) => handle.settled);
  }

  async readReducedMotionState() {
    // parity-check: allow-read-only-measurement-evaluate -- read settled reduced-motion CSS only
    return this.page.locator('html').evaluate((root) => ({
      duration: getComputedStyle(root).getPropertyValue('--compact-motion-duration').trim(),
      transition: getComputedStyle(root).transitionProperty,
    }));
  }

  get sidebarArtistSelector() {
    return '#sidebar-list [data-sidebar-artist]';
  }

  get sidebarListSelector() {
    return '#sidebar-list';
  }

  get allArtistsSelector() {
    return '#sidebar-list [data-sidebar-all-artists="1"]';
  }

  get allArtistsCountSelector() {
    return '#sidebar-list [data-sidebar-all-artists="1"] .artist-count';
  }

  get activeSidebarLinkSelector() {
    return '#sidebar-list .artist-link.active';
  }

  get activeAllArtistsSelector() {
    return '.artist-link.active[data-sidebar-all-artists="1"]';
  }

  // The tree list scrolls; the side panel and its header stay put (owner 2026-12-06).
  get sidebarScrollContainerSelector() {
    return '#sidebar-list';
  }

  get globalPlayerSelector() {
    return '.global-player';
  }

  get activeAllArtistsCountSelector() {
    return '.artist-link.active[data-sidebar-all-artists="1"] .artist-count';
  }

  get artistHeadingSelector() {
    return '#artist-groups .artist-name';
  }

  get libraryLoaderSelector() {
    return '#library-loader';
  }

  get libraryLoaderSpinnerSelector() {
    return '#library-loader .library-loader-spinner';
  }

  sidebarArtistSelectorByName(artistName) {
    return `${this.sidebarArtistSelector}[data-sidebar-artist=${JSON.stringify(String(artistName || '').trim())}]`;
  }

  /** Every tree row for this artist, so a count can prove there is exactly one. */
  sidebarArtistRowsByName(artistName) {
    return this.page.locator(this.sidebarArtistSelectorByName(artistName));
  }

  sidebarArtistByName(artistName) {
    return this.page.locator(this.sidebarArtistSelectorByName(artistName)).first();
  }

  sidebarArtistCountByName(artistName) {
    return this.sidebarArtistByName(artistName).locator('.artist-count');
  }

  sidebarArtistLabelByName(artistName) {
    return this.sidebarArtistByName(artistName).locator('.artist-name-label');
  }

  // CHAT-07: how a tree row's name is laid out: its line count, whether it is cut short with an
  // ellipsis, and whether the ink of its glyphs (a descender such as "g") stays inside the label's
  // clipping box. The ink extent comes from the label's own font, placed on the label's baseline.
  async readSidebarArtistLabelLayout(artistName) {
    // parity-check: allow-read-only-measurement-evaluate -- read the rendered label's line boxes, overflow and glyph ink extent
    return this.sidebarArtistLabelByName(artistName).evaluate((label) => {
      const style = getComputedStyle(label);
      const range = document.createRange();
      range.selectNodeContents(label);
      const lineTops = new Set([...range.getClientRects()].filter(rect => rect.width > 0).map(rect => Math.round(rect.top)));
      // A detached measuring canvas set to the label's font; nothing on the page changes.
      const context = Object.assign(document.createElement('canvas').getContext('2d'), { font: style.font });
      const metrics = context.measureText(label.textContent);
      const box = label.getBoundingClientRect();
      const contentTop = box.top + parseFloat(style.borderTopWidth) + parseFloat(style.paddingTop);
      const fontHeight = metrics.fontBoundingBoxAscent + metrics.fontBoundingBoxDescent;
      const baseline = contentTop + (parseFloat(style.lineHeight) - fontHeight) / 2 + metrics.fontBoundingBoxAscent;
      const clipTop = box.top + parseFloat(style.borderTopWidth);
      const clipBottom = box.bottom - parseFloat(style.borderBottomWidth);
      return {
        lines: lineTops.size,
        truncated: label.scrollWidth > label.clientWidth,
        textOverflow: style.textOverflow,
        inkInsideLabel: baseline - metrics.actualBoundingBoxAscent >= clipTop - 0.5
          && baseline + metrics.actualBoundingBoxDescent <= clipBottom + 0.5,
      };
    });
  }

  sidebarArtistLabelsByText(artistName) {
    return this.page.locator(
      `${this.sidebarArtistSelector} .artist-name-label`,
    ).filter({ hasText: new RegExp(`^\\s*${String(artistName || '').trim()
      .replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      .replace(/\\s+/g, '\\s+')}\\s*$`, 'u') });
  }

  async startMountedFamilySelectionObservation() {
    const viewDataRequests = [];
    const recordRequest = (request) => {
      const url = new URL(request.url());
      if (request.method() === 'GET' && url.pathname === '/view-data') {
        viewDataRequests.push(request.url());
      }
    };
    this.page.on('request', recordRequest);
    let observationHandle;
    try {
      // parity-check: allow-read-only-measurement-evaluate -- observe local family navigation without changing app state
      observationHandle = await this.page.evaluateHandle((selectors) => {
        const initialGallery = document.querySelector(selectors.artistGroupsSelector);
        if (!(initialGallery instanceof HTMLElement) || !initialGallery.children.length) {
          throw new Error('Mounted-family observation requires a populated artist gallery.');
        }
        const initialChildren = Array.from(initialGallery.children);
        const initialChildSet = new Set(initialChildren);
        const presentInitialChildren = new Set(initialChildren);
        let removedAllInitialChildren = false;
        const visible = (element) => {
          if (!(element instanceof HTMLElement) || element.hidden) return false;
          const style = getComputedStyle(element);
          const bounds = element.getBoundingClientRect();
          return style.display !== 'none'
            && style.visibility !== 'hidden'
            && Number(style.opacity || 1) > 0
            && bounds.width > 0
            && bounds.height > 0;
        };
        const result = {
          galleryReplaced: false,
          loadingScreenActivated: false,
          loaderSpinnerActivated: false,
        };
        const inspect = (mutationRecords = []) => {
          mutationRecords.forEach((record) => {
            if (record.type !== 'childList' || record.target !== initialGallery) return;
            Array.from(record.removedNodes).forEach((node) => {
              if (initialChildSet.has(node)) {
                presentInitialChildren.delete(node);
              }
            });
            if (presentInitialChildren.size === 0) {
              removedAllInitialChildren = true;
            }
            Array.from(record.addedNodes).forEach((node) => {
              if (initialChildSet.has(node)) {
                presentInitialChildren.add(node);
              }
            });
          });
          const gallery = document.querySelector(selectors.artistGroupsSelector);
          result.galleryReplaced ||= gallery !== initialGallery;
          result.loadingScreenActivated ||= visible(
            document.querySelector(selectors.libraryLoaderSelector),
          );
          result.loaderSpinnerActivated ||= visible(
            document.querySelector(selectors.libraryLoaderSpinnerSelector),
          );
        };
        inspect();
        const observer = new MutationObserver((records) => inspect(records));
        observer.observe(document.documentElement, {
          attributes: true,
          childList: true,
          subtree: true,
        });
        return {
          finish() {
            inspect(observer.takeRecords());
            observer.disconnect();
            const finalGallery = document.querySelector(selectors.artistGroupsSelector);
            const finalChildren = finalGallery instanceof HTMLElement
              ? Array.from(finalGallery.children)
              : [];
            return {
              ...result,
              finalChildCount: finalChildren.length,
              finalUsesOnlyInitialChildren: finalChildren.every(
                (child) => initialChildSet.has(child),
              ),
              initialChildCount: initialChildren.length,
              removedAllInitialChildren,
              visibleGroupNames: Array.from(
                document.querySelectorAll(selectors.artistHeadingSelector),
              ).map((heading) => String(heading.textContent || '').trim()).filter(Boolean),
            };
          },
        };
      }, {
        artistGroupsSelector: '#artist-groups',
        artistHeadingSelector: this.artistHeadingSelector,
        libraryLoaderSelector: this.libraryLoaderSelector,
        libraryLoaderSpinnerSelector: this.libraryLoaderSpinnerSelector,
      });
    } catch (error) {
      this.page.off('request', recordRequest);
      throw error;
    }
    let finished = false;
    return {
      finish: async () => {
        if (finished) return null;
        finished = true;
        this.page.off('request', recordRequest);
        // parity-check: allow-read-only-measurement-evaluate -- finish the mounted-family DOM observer
        const domResult = await observationHandle.evaluate((observation) => observation.finish());
        await observationHandle.dispose();
        const galleryContinuity = classifyMountedFamilyGalleryContinuity(domResult);
        // parity-check: allow-read-only-measurement-evaluate -- read the settled local family-navigation state
        const runtimeResult = await this.page.evaluate(() => {
          const runtimeState = typeof state !== 'undefined' ? state : null;
          const view = runtimeState?.view || {};
          const groupName = (group) => String(group?.artist || group?.artist_display || '').trim();
          return {
            activeViewRequestUrl: String(runtimeState?.ui?.activeViewRequestUrl || ''),
            familyGroupNames: (Array.isArray(view.family_artist_groups)
              ? view.family_artist_groups
              : []).map(groupName).filter(Boolean),
            pendingSelectedArtistReconcile: Boolean(
              runtimeState?.ui?.pendingSelectedArtistReconcileTimer,
            ),
            pendingViewTransition: Boolean(runtimeState?.ui?.pendingViewTransition),
            primaryGroupNames: (Array.isArray(view.primary_artist_groups)
              ? view.primary_artist_groups
              : []).map(groupName).filter(Boolean),
            query: String(view.query || '').trim(),
            selectedArtist: String(view.selected_artist || '').trim(),
          };
        });
        const location = new URL(this.page.url());
        return {
          ...domResult,
          ...galleryContinuity,
          ...runtimeResult,
          locationArtist: String(location.searchParams.get('artist') || '').trim(),
          locationHasQuery: location.searchParams.has('q'),
          viewDataRequests: [...viewDataRequests],
        };
      },
    };
  }

  async waitForMountedFamilySelectionSettled(expectedArtist, options = {}) {
    await this.waitForPageCondition((expected) => {
      const runtimeState = typeof state !== 'undefined' ? state : null;
      const view = runtimeState?.view || {};
      const location = new URL(window.location.href);
      const primaryGroups = Array.isArray(view.primary_artist_groups)
        ? view.primary_artist_groups
        : [];
      const primaryName = String(
        primaryGroups[0]?.artist || primaryGroups[0]?.artist_display || '',
      ).trim();
      return String(view.selected_artist || '').trim() === expected
        && String(view.query || '').trim() === ''
        && primaryGroups.length === 1
        && primaryName === expected
        && String(location.searchParams.get('artist') || '').trim() === expected
        && !location.searchParams.has('q')
        && !runtimeState?.ui?.pendingSelectedArtistReconcileTimer
        && !runtimeState?.ui?.activeViewRequestUrl
        && !runtimeState?.ui?.pendingViewTransition;
    }, {
      timeout: options.timeout || 30000,
    }, String(expectedArtist || '').trim());
  }

  async readSidebarSelectionSnapshot() {
    // parity-check: allow-read-only-measurement-evaluate -- failure-only snapshot of production selection and mounted sidebar rows
    return this.page.evaluate((sidebarArtistSelector) => {
      const runtime = typeof state !== 'undefined' ? state : null;
      const view = runtime?.view || {};
      return {
        query: view.query,
        selectedArtist: view.selected_artist,
        relatedArtists: view.related_artists,
        allArtistsActive: view.all_artists_active,
        pendingSelectedArtist: runtime?.ui?.pendingSidebarSelectedArtist,
        pendingAllArtists: runtime?.ui?.pendingSidebarAllArtistsActive,
        pendingRevealArtist: runtime?.ui?.pendingSidebarRevealArtist,
        pendingViewTransition: Boolean(runtime?.ui?.pendingViewTransition),
        scanPageReturnContext: Boolean(runtime?.ui?.scanPageReturnContext),
        rows: Array.from(document.querySelectorAll(sidebarArtistSelector), row => ({
          artist: row.getAttribute('data-sidebar-artist'),
          classes: row.className,
          current: row.getAttribute('aria-current'),
        })),
      };
    }, this.sidebarArtistSelector);
  }

  async readRuntimeSidebarArtistNames({ field = 'display' } = {}) {
    // parity-check: allow-read-only-measurement-evaluate -- the runtime view behind the virtualized sidebar: a search's whole list, or one window of the root tree (0374)
    const held = await this.page.evaluate(() => ({
      rows: Array.isArray(state?.view?.artists_sidebar) ? state.view.artists_sidebar : [],
      start: state?.view?.artists_sidebar_start,
      count: Number(state?.view?.artist_count || 0),
    }));
    const name = item => String((field === 'artist' ? '' : item?.artist_display) || item?.artist || '').trim();
    if (!Number.isSafeInteger(held.start)) return held.rows.map(name).filter(Boolean);
    // The root tree, read window by window from the sidebar's own route.
    const rows = [];
    while (rows.length < held.count) {
      const data = await this.readArtistTreeWindow({ start: rows.length, size: 200 });
      if (!data.artists.length) break;
      rows.push(...data.artists);
    }
    // The window the page holds shows its own rows (a save it is still writing).
    rows.splice(held.start, held.rows.length, ...held.rows);
    return rows.map(name).filter(Boolean);
  }

  async readArtistTreeWindow(params) {
    // parity-check: allow-read-only-measurement-evaluate -- the production artist tree window URL for the view's scope
    const url = await this.page.evaluate(query => buildSidebarArtistWindowUrl(state.view, query), params);
    const response = await authenticatedPageGet(this.page, new URL(url, this.page.url()).href, {
      headers: { Accept: 'application/json' },
    });
    const body = await response.text();
    if (!response.ok()) throw new Error(`Artist tree window ${url} failed ${response.status()}: ${body.slice(0, 300)}`);
    const data = JSON.parse(body);
    if (!Array.isArray(data.artists)) throw new Error(`Artist tree window ${url} has no artists`);
    return data;
  }

  async readSidebarViewportRows() {
    // parity-check: allow-read-only-measurement-evaluate -- the artist rows a person sees in the scrolled tree, with their rank and unobscured geometry
    return this.page.evaluate(({ listSelector, playerSelector }) => {
      const list = document.querySelector(listSelector);
      if (!list) return null;
      const owner = list.clientHeight > 0 && list.scrollHeight > list.clientHeight + 1 ? list : list.closest('.sidebar');
      const bounds = owner.getBoundingClientRect();
      const player = document.querySelector(playerSelector)?.getBoundingClientRect();
      const top = Math.max(0, bounds.top);
      const bottom = Math.min(window.innerHeight, bounds.bottom, player && player.height ? player.top : Infinity);
      const rows = [...list.querySelectorAll('[data-sidebar-artist]')].map(row => {
        const rect = row.getBoundingClientRect();
        return {
          artist: row.getAttribute('data-sidebar-artist'),
          label: String(row.textContent || '').replace(/\s+/gu, ' ').trim(),
          rank: Number(row.getAttribute('data-sidebar-virtual-index') ?? -1),
          top: rect.top,
          bottom: rect.bottom,
        };
      }).filter(row => row.bottom > top && row.top < bottom);
      return {
        viewport: { top, bottom },
        scrollTop: owner.scrollTop,
        scrollHeight: owner.scrollHeight,
        clientHeight: owner.clientHeight,
        rows,
      };
    }, { listSelector: this.sidebarListSelector, playerSelector: this.globalPlayerSelector });
  }

  async readArtistTreeHeldState() {
    // parity-check: allow-read-only-measurement-evaluate -- what the sidebar holds of the tree, for a failure message
    return this.page.evaluate((listSelector) => {
      const element = document.querySelector(listSelector);
      const list = element?.albumHavenSidebarArtistList;
      const owner = element && (element.clientHeight > 0 && element.scrollHeight > element.clientHeight + 1
        ? element : element.closest('.sidebar'));
      const held = Array.isArray(state?.view?.artists_sidebar) ? state.view.artists_sidebar : [];
      return {
        listLength: list?.length ?? null,
        windowed: Boolean(list?.windowed),
        viewStart: state?.view?.artists_sidebar_start ?? null,
        viewArtistCount: state?.view?.artist_count ?? null,
        heldRows: held.length,
        lastHeld: held.slice(-2).map(item => item?.artist),
        mountedRows: element ? element.querySelectorAll('[data-sidebar-artist]').length : 0,
        scrollTop: owner?.scrollTop ?? null,
        scrollHeight: owner?.scrollHeight ?? null,
        clientHeight: owner?.clientHeight ?? null,
      };
    }, this.sidebarListSelector);
  }

  async scrollArtistTreeToRank(rank) {
    // parity-check: allow-read-only-measurement-evaluate -- aim native wheel input at the tree's visible scroll owner
    const position = await this.page.evaluate(({ listSelector, index }) => {
      const list = document.querySelector(listSelector);
      const owner = list && (list.clientHeight > 0 && list.scrollHeight > list.clientHeight + 1 ? list : list.closest('.sidebar'));
      if (!owner) return null;
      const bounds = owner.getBoundingClientRect();
      const listTop = owner === list ? 0 : list.getBoundingClientRect().top - bounds.top + owner.scrollTop;
      return {
        x: (Math.max(0, bounds.left) + Math.min(window.innerWidth, bounds.right)) / 2,
        y: (Math.max(0, bounds.top) + Math.min(window.innerHeight, bounds.bottom)) / 2,
        delta: listTop + index * 47 - owner.scrollTop,
      };
    }, { listSelector: this.sidebarListSelector, index: rank });
    if (!position) throw new Error('Artist Tree scroll viewport is not visible');
    await this.page.mouse.move(position.x, position.y);
    await this.page.mouse.wheel(0, position.delta);
  }

  async readArtistTreeRank(artist) {
    const targetArtist = String(artist || '').trim();
    // parity-check: allow-read-only-measurement-evaluate -- an artist's position in the sidebar's list, and whether the list is a window of the root tree (0374)
    const held = await this.page.evaluate(({ selector, target }) => {
      const list = document.querySelector(selector)?.albumHavenSidebarArtistList;
      return {
        index: list ? list.findIndex(item => String(item?.artist || '') === target) : -1,
        windowed: Boolean(list?.windowed),
      };
    }, { selector: this.sidebarListSelector, target: targetArtist });
    if (held.index >= 0 || !held.windowed) return held.index;
    const data = await this.readArtistTreeWindow({ artist: targetArtist, size: 1 });
    return Number.isSafeInteger(data.artist_rank) ? data.artist_rank : -1;

  }
}
