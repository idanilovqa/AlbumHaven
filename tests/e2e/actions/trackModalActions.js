import { expect } from '../helpers/clockExpect.js';
import { clockIsRunning, waitAtEachFrame, waitForState } from '../helpers/clockScope.js';
import { observeInteractionBreakdown } from '../helpers/performanceHelpers.js';
import { readActionButtonPresentation } from '../helpers/problematicDetailEvidence.js';

const LASTFM_JOURNEY_PATHS = new Set([
  '/playback/session/now-playing',
  '/playback/session/scrobble',
  '/playback/session/complete',
]);

function matchingLastfmJourneyPath(request) {
  if (!request || request.method() !== 'POST') return '';
  const pathname = new URL(request.url()).pathname;
  return LASTFM_JOURNEY_PATHS.has(pathname) ? pathname : '';
}

function journeyTitles(events) {
  return events.map((event) => String(event.request?.title || '').trim());
}

export function observeLastfmJourneyRequests(page) {
  const nowPlaying = [];
  const scrobbles = [];
  const completions = [];
  const inFlightRequests = new Map();
  const pendingResponseReads = new Set();

  const ensureLifecycle = (request, pathname = matchingLastfmJourneyPath(request)) => {
    if (!pathname) return null;
    if (!inFlightRequests.has(request)) {
      const event = {
        request: request.postDataJSON(),
        response: null,
        status: null,
      };
      const lifecycle = {
        pathname,
        event,
        requestFinished: false,
        responseBodyFinished: false,
      };
      inFlightRequests.set(request, lifecycle);
      if (pathname === '/playback/session/scrobble') {
        scrobbles.push(event);
      } else if (pathname === '/playback/session/now-playing') {
        nowPlaying.push(event);
      } else {
        completions.push(event);
      }
    }
    return inFlightRequests.get(request);
  };
  const settleLifecycle = (request) => {
    const lifecycle = inFlightRequests.get(request);
    if (lifecycle?.requestFinished && lifecycle.responseBodyFinished) {
      inFlightRequests.delete(request);
    }
  };
  const onRequest = (request) => {
    ensureLifecycle(request);
  };
  const onResponse = (response) => {
    const request = response.request();
    const pathname = matchingLastfmJourneyPath(request);
    const lifecycle = ensureLifecycle(request, pathname);
    if (!lifecycle || lifecycle.responseReadStarted) return;
    lifecycle.responseReadStarted = true;
    const responseRead = response.json().then((responsePayload) => {
      lifecycle.event.response = responsePayload;
      lifecycle.event.status = response.status();
    }).catch((error) => {
      lifecycle.event.response = { ok: false, error: error?.message || String(error) };
      lifecycle.event.status = response.status();
    }).finally(() => {
      lifecycle.responseBodyFinished = true;
      pendingResponseReads.delete(responseRead);
      settleLifecycle(request);
    });
    pendingResponseReads.add(responseRead);
  };
  const onRequestFinished = (request) => {
    const lifecycle = ensureLifecycle(request);
    if (!lifecycle) return;
    lifecycle.requestFinished = true;
    settleLifecycle(request);
  };
  const onRequestFailed = (request) => {
    const lifecycle = ensureLifecycle(request);
    if (!lifecycle) return;
    lifecycle.event.response = {
      ok: false,
      error: request.failure()?.errorText || 'Matching Last.fm journey request failed.',
    };
    lifecycle.event.status = 0;
    lifecycle.requestFinished = true;
    lifecycle.responseBodyFinished = true;
    settleLifecycle(request);
  };

  page.on('request', onRequest);
  page.on('response', onResponse);
  page.on('requestfinished', onRequestFinished);
  page.on('requestfailed', onRequestFailed);

  return {
    nowPlaying,
    scrobbles,
    completions,
    async waitForStableExactJourneys({
      scrobbleTitles,
      completionTitles,
      timeout = 60000,
    }) {
      let stableExactObservations = 0;
      await expect.poll(
        () => {
          const exactCountsAndIdentities = (
            JSON.stringify(journeyTitles(scrobbles)) === JSON.stringify(scrobbleTitles)
            && JSON.stringify(journeyTitles(completions)) === JSON.stringify(completionTitles)
          );
          const quiescent = inFlightRequests.size === 0 && pendingResponseReads.size === 0;
          stableExactObservations = exactCountsAndIdentities && quiescent
            ? stableExactObservations + 1
            : 0;
          return stableExactObservations;
        },
        {
          message: 'Expected exact Last.fm journeys to remain stable after every matching request settled.',
          timeout,
          intervals: [250, 500, 750, 1000],
        },
      ).toBeGreaterThanOrEqual(2);
    },
    async stop() {
      page.off('request', onRequest);
      page.off('response', onResponse);
      page.off('requestfinished', onRequestFinished);
      page.off('requestfailed', onRequestFailed);
      await Promise.allSettled([...pendingResponseReads]);
    },
  };
}

export class TrackModalActions {
  constructor(trackModal) {
    this.trackModal = trackModal;
  }

  async readTrackCreditColorsAt(index) {
    return this.trackModal.readTrackCreditColorsAt(index);
  }

  async readHeaderTags() {
    return this.trackModal.headerTags.allInnerTexts();
  }

  // The release type and every genre of the header (its pill list keeps them all, shown or behind its "…").
  async readReleaseTypeAndGenres() {
    const { headerGenrePills, headerReleaseType } = this.trackModal;
    return { releaseType: String(await headerReleaseType.first().textContent() || '').trim(), genres: await headerGenrePills.allInnerTexts() };
  }

  // The release pages under the album art: each link's label and address.
  async readReleasePages() {
    const links = await this.trackModal.releasePageLinks.all();
    return Promise.all(links.map(async (link) => ({
      label: String(await link.textContent() || '').trim(),
      href: await link.getAttribute('href'),
    })));
  }

