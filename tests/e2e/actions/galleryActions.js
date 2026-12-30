import { startLooks, waitForState } from '../helpers/clockScope.js';
import { expect } from '../helpers/clockExpect.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { startFrameStateRecorder } from '../helpers/frameStateRecorder.js';

export function evaluateMountedAlbumWindowTransition({
  editedAlbumNames,
  initialCards,
  settledCards,
}) {
  const editedNames = editedAlbumNames instanceof Set
    ? editedAlbumNames
    : new Set(editedAlbumNames || []);
  const toIdentity = (card) => ({
    album: card.album,
    key: card.key,
    nodeId: card.nodeId,
    year: card.year,
  });
  const isEdited = (card) => editedNames.has(String(card.album || '').trim());
  const initialUnrelated = (initialCards || []).filter((card) => !isEdited(card));
  const settledUnrelated = (settledCards || []).filter((card) => !isEdited(card));
  const initialKeys = new Set(initialUnrelated.map((card) => card.key));
  const settledKeys = new Set(settledUnrelated.map((card) => card.key));
  const sharedInitial = initialUnrelated
    .filter((card) => settledKeys.has(card.key))
    .map(toIdentity);
  const sharedSettled = settledUnrelated
    .filter((card) => initialKeys.has(card.key))
    .map(toIdentity);
  const removed = initialUnrelated
    .filter((card) => !settledKeys.has(card.key))
    .map(toIdentity);
  const added = settledUnrelated
    .filter((card) => !initialKeys.has(card.key))
    .map(toIdentity);
  const suffixKeys = (cards, count) => (
    count > 0 ? cards.slice(-count).map((card) => card.key) : []
  );
  const initialEditedCount = (initialCards || []).filter(isEdited).length;
  const settledEditedCount = (settledCards || []).filter(isEdited).length;
  return {
    added,
    addedAtSuffix: JSON.stringify(added.map((card) => card.key))
      === JSON.stringify(suffixKeys(settledUnrelated, added.length)),
    boundaryChangeBudget: Math.abs(settledEditedCount - initialEditedCount),
    boundaryChangeCount: added.length + removed.length,
    removed,
    removedAtSuffix: JSON.stringify(removed.map((card) => card.key))
      === JSON.stringify(suffixKeys(initialUnrelated, removed.length)),
    sharedInitial,
    sharedSettled,
  };
}

export function isCompleteSearchPaint(payload, paint, seededAlbumKeys) {
  const groups = ['artist_groups', 'primary_artist_groups', 'family_artist_groups']
    .flatMap(field => Array.isArray(payload?.[field]) ? payload[field] : []);
  const expectedKeys = [...new Set(groups.flatMap(group => group.albums || [])
    .map(album => String(album.key || '').trim()).filter(Boolean))].sort();
  const seededKeys = seededAlbumKeys === undefined ? null
    : [...new Set((Array.isArray(seededAlbumKeys) ? seededAlbumKeys : [])
      .map(key => String(key || '').trim()).filter(Boolean))].sort();
  return expectedKeys.length > 0
    && (seededKeys === null || (seededKeys.length > 0
      && JSON.stringify(expectedKeys) === JSON.stringify(seededKeys)))
    && String(payload?.payload_tier || 'full') === 'full'
    && paint?.payloadTier === 'full'
    && paint.partial === false
    && String(paint.query || '').trim() === String(payload.query || '').trim()
    && JSON.stringify(paint.albumKeys) === JSON.stringify(expectedKeys);
}

export function resolveSearchExpectedCard(payload, expectedQuery, expectedArtist = '') {
  const query = String(expectedQuery || '').trim();
  const artistName = String(expectedArtist || '').trim();
  const payloadQuery = String(payload?.query || '').trim();
  const payloadTier = String(payload?.payload_tier || 'full').trim();
  if (payloadQuery !== query || payloadTier !== 'full') {
    throw new Error(`Expected an exact full payload for query "${query}".`);
  }
  const groups = [
    ...(Array.isArray(payload?.primary_artist_groups) ? payload.primary_artist_groups : []),
    ...(Array.isArray(payload?.family_artist_groups) ? payload.family_artist_groups : []),
    ...(Array.isArray(payload?.artist_groups) ? payload.artist_groups : []),
  ];
  for (const group of groups) {
    const artist = String(group?.artist_display || group?.artist || '').trim();
    const album = String(group?.albums?.[0]?.name || group?.albums?.[0]?.title || '').trim();
    if (artist && album && (!artistName || artist === artistName)) return { album, artist };
  }
  throw new Error(
    `The exact full payload for query "${query}" had no expected card for "${artistName}".`,
  );
}

export function readVisibleGalleryCoverReadiness(selectors) {
  const toRect = (rect) => ({
    left: Number(rect.left || 0),
    top: Number(rect.top || 0),
    right: Number(rect.right || 0),
    bottom: Number(rect.bottom || 0),
    width: Number(rect.width || 0),
    height: Number(rect.height || 0),
  });
  const intersects = (rect, viewport) => (
    rect.width > 0
    && rect.height > 0
    && viewport.width > 0
    && viewport.height > 0
    && rect.right > viewport.left
    && rect.left < viewport.right
    && rect.bottom > viewport.top
    && rect.top < viewport.bottom
  );
  const galleryScroll = document.querySelector(selectors.galleryScrollSelector);
  const scrollerRect = galleryScroll instanceof HTMLElement
    ? toRect(galleryScroll.getBoundingClientRect())
    : null;
  const ready = [];
  const unready = [];
  const excluded = [];

  for (const [index, card] of Array.from(document.querySelectorAll(selectors.albumCardSelector)).entries()) {
    if (!(card instanceof HTMLElement)) continue;
    const cardRect = toRect(card.getBoundingClientRect());
    const titleNode = card.querySelector(selectors.titleSelector);
    const title = String(
      titleNode?.textContent
      || card.getAttribute('data-gallery-card-key')
      || `album card ${index + 1}`,
    ).trim();
    const coverImage = card.querySelector(selectors.coverImageSelector);
    const placeholder = card.querySelector(selectors.coverPlaceholderSelector)
      || (selectors.allowEmptyArtwork
        ? card.querySelector(selectors.emptyArtboxSelector)
        : null);
    const visual = coverImage instanceof HTMLImageElement
      ? coverImage
      : (placeholder instanceof HTMLElement ? placeholder : null);
    if (!(visual instanceof HTMLElement)) {
      excluded.push({
        title,
        reason: 'cover visual missing',
        cardRect,
        visualRect: null,
      });
      continue;
    }
    const visualRect = toRect(visual.getBoundingClientRect());
    const visualIntersects = scrollerRect !== null && intersects(visualRect, scrollerRect);
    if (
      !(visualRect.width > 0 && visualRect.height > 0)
      || (selectors.requireVisible && !visualIntersects)
    ) {
      excluded.push({
        title,
        reason: !(visualRect.width > 0 && visualRect.height > 0)
          ? 'cover visual has no rendered area'
          : 'cover visual outside gallery viewport',
        cardRect,
        visualRect,
      });
      continue;
    }

    const entry = {
      title,
      kind: coverImage instanceof HTMLImageElement ? 'image' : 'placeholder',
      cardRect,
      visualRect,
      visualState: String(visual.getAttribute('data-cover-visual-state') || ''),
      ariaHidden: String(visual.getAttribute('aria-hidden') || ''),
    };
    let isReady = false;
    let reason = '';
    let details = {};
    if (coverImage instanceof HTMLImageElement) {
      details = {
        complete: Boolean(coverImage.complete),
        naturalWidth: Number(coverImage.naturalWidth || 0),
        currentSrc: String(coverImage.currentSrc || ''),
        productionSrc: String(coverImage.getAttribute('data-production-cover-src') || '').trim(),
        loading: String(coverImage.getAttribute('loading') || ''),
      };
      isReady = coverImage.complete && coverImage.naturalWidth > 0;
      reason = isReady ? 'decoded image' : 'image pending decode';
      if (isReady && selectors.requireLocalImage) {
        try {
          const url = new URL(details.productionSrc, window.location.href);
          isReady = Boolean(details.productionSrc)
            && url.origin === window.location.origin
            && url.pathname.startsWith('/cover/');
          reason = isReady ? 'decoded local image' : 'decoded image lacks local cover authority';
        } catch {
          isReady = false;
          reason = 'invalid production cover source';
        }
      }
    } else {
      const style = globalThis.getComputedStyle(placeholder);
      const deferred = placeholder.classList.contains('cover-placeholder-deferred');
      const visiblyStyled = style.display !== 'none'
        && style.visibility !== 'hidden'
        && style.visibility !== 'collapse'
        && Number(style.opacity || 1) > 0;
      details = {
        deferred,
        display: style.display,
        visibility: style.visibility,
        opacity: style.opacity,
      };
      const nativeEmpty = selectors.allowEmptyArtwork
        && placeholder.getAttribute('data-album-artbox-state') === 'empty';
      isReady = (selectors.allowPlaceholder || nativeEmpty) && !deferred && visiblyStyled;
      reason = isReady ? 'final visible placeholder' : 'placeholder is not an allowed final state';
    }
    (isReady ? ready : unready).push({ ...entry, ...details, reason });
  }

  const schedulerSource = globalThis.__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__ || {};
  const scheduler = Object.fromEntries(
    Object.entries(schedulerSource)
      .filter(([, value]) => ['string', 'number', 'boolean'].includes(typeof value)),
  );
  const candidateCount = ready.length + unready.length;
  if (selectors.shownArtist) {
    // Is this artist's gallery the one on screen? A card counts exactly as it does for the covers wait above. The
    // app hides the scroller (display: none) in the task that starts a view load, so nothing in a gallery that is
    // being replaced has a box. A load whose answer the app drops shows the old gallery again with the new row
    // selected; hence the app's applied view (read, never written) must be the awaited one, with no load pending.
    const rendered = (element) => {
      const rect = element.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    };
    const headingShown = Array.from(document.querySelectorAll(selectors.artistHeadingSelector))
      .some((element) => (element.textContent || '').trim() === selectors.shownArtist && rendered(element));
    const app = typeof state === 'undefined' ? null : state;
    const shown = {
      // What a person sees.
      scrollerShown: scrollerRect !== null && scrollerRect.width > 0 && scrollerRect.height > 0,
      visibleCards: candidateCount,
      headingShown,
      // The guard, from the app's state.
      loadPending: Boolean(app?.ui?.pendingViewTransition),
      appliedArtist: String(app?.view?.selected_artist || '').trim(),
      appliedQuery: String(app?.view?.query || '').trim(),
    };
    if (selectors.snapshot) return shown;
    return shown.scrollerShown && shown.visibleCards >= 1 && shown.headingShown && Boolean(app?.view) && !shown.loadPending
      && (shown.appliedArtist === selectors.shownArtist
        || (Boolean(selectors.shownQuery) && shown.appliedQuery === selectors.shownQuery));
  }
  const result = selectors.requireVisible && scrollerRect === null
    ? false
    : (
      candidateCount >= selectors.minimumCount
      && (
        selectors.allowPlaceholder
          ? ready.length >= selectors.minimumCount
          : unready.length === 0
      )
    );
  if (!selectors.snapshot) return result;
  return {
    result,
    candidateCount,
    readyCount: ready.length,
    unreadyCount: unready.length,
    scrollerRect,
    ready,
    unready,
    excluded,
    scheduler,
  };
}

export function planGalleryScrollAway(scrollState) {
  const maxScrollTop = Math.max(0, Number(scrollState?.maxScrollTop || 0));
  const currentScrollPosition = Math.min(maxScrollTop, Math.max(0, Number(scrollState?.scrollTop || 0)));
  const clientHeight = Math.max(0, Number(scrollState?.clientHeight || 0));
  const availableAbove = currentScrollPosition;
  const availableBelow = maxScrollTop - currentScrollPosition;
  const direction = availableBelow >= availableAbove ? 1 : -1;
  const availableDistance = direction > 0 ? availableBelow : availableAbove;
  if (!(availableDistance >= 1)) {
    throw new Error('Gallery cannot move away from the target album in either direction.');
  }
  return {
    deltaY: direction * Math.max(maxScrollTop, clientHeight, 1),
    direction,
    minimumScrollDelta: Math.min(120, availableDistance),
  };
}

// What is on screen, not what the server has answered: an optimistic card (a save still held) is shown once
// it is attached, inside the gallery viewport and unobscured.
export function classifyShownAlbumCard(viewportState = {}) {
  if (!viewportState.attached) return { status: 'retryable', reason: 'card not attached' };
  if (!viewportState.intersects) return { status: 'retryable', reason: 'card outside the gallery viewport' };
  if (!viewportState.exposed) return { status: 'retryable', reason: 'card obscured' };
  return { status: 'ready', reason: 'card shown' };
}

export function classifyGalleryAlbumTargetState(snapshot = {}) {
  const expectedArtist = String(snapshot.expectedArtist || '').trim();
  const expectedAlbum = String(snapshot.expectedAlbum || '').trim();
  const expectedQuery = String(snapshot.expectedQuery || '').trim();
  const retryableChecks = [
    [Boolean(String(snapshot.activeRequestUrl || '').trim()), 'active request'],
    [Boolean(snapshot.busy), 'busy runtime'],
    [Boolean(snapshot.activeLoader), 'active loader'],
    [Boolean(snapshot.pendingViewTransition), 'pending view transition'],
    [String(snapshot.inputQuery || '').trim() !== expectedQuery, 'input query mismatch'],
    [String(snapshot.locationQuery || '').trim() !== expectedQuery, 'location query mismatch'],
    [String(snapshot.canonicalQuery || '').trim() !== expectedQuery, 'canonical query mismatch'],
    [Boolean(snapshot.startupHydrating), 'startup hydration'],
    [snapshot.canonicalApplied === false, 'canonical result not applied'],
    [Boolean(snapshot.canonicalMatch) && snapshot.canonicalReadyMatch === false, 'canonical membership awaiting applied evidence'],
    [Boolean(snapshot.canonicalMatch) && !snapshot.attachedMatch, 'canonical match awaiting virtual attachment'],
  ];
  const retryable = retryableChecks.find(([matches]) => matches);
  if (retryable) {
    return { status: 'retryable', reason: retryable[1] };
  }
  if (snapshot.canonicalMatch && snapshot.attachedMatch) {
    return { status: 'ready', reason: 'expected album attached' };
  }
  if (snapshot.canonicalInventoryComplete === false) {
    return { status: 'retryable', reason: 'incomplete canonical inventory' };
  }

  const observedState = { ...snapshot };
  const error = new Error(
    `Settled gallery cannot satisfy expected album "${expectedAlbum}" for artist "${expectedArtist}". `
    + `Observed state: ${JSON.stringify(observedState)}`,
  );
  error.observedState = observedState;
  throw error;
}

export class GalleryActions {
  constructor(galleryPage) {
    this.galleryPage = galleryPage;
  }

  async goto(pathname = '/?surface=albums') {
    await this.galleryPage.goto(pathname);
  }

  async waitForContextName(name, options = {}) {
    await expect(this.galleryPage.galleryContextName).toHaveText(name, {
      timeout: options.timeout || 60000,
    });
  }

  async readArtistContextMetadata() {
    return {
      countries: await this.galleryPage.galleryContextCountryPills.allInnerTexts(),
      genres: await this.galleryPage.galleryContextGenrePills.allInnerTexts(),
    };
  }

