import { BasePage } from './basePage.js';
import { AlbumTrackTable } from './components/albumTrackTable.js';

function exactNormalizedText(value) {
  const escaped = String(value || '').trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`^\\s*${escaped.replace(/\\s+/g, '\\s+')}\\s*$`, 'u');
}

export class ArtistPageSettings extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.button = page.locator(this.buttonSelector);
    this.menu = page.locator(this.menuSelector);
    this.familyToggle = page.locator('[data-gallery-bar-action="artist-family"]');
    this.familyPanel = page.locator('#artist-family-panel');
    this.combineSimilarArtistsButton = page.locator(this.combineSimilarArtistsButtonSelector);
    this.nonAlbumTracksButton = page.locator(this.nonAlbumTracksButtonSelector);
    // Library-wide Loose Tracks opens only from the Custom Collections tree's All Loose Tracks row (owner NAV-01; the
    // #159 merge kept the follow-on's view rail, 43c09cd6c, 6de0470d4). Its search dot rides the view rail's
    // Custom Collections button, the tree that holds it.
    this.libraryWideNonAlbumTracksButton = page.locator('#sidebar-list [data-open-loose-tracks]:visible');
    this.looseTracksSearchDotButton = page.locator(
      '#shell-navigation-rail .library-navigation-mode-rail [data-library-navigation-mode="custom-collections"]',
    );
    this.customCollectionsModeButton = page.locator('[data-library-navigation-mode="custom-collections"]:visible').first();
    this.libraryViewsEdge = page.getByRole('button', { name: 'Show library views', exact: true });
    this.allLooseTracksTreeItem = page.locator('#sidebar-list [data-open-loose-tracks]');
    this.nonAlbumTracksTitle = page.locator('#non-album-modal-title');
    this.clearNonAlbumSelectionButton = page.locator('[data-clear-non-album-track-selection="1"]');
    this.selectedNonAlbumTrackRows = page.locator('#non-album-modal .album-track-table__row--selected');
    this.nonAlbumTracksModal = page.locator(this.nonAlbumTracksModalSelector);
    this.nonAlbumTracksSubtitle = page.locator('#non-album-modal-subtitle');
    this.tagEditorModal = page.locator('#tag-editor-modal');
    this.nonAlbumTrackRows = page.locator(this.nonAlbumTrackRowSelector);
    this.nonAlbumTrackTitles = page.locator(this.nonAlbumTrackTitleSelector);
    this.nonAlbumTrackSections = this.nonAlbumTracksModal.locator('.album-track-table__disc');
    this.nonAlbumTrackSectionTitles = this.nonAlbumTracksModal.locator('.album-track-table__disc-title');
    this.nonAlbumTrackTable = this.nonAlbumTracksModal.locator('.album-track-table');
    this.nonAlbumTrackTotal = this.nonAlbumTracksModal.locator('.album-track-table__total');
    this.nonAlbumTracksTableHost = page.locator('#non-album-modal-table');
    this.nonAlbumTracksHostTrackTable = this.nonAlbumTracksTableHost.locator('.album-track-table');
    this.looseTracksPartialNote = this.nonAlbumTracksTableHost.locator('[data-loose-tracks-partial-note]');
    this.nonAlbumSelectionCount = page.locator('#non-album-modal [data-non-album-selection-count]');
    this.looseTracksPreparationNote = this.nonAlbumTracksModal.locator('[data-loose-tracks-preparation-note]');
    this.nonAlbumCompactTables = this.nonAlbumTracksModal.getByRole('table');
    this.nonAlbumColumnHeaders = this.nonAlbumTracksModal.getByRole('columnheader');
    this.nonAlbumPlayCells = this.nonAlbumTracksModal.locator('.compact-data-table-row [data-cdt-column="number"] .album-track-table__play');
    this.nonAlbumNumberCells = this.nonAlbumTracksModal.locator('.compact-data-table-row [data-cdt-column="number"]');
    this.nonAlbumTrackCells = this.nonAlbumTracksModal.locator('.compact-data-table-row [data-cdt-column="title"]');
    this.nonAlbumPathCells = this.nonAlbumTracksModal.locator('.compact-data-table-row [data-cdt-column="path"]');
    this.nonAlbumPathColumnHeaders = this.nonAlbumTracksModal.getByRole('columnheader', { name: 'File path', exact: true });
    this.nonAlbumProblemCells = this.nonAlbumTracksModal.locator('.compact-data-table-row [data-cdt-column="problem"]');
    this.nonAlbumDurationCells = this.nonAlbumTracksModal.locator('.compact-data-table-row [data-cdt-column="duration"]');
    // Owner-approved (2026-11-29): the Loose Tracks page header is its page gallery bar.
    this.nonAlbumHeader = this.nonAlbumTracksModal.locator('#non-album-modal-header');
    this.nonAlbumHeaderActions = this.nonAlbumHeader.locator('.album-details-header__action');
    this.nonAlbumHeaderFolderActions = this.nonAlbumHeader.locator('.album-details-header__action-icon--folder');
    this.nonAlbumDialog = this.nonAlbumTracksModal.locator('.non-album-modal-dialog');
    this.nonAlbumSectionHeadings = this.nonAlbumTracksModal.locator('summary.album-track-table__disc-heading');
    this.nonAlbumLoadingRows = this.nonAlbumTracksModal.locator('.album-track-table__row--skeleton');
    this.nonAlbumProblemButtons = this.nonAlbumTracksModal.locator('[data-open-track-problematic="1"]');
    this.nonAlbumBusyTable = this.nonAlbumTracksModal.locator('.album-track-table[aria-busy="true"]');
    this.nonAlbumSubtitle = page.locator('#non-album-modal-subtitle');
    this.nonAlbumAlbumTrackTable = new AlbumTrackTable(this.nonAlbumTracksModal);
    this.nonAlbumPageHeader = page.locator('#non-album-modal-header');
    this.galleryHeader = page.locator('[data-gallery-bar-instance="gallery"]');
    this.mobilePageHeader = page.locator('#mobile-page-header');
    this.nonAlbumTracksEditTagsButton = this.nonAlbumTracksModal.getByRole('button', {
      name: 'Edit tags',
      exact: true,
    });
  }

  get buttonSelector() {
    return '[data-gallery-bar-action="album-types"]';
  }

  get menuSelector() {
    return '#gallery-album-types-menu';
  }

  get combineSimilarArtistsButtonSelector() {
    return '#artist-family-panel [data-toggle-combine-similar-artists="1"]';
  }

  get nonAlbumTracksButtonSelector() {
    return '#gallery-album-types-menu [data-open-non-album-tracks="1"]';
  }

  get nonAlbumTracksModalSelector() {
    return '#non-album-modal';
  }

  get nonAlbumTrackRowSelector() {
    return '#non-album-modal [data-track-row-path]';
  }

  nonAlbumTrackRowByTitle(title) {
    return this.nonAlbumTrackRows.filter({
      has: this.page.locator('.album-track-table__title').filter({ hasText: exactNormalizedText(title) }),
    });
  }

  get nonAlbumTrackTitleSelector() {
    return '#non-album-modal [data-track-row-path] .album-track-table__title';
  }

  // The shared GalleryBar's text runs and leading control (helpers/looseTracksFrames.js readHeaderGeometry).
  get headerGeometrySelectors() {
    return {
      title: '.gallery-bar__title',
      titleText: '.gallery-bar__title > [data-gallery-context-name]',
      summary: '.gallery-bar__summary',
      leading: '.non-album-modal-back:not([hidden]), [data-mobile-back]:not([hidden]), #mobile-back-button:not([hidden])',
    };
  }

  // What the Loose Tracks frame recorder (helpers/looseTracksFrames.js) reads.
  get looseTracksFrameSelectors() {
    return {
      nonAlbumOption: this.nonAlbumTracksButtonSelector,
      // Every side-bar way to library-wide Loose Tracks: the Custom Collections view buttons and its All Loose Tracks row.
      libraryWideButtons: '#shell-navigation-rail [data-library-navigation-mode="custom-collections"], #sidebar-list [data-open-loose-tracks]',
      looseTracksPage: this.nonAlbumTracksModalSelector,
      loader: '#library-loader',
      loaderTitle: '#library-loader-title',
      preparationNote: '[data-loose-tracks-preparation-note]',
      subtitle: '#non-album-modal-subtitle',
      rows: this.nonAlbumTrackRowSelector,
      emptyState: `${this.nonAlbumTracksModalSelector} .utility-empty-state:not([data-loose-tracks-preparation-note])`,
    };
  }

  get countSelector() {
    return '.gallery-options-count';
  }

  get combineStateCountSelector() {
    return this.countSelector;
  }

  async waitForNonAlbumTracksHydrated(options = {}) {
    await this.waitForPageCondition(() => (
      typeof state !== 'undefined' && Boolean(state.view)
      && state.view.non_album_tracks_deferred === false
    ), { timeout: options.timeout || 10000 });
  }

  // The selected artist's Album Types answer (has it loose tracks?) has arrived; its track list loads only on open.
  async waitForArtistNonAlbumAvailabilityHydrated(options = {}) {
    await this.waitForPageCondition(() => (
      typeof hasHydratedArtistNonAlbumAvailability === 'function' && hasHydratedArtistNonAlbumAvailability()
    ), { timeout: options.timeout || 10000 });
  }

  async readLibraryWideSearchIndicatorWidth() {
    // parity-check: allow-read-only-measurement-evaluate measures the visible search-match dot.
    // The ActionButton component draws the one indicator dot on ::before (button-component.css, 05944324e).
    return this.looseTracksSearchDotButton.evaluate(node => getComputedStyle(node, '::before').width);
  }

  customCollectionTreeItem(collectionName) {
    return this.page.locator(`#sidebar-list [data-open-custom-collection=${JSON.stringify(collectionName)}]`);
  }

  nonAlbumTrackRowByTitle(trackTitle) {
    return this.nonAlbumTrackRows.filter({
      has: this.page.locator('.album-track-table__title').filter({
        hasText: new RegExp(`^\\s*${String(trackTitle).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`, 'u'),
      }),
    });
  }

  // A Loose Tracks row's "!": shown only for a track Problematic Files lists.
  looseTrackProblemButton(trackTitle) {
    return this.nonAlbumTrackRowByTitle(trackTitle).locator('[data-open-track-problematic]');
  }

  nonAlbumTrackSecondaryByTitle(trackTitle) {
    return this.nonAlbumTrackRowByTitle(trackTitle).locator('.album-track-table__secondary');
  }

  nonAlbumTrackTitleByTitle(trackTitle) {
    return this.nonAlbumTrackRowByTitle(trackTitle).locator('.album-track-table__title');
  }

  // The row's quieter second line: the track's artist, and its year when known.
  nonAlbumTrackSecondLineByTitle(trackTitle) {
    return this.nonAlbumTrackRowByTitle(trackTitle).locator('.album-track-table__secondary');
  }

  nonAlbumTrackPathByTitle(trackTitle) {
    return this.nonAlbumTrackRowByTitle(trackTitle).locator('[data-cdt-column="path"]');
  }

  nonAlbumTrackPathTextByTitle(trackTitle) {
    return this.nonAlbumTrackPathByTitle(trackTitle).locator('.album-track-table__path');
  }

  nonAlbumTrackPlayButtonByTitle(trackTitle) {
    return this.nonAlbumTrackRowByTitle(trackTitle).locator('.album-track-table__play');
  }

  nonAlbumTrackNumberByTitle(trackTitle) {
    return this.nonAlbumTrackRowByTitle(trackTitle).locator('[data-cdt-column="number"]');
  }

  // Where a Loose Tracks row sits against the scrolling track area and the page header above it, and whether
  // the row itself is what shows at its top and bottom edges (nothing pinned over it, nothing clipped).
  async readNonAlbumTrackRowExposure(trackTitle) {
    // parity-check: allow-read-only-measurement-evaluate -- reads the row's box against its scroller and header
    return this.nonAlbumTrackRowByTitle(trackTitle).evaluate((row) => {
      const box = row.getBoundingClientRect();
      const scroller = row.closest('.non-album-modal-table-wrap').getBoundingClientRect();
      const header = document.getElementById('non-album-modal-header').getBoundingClientRect();
      const shows = (y) => row.contains(document.elementFromPoint(box.left + (box.width / 2), y));
      return {
        top: box.top,
        bottom: box.bottom,
        scrollerTop: scroller.top,
        scrollerBottom: scroller.bottom,
        headerBottom: header.bottom,
        topEdgeShows: shows(box.top + 1),
        bottomEdgeShows: shows(box.bottom - 1),
      };
    });
  }

  nonAlbumTrackRowByPath(trackPath) {
    return this.nonAlbumTracksModal.locator(`[data-track-row-path=${JSON.stringify(String(trackPath))}]`);
  }

  nonAlbumSectionByTitle(title) {
    return this.nonAlbumTracksModal
      .locator('details.album-track-table__disc--collapsible')
      .filter({ has: this.page.getByText(title, { exact: true }) });
  }

  nonAlbumSectionSummaryByTitle(title) {
    return this.nonAlbumSectionByTitle(title).locator('summary');
  }

  nonAlbumTrackCellByTitle(trackTitle) {
    return this.nonAlbumTrackRowByTitle(trackTitle).locator('[data-cdt-column="title"]');
  }

  nonAlbumPlayButtonByTitle(trackTitle) {
    return this.nonAlbumTrackRowByTitle(trackTitle).getByRole('button', {
      name: 'Play track',
      exact: true,
    });
  }

  async readNonAlbumDialogWidth() {
    const box = await this.nonAlbumDialog.boundingBox();
    return Number(box?.width || 0);
  }

  async readNonAlbumPlayToTrackGap(trackTitle) {
    const [playButtonBox, trackCellBox] = await Promise.all([
      this.nonAlbumPlayButtonByTitle(trackTitle).boundingBox(),
      this.nonAlbumTrackCellByTitle(trackTitle).boundingBox(),
    ]);
    if (!playButtonBox || !trackCellBox) return null;
    return trackCellBox.x - (playButtonBox.x + playButtonBox.width);
  }

  async readFirstNonAlbumHeaderAlignment() {
    const table = this.nonAlbumCompactTables.first();
    const firstRow = table.getByRole('row').nth(1);
    const [trackHeader, pathHeader, trackCell, pathCell] = await Promise.all([
      table.getByRole('columnheader', { name: 'Track', exact: true }).boundingBox(),
      table.getByRole('columnheader', { name: 'File path', exact: true }).boundingBox(),
      firstRow.locator('[data-cdt-column="title"]').boundingBox(),
      firstRow.locator('[data-cdt-column="path"]').boundingBox(),
    ]);
    if (!trackHeader || !pathHeader || !trackCell || !pathCell) return null;
    return {
      trackOffset: Math.abs(trackHeader.x - trackCell.x),
      pathOffset: Math.abs(pathHeader.x - pathCell.x),
    };
  }

  problemButtonForNonAlbumTrack(trackTitle) {
    return this.nonAlbumTrackRowByTitle(trackTitle).getByRole('button', {
      name: 'Open this track in Problematic Files',
      exact: true,
    });
  }
}