  async waitForReady(options = {}) {
    await this.trackModal.waitForPageCondition((selectors) => {
      const modal = document.querySelector(selectors.dialogSelector);
      const loadingRow = document.querySelector(selectors.loadingRowSelector);
      const trackRows = document.querySelectorAll(selectors.trackRowSelector).length;
      return modal instanceof HTMLElement && !modal.hidden && !loadingRow && trackRows > 0;
    }, {
      timeout: options.timeout || 60000,
    }, {
      dialogSelector: this.trackModal.dialogSelector,
      loadingRowSelector: this.trackModal.loadingRowSelector,
      trackRowSelector: this.trackModal.trackRowSelector,
    });
  }

  async waitForClosed(options = {}) {
    await this.trackModal.waitForHidden(this.trackModal.dialog, { timeout: options.timeout || 60000 });
  }

  // An open album regrouped into several albums: Album Details closes and the chooser lists them; the chosen
  // one opens.
  async chooseRegroupedAlbum({ count, album, timeout = 120000 }) {
    const chooser = this.trackModal.splitChooser;
    await waitForState(chooser, { timeout });
    await expect(this.trackModal.dialog).toBeHidden();
    await expect(chooser).toContainText(
      `This album was regrouped and is now split into ${count} albums. Choose the one you want to open.`,
    );
    await expect(this.trackModal.splitChooserChoices).toHaveCount(count);
    const openButton = chooser.getByRole('button', { name: 'Open album', exact: true });
    await expect(openButton).toBeDisabled();
    await this.trackModal.splitChooserChoices.filter({ hasText: album }).click();
    await openButton.click();
    await expect(chooser).toHaveCount(0);
  }

  // Before a timed Close of Album Details: brings the dialog to rest (no picture still downloading, by the caller's
  // watchImageRequests, and the Close button settled), then starts watching the close. Returns the click to time,
  // and finish(metric, closeMs), which prints where a close over targetMs spent its time.
  async prepareTimedClose(imageRequests, { targetMs }) {
    // Again whenever a picture started downloading while the dialog was coming to rest.
    let started;
    do {
      started = imageRequests.started();
      await imageRequests.idle();
      await this.waitForCloseControlSettled();
    } while (imageRequests.pending() || imageRequests.started() !== started);
    return this.watchTimedClose({ targetMs, controlSelector: this.trackModal.closeButtonSelector });
  }

  // Watches a Close of Album Details without waiting for anything or changing what is timed. Returns the click to time,
  // and finish(metric, closeMs), called once the clock has ended, which prints where a close over targetMs spent its
  // time: when the dialog was hidden, the longest gap between two frames, and when the app's clean-up after it ended.
  // Without a controlSelector it only notes each frame's time: no layout is read while the close is timed.
  async watchTimedClose({ targetMs, controlSelector = '' }) {
    if (!Number.isFinite(targetMs)) throw new TypeError(`A watched close needs the target of the close in ms, got ${targetMs}.`);
    const breakdown = await observeInteractionBreakdown(this.trackModal.page, {
      hiddenSelector: this.trackModal.dialogSelector,
      controlSelector,
      cleanupSelector: this.trackModal.titleSelector,
    });
    const click = {};
    return {
      clickClose: async () => {
        click.startedAt = Date.now();
        await this.clickClose();
        click.endedAt = Date.now();
      },
      async finish(metric, closeMs) {
        const slow = closeMs > targetMs;
        // The app cleans up two frames after the hide: a slow close is read once that has happened.
        const timeline = await breakdown.stop({ cleanupFrames: slow ? 30 : 0 });
        if (!slow) return;
        console.log(`[album-close-breakdown] ${metric} ${closeMs} ms ${JSON.stringify({
          clickStartMs: click.startedAt - timeline.startedAtEpochMs,
          clickMs: click.endedAt - click.startedAt,
          ...timeline,
        })}`);
      },
    };
  }

  // Album Details at rest before a timed Close: every picture in it has arrived, and for six frames in a row its
  // Close button is the same element in the same place with nothing over its centre. Playwright's click checks the
  // same things before it presses (the element's box equal on two animation frames, then that it receives the
  // press) and starts over when one fails, so a timed click on a dialog still settling times those checks too.
  async waitForCloseControlSettled() {
    // parity-check: allow-read-only-measurement-evaluate -- reads the dialog's pictures and its Close button's box only
    await this.trackModal.page.evaluate(async ({ pictures, close }) => {
      let node = null;
      let seen = '';
      let same = 0;
      for (let frame = 0; frame < 600 && same < 6; frame += 1) {
        await new Promise((resolve) => requestAnimationFrame(resolve));
        const now = document.querySelector(close);
        const box = now?.getBoundingClientRect();
        const under = box ? document.elementFromPoint(box.left + (box.width / 2), box.top + (box.height / 2)) : null;
        const picturesArrived = Array.from(document.querySelectorAll(pictures)).every((image) => image.complete);
        const read = box ? JSON.stringify([box.left, box.top, box.width, box.height]) : '';
        const atRest = picturesArrived && Boolean(under) && now.contains(under) && now === node && read === seen;
        same = atRest ? same + 1 : 0;
        node = now;
        seen = read;
      }
      if (same < 6) throw new Error('Album Details never came to rest before its timed close.');
    }, { pictures: this.trackModal.pictureSelector, close: this.trackModal.closeButtonSelector });
  }

  async clickClose(options = {}) {
    await this.trackModal.closeButton.click(options);
  }

  async close(options = {}) {
    await this.clickClose();
    await this.waitForClosed(options);
  }

  async backFromMobilePage(options = {}) {
    await expect(this.trackModal.mobilePage).toBeVisible();
    await expect(this.trackModal.mobileBackButton).toBeVisible();
    await this.trackModal.mobileBackButton.click();
    await this.waitForClosed(options);
  }