  async readArtistContextLayout() {
    // Owner-approved (2026-11-29): the two-line artist header keeps name, info and country on the title line
    // and puts "N albums • genre" on the summary line below it.
    const {
      artistInfoTrigger, galleryContext, galleryContextMetadata, galleryContextName,
      galleryContextSummaryCount, galleryContextSummaryDivider, page,
    } = this.galleryPage;
    const box = async (locator) => (await locator.isVisible() ? locator.boundingBox() : null);
    const [context, name, info, metadata, count] = await Promise.all([
      box(galleryContext), box(galleryContextName), box(artistInfoTrigger),
      box(galleryContextMetadata), box(galleryContextSummaryCount),
    ]);
    const titleBoxes = [name, info, metadata];
    const viewport = page.viewportSize();
    const within = (outer, inner) => Boolean(outer && inner
      && inner.x >= outer.x - 1 && inner.y >= outer.y - 1
      && inner.x + inner.width <= outer.x + outer.width + 1
      && inner.y + inner.height <= outer.y + outer.height + 1);
    const overlapsNameLine = (candidate) => Boolean(name && candidate
      && candidate.y < name.y + name.height && candidate.y + candidate.height > name.y);
    return {
      name: String(await galleryContextName.textContent() || '').trim(),
      infoLabel: await artistInfoTrigger.getAttribute('aria-label'),
      // An artist without a genre yet has no divider after its count.
      divider: await galleryContextSummaryDivider.count()
        // parity-check: allow-read-only-measurement-evaluate -- read the rendered divider between the count and genre
        ? (await galleryContextSummaryDivider.evaluate((element) => (
          getComputedStyle(element, '::before').content
        ))).replace(/^none$/u, '').replace(/^['"]|['"]$/gu, '')
        : '',
      albumCount: String(await galleryContextSummaryCount.textContent() || '').trim(),
      titleLineAligned: titleBoxes.every(overlapsNameLine),
      // The summary line (the album count) sits below the whole title line.
      metadataBelowTitle: Boolean(count
        && count.y >= Math.max(...titleBoxes.filter(Boolean).map((item) => item.y + item.height)) - 1),
      unclipped: [name, info, metadata, count].every((item) => within(context, item))
        && Boolean(context && viewport && context.y >= -1
          && context.y + context.height <= viewport.height + 1),
    };
  }

  async openArtistInfoPanel(artist = null) {
    const trigger = artist
      ? this.galleryPage.familyArtistInfoTrigger(artist)
      : this.galleryPage.artistInfoTrigger;
    await trigger.click();
    await expect(this.galleryPage.artistInfoPanel).toBeVisible();
  }

  async openFirstArtistHeadingInfoPanel() {
    await this.galleryPage.firstArtistHeadingInfoTrigger.click();
    await expect(this.galleryPage.artistInfoPanel).toBeVisible();
    return String(await this.galleryPage.artistInfoHeading.textContent() || '').trim();
  }

  async readArtistInfoPlace() {
    return this.galleryPage.readArtistInfoPlace();
  }

  // Turns the wheel over the open artist panel's text, as a reader does.
  async wheelArtistInfoText(deltaY) {
    await this.galleryPage.artistInfoBody.hover();
    await this.galleryPage.page.mouse.wheel(0, deltaY);
  }

  // Turns the wheel over the panel's text where the text cannot scroll further, and gives the page the time to
  // scroll anything else for it; there is no change of the text to wait for.
  async wheelArtistInfoTextPastItsEnd(deltaY) {
    if (deltaY) await this.wheelArtistInfoText(deltaY);
    await this.galleryPage.page.waitForTimeout(300);
  }

  // Turns the wheel over the open artist panel's heading, a part of the panel that does not scroll.
  async wheelOverArtistInfoHeading(deltaY) {
    await this.galleryPage.artistInfoHeading.hover();
    await this.galleryPage.page.mouse.wheel(0, deltaY);
  }

  // Turns the wheel over the gallery, at a point right of the open artist panel.
  async wheelOverGalleryBesideArtistInfo(deltaY) {
    const { panel, window: view } = await this.galleryPage.readArtistInfoPlace();
    await this.galleryPage.page.mouse.move(Math.round((panel.right + view.width) / 2), Math.round((panel.top + panel.bottom) / 2));
    await this.galleryPage.page.mouse.wheel(0, deltaY);
  }

  // Runs `movement` with the artist panel open and waits until the panel stands still. Returns the frames painted
  // meanwhile and where the panel is then; the panel is still open and names the same artist.
  async watchArtistInfoWhile(movement, heading) {
    const recording = await this.galleryPage.startArtistInfoFrames();
    await movement();
    let last = null;
    await expect.poll(async () => {
      const { panel } = await this.galleryPage.readArtistInfoPlace();
      const still = Boolean(last) && ['left', 'right', 'top', 'bottom'].every((side) => panel[side] === last[side]);
      last = panel;
      return still;
    }, { message: 'the artist panel stands still', timeout: 5000, intervals: [250] }).toBe(true);
    // parity-check: allow-read-only-measurement-evaluate -- stop the read-only frame recorder and return its samples
    const frames = await recording.evaluate(current => current.stop());
    await recording.dispose();
    await expect(this.galleryPage.artistInfoPanel).toBeVisible();
    await expect(this.galleryPage.artistInfoHeading).toHaveText(heading);
    return { frames, place: await this.galleryPage.readArtistInfoPlace() };
  }

  async readArtistInfoSnapshot() {
    const links = await this.galleryPage.artistInfoLinks.all();
    const identities = await this.galleryPage.artistInfoIdentities.count()
      ? String(await this.galleryPage.artistInfoIdentities.textContent() || '').trim()
      : '';
    return {
      heading: String(await this.galleryPage.artistInfoHeading.textContent() || '').trim(),
      taggedAsLines: (await this.galleryPage.artistInfoTaggedAsLines.allTextContents()).map((value) => value.trim()),
      countries: (await this.galleryPage.artistInfoCountryPills.allTextContents()).map((value) => value.trim()),
      genres: (await this.galleryPage.artistInfoGenrePills.allTextContents()).map((value) => value.trim()),
      identities,
      identityRows: (await this.galleryPage.artistInfoIdentityRows.allTextContents()).map((value) => value.trim()),
      links: (await Promise.all(links.map(async (link) => (
        await link.isVisible() ? link.getAttribute('href') : null
      )))).filter(Boolean),
    };
  }

  async closeArtistInfoPanel() {
    await this.galleryPage.page.keyboard.press('Escape');
    await expect(this.galleryPage.artistInfoPanel).toBeHidden();
  }

  async clickFirstAlbumDetails() {
    await this.galleryPage.albumDetailsButtons.first().click();
  }

  async clickAlbumDetailsAt(index) {
    await this.galleryPage.albumCard.detailsButtonAt(index).click();
  }

  // The first album details button wholly inside the gallery's visible area: its index among the rendered cards' and its box.
  async firstAlbumDetailsInView() {
    const view = await this.galleryPage.galleryScroll.boundingBox();
    const buttons = this.galleryPage.albumDetailsButtons;
    const count = await buttons.count();
    for (let index = 0; index < count; index += 1) {
      const box = await buttons.nth(index).boundingBox();
      if (box && box.y >= view.y && box.y + box.height <= view.y + view.height) return { index, box };
    }
    throw new Error('no album details button is wholly in view');
  }

  // Opens that album's details; returns its card's index among the rendered cards.
  async clickFirstAlbumDetailsInView() {
    const { index } = await this.firstAlbumDetailsInView();
    await this.galleryPage.albumDetailsButtons.nth(index).click();
    return index;
  }

  async clickAlbumDetailsByAlbumName(albumName) {
    await this.galleryPage.albumCard.detailsButtonByAlbumName(albumName).first().click();
  }

  async clickRevealedAlbumDetailsByAlbumName(albumName) {
    const button = this.galleryPage.albumCard.detailsButtonByAlbumName(albumName).first();
    await this.revealInGalleryByWheel(button);
    await button.click();
  }

  // After an Edit Tags save the gallery holds its scroll position until the user
  // scrolls; Playwright's own scroll-into-view is not user input and is undone.
  async revealInGalleryByWheel(locator, options = {}) {
    for (let attempt = 0; attempt < 3; attempt += 1) {
      const [targetBox, galleryBox] = await Promise.all([
        locator.boundingBox(),
        this.galleryPage.galleryScroll.boundingBox(),
      ]);
      if (!targetBox || !galleryBox) return;
      const below = targetBox.y + targetBox.height - (galleryBox.y + galleryBox.height);
      const above = galleryBox.y - targetBox.y;
      const deltaY = below > 0 ? Math.ceil(below) + 24 : above > 0 ? -(Math.ceil(above) + 24) : 0;
      if (!deltaY) return;
      const { scrollTop } = await this.readGalleryScrollState();
      await this.scrollGalleryBy(deltaY, options);
      await this.galleryPage.waitForGalleryScrollMovement(scrollTop, Math.sign(deltaY), {
        timeout: options.timeout || 5000,
      });
    }
  }

  async waitForGalleryReady(options = {}) {
    const minimumCards = options.minimumCards === undefined
      ? 1
      : Math.max(1, Number(options.minimumCards) || 1);
    const readReadiness = (selectors) => {
      const visibleCards = Array.from(document.querySelectorAll(selectors.albumCardSelector))
        .filter((card) => {
          if (!(card instanceof HTMLElement) || card.hidden) return false;
          const bounds = card.getBoundingClientRect();
          return bounds.width > 0 && bounds.height > 0;
        });
      const metrics = window.__ALBUM_HAVEN_STARTUP_METRICS__ || {};
      const refreshFinished = Boolean(metrics.initialRefreshCompleted)
        || Boolean(metrics.marks?.initial_refresh_complete);
      const libraryLoader = document.querySelector(selectors.libraryLoaderSelector);
      const loaderHidden = !(libraryLoader instanceof HTMLElement) || libraryLoader.hidden;
      const startupProgress = document.querySelector(selectors.startupProgressSelector);
      const startupProgressHidden = !(startupProgress instanceof HTMLElement) || startupProgress.hidden;
      const navigationSettled = typeof state !== 'undefined' && !state.busy
        && !state.ui?.activeViewRequestUrl && !state.ui?.pendingViewRequest;
      if (selectors.snapshot) return {
        visibleCards: visibleCards.length,
        minimumCards: selectors.minimumCards,
        refreshFinished,
        loaderHidden,
        startupProgressHidden,
        navigationSettled,
        metrics,
      };
      return visibleCards.length >= selectors.minimumCards
        && refreshFinished
        && loaderHidden
        && startupProgressHidden
        && navigationSettled;
    };
    const selectors = {
      albumCardSelector: this.galleryPage.albumCard.cardSelector,
      libraryLoaderSelector: this.galleryPage.libraryLoaderSelector,
      startupProgressSelector: this.galleryPage.startupProgressSelector,
      minimumCards,
    };
    try {
      await this.galleryPage.waitForPageCondition(readReadiness, {
        timeout: options.timeout || 60000,
      }, selectors);
    } catch (error) {
      let snapshot;
      try {
        // parity-check: allow-read-only-measurement-evaluate -- failure-only gallery readiness diagnostics
        snapshot = await this.galleryPage.page.evaluate(readReadiness, { ...selectors, snapshot: true });
      } catch (snapshotError) {
        snapshot = { error: String(snapshotError?.message || snapshotError) };
      }
      throw new Error("Gallery did not become ready. " + JSON.stringify(snapshot), { cause: error });
    }
  }

  async expectCentralLoaderHidden(options = {}) {
    await expect(this.galleryPage.libraryLoader).toBeHidden({
      timeout: options.timeout || 30000,
    });
  }

  async waitForVisibleGalleryCoversLoaded(options = {}) {
    const minimumCount = Number(options.minimumCount || 6);
    const requireVisible = options.requireVisible ?? true;
    const allowPlaceholder = options.allowPlaceholder === true;
    const allowEmptyArtwork = options.allowEmptyArtwork === true;
    const placeholderScenario = String(options.placeholderScenario || '').trim();
    if (allowPlaceholder && !placeholderScenario) {
      throw new Error('allowPlaceholder requires a named placeholderScenario for an intentional no-art fixture.');
    }
    const requireLocalImage = options.requireLocalImage ?? process.env.PLAYWRIGHT_REAL_APP === '1';
    const selectors = {
      albumCardSelector: this.galleryPage.albumCard.cardSelector,
      coverImageSelector: this.galleryPage.albumCard.coverImageWithinCardSelector,
      coverPlaceholderSelector: this.galleryPage.albumCard.coverPlaceholderWithinCardSelector,
      emptyArtboxSelector: this.galleryPage.albumCard.emptyArtboxWithinCardSelector,
      titleSelector: this.galleryPage.albumCard.titleButtonSelector,
      galleryScrollSelector: this.galleryPage.galleryScrollSelector,
      minimumCount,
      requireVisible,
      allowPlaceholder,
      allowEmptyArtwork,
      requireLocalImage,
    };
    try {
      // parity-check: allow-read-only-measurement-evaluate -- wait for visible decoded cover evidence
      await this.galleryPage.waitForPageCondition(readVisibleGalleryCoverReadiness, {
        timeout: options.timeout || 60000,
      }, selectors);
    } catch (error) {
      let snapshot = { error: 'readiness snapshot unavailable' };
      try {
        // parity-check: allow-read-only-measurement-evaluate -- failure-only cover readiness diagnostics
        snapshot = await this.galleryPage.page.evaluate(
          readVisibleGalleryCoverReadiness,
          { ...selectors, snapshot: true },
        );
      } catch (snapshotError) {
        snapshot = { error: String(snapshotError?.message || snapshotError) };
      }
      throw new Error(
        `Visible gallery covers did not become ready. ${JSON.stringify(snapshot)}`,
        { cause: error },
      );
    }
  }

  async waitForInitialAllArtistsSections(options = {}) {
    await this.galleryPage.waitForPageCondition((selectors) => {
      const galleryScroll = document.querySelector(selectors.galleryScrollSelector);
      const headings = document.querySelectorAll(selectors.artistHeadingSelector).length;
      const sidebarArtists = document.querySelectorAll(selectors.sidebarArtistSelector).length;
      const allArtistsActiveLink = document.querySelector(selectors.allArtistsActiveSelector);
      const locationSearch = String(location.search || '');
      const expectedQuery = String(selectors.expectedQuery || '');
      const queryMatches = !expectedQuery || locationSearch.includes(`q=${encodeURIComponent(expectedQuery)}`);
      const scrolls = !(galleryScroll instanceof HTMLElement)
        ? false
        : galleryScroll.scrollHeight > galleryScroll.clientHeight;
      return !location.search.includes('artist=')
        && queryMatches
        && allArtistsActiveLink instanceof HTMLElement
        && headings >= 1
        && (headings >= selectors.minimumHeadingCount || sidebarArtists >= selectors.minimumHeadingCount)
        && galleryScroll instanceof HTMLElement
        && (
          !selectors.requireScrollable
          || scrolls
        );
    }, {
      timeout: options.timeout || 30000,
    }, {
      galleryScrollSelector: this.galleryPage.galleryScrollSelector,
      artistHeadingSelector: this.galleryPage.artistHeadingSelector,
      sidebarArtistSelector: this.galleryPage.sidebarArtistSelector,
      allArtistsActiveSelector: this.galleryPage.allArtistsActiveSelector,
      minimumHeadingCount: Number(options.minimumHeadingCount || 4),
      expectedQuery: String(options.expectedQuery || ''),
      requireScrollable: options.requireScrollable !== false,
    });
  }

  async readInitialAllArtistsReadinessSnapshot(options = {}) {
    const galleryScrollPresent = await this.galleryPage.galleryScroll.count() > 0;
    const scrollMetrics = galleryScrollPresent ? await this.readGalleryScrollState() : {
      scrollTop: 0,
      clientHeight: 0,
      maxScrollTop: 0,
    };
    // parity-check: allow-read-only-measurement-evaluate -- runtime startup telemetry read only
    const runtime = await this.galleryPage.page.evaluate(() => ({
      appBusy: Boolean(globalThis.appState?.busy),
      activeViewRequestUrl: String(globalThis.appState?.ui?.activeViewRequestUrl || ''),
      startupMarkNames: Object.keys(globalThis.__ALBUM_HAVEN_STARTUP_METRICS__?.marks || {}).sort(),
    }));
    const locationSearch = new URL(this.galleryPage.page.url()).search;
    const expectedQuery = String(options.expectedQuery || '');
    const scrollHeight = scrollMetrics.clientHeight + scrollMetrics.maxScrollTop;
    return {
      locationSearch,
      queryMatches: !expectedQuery || locationSearch.includes(`q=${encodeURIComponent(expectedQuery)}`),
      allArtistsActive: await this.galleryPage.allArtistsActiveLink.count() > 0,
      headingCount: await this.galleryPage.artistHeadings.count(),
      sidebarArtistCount: await this.galleryPage.sidebarArtists.count(),
      minimumHeadingCount: Number(options.minimumHeadingCount || 4),
      galleryScrollPresent,
      scrollHeight,
      clientHeight: scrollMetrics.clientHeight,
      scrolls: scrollMetrics.maxScrollTop > 0,
      requireScrollable: options.requireScrollable !== false,
      ...runtime,
    };
  }

  async waitForInitialRefreshCompleted(options = {}) {
    await this.galleryPage.waitForPageCondition(() => {
      const metrics = window.__ALBUM_HAVEN_STARTUP_METRICS__ || {};
      return Boolean(metrics.initialRefreshCompleted) || Boolean(metrics.marks?.initial_refresh_complete);
    }, {
      timeout: options.timeout || 60000,
    });
  }

  async waitForInitialVisibleRefreshCompleted(options = {}) {
    await this.galleryPage.waitForPageCondition(() => {
      const metrics = window.__ALBUM_HAVEN_STARTUP_METRICS__ || {};
      return Boolean(metrics.initialVisibleRefreshCompleted)
        || Boolean(metrics.marks?.initial_visible_refresh_complete)
        || Boolean(metrics.initialRefreshCompleted)
        || Boolean(metrics.marks?.initial_refresh_complete);
    }, {
      timeout: options.timeout || 60000,
    });
  }

  // requireShownGallery: the artist's gallery is on screen (readVisibleGalleryCoverReadiness, shownArtist). The plain
  // check reads only what the page holds, and so passes on a gallery that is being replaced. A clock that ends
  // here asks for the shown gallery, or for the exclusive view where the artist has no family sections.
  async waitForSelectedArtistGallery(artistName, options = {}) {
    if (options.requireShownGallery) {
      const selectors = {
        albumCardSelector: this.galleryPage.albumCard.cardSelector,
        coverImageSelector: this.galleryPage.albumCard.coverImageWithinCardSelector,
        coverPlaceholderSelector: this.galleryPage.albumCard.coverPlaceholderWithinCardSelector,
        emptyArtboxSelector: this.galleryPage.albumCard.emptyArtboxWithinCardSelector,
        titleSelector: this.galleryPage.albumCard.titleButtonSelector,
        galleryScrollSelector: this.galleryPage.galleryScrollSelector,
        artistHeadingSelector: this.galleryPage.artistHeadingSelector,
        requireVisible: true,
        shownArtist: artistName,
        shownQuery: String(options.queryValue || '').trim(),
      };
      try {
        // parity-check: allow-read-only-measurement-evaluate -- reads boxes and the app's applied view
        await this.galleryPage.waitForPageCondition(readVisibleGalleryCoverReadiness, {
          timeout: options.timeout || 30000,
        }, selectors);
      } catch (error) {
        let shown = null;
        try {
          // parity-check: allow-read-only-measurement-evaluate -- failure-only: which condition did not hold
          shown = await this.galleryPage.page.evaluate(readVisibleGalleryCoverReadiness, { ...selectors, snapshot: true });
        } catch {
          throw error;
        }
        const missing = [
          !shown.scrollerShown && 'the gallery is hidden',
          !(shown.visibleCards >= 1) && 'no album card is visible in it',
          !shown.headingShown && 'the artist\'s heading has no box',
          shown.loadPending && 'a view load is pending',
          shown.appliedArtist !== artistName && !(selectors.shownQuery && shown.appliedQuery === selectors.shownQuery)
            && `the app's applied view is not this artist (artist "${shown.appliedArtist}", query "${shown.appliedQuery}")`,
        ].filter(Boolean);
        throw new Error(
          `The shown gallery of "${artistName}" was not reached: ${missing.join('; ') || 'every condition holds now'}. ${JSON.stringify(shown)}`,
          { cause: error },
        );
      }
      return;
    }
    await this.galleryPage.waitForPageCondition((selectors) => {
      const headings = Array.from(document.querySelectorAll(selectors.artistHeadingSelector))
        .map((element) => (element.textContent || '').trim())
        .filter(Boolean);
      const activeLink = document.querySelector(selectors.activeSidebarLinkSelector);
      const activeText = (activeLink?.textContent || '').trim();
      const hasMatchingHeading = headings.includes(selectors.expectedArtist);
      // The address may spell a space as + (the server's /albums redirect) or %20; read the parameter, not its spelling.
      const hasArtistParam = new URLSearchParams(location.search).get('artist') === selectors.expectedArtist;
      const hasMatchingSidebarSelection = activeText.includes(selectors.expectedArtist);
      const hasDerivedSearchSelection = Boolean(location.search.includes(`q=${encodeURIComponent(selectors.queryValue)}`) && hasMatchingHeading);
      // A deferred artist page shows its heading before its albums; the gallery is shown once cards render.
      const hasAlbumCards = Boolean(document.querySelector(selectors.albumCardSelector));
      if (selectors.requireExclusiveView) {
        return hasAlbumCards && headings.length === 1 && headings[0] === selectors.expectedArtist
          && (hasArtistParam || hasMatchingSidebarSelection);
      }
      if (selectors.requireArtistQuery) {
        return hasAlbumCards && hasMatchingHeading && hasArtistParam;
      }
      return hasAlbumCards && hasMatchingHeading
        && (hasArtistParam || hasMatchingSidebarSelection || hasDerivedSearchSelection);
    }, {
      timeout: options.timeout || 30000,
    }, {
      artistHeadingSelector: this.galleryPage.artistHeadingSelector,
      albumCardSelector: '#artist-groups .album-card',
      expectedArtist: artistName,
      activeSidebarLinkSelector: '#sidebar-list .artist-link.active',
      queryValue: String(options.queryValue || artistName),
      requireExclusiveView: Boolean(options.requireExclusiveView),
      requireArtistQuery: Boolean(options.requireArtistQuery),
    });
  }

  async readArtistHeadings() {
    return this.galleryPage.artistHeadings.allTextContents();
  }

  async readAppliedPrimaryArtistAlbumNames(artistName) {
    const projection = await this.galleryPage.readAppliedAlbumTargetProjection({ artist: artistName });
    return (projection.primary_artist_groups || [])
      .flatMap((group) => group.albums || [])
      .map((album) => String(album.name || album.title || '').trim())
      .filter(Boolean);
  }

  async readArtistHeadingOccurrencesAcrossGallery(options = {}) {
    if (options.expectedArtists !== undefined && (!Array.isArray(options.expectedArtists)
      || !options.expectedArtists.length
      || new Set(options.expectedArtists).size !== options.expectedArtists.length)) {
      throw new Error('Complete heading inventory requires independent, nonempty unique artist identities');
    }
    // Inventory scrolling must not start before the virtual grid owns the gallery.
    await this.galleryPage.waitForVirtualGalleryOwnership({ timeout: options.timeout });
    const occurrencesBySection = new Map();
    const readMountedOccurrences = async () => {
      // parity-check: allow-read-only-measurement-evaluate -- inventory mounted virtual artist sections
      const mounted = await this.galleryPage.page.evaluate((selectors) => (
        Array.from(document.querySelectorAll(selectors.artistHeadingSelector))
          .map((heading) => {
            const section = heading.closest('[data-virtual-section-key]');
            return {
              artist: String(heading.textContent || '').trim(),
              sectionKey: String(section?.getAttribute('data-virtual-section-key') || '').trim(),
              albumNames: Array.from(section?.querySelectorAll(selectors.albumTitleSelector) || [])
                .map((title) => String(title.textContent || '').trim())
                .filter(Boolean),
            };
          })
          .filter((entry) => entry.artist && entry.sectionKey)
      ), {
        artistHeadingSelector: this.galleryPage.artistHeadingSelector,
        albumTitleSelector: this.galleryPage.albumTitleButtonWithinSectionSelector,
      });
      mounted.forEach((entry) => {
        const existing = occurrencesBySection.get(entry.sectionKey);
        occurrencesBySection.set(entry.sectionKey, {
          ...entry,
          albumNames: [...new Set([...(existing?.albumNames || []), ...entry.albumNames])],
        });
      });
    };

    let scrollState = await this.readGalleryScrollState();
    if (scrollState.scrollTop > 2) {
      await this.scrollGalleryBy(-scrollState.scrollTop);
      await this.galleryPage.waitForGalleryScrollMovement(scrollState.scrollTop, -1, {
        timeout: options.timeout || 30000,
      });
      await this.waitForGalleryScrollAtStart({ timeout: options.timeout || 30000 });
      scrollState = await this.readGalleryScrollState();
    }

    await readMountedOccurrences();
    while (scrollState.scrollTop < scrollState.maxScrollTop - 2) {
      const previousScrollTop = scrollState.scrollTop;
      const deltaY = Math.max(1, Math.floor(scrollState.clientHeight * 0.8));
      await this.scrollGalleryBy(deltaY);
      await this.galleryPage.waitForGalleryScrollMovement(previousScrollTop, 1, {
        timeout: options.timeout || 30000,
      });
      scrollState = await this.readGalleryScrollState();
      await readMountedOccurrences();
    }

    const occurrences = [...occurrencesBySection.values()];
    if (options.expectedArtists !== undefined) {
      expect(occurrences.map(({ artist }) => artist)).toEqual(options.expectedArtists);
    }
    return occurrences;
  }

  async readSectionLabels() {
    return this.galleryPage.sectionLabels.allTextContents();
  }

  async waitForArtistHeadings(expectedArtists, options = {}) {
    await this.galleryPage.waitForPageCondition((selectors) => {
      const headings = Array.from(document.querySelectorAll(selectors.artistHeadingSelector))
        .map((element) => (element.textContent || '').trim())
        .filter(Boolean);
      return selectors.expectedArtists.every((expectedArtist) => headings.includes(expectedArtist));
    }, {
      timeout: options.timeout || 30000,
    }, {
      artistHeadingSelector: this.galleryPage.artistHeadingSelector,
      expectedArtists,
    });
  }

  async waitForOnlyArtistHeadings(expectedArtists, options = {}) {
    await this.galleryPage.waitForPageCondition((selectors) => {
      // The GalleryBar can show the next artist before its canonical response.
      if (typeof state === 'undefined' || !state.view || state.busy
          || state.ui?.activeViewRequestUrl || state.ui?.pendingViewRequest) return false;
      const headings = Array.from(document.querySelectorAll(selectors.artistHeadingSelector))
        .map((element) => (element.textContent || '').trim())
        .filter(Boolean);
      if (!headings.length) return selectors.expectedArtists.length === 0;
      return headings.length === selectors.expectedArtists.length
        && selectors.expectedArtists.every((expectedArtist) => headings.includes(expectedArtist));
    }, {
      timeout: options.timeout || 30000,
    }, {
      artistHeadingSelector: this.galleryPage.artistHeadingSelector,
      expectedArtists,
    });
  }

  async waitForEmptyFamilySelection(options = {}) {
    await waitForState(this.galleryPage.emptyFamilySelection, {
      state: 'visible',
      timeout: options.timeout || 30000,
    });
    await expect(this.galleryPage.emptyFamilySelection).toHaveText(
      'Select at least one artist in Artist Family.',
      { timeout: options.timeout || 30000 },
    );
    await expect(this.galleryPage.galleryContextSummary).toHaveText(
      '0 artists · 0 albums',
      { timeout: options.timeout || 30000 },
    );
  }

  async waitForDisplayedArtistSections(expectedArtists, options = {}) {
    const observedArtists = new Set();
    const timeout = Number(options.timeout || 60000);
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      const visibleArtists = (await this.galleryPage.artistHeadings.allTextContents())
        .map((artist) => artist.trim())
        .filter(Boolean);
      visibleArtists.forEach((artist) => observedArtists.add(artist));
      if (expectedArtists.every((expectedArtist) => observedArtists.has(expectedArtist))) {
        return;
      }
      const scrollState = await this.readGalleryScrollState();
      if (!(scrollState.maxScrollTop > 0)) {
        break;
      }
      const atBottom = scrollState.scrollTop >= scrollState.maxScrollTop - 2;
      const deltaY = atBottom
        ? -scrollState.maxScrollTop
        : Math.max(120, Math.floor(scrollState.clientHeight * 0.8));
      await this.scrollGalleryBy(deltaY);
    }
    throw new Error(`Expected gallery sections were not displayed: ${expectedArtists.join(', ')}`);
  }

  async waitForAlbumVisible(albumName, options = {}) {
    await this.galleryPage.waitForVisible(
      this.galleryPage.albumCard.cardByAlbumName(albumName).first(),
      { timeout: options.timeout || 30000 },
    );
  }

  async hasVisibleAlbum(albumName) {
    return this.galleryPage.hasVisibleAlbum(albumName);
  }

  async waitForAlbumHidden(albumName, options = {}) {
    await this.galleryPage.waitForHidden(
      this.galleryPage.albumCard.cardByAlbumName(albumName).first(),
      { timeout: options.timeout || 30000 },
    );
  }

  async waitForAlbumCountByHeading(artistName, expectedAlbumCount, options = {}) {
    await this.galleryPage.waitForPageCondition((selectors) => {
      const sections = Array.from(document.querySelectorAll(selectors.artistSectionSelector));
      const contextName = document.querySelector(selectors.singleArtistContextSelector)
        ?.querySelector(selectors.singleArtistContextNameSelector)?.textContent?.trim();
      const section = sections.find((element) => {
        const heading = element.querySelector(selectors.artistHeadingSelector);
        return (heading?.textContent || '').trim() === selectors.artistName;
      }) || (sections.length === 1 && !sections[0].querySelector(selectors.artistHeadingSelector)
        && contextName === selectors.artistName ? sections[0] : null);
      if (!(section instanceof HTMLElement)) return false;
      return section.querySelectorAll(selectors.albumCardSelector).length === selectors.expectedAlbumCount;
    }, {
      timeout: options.timeout || 30000,
    }, {
      artistSectionSelector: this.galleryPage.artistSectionSelector,
      singleArtistContextSelector: this.galleryPage.albumCard.singleArtistContextSelector,
      singleArtistContextNameSelector: this.galleryPage.albumCard.singleArtistContextNameSelector,
      artistHeadingSelector: this.galleryPage.artistHeadingWithinSectionSelector,
      albumCardSelector: this.galleryPage.albumCard.cardSelector,
      artistName,
      expectedAlbumCount: Number(expectedAlbumCount),
    });
  }

  async waitForMinimumAlbumCountByHeading(artistName, minimumAlbumCount, options = {}) {
    await this.galleryPage.waitForPageCondition((selectors) => {
      const sections = Array.from(document.querySelectorAll(selectors.artistSectionSelector));
      const contextName = document.querySelector(selectors.singleArtistContextSelector)
        ?.querySelector(selectors.singleArtistContextNameSelector)?.textContent?.trim();
      const section = sections.find((element) => {
        const heading = element.querySelector(selectors.artistHeadingSelector);
        return (heading?.textContent || '').trim() === selectors.artistName;
      }) || (sections.length === 1 && !sections[0].querySelector(selectors.artistHeadingSelector)
        && contextName === selectors.artistName ? sections[0] : null);
      if (!(section instanceof HTMLElement)) return false;
      return section.querySelectorAll(selectors.albumCardSelector).length
        >= selectors.minimumAlbumCount;
    }, {
      timeout: options.timeout || 30000,
    }, {
      artistSectionSelector: this.galleryPage.artistSectionSelector,
      singleArtistContextSelector: this.galleryPage.albumCard.singleArtistContextSelector,
      singleArtistContextNameSelector: this.galleryPage.albumCard.singleArtistContextNameSelector,
      artistHeadingSelector: this.galleryPage.artistHeadingWithinSectionSelector,
      albumCardSelector: this.galleryPage.albumCard.cardSelector,
      artistName,
      minimumAlbumCount: Number(minimumAlbumCount),
    });
  }

  async readAlbumNamesByHeading(artistName) {
    return (await this.galleryPage.sectionByArtistHeading(artistName)
      .locator(this.galleryPage.albumTitleButtonWithinSectionSelector)
      .allTextContents())
      .map((albumName) => albumName.trim())
      .filter(Boolean);
  }

  readAlbumSubsectionTitle(artistName, albumName) {
    return this.galleryPage.readAlbumSubsectionTitle(artistName, albumName);
  }

  readArtistDiscographySections(artistName) {
    return this.galleryPage.readArtistDiscographySections(artistName);
  }

  // expectedCounts maps each album title to its card's track count, or null for no card.
  // finish() reports, on the page clock from the click on startButtonText, when the cards first
  // showed expectedCounts and whether any later render changed them again.
  async startAlbumCardTrackCountTimeline({ startButtonText, expectedCounts }) {
    const observation = await this.galleryPage.startAlbumCardTrackCountObservation({
      albums: Object.keys(expectedCounts),
      startButtonText,
    });
    const matches = (counts) => Object.entries(expectedCounts)
      .every(([album, count]) => counts[album] === count);
    return {
      async finish() {
        const { startMs, changes } = await observation.finish();
        const firstIndex = changes.findIndex((change) => change.atMs >= startMs && matches(change.counts));
        const relative = changes.map((change) => ({
          atMs: startMs === null ? null : Math.round(change.atMs - startMs),
          counts: change.counts,
        }));
        return {
          expectedCardsMs: startMs === null || firstIndex < 0 ? null : relative[firstIndex].atMs,
          changedAfterExpected: firstIndex >= 0 && changes.slice(firstIndex + 1).some((change) => !matches(change.counts)),
          clickedAtPageMs: startMs,
          changes: relative,
        };
      },
    };
  }

  async waitForPositiveRenderedAlbumCardTrackCounts(expected, options = {}) {
    const artist = String(expected.artist || '').trim();
    const album = String(expected.album || '').trim();
    const year = String(expected.year || '').trim();
    const targetTrackCount = Number(expected.trackCount);
    let lastSummaries = [];
    await expect.poll(async () => {
      lastSummaries = await this.galleryPage.readRenderedAlbumCardTrackCounts(artist);
      const targetSummary = lastSummaries.find((summary) => (
        summary.album === album && summary.year === year
      ));
      return {
        allPositive: lastSummaries.length > 0
          && lastSummaries.every((summary) => summary.trackCount > 0),
        targetTrackCount: Number(targetSummary?.trackCount ?? -1),
      };
    }, {
      message: `Expected every rendered ${artist} album card to keep a positive track count `
        + `and ${album} (${year}) to show ${targetTrackCount} tracks. `
        + `Last summaries: ${JSON.stringify(lastSummaries)}`,
      timeout: Number(options.timeout || 10000),
      intervals: [50, 100, 250],
    }).toEqual({
      allPositive: true,
      targetTrackCount,
    });
    return lastSummaries;
  }

  async readCurrentProductionVisibleAlbumObservation(
    artistName,
    expectedIdentities,
    options = {},
  ) {
    const expected = expectedIdentities.map((identity) => ({
      album: String(identity.album || '').trim(),
      year: String(identity.year || '').trim(),
    })).sort((left, right) => (
      left.album.localeCompare(right.album) || left.year.localeCompare(right.year)
    ));
    const scroll = await this.readGalleryScrollState();
    const observation = await this.galleryPage.readProductionVisibleAlbumObservation(
      artistName,
      [...new Set(expected.map(({ album }) => album))],
    );
    const renderedIdentities = observation.renderedIdentities.map((identity) => ({
      album: String(identity.album || '').trim(),
      year: String(identity.year || '').trim(),
    })).sort((left, right) => (
      left.album.localeCompare(right.album) || left.year.localeCompare(right.year)
    ));
    expect(
      renderedIdentities,
      `Expected every provided ${artistName} album identity to be rendered in the current optimistic window`,
    ).toEqual(expected);
    if (options.expectedAlbumCount !== undefined) {
      expect(
        Number(observation.albumCount),
        `Expected the visible ${artistName} album count after the optimistic edit.`,
      ).toBe(Number(options.expectedAlbumCount));
    }
    return {
      albumCount: Number(observation.albumCount),
      renderedIdentities,
      scroll,
    };
  }

  async waitForAlbumIdentityTopology(artistName, expectedIdentities, options = {}) {
    const expected = expectedIdentities.map((identity) => ({
      album: String(identity.album || '').trim(),
      year: String(identity.year || '').trim(),
    })).sort((left, right) => (
      left.album.localeCompare(right.album) || left.year.localeCompare(right.year)
    ));
    const scroll = await this.readGalleryScrollState();
    const expectedAlbumNames = [...new Set(expected.map(({ album }) => album))];
    const timeout = Number(options.timeout || 30000);
    const deadline = Date.now() + timeout;
    let lastGeneration = null;
    let lastObserved = [];
    let retryRequiresScrollReset = false;
    const looks = startLooks(this.galleryPage.page, `the rendered albums of ${artistName}`);
    while (Date.now() <= deadline) {
      if (retryRequiresScrollReset) {
        await this.restoreGalleryScrollPosition(scroll.scrollTop, {
          timeout: Math.max(1, deadline - Date.now()),
        });
        retryRequiresScrollReset = false;
      }

      const generationBefore = await this.galleryPage.readViewGenerationState(artistName);

      if (!generationBefore.settled) {
        lastGeneration = { before: generationBefore, after: null };
        await looks.next(25, Math.max(1, deadline - Date.now()));
        continue;
      }
      const renderedCards = new Map();
      let sampledArtistTopology;
      let invalidSample = false;
      for (const identity of expected) {
        if (Date.now() >= deadline) break;
        await this.scrollToAlbumUnderHeading(artistName, identity.album, {
          waitAtBoundary: options.waitAtBoundary === true,
          year: identity.year,
          timeout: Math.max(1, deadline - Date.now()),
        });
        const sampleBefore = this.galleryPage.readViewGenerationState(artistName);
        const windowIdentities = await this.galleryPage.readRenderedAlbumIdentities(
          artistName,
          expectedAlbumNames,
        );
        const sampleAfter = this.galleryPage.readViewGenerationState(artistName);
        invalidSample ||= !sampleBefore.settled || !sampleAfter.settled
          || sampleBefore.activityRevision !== sampleAfter.activityRevision
          || sampleBefore.revision !== sampleAfter.revision
          || (sampledArtistTopology !== undefined && sampledArtistTopology !== sampleAfter.artistTopology);
        sampledArtistTopology = sampleAfter.artistTopology;
        for (const renderedIdentity of windowIdentities) {
          const topologyKey = `${renderedIdentity.album}\u0000${renderedIdentity.year}`;
          renderedCards.set(topologyKey, {
            album: renderedIdentity.album,
            year: renderedIdentity.year,
          });
        }
      }

      const generationAfter = await this.galleryPage.readViewGenerationState(artistName);

      lastGeneration = { before: generationBefore, after: generationAfter };
      if (
        generationBefore.revision !== generationAfter.revision
        || !generationAfter.settled
        || invalidSample
        || Date.now() > deadline
      ) {
        retryRequiresScrollReset = true;
        await looks.next(25, Math.max(1, deadline - Date.now()));
        continue;
      }
      const observed = [...renderedCards.values()].sort((left, right) => (
        left.album.localeCompare(right.album) || left.year.localeCompare(right.year)
      ));
      lastObserved = observed;
      if (JSON.stringify(observed) === JSON.stringify(expected)) {
        looks.held();
        return {
          identities: expected,
          scroll,
        };
      }
      retryRequiresScrollReset = true;
      await looks.next(25, Math.max(1, deadline - Date.now()));
    }
    expect(
      lastObserved,
      `Timed out after ${timeout} ms waiting for exact rendered album identity topology for `
      + `${artistName}. Last production view generation: ${JSON.stringify(lastGeneration)}.`,
    ).toEqual(expected);
  }

  async restoreGalleryScrollPosition(targetScrollTop, options = {}) {
    const target = Math.max(0, Number(targetScrollTop || 0));
    const timeout = Number(options.timeout || 10000);
    const maxScrollActions = Math.max(1, Number(options.maxActions || 8));
    const deadline = Date.now() + timeout;
    let scrollActions = 0;
    let scrollState = await this.readGalleryScrollState();
    let reachableTarget = Math.min(target, scrollState.maxScrollTop);
    while (
      Math.abs(scrollState.scrollTop - reachableTarget) > 2
      && Date.now() <= deadline
      && scrollActions < maxScrollActions
    ) {
      const deltaY = reachableTarget - scrollState.scrollTop;
      const direction = deltaY < 0 ? -1 : 1;
      await this.scrollGalleryBy(deltaY, { timeout: Math.max(1, deadline - Date.now()) });
      await this.galleryPage.waitForGalleryScrollMovement(
        scrollState.scrollTop,
        direction,
        { timeout: Math.max(1, deadline - Date.now()) },
      );
      scrollActions += 1;
      scrollState = await this.readGalleryScrollState();
      reachableTarget = Math.min(target, scrollState.maxScrollTop);
    }
    if (Math.abs(scrollState.scrollTop - reachableTarget) > 2) {
      throw new Error(
        `Timed out after ${timeout} ms restoring the gallery from ${scrollState.scrollTop} `
        + `to reachable target ${reachableTarget} with ${scrollActions} of `
        + `${maxScrollActions} production wheel actions.`,
      );
    }
    return scrollState;
  }

  // Owner option 2 (FTC-TAGS-015): a budgeted card time is the page's own time from the next click to the first
  // frame that shows the card's artist section on screen with the card rendered in it. Start it before the click; finish it after the untimed
  // readiness check, which still proves the card is the server's.
  async startAlbumCardShownTiming(artistName, albumName) {
    const timing = await this.galleryPage.startAlbumCardShownTiming({ artist: artistName, album: albumName });
    return {
      finish: async (options = {}) => {
        const deadline = Date.now() + Number(options.timeout || 5000);
        let record = null;
        const looks = startLooks(this.galleryPage.page, `the first frame that showed "${albumName}"`);
        while (Date.now() <= deadline) {
          record = await timing.peek();
          if (record.clickedAt === null || record.shownAt !== null) break;
          await looks.next(25, Math.max(1, deadline - Date.now()));
        }
        record = await timing.finish();
        if (record.clickedAt === null) throw new Error(`No click started the timing of "${albumName}".`);
        if (record.shownAt === null) {
          throw new Error(`"${albumName}" under "${artistName}" was never rendered in its artist's section on screen after the click.`);
        }
        return record.shownAt - record.clickedAt;
      },
    };
  }

  // Records the page's view loads (/view-data, /home-data) that start once `isTrigger` matches a response, so
  // a step can wait for the loads a server answer starts.
  trackViewLoadsAfterResponse(isTrigger) {
    const page = this.galleryPage.page;
    const tracker = { triggered: false, urls: [], inFlight: new Set() };
    const isViewLoad = (request) => ['/view-data', '/home-data'].includes(new URL(request.url()).pathname);
    const onResponse = (response) => { if (isTrigger(response)) tracker.triggered = true; };
    const onRequest = (request) => {
      if (!tracker.triggered || !isViewLoad(request)) return;
      tracker.urls.push(new URL(request.url()).search);
      tracker.inFlight.add(request);
    };
    const onDone = (request) => { tracker.inFlight.delete(request); };
    page.on('response', onResponse);
    page.on('request', onRequest);
    page.on('requestfinished', onDone);
    page.on('requestfailed', onDone);
    tracker.stop = () => {
      page.off('response', onResponse);
      page.off('request', onRequest);
      page.off('requestfinished', onDone);
      page.off('requestfailed', onDone);
    };
    return tracker;
  }

  // Every view load the tracker saw has answered and the page has applied it (no busy runtime, no pending view
  // transition). An answer that starts no load needs none.
  async waitForTrackedViewLoadsApplied(tracker, options = {}) {
    const timeout = Number(options.timeout || 30000);
    const deadline = Date.now() + timeout;
    let last = null;
    const looks = startLooks(this.galleryPage.page, 'the view loads after the answer to be applied');
    while (Date.now() <= deadline) {
      const observation = this.galleryPage.productionViewObserver.read();
      const projection = await this.galleryPage.readAppliedGalleryProjection();
      last = {
        triggered: tracker.triggered,
        loads: tracker.urls,
        inFlight: tracker.inFlight.size,
        pendingPayloadReads: observation.pendingPayloadReadCount,
        galleryBusy: observation.galleryBusy,
        busy: projection.busy,
        pendingViewTransition: projection.pendingViewTransition,
      };
      if (tracker.triggered && tracker.inFlight.size === 0 && !last.galleryBusy
        && !last.busy && !last.pendingViewTransition) {
        looks.held();
        return;
      }
      await looks.next(25, Math.max(1, deadline - Date.now()));
    }
    throw new Error(`Timed out after ${timeout} ms waiting for the view loads after the answer to be applied. `
      + `Last state: ${JSON.stringify(last)}`);
  }

  async waitForAlbumVisibleUnderHeading(artistName, albumName, options = {}) {
    const timeout = Number(options.timeout || 30000);
    const deadline = options.deadline ?? Date.now() + timeout;
    let lastSnapshot = null;
    const looks = startLooks(this.galleryPage.page, `album "${albumName}" under heading "${artistName}"`);
    while (Date.now() <= deadline) {
      // A target read during a view request can only report 'active request', and on a busy page it costs
      // hundreds of milliseconds (FTC-TAGS-015, run 46219967687): wait for the request on the observer instead.
      if (this.galleryPage.productionViewObserver?.read?.().activeRequestCount > 0) {
        await looks.next(10, Math.max(1, deadline - Date.now()));
        continue;
      }
      lastSnapshot = await this.galleryPage.readAlbumTargetState({
        artist: artistName,
        album: albumName,
        query: options.expectedQuery,
      });
      const classification = classifyGalleryAlbumTargetState(lastSnapshot);
      if (classification.status === 'ready') {
        looks.held();
        return;
      }
      if (['canonical match awaiting virtual attachment', 'incomplete canonical inventory'].includes(classification.reason)) {
        await this.scrollToAlbumUnderHeading(artistName, albumName, {
          ...options,
          waitAtBoundary: true,
          timeout: Math.max(1, deadline - Date.now()),
          deadline,
        });
        if (classification.reason === 'incomplete canonical inventory') continue;
        looks.held();
        return;
      }
      await looks.next(25, Math.max(1, deadline - Date.now()));
    }
    throw new Error(
      `Timed out after ${timeout} ms waiting for album "${albumName}" under heading "${artistName}". `
      + `Last observed state: ${JSON.stringify(lastSnapshot)}`,
    );
  }

  // The exact card (artist heading, title and year) is on screen and unobscured. Proves an optimistic state
  // before the server answers; waitForAlbumVisibleUnderHeading proves the server's result afterwards.
  async waitForAlbumCardShownUnderHeading(artistName, albumName, options = {}) {
    const timeout = Number(options.timeout || 30000);
    const deadline = Date.now() + timeout;
    const year = String(options.year || '').trim();
    let lastState = null;
    const looks = startLooks(this.galleryPage.page, `the card "${albumName}" under heading "${artistName}"`);
    while (Date.now() <= deadline) {
      lastState = await this.readAlbumGalleryViewportState(artistName, albumName, { year, exposure: true });
      const classification = classifyShownAlbumCard(lastState);
      if (classification.status === 'ready') {
        looks.held();
        return;
      }
      if (classification.reason === 'card outside the gallery viewport') {
        await this.scrollToAlbumUnderHeading(artistName, albumName, {
          year, timeout: Math.max(1, deadline - Date.now()), deadline,
        });
        continue;
      }
      await looks.next(25, Math.max(1, deadline - Date.now()));
    }
    throw new Error(
      `Timed out after ${timeout} ms waiting for album card "${albumName}" shown under heading "${artistName}". `
      + `Last viewport state: ${JSON.stringify(lastState)}`,
    );
  }

  async readStatusPayload() {
    return this.galleryPage.readStatusPayload();
  }

  async waitForStatusResult(resolveStatus, options = {}) {
    let resolvedResult = null;
    let lastError = null;
    try {
      await expect.poll(async () => {
        try {
          resolvedResult = await resolveStatus(await this.readStatusPayload());
          lastError = null;
          return true;
        } catch (error) {
          lastError = error;
          return false;
        }
      }, {
        intervals: options.intervals || [250, 500, 1000],
        timeout: Number(options.timeout || 30000),
      }).toBe(true);
    } catch (error) {
      throw lastError || error;
    }
    return resolvedResult;
  }

  async waitForFirstAlbumVisibleUnderHeading(artistName, options = {}) {
    const albumName = String(options.album || '').trim();
    const card = albumName
      ? this.galleryPage.albumCard.cardByArtistAndAlbum(artistName, albumName).first()
      : this.galleryPage.firstAlbumCardByArtistName(artistName);
    await expect(card).toBeVisible({
      timeout: Number(options.timeout || 30000),
    });
  }

  async waitForAlbumCoverReadyUnderHeading(artistName, albumName, options = {}) {
    await this.waitForAlbumVisibleUnderHeading(artistName, albumName, options);
    let readyImage = null;
    await expect.poll(async () => {
      const checkpoint = await this.galleryPage.albumCard
        .readCoverImageReadinessByArtistAndAlbum(artistName, albumName);
      if (checkpoint.ready) readyImage = checkpoint;
      return checkpoint.ready;
    }, {
      timeout: options.timeout || 30000,
    }).toBe(true);
    return readyImage;
  }

  async scrollToAlbumUnderHeading(artistName, albumName, options = {}) {

    const traversalDeadline = options.deadline ?? (options.timeout ? Date.now() + Number(options.timeout) : Infinity);

    const maxScrollActions = options.maxAttempts === undefined
      ? null
      : Math.max(1, Math.floor(Number(options.maxAttempts) || 1));
    const year = String(options.year || '').trim();
    let direction = Number(options.direction || 1) < 0 ? -1 : 1;
    let directionChosen = options.direction !== undefined;
    let lastViewportState = null;
    let scrollActions = 0;
    let waitedAtBoundary = false;
    let reversedAtBoundary = false;
    let initialScrollTop = null;
    const scrollAndWait = async (scrollState, scrollDirection) => {
      const deadline = Math.min(traversalDeadline, Date.now() + 5000);
      const wheel = async () => {
        if (maxScrollActions !== null && scrollActions >= maxScrollActions) {
          throw new Error('Gallery traversal exhausted its native scroll action limit.');
        }
        await this.scrollGalleryBy(scrollDirection * Math.max(240, Math.round(scrollState.clientHeight * 0.75)), {
          timeout: Math.max(1, deadline - Date.now()),
        });
        scrollActions += 1;
      };
      await wheel();
      // 'superseded' means a data re-render (for example a post-save gallery refresh) committed after scrollState was
      // read and moved the gallery itself; the traversal loop then measures again from the committed position.
      await this.galleryPage.waitForGalleryScrollMovement(scrollState.scrollTop, scrollDirection, {
        deadline,
        timeout: Math.max(1, deadline - Date.now()),
        previousMaxScrollTop: scrollState.maxScrollTop,
        priorRenderGeneration: scrollState.renderGeneration,
        onExtentExpanded: wheel,
      });
    };
    const reconcileBoundary = async (boundaryDirection, scrollState) => {
      if (boundaryDirection > 0 && scrollState.hasMore) {
        await this.galleryPage.waitForRootGalleryBoundaryProgress(scrollState, { deadline: traversalDeadline });
        return true;
      }
      if (options.waitAtBoundary !== true || waitedAtBoundary) return false;
      waitedAtBoundary = true;
      const targetState = await this.galleryPage.readAlbumTargetState({
        artist: artistName,
        album: albumName,
        query: options.expectedQuery,
      });
      const classification = classifyGalleryAlbumTargetState(targetState);
      if (
        classification.status === 'retryable'
        && classification.reason === 'canonical match awaiting virtual attachment'
      ) {
        direction = -boundaryDirection;
        reversedAtBoundary = true;
        return true;
      }

      await this.waitForAlbumVisibleUnderHeading(artistName, albumName, {
        ...options,
        deadline: Number.isFinite(traversalDeadline) ? traversalDeadline : undefined,
      });
      return true;
    };
    while (true) {
      if (Date.now() >= traversalDeadline) {
        throw new Error(`Timed out scrolling to album "${albumName}" under "${artistName}".`);
      }

      const section = this.galleryPage.sectionByArtistHeading(artistName);
      const target = year
        ? this.galleryPage.albumCard.cardByIdentity(artistName, albumName, year).first()
        : section.getByRole('button', { name: albumName, exact: true }).first();
      if (await target.count()) {
        lastViewportState = await this.readAlbumGalleryViewportState(
          artistName,
          albumName,
          { year, detailsAction: options.detailsAction === true },
        );
        if (lastViewportState.attached && lastViewportState.intersects) return;
        if (lastViewportState.attached) {
          const targetDirection = Number(lastViewportState.scrollDirection || direction) < 0 ? -1 : 1;
          const scrollState = await this.readGalleryScrollState();
          // The boundary comes from the target's own snapshot; the wheel starts from the fresh position.
          const targetGallery = lastViewportState.gallery;
          const reachedBoundary = targetDirection > 0
            ? targetGallery.scrollTop >= targetGallery.maxScrollTop - 2
            : targetGallery.scrollTop <= 2;
          if (reachedBoundary) {
            if (await reconcileBoundary(targetDirection, scrollState)) continue;
            break;
          }
          if (maxScrollActions !== null && scrollActions >= maxScrollActions) break;

          await scrollAndWait(scrollState, targetDirection);

          lastViewportState = await this.readAlbumGalleryViewportState(
            artistName,
            albumName,
            { year, detailsAction: options.detailsAction === true },
          );
          if (lastViewportState.attached && lastViewportState.intersects) return;
          continue;
        }
      }
      if (!directionChosen) {
        // Without a caller's direction, search toward the row the gallery's layout places the album in: a
        // search that starts just below it would cross the whole gallery and back first (FTC-TAGS-013).
        directionChosen = true;
        direction = (await this.galleryPage.readModeledAlbumDirection(artistName, albumName, year)) || direction;
      }
      const scrollState = await this.readGalleryScrollState();
      initialScrollTop ??= scrollState.scrollTop;
      const reachedBoundary = direction > 0
        ? scrollState.scrollTop >= scrollState.maxScrollTop - 2
        : scrollState.scrollTop <= 2;
      if (reachedBoundary) {

        if (await reconcileBoundary(direction, scrollState)) continue;
        if (!reversedAtBoundary
          && (direction < 0 || initialScrollTop > 2)
          && scrollState.maxScrollTop > 2) {
          direction = -direction;
          reversedAtBoundary = true;
          continue;
        }
        break;
      }
      if (maxScrollActions !== null && scrollActions >= maxScrollActions) break;
      await scrollAndWait(scrollState, direction);

    }
    if (lastViewportState?.attached && !lastViewportState.intersects) {
      // The card's and the gallery's geometry where the traversal stopped, so a hosted failure names its cause.
      const finalScrollState = await this.readGalleryScrollState();
      throw new Error(
        `Expected album "${albumName}" under heading "${artistName}" to intersect the gallery `
        + `after ${scrollActions} scroll actions (target ${JSON.stringify(lastViewportState)}; `
        + `gallery ${JSON.stringify(finalScrollState)}).`,
      );
    }
    throw new Error(
      `Expected album "${albumName}" under heading "${artistName}" after scrolling the gallery `
      + `with ${scrollActions} scroll actions.`,
    );
  }

  async clickAlbumDetailsByHeadingAndIndex(artistName, indexWithinSection) {
    await this.prepareAlbumDetailsByHeadingAndIndex(artistName, indexWithinSection);
    await this.clickVisibleAlbumDetailsByHeadingAndIndex(artistName, indexWithinSection);
  }

  albumDetailsButtonByHeadingAndIndex(artistName, indexWithinSection) {
    const section = this.galleryPage.sectionByArtistHeading(artistName);
    const card = section.locator(this.galleryPage.albumCardWithinSectionSelector).nth(indexWithinSection);
    return card.locator(this.galleryPage.albumDetailsButtonWithinSectionSelector).first();
  }

  async prepareAlbumDetailsByHeadingAndIndex(artistName, indexWithinSection) {
    const button = this.albumDetailsButtonByHeadingAndIndex(artistName, indexWithinSection);
    await button.scrollIntoViewIfNeeded();
  }

  async clickVisibleAlbumDetailsByHeadingAndIndex(artistName, indexWithinSection) {
    const button = this.albumDetailsButtonByHeadingAndIndex(artistName, indexWithinSection);
    await button.click();
  }

  async waitForAllArtistsStructure(options = {}) {
    await this.waitForInitialAllArtistsSections(options);
  }

  async scrollGalleryToMiddle() {
    const scrollState = await this.readGalleryScrollState();
    const targetScrollTop = Math.round(scrollState.maxScrollTop * 0.5);
    const deltaY = targetScrollTop - scrollState.scrollTop;
    if (Math.abs(deltaY) < 1) return;
    await this.scrollGalleryBy(deltaY);
    await this.galleryPage.waitForGalleryScrollMovement(
      scrollState.scrollTop,
      Math.sign(deltaY),
      { targetScrollTop },
    );
  }

  async prepareMountedGalleryContinuityCheckpoint(options = {}) {
    const minimumDecodedCovers = Number(options.minimumDecodedCovers || 1);
    await this.scrollGalleryToMiddle();
    await this.galleryPage.waitForDecodedProductionCardWindow({
      minimumDecodedCount: minimumDecodedCovers,
      timeout: options.timeout || 60000,
    });
    await this.galleryPage.waitForVirtualGalleryMeasurementSettled({
      timeout: options.timeout || 60000,
    });
    const scroll = await this.readGalleryScrollState();
    return {
      decodedCoverCount: minimumDecodedCovers,
      scrollTop: Number(scroll.scrollTop || 0),
      maxScrollTop: Number(scroll.maxScrollTop || 0),
    };
  }

  async readRelationProjectionReadiness() {
    const status = await this.galleryPage.readStatusPayload();
    const projection = status?.relation_projection || {};
    return {
      ready: Boolean(projection.ready),
      startupRebuilt: Boolean(projection.startup_rebuilt),
      rebuildReason: String(projection.rebuild_reason || '').trim(),
      durationMs: Number(projection.duration_ms || 0),
    };
  }

  async readBrowseTelemetry() {
    const payload = await this.galleryPage.readLatestProductionViewPayload();
    return {
      persistenceBackend: String(payload?.persistence_backend || '').trim(),
      persistenceSeam: String(payload?.persistence_seam || '').trim(),
      viewDataSource: String(payload?.view_data_source || '').trim(),
    };
  }

  async readAlbumCreditByName(albumName) {
    return (await this.galleryPage.albumCard.readVisibleMetadataByAlbumName(albumName)).artist;
  }

  async readAlbumYearByName(albumName) {
    return (await this.galleryPage.albumCard.readVisibleMetadataByAlbumName(albumName)).year;
  }

  async clickAlbumDetailsByArtistAndAlbum(artistName, albumName) {
    await this.galleryPage.albumCard.detailsButtonByArtistAndAlbum(artistName, albumName).click();
  }

  async measureSyntheticSearchFirstVisible(searchToolbarActions, query, options = {}) {
    if (!Array.isArray(options.expectedAlbumKeys) || options.expectedAlbumKeys.length === 0
        || options.expectedAlbumKeys.some(key => typeof key !== 'string' || !key.trim())) {
      throw new Error('Synthetic search requires a nonempty independently seeded album inventory.');
    }
    return this.measureSearchFirstVisible(searchToolbarActions, query, options);
  }

  async measureSearchFirstVisible(searchToolbarActions, query, options = {}) {
    const expectedQuery = String(query || '').trim();
    const expectedArtist = String(options.expectedArtist || '').trim();
    const timeout = Number(options.timeout || 120000);
    const generationBefore = await this.galleryPage.readViewGenerationState();
    const firstVisibleObservation = await this.galleryPage
      .startSearchFirstVisibleObservation(expectedQuery, { timeout });
    try {
    const responsePromise = this.galleryPage.page.waitForResponse((response) => {
      if (response.request().method() !== 'GET' || !response.ok()) return false;
      const url = new URL(response.url());
      // The search starts its library-wide Loose Tracks request alongside the gallery
      // request (same q, no payload tier); only the gallery request answers the search.
      return url.pathname === '/view-data'
        && String(url.searchParams.get('q') || '').trim() === expectedQuery
        && String(url.searchParams.get('payload_tier') || 'full').trim() === 'full'
        && !url.searchParams.has('include_library_wide_non_album');
    }, { timeout });
    let submittedAtMs = 0;
    await searchToolbarActions.submitPreparedQueryWithEnter(expectedQuery, {
      recordSubmissionBoundary: async () => {
        submittedAtMs = await firstVisibleObservation.arm();
      },
    });
    const response = await responsePromise;
    const payload = await response.json();
    const expectedCard = resolveSearchExpectedCard(payload, expectedQuery, expectedArtist);
    const directMatches = Array.isArray(payload?.search_context?.result_groups?.direct_matches)
      ? payload.search_context.result_groups.direct_matches
      : [];
    if (!directMatches.some((artist) => String(artist || '').trim() === expectedCard.artist)) {
      throw new Error(`Expected a direct search match for "${expectedCard.artist}".`);
    }
    const firstVisibleTiming = await firstVisibleObservation.readExpectedPaint(expectedCard);
    expect(firstVisibleTiming.pendingSearch.samples,
      'Submitted search must expose its pending state before results paint.').toBeGreaterThan(0);
    expect(firstVisibleTiming.pendingSearch.visiblePreviousCards,
      'Pending search must hide the previous gallery.').toBe(0);
    expect(firstVisibleTiming.pendingSearch.missingSearchLoader,
      'Pending search must show the Searching loader.').toBe(0);
    const domReadyAtMs = firstVisibleTiming.domReadyAtMs;
    const paintAtMs = firstVisibleTiming.paintedAtMs;
    let generationAfter = null;
    await expect.poll(async () => {
      generationAfter = await this.galleryPage.readViewGenerationState();
      return Boolean(
        generationAfter.requestGeneration > generationBefore.requestGeneration
        && generationAfter.renderGeneration > generationBefore.renderGeneration
        && generationAfter.query === expectedQuery
      );
    }, { timeout }).toBe(true);
    await this.waitForFirstAlbumVisibleUnderHeading(expectedCard.artist, {
      album: expectedCard.album,
      timeout,
    });
    // parity-check: allow-read-only-measurement-evaluate -- browser resource, DOM-ready, and next-paint timestamps
    const responseTiming = await this.galleryPage.page.evaluate(({ minimumStartMs, url }) => {
      const entries = performance.getEntriesByName(url)
        .filter((entry) => entry.entryType === 'resource' && entry.startTime >= minimumStartMs)
        .sort((left, right) => right.startTime - left.startTime);
      const entry = entries[0];
      if (!entry || !(entry.responseEnd >= entry.startTime)) {
        throw new Error('Search resource timing is unavailable.');
      }
      return {
        durationMs: entry.duration,
        responseEndAtMs: entry.responseEnd,
      };
    }, { minimumStartMs: submittedAtMs, url: response.url() });
    expect(isCompleteSearchPaint(payload, firstVisibleTiming.result, options.expectedAlbumKeys),
      'The first visible search paint must contain the complete full-result album inventory.').toBe(true);
    await expect.poll(async () => {
      generationAfter = await this.galleryPage.readViewGenerationState();
      return Boolean(
        generationAfter.requestGeneration > generationBefore.requestGeneration
        && generationAfter.renderGeneration > generationBefore.renderGeneration
        && generationAfter.query === expectedQuery
        && generationAfter.settled
      );
    }, { timeout }).toBe(true);
    // The observer captured this paint in-browser; Node polling must not add to it.
    const completedAtMs = paintAtMs;
    return {
      completedAtMs,
      elapsedMs: Math.max(0, completedAtMs - submittedAtMs),
      expectedCard,
      directSearchMatch: true,
      generationAfter,
      generationBefore,
      domReadyAtMs,
      paintAtMs,
      responseEndAtMs: responseTiming.responseEndAtMs,
      responseDurationMs: responseTiming.durationMs,
      responseUrl: response.url(),
      submittedAtMs,
    };
    } finally {
      await firstVisibleObservation.dispose();
    }
  }

  async readVisibleAlbumLabelsByName(albumName) {
    const card = this.galleryPage.albumCard.cardByAlbumName(albumName).first();
    const selectors = {
      artistSelector: this.galleryPage.albumCard.subtitleWithinCardSelector,
      titleSelector: this.galleryPage.albumCard.titleButtonSelector,
    };
    // parity-check: allow-read-only-measurement-evaluate -- verify visible card-label layout
    const labels = await card.evaluate((element, labelSelectors) => {
      const title = element.querySelector(labelSelectors.titleSelector);
      const artist = element.querySelector(labelSelectors.artistSelector);
      if (!(title instanceof HTMLElement) || !(artist instanceof HTMLElement)) {
        throw new Error('Album card label elements are missing.');
      }
      const artistStyle = getComputedStyle(artist);
      const lineHeight = Number.parseFloat(artistStyle.lineHeight);
      const artistBounds = artist.getBoundingClientRect();
      const titleBounds = title.getBoundingClientRect();
      return {
        artistLineClamp: String(artistStyle.webkitLineClamp || '').trim(),
        artistOverflow: String(artistStyle.overflow || '').trim(),
        artistText: String(artist.textContent || '').trim(),
        artistVisible: artistBounds.width > 0 && artistBounds.height > 0,
        artistRenderedLineCount: lineHeight > 0
          ? Math.ceil(artist.clientHeight / lineHeight)
          : 0,
        titleText: String(title.textContent || '').trim(),
        titleVisible: titleBounds.width > 0 && titleBounds.height > 0,
      };
    }, selectors);
    return { ...labels, artistText: (await this.galleryPage.albumCard.readVisibleMetadata(card)).artist };
  }

  // Album Details requests a gallery card sends; a shared key alone can name several releases,
  // so each card open must carry its own album id and never ask for the split chooser.
  recordAlbumDetailsRequests() {
    const page = this.galleryPage.page;
    const urls = [];
    const record = (request) => {
      const url = new URL(request.url());
      if (request.method() === 'GET' && url.pathname === '/album-details') urls.push(url);
    };
    page.on('request', record);
    return {
      stop: () => page.off('request', record),
      // A card whose album the gallery already holds opens without a request; callers assert the
      // opened title and year. Every request a card does send must name its release exactly.
      expectExactCardOpens: () => {
        for (const url of urls) {
          expect(Number(url.searchParams.get('album_id'))).toBeGreaterThan(0);
          expect(url.searchParams.has('resolve_lineage')).toBe(false);
        }
      },
    };
  }

  // An offline page's status poll fails, and the app schedules the next one 3 s later
  // (pollStatus). A step that reconnects right after that failure acts before any poll can land.
  async waitForFailedStatusPoll(options = {}) {
    await this.galleryPage.page.waitForEvent('requestfailed', {
      predicate: (request) => new URL(request.url()).pathname === '/status',
      timeout: options.timeout || 15000,
    });
  }

  async selectAlbumDetailsByIdentity(expected, options = {}) {
    const artist = String(expected.artist || '').trim();
    const album = String(expected.album || '').trim();
    const year = String(expected.year || '').trim();
    if (!artist || !album || !year) {
      throw new Error('Selecting an album requires an exact artist, album, and year.');
    }

    await this.scrollToAlbumUnderHeading(artist, album, { ...options, year, detailsAction: true });
    await this.galleryPage.albumCard.clickDetailsByIdentity(artist, album, year);
    return { artist, album, year };
  }

  async selectAlbumDetailsByIdentityAndReadPayload(expected, options = {}) {
    const timeout = options.timeout || 30000;
    const artist = String(expected.artist || '').trim();
    const album = String(expected.album || '').trim();
    const year = String(expected.year || '').trim();
    if (!artist || !album || !year) {
      throw new Error('Selecting an album requires an exact artist, album, and year.');
    }
    await this.scrollToAlbumUnderHeading(artist, album, { ...options, year, detailsAction: true });
    const requestKey = await this.galleryPage.albumCard.readRequestKeyByIdentity(
      artist,
      album,
      year,
    );
    let response = null;
    const matchesAlbumDetailsRequest = (candidate) => (
      candidate.method() === 'GET'
      && new URL(candidate.url()).pathname === '/album-details'
      && new URL(candidate.url()).searchParams.get('album_key') === requestKey
    );
    const observeAlbumDetails = (candidate) => {
      if (matchesAlbumDetailsRequest(candidate.request())) {
        response = candidate;
      }
    };
    this.galleryPage.page.on('response', observeAlbumDetails);
    try {
      await expect.poll(async () => {
        if (await this.galleryPage.albumCard.isOpenDetailsIdentity(artist, album, year)) {
          return true;
        }
        await this.galleryPage.albumCard.clickDetailsByIdentity(artist, album, year);
        return this.galleryPage.albumCard.isOpenDetailsIdentity(artist, album, year);
      }, {
        timeout,
        intervals: [100, 250, 500],
        message: `Expected the album-details modal to open for ${artist} / ${album} / ${year}`,
      }).toBe(true);
      await this.galleryPage.albumCard.waitForOpenDetailsIdentity(
        artist,
        album,
        year,
        { timeout },
      );
      if (!response) {
        response = await authenticatedPageGet(
          this.galleryPage.page,
          `/album-details?album_key=${encodeURIComponent(requestKey)}`,
          { timeout },
        );
      }
    } finally {
      this.galleryPage.page.off('response', observeAlbumDetails);
    }
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true || !payload?.album) {
      throw new Error(
        `Album details failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    const actualIdentity = {
      artist: String(payload.album.album_artist || '').trim(),
      album: String(payload.album.name || '').trim(),
      year: String(payload.album.year || '').trim(),
    };
    const selected = { artist, album, year };
    if (JSON.stringify(actualIdentity) !== JSON.stringify(selected)) {
      throw new Error(
        `Album details identity mismatch for request key ${requestKey}: expected `
        + `${JSON.stringify(selected)}, received ${JSON.stringify(actualIdentity)}.`,
      );
    }
    return { selected, album: payload.album };
  }

  async openAlbumContextMenu(albumName) {
    const card = this.galleryPage.albumCard.cardByAlbumName(albumName).first();
    await expect(card).toBeVisible();
    await this.revealInGalleryByWheel(card);
    // The menu closes on any scroll, so a gallery still settling its position after a navigation can
    // close it right away; the right-click is repeated until the menu stays open.
    await expect(async () => {
      await card.click({ button: 'right' });
      await expect(this.galleryPage.albumCard.contextMenu).toBeVisible({ timeout: 1000 });
    }).toPass({ timeout: 10000 });
  }

  // Right-clicks the gallery's first album `fromLeft` px inside its left edge. Returns the point, the album's card
  // key and where the menu opened.
  async openFirstAlbumContextMenuAt(fromLeft) {
    const { albumCard, page } = this.galleryPage;
    const card = albumCard.cards.first();
    await expect(card).toBeVisible();
    const box = await card.boundingBox();
    const point = { x: Math.round(box.x + fromLeft), y: Math.round(box.y + box.height / 2) };
    const key = await card.getAttribute('data-gallery-card-key');
    await expect(async () => {
      await page.mouse.click(point.x, point.y, { button: 'right' });
      await expect(albumCard.contextMenu).toBeVisible({ timeout: 1000 });
    }).toPass({ timeout: 10000 });
    return { point, key, menu: await albumCard.contextMenu.boundingBox() };
  }

  // Whether the album with this card key is drawn under the point, once the gallery stands still.
  async albumIsUnderPoint(key, point) {
    const { albumCard } = this.galleryPage;
    const card = albumCard.cardByKey(key);
    let last = null;
    await expect(async () => {
      const box = await card.boundingBox();
      const same = last && box && Math.abs(box.x - last.x) < 0.5 && Math.abs(box.width - last.width) < 0.5;
      last = box;
      expect(same, 'the gallery stands still').toBe(true);
    }).toPass({ timeout: 10000, intervals: [150] });
    return Boolean(last) && point.x >= last.x && point.x <= last.x + last.width
      && point.y >= last.y && point.y <= last.y + last.height;
  }

  // An album's menu from the frame it opens: every list of entries and every size it showed while open, and the
  // MusicBrainz requests the page sent meanwhile. A menu that is whole at once has one list, one size and no request.
  async watchAlbumContextMenuOpen(albumName) {
    const { page } = this.galleryPage;
    const { contextMenu, contextMenuEntrySelector } = this.galleryPage.albumCard;
    // The menu's element is made by its first use.
    await this.openAlbumContextMenu(albumName);
    await this.dismissAlbumContextMenu();
    // parity-check: allow-read-only-measurement-evaluate -- records the lists of entries and the sizes the menu shows; listens only
    const observation = await contextMenu.evaluateHandle((menu, entrySelector) => {
      const lists = [];
      const sizes = [];
      const read = () => {
        if (menu.hidden || !menu.childElementCount) return;
        const list = Array.from(menu.querySelectorAll(entrySelector)).map((item) => item.textContent.trim());
        if (!lists.some((known) => known.join(' | ') === list.join(' | '))) lists.push(list);
        const box = menu.getBoundingClientRect();
        const size = `${Math.round(box.width)} x ${Math.round(box.height)}`;
        if (!sizes.includes(size)) sizes.push(size);
      };
      const observer = new MutationObserver(read);
      observer.observe(menu, { attributes: true, childList: true, subtree: true });
      return { lists, sizes, read, stop: () => observer.disconnect() };
    }, contextMenuEntrySelector);
    const requests = [];
    const record = (request) => {
      const { pathname } = new URL(request.url());
      if (pathname.startsWith('/api/musicbrainz/lookups/target')) requests.push(`${request.method()} ${pathname}`);
    };
    page.on('request', record);
    await this.openAlbumContextMenu(albumName);
    // Longer than the request a late entry waited for took.
    await page.waitForTimeout(1500);
    page.off('request', record);
    // parity-check: allow-read-only-measurement-evaluate -- end the read-only MutationObserver capture
    const shown = await observation.evaluate((menuShown) => {
      menuShown.read();
      menuShown.stop();
      return { entries: menuShown.lists, sizes: menuShown.sizes };
    });
    await this.dismissAlbumContextMenu();
    return { ...shown, requests };
  }

  async chooseAlbumContextMenuItem(albumName, label) {
    await this.openAlbumContextMenu(albumName);
    await this.galleryPage.albumCard.contextMenuItem(label).click();
    await expect(this.galleryPage.albumCard.contextMenu).toBeHidden();
  }

  // INT-007 (owner): the version picker is the shared modal: its X and a click outside it both close it.
  async closeVersionPickerWith(control) {
    const { albumCard } = this.galleryPage;
    await expect(albumCard.versionPickerDialog).toBeVisible();
    if (control === 'x') await albumCard.versionPickerClose.click();
    else if (control === 'backdrop') await this.galleryPage.page.mouse.click(4, 4);
    else throw new Error(`Unknown version picker control: ${control}`);
    await expect(albumCard.versionPickerDialog).toBeHidden();
  }

  async dismissAlbumContextMenu() {
    await this.galleryPage.page.getByRole('combobox', { name: 'Search music', exact: true }).click();
    await expect(this.galleryPage.albumCard.contextMenu).toBeHidden();
  }

  async openAlbumTagEditorFromContextMenu(albumName) {
    await this.openAlbumContextMenu(albumName);
    await expect(this.galleryPage.albumCard.contextEditTags).toBeEnabled();
    await this.galleryPage.albumCard.contextEditTags.click();
    await expect(this.galleryPage.albumCard.contextMenu).toBeHidden();
  }

  albumCoverByName(albumName) {
    return this.galleryPage.albumCard.coverImageByAlbumName(albumName);
  }

  albumArtboxByName(albumName) {
    return this.galleryPage.albumCard.artboxByAlbumName(albumName);
  }

  async readAlbumKeyByName(albumName) {
    return String(
      await this.galleryPage.albumCard.visibleDetailsButtonByAlbumName(albumName).getAttribute('data-album-key')
      || '',
    );
  }

  async captureAlbumCardHandleByName(albumName) {
    const card = this.galleryPage.albumCard.cardByAlbumName(albumName).first();
    const handle = await card.elementHandle();
    if (!handle) {
      throw new Error(`Expected album card "${albumName}" to be attached.`);
    }
    return handle;
  }

  async isSameAlbumCardHandle(previousHandle, albumName) {
    const currentHandle = await this.captureAlbumCardHandleByName(albumName);
    // parity-check: allow-read-only-measurement-evaluate -- compare detached/current DOM node identity only
    return previousHandle.evaluate((previousNode, currentNode) => previousNode === currentNode, currentHandle);
  }

  async traverseDistinctDecodedGalleryCards(minimumCount, options = {}) {
    const requiredCount = Math.max(1, Number(minimumCount || 1));
    const observed = new Map();
    const excludedKeys = new Set((options.excludeKeys || []).map((value) => String(value || '').trim()));
    const maxSteps = Math.max(1, Number(options.maxSteps || 120));
    const untilCoverEvicted = String(options.untilCoverEvicted || '').trim();
    let direction = 1;
    let evictionSettled = !untilCoverEvicted;
    let reversedAtBottom = false;
    let settledWindows = 0;
    while (settledWindows < maxSteps && (observed.size < requiredCount || !evictionSettled)) {
      const windowState = await this.galleryPage.waitForDecodedProductionCardWindow({
        timeout: options.windowTimeout,
      });
      settledWindows += 1;
      windowState.decodedCards.forEach((entry) => {
        if (!excludedKeys.has(entry.key)) observed.set(entry.key, entry.productionSrc);
      });
      if (observed.size >= requiredCount && untilCoverEvicted) {
        await this.galleryPage.waitForCoverSchedulerIdle({
          timeout: options.schedulerTimeout || 30000,
        });
        evictionSettled = !(await this.galleryPage.readCoverCacheState(untilCoverEvicted)).active;
      }
      if (observed.size >= requiredCount && evictionSettled) break;
      if (settledWindows >= maxSteps) break;

      const scrollState = await this.readGalleryScrollState();
      const atTop = scrollState.scrollTop <= 2;
      const atBottom = scrollState.scrollTop >= scrollState.maxScrollTop - 2;
      if (direction > 0 && atBottom) {
        direction = -1;
        reversedAtBottom = true;
      } else if (direction < 0 && atTop) {
        break;
      }
      if (scrollState.maxScrollTop <= 0) break;

      const deltaY = direction * Math.max(240, Math.round(scrollState.clientHeight * 0.7));
      await this.scrollGalleryBy(deltaY);
      await this.galleryPage.waitForGalleryScrollMovement(scrollState.scrollTop, direction, {
        timeout: options.scrollTimeout,
      });
    }
    if (observed.size < requiredCount) {
      throw new Error(
        `Expected ${requiredCount} distinct decoded gallery cards, observed ${observed.size} `
        + `after ${settledWindows} settled virtual windows (max ${maxSteps}); `
        + `bottom reverse ${reversedAtBottom ? 'started' : 'not reached'}.`,
      );
    }
    if (!evictionSettled) {
      throw new Error(
        `Expected cover "${untilCoverEvicted}" to leave the active preview cache after `
        + `${settledWindows} settled virtual windows (max ${maxSteps}), but it remained active.`,
      );
    }
    return [...observed.entries()]
      .slice(0, requiredCount)
      .map(([key, productionSrc]) => ({ key, productionSrc }));
  }

  async waitForCoverSchedulerIdle(options = {}) {
    await this.galleryPage.waitForCoverSchedulerIdle(options);
  }

  async readCoverCacheState(productionUrl) {
    return this.galleryPage.readCoverCacheState(productionUrl);
  }

  async readAlbumGalleryViewportState(artistName, albumName, options = {}) {
    return this.galleryPage.readAlbumGalleryViewportState(artistName, albumName, options);
  }

  async readAlbumRatingSurface(artistName, albumName) {
    const albumCard = this.galleryPage.albumCard;
    const row = albumCard.ratingRowByArtistAndAlbum(artistName, albumName);
    const rowCount = await row.count();
    if (rowCount === 0) {
      return {
        rowCount: 0,
        starCount: 0,
        filledStarCount: 0,
        emptyStarCount: 0,
        role: '',
        ariaLabel: '',
        text: '',
        glyphs: [],
        filledColor: '',
        emptyColor: '',
      };
    }
    // parity-check: allow-read-only-measurement-evaluate -- read one connected production rating row atomically
    return row.evaluate((ratingRow, selectors) => {
      const stars = ratingRow.querySelector(selectors.stars);
      const starPositions = Array.from(ratingRow.querySelectorAll(selectors.starPositions));
      const filledStars = starPositions.filter((star) => star.classList.contains('filled'));
      const emptyStars = starPositions.filter((star) => !star.classList.contains('filled'));
      const text = ratingRow.querySelector(selectors.text);
      return {
        rowCount: 1,
        starCount: starPositions.length,
        filledStarCount: filledStars.length,
        emptyStarCount: emptyStars.length,
        role: String(stars?.getAttribute('role') || '').trim(),
        ariaLabel: String(stars?.getAttribute('aria-label') || '').trim(),
        text: String(text?.textContent || '').trim(),
        glyphs: starPositions.map((star) => String(star.textContent || '').trim()),
        filledColor: filledStars.length > 0 ? getComputedStyle(filledStars[0]).color : '',
        emptyColor: emptyStars.length > 0 ? getComputedStyle(emptyStars[0]).color : '',
      };
    }, {
      stars: albumCard.ratingStarsWithinRowSelector,
      starPositions: albumCard.ratingStarWithinRowSelector,
      text: albumCard.ratingTextWithinRowSelector,
    });
  }

  async readAlbumRatingLayout(artistName, albumName) {
    const albumCard = this.galleryPage.albumCard;
    const row = albumCard.ratingRowByArtistAndAlbum(artistName, albumName);
    // parity-check: allow-read-only-measurement-evaluate -- inspect production rating-row geometry only
    return row.evaluate((ratingRow, selectors) => {
      const stars = ratingRow.querySelector(selectors.stars);
      const starPositions = Array.from(ratingRow.querySelectorAll(selectors.starPositions));
      const ratingText = ratingRow.querySelector(selectors.ratingText);
      if (!(stars instanceof HTMLElement) || starPositions.length !== 10) {
        throw new Error('Expected one album rating row with ten star positions.');
      }
      const rowBounds = ratingRow.getBoundingClientRect();
      const starBounds = starPositions.map((star) => star.getBoundingClientRect());
      const firstStarBounds = starBounds[0];
      const lastStarBounds = starBounds[starBounds.length - 1];
      const ratingTextBounds = ratingText instanceof HTMLElement
        ? ratingText.getBoundingClientRect()
        : null;
      return {
        rowWidth: rowBounds.width,
        starFontSize: Number.parseFloat(getComputedStyle(starPositions[0]).fontSize),
        starGlyphSpan: lastStarBounds.right - firstStarBounds.left,
        starsWidth: stars.getBoundingClientRect().width,
        starLineSpread: Math.max(...starBounds.map((bounds) => bounds.top))
          - Math.min(...starBounds.map((bounds) => bounds.top)),
        numericGap: ratingTextBounds ? ratingTextBounds.left - lastStarBounds.right : null,
      };
    }, {
      stars: albumCard.ratingStarsWithinRowSelector,
      starPositions: albumCard.ratingStarWithinRowSelector,
      ratingText: albumCard.ratingTextWithinRowSelector,
    });
  }

  async readArtistHeadingGalleryViewportState(artistName) {
    const heading = this.galleryPage.headingByArtistName(artistName);
    if (!(await heading.count())) {
      return { attached: false, intersects: false, offscreen: true };
    }
    const [headingBounds, galleryBounds] = await Promise.all([
      heading.boundingBox(),
      this.galleryPage.galleryScroll.boundingBox(),
    ]);
    if (!headingBounds) {
      return { attached: true, intersects: false, offscreen: true };
    }
    if (!galleryBounds) {
      throw new Error('Expected the gallery scroll surface to be visible.');
    }
    const intersects = headingBounds.x + headingBounds.width > galleryBounds.x
      && headingBounds.x < galleryBounds.x + galleryBounds.width
      && headingBounds.y + headingBounds.height > galleryBounds.y
      && headingBounds.y < galleryBounds.y + galleryBounds.height;
    return { attached: true, intersects, offscreen: !intersects };
  }

  async readFirstArtistAlbumGalleryViewportState(artistName) {
    const card = this.galleryPage.firstAlbumCardByArtistName(artistName);
    if (!(await card.count())) {
      return { attached: false, detached: true, intersects: false, offscreen: true };
    }
    const [cardBounds, galleryBounds] = await Promise.all([
      card.boundingBox(),
      this.galleryPage.galleryScroll.boundingBox(),
    ]);
    if (!cardBounds) {
      return { attached: true, detached: false, intersects: false, offscreen: true };
    }
    if (!galleryBounds) {
      throw new Error('Expected the gallery scroll surface to be visible.');
    }
    const intersects = cardBounds.x + cardBounds.width > galleryBounds.x
      && cardBounds.x < galleryBounds.x + galleryBounds.width
      && cardBounds.y + cardBounds.height > galleryBounds.y
      && cardBounds.y < galleryBounds.y + galleryBounds.height;
    return { attached: true, detached: false, intersects, offscreen: !intersects };
  }

  async readArtistSelectionGalleryViewportState(artistName, retainedAlbumName) {
    const [scroll, heading, firstAlbum, retainedAlbum] = await Promise.all([
      this.readGalleryScrollState(),
      this.readArtistHeadingGalleryViewportState(artistName),
      this.readFirstArtistAlbumGalleryViewportState(artistName),
      this.readAlbumGalleryViewportState(artistName, retainedAlbumName),
    ]);
    return { scroll, heading, firstAlbum, retainedAlbum };
  }

  async scrollAlbumAwayFromViewport(artistName, albumName, options = {}) {
    const beforeScroll = await this.readGalleryScrollState();
    const beforeAlbum = await this.readAlbumGalleryViewportState(artistName, albumName);
    if (!beforeAlbum.attached || !beforeAlbum.intersects) {
      throw new Error(`Expected album "${albumName}" to intersect the gallery before scrolling away.`);
    }
    const plan = planGalleryScrollAway(beforeScroll);
    await this.scrollGalleryBy(plan.deltaY);
    await this.galleryPage.waitForPageCondition((selectors) => {
      const normalize = (value) => String(value || '').replace(/\s+/gu, ' ').trim();
      const galleryScroll = document.querySelector(selectors.galleryScrollSelector);
      if (!(galleryScroll instanceof HTMLElement)) return false;
      const moved = Math.abs(galleryScroll.scrollTop - selectors.beforeScrollTop)
        >= selectors.minimumScrollDelta;
      if (!moved) return false;
      const sections = Array.from(document.querySelectorAll(selectors.artistSectionSelector));
      const contextName = normalize(document.querySelector(selectors.singleArtistContextSelector)
        ?.querySelector(selectors.singleArtistContextNameSelector)?.textContent);
      const section = sections.find((candidate) => normalize(
        candidate.querySelector(selectors.artistHeadingSelector)?.textContent,
      ) === normalize(selectors.artistName))
        || (sections.length === 1 && !sections[0].querySelector(selectors.artistHeadingSelector)
          && contextName === normalize(selectors.artistName) ? sections[0] : null);
      const card = section instanceof HTMLElement
        ? Array.from(section.querySelectorAll(selectors.albumCardSelector)).find((candidate) => (
          normalize(candidate.querySelector(selectors.albumTitleSelector)?.textContent)
            === normalize(selectors.albumName)
        ))
        : null;
      if (!(card instanceof HTMLElement)) return true;
      const galleryBounds = galleryScroll.getBoundingClientRect();
      const cardBounds = card.getBoundingClientRect();
      return cardBounds.right <= galleryBounds.left
        || cardBounds.left >= galleryBounds.right
        || cardBounds.bottom <= galleryBounds.top
        || cardBounds.top >= galleryBounds.bottom;
    }, {
      timeout: options.timeout || 15000,
    }, {
      galleryScrollSelector: this.galleryPage.galleryScrollSelector,
      artistSectionSelector: this.galleryPage.artistSectionSelector,
      singleArtistContextSelector: this.galleryPage.albumCard.singleArtistContextSelector,
      singleArtistContextNameSelector: this.galleryPage.albumCard.singleArtistContextNameSelector,
      artistHeadingSelector: this.galleryPage.artistHeadingWithinSectionSelector,
      albumCardSelector: this.galleryPage.albumCardWithinSectionSelector,
      albumTitleSelector: this.galleryPage.albumTitleButtonWithinSectionSelector,
      artistName,
      albumName,
      beforeScrollTop: beforeScroll.scrollTop,
      minimumScrollDelta: plan.minimumScrollDelta,
    });
    const afterScroll = await this.readGalleryScrollState();
    const afterAlbum = await this.readAlbumGalleryViewportState(artistName, albumName);
    return {
      beforeScroll,
      afterScroll,
      album: afterAlbum,
      scrollDelta: afterScroll.scrollTop - beforeScroll.scrollTop,
      minimumScrollDelta: plan.minimumScrollDelta,
      direction: plan.direction,
    };
  }

  async returnToAlbumAfterScrollAway(artistName, albumName, awayState, options = {}) {
    const scrollDelta = Number(awayState?.scrollDelta || 0);
    const minimumScrollDelta = Number(awayState?.minimumScrollDelta || 0);
    if (!(Math.abs(scrollDelta) >= minimumScrollDelta && minimumScrollDelta > 0)) {
      throw new Error('Returning to an album requires measured scroll-away movement.');
    }
    await this.scrollGalleryBy(-scrollDelta);
    await this.scrollToAlbumUnderHeading(artistName, albumName, {
      ...options,
      direction: -Number(awayState.direction || 1),
      waitAtBoundary: true,
    });
  }

  // The album at the gallery's top once the gallery stands still.
  async readSettledGalleryTopAlbum() {
    let last = null;
    await expect(async () => {
      const now = await this.galleryPage.readGalleryTopAlbum();
      const same = JSON.stringify(now) === JSON.stringify(last);
      last = now;
      expect(same, 'the gallery stands still').toBe(true);
    }).toPass({ timeout: 10000, intervals: [200] });
    return last;
  }

  async scrollGalleryBy(deltaY, options = {}) {
    if (!Number.isFinite(deltaY) || Math.abs(deltaY) < 1) return;
    await this.galleryPage.galleryScroll.hover(options);
    await this.galleryPage.page.mouse.wheel(0, deltaY);
  }

  // Wheels to the end of the loaded gallery as the page has it after each wheel. A height read once is short
  // while the albums are still being laid out: a wheel by it stopped mid-list (FTC-IAR-W12, 2026-12-24).
  async scrollGalleryToLoadedEnd(options = {}) {
    let scrollState = await this.readGalleryScrollState();
    while (scrollState.scrollTop < scrollState.maxScrollTop - 2) {
      await this.scrollGalleryBy(scrollState.maxScrollTop - scrollState.scrollTop);
      await this.galleryPage.waitForGalleryScrollMovement(scrollState.scrollTop, 1, {
        timeout: options.timeout || 30000,
      });
      scrollState = await this.readGalleryScrollState();
    }
    return scrollState;
  }

  // The gallery's scroll position alone, also while a page of more albums failed to load.
  async readGalleryScrollTop() {
    // parity-check: allow-read-only-measurement-evaluate -- read the gallery scroll position without changing application state
    return this.galleryPage.galleryScroll.evaluate(galleryScroll => galleryScroll.scrollTop);
  }

  async readGalleryScrollState() {

    // parity-check: allow-read-only-measurement-evaluate -- read gallery geometry and the actual loaded-page boundary without changing application state
    const metrics = await this.galleryPage.galleryScroll.evaluate((galleryScroll) => ({

      scrollTop: galleryScroll.scrollTop,
      clientHeight: galleryScroll.clientHeight,
      maxScrollTop: Math.max(0, galleryScroll.scrollHeight - galleryScroll.clientHeight),
      hasMore: Boolean(state.view?.gallery_page?.has_more),
      pageCursor: String(state.view?.gallery_page?.next_cursor || ''),
      pageRevision: String(state.view?.gallery_page?.revision || ''),
      // The latest completed render's generation, read with scrollTop: a later data re-render is a new generation.
      renderGeneration: Number.isFinite(globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__?.latestRender?.renderGeneration)
        ? globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__.latestRender.renderGeneration
        : null,
    }));
    const observation = this.galleryPage.productionViewObserver.read();
    if (observation.latestGalleryPageError) {
      throw new Error(`Production view observation failed: ${observation.latestGalleryPageError}`);
    }
    return {
      ...metrics,
      pagination: {
        page: observation.latestGalleryPage,
        busy: observation.galleryBusy,
      },
    };
  }

  async readVirtualGridDiagnostics() {
    return this.galleryPage.readVirtualGridDiagnostics();
  }

  async waitForGalleryScrollPosition(targetScrollTop, options = {}) {
    const target = Math.max(0, Number(targetScrollTop || 0));
    const tolerance = Math.max(0, Number(options.tolerance ?? 2));
    let lastScrollState = null;
    try {
      await expect.poll(async () => {
        lastScrollState = await this.readGalleryScrollState();
        return Math.abs(Number(lastScrollState.scrollTop || 0) - target);
      }, {
        message: `Expected the gallery to settle back at scroll position ${target}.`,
        timeout: Number(options.timeout || 10000),
        intervals: [16, 32, 50, 100],
      }).toBeLessThanOrEqual(tolerance);
    } catch (error) {
      const diagnostics = await this.readVirtualGridDiagnostics();
      throw new Error(
        `Gallery scroll did not settle at ${target}; last state `
        + `${JSON.stringify(lastScrollState)}; virtual grid ${JSON.stringify(diagnostics)}.`,
        { cause: error },
      );
    }
    return lastScrollState;
  }

  async waitForGalleryScrollAtStart(options = {}) {
    await this.galleryPage.waitForPageCondition((selectors) => {
      const galleryScroll = document.querySelector(selectors.galleryScrollSelector);
      return galleryScroll instanceof HTMLElement && galleryScroll.scrollTop <= 2;
    }, {
      timeout: options.timeout || 10000,
    }, {
      galleryScrollSelector: this.galleryPage.galleryScrollSelector,
    });
    return this.readGalleryScrollState();
  }

  async jumpGalleryToMiddle(options = {}) {
    await this.scrollGalleryToMiddle();
    if (Number(options.settleMs || 0) > 0) {
      await this.galleryPage.page.waitForTimeout(Number(options.settleMs));
    }
    return this.readJumpScrollState();
  }

  async readJumpScrollState() {
    const scrollState = await this.readGalleryScrollState();
    return {
      visibleArtists: (await this.galleryPage.artistHeadings.allTextContents())
        .map((artistName) => artistName.trim())
        .filter(Boolean),
      scrollTop: scrollState.scrollTop,
      maxScrollTop: scrollState.maxScrollTop,
    };
  }

  async readVisibleAlbumDetailButtonIndexes() {
    const scroller = await this.galleryPage.galleryScroll.boundingBox();
    if (!scroller) throw new Error('Expected the gallery scroll surface to be visible.');
    const visibleIndexes = [];
    const buttons = this.galleryPage.albumDetailsButtons;
    const buttonCount = await buttons.count();
    for (let index = 0; index < buttonCount; index += 1) {
      const bounds = await buttons.nth(index).boundingBox();
      if (!bounds) continue;
      if (bounds.y + bounds.height > scroller.y
        && bounds.y < scroller.y + scroller.height
        && bounds.width > 0
        && bounds.height > 0) {
        visibleIndexes.push(index);
      }
    }
    return visibleIndexes;
  }

  async startAlbumCardMultiplicityObservation(expected) {
    return this.galleryPage.startAlbumCardMultiplicityObservation(expected);
  }

  async observeAlbumCardMultiplicityDuring(expected, action) {
    const observation = await this.startAlbumCardMultiplicityObservation(expected);
    try {
      const actionResult = await action((phase) => observation.checkpoint(phase));
      return {
        actionResult,
        observation: await observation.finish(),
      };
    } catch (error) {
      const finalObservation = await observation.finish();
      throw new Error(
        `${error.message} Album-card multiplicity: ${JSON.stringify(finalObservation)}`,
        { cause: error },
      );
    }
  }

  async observeStableAlbumTopologyDuring(expected, action) {
    const observation = await this.galleryPage.startStableAlbumTopologyObservation(expected);
    try {
      const actionResult = await action(
        (phase, options = {}) => observation.checkpoint(phase, options),
      );
      return {
        actionResult,
        observation: await observation.finish(),
      };
    } catch (error) {
      const finalObservation = await observation.finish();
      throw new Error(
        `${error.message} Stable album topology: ${JSON.stringify(finalObservation)}`,
        { cause: error },
      );
    }
  }

  async expectStableAlbumTopologyTransitionDuring(expected, action) {
    const result = await this.observeStableAlbumTopologyDuring(expected, action);
    expect(result.observation.armed).toBe(true);
    expect(result.observation.violations).toEqual([]);
    expect(result.observation.finalSample.cards).toEqual(
      result.observation.baseline.cards,
    );
    const initialCards = result.observation.samples.find(
      (sample) => sample.phase === 'initial',
    )?.cards || [];
    const settledCards = result.observation.baseline.cards;
    const unexpectedTransientTopologies = result.observation.samples
      .filter((sample) => (
        JSON.stringify(sample.cards) !== JSON.stringify(initialCards)
        && JSON.stringify(sample.cards) !== JSON.stringify(settledCards)
      ))
      .map((sample) => ({
        cards: sample.cards,
        phase: sample.phase,
      }));
    expect(
      unexpectedTransientTopologies,
      'Expected one direct full-gallery topology transition without temporary cards or positions.',
    ).toEqual([]);

    const editedAlbumNames = new Set([
      ...(expected.identities || []).map((identity) => String(identity.album || '').trim()),
      ...(expected.absentIdentities || []).map((identity) => String(identity.album || '').trim()),
    ]);
    const mountedWindowTransition = evaluateMountedAlbumWindowTransition({
      editedAlbumNames,
      initialCards,
      settledCards,
    });
    expect(
      mountedWindowTransition.sharedSettled,
      'Expected unrelated mounted album identities and relative DOM order to remain stable.',
    ).toEqual(mountedWindowTransition.sharedInitial);
    expect(
      mountedWindowTransition.removedAtSuffix,
      'Expected any unrelated virtual-window eviction to occur only at the trailing boundary.',
    ).toBe(true);
    expect(
      mountedWindowTransition.addedAtSuffix,
      'Expected any unrelated virtual-window admission to occur only at the trailing boundary.',
    ).toBe(true);
    expect(
      mountedWindowTransition.boundaryChangeCount,
      'Expected virtual-window boundary changes not to exceed the edited-card insertion/removal.',
    ).toBeLessThanOrEqual(mountedWindowTransition.boundaryChangeBudget);
    return result;
  }

  async inspectExactAlbumDetailsAfterClosingCurrentModal(trackModalActions, expected) {
    await trackModalActions.closeIfOpen();
    await this.selectAlbumDetailsByIdentity(expected);
    const summary = await trackModalActions.waitForExactAlbumDetails(expected);
    await trackModalActions.close();
    return summary;
  }

  async readAlbumIdentityCardCount(expected) {
    return this.galleryPage.albumCard.cardByIdentity(
      String(expected.artist || '').trim(),
      String(expected.album || '').trim(),
      String(expected.year || '').trim(),
    ).count();
  }

  async readAlbumCardCount(expected) {
    return this.galleryPage.albumCard.cardsByArtistAndAlbum(
      String(expected.artist || '').trim(),
      String(expected.album || '').trim(),
    ).count();
  }

  /** Records every painted frame of the gallery's place and header until `finish` checks them. */
  async startPaintedPlacementRecorder() {
    return startFrameStateRecorder(this.galleryPage.page, this.galleryPage.galleryPlacementProbes, { afterPaint: true });
  }

  /**
   * The first painted frame of an artist's newly selected gallery shows it from the top, under that artist's
   * own header: never the previous gallery's place under another section's header (FTC-ALBUM-DETAILS-021).
   */
  async expectSelectedGalleryFirstPaintedAtTop(recorder, artist) {
    const frames = await recorder.finish();
    const header = (frame) => String(frame.state.context?.text || '');
    const shownBefore = header(frames[0]);
    const firstNew = frames.find((frame) => frame.state.scroller?.clientHeight > 0
      && header(frame) && header(frame) !== shownBefore);
    const timeline = frames.map((frame) => `${frame.at} ms top ${frame.state.scroller?.scrollTop} of a `
      + `${frame.state.scroller?.clientHeight} px view: "${header(frame)}"`).join('; ');
    if (!firstNew) {
      // The gallery already showed this artist: no new gallery was painted.
      expect(shownBefore, `no painted frame changed the gallery header (${timeline})`).toContain(artist);
      return;
    }
    expect(header(firstNew), `the first painted frame of the new gallery names its artist (${timeline})`)
      .toContain(artist);
    expect(firstNew.state.scroller.scrollTop, `the first painted frame of the new gallery is at its top (${timeline})`)
      .toBe(0);
  }

  async expectAlbumAbsentFromSettledGallery(expected) {
    const deadline = Date.now() + 30000;
    // Read-only diagnostics: the settle conditions of the last read, named in the error if the poll times out.
    let lastSettleEvidence = null;
    try {
    await expect.poll(async () => {
      const snapshot = await this.galleryPage.readAlbumTargetState(expected, { fullProjection: true });
      lastSettleEvidence = Object.fromEntries([
        'busy', 'activeLoader', 'pendingViewTransition', 'startupHydrating', 'canonicalApplied',
        'inputQuery', 'expectedQuery', 'locationQuery', 'canonicalInventoryComplete', 'canonicalScopeComplete',
        'canonicalMatch', 'attachedMatch',
      ].map((key) => [key, snapshot[key]]));
      const settled = !snapshot.busy && !snapshot.activeLoader && !snapshot.pendingViewTransition
        && !snapshot.startupHydrating && snapshot.canonicalApplied
        && snapshot.inputQuery === snapshot.expectedQuery
        && snapshot.locationQuery === snapshot.expectedQuery;
      if (settled && snapshot.canonicalInventoryComplete === false) {
        const scroll = await this.readGalleryScrollState();
        if (scroll.hasMore && Date.now() < deadline) {
          if (scroll.scrollTop >= scroll.maxScrollTop - 2) {
            await this.galleryPage.waitForRootGalleryBoundaryProgress(scroll, { deadline });
          } else {
            const stepDeadline = Math.min(deadline, Date.now() + 5000);
            const wheel = () => this.scrollGalleryBy(scroll.maxScrollTop - scroll.scrollTop, {
              timeout: Math.max(1, stepDeadline - Date.now()),
            });
            await wheel();
            await this.galleryPage.waitForGalleryScrollMovement(scroll.scrollTop, 1, {
              deadline: stepDeadline, previousMaxScrollTop: scroll.maxScrollTop, onExtentExpanded: wheel,
            });
          }
        }
      }
      return {

        settled: settled && (
          snapshot.canonicalInventoryComplete ?? snapshot.canonicalScopeComplete
        ) === true,

        canonicalMatch: snapshot.canonicalMatch,
        attachedMatch: snapshot.attachedMatch,
      };
    }, { timeout: 30000 }).toEqual({ settled: true, canonicalMatch: false, attachedMatch: false });
    } catch (error) {
      error.message = `${error.message}
Last settle evidence: ${JSON.stringify(lastSettleEvidence)}`;
      throw error;
    }
  }

  async openOwnedAlbumOrLooseTracksInTagEditor({ artist, album, year, searchToolbarActions,
    trackModalActions, artistPageSettingsActions, tagEditorActions, expectedTrackCount }) {
    await this.goto('/?surface=albums');
    await this.waitForGalleryReady();
    await searchToolbarActions.search(album, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(album);
    if (await this.readAlbumIdentityCardCount({ artist, album, year })) {
      await this.selectAlbumDetailsByIdentity({ artist, album, year });
      await trackModalActions.waitForInteractiveSummary();
      await trackModalActions.openTagEditor();
    } else {
      await this.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
      await this.waitForGalleryReady();
      await artistPageSettingsActions.openNonAlbumTracks(expectedTrackCount);
      await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
    }
    await tagEditorActions.waitForOpen({ expectedTrackCount });
  }

  async openSearchedAlbumDetails({ artist, album, year, searchToolbarActions, trackModalActions }) {
    await this.goto('/?surface=albums');
    await this.waitForGalleryReady();
    await searchToolbarActions.search(album, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(album);
    await this.selectAlbumDetailsByIdentity({ artist, album, year });
    await trackModalActions.waitForInteractiveSummary();
  }

  async readAlbumCardSummaryByIdentity(expected) {
    const card = this.galleryPage.albumCard.cardByIdentity(
      String(expected.artist || '').trim(),
      String(expected.album || '').trim(),
      String(expected.year || '').trim(),
    );
    await expect(card).toHaveCount(1);
    return {
      subtitle: (await this.galleryPage.albumCard.readVisibleMetadata(card)).artist,
      trackCount: String(
        await card.locator(
          this.galleryPage.albumCard.trackCountWithinCardSelector,
        ).textContent() || '',
      ).trim(),
    };
  }
}
