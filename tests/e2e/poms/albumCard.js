import { parseVisibleAlbumMetadata } from '../helpers/visibleAlbumMetadata.js';
import { BasePage } from './basePage.js';
import { SmallAlert } from './components/smallAlert.js';

function normalizedTextPattern(value) {
  const escaped = String(value || '').trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return escaped.replace(/\\s+/g, '\\s+');
}

function exactNormalizedText(value) {
  return new RegExp(`^\\s*${normalizedTextPattern(value)}\\s*$`, 'u');
}

function normalizeVisibleText(value) {
  return String(value || '').replace(/\s+/g, ' ').trim();
}

// The identity of an album the scan gives no year (its tracks name more than one): its card shows no
// year and its Album Details header leaves the year out.
export const ALBUM_WITHOUT_YEAR = 'without year';
// Header text after the artist and album must not start with a year.
const NO_LEADING_YEAR = '(?!\\d{4}(?:\\s*•|\\s*$))';

export class AlbumCard extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.cards = page.locator(this.cardSelector);
    this.detailsButtons = page.locator(this.detailsButtonSelector);
    this.coverImages = page.locator(this.coverImageSelector);
    this.visibleCoverPlaceholders = page.locator(`${this.cardSelector} ${this.coverPlaceholderWithinCardSelector}:visible`);
    this.visibleTitles = page.locator(`${this.cardSelector}:visible ${this.titleButtonSelector}`);
    this.contextMenu = page.locator('#album-card-context-menu');
    this.contextEditTags = this.contextMenu.getByRole('button', {
      name: 'Edit Tags',
      exact: true,
    });
  }

  // "Mark as a version" asks for the other release in the shared app-form dialog.
  get versionPickerDialog() {
    return this.page.locator('#app-form-modal');
  }

  get versionPickerTargets() {
    return this.versionPickerDialog.locator('[data-version-picker-target]');
  }

  get versionPickerSave() {
    return this.versionPickerDialog.locator('#app-form-submit');
  }

  get versionPickerClose() {
    return this.versionPickerDialog.locator('#app-form-close');
  }

  contextMenuItem(label) {
    return this.contextMenu.getByRole('button', { name: label, exact: true });
  }

  get cardSelector() {
    return '#artist-groups .album-card';
  }

  get detailsButtonSelector() {
    return '#artist-groups [data-open-tracklist="1"]';
  }

  get titleButtonSelector() {
    return '.album-title-button';
  }

  get detailsButtonWithinCardSelector() {
    return '.album-title-button[data-open-tracklist="1"]';
  }

  get coverImageSelector() {
    return '#artist-groups .album-card .cover img';
  }

  get trackModalSelector() {
    return '#track-modal';
  }

  get trackModal() {
    return this.page.locator(this.trackModalSelector);
  }

  get trackModalTitleSelector() {
    return '#track-modal-title';
  }

  get trackModalTrackRowSelector() {
    return '#track-modal [data-track-row-path]';
  }

  get coverImageWithinCardSelector() {
    return '.cover img';
  }

  get coverPlaceholderWithinCardSelector() {
    return '.cover-placeholder';
  }

  get emptyArtboxWithinCardSelector() {
    return '[data-album-artbox-state="empty"]';
  }

  get subtitleWithinCardSelector() {
    return '.album-subtitle';
  }

  get durationWithinCardSelector() {
    return '.album-length';
  }

  get trackCountWithinCardSelector() {
    return '.track-count';
  }

  get yearWithinCardSelector() {
    return '.gallery-card__year, .album-year, .album-subtitle:not(.gallery-card__metadata)';
  }

  get ratingRowWithinCardSelector() {
    return '.rating-row';
  }

  get ratingStarsWithinCardSelector() {
    return '.rating-row .stars';
  }

  get ratingStarsWithinRowSelector() {
    return '.stars';
  }

  get ratingTextWithinCardSelector() {
    return '.rating-row .rating-text';
  }

  get ratingTextWithinRowSelector() {
    return '.rating-text';
  }

  get ratingStarWithinCardSelector() {
    return '.rating-row .stars .star';
  }

  get ratingStarWithinRowSelector() {
    return '.stars .star';
  }

  get ratingFilledStarWithinCardSelector() {
    return '.rating-row .stars .star.filled';
  }

  get ratingEmptyStarWithinCardSelector() {
    return '.rating-row .stars .star:not(.filled)';
  }

  cardAt(index) {
    return this.cards.nth(index);
  }

  detailsButtonAt(index) {
    return this.detailsButtons.nth(index);
  }

  cardByAlbumName(albumName) {
    return this.cards.filter({
      has: this.page.locator(this.titleButtonSelector).filter({ hasText: exactNormalizedText(albumName) }),
    });
  }

  cardByArtistAndAlbum(artistName, albumName, options = {}) {
    return this.cardsByArtistAndAlbum(artistName, albumName, options).first();
  }

  async readCoverImageReadinessByArtistAndAlbum(artistName, albumName) {
    const images = this.cardsByArtistAndAlbum(artistName, albumName, { visible: true })
      .first()
      .locator(this.coverImageWithinCardSelector);
    // parity-check: allow-read-only-measurement-evaluate -- atomically read one resolved production cover image
    return images.evaluateAll((resolvedImages) => {
      if (resolvedImages.length !== 1) return { ready: false };
      const [image] = resolvedImages;
      const productionSrc = String(
        image.getAttribute('data-production-cover-src') || '',
      ).trim();
      const renderedSrc = String(image.getAttribute('src') || '').trim();
      const currentSrc = String(image.currentSrc || '').trim();
      const visualState = String(
        image.getAttribute('data-cover-visual-state') || '',
      ).trim();
      const resolveSource = (value) => (value ? new URL(value, document.baseURI).href : '');
      const resolvedProductionSrc = resolveSource(productionSrc);
      const resolvedRenderedSrc = resolveSource(renderedSrc);
      const resolvedCurrentSrc = resolveSource(currentSrc);
      const productionUrl = resolvedProductionSrc ? new URL(resolvedProductionSrc) : null;
      const renderedUrl = resolvedRenderedSrc ? new URL(resolvedRenderedSrc) : null;
      const committedProductionBlob = renderedUrl?.protocol === 'blob:'
        && renderedUrl.origin === new URL(document.baseURI).origin
        && productionUrl?.origin === renderedUrl.origin
        && productionUrl.pathname.startsWith('/cover/');
      const sourceCoherent = Boolean(
        resolvedProductionSrc
        && (resolvedRenderedSrc === resolvedProductionSrc || committedProductionBlob)
        && (!resolvedCurrentSrc || resolvedCurrentSrc === resolvedRenderedSrc)
      );
      return {
        currentSrc,
        productionSrc,
        ready: image instanceof HTMLImageElement
          && image.complete
          && image.naturalWidth > 0
          && visualState === 'ready'
          && sourceCoherent,
        renderedSrc,
        sourceCoherent,
        visualState,
      };
    });
  }

  get singleArtistContextNameSelector() {
    return '[data-gallery-context-name]';
  }

  get singleArtistContextSelector() {
    return '[data-gallery-bar-instance="gallery"][data-gallery-context-kind="single-artist"]';
  }

  sectionByArtistHeading(artistHeading) {
    const normalizedHeading = exactNormalizedText(artistHeading);
    const explicitSection = this.page.locator('#artist-groups .artist-section').filter({
      has: this.page.locator('.artist-name').filter({ hasText: normalizedHeading }),
    });
    const singleArtistContext = this.page.locator(this.singleArtistContextSelector).filter({
      has: this.page.locator('[data-gallery-context-name]').filter({ hasText: normalizedHeading }),
    });
    const singleArtistSection = singleArtistContext
      .locator('xpath=following::*[@id="artist-groups"][1]')
      .locator(':scope > .artist-section:only-child:not(:has(.artist-name))');
    // All-artists search results with one artist render that artist's section without a heading;
    // its cards name the artist.
    const unheadedOnlyArtistSection = this.page
      .locator('#artist-groups > .artist-section:only-child:not(:has(.artist-name))')
      .filter({
        has: this.page.locator('.gallery-card__artist').filter({ hasText: normalizedHeading }),
        hasNot: this.page.locator('.gallery-card__artist').filter({ hasNotText: normalizedHeading }),
      });
    return explicitSection.or(singleArtistSection).or(unheadedOnlyArtistSection).first();
  }

  cardsByArtistAndAlbum(artistName, albumName, options = {}) {
    return this.sectionByArtistHeading(artistName)
      .locator(options.visible ? '.album-card:visible' : '.album-card').filter({
      has: this.page.locator(this.titleButtonSelector).filter({ hasText: exactNormalizedText(albumName) }),
    });
  }

  cardByIdentity(artistName, albumName, year, options = {}) {
    if (year === ALBUM_WITHOUT_YEAR) {
      return this.cardsByArtistAndAlbum(artistName, albumName, options).filter({
        hasNot: this.page.locator(this.yearWithinCardSelector),
      });
    }
    return this.cardsByArtistAndAlbum(artistName, albumName, options).filter({
      has: this.page.locator(this.yearWithinCardSelector).filter({
        hasText: new RegExp(`(?:^|·\\s*)${String(year).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*$`, 'u'),
      }),
    });
  }

  coverImageByAlbumName(albumName) {
    return this.page.locator('#artist-groups .album-card:visible').filter({
      has: this.page.locator(this.titleButtonSelector).filter({ hasText: exactNormalizedText(albumName) }),
    }).locator(this.coverImageWithinCardSelector).first();
  }

  coverPlaceholderByAlbumName(albumName) {
    return this.page.locator('#artist-groups .album-card:visible').filter({
      has: this.page.locator(this.titleButtonSelector).filter({ hasText: exactNormalizedText(albumName) }),
    }).locator(this.coverPlaceholderWithinCardSelector).first();
  }

  artboxByAlbumName(albumName) {
    return this.cardByAlbumName(albumName).locator('.album-artbox').first();
  }

  /** The named card's height and whether its title stays inside the card. */
  async readTitleFit(albumName) {
    // parity-check: allow-read-only-measurement-evaluate -- measure the rendered card and its title box
    return this.cardByAlbumName(albumName).first().evaluate((card, titleSelector) => {
      const cardBox = card.getBoundingClientRect();
      const titleBox = card.querySelector(titleSelector).getBoundingClientRect();
      return {
        cardWidth: Math.round(cardBox.width),
        cardHeight: Math.round(cardBox.height),
        insideCard: titleBox.left >= cardBox.left - 0.5 && titleBox.right <= cardBox.right + 0.5
          && titleBox.bottom <= cardBox.bottom + 0.5,
      };
    }, this.titleButtonSelector);
  }

  focusVisibleWithinCard(card) {
    return card.locator(':focus-visible');
  }

  emptyArtboxMarkByAlbumName(albumName) {
    return this.artboxByAlbumName(albumName).locator('.album-artbox__missing-mark svg');
  }

  get duplicateMarkers() {
    return this.cards.locator('.gallery-source-action--duplicate');
  }

  duplicateMarkerByAlbumName(albumName) {
    return this.cardByAlbumName(albumName).locator('.gallery-source-action--duplicate');
  }

  /** Selectors the read-only frame recorders sample. */
  get frameSelectors() {
    return {
      card: this.cardSelector,
      title: this.titleButtonSelector,
      artbox: '.album-artbox',
      missingAlert: '[data-small-alert="error"]',
    };
  }

  missingAlertByAlbumName(albumName) {
    return new SmallAlert(this.cardByAlbumName(albumName).locator('[data-small-alert="error"]').first());
  }

  async readCoverPlaceholderAppearance(albumName) {
    // parity-check: allow-read-only-measurement-evaluate -- inspect a real coverless card's palette treatment
    return this.coverPlaceholderByAlbumName(albumName).evaluate((placeholder) => {
      const style = getComputedStyle(placeholder);
      return {
        backgroundImage: style.backgroundImage,
        borderColor: style.borderColor,
        color: style.color,
      };
    });
  }

  async readAlbumArtboxAppearance(albumName) {
    // parity-check: allow-read-only-measurement-evaluate -- inspect the shared AlbumArtbox empty-state treatment
    return this.artboxByAlbumName(albumName).evaluate((artbox) => {
      const style = getComputedStyle(artbox);
      const bounds = artbox.getBoundingClientRect();
      return {
        state: artbox.getAttribute('data-album-artbox-state'),
        backgroundImage: style.backgroundImage,
        color: style.color,
        width: bounds.width,
        height: bounds.height,
        missingMarkVisible: Boolean(
          artbox.querySelector('.album-artbox__missing-mark')?.getClientRects().length,
        ),
      };
    });
  }

  async readFirstVisibleCoverPlaceholderAppearance() {
    // parity-check: allow-read-only-measurement-evaluate -- inspect a rendered coverless card's palette treatment
    return this.visibleCoverPlaceholders.first().evaluate((placeholder) => {
      const style = getComputedStyle(placeholder);
      const card = placeholder.closest('.album-card');
      return {
        album: String(card?.querySelector('.album-title-button')?.textContent || '').trim(),
        backgroundImage: style.backgroundImage,
        borderColor: style.borderColor,
        color: style.color,
      };
    });
  }

  visibleDetailsButtonByAlbumName(albumName) {
    return this.page.locator('#artist-groups .album-card:visible').filter({
      has: this.page.locator(this.titleButtonSelector).filter({ hasText: exactNormalizedText(albumName) }),
    }).locator(this.detailsButtonWithinCardSelector).first();
  }

  detailsButtonByArtistAndAlbum(artistName, albumName) {
    return this.cardsByArtistAndAlbum(artistName, albumName, { visible: true })
      .locator(this.detailsButtonWithinCardSelector)
      .first();
  }

  async clickDetailsByIdentity(artistName, albumName, year) {
    const card = this.cardByIdentity(artistName, albumName, year);
    await card.locator(this.detailsButtonWithinCardSelector).click();
  }

  async readRequestKeyByIdentity(artistName, albumName, year) {
    const card = this.cardByIdentity(artistName, albumName, year);
    const requestKey = String(
      await card.locator(this.detailsButtonWithinCardSelector).getAttribute('data-album-key') || '',
    ).trim();
    if (!requestKey) {
      throw new Error(`Album card ${artistName} / ${albumName} / ${year} has no request key.`);
    }
    return requestKey;
  }

  async waitForOpenDetailsIdentity(artistName, albumName, year, options = {}) {
    const timeout = options.timeout || 30000;
    await this.page.locator(this.trackModalSelector).waitFor({ state: 'visible', timeout });
    await this.page.locator(this.trackModalTrackRowSelector).first().waitFor({
      state: 'visible',
      timeout,
    });
    await this.waitForOpenDetailsHeaderIdentity(artistName, albumName, year, { timeout });
  }

  async readOpenDetailsHeaderIdentity() {
    const header = this.page.locator('#track-modal .album-details-header');
    const layout = String(await header.getAttribute('data-album-details-layout') || '').trim();
    const title = normalizeVisibleText(await this.page.locator(this.trackModalTitleSelector).textContent());
    const subtitle = normalizeVisibleText(await this.page.locator('#track-modal-subtitle').textContent());
    return { layout, title, subtitle };
  }

  async waitForOpenDetailsHeaderIdentity(artistName, albumName, year, options = {}) {
    const timeout = options.timeout || 30000;
    const artist = normalizeVisibleText(artistName);
    const album = normalizeVisibleText(albumName);
    const yearless = year === ALBUM_WITHOUT_YEAR;
    const normalizedYear = yearless ? '' : normalizeVisibleText(year);
    const yearPattern = yearless ? NO_LEADING_YEAR : `${normalizedTextPattern(normalizedYear)}(?:\\s*•|\\s*$)`;
    const header = this.page.locator('#track-modal .album-details-header');
    await header.waitFor({ state: 'visible', timeout });
    const layout = String(await header.getAttribute('data-album-details-layout') || '').trim();
    const title = layout === 'editorial_canvas'
      ? album
      : [artist, album, ...(layout === 'classic_bar' ? [normalizedYear] : [])].filter(Boolean).join(' • ');
    await this.page.locator(this.trackModalTitleSelector).filter({
      hasText: exactNormalizedText(title),
    }).waitFor({ state: 'visible', timeout });
    if (layout !== 'classic_bar') {
      await this.page.locator('#track-modal-subtitle').filter({
        hasText: new RegExp(
          layout === 'editorial_canvas'
            ? `^\\s*${normalizedTextPattern(artist)}\\s*${yearless ? `(?:$|•\\s*${yearPattern})` : `•\\s*${yearPattern}`}`
            : `^\\s*${yearPattern}`,
          'u',
        ),
      }).waitFor({ state: 'visible', timeout });
    }
  }

  async isOpenDetailsIdentity(artistName, albumName, year) {
    if (!await this.page.locator(this.trackModalSelector).isVisible()) return false;
    const artist = normalizeVisibleText(artistName);
    const album = normalizeVisibleText(albumName);
    const { layout, title, subtitle } = await this.readOpenDetailsHeaderIdentity();
    if (year === ALBUM_WITHOUT_YEAR) {
      if (layout === 'classic_bar') return title === `${artist} • ${album}` || title === `${artist} - ${album}`;
      const noLeadingYear = new RegExp(`^${NO_LEADING_YEAR}`, 'u');
      if (layout === 'stacked_bar') return title === `${artist} • ${album}` && noLeadingYear.test(subtitle);
      if (layout === 'editorial_canvas') {
        return title === album && (subtitle === artist
          || (subtitle.startsWith(`${artist}•`) && noLeadingYear.test(subtitle.slice(artist.length + 1))));
      }
      return false;
    }
    const normalizedYear = normalizeVisibleText(year);
    if (layout === 'classic_bar') {
      return title === `${artist} • ${album} • ${normalizedYear}`
        || title === `${artist} - ${album} - ${normalizedYear}`;
    }
    if (layout === 'stacked_bar') {
      return title === `${artist} • ${album}`
        && (subtitle === normalizedYear || subtitle.startsWith(`${normalizedYear}•`));
    }
    if (layout === 'editorial_canvas') {
      return title === album
        && (subtitle === `${artist}•${normalizedYear}`
          || subtitle.startsWith(`${artist}•${normalizedYear}•`));
    }
    return false;
  }

  detailsButtonByAlbumName(albumName) {
    return this.cardByAlbumName(albumName).locator(this.detailsButtonWithinCardSelector);
  }

  async readVisibleMetadata(card) {
    const currentMetadata = card.locator('.gallery-card__metadata');
    if (await currentMetadata.count()) {
      const artist = currentMetadata.locator('.gallery-card__artist');
      const year = currentMetadata.locator('.gallery-card__year');
      return parseVisibleAlbumMetadata(
        await artist.count() ? await artist.textContent() : '',
        await year.count() ? await year.textContent() : '',
      );
    }
    const subtitle = await card.locator(this.subtitleWithinCardSelector).first().textContent();
    const separateYear = card.locator('.album-year');
    return parseVisibleAlbumMetadata(subtitle,
      await separateYear.count() ? await separateYear.first().textContent() : null);
  }

  async readVisibleMetadataByAlbumName(albumName) {
    return this.readVisibleMetadata(this.cardByAlbumName(albumName).first());
  }

  subtitleByAlbumName(albumName) {
    return this.cardByAlbumName(albumName).locator(this.subtitleWithinCardSelector).first();
  }

  async readMetadataByAlbumName(albumName) {
    return this.readVisibleMetadata(this.cardByAlbumName(albumName));
  }

  trackCountByAlbumName(albumName) {
    return this.cardByAlbumName(albumName).locator(this.trackCountWithinCardSelector).first();
  }

  yearByAlbumName(albumName) {
    return this.cardByAlbumName(albumName).locator(this.yearWithinCardSelector).first();
  }

  ratingRowByArtistAndAlbum(artistName, albumName) {
    return this.cardByArtistAndAlbum(artistName, albumName, { visible: true })
      .locator(this.ratingRowWithinCardSelector);
  }

  ratingStarsByArtistAndAlbum(artistName, albumName) {
    return this.cardByArtistAndAlbum(artistName, albumName, { visible: true })
      .locator(this.ratingStarsWithinCardSelector);
  }

  ratingTextByArtistAndAlbum(artistName, albumName) {
    return this.cardByArtistAndAlbum(artistName, albumName, { visible: true })
      .locator(this.ratingTextWithinCardSelector);
  }

  ratingStarPositionsByArtistAndAlbum(artistName, albumName) {
    return this.cardByArtistAndAlbum(artistName, albumName, { visible: true })
      .locator(this.ratingStarWithinCardSelector);
  }

  ratingFilledStarsByArtistAndAlbum(artistName, albumName) {
    return this.cardByArtistAndAlbum(artistName, albumName, { visible: true })
      .locator(this.ratingFilledStarWithinCardSelector);
  }

  ratingEmptyStarsByArtistAndAlbum(artistName, albumName) {
    return this.cardByArtistAndAlbum(artistName, albumName, { visible: true })
      .locator(this.ratingEmptyStarWithinCardSelector);
  }
}