  async closeForegroundWithEscape(options = {}) {
    await this.trackModal.closeButton.click({ trial: true });
    await this.trackModal.pressEscape();
    await this.waitForClosed(options);
  }

  async closeIfOpen(options = {}) {
    if (!(await this.trackModal.dialog.isVisible())) return;
    try {
      await this.clickClose({ timeout: options.actionTimeout || 1000 });
    } catch (error) {
      if (!(await this.trackModal.dialog.isVisible())) return;
      throw error;
    }
    await this.waitForClosed(options);
  }

  async pressSpaceOnFocusedCloseControl(options = {}) {
    await this.waitForLoadedSummary(options);
    await this.trackModal.closeButton.focus();
    await expect(this.trackModal.closeButton).toBeFocused();
    await this.trackModal.closeButton.press('Space');
    await options.afterSpace?.();
    await this.waitForLoadedSummary(options);
    await expect(this.trackModal.closeButton).toBeFocused();
  }

  async readSummary() {
    const subtitle = await this.trackModal.mobilePage?.isVisible?.()
      ? this.trackModal.mobileSummary
      : this.trackModal.subtitle;
    // The cover can arrive while this runs (FTC-COVERS-046), so both cover states come from one page read.
    // parity-check: allow-read-only-measurement-evaluate -- atomic decoded visible album-cover state only
    const { coverLoaded, coverPlaceholderVisible } = await this.trackModal.detailedCoverImage.page().evaluate((selectors) => {
      const shown = (element) => Boolean(element)
        && element.getBoundingClientRect().width > 0
        && element.getBoundingClientRect().height > 0
        && getComputedStyle(element).visibility !== 'hidden';
      return {
        coverLoaded: Array.from(document.querySelectorAll(selectors.coverImage)).some((image) => (
          image instanceof HTMLImageElement
          && image.complete
          && image.naturalWidth > 0
          && image.getBoundingClientRect().width > 0
          && image.getBoundingClientRect().height > 0
        )),
        // Matches the empty box and the missing one alike.
        coverPlaceholderVisible: Array.from(document.querySelectorAll(selectors.missingArtbox)).some(shown),
      };
    }, {
      coverImage: this.trackModal.detailedCoverImageSelector,
      missingArtbox: this.trackModal.missingArtboxSelector,
    });
    return {
      title: String(await this.trackModal.title.textContent() || '').trim(),
      subtitle: String(await subtitle.textContent() || '').trim(),
      footer: String(await this.trackModal.footer.textContent() || '').trim(),
      total: String(await this.trackModal.albumTrackTable.total.textContent() || '').trim(),
      playButtons: await this.trackModal.playButtons.count(),
      trackRows: await this.trackModal.trackRows.count(),
      coverLoaded,
      coverPlaceholderVisible,
      coverReady: coverLoaded || coverPlaceholderVisible,
    };
  }

  async waitForLoadedSummary(options = {}) {
    await this.waitForReady(options);
    await this.trackModal.waitForPageCondition((selectors) => {
      const coverImage = document.querySelector(selectors.coverImageSelector);
      const coverPlaceholder = document.querySelector(selectors.coverPlaceholderSelector);
      const missingArtbox = document.querySelector(selectors.missingArtboxSelector);
      const coverLoaded = coverImage instanceof HTMLImageElement
        && coverImage.complete
        && coverImage.naturalWidth > 0
        && coverImage.getBoundingClientRect().width > 0
        && coverImage.getBoundingClientRect().height > 0;
      const finalNoCoverState = coverPlaceholder instanceof HTMLElement
        && !coverPlaceholder.hidden
        && coverPlaceholder.getBoundingClientRect().width > 0
        && coverPlaceholder.getBoundingClientRect().height > 0
        && coverPlaceholder.getAttribute('data-album-artbox-state') === 'empty';
      return coverLoaded || finalNoCoverState;
    }, {
      timeout: options.coverTimeout || options.timeout || 15000,
    }, {
      coverImageSelector: this.trackModal.detailedCoverImageSelector,
      coverPlaceholderSelector: this.trackModal.coverPlaceholderSelector,
      missingArtboxSelector: this.trackModal.missingArtboxSelector,
    });
    const summary = await this.readSummary();
    expect(summary.trackRows).toBeGreaterThan(0);
    expect(summary.playButtons).toBeGreaterThan(0);
    expect(summary.title).not.toEqual('');
    expect(summary.coverReady).toBe(true);
    return summary;
  }

  async waitForInteractiveSummary(options = {}) {
    let summary;
    const timeout = options.timeout || 60000;
    const isInteractive = async () => {
      const snapshot = await this.trackModal.readExactAlbumDetailsSnapshot({ includeSummary: true });
      summary = snapshot.summary;
      return snapshot.visible && !snapshot.loading
        && summary.trackRows > 0 && summary.playButtons > 0 && Boolean(summary.title)
        && (!options.expectedTitle || summary.title === options.expectedTitle);
    };
    if (clockIsRunning()) {
      await waitAtEachFrame(this.trackModal.page, isInteractive, { timeout, message: 'Expected an interactive Album Details' });
    } else {
      await expect.poll(isInteractive, { timeout }).toBe(true);
    }
    expect(summary.trackRows).toBeGreaterThan(0);
    expect(summary.playButtons).toBeGreaterThan(0);
    expect(summary.title).not.toEqual('');
    return summary;
  }

  async waitForTitle(expectedTitle, options = {}) {
    await expect.poll(async () => (await this.trackModal.readCanonicalAlbumIdentity()).replaceAll(' • ', ' - '), {
      timeout: options.timeout || 30000,
    }).toBe(String(expectedTitle).replaceAll(' • ', ' - '));
    return this.readSummary();
  }

  async readReleaseTabLabels() {
    return this.trackModal.readReleaseTabLabels();
  }

  async readFooterLines() {
    return this.trackModal.readFooterLines();
  }

  async readDiscGroupPresentation() {
    return this.trackModal.readDiscGroupPresentation();
  }

