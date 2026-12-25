import { expect } from '@playwright/test';
import { createHash } from 'node:crypto';
import { performance } from 'node:perf_hooks';
import { noteImageBodyRead, noteImageResponseSeen } from '../helpers/interactionDisturbance.js';
import { authenticatedPageGet, authenticatedPagePost } from '../helpers/authenticatedPageRequest.js';
import { coverPathForReference, coverReferenceForPath, coverReferenceFromUrl } from '../helpers/coverReferences.js';
import { observeNonLoopbackHttpRequests } from '../helpers/thirdPartyRequestEvidence.js';
import {
  isCoverLookupCancellationSettledBeforeArchiveWork,
  readCoverLookupProviderEvidence,
  resetCoverLookupProviderEvidence,
  setCoverLookupCancelHeld,
  setCoverLookupCandidateImageGate,
  setCoverLookupLaterProviderGate,
  setCoverLookupProviderLatency,
  setCoverLookupProviderMode,
} from '../helpers/coverLookupProviderHelpers.js';

function normalizeResponseUrl(url, baseUrl) {
  const normalized = new URL(url, baseUrl);
  normalized.hash = '';
  return normalized.toString();
}

// A cover Save answers from main's single-cover save (one cover) or the ordered selection (a 2-3 cover stack).
function isOrderedCoverSaveResponse(response) {
  return response.request().method() === 'PUT'
    && /^\/albums\/\d+\/selected-covers$/u.test(new URL(response.url()).pathname);
}

function isCoverSaveResponse(response, singleSavePath) {
  return isOrderedCoverSaveResponse(response) || (
    response.request().method() === 'POST' && new URL(response.url()).pathname === singleSavePath
  );
}

export function isDisplayedImageEvidenceReady(state) {
  const visualStateIsReady = !state?.hasVisualState
    || String(state.visualState || '').trim() === 'ready';
  return Boolean(
    state?.currentSrc
    && state?.complete
    && Number(state?.naturalWidth || 0) > 0
    && Number(state?.width || 0) > 0
    && Number(state?.height || 0) > 0
    && visualStateIsReady
  );
}

// Runs in the browser so image load/decode completion wakes the measurement immediately.
export async function waitForDisplayedImageDecode(element) {
  if (!(element instanceof HTMLImageElement)) {
    throw new Error('Displayed image evidence requires an image element.');
  }
  if (!(element.complete && element.naturalWidth > 0)) {
    await new Promise((resolve, reject) => {
      const cleanup = () => {
        element.removeEventListener('load', onLoad);
        element.removeEventListener('error', onError);
      };
      const onLoad = () => {
        cleanup();
        resolve();
      };
      const onError = () => {
        cleanup();
        reject(new Error('Displayed image failed before decode.'));
      };
      element.addEventListener('load', onLoad, { once: true });
      element.addEventListener('error', onError, { once: true });
      // An image whose source is still being fetched has no src yet, which the browser also reports as complete.
      const pending = element.hasAttribute('data-cover-lookup-deferred-src')
        || (element.hasAttribute('data-gallery-cover-src') && !element.getAttribute('src'));
      if (element.complete && !pending) {
        if (element.naturalWidth > 0) onLoad();
        else onError();
      }
    });
  }
  if (typeof element.decode === 'function') await element.decode();
  const bounds = element.getBoundingClientRect();
  return {
    currentSrc: String(element.currentSrc || '').trim(),
    productionSrc: String(element.getAttribute('data-production-cover-src') || '').trim(),
    hasVisualState: element.hasAttribute('data-cover-visual-state'),
    visualState: String(element.getAttribute('data-cover-visual-state') || '').trim(),
    complete: element.complete,
    naturalWidth: element.naturalWidth,
    naturalHeight: element.naturalHeight,
    width: bounds.width,
    height: bounds.height,
  };
}

// Runs in the browser as a read-only observation of exact browser-owned image bytes.
export async function readDisplayedBlobBytes(element, expected) {
  const sourceUrl = new URL(expected.currentSrc);
  if (sourceUrl.protocol !== 'data:'
      && (sourceUrl.protocol !== 'blob:' || sourceUrl.origin !== location.origin)) {
    throw new Error('Displayed browser-owned evidence requires a data URL or same-origin blob URL.');
  }
  const matches = () => element instanceof HTMLImageElement
    && element.isConnected
    && element.getBoundingClientRect().width > 0
    && element.getBoundingClientRect().height > 0
    && element.currentSrc === expected.currentSrc
    && String(element.getAttribute('data-production-cover-src') || '').trim() === expected.productionSrc
    && element.hasAttribute('data-cover-visual-state') === expected.hasVisualState
    && (!expected.hasVisualState || element.getAttribute('data-cover-visual-state') === 'ready')
    && element.complete && element.naturalWidth > 0;
  if (!matches()) throw new Error('Displayed browser-owned source changed before observation.');
  // Browser-owned URLs never request the production /cover route.
  const response = await fetch(expected.currentSrc, { mode: 'same-origin' });
  if (!response.ok) throw new Error('Displayed blob bytes could not be read.');
  const bytes = new Uint8Array(await response.arrayBuffer());
  if (!matches()) throw new Error('Displayed browser-owned source changed during observation.');
  if (!bytes.length) throw new Error('Displayed blob evidence is empty.');
  return Array.from(bytes);
}

export class CoverLookupActions {
  // [coverReferences] is the server's reference <-> fixture file mapping, read from the isolated
  // E2E database unless a unit test supplies its own.
  // [imageEvidence] says when the body of an image response is read for displayed-cover evidence: 'eager', as each
  // response arrives, or 'on-demand', when an assertion first asks about that address. A performance case uses
  // on-demand: an eager read is one protocol call a cover, inside whatever the case is timing at that moment.
  constructor(coverLookup, { coverReferences = { coverPathForReference, coverReferenceForPath }, imageEvidence = 'eager' } = {}) {
    if (!['eager', 'on-demand'].includes(imageEvidence)) {
      throw new Error(`imageEvidence must be "eager" or "on-demand", not ${JSON.stringify(imageEvidence)}.`);
    }
    this.coverLookup = coverLookup;
    this.coverReferences = coverReferences;
    this.laterProviderFixtureHeld = false;
    this.candidateImageFixtureHeld = false;
    this.providerFixtureMode = 'no-results';
    this.providerFixtureLatencySeconds = 0;
    this.imageResponseEvidence = new Map();
    // The latest response of each image address whose body has not been asked for (on-demand only).
    this.imageResponsesUnread = new Map();
    // When each cover body was read over the browser's protocol, on the test's clock: a spec that times an
    // interaction can say whether one of these reads ran inside it (helpers/interactionDisturbance.js).
    this.imageBodyReads = [];
    this.coverLookup.page.on('response', (response) => {
      const responseUrl = normalizeResponseUrl(response.url(), this.coverLookup.page.url());
      const resourceType = response.request().resourceType();
      const responseLocation = new URL(responseUrl);
      const pageLocation = new URL(this.coverLookup.page.url());
      const isSameOriginCoverFetch = resourceType === 'fetch'
        && responseLocation.origin === pageLocation.origin
        && responseLocation.pathname.startsWith('/cover/');
      if (resourceType !== 'image' && !isSameOriginCoverFetch) return;
      noteImageResponseSeen();
      if (imageEvidence === 'on-demand') {
        this.imageResponsesUnread.set(responseUrl, response);
        this.imageResponseEvidence.delete(responseUrl);
        return;
      }
      this.imageResponseEvidence.set(responseUrl, this.readImageResponseEvidence(response, responseUrl));
    });
  }

  // Never rejects: { value: { src, sha256 }, error: null } or { value: null, error }.
  readImageResponseEvidence(response, responseUrl) {
    return (async () => {
      const failure = await response.finished();
      if (failure) throw failure;
      if (!response.ok()) {
        throw new Error(`Displayed cover image request failed with ${response.status()}: ${response.url()}`);
      }
      const startedAtMs = performance.now();
      const body = await response.body();
      const endedAtMs = performance.now();
      this.imageBodyReads.push({ startedAtMs, endedAtMs });
      noteImageBodyRead({ startedAtMs, endedAtMs });
      return {
        src: responseUrl,
        sha256: createHash('sha256').update(body).digest('hex').toUpperCase(),
      };
    })().then(
      (value) => ({ value, error: null }),
      (error) => ({ value: null, error }),
    );
  }

  // The evidence of the latest response served for an image address, or null when none was seen. On-demand, the
  // body is read here, once; a body the browser no longer holds is the error the asking assertion throws.
  imageEvidenceFor(src) {
    const unread = this.imageResponsesUnread.get(src);
    if (unread) {
      this.imageResponsesUnread.delete(src);
      this.imageResponseEvidence.set(src, this.readImageResponseEvidence(unread, src));
    }
    return this.imageResponseEvidence.get(src) || null;
  }

  async waitForModalReady(options = {}) {
    await this.coverLookup.waitForVisible(this.coverLookup.modal, { timeout: options.timeout || 30000 });
    await this.coverLookup.waitForPageCondition((selectors) => {
      const modal = document.querySelector(selectors.modalSelector);
      const subtitle = document.querySelector(selectors.modalSubtitleSelector);
      const findBetterButton = document.querySelector(selectors.findBetterButtonSelector);
      return modal instanceof HTMLElement
        && !modal.hidden
        && subtitle instanceof HTMLElement
        && (subtitle.textContent || '').trim().length > 0
        && findBetterButton instanceof HTMLButtonElement;
    }, {
      timeout: options.timeout || 30000,
    }, {
      modalSelector: this.coverLookup.modalSelector,
      modalSubtitleSelector: this.coverLookup.modalSubtitleSelector,
      findBetterButtonSelector: this.coverLookup.findBetterButtonSelector,
    });
  }

  async waitForModalResultsReady(options = {}) {
    await this.coverLookup.waitForPageCondition((selectors) => {
      const modal = document.querySelector(selectors.modalSelector);
      const subtitle = document.querySelector(selectors.modalSubtitleSelector);
      const manualInput = document.querySelector(selectors.manualInputSelector);
      const manualExtractButton = document.querySelector(selectors.manualExtractButtonSelector);
      const initialGalleryLoading = document.querySelector(selectors.initialGalleryLoadingSelector);
      return modal instanceof HTMLElement
        && !modal.hidden
        && subtitle instanceof HTMLElement
        && (subtitle.textContent || '').trim().length > 0
        && manualInput instanceof HTMLTextAreaElement
        && manualExtractButton instanceof HTMLButtonElement
        && !initialGalleryLoading;
    }, {
      timeout: options.timeout || 30000,
    }, {
      modalSelector: this.coverLookup.modalSelector,
      modalSubtitleSelector: this.coverLookup.modalSubtitleSelector,
      manualInputSelector: this.coverLookup.manualUrlInputSelector,
      manualExtractButtonSelector: this.coverLookup.manualExtractButtonSelector,
      initialGalleryLoadingSelector: this.coverLookup.initialGalleryLoadingSelector,
    });
  }

  async readModalSubtitle() {
    return (await this.coverLookup.modalSubtitle.textContent() || '').trim();
  }

  async expectNoPostgresConflictError() {
    await expect(this.coverLookup.modalStatus).not.toContainText(
      /42P10|there is no unique or exclusion constraint matching the ON CONFLICT specification/,
    );
  }