  async readTrackCredits(count) {
    return Promise.all(Array.from({ length: count }, async (_, index) => {
      const [visibleCredit, rawTrack] = await Promise.all([
        this.readTrackCreditAt(index),
        this.readTrackAt(index),
      ]);
      return {
        rawTitle: rawTrack.title,
        rawArtist: rawTrack.artist,
        ...visibleCredit,
      };
    }));
  }

  async waitForExactTrackRowCount(count, options = {}) {
    await expect(this.trackModal.trackRows).toHaveCount(Number(count), {
      timeout: options.timeout || 30000,
    });
    return this.readSummary();
  }

  async readAlbumSplitCredits({
    destinationCreditCount,
    destinationAlbum,
    destinationTrackCount,
    galleryActions,
    sourceCreditCount,
    sourceAlbum,
    sourceTrackCount,
  }) {
    await this.closeIfOpen();
    await galleryActions.waitForAlbumVisible(destinationAlbum);
    await galleryActions.clickRevealedAlbumDetailsByAlbumName(destinationAlbum);
    const destinationSummary = await this.waitForExactTrackRowCount(destinationTrackCount);
    const destination = {
      credits: await this.readTrackCredits(destinationCreditCount),
      trackRows: destinationSummary.trackRows,
    };

    await this.close();
    await galleryActions.clickRevealedAlbumDetailsByAlbumName(sourceAlbum);
    const sourceSummary = await this.waitForExactTrackRowCount(sourceTrackCount);
    const source = {
      credits: await this.readTrackCredits(sourceCreditCount),
      trackRows: sourceSummary.trackRows,
    };
    return { destination, source };
  }

  async restoreAlbumSplitIfVisible({
    destinationAlbum,
    galleryActions,
    sourceAlbum,
    tagEditorActions,
  }) {
    // A failed step may leave the Tag Editor open over the gallery; it would block every click below.
    await tagEditorActions.closeIfOpen();
    await this.closeIfOpen();
    if (!(await galleryActions.hasVisibleAlbum(destinationAlbum))) return false;
    await galleryActions.clickRevealedAlbumDetailsByAlbumName(destinationAlbum);
    await this.waitForLoadedSummary();
    await this.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 1 });
    await tagEditorActions.setAlbumName(sourceAlbum);
    await tagEditorActions.applyAndWaitForSavedFiles();
    await this.closeIfOpen();
    return true;
  }

  async waitForCoverImageLoaded(options = {}) {
    await this.trackModal.waitForPageCondition((selectors) => {
      const coverImage = document.querySelector(selectors.coverImageSelector);
      return coverImage instanceof HTMLImageElement
        && coverImage.complete
        && coverImage.naturalWidth > 0
        && coverImage.getBoundingClientRect().width > 0
        && coverImage.getBoundingClientRect().height > 0;
    }, {
      timeout: options.timeout || options.coverTimeout || 15000,
    }, {
      coverImageSelector: this.trackModal.detailedCoverImageSelector,
    });
    const summary = await this.readSummary();
    expect(summary.coverLoaded).toBe(true);
    return summary;
  }

  async waitForDetailedCoverImageCheckpoint(options = {}) {
    await this.waitForCoverImageLoaded(options);
    return this.trackModal.readDetailedCoverImageCheckpoint();
  }

  async readTrackRowGeometryAt(index) {
    return this.trackModal.albumTrackTable.readRowGeometry(this.trackModal.trackRows.nth(index));
  }

  /** The table's "Total Length: 1h 2m 3s" (or "2:03") in seconds. */
  async readTotalLengthSeconds() {
    const text = String(await this.trackModal.albumTrackTable.total.textContent() || '');
    expect(text).toMatch(/Total Length:/u);
    const clock = text.match(/(\d+):(\d{2})\b/u);
    if (clock) return Number(clock[1]) * 60 + Number(clock[2]);
    const units = { h: 3600, m: 60, s: 1 };
    return [...text.matchAll(/(\d+)\s*([hms])\b/gu)].reduce((sum, [, value, unit]) => sum + Number(value) * units[unit], 0);
  }

  async readTrackAt(index) {
    const row = this.trackModal.trackRowAt(index);
    const playButton = this.trackModal.playButtonAt(index);
    return {
      path: String(await row.getAttribute('data-track-row-path') || ''),
      title: String(await playButton.getAttribute('data-track-title') || ''),
      artist: String(await playButton.getAttribute('data-track-artist') || ''),
    };
  }

  async readTrackTitles() {
    // parity-check: allow-read-only-measurement-evaluate -- one atomic read of production modal track titles
    return this.trackModal.playButtons.evaluateAll((buttons) => (
      buttons.map((button) => String(button.getAttribute('data-track-title') || '').trim())
    ));
  }

  async waitForExactAlbumDetails(expected, options = {}) {
    const expectedTitle = String(expected.title || '').trim();
    const expectedTrackTitles = Array.isArray(expected.trackTitles)
      ? expected.trackTitles.map((title) => String(title || '').trim())
      : [];
    const expectedSnapshot = {
      title: expectedTitle,
      trackRowCount: expectedTrackTitles.length,
      trackTitles: expectedTrackTitles,
      ...(Array.isArray(expected.displayedTrackNumbers)
        ? { displayedTrackNumbers: expected.displayedTrackNumbers }
        : {}),
    };
    await expect.poll(async () => {
      const snapshot = await this.trackModal.readExactAlbumDetailsSnapshot();
      if (!Array.isArray(expected.displayedTrackNumbers)) {
        delete snapshot.displayedTrackNumbers;
      }
      return snapshot;
    }, {
      timeout: options.timeout || 30000,
      intervals: [100, 250, 500],
    }).toEqual(expectedSnapshot);
    // An inventory refresh can redraw the loading state just after the match.
    await this.waitForReady(options);
    return this.readSummary();
  }

  async readTrackCreditAt(index) {
    const { fullTitle, secondaryArtist } = await this.trackModal.readTrackTitleTextsAt(index);
    const title = secondaryArtist && fullTitle.endsWith(secondaryArtist)
      ? fullTitle.slice(0, -secondaryArtist.length).trim()
      : fullTitle;
    return { title, secondaryArtist };
  }

  async expectProblemLinkVisibleForTrack(trackTitle) {
    const trackRow = this.trackModal.trackRowByTitle(trackTitle);
    await expect(trackRow).toBeVisible();
    await expect(this.trackModal.problemButtonByTrackTitle(trackTitle)).toBeVisible();
  }

  async expectProblemLinkAbsentForTrack(trackTitle) {
    const trackRow = this.trackModal.trackRowByTitle(trackTitle);
    await expect(trackRow).toBeVisible();
    await expect(this.trackModal.problemButtonByTrackTitle(trackTitle)).toHaveCount(0);
  }

  async expectProblemLinksAbsent() {
    await expect(this.trackModal.trackRows.first()).toBeVisible();
    await expect(this.trackModal.problemButtons).toHaveCount(0);
  }

  async readTrackPathByTitle(trackTitle) {
    const trackRow = this.trackModal.trackRowByTitle(trackTitle);
    await expect(trackRow).toBeVisible();
    return String(await trackRow.getAttribute('data-track-row-path') || '');
  }

  // Hovers a track's "!" and returns what its tooltip says.
  async readProblemLinkTooltip(trackTitle) {
    const button = this.trackModal.problemButtonByTrackTitle(trackTitle);
    await expect(button).toBeVisible();
    await button.hover();
    return String(await button.getAttribute('title') || '');
  }

  async readEditTagsButtonPresentation() {
    return readActionButtonPresentation(this.trackModal.editTagsButton, this.trackModal.editTagsIcon);
  }

  async openProblematicFilesForTrack(trackTitle) {
    await this.trackModal.problemButtonByTrackTitle(trackTitle).click();
  }

  async openTagEditor() {
    await this.trackModal.editTagsButton.click();
  }

  async readAlbumIdentity() {
    return String(
      await this.trackModal.editTagsButton.getAttribute('data-album-key') || '',
    ).trim();
  }

  async playTrackAt(index, options = {}) {
    const track = await this.readTrackAt(index);
    const playButton = this.trackModal.playButtonAt(index);
    if (typeof options.recordClickBoundary === 'function') {
      await playButton.click({ trial: true });
      await options.recordClickBoundary(track);
    }
    await playButton.click();
    return track;
  }

  async playTrackByTitle(trackTitle, options = {}) {
    const row = this.trackModal.trackRowByTitle(trackTitle);
    const playButton = this.trackModal.playButtonByTrackTitle(trackTitle);
    const track = {
      path: String(await row.getAttribute('data-track-row-path') || ''),
      title: String(await playButton.getAttribute('data-track-title') || ''),
      artist: String(await playButton.getAttribute('data-track-artist') || ''),
    };
    if (typeof options.recordClickBoundary === 'function') {
      await playButton.click({ trial: true });
      await options.recordClickBoundary(track);
    }
    await playButton.click();
    return track;
  }

  async playTrackAtAndWaitForLastfmJourney(index, options = {}) {
    const expectedTitle = String(options.title || '');
    const track = await this.readTrackAt(index);
    if (expectedTitle && track.title !== expectedTitle) {
      throw new Error(`Expected to play ${JSON.stringify(expectedTitle)}, received ${JSON.stringify(track.title)}.`);
    }
    const scrobbleResponsePromise = this.trackModal.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/playback/session/scrobble'
    ), { timeout: options.timeout || 30000 });
    const completeResponsePromise = this.trackModal.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/playback/session/complete'
    ), { timeout: options.timeout || 30000 });
    await this.trackModal.playButtonAt(index).click();
    const scrobbleResponse = await scrobbleResponsePromise;
    const scrobble = await scrobbleResponse.json();
    if (!scrobbleResponse.ok() || scrobble.ok !== true || scrobble.scrobbled !== true) {
      throw new Error(`Expected accepted Last.fm scrobble, received HTTP ${scrobbleResponse.status()}: ${JSON.stringify(scrobble)}`);
    }
    const completeResponse = await completeResponsePromise;
    const completion = await completeResponse.json();
    if (!completeResponse.ok() || completion.ok !== true) {
      throw new Error(`Expected persisted playback completion, received HTTP ${completeResponse.status()}: ${JSON.stringify(completion)}`);
    }
    return { track, scrobble, completion };
  }

  async playTrackAtAndWaitForPendingLastfmJourney(index, options = {}) {
    const expectedTitle = String(options.title || '');
    const track = await this.readTrackAt(index);
    if (expectedTitle && track.title !== expectedTitle) {
      throw new Error(`Expected to play ${JSON.stringify(expectedTitle)}, received ${JSON.stringify(track.title)}.`);
    }
    const scrobbleResponsePromise = this.trackModal.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/playback/session/scrobble'
    ), { timeout: options.timeout || 30000 });
    const completeResponsePromise = this.trackModal.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/playback/session/complete'
    ), { timeout: options.timeout || 30000 });
    await this.trackModal.playButtonAt(index).click();
    const scrobbleResponse = await scrobbleResponsePromise;
    const scrobble = await scrobbleResponse.json();
    if (
      !scrobbleResponse.ok()
      || scrobble.ok !== true
      || scrobble.scrobbled !== false
      || scrobble.entry?.scrobble_retryable !== true
    ) {
      throw new Error(`Expected queued Last.fm scrobble, received HTTP ${scrobbleResponse.status()}: ${JSON.stringify(scrobble)}`);
    }
    const completeResponse = await completeResponsePromise;
    const completion = await completeResponse.json();
    if (!completeResponse.ok() || completion.ok !== true) {
      throw new Error(`Expected persisted playback completion, received HTTP ${completeResponse.status()}: ${JSON.stringify(completion)}`);
    }
    return { track, scrobble, completion };
  }

  async playTrackAtAndWaitForConsecutiveLastfmJourneys(index, expectedTitles, options = {}) {
    const titles = [...expectedTitles].map((title) => String(title || '').trim()).filter(Boolean);
    // Tracks Last.fm never scrobbles still complete; only these titles scrobble.
    const scrobbleTitles = options.scrobbleTitles ? [...options.scrobbleTitles] : titles;
    if (titles.length < 2) {
      throw new Error('Consecutive Last.fm playback requires at least two expected tracks.');
    }
    for (let offset = 0; offset < titles.length; offset += 1) {
      const track = await this.readTrackAt(index + offset);
      if (track.title !== titles[offset]) {
        throw new Error(
          `Expected consecutive track ${index + offset + 1} to be `
          + `${JSON.stringify(titles[offset])}, received ${JSON.stringify(track.title)}.`,
        );
      }
    }

    const journeyObserver = observeLastfmJourneyRequests(this.trackModal.page);
    try {
      await this.trackModal.playButtonAt(index).click();
      const followingTrackButton = this.trackModal.playButtonAt(index + titles.length);
      await expect(followingTrackButton).toHaveAttribute('aria-label', 'Pause track', {
        timeout: options.timeout || 60000,
      });
      await followingTrackButton.click();
      await expect(followingTrackButton).toHaveAttribute('aria-label', 'Play track');
      await journeyObserver.waitForStableExactJourneys({
        scrobbleTitles,
        completionTitles: titles,
        timeout: options.timeout || 60000,
      });
    } finally {
      await journeyObserver.stop();
    }

    for (const event of journeyObserver.scrobbles) {
      if (
        event.status < 200
        || event.status >= 300
        || event.response?.ok !== true
        || event.response?.scrobbled !== true
      ) {
        throw new Error(`Expected accepted consecutive scrobble: ${JSON.stringify(event)}.`);
      }
    }
    for (const event of journeyObserver.completions) {
      if (event.status < 200 || event.status >= 300 || event.response?.ok !== true) {
        throw new Error(`Expected persisted consecutive completion: ${JSON.stringify(event)}.`);
      }
    }
    return {
      scrobbles: journeyObserver.scrobbles,
      completions: journeyObserver.completions,
    };
  }

  async openCoverLookup(options = {}) {
    await this.prepareCoverLookup(options);
    await this.activateCoverLookup(options);
  }

  async prepareCoverLookup(options = {}) {
    if (options.touch) return;
    await this.trackModal.artbox.hover();
    await expect(this.trackModal.artboxOverlay).toHaveCSS('opacity', '1');
  }

  async activateCoverLookup(options = {}) {
    if (options.touch) await this.trackModal.coverLookupButton.tap();
    else await this.trackModal.coverLookupButton.click();
  }

  async openCoverLookupAndReadRequestOrder() {
    const page = this.trackModal.page;
    const requestOrder = [];
    const onRequest = (request) => {
      if (
        request.method() === 'POST'
        && new URL(request.url()).pathname === '/utilities/cover-lookup/gallery'
      ) {
        requestOrder.push('gallery-request');
      }
    };
    const onResponse = (response) => {
      if (
        response.request().method() === 'GET'
        && new URL(response.url()).pathname === '/utilities/cover-lookup/tasks'
      ) {
        requestOrder.push('tasks-response');
      }
    };
    page.on('request', onRequest);
    page.on('response', onResponse);
    try {
      const galleryRequest = page.waitForRequest((request) => (
        request.method() === 'POST'
        && new URL(request.url()).pathname === '/utilities/cover-lookup/gallery'
      ));
      const tasksResponse = page.waitForResponse((response) => (
        response.request().method() === 'GET'
        && new URL(response.url()).pathname === '/utilities/cover-lookup/tasks'
      ));
      await this.openCoverLookup();
      await Promise.all([galleryRequest, tasksResponse]);
      return requestOrder;
    } finally {
      page.off('request', onRequest);
      page.off('response', onResponse);
    }
  }

  async waitForCoverLookupImprovementIndicator(expected, options = {}) {
    const timeout = options.timeout || 30000;
    if (expected) {
      await expect(this.trackModal.coverLookupButton).toHaveClass(
        /\bhas-unseen-automatic-improvement\b/,
        { timeout },
      );
      await expect(this.trackModal.coverLookupButton).toHaveAttribute(
        'aria-label',
        /new automatic cover candidate/i,
        { timeout },
      );
      return;
    }
    await expect(this.trackModal.coverLookupButton).not.toHaveClass(
      /\bhas-unseen-automatic-improvement\b/,
      { timeout },
    );
    await expect(this.trackModal.coverLookupButton).not.toHaveAttribute(
      'aria-label',
      /new automatic cover candidate/i,
      { timeout },
    );
  }

  async startFastCoverFetch(options = {}) {
    if (options.touch) await this.trackModal.fastCoverFetchButton.tap();
    else {
      await this.trackModal.artbox.hover();
      await expect(this.trackModal.artboxOverlay).toHaveCSS('opacity', '1');
      await this.trackModal.fastCoverFetchButton.click();
    }
  }

  async openCoverLightbox(options = {}) {
    if (options.touch) await this.trackModal.coverLightboxButton.tap();
    else await this.trackModal.coverLightboxButton.click();
    await this.trackModal.waitForVisible(this.trackModal.lightbox, { timeout: options.timeout || 15000 });
    await this.trackModal.waitForPageCondition((selector) => {
      const image = document.querySelector(selector);
      return image instanceof HTMLImageElement
        && !image.hidden
        && image.complete
        && image.naturalWidth > 0;
    }, { timeout: options.timeout || 15000 }, this.trackModal.lightboxImageSelector);
  }

  async expectFullCoverAbovePlayer(options = {}) {
    await expect(this.trackModal.lightbox).toBeVisible({ timeout: options.timeout || 15000 });
    const checkpoint = await this.trackModal.readFullCoverLayerCheckpoint();
    expect(Math.abs(checkpoint.lightbox.left)).toBeLessThanOrEqual(1);
    expect(Math.abs(checkpoint.lightbox.top)).toBeLessThanOrEqual(1);
    expect(Math.abs(checkpoint.lightbox.right - checkpoint.viewport.width)).toBeLessThanOrEqual(1);
    expect(Math.abs(checkpoint.lightbox.bottom - checkpoint.viewport.height)).toBeLessThanOrEqual(1);
    expect(checkpoint.lightbox.width).toBeGreaterThanOrEqual(checkpoint.viewport.width - 1);
    expect(checkpoint.lightbox.height).toBeGreaterThanOrEqual(checkpoint.viewport.height - 1);
    expect(checkpoint.playerCenterCoveredByLightbox).toBe(true);
    return checkpoint;
  }

  async pressSpaceOnFocusedLightboxClose(options = {}) {
    await expect(this.trackModal.lightbox).toBeVisible({ timeout: options.timeout || 15000 });
    await this.trackModal.lightboxCloseButton.focus();
    await expect(this.trackModal.lightboxCloseButton).toBeFocused();
    await this.trackModal.lightboxCloseButton.press('Space');
    await options.afterSpace?.();
    await expect(this.trackModal.lightbox).toBeVisible({ timeout: options.timeout || 15000 });
    await expect(this.trackModal.lightboxCloseButton).toBeFocused();
  }

  async expectCoverLightboxNavigationUnavailable(options = {}) {
    const timeout = options.timeout || 15000;
    await expect(this.trackModal.lightboxPreviousButton).toBeHidden({ timeout });
    await expect(this.trackModal.lightboxPreviousButton).toBeDisabled({ timeout });
    await expect(this.trackModal.lightboxNextButton).toBeHidden({ timeout });
    await expect(this.trackModal.lightboxNextButton).toBeDisabled({ timeout });
  }

  async expectCoverLightboxNavigationAvailable(options = {}) {
    const timeout = options.timeout || 15000;
    await expect(this.trackModal.lightboxPreviousButton).toBeVisible({ timeout });
    await expect(this.trackModal.lightboxPreviousButton).toBeEnabled({ timeout });
    await expect(this.trackModal.lightboxNextButton).toBeVisible({ timeout });
    await expect(this.trackModal.lightboxNextButton).toBeEnabled({ timeout });
  }

  // The full-size viewer's arrows: shown and usable, or hidden and disabled.
  async expectCoverLightboxArrows({ previous, next }, options = {}) {
    const timeout = options.timeout || 15000;
    for (const [button, shown] of [[this.trackModal.lightboxPreviousButton, previous], [this.trackModal.lightboxNextButton, next]]) {
      if (shown) {
        await expect(button).toBeVisible({ timeout });
        await expect(button).toBeEnabled({ timeout });
      } else {
        await expect(button).toBeHidden({ timeout });
        await expect(button).toBeDisabled({ timeout });
      }
    }
  }

  async stepCoverLightbox(direction, options = {}) {
    const button = direction < 0 ? this.trackModal.lightboxPreviousButton : this.trackModal.lightboxNextButton;
    if (options.touch) await button.tap();
    else await button.click();
  }

  async expectCoverLightboxKeyboardFocusPresentation(options = {}) {
    const timeout = options.timeout || 15000;
    const controls = [
      this.trackModal.lightboxCloseButton,
      this.trackModal.lightboxPreviousButton,
      this.trackModal.lightboxNextButton,
    ];
    for (const control of controls) {
      await expect(control).toHaveCSS('outline-style', 'none', { timeout });
    }

    const expectKeyboardRing = async (control) => {
      await expect(control).toBeFocused({ timeout });
      await expect(control).toHaveCSS('outline-style', 'solid', { timeout });
      await expect(control).toHaveCSS('outline-width', '2px', { timeout });
      await expect(control).toHaveCSS('outline-offset', '2px', { timeout });
      await expect(control).not.toHaveCSS('outline-color', 'rgba(0, 0, 0, 0)', { timeout });
    };

    await this.trackModal.lightboxCloseButton.press('Tab');
    await expectKeyboardRing(this.trackModal.lightboxPreviousButton);
    await this.trackModal.lightboxPreviousButton.press('Tab');
    await expectKeyboardRing(this.trackModal.lightboxNextButton);
    await this.trackModal.lightboxNextButton.press('Tab');
    await expectKeyboardRing(this.trackModal.lightboxCloseButton);
  }

  async readCoverLightboxSources() {
    return this.trackModal.readCoverLightboxSources();
  }

  async expectCoverLightboxRetryAvailable(options = {}) {
    const timeout = options.timeout || 15000;
    await expect(this.trackModal.lightboxRetryButton).toBeVisible({ timeout });
    await expect(this.trackModal.lightboxRetryButton).toBeEnabled({ timeout });
  }

  async retryCoverLightbox() {
    await this.trackModal.lightboxRetryButton.click();
  }

  // The viewer loads a source off screen and swaps it in once decoded; read the picture only after the swap.
  async waitForCoverLightboxSource(url, options = {}) {
    await expect(this.trackModal.lightboxImage).toHaveJSProperty('src', url, { timeout: options.timeout || 15000 });
  }

  async expectCoverLightboxRetryHidden(options = {}) {
    await expect(this.trackModal.lightboxRetryButton).toBeHidden({ timeout: options.timeout || 15000 });
  }

  async zoomCoverLightbox(options = {}) {
    const steps = Math.max(1, Number(options.steps || 4));
    await this.trackModal.lightboxImage.hover();
    // parity-check: allow-read-only-measurement-evaluate -- reads the production zoom state only
    const initialZoom = await this.trackModal.lightboxImage.evaluate((image) => (
      Number(image.dataset.lightboxZoom || 1)
    ));
    let expectedZoom = Number.isFinite(initialZoom) ? initialZoom : 1;
    for (let index = 0; index < steps; index += 1) {
      const step = expectedZoom < 2 ? 0.2 : 0.35;
      expectedZoom = Math.round(Math.min(5, expectedZoom + step) * 1000) / 1000;
      await this.trackModal.page.mouse.wheel(0, -120);
    }
    await this.trackModal.waitForPageCondition(({ selector, finalZoom }) => {
      const image = document.querySelector(selector);
      if (!(image instanceof HTMLImageElement) || !image.classList.contains('is-zoomed')) return false;
      if (Number(image.dataset.lightboxZoom) !== finalZoom) return false;
      if (image.style.transform !== image.dataset.lightboxTargetTransform) return false;
      if (image.style.transformOrigin !== image.dataset.lightboxTargetOrigin) return false;
      if (image.getAnimations().some((animation) => (
        animation.playState === 'running' || animation.playState === 'pending'
      ))) return false;
      const computedTransform = getComputedStyle(image).transform;
      const matrix = new DOMMatrixReadOnly(computedTransform === 'none' ? undefined : computedTransform);
      return Math.abs(matrix.a - finalZoom) < 0.000001
        && Math.abs(matrix.d - finalZoom) < 0.000001;
    }, { timeout: options.timeout || 15000 }, {
      selector: this.trackModal.lightboxImageSelector,
      finalZoom: expectedZoom,
    });
  }

  /**
   * One double tap on the settled cover: two touches sent back to back, with no actionability
   * wait between them, so they land inside the app's double-tap interval.
   */
  async doubleTapCoverLightboxAt(options = {}) {
    const box = await this.readCoverLightboxSettledBox();
    const xRatio = Number(options.xRatio ?? 0.5);
    const yRatio = Number(options.yRatio ?? 0.5);
    const point = [
      box.x + Math.max(1, Math.min(box.width - 1, box.width * xRatio)),
      box.y + Math.max(1, Math.min(box.height - 1, box.height * yRatio)),
    ];
    await this.touchCoverLightbox([[point], []]);
    await this.touchCoverLightbox([[point], []]);
  }

  /** The full cover's shown box on screen: its rendered position and scale. */
  async readCoverLightboxShownBox() {
    const box = await this.trackModal.lightboxImage.boundingBox();
    if (!box) throw new Error('Full-size cover art is not visible');
    return box;
  }

  /** The shown box once the cover's zoom transition has settled: two reads a frame apart agree. */
  async readCoverLightboxSettledBox() {
    let previous = null;
    for (let read = 0; read < 50; read += 1) {
      const box = await this.readCoverLightboxShownBox();
      if (previous && ['x', 'y', 'width', 'height'].every(key => Math.abs(box[key] - previous[key]) < 0.25)) return box;
      previous = box;
      await this.trackModal.page.waitForTimeout(50);
    }
    throw new Error(`The full cover never settled: ${JSON.stringify(previous)}`);
  }

  /** Touch points sent as real touches: each frame lists the fingers down, `[]` lifts them all. */
  async touchCoverLightbox(frames, { afterFrame } = {}) {
    const page = this.trackModal.page;
    const session = await page.context().newCDPSession(page);
    try {
      for (const [index, points] of frames.entries()) {
        const type = index === 0 ? 'touchStart' : points.length ? 'touchMove' : 'touchEnd';
        await session.send('Input.dispatchTouchEvent', {
          type, touchPoints: points.map(([x, y], id) => ({ x, y, id })),
        });
        if (type === 'touchMove') await afterFrame?.(points);
      }
    } finally { await session.detach(); }
  }

  /**
   * Two fingers around the shown cover's centre, spread from `from` to `to` pixels apart in 12 moves;
   * `afterMove` gets each move's spread.
   */
  async pinchCoverLightbox({ from, to, afterMove }) {
    const box = await this.readCoverLightboxShownBox();
    const centre = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    const fingers = span => [[centre.x - span / 2, centre.y], [centre.x + span / 2, centre.y]];
    const moves = Array.from({ length: 12 }, (_, step) => fingers(from + ((to - from) * (step + 1)) / 12));
    await this.touchCoverLightbox([fingers(from), ...moves, []], {
      afterFrame: points => afterMove?.(points[1][0] - points[0][0]),
    });
  }

  /** One finger from the shown cover's centre, moved by (dx, dy) in `steps` moves. */
  async dragCoverLightboxByTouch({ dx, dy, steps = 10 }) {
    const box = await this.readCoverLightboxShownBox();
    const start = [box.x + box.width / 2, box.y + box.height / 2];
    const moves = Array.from({ length: steps }, (_, step) => [[
      start[0] + (dx * (step + 1)) / steps, start[1] + (dy * (step + 1)) / steps,
    ]]);
    await this.touchCoverLightbox([[start], ...moves, []]);
  }

  async readCoverLightboxZoomState() {
    // parity-check: allow-read-only-measurement-evaluate -- reads rendered production zoom state only
    return this.trackModal.lightboxImage.evaluate((image) => {
      const [originX, originY] = image.style.transformOrigin.split(' ').map(value => Number.parseFloat(value));
      return {
        originX,
        originY,
        // The view around the cover owns every touch on it, zoomed or not.
        touchAction: getComputedStyle(image.closest('#image-lightbox')).touchAction,
        transform: image.style.transform,
        zoom: Number(image.dataset.lightboxZoom || 1),
      };
    });
  }

  async closeCoverLightbox(options = {}) {
    if (options.touch) await this.trackModal.lightboxCloseButton.tap();
    else await this.trackModal.lightboxCloseButton.click();
    await this.trackModal.waitForHidden(this.trackModal.lightbox, { timeout: options.timeout || 15000 });
  }
}