  async startSearch(options = {}) {
    const timeout = options.timeout || 30000;
    const responsePromise = this.coverLookup.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/start'
    ), { timeout });
    const [response] = await Promise.all([
      responsePromise,
      this.coverLookup.findBetterButton.click(),
    ]);
    const payload = await response.json().catch(() => ({}));
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(
        `Cover lookup start failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    return payload;
  }

  async startSearchAndReadToastPlacement(options = {}) {
    const timeout = options.timeout || 30000;
    const observation = await this.coverLookup.observeStartedToastEntrance({ timeout });
    let entrance;
    try {
      await this.startSearch({ timeout });
      // parity-check: allow-read-only-measurement-evaluate -- retrieve the prearmed frame measurement result
      entrance = await observation.evaluate((measurement) => measurement.result);
      if (entrance.error) throw new Error(entrance.error);
      expect(entrance.baselineUnsettled).toBe(true);
      expect(entrance.busyButtonSeen).toBe(true);
      expect(entrance.startedStatusSeen).toBe(true);
      expect(entrance.sampledFrames).toBeGreaterThanOrEqual(3);
    } finally {
      try {
        // parity-check: allow-read-only-measurement-evaluate -- cancel only this measurement's frame and timer, including native action failure
        await observation.evaluate((measurement) => measurement.cancel());
      } finally {
        await observation.dispose();
      }
    }
    const finalVisualState = await this.coverLookup
      .waitForCoverLookupStartedToastFinalState({ timeout });
    await expect(this.coverLookup.coverLookupStartedToast).toBeVisible({ timeout });
    await expect(this.coverLookup.coverLookupStartedToastMessage).toHaveText('Cover search started.');
    await expect(this.coverLookup.searchProgress).toBeVisible({ timeout });
    const toastOcclusionTargets = this.coverLookup.toastOcclusionTargets();
    const targetEntries = Object.entries(toastOcclusionTargets);
    const [toastBox, ...targetBoxes] = await Promise.all([
      this.coverLookup.coverLookupStartedToast.boundingBox(),
      ...targetEntries.map(([, locator]) => locator.boundingBox()),
    ]);
    const viewport = this.coverLookup.page.viewportSize();
    if (!toastBox || targetBoxes.some((box) => !box) || !viewport) {
      throw new Error('Expected visible toast, modal, control, and viewport geometry.');
    }
    // parity-check: allow-read-only-measurement-evaluate -- toast center hit-testing and stacking evidence only
    const stackingEvidence = await this.coverLookup.coverLookupStartedToast.evaluate((toast) => {
      const toastLayer = toast.closest('.toast-layer');
      if (!(toastLayer instanceof HTMLElement)) {
        throw new Error('Expected the cover lookup toast inside the global toast layer.');
      }
      const toastBox = toast.getBoundingClientRect();
      const centerX = toastBox.left + (toastBox.width / 2);
      const centerY = toastBox.top + (toastBox.height / 2);
      const underlyingCenterElement = document.elementFromPoint(centerX, centerY);
      const readHighestStackingZIndex = (element) => {
        let current = element;
        let highestZIndex = 0;
        while (current instanceof HTMLElement) {
          const computedZIndex = Number.parseInt(getComputedStyle(current).zIndex, 10);
          if (Number.isFinite(computedZIndex)) {
            highestZIndex = Math.max(highestZIndex, computedZIndex);
          }
          current = current.parentElement;
        }
        return highestZIndex;
      };
      const toastLayerStyle = getComputedStyle(toastLayer);
      if (toastLayerStyle.position !== 'fixed') {
        throw new Error('Expected the toast layer out of document flow with fixed positioning.');
      }
      const toastLayerZIndex = Number.parseInt(toastLayerStyle.zIndex, 10) || 0;
      const underlyingStackingZIndex = readHighestStackingZIndex(
        underlyingCenterElement,
      );
      const underlyingOverlay = underlyingCenterElement instanceof Element
        ? underlyingCenterElement.closest('#cover-lookup-modal')
        : null;
      return {
        pointerEvents: toastLayerStyle.pointerEvents,
        toastLayerZIndex,
        underlyingCenterElement: underlyingCenterElement instanceof Element
          ? underlyingCenterElement.tagName
          : '',
        underlyingOverlayId: underlyingOverlay instanceof HTMLElement
          ? underlyingOverlay.id
          : '',
        underlyingStackingZIndex,
        topmostAtCenter: toastLayerZIndex > underlyingStackingZIndex,
      };
    });
    const rectanglesIntersect = (left, right) => (
      left.x < right.x + right.width
      && left.x + left.width > right.x
      && left.y < right.y + right.height
      && left.y + left.height > right.y
    );
    const overlaps = Object.fromEntries(targetEntries.map(
      ([name], index) => [name, rectanglesIntersect(toastBox, targetBoxes[index])],
    ));
    return {
      finalVisualState,
      horizontalCenterDelta: Math.abs(
        (toastBox.x + (toastBox.width / 2)) - (viewport.width / 2),
      ),
      modalGeometryDelta: entrance.delta,
      overlaps,
      ...stackingEvidence,
    };
  }

  async holdLaterProviderFixture() {
    this.laterProviderFixtureHeld = true;
    return setCoverLookupLaterProviderGate(
      this.coverLookup.testInfo,
      'hold-later-provider',
    );
  }

  async holdCandidateImageFixture() {
    this.candidateImageFixtureHeld = true;
    return setCoverLookupCandidateImageGate(
      this.coverLookup.testInfo,
      'hold-candidate-images',
    );
  }

  async releaseCandidateImageFixture() {
    if (!this.candidateImageFixtureHeld) return null;
    const evidence = await setCoverLookupCandidateImageGate(
      this.coverLookup.testInfo,
      'release-candidate-images',
    );
    this.candidateImageFixtureHeld = false;
    return evidence;
  }

  async waitForCandidateImageFixtureBlocked(options = {}) {
    let evidence = null;
    await expect.poll(async () => {
      evidence = await readCoverLookupProviderEvidence(this.coverLookup.testInfo);
      return Number(evidence?.candidate_image_requests || 0);
    }, {
      message: 'Expected a candidate image request to be waiting at the provider fixture gate.',
      timeout: options.timeout || 30000,
      intervals: [250, 500, 750, 1000],
    }).toBeGreaterThan(0);
    expect(evidence?.candidate_image_released).toBe(false);
    return evidence;
  }

  async releaseLaterProviderFixture() {
    let evidence = null;
    if (this.candidateImageFixtureHeld) {
      evidence = await this.releaseCandidateImageFixture();
    }
    if (this.laterProviderFixtureHeld) {
      evidence = await setCoverLookupLaterProviderGate(
        this.coverLookup.testInfo,
        'release-later-provider',
      );
      this.laterProviderFixtureHeld = false;
    }
    return evidence;
  }

  async resetProviderFixture() {
    const resetErrors = [];
    let evidence = null;
    try {
      evidence = await setCoverLookupProviderMode(this.coverLookup.testInfo, 'no-results');
      this.providerFixtureMode = 'no-results';
    } catch (error) {
      resetErrors.push({ stage: 'mode', error });
    }
    try {
      evidence = await setCoverLookupProviderLatency(this.coverLookup.testInfo, 0);
      this.providerFixtureLatencySeconds = 0;
    } catch (error) {
      resetErrors.push({ stage: 'latency', error });
    }
    if (resetErrors.length) {
      const stagedErrors = resetErrors.map(({ stage, error }) => {
        const detail = error?.stack || error?.message || String(error);
        const stagedError = new Error(`Cover lookup provider reset failed during ${stage}: ${detail}`);
        stagedError.cause = error;
        return stagedError;
      });
      if (stagedErrors.length === 1) throw stagedErrors[0];
      throw new AggregateError(stagedErrors, 'Cover lookup provider reset failed.');
    }
    return evidence;
  }

  async setProviderFixtureMode(mode) {
    const normalizedMode = String(mode || '').trim();
    const evidence = await setCoverLookupProviderMode(this.coverLookup.testInfo, normalizedMode);
    this.providerFixtureMode = normalizedMode;
    return evidence;
  }

  async waitForLaterProviderFixtureBlocked(options = {}) {
    let evidence = null;
    const requireNoCoverArtArchiveRequests = options.requireNoCoverArtArchiveRequests !== false;
    await expect.poll(async () => {
      evidence = await readCoverLookupProviderEvidence(this.coverLookup.testInfo);
      return Number(evidence?.later_provider_started || 0) >= 1
        && Number(evidence?.later_provider_completed || 0) === 0
        && (
          !requireNoCoverArtArchiveRequests
          || Number(evidence?.cover_art_archive_requests || 0) === 0
        )
        && evidence?.later_provider_released === false;
    }, {
      message: 'Expected the deterministic later cover provider to be waiting at its fixture gate.',
      timeout: options.timeout || 30000,
      intervals: [250, 500, 750, 1000],
    }).toBe(true);
    return evidence;
  }

  async waitForLaterProviderCancellationEvidence(options = {}) {
    let stableSamples = 0;
    let evidence = null;
    await expect.poll(async () => {
      evidence = await readCoverLookupProviderEvidence(this.coverLookup.testInfo);
      const canceledBeforeRemainingWork = isCoverLookupCancellationSettledBeforeArchiveWork(evidence);
      stableSamples = canceledBeforeRemainingWork ? stableSamples + 1 : 0;
      return stableSamples;
    }, {
      message: 'Expected save cancellation to prevent later fake-provider work after gate release.',
      timeout: options.timeout || 30000,
      intervals: [500, 1000],
    }).toBeGreaterThanOrEqual(2);
    return evidence;
  }

  async waitForPartialRemoteCandidates(options = {}) {
    await expect(this.coverLookup.firstRemoteCoverCard).toBeVisible({
      timeout: options.timeout || 30000,
    });
    return this.readRemoteCandidateIds();
  }

  async readRemoteCandidateIds() {
    const count = await this.coverLookup.remoteCoverCards.count();
    const ids = [];
    for (let index = 0; index < count; index += 1) {
      ids.push(String(
        await this.coverLookup.remoteCoverCards.nth(index).getAttribute('data-select-remote-cover') || '',
      ));
    }
    return ids;
  }

  async readRemoteCandidateSummaries() {
    // parity-check: allow-read-only-measurement-evaluate -- atomically read rendered cover candidate evidence
    return this.coverLookup.remoteCoverCards.evaluateAll((cards, selectors) => cards.map((card) => ({
      id: String(card.getAttribute('data-select-remote-cover') || '').trim(),
      imageSrc: String(card.querySelector(selectors.image)?.getAttribute('src') || '').trim(),
      name: String(card.querySelector(selectors.name)?.textContent || '').trim(),
      resolution: String(card.querySelector(selectors.resolution)?.textContent || '').trim(),
      source: String(card.querySelector(selectors.source)?.textContent || '').trim(),
      selected: card.classList.contains('is-active'),
      suggested: card.classList.contains('is-suggested'),
    })), {
      image: this.coverLookup.remoteCoverImageWithinCardSelector,
      name: this.coverLookup.remoteCoverNameWithinCardSelector,
      resolution: this.coverLookup.remoteCoverResolutionWithinCardSelector,
      source: this.coverLookup.remoteCoverSourceWithinCardSelector,
    });
  }

  async setProviderFixtureLatency(delaySeconds) {
    const normalizedDelay = Number(delaySeconds);
    const evidence = await setCoverLookupProviderLatency(
      this.coverLookup.testInfo,
      normalizedDelay,
    );
    this.providerFixtureLatencySeconds = normalizedDelay;
    return evidence;
  }

  async readProviderGroupSummary(providerGroup) {
    return {
      cards: await this.coverLookup.providerRemoteCoverCards(providerGroup).count(),
      otherArtCards: await this.coverLookup.providerOtherArtCards(providerGroup).count(),
    };
  }

  async resetProviderFixtureEvidence() {
    return resetCoverLookupProviderEvidence(this.coverLookup.testInfo);
  }

  async waitForAutomaticProviderSearch(target, options = {}) {
    const expectedAlbum = String(target?.album || '').trim().toLowerCase();
    let evidence = null;
    await expect.poll(async () => {
      evidence = await readCoverLookupProviderEvidence(this.coverLookup.testInfo);
      return (evidence.apple_search_terms || []).some(
        (term) => String(term || '').toLowerCase().includes(expectedAlbum),
      );
    }, {
      message: `Expected automatic cover lookup to search Apple for ${target?.album || 'the album'}.`,
      timeout: options.timeout || 120000,
      intervals: [500, 1000, 2000],
    }).toBe(true);
    return evidence;
  }

  async waitForRemoteCandidateCountAtLeast(minimumCount, options = {}) {
    await expect(
      this.coverLookup.remoteCoverCards.nth(Number(minimumCount) - 1),
      `Expected at least ${minimumCount} remote cover candidates.`,
    ).toBeVisible({ timeout: options.timeout || 30000 });
  }

  async waitForRemoteCandidateId(candidateId, options = {}) {
    const expectedId = String(candidateId || '').trim();
    await expect.poll(
      () => this.readRemoteCandidateIds(),
      {
        message: `Expected remote cover candidate ${expectedId}.`,
        timeout: options.timeout || 30000,
      },
    ).toContain(expectedId);
  }

  async readSelectedRemoteCandidateId() {
    const summaries = await this.readRemoteCandidateSummaries();
    return String(summaries.find((candidate) => candidate.selected)?.id || '');
  }

  async waitForSelectedRemoteCandidateId(candidateId, options = {}) {
    const expectedId = String(candidateId || '').trim();
    await expect.poll(
      () => this.readSelectedRemoteCandidateId(),
      {
        message: `Expected selected remote cover candidate ${expectedId}.`,
        timeout: options.timeout || 30000,
      },
    ).toBe(expectedId);
  }

  async selectRemoteCandidateById(candidateId, options = {}) {
    const card = this.coverLookup.remoteCoverCardById(candidateId);
    await expect(card).toBeVisible({ timeout: options.timeout || 30000 });
    await this.coverLookup.localCoverActionWithin(card).click();
    await expect(card).toHaveClass(/\bis-active\b/, {
      timeout: options.timeout || 30000,
    });
  }

  async selectRemoteCandidateByIdAndSave(candidateId, options = {}) {
    const timeout = options.timeout || 30000;
    await this.selectRemoteCandidateById(candidateId, { timeout });
    return this.saveSelectedRemoteCandidate({ timeout });
  }

  async saveSelectedRemoteCandidate(options = {}) {
    const timeout = options.timeout || 30000;
    // One online cover saves through main's single-cover save; a stack through the ordered selection.
    const responsePromise = this.coverLookup.page.waitForResponse(
      (response) => isCoverSaveResponse(response, '/utilities/cover-lookup/save-remote'), { timeout },
    );
    await expect(this.coverLookup.saveRemoteButton).toBeEnabled({ timeout });
    const mobileCoverLookup = await this.coverLookup.mobilePage.isVisible()
      || await this.coverLookup.mobileSheet.isVisible();
    await this.coverLookup.saveRemoteButton.click();
    if (mobileCoverLookup) {
      await expect(this.coverLookup.modal).toBeHidden();
    }
    const response = await responsePromise;
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(
        `Remote cover selection failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    await this.coverLookup.waitForHidden(this.coverLookup.modal, { timeout });
    const requestPayload = response.request().postDataJSON();
    if (!isOrderedCoverSaveResponse(response)) {
      // Main's single-cover save names the candidate and the lookup it came from directly.
      return {
        ...payload,
        payload,
        requestPayload,
        savedCover: null,
        candidateId: String(requestPayload.candidate_id || ''),
        lookupTaskId: String(requestPayload.task_id || ''),
        snapshotGeneration: String(requestPayload.snapshot_generation || ''),
        // Main's save-remote accepts at once and answers with the cover it will write (FTC-COVERS-019/031 on
        // main read these same fields); a linked-only online cover writes no file.
        remoteSource: String(payload.optimistic_remote_source || ''),
        lookupTask: payload.lookup_task || null,
        savedCoverPath: payload.optimistic_cover_ref
          ? await this.coverReferences.coverPathForReference(String(payload.optimistic_cover_ref))
          : '',
      };
    }
    const savedCover = (payload.selected_covers || []).find((cover) => cover?.kind === 'remote') || null;
    const reference = (requestPayload.references || []).find((item) => item?.kind === 'remote') || {};
    return {
      ...payload,
      payload,
      requestPayload,
      savedCover,
      candidateId: String(reference.candidate_id || ''),
      lookupTaskId: String(requestPayload.lookup_task_id || ''),
      snapshotGeneration: String(reference.candidate_generation || ''),
      remoteSource: String(savedCover?.source || ''),
      lookupTask: payload.lookup_task || null,
      // A downloaded online cover is an album file; a linked (Spotify) one has none.
      savedCoverPath: await this.readSavedPrimaryCoverPath(response),
    };
  }

  // The file an album's saved cover selection now starts with, read back from the server.
  async readSavedPrimaryCoverPath(saveResponse) {
    const albumPath = new URL(saveResponse.url()).pathname;
    const response = await authenticatedPageGet(this.coverLookup.page, albumPath);
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(`Saved cover selection could not be read: HTTP ${response.status()}.`);
    }
    const primary = (payload.selected_covers || [])[0];
    return primary?.kind === 'local'
      ? this.coverReferences.coverPathForReference(String(primary.candidate_cover_ref || ''))
      : '';
  }

  async saveSelectedRemoteCandidateExpectingRefusal(options = {}) {
    const timeout = options.timeout || 30000;
    const responsePromise = this.coverLookup.page.waitForResponse(
      (response) => isCoverSaveResponse(response, '/utilities/cover-lookup/save-remote'), { timeout },
    );
    await expect(this.coverLookup.saveRemoteButton).toBeEnabled({ timeout });
    await this.coverLookup.saveRemoteButton.click();
    const response = await responsePromise;
    const payload = await response.json();
    if (response.ok() || payload?.ok !== false) {
      throw new Error(`Expected the cover save to be refused, received HTTP ${response.status()}.`);
    }
    // A refused Save keeps Cover Look Up open on the same choice.
    await expect(this.coverLookup.modal).toBeVisible({ timeout });
    return { status: response.status(), payload };
  }

  // Every painted LOCAL frame shows exactly these names in this order, the saved one alone selected, no loading
  // placeholder, and none of them (nor a temporary picture) under Other art. Frames come from
  // CoverLookup.startLocalCoverOrderObservation, which also records empty and loading frames.
  expectLocalFramesShowOnly(samples, names, label, activeName = names.at(-1)) {
    expect(samples.length, `${label}: painted frames`).toBeGreaterThan(0);
    for (const sample of samples) {
      const detail = `${label}: ${JSON.stringify(sample)}`;
      expect(sample.names, `${detail}: the final names in the final order`).toEqual(names);
      expect(sample.activeIndexes, `${detail}: only the saved cover is selected`).toEqual([names.indexOf(activeName)]);
      expect(sample.localPlaceholders, `${detail}: no LOCAL loading placeholder`).toBe(0);
      expect(sample.otherArtNames.filter(name => /^(?:unknown|image\.)/i.test(name) || names.includes(name)),
        `${detail}: no LOCAL cover or temporary picture under Other art`).toEqual([]);
    }
  }

  // Owner (B10/UI-2): one reopen shows the saved cover; a second open is never needed. Every painted frame of
  // that one opening is recorded: no frame selects any other cover, and once LOCAL has loaded (UI-3: until then
  // nothing reads Selected) every frame selects the saved one.
  static localLoaded(sample) {
    return !sample.loadingLines && !sample.localPlaceholders;
  }

  async observeOneOpening(openGallery, options = {}) {
    const observation = await this.coverLookup.startOpeningObservation();
    let samples;
    try {
      await openGallery();
      await this.waitForModalResultsReady({ timeout: options.timeout || 30000 });
    } finally {
      samples = await this.coverLookup.finishOpeningObservation(observation);
    }
    return samples.filter(sample => sample.local + sample.remote > 0);
  }

  async reopenOnceAndReadSavedRemoteCover(openGallery, expectedSource, expectedCandidateId, options = {}) {
    const painted = await this.observeOneOpening(openGallery, options);
    const savedCard = this.coverLookup.savedRemoteCoverCard;
    await expect(savedCard, `Expected ${expectedSource} to reopen as the selected linked remote cover.`)
      .toHaveClass(/\bis-active\b/);
    const source = String(await this.coverLookup.remoteCoverSourceWithin(savedCard).textContent() || '').trim();
    expect(source.toLocaleLowerCase()).toBe(String(expectedSource).toLocaleLowerCase());
    const remoteCandidates = await this.readRemoteCandidateSummaries();
    expect(remoteCandidates.find(candidate => candidate.id === String(expectedCandidateId || ''))?.selected)
      .toBe(false);
    expect(painted.length).toBeGreaterThan(0);
    expect(painted.filter(sample => sample.activeLocal || sample.activeRemote
      || (CoverLookupActions.localLoaded(sample) && !sample.savedRemoteActive)),
    'every painted frame of the one reopen selects the saved remote cover once LOCAL has loaded, and nothing else')
      .toEqual([]);
    return { source, remoteCandidates };
  }

  async reopenOnceAndReadCanonicalLocalCover(openGallery, options = {}) {
    const painted = await this.observeOneOpening(openGallery, options);
    await expect(this.coverLookup.activeLocalCoverCard,
      'Expected downloaded cover art to reopen as canonical local cover.jpg.').toHaveCount(1);
    const activeLocalCover = await this.readLocalCoverCardEvidence(
      this.coverLookup.activeLocalCoverCard,
      'active local cover',
    );
    expect(activeLocalCover.sourcePath).toMatch(/[\\/]cover\.jpg$/i);
    const remoteCandidates = await this.readRemoteCandidateSummaries();
    expect(remoteCandidates.filter(candidate => candidate.selected)).toEqual([]);
    const reference = await this.coverReferences.coverReferenceForPath(activeLocalCover.sourcePath);
    expect(painted.length).toBeGreaterThan(0);
    expect(painted.filter(sample => sample.activeRemote || sample.savedRemoteActive
      || (sample.activeLocal && sample.activeLocal !== reference)
      || (CoverLookupActions.localLoaded(sample) && sample.activeLocal !== reference)),
    'every painted frame of the one reopen selects the canonical local cover once LOCAL has loaded, and nothing else')
      .toEqual([]);
    return { activeLocalCover, remoteCandidates };
  }

  async waitForModalSearchCompleted(options = {}) {
    await expect(this.coverLookup.modalStatus).toHaveText('Possible matches are ready.', {
      timeout: options.timeout || 120000,
    });
  }

  async readProviderFixtureEvidence() {
    return readCoverLookupProviderEvidence(this.coverLookup.testInfo);
  }

  async waitForDiscogsFixtureStarted(options = {}) {
    await expect.poll(
      async () => Number(
        (await this.readProviderFixtureEvidence()).discogs_search_requests || 0,
      ),
      {
        message: 'Expected Discogs to start while the other manual-search providers were active.',
        timeout: options.timeout || 30000,
      },
    ).toBeGreaterThan(0);
  }

  async waitForRemoteCandidateDecoded(candidateId, options = {}) {
    const expectedCandidateId = String(candidateId || '').trim();
    if (!expectedCandidateId) {
      throw new Error('A stable remote cover candidate identity is required.');
    }
    const card = this.coverLookup.remoteCoverCardById(expectedCandidateId);
    const image = this.coverLookup.remoteCoverImageWithin(card);
    await expect(
      image,
      `Expected remote cover candidate ${expectedCandidateId} image to be visible.`,
    ).toBeVisible({ timeout: options.timeout || 30000 });
    // parity-check: allow-read-only-measurement-evaluate -- wait for the rendered candidate image to decode
    return image.evaluate(waitForDisplayedImageDecode);
  }

  async readRemoteCardOriginalEvidence(card, label) {
    // The card shows a 480 px preview; its full-size button opens the original in the lightbox.
    await this.coverLookup.openLightboxButtonWithin(card).click();
    // The viewer may show the card's decoded 480 px preview first, scaled up, until the original decodes
    // (95f4fd659, 63552894e); the evidence is read once the full-size source is on screen.
    await expect(
      this.coverLookup.lightboxImage,
      `Expected the viewer to replace the ${label} preview with its full-size source.`,
    ).not.toHaveAttribute('src', /[?&]size=/u, { timeout: 30000 });
    return this.readDisplayedImageEvidence(this.coverLookup.lightboxImage, `full-size ${label}`);
  }

  async readRemoteCandidateEvidence(candidateId, options = {}) {
    const expectedCandidateId = String(candidateId || '').trim();
    if (!expectedCandidateId) {
      throw new Error('A stable remote cover candidate identity is required.');
    }
    const count = await this.coverLookup.remoteCoverCards.count();
    for (let index = 0; index < count; index += 1) {
      const card = this.coverLookup.remoteCoverCards.nth(index);
      const actualCandidateId = String(
        await card.getAttribute('data-select-remote-cover') || '',
      ).trim();
      if (actualCandidateId !== expectedCandidateId) continue;
      return this.readDisplayedImageEvidence(
        this.coverLookup.remoteCoverImageWithin(card),
        `remote cover candidate ${expectedCandidateId}`,
        options,
      );
    }
    throw new Error(`Remote cover candidate ${expectedCandidateId} is not displayed.`);
  }

  async enterManualUrls(urls) {
    const value = Array.from(urls || [], (url) => String(url)).join('\n');
    await this.waitForModalResultsReady();
    await this.coverLookup.manualUrlInput.fill(value);
    await expect(this.coverLookup.manualUrlInput).toHaveValue(value);
  }

  async chooseComposerImages(files) {
    const chooserPromise = this.coverLookup.page.waitForEvent('filechooser');
    await this.coverLookup.addImageButton.click();
    await (await chooserPromise).setFiles(files);
  }

  async dropComposerImage(filePath) {
    await this.coverLookup.manualDropZone.hover();
    const bounds = await this.coverLookup.manualDropZone.boundingBox();
    expect(bounds).not.toBeNull();
    // Chromium's native input path supplies an OS-style file drag, without
    // dispatching DOM events or changing application state from JavaScript.
    const session = await this.coverLookup.page.context().newCDPSession(this.coverLookup.page);
    try {
      const input = {
        x: bounds.x + bounds.width / 2,
        y: bounds.y + bounds.height / 2,
        data: { items: [], files: [filePath], dragOperationsMask: 1 },
      };
      await session.send('Input.dispatchDragEvent', { type: 'dragEnter', ...input });
      await session.send('Input.dispatchDragEvent', { type: 'dragOver', ...input });
      await session.send('Input.dispatchDragEvent', { type: 'drop', ...input });
    } finally {
      await session.detach();
    }
  }

  async pasteComposerImageFromProvider(assetId) {
    const page = this.coverLookup.page;
    expect(this.coverLookup.testInfo?.project?.use?.headless,
      'Image clipboard coverage requires headless Chrome to leave the OS clipboard untouched').toBe(true);
    const providerBaseURL = this.coverLookup.testInfo?.config?.metadata?.providerBaseURL;
    expect(providerBaseURL, 'Clipboard source must be the isolated external provider').toBeTruthy();
    const sourceUrl = new URL(`/manual/${encodeURIComponent(assetId)}`, providerBaseURL);
    expect(['127.0.0.1', 'localhost']).toContain(sourceUrl.hostname);
    // The test-owned headless context needs only this loopback provider's write
    // permission. The provider still copies via its button; context teardown
    // removes the permission without touching the user's system clipboard.
    await page.context().grantPermissions(['clipboard-write'], { origin: sourceUrl.origin });
    const source = await page.context().newPage();
    const sourceRequests = observeNonLoopbackHttpRequests(source);
    try {
      const response = await source.goto(sourceUrl.href);
      expect(response, 'External clipboard source must return a document response').not.toBeNull();
      expect(response.status(), 'External clipboard source must exist in the loaded fixture').toBe(200);
      expect(response.headers()['content-type']).toContain('text/html');
      await source.getByRole('button', { name: 'Copy image', exact: true }).click();
      await expect(source.getByRole('status')).toHaveText('Image copied');
      expect(sourceRequests.snapshot()).toEqual([]);
    } finally {
      sourceRequests.stop();
      await source.close();
      await page.bringToFront();
    }
    // The external page owns copying; the app receives the actual browser paste.
    // In pinned headless Chrome this clipboard is browser-owned, not the OS clipboard.
    await this.coverLookup.manualUrlInput.press('ControlOrMeta+V');
  }

  async pasteManualUrl(url) {
    // Seed the platform clipboard through a real editable control and copy
    // shortcut, then exercise the production paste handler and input event.
    await this.coverLookup.manualUrlInput.fill(url);
    await this.coverLookup.manualUrlInput.press('ControlOrMeta+A');
    await this.coverLookup.manualUrlInput.press('ControlOrMeta+C');
    await this.coverLookup.manualUrlInput.press('Backspace');
    await expect(this.coverLookup.manualUrlInput).toHaveValue('');
    await this.coverLookup.manualUrlInput.press('ControlOrMeta+V');
    await expect(this.coverLookup.manualUrlInput).toHaveValue(url);
  }

  async removePendingComposerImage(name) {
    const attachment = this.coverLookup.pendingAttachmentByName(name);
    await attachment.getByRole('button', { name: `Remove ${name}`, exact: true }).click();
    await expect(attachment).toHaveCount(0);
  }

  async removeExtractedComposerImage(name) {
    const card = this.coverLookup.stagedCoverCardByName(name);
    await card.getByRole('button', { name: 'Remove staged image', exact: true }).click();
    await expect(card).toHaveCount(0);
  }

  async extractComposerLinks() {
    const responsePromise = this.coverLookup.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/add-remote'
    ));
    await this.coverLookup.manualExtractButton.click();
    const response = await responsePromise;
    return { status: response.status(), payload: await response.json() };
  }

  async selectOnlyCover(card) {
    await this.coverLookup.localCoverActionWithin(card).click();
    await expect(card).toHaveClass(/\bis-active\b/);
    await expect(this.coverLookup.selectedCoverCards).toHaveCount(1);
    await expect(this.coverLookup.saveRemoteButton).toBeEnabled();
  }

  async expectComposerFitsViewport() {
    await expect(this.coverLookup.manualUrlInput).toBeVisible();
    await expect(this.coverLookup.addImageButton).toBeVisible();
    await expect(this.coverLookup.manualExtractButton).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- measure real narrow-layout overflow, without changing styles or DOM
    const overflow = await this.coverLookup.modalDialog.evaluate((dialog) => ({
      left: dialog.getBoundingClientRect().left,
      right: dialog.getBoundingClientRect().right,
      viewport: window.innerWidth,
      horizontal: dialog.scrollWidth - dialog.clientWidth,
    }));
    expect(overflow.left).toBeGreaterThanOrEqual(0);
    expect(overflow.right).toBeLessThanOrEqual(overflow.viewport);
    expect(overflow.horizontal).toBeLessThanOrEqual(1);
  }

  async closeModal() {
    await this.coverLookup.closeModalButton.click();
    await this.coverLookup.waitForHidden(this.coverLookup.modal, { timeout: 30000 });
  }

  async backFromMobilePage() {
    await expect(this.coverLookup.mobilePage).toBeVisible();
    await expect(this.coverLookup.mobileBackButton).toBeVisible();
    await this.coverLookup.mobileBackButton.click();
    await this.coverLookup.waitForHidden(this.coverLookup.modal, { timeout: 30000 });
  }

  async openDrawer(options = {}) {
    if (await this.coverLookup.isDrawerOpen()) return;
    await this.coverLookup.drawerButton.click();
    await this.coverLookup.waitForDrawerState(true, { timeout: options.timeout || 30000 });
  }

  async openDrawerAndObserveInitialLoading(options = {}) {
    const observation = await this.coverLookup.observeDrawerInitialLoad(options);
    try {
      await this.openDrawer(options);
      // parity-check: allow-read-only-measurement-evaluate -- read the prearmed notification loading observation
      const result = await observation.evaluate((measurement) => measurement.result);
      if (result.error) throw new Error(result.error);
      return result;
    } finally {
      // parity-check: allow-read-only-measurement-evaluate -- cancel only this observation's MutationObserver and timer
      await observation.evaluate((measurement) => measurement.cancel());
      await observation.dispose();
    }
  }

  async pressSpaceOnFocusedDrawerOpener(options = {}) {
    await this.closeDrawer(options);
    await this.coverLookup.drawerButton.focus();
    await expect(this.coverLookup.drawerButton).toBeFocused();
    await this.coverLookup.drawerButton.press('Space');
    await this.coverLookup.waitForDrawerState(true, { timeout: options.timeout || 30000 });
    await options.afterSpace?.();
    // Owner-approved (2026-11-29): a keyboard open moves focus to the drawer's first control, its Close.
    await expect(this.coverLookup.drawerCloseButton).toBeFocused();
  }

  async closeDrawer(options = {}) {
    if (!(await this.coverLookup.isDrawerOpen())) return;
    await this.coverLookup.drawerCloseButton.click();
    await this.coverLookup.waitForDrawerState(false, { timeout: options.timeout || 30000 });
  }

  async pressSpaceOnFocusedDrawerClose(options = {}) {
    await this.openDrawer(options);
    await this.coverLookup.drawerCloseButton.focus();
    await expect(this.coverLookup.drawerCloseButton).toBeFocused();
    await this.coverLookup.drawerCloseButton.press('Space');
    await this.coverLookup.waitForDrawerState(false, { timeout: options.timeout || 30000 });
    await options.afterSpace?.();
  }

  async waitForDrawerOpen(options = {}) {
    await this.coverLookup.waitForDrawerState(true, { timeout: options.timeout || 30000 });
  }

  async reloadAndOpenDrawer(options = {}) {
    const timeout = options.timeout || 30000;
    await this.coverLookup.page.reload({ waitUntil: 'domcontentloaded' });
    await expect(this.coverLookup.drawerButton).toBeVisible({ timeout });
    await this.openDrawer();
    await this.waitForDrawerOpen({ timeout });
  }

  async waitForDrawerBadgeCountAtLeast(minimumCount, options = {}) {
    await this.coverLookup.waitForPageCondition((selectors) => {
      const badge = document.querySelector(selectors.drawerBadgeSelector);
      if (!(badge instanceof HTMLElement) || badge.hidden) {
        return false;
      }
      return Number(badge.textContent || '0') >= selectors.minimumCount;
    }, {
      timeout: options.timeout || 30000,
    }, {
      drawerBadgeSelector: this.coverLookup.drawerBadgeSelector,
      minimumCount: Number(minimumCount),
    });
  }

  async waitForTaskVisible(taskTitle, options = {}) {
    await this.coverLookup.waitForVisible(
      this.coverLookup.taskCardByTitle(taskTitle),
      { timeout: options.timeout || 30000 },
    );
  }

  async waitForTaskCoverDecoded(taskTitle, options = {}) {
    const image = this.coverLookup.taskCoverByTitle(taskTitle);
    await expect(image).toBeVisible({ timeout: options.timeout || 30000 });
    // parity-check: allow-read-only-measurement-evaluate -- verify the notification's rendered image decoded
    await image.evaluate(waitForDisplayedImageDecode);
  }

  async waitForTaskCoverDecodedById(taskId, options = {}) {
    const image = this.coverLookup.taskCoverById(taskId);
    await expect(image).toBeVisible({ timeout: options.timeout || 30000 });
    // parity-check: allow-read-only-measurement-evaluate -- verify the exact notification's rendered image decoded
    await image.evaluate(waitForDisplayedImageDecode);
  }

  // NOTIF-ART-01: every rendered card shows its cover or the missing-art disc, never a black or empty box.
  async expectEveryTaskCardShowsArt({ minimumCards = 1, timeout = 30000 } = {}) {
    let cards = [];
    await expect.poll(async () => {
      cards = await this.coverLookup.readTaskCardArtSlots();
      return { enoughCards: cards.length >= minimumCards, blank: cards.filter((card) => card.kind === 'blank') };
    }, { message: 'every notification card shows its cover or the missing-art disc', timeout })
      .toEqual({ enoughCards: true, blank: [] });
    return cards;
  }

  async readTaskCardEvidenceById(taskId) {
    const card = this.coverLookup.taskCardById(taskId);
    await expect(card).toBeVisible();
    return this.coverLookup.readTaskCardEvidenceById(taskId);
  }

  async readTaskStatus(taskTitle) {
    return (await this.coverLookup.taskStatusByTitle(taskTitle).textContent() || '').trim();
  }

  async dragSelectTaskTitleWithoutOpeningModal(taskTitle, options = {}) {
    const timeout = options.timeout || 30000;
    const taskOpenButton = this.coverLookup.taskOpenButtonByTitle(taskTitle);
    await expect(taskOpenButton).toBeVisible({ timeout });
    let textRects = [];
    await expect.poll(async () => {
      try {
        // parity-check: allow-read-only-measurement-evaluate -- atomically measure the currently connected card text before a real mouse selection gesture
        textRects = await taskOpenButton.evaluate((element) => {
          if (!element.isConnected) return [];
          const textWalker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
          let firstCharacterRect = null;
          let lastCharacterRect = null;
          while (textWalker.nextNode()) {
            const textNode = textWalker.currentNode;
            const text = String(textNode.textContent || '');
            const finalNonWhitespace = text.match(/\S(?=\s*$)/u);
            if (!finalNonWhitespace) continue;
            if (!firstCharacterRect) {
              const firstTextStart = text.search(/\S/u);
              const firstCharacterRange = document.createRange();
              firstCharacterRange.setStart(textNode, firstTextStart);
              firstCharacterRange.setEnd(textNode, firstTextStart + 1);
              const firstRect = firstCharacterRange.getBoundingClientRect();
              if (firstRect.width >= 1 && firstRect.height >= 2) firstCharacterRect = firstRect;
            }
            const candidateTextEnd = Number(finalNonWhitespace.index) + 1;
            const candidateRange = document.createRange();
            candidateRange.setStart(textNode, candidateTextEnd - 1);
            candidateRange.setEnd(textNode, candidateTextEnd);
            const candidateRect = candidateRange.getBoundingClientRect();
            if (candidateRect.width < 1 || candidateRect.height < 2) continue;
            lastCharacterRect = candidateRect;
          }
          if (!firstCharacterRect || !lastCharacterRect) return [];
          return [firstCharacterRect, lastCharacterRect].map((rect) => ({
            bottom: rect.bottom,
            left: rect.left,
            right: rect.right,
            top: rect.top,
          }));
        });
      } catch (_error) {
        textRects = [];
      }
      return textRects.length;
    }, {
      message: `Expected selectable notification card geometry for ${taskTitle}.`,
      timeout,
    }).toBeGreaterThan(0);
    const startRect = textRects[0];
    const endRect = textRects[textRects.length - 1];
    await this.coverLookup.page.mouse.move(
      startRect.left + (startRect.right - startRect.left) * 0.25,
      startRect.top + (startRect.bottom - startRect.top) / 2,
    );
    await this.coverLookup.page.mouse.down();
    await this.coverLookup.page.mouse.move(
      endRect.left + (endRect.right - endRect.left) * 0.75,
      endRect.top + (endRect.bottom - endRect.top) / 2,
      { steps: 12 },
    );
    await this.coverLookup.page.mouse.up();
    // parity-check: allow-read-only-measurement-evaluate -- browser selection text only
    const selectedText = await this.coverLookup.page.evaluate(
      () => String(window.getSelection()?.toString() || '').trim(),
    );
    await this.coverLookup.page.context().grantPermissions(
      ['clipboard-read', 'clipboard-write'],
      { origin: new URL(this.coverLookup.page.url()).origin },
    );
    await this.coverLookup.page.keyboard.press('ControlOrMeta+C');
    // parity-check: allow-read-only-measurement-evaluate -- read clipboard text after the real platform copy shortcut
    const clipboardText = await this.coverLookup.page.evaluate(
      () => navigator.clipboard.readText(),
    );
    // parity-check: allow-read-only-measurement-evaluate -- verify the task trigger keeps its computed pointer cursor
    const cursor = await taskOpenButton.evaluate((element) => getComputedStyle(element).cursor);
    await expect(this.coverLookup.drawer).toBeVisible({ timeout });
    await expect(this.coverLookup.modal).toBeHidden({ timeout });
    return { clipboardText, cursor, selectedText };
  }

  async readTaskElapsed(taskTitle) {
    return (await this.coverLookup.taskElapsedByTitle(taskTitle).textContent() || '').trim();
  }

  async waitForRunningTaskElapsedToAdvance(taskTitle, options = {}) {
    const timeout = options.timeout || 10000;
    const elapsed = this.coverLookup.taskElapsedByTitle(taskTitle);
    await expect(elapsed).toHaveText(/^Elapsed \d/, { timeout });
    const initialLabel = await this.readTaskElapsed(taskTitle);
    let advancedLabel = '';
    await expect.poll(async () => {
      const currentLabel = await this.readTaskElapsed(taskTitle);
      if (/^Elapsed \d/.test(currentLabel) && currentLabel !== initialLabel) {
        advancedLabel = currentLabel;
      }
      return advancedLabel;
    }, {
      message: `Expected the running elapsed label for ${taskTitle} to advance from ${initialLabel}.`,
      timeout,
      intervals: [250, 500, 750, 1000],
    }).not.toBe('');
    return advancedLabel;
  }

  async waitForTerminalTaskElapsed(taskTitle, options = {}) {
    const timeout = options.timeout || 30000;
    const elapsed = this.coverLookup.taskElapsedByTitle(taskTitle);
    await expect(elapsed).toHaveText(/^Took \d/, { timeout });
    return this.readTaskElapsed(taskTitle);
  }

  async readTaskElapsedPill(taskTitle, options = {}) {
    const timeout = options.timeout || 30000;
    const elapsed = this.coverLookup.taskElapsedByTitle(taskTitle);
    await expect(elapsed).toBeVisible({ timeout });
    // parity-check: allow-read-only-measurement-evaluate -- elapsed pill class and computed geometry only
    return elapsed.evaluate((element) => {
      const style = getComputedStyle(element);
      const box = element.getBoundingClientRect();
      return {
        className: element.className,
        display: style.display,
        borderRadius: Number.parseFloat(style.borderRadius) || 0,
        backgroundColor: style.backgroundColor,
        width: box.width,
        height: box.height,
      };
    });
  }

  async expectTaskElapsedStable(taskTitle, expectedLabel, options = {}) {
    const timeout = options.timeout || 5000;
    let sampleCount = 0;
    await expect.poll(async () => {
      sampleCount += 1;
      const currentLabel = await this.readTaskElapsed(taskTitle);
      return sampleCount >= 2 ? currentLabel : `initial:${currentLabel}`;
    }, {
      message: `Expected the terminal elapsed label for ${taskTitle} to remain frozen.`,
      timeout,
      intervals: [1200, 1200],
    }).toBe(expectedLabel);
  }

  async cancelTask(taskTitle, options = {}) {
    // The server records the cancellation before it answers. Callers that release a held provider next
    // must not open it before then, or the lookup sends its next provider request uncanceled.
    const responsePromise = this.coverLookup.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && /^\/utilities\/cover-lookup\/task\/[^/]+\/cancel$/.test(new URL(response.url()).pathname)
    ), { timeout: options.timeout || 30000 });
    await this.coverLookup.taskCancelButtonByTitle(taskTitle).click();
    const response = await responsePromise;
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(`Cover lookup cancel failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`);
    }
  }

  /**
   * Presses Stop lookup while the app holds the cancel, runs [endSearch] (the search ends meanwhile), then lets
   * the cancel through. Returns the cancel's answer and the task's identity.
   */
  async cancelTaskThatEndsFirst(taskTitle, endSearch, options = {}) {
    const button = this.coverLookup.taskCancelButtonByTitle(taskTitle);
    const taskId = String(await button.getAttribute('data-cancel-cover-lookup-task') || '');
    expect(taskId).not.toBe('');
    await setCoverLookupCancelHeld(this.coverLookup.testInfo, true);
    let released = false;
    try {
      const responsePromise = this.coverLookup.page.waitForResponse((response) => (
        response.request().method() === 'POST'
        && new URL(response.url()).pathname === `/utilities/cover-lookup/task/${encodeURIComponent(taskId)}/cancel`
      ), { timeout: options.timeout || 60000 });
      await button.click();
      await endSearch(taskId);
      await setCoverLookupCancelHeld(this.coverLookup.testInfo, false);
      released = true;
      const response = await responsePromise;
      return { taskId, status: response.status(), payload: await response.json() };
    } finally {
      if (!released) await setCoverLookupCancelHeld(this.coverLookup.testInfo, false);
    }
  }

  async waitForTaskEndedOnServer(taskId, expectedStatus, options = {}) {
    await expect.poll(async () => String((await this.readTaskById(taskId))?.status || ''), {
      message: `Expected cover search ${taskId} to end ${expectedStatus} on the server.`,
      timeout: options.timeout || 30000,
      intervals: [250, 500, 1000],
    }).toBe(expectedStatus);
  }

  async clearTask(taskTitle) {
    await this.coverLookup.taskClearButtonByTitle(taskTitle).click();
  }

  async clearFinishedTasksAndPreserveActive(finishedTaskTitles, activeTaskTitle, options = {}) {
    const timeout = options.timeout || 30000;
    const responsePromise = this.coverLookup.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/tasks/clear-completed'
    ), { timeout });
    await this.coverLookup.drawerClearCompletedButton.click();
    for (const taskTitle of finishedTaskTitles) {
      await this.expectTaskHiddenImmediately(taskTitle);
    }
    await expect(this.coverLookup.taskCardByTitle(activeTaskTitle)).toBeVisible();
    const response = await responsePromise;
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(
        `Bulk notification clear failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    for (const taskTitle of finishedTaskTitles) {
      await expect(this.coverLookup.taskCardByTitle(taskTitle)).toBeHidden({ timeout });
    }
    await this.waitForTaskActive(activeTaskTitle, { timeout });
    return {
      removedCount: Number(payload.removed_count || 0),
      requestedTaskCount: Array.isArray(response.request().postDataJSON()?.task_ids)
        ? response.request().postDataJSON().task_ids.length
        : 0,
    };
  }

  async clearTaskAndExpectImmediateRemoval(taskTitle, options = {}) {
    const timeout = options.timeout || 30000;
    const countsPromise = this.coverLookup.page.waitForResponse((response) => (
      response.request().method() === 'GET'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/tasks/counts'
    ), { timeout });
    const responsePromise = this.coverLookup.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname.includes('/utilities/cover-lookup/task/')
      && new URL(response.url()).pathname.endsWith('/clear')
    ), { timeout });
    await this.clearTask(taskTitle);
    await this.expectTaskHiddenImmediately(taskTitle);
    const response = await responsePromise;
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(
        `Notification clear failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    await expect(this.coverLookup.taskCardByTitle(taskTitle)).toBeHidden({ timeout });
    await countsPromise;
    // parity-check: allow-read-only-measurement-evaluate -- settle the clear response's next paint before proving no toast was rendered
    await this.coverLookup.drawerBody.evaluate(() => new Promise((resolve) => {
      requestAnimationFrame(() => requestAnimationFrame(resolve));
    }));
    await expect(this.coverLookup.notificationClearedToast).toHaveCount(0);
  }

  async waitForTaskActive(taskTitle, options = {}) {
    await expect(this.coverLookup.taskCancelButtonByTitle(taskTitle)).toBeVisible({
      timeout: options.timeout || 30000,
    });
  }

  async expectTaskHiddenImmediately(taskTitle, options = {}) {
    await expect(this.coverLookup.taskCardByTitle(taskTitle)).toBeHidden({
      timeout: options.timeout || 750,
    });
  }

  async openTask(taskTitle) {
    await this.coverLookup.taskOpenButtonByTitle(taskTitle).click();
  }

  // Opens a notification once (owner: "on the first click") and records every frame from the click until the
  // expected surface has settled for SETTLE_MS: 'chooser' for a split album, 'lookup' for any other.
  async openTaskByIdRecordingSurfaces(taskId, surface, options = {}) {
    if (!['chooser', 'lookup'].includes(surface)) throw new Error(`Unknown notification surface: ${surface}`);
    const settleMs = options.settleMs ?? 1000;
    const recording = await this.coverLookup.startNotificationSurfaceFrames();
    let frames;
    try {
      await this.openTaskById(taskId);
      if (surface === 'chooser') {
        await expect(this.coverLookup.splitReleaseChooser).toBeVisible({ timeout: options.timeout || 10000 });
      } else {
        await expect(this.coverLookup.modal).toBeVisible({ timeout: options.timeout || 10000 });
        await this.waitForModalResultsReady();
      }
      // The surface must stay; a later replacement by the other surface is part of what is recorded.
      await this.coverLookup.page.waitForTimeout(settleMs);
    } finally {
      frames = await this.coverLookup.finishNotificationSurfaceFrames(recording);
    }
    return frames;
  }

  async closeSplitReleaseChooser() {
    await this.coverLookup.splitReleaseChooser.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(this.coverLookup.splitReleaseChooser).toBeHidden();
  }

  async startTaskStatusRecording(taskId) {
    return this.coverLookup.startTaskStatusFrames(taskId);
  }

  async readTaskStatusRecording(handle) {
    return this.coverLookup.readTaskStatusFrames(handle);
  }

  async finishTaskStatusRecording(handle) {
    return this.coverLookup.finishTaskStatusFrames(handle);
  }

  async openTaskById(taskId) {
    const button = this.coverLookup.taskOpenButtonById(taskId);
    await button.scrollIntoViewIfNeeded();
    const drawerScrollTop = await this.readDrawerScrollTop();
    await button.click();
    return drawerScrollTop;
  }

  async waitForCurrentReleaseChoices(albumNames) {
    await expect(this.coverLookup.splitChoiceDialog.getByRole('heading', {
      name: 'Choose the current release', exact: true,
    })).toBeVisible();
    await expect(this.coverLookup.openChosenReleaseButton).toBeDisabled();
    await expect(this.coverLookup.currentReleaseChoices).toHaveCount(albumNames.length);
    for (const album of albumNames) {
      await expect(this.coverLookup.currentReleaseChoices.filter({ hasText: album })).toHaveCount(1);
    }
  }

  async chooseCurrentRelease(albumName) {
    const choice = this.coverLookup.currentReleaseChoices.filter({ hasText: albumName });
    await expect(choice).toHaveCount(1);
    await choice.click();
    await expect(this.coverLookup.openChosenReleaseButton).toBeEnabled();
    await this.coverLookup.openChosenReleaseButton.click();
    await expect(this.coverLookup.splitChoiceDialog).toBeHidden();
    await this.waitForModalResultsReady();
  }

  async scrollDrawerAwayFromEdges() {
    await this.coverLookup.drawerBody.hover();
    await this.coverLookup.page.mouse.wheel(0, 100000);
    await expect.poll(() => this.readDrawerScrollTop()).toBeGreaterThan(0);
    const bottom = await this.readDrawerScrollTop();
    if (bottom > 2) {
      await this.coverLookup.page.mouse.wheel(0, -Math.max(1, Math.floor(bottom / 2)));
      await expect.poll(() => this.readDrawerScrollTop()).toBeLessThan(bottom);
    }
    return this.readDrawerScrollTop();
  }

  async readDrawerScrollTop() {
    // parity-check: allow-read-only-measurement-evaluate -- read native drawer scroll position without changing it
    return this.coverLookup.drawerBody.evaluate((body) => body.scrollTop);
  }

  readVisibleTaskIds() {
    return this.coverLookup.readVisibleTaskIds();
  }

  async expectNotificationMobileSheet() {
    await expect(this.coverLookup.mobileSheet).toBeVisible();
    await expect(this.coverLookup.mobilePage).toHaveCount(0);
    await expect(this.coverLookup.drawer).toBeVisible();
    // INT-023: the sheet slides up over 320 ms; measure where it settles.
    await expect.poll(async () => (await this.coverLookup.readMobileSheetStacking()).bottomGap).toBeLessThanOrEqual(1);
    const stacking = await this.coverLookup.readMobileSheetStacking();
    expect(stacking.sheetZ).toBeGreaterThan(stacking.drawerZ);
  }

  async swipeNotificationMobileSheetDown() {
    const box = await this.coverLookup.modalHeader.boundingBox();
    if (!box) throw new Error('Cover Lookup mobile sheet header is not visible.');
    const session = await this.coverLookup.page.context().newCDPSession(this.coverLookup.page);
    const point = (offset) => [{ x: box.x + box.width / 2, y: box.y + Math.min(24, box.height / 2) + offset, id: 0 }];
    try {
      await session.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: point(0) });
      for (let step = 1; step <= 12; step += 1) {
        await session.send('Input.dispatchTouchEvent', {
          type: 'touchMove',
          touchPoints: point(160 * step / 12),
        });
      }
      await session.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    } finally {
      await session.detach();
    }
    await this.coverLookup.waitForHidden(this.coverLookup.modal);
  }

  async openTaskWithKeyboard(taskTitle, key = 'Enter') {
    const opener = this.coverLookup.taskOpenButtonByTitle(taskTitle);
    // A keyboard user works in the focused window; another session's page may hold window focus.
    await opener.page().bringToFront();
    // The drawer may redraw its task cards just after it opens, replacing a card
    // that was already focused; focus the current card until it keeps focus.
    await expect(async () => {
      await opener.focus();
      await expect(opener).toBeFocused({ timeout: 1000 });
    }).toPass({ timeout: 10000 });
    await opener.press(key);
  }

  async waitForTaskStatus(taskTitle, expectedStatus, options = {}) {
    await expect(this.coverLookup.taskStatusByTitle(taskTitle)).toHaveText(expectedStatus, {
      timeout: options.timeout || 30000,
    });
  }

  // Waits until the server's own LOCAL listing for `album` (the body the lookup sent) is complete and names
  // `sourcePath`: a file added outside the app is listed once the watcher has seen it (FTC-COVERS-037). Reads the
  // route the lookup reads.
  async waitForServerLocalCoverListing(album, sourcePath, options = {}) {
    await expect.poll(async () => {
      const response = await authenticatedPagePost(this.coverLookup.page, '/utilities/cover-lookup/gallery', {
        data: { album },
      });
      const gallery = response.ok() ? await response.json() : {};
      if (gallery.local_inventory_complete !== true || !Array.isArray(gallery.local_covers)) return false;
      const paths = await Promise.all(gallery.local_covers.map((cover) => (
        this.coverReferences.coverPathForReference(String(cover?.candidate_cover_ref || ''))
      )));
      return paths.includes(sourcePath);
    }, {
      message: 'The server must list the added local art before the lookup reopens.',
      timeout: options.timeout || 30_000,
      intervals: [250, 500, 1000],
    }).toBe(true);
  }

  async waitForTaskStatusById(taskId, expectedStatus, options = {}) {
    await expect(this.coverLookup.taskStatusById(taskId)).toHaveText(expectedStatus, {
      timeout: options.timeout || 30000,
    });
  }

  async readTaskById(taskId) {
    const expectedTaskId = String(taskId || '').trim();
    if (!expectedTaskId) throw new Error('A cover lookup task identity is required.');
    const response = await authenticatedPageGet(
      this.coverLookup.page,
      new URL('/utilities/cover-lookup/tasks', this.coverLookup.page.url()).toString(),
    );
    const payload = await response.json().catch(() => ({}));
    if (!response.ok() || !payload?.ok) {
      throw new Error(
        `Cover lookup tasks request failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    return (Array.isArray(payload.tasks) ? payload.tasks : [])
      .find((task) => String(task?.id || '').trim() === expectedTaskId) || null;
  }

  async expectTaskIdentity(taskTitle, identity) {
    await expect(this.coverLookup.taskTitleByTitle(taskTitle)).toHaveText(identity.album);
    await expect(this.coverLookup.taskBylineByTitle(taskTitle)).toHaveText(
      [identity.artist, identity.year].filter(Boolean).join(' · '),
    );
  }

  async waitForDrawerEmpty(options = {}) {
    await this.coverLookup.waitForVisible(this.coverLookup.drawerEmptyState, {
      timeout: options.timeout || 30000,
    });
    await this.coverLookup.waitForPageCondition((selectors) => {
      const badge = document.querySelector(selectors.drawerBadgeSelector);
      const body = document.querySelector(selectors.drawerBodySelector);
      const taskCards = body ? body.querySelectorAll(selectors.taskCardSelector).length : 0;
      return taskCards === 0 && (!(badge instanceof HTMLElement) || badge.hidden);
    }, {
      timeout: options.timeout || 30000,
    }, {
      drawerBadgeSelector: this.coverLookup.drawerBadgeSelector,
      drawerBodySelector: this.coverLookup.drawerBodySelector,
      taskCardSelector: this.coverLookup.taskCardSelector,
    });
  }

  async readDisplayedImageEvidence(image, label, options = {}) {
    const timeout = options.timeout || 30000;
    await expect(image, `Expected one displayed ${label} image.`).toHaveCount(1, { timeout });
    await expect(image, `Expected the displayed ${label} image to be visible.`).toBeVisible({ timeout });
    // parity-check: allow-read-only-measurement-evaluate -- await native displayed-image load/decode readiness only
    await image.evaluate(waitForDisplayedImageDecode);
    let resolvedEvidence = null;
    let displayedState = null;
    await expect.poll(async () => {
      // parity-check: allow-read-only-measurement-evaluate -- displayed cover source, decode readiness, and dimensions only
      displayedState = await image.evaluate((element) => ({
        currentSrc: element instanceof HTMLImageElement ? String(element.currentSrc || '').trim() : '',
        productionSrc: element instanceof HTMLImageElement
          ? String(element.getAttribute('data-production-cover-src') || '').trim()
          : '',
        hasVisualState: element instanceof HTMLImageElement
          && element.hasAttribute('data-cover-visual-state'),
        visualState: element instanceof HTMLImageElement
          ? String(element.getAttribute('data-cover-visual-state') || '').trim()
          : '',
        complete: element instanceof HTMLImageElement && element.complete,
        naturalWidth: element instanceof HTMLImageElement ? element.naturalWidth : 0,
        naturalHeight: element instanceof HTMLImageElement ? element.naturalHeight : 0,
        width: element instanceof HTMLElement ? element.getBoundingClientRect().width : 0,
        height: element instanceof HTMLElement ? element.getBoundingClientRect().height : 0,
      }));
      const displayedSource = displayedState.productionSrc || displayedState.currentSrc;
      if (!displayedSource || !isDisplayedImageEvidenceReady(displayedState)) {
        return false;
      }
      const src = normalizeResponseUrl(displayedSource, this.coverLookup.page.url());
      const coverUrl = new URL(src);
      // The page names the cover by reference; the fixture file comes from the server's mapping.
      const coverPath = await this.coverReferences.coverPathForReference(coverReferenceFromUrl(src));
      const coverRevision = coverUrl.pathname.startsWith('/cover/')
        ? String(coverUrl.searchParams.get('v') || '')
        : '';
      if (options.expectedCoverPath && coverPath !== String(options.expectedCoverPath)) {
        return false;
      }
      if (options.expectedCoverRevision && coverRevision !== String(options.expectedCoverRevision)) {
        return false;
      }
      let byteEvidence;
      if (['blob:', 'data:'].includes(
        new URL(displayedState.currentSrc, this.coverLookup.page.url()).protocol,
      )) {
        // parity-check: allow-read-only-measurement-evaluate -- exact decoded displayed blob bytes, without a network request or cache mutation
        const bytes = await image.evaluate(readDisplayedBlobBytes, displayedState);
        byteEvidence = {
          src,
          sha256: createHash('sha256').update(Buffer.from(bytes)).digest('hex').toUpperCase(),
        };
      } else {
        const pendingEvidence = this.imageEvidenceFor(src);
        if (!pendingEvidence) return false;
        const evidence = await pendingEvidence;
        if (evidence.error) throw evidence.error;
        byteEvidence = evidence.value;
      }
      resolvedEvidence = {
        ...byteEvidence,
        coverPath,
        coverRevision,
        currentSrc: displayedState.currentSrc,
        naturalWidth: displayedState.naturalWidth,
        naturalHeight: displayedState.naturalHeight,
      };
      return true;
    }, {
      message: `Expected decoded browser response evidence for the displayed ${label}.`,
      timeout,
    }).toBe(true);
    return resolvedEvidence;
  }

  async readFullSizeCoverEvidence(options = {}) {
    const label = String(options.label || 'cover').trim();
    let source = String(options.source || '').trim();
    if (!source) {
      const coverPath = String(options.coverPath || '').trim();
      if (!coverPath) {
        throw new Error(`Cannot measure full-size ${label} bytes without a cover path.`);
      }
      const reference = await this.coverReferences.coverReferenceForPath(coverPath);
      if (!reference) {
        throw new Error(`Cannot measure full-size ${label} bytes: the app has not named that cover.`);
      }
      const coverUrl = new URL(`/cover/${encodeURIComponent(reference)}`, this.coverLookup.page.url());
      const coverRevision = String(options.coverRevision || '').trim();
      if (coverRevision) coverUrl.searchParams.set('v', coverRevision);
      source = coverUrl.toString();
    }

    const src = normalizeResponseUrl(source, this.coverLookup.page.url());
    const coverUrl = new URL(src);
    const pageUrl = new URL(this.coverLookup.page.url());
    if (coverUrl.origin !== pageUrl.origin || !coverUrl.pathname.startsWith('/cover/')) {
      throw new Error(`Full-size ${label} evidence must use the production /cover route.`);
    }
    if (String(coverUrl.searchParams.get('size') || '').trim()) {
      throw new Error(`Full-size ${label} evidence cannot use a resized cover variant.`);
    }

    const response = await authenticatedPageGet(this.coverLookup.page, src, {
      headers: { Accept: 'image/*' },
    });
    if (!response.ok()) {
      throw new Error(
        `Full-size ${label} request failed with HTTP ${response.status()}: ${src}`,
      );
    }
    const body = await response.body();
    return {
      src,
      coverPath: await this.coverReferences.coverPathForReference(coverReferenceFromUrl(src)),
      coverRevision: String(coverUrl.searchParams.get('v') || ''),
      sha256: createHash('sha256').update(body).digest('hex').toUpperCase(),
    };
  }

  async readLocalCoverCardEvidence(card, label) {
    const sourcePath = await this.coverReferences.coverPathForReference(String(await card.getAttribute('data-select-local-cover') || '').trim());
    const fullSizeSource = String(await card.getAttribute('data-cover-src') || '').trim();
    const name = String(await this.coverLookup.localCoverNameWithin(card).textContent() || '').trim();
    const resolution = String(
      await this.coverLookup.localCoverResolutionWithin(card).textContent() || '',
    ).trim();
    const image = this.coverLookup.localCoverImageWithin(card);
    return {
      sourcePath,
      fullSizeSource,
      name,
      resolution,
      isActive: await card.getAttribute('data-cover-lookup-local-active') === '1',
      image: await this.readDisplayedImageEvidence(image, label),
    };
  }

  async readLocalCoverCandidates(options = {}) {
    const timeout = options.timeout || 30000;
    await expect(this.coverLookup.activeLocalCoverCard).toHaveCount(1, { timeout });
    await expect(this.coverLookup.inactiveLocalCoverCards.first()).toBeVisible({ timeout });
    const candidates = [];
    const count = await this.coverLookup.localCoverCards.count();
    for (let index = 0; index < count; index += 1) {
      candidates.push(await this.readLocalCoverCardEvidence(
        this.coverLookup.localCoverCards.nth(index),
        `local cover candidate ${index + 1}`,
      ));
    }
    return candidates;
  }

  async readLocalSectionCoverCandidates() {
    const candidates = [];
    const count = await this.coverLookup.localSectionCoverCards.count();
    for (let index = 0; index < count; index += 1) {
      candidates.push(await this.readLocalCoverCardEvidence(
        this.coverLookup.localSectionCoverCards.nth(index),
        `LOCAL section cover candidate ${index + 1}`,
      ));
    }
    return candidates;
  }

  async readOtherArtCoverCandidates() {
    const candidates = [];
    const count = await this.coverLookup.otherArtItems.count();
    for (let index = 0; index < count; index += 1) {
      candidates.push(await this.readLocalCoverCardEvidence(
        this.coverLookup.otherArtItems.nth(index),
        `Other art cover candidate ${index + 1}`,
      ));
    }
    return candidates;
  }

  // Owner (COVER-PASTE-SCROLL-TO-MATCH): extracting a picture the lookup already lists adds no card; the
  // lookup scrolls to the existing card and it glows as the suggestion.
  async expectExistingCardRevealedAndSuggested(card) {
    await expect(card).toHaveClass(/\bis-suggested\b/);
    await expect.poll(() => this.coverLookup.isCardInsideModalBody(card), {
      message: 'Expected the matching card to be scrolled into the lookup.',
    }).toBe(true);
    // INT-028: a suggested card that is also selected keeps its blue frame with the green ring outside it.
    if (/\bis-active\b/.test(await card.getAttribute('class') || '')) {
      await expect(card).toHaveCSS('border-top-color', 'rgb(96, 165, 250)');
      await expect(card).toHaveCSS('box-shadow', /^rgb\(52, 211, 153\) 0px 0px 0px 3px/);
    } else {
      await expect(card).toHaveCSS('border-top-color', 'rgb(52, 211, 153)');
    }
  }

  async readActiveLocalCoverEvidence(options = {}) {
    const timeout = options.timeout || 30000;
    await expect(this.coverLookup.activeLocalCoverCard).toHaveCount(1, { timeout });
    return this.readLocalCoverCardEvidence(
      this.coverLookup.activeLocalCoverCard,
      'active local cover',
    );
  }

  async selectLocalCoverBySourcePath(sourcePath, options = {}) {
    const timeout = options.timeout || 30000;
    const expectedPath = String(sourcePath || '').trim();
    await expect(this.coverLookup.localCoverCards.first()).toBeVisible({ timeout });
    // Cards name candidates by reference; the gallery has just named every candidate it shows.
    const expectedReference = await this.coverReferences.coverReferenceForPath(expectedPath);
    const count = await this.coverLookup.localCoverCards.count();
    for (let index = 0; index < count; index += 1) {
      const card = this.coverLookup.localCoverCards.nth(index);
      const candidateReference = String(
        await card.getAttribute('data-select-local-cover') || '',
      ).trim();
      if (!expectedReference || candidateReference !== expectedReference) continue;
      await card.click();
      await expect(card).toHaveAttribute('data-cover-lookup-local-active', '1', { timeout });
      return this.readLocalCoverCardEvidence(card, 'selected local cover');
    }
    throw new Error(`Local cover candidate was not found: ${expectedPath}`);
  }

  async readLocalCoverNames() {
    const names = [];
    const count = await this.coverLookup.localCoverCards.count();
    for (let index = 0; index < count; index += 1) {
      names.push(String(
        await this.coverLookup.localCoverNameWithin(
          this.coverLookup.localCoverCards.nth(index),
        ).textContent() || '',
      ).trim());
    }
    return names;
  }

  async deleteLocalCoverBySourcePath(sourcePath, options = {}) {
    const timeout = options.timeout || 30000;
    const expectedPath = String(sourcePath || '').trim();
    const expectedReference = await this.coverReferences.coverReferenceForPath(expectedPath);
    const count = await this.coverLookup.localCoverCards.count();
    let card = null;
    for (let index = 0; index < count; index += 1) {
      const candidate = this.coverLookup.localCoverCards.nth(index);
      if (expectedReference
        && String(await candidate.getAttribute('data-select-local-cover') || '').trim() === expectedReference) {
        card = candidate;
        break;
      }
    }
    if (!card) throw new Error(`Local cover candidate was not found: ${expectedPath}`);

    await this.coverLookup.localCoverDeleteWithin(card).click();
    await expect(this.coverLookup.deleteConfirm).toBeVisible({ timeout });
    await expect(this.coverLookup.modal).toBeVisible({ timeout });
    const stacking = await this.coverLookup.readDeleteConfirmStacking();
    expect(stacking.confirmationZIndex).toBeGreaterThan(stacking.lookupZIndex);
    expect(stacking.confirmationOwnsTopElement).toBe(true);

    const responsePromise = this.coverLookup.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/local-delete'
    ), { timeout });
    await this.coverLookup.deleteConfirmButton.click();
    const response = await responsePromise;
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(
        `Local cover deletion failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    await expect(this.coverLookup.deleteConfirm).toBeHidden({ timeout });
    await expect.poll(async () => {
      const references = [];
      const remainingCount = await this.coverLookup.localCoverCards.count();
      for (let index = 0; index < remainingCount; index += 1) {
        references.push(String(
          await this.coverLookup.localCoverCards.nth(index)
            .getAttribute('data-select-local-cover') || '',
        ).trim());
      }
      return references;
    }, {
      message: `Expected deleted local cover to leave the gallery: ${expectedPath}`,
      timeout,
    }).not.toContain(expectedReference);
    return { payload, stacking };
  }

  async selectFirstInactiveLocalCoverAndSave(options = {}) {
    const timeout = options.timeout || 30000;
    await expect(this.coverLookup.inactiveLocalCoverCards.first()).toBeVisible({ timeout });
    const sourcePath = await this.coverLookup.inactiveLocalCoverCards.first()
      .getAttribute('data-select-local-cover');
    return this.selectLocalCoverBySourcePathAndSave(sourcePath, options);
  }

  async selectLocalCoverByNameAndSave(name, options = {}) {
    const timeout = options.timeout || 30000;
    const candidateCard = this.coverLookup.localCoverCardByName(name);
    await expect(candidateCard).toHaveCount(1, { timeout });
    await expect(candidateCard).toBeVisible({ timeout });
    return this.selectLocalCoverCardAndSave(candidateCard, options);
  }

  async selectLocalCoverBySourcePathAndSave(sourcePath, options = {}) {
    const timeout = options.timeout || 30000;
    const expectedPath = String(sourcePath || '').trim();
    await expect(this.coverLookup.localCoverCards.first()).toBeVisible({ timeout });
    // Cards name their image by its opaque cover reference, never its path; a caller may pass either.
    const expectedReferences = new Set([
      expectedPath,
      await this.coverReferences.coverReferenceForPath(expectedPath),
    ].filter(Boolean));
    const count = await this.coverLookup.localCoverCards.count();
    for (let index = 0; index < count; index += 1) {
      const candidateCard = this.coverLookup.localCoverCards.nth(index);
      if (expectedReferences.has(String(await candidateCard.getAttribute('data-select-local-cover') || '').trim())) {
        return this.selectLocalCoverCardAndSave(candidateCard, options);
      }
    }
    throw new Error(`Local cover candidate was not found: ${expectedPath}`);
  }

  async selectLocalCoverCardAndSave(candidateCard, options = {}) {
    const timeout = options.timeout || 30000;
    const stableCoverLocator = options.stableCoverLocator || null;
    const candidate = await this.readLocalCoverCardEvidence(
      candidateCard,
      'selected local cover',
    );
    const candidateFullSize = await this.readFullSizeCoverEvidence({
      source: candidate.fullSizeSource,
      label: 'selected local cover source',
    });
    // One cover saves through main's single-cover save; a stack through the ordered selection.
    const saveResponsePromise = this.coverLookup.page.waitForResponse(
      (response) => isCoverSaveResponse(response, '/utilities/cover-lookup/local-select'), { timeout },
    );

    await this.coverLookup.localCoverActionWithin(candidateCard).click();
    await expect(candidateCard).toHaveClass(/\bis-active\b/, { timeout });
    await expect(this.coverLookup.saveRemoteButton).toBeEnabled({ timeout });
    const mobileCoverLookup = await this.coverLookup.mobilePage.isVisible()
      || await this.coverLookup.mobileSheet.isVisible();
    await this.coverLookup.saveRemoteButton.click();
    if (mobileCoverLookup) {
      await expect(this.coverLookup.modal).toBeHidden();
    }
    let immediateCoverState = null;
    if (stableCoverLocator) {
      // parity-check: allow-read-only-measurement-evaluate -- immediate cover readiness telemetry only
      immediateCoverState = await stableCoverLocator.evaluate((image) => ({
        currentSrc: String(image.currentSrc || image.src || ''),
        complete: Boolean(image.complete),
        naturalWidth: Number(image.naturalWidth || 0),
        width: Number(image.getBoundingClientRect().width || 0),
        height: Number(image.getBoundingClientRect().height || 0),
        hasVisualState: image.hasAttribute('data-cover-visual-state'),
        visualState: String(image.getAttribute('data-cover-visual-state') || ''),
      }));
      expect(
        isDisplayedImageEvidenceReady(immediateCoverState),
        'the already-open Album Details cover should remain decoded while local art is promoted',
      ).toBe(true);
    }

    const response = await saveResponsePromise;
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(
        `Local cover selection failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    await this.coverLookup.waitForHidden(this.coverLookup.modal, { timeout });
    // The selection names the chosen file itself; nothing is copied over cover.jpg.
    return {
      candidate,
      candidateFullSize,
      selectedCoverPath: isOrderedCoverSaveResponse(response)
        ? await this.readSavedPrimaryCoverPath(response)
        : await this.coverReferences.coverPathForReference(String(payload.selected_cover_ref || '')),
      payload,
      updatedAlbum: payload.updated_album || null,
      replacedCoverBackup: payload.replaced_cover_backup || null,
      immediateCoverState,
    };
  }

  async selectFirstRemoteCoverAndSave(options = {}) {
    const timeout = options.timeout || 30000;
    const stableCoverLocator = options.stableCoverLocator || null;
    const candidateCard = this.coverLookup.firstRemoteCoverCard;
    await expect(candidateCard).toBeVisible({ timeout });
    const candidateId = String(await candidateCard.getAttribute('data-select-remote-cover') || '').trim();
    if (!candidateId) {
      throw new Error('The first remote cover candidate has no stable selection identity.');
    }
    const candidate = await this.readDisplayedImageEvidence(
      this.coverLookup.firstRemoteMatchImage,
      'selected first remote cover',
      { timeout },
    );
    // One cover saves through main's single-cover save; a stack through the ordered selection.
    const saveResponsePromise = this.coverLookup.page.waitForResponse(
      (response) => isCoverSaveResponse(response, '/utilities/cover-lookup/save-remote'), { timeout },
    );

    await this.coverLookup.localCoverActionWithin(candidateCard).click();
    await expect(candidateCard).toHaveClass(/\bis-active\b/, { timeout });
    await expect(this.coverLookup.saveRemoteButton).toBeEnabled({ timeout });
    await this.coverLookup.saveRemoteButton.click();

    let immediateCoverState = null;
    if (stableCoverLocator) {
      // parity-check: allow-read-only-measurement-evaluate -- immediate optimistic cover transition only
      immediateCoverState = await stableCoverLocator.evaluate((image) => {
        const visual = image.parentElement;
        const placeholder = image.previousElementSibling;
        return {
          productionSrc: String(image.getAttribute('data-production-cover-src') || ''),
          currentSrc: String(image.currentSrc || image.src || ''),
          complete: Boolean(image.complete),
          naturalWidth: Number(image.naturalWidth || 0),
          visibility: getComputedStyle(image).visibility,
          isLoading: Boolean(visual?.classList.contains('is-loading')),
          placeholderText: String(placeholder?.textContent || '').trim(),
        };
      });
      const candidateSrc = normalizeResponseUrl(candidate.src, this.coverLookup.page.url());
      const optimisticSrc = normalizeResponseUrl(
        immediateCoverState.productionSrc || immediateCoverState.currentSrc,
        this.coverLookup.page.url(),
      );
      expect(
        optimisticSrc,
        'Album Details should reuse the selected gallery preview during optimistic cover replacement.',
      ).toBe(candidateSrc);
      if (immediateCoverState.isLoading) {
        expect(immediateCoverState.visibility).toBe('hidden');
        expect(immediateCoverState.placeholderText).toBe('');
      } else {
        expect(immediateCoverState.complete).toBe(true);
        expect(immediateCoverState.naturalWidth).toBeGreaterThan(0);
      }
    }

    const response = await saveResponsePromise;
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(
        `Remote cover selection failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    await this.coverLookup.waitForHidden(this.coverLookup.modal, { timeout });
    return {
      candidateId,
      candidate,
      payload,
      savedCoverPath: isOrderedCoverSaveResponse(response)
        ? await this.readSavedPrimaryCoverPath(response)
        // Main's save-remote answers with the cover.jpg it will write.
        : (payload.optimistic_cover_ref
          ? await this.coverReferences.coverPathForReference(String(payload.optimistic_cover_ref)) : ''),
      immediateCoverState,
    };
  }

  async inspectModalComponents() {
    if (!(await this.coverLookup.modal.isVisible())) {
      throw new Error('Cover lookup modal is not open.');
    }
    const manualInput = this.coverLookup.manualUrlInput;
    const manualExtractButton = this.coverLookup.manualExtractButton;
    await expect(manualInput).toHaveCount(1);
    await expect(manualExtractButton).toHaveCount(1);
    const searchChips = [];
    const chipLocators = this.coverLookup.searchChips;
    const chipCount = await chipLocators.count();
    for (let index = 0; index < chipCount; index += 1) {
      const chip = chipLocators.nth(index);
      searchChips.push({
        label: String(await chip.textContent() || '').trim(),
        href: String(await chip.getAttribute('href') || '').trim(),
      });
    }
    return {
      subtitle: String(await this.coverLookup.modalSubtitle.textContent() || '').trim(),
      statusText: String(await this.coverLookup.modalStatus.textContent() || '').trim(),
      hasFindBetterButton: await this.coverLookup.findBetterButton.count() > 0,
      hasSaveButton: await this.coverLookup.saveRemoteButton.count() > 0,
      sectionTitles: (await this.coverLookup.sectionTitles.allTextContents())
        .map((value) => value.trim()).filter(Boolean),
      subsectionTitles: (await this.coverLookup.subsectionTitles.allTextContents())
        .map((value) => value.trim()).filter(Boolean),
      localCards: await this.coverLookup.localCoverCards.count(),
      savedRemoteCards: await this.coverLookup.savedRemoteCoverCards.count(),
      serviceCards: await this.coverLookup.remoteCoverCards.count(),
      openLightboxButtons: await this.coverLookup.openLightboxButtons.count(),
      hasManualInput: await manualInput.count() > 0,
      hasManualExtractButton: await manualExtractButton.count() > 0,
      searchChips,
      activeLocalCover: await this.readDisplayedImageEvidence(
        this.coverLookup.activeLocalCoverImage,
        'active local cover',
      ),
      firstRemoteMatch: await this.readDisplayedImageEvidence(
        this.coverLookup.firstRemoteMatchImage,
        'first remote match',
      ),
    };
  }

  /**
   * Long-presses a card's picture with the mouse: holds until the long press shows `mark` on that card, then
   * releases. The release also makes a click, which must leave the long press as it is.
   */
  async longPressArtCard(card, mark) {
    const { page } = this.coverLookup;
    const box = await this.coverLookup.localCoverImageWithin(card).boundingBox();
    expect(box, 'the pressed card shows its picture').not.toBeNull();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    try {
      await expect(this.coverLookup.artCardCheck(card), 'the held card shows the long press while it is held')
        .toHaveText(mark, { timeout: 5000 });
    } finally {
      await page.mouse.up();
    }
  }

  async expectArtCardNumbered(card, number) {
    await expect(card).toHaveClass(/\bis-active\b/);
    await expect(this.coverLookup.artCardCheck(card)).toHaveText(String(number));
    await expect(this.coverLookup.artCardActionLabelWithin(card)).toHaveText(`Selected ${number}`);
  }

  /** The single selection: a checkmark, never a number. */
  async expectArtCardCheckmarked(card) {
    await expect(card).toHaveClass(/\bis-active\b/);
    await expect(this.coverLookup.artCardCheck(card)).toHaveText('✓');
    await expect(this.coverLookup.artCardActionLabelWithin(card)).toHaveText('Selected');
  }

  async expectArtCardUnselected(card) {
    await expect(card).not.toHaveClass(/\bis-active\b/);
    await expect(this.coverLookup.artCardCheck(card)).toHaveCount(0);
    await expect(this.coverLookup.artCardActionLabelWithin(card)).toHaveText('Select');
  }
}
