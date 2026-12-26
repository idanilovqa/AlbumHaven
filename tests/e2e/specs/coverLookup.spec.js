import { expect, test } from '../support/baseFixtures.js';
import fs from 'node:fs';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import {
  createSameAlbumArtwork,
  createUndersizedAlbumArtwork,
  writeNonSquarePastedImage,
} from '../helpers/albumSourceOwnershipFixture.js';
import {
  buildFixtureManualUrls,
  COVER_LOOKUP_TEST_TARGETS,
  findFixtureCoverBySubtitle,
} from '../helpers/coverLookupFixtureData.js';
import { rememberRecentCoverMissesExcept } from '../helpers/rescanCoverPassScope.js';
import {
  failHeldPastedCoverSave,
  setCoverLookupGalleryHeld,
  setPastedCoverSaveHeld,
} from '../helpers/coverLookupProviderHelpers.js';
import { isDisplayedImageEvidenceReady, waitForDisplayedImageDecode } from '../actions/coverLookupActions.js';
import { GalleryActions } from '../actions/galleryActions.js';
import { GalleryPage } from '../poms/galleryPage.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { coverPathForReference, coverReferenceForPath, coverReferenceFromUrl } from '../helpers/coverReferences.js';
import { createWatchedAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';
import { queryPersistedAlbumIdentity } from '../helpers/postgresAlbumIdentityHelpers.js';
import { measureInteractionToPaint } from '../helpers/performanceHelpers.js';
import { performanceTimingBudget } from '../helpers/timingBudget.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

const {
  cancelClear: CANCEL_CLEAR_TARGET,
  canonicalPersistence: COVER_LOOKUP_TARGET,
  manualProviderCover: MANUAL_PROVIDER_COVER,
  notificationActioned: NOTIFICATION_ACTIONED_TARGET,
  notificationActive: ACTIVE_COVER_LOOKUP_TARGET,
  notificationFailed: NOTIFICATION_FAILED_TARGET,
  notificationNoResult: SECOND_COVER_LOOKUP_TARGET,
  partialSave: PARTIAL_COVER_LOOKUP_TARGET,
  progressiveCandidates: PROGRESSIVE_CANDIDATE_TARGET,
  automaticCandidate: AUTOMATIC_CANDIDATE_TARGET,
  userOwnedImprovement: USER_OWNED_IMPROVEMENT_TARGET,
  providerStoragePolicy: PROVIDER_STORAGE_POLICY_TARGET,
} = COVER_LOOKUP_TEST_TARGETS;

// Set by a case that limits its rescans' cover lookup to its own album; always undone.
let coverPassScope = null;
test.afterEach(async () => {
  const scope = coverPassScope;
  coverPassScope = null;
  if (!scope) return;
  try {
    await scope.expectOnlyOwnedAlbumsSearched();
  } finally {
    await scope.restore();
  }
});

const COVER_LOOKUP_FILTERED_URL = `/albums?q=${encodeURIComponent(COVER_LOOKUP_TARGET.artist.toLowerCase())}&artist=${encodeURIComponent(COVER_LOOKUP_TARGET.artist)}&gallery_scope=all&category=main_library&category=hoard&category=new_arrivals`;
const COVER_LOOKUP_ALL_ARTISTS_URL = `/?surface=albums&all_artists=1&q=${encodeURIComponent(COVER_LOOKUP_TARGET.artist.toLowerCase())}&gallery_scope=all&category=main_library&category=hoard&category=new_arrivals`;
const SPLIT_FIXTURE = Object.freeze({
  artist: 'ДДТ',
  album: 'Студийные записи',
  splitAlbum: 'Студийные записи split release',
  year: '1999',
  filenames: ['14. Студийная запись 14.mp3', '15. Студийная запись 15.mp3', '16. Студийная запись 16.mp3'],
});
const USER_COVER_LINKED_FIELDS = [
  'remote_cover_url',
  'remote_cover_thumbnail_url',
  'remote_cover_source',
  'remote_cover_source_label',
  'remote_cover_album_url',
  'remote_cover_width',
  'remote_cover_height',
];
const ARTIST_CONJUNCTION_TARGET = Object.freeze({
  artist: 'Neal Morse & The Resonance',
  album: 'Cover Lookup Conjunction',
  year: '2006',
});

test('FTC-COVERS-032 current 1200px cover clears stale poor-quality alert', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  const modal = trackModalActions.trackModal;
  let currentCoverPath = '';
  let artwork = null;

  await stepLogger.step('Problematic Files does not list the album for poor art', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await utilityProblematicFilesActions.search(MANUAL_PROVIDER_COVER.album);
    await utilityProblematicFilesActions.waitForNoSearchResults(MANUAL_PROVIDER_COVER.album);
  });

  // The provider fixture album checked in Problematic Files is not a gallery album; Crack The Skye's cover.jpg is 7500px.
  await stepLogger.step('Album Details never shows the poor-art alert for a current cover of at least 1200px', async () => {
    await galleryActions.goto(COVER_LOOKUP_FILTERED_URL);
    await galleryActions.waitForGalleryReady();
    const cardCover = await galleryActions.waitForAlbumCoverReadyUnderHeading(
      COVER_LOOKUP_TARGET.artist,
      COVER_LOOKUP_TARGET.album,
    );
    currentCoverPath = await coverPathForReference(coverReferenceFromUrl(cardCover.productionSrc));
    expect(currentCoverPath).toBeTruthy();
    // Written before Album Details opens, which lists the album's local art; a later disk change reaches that
    // persisted listing only through a library scan or the watcher.
    artwork = await createUndersizedAlbumArtwork(currentCoverPath, randomUUID().replaceAll('-', ''), 400);
    const frames = await modal.startArtQualityAlertObservation();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(COVER_LOOKUP_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await coverLookupActions.readDisplayedImageEvidence(modal.detailedCoverImage, 'current Album Details cover');
    const samples = await modal.finishArtQualityAlertObservation(frames);
    expect(samples.filter(sample => sample.alert), JSON.stringify(samples)).toEqual([]);
    await expect(modal.artQualityAlert).toHaveCount(0);
    expect(await coverPathForReference(opened.album.cover_ref)).toBe(currentCoverPath);
  });

  await stepLogger.step('Choosing the bigger cover clears the alert in the still-open Album Details', async () => {
    try {
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalResultsReady();
      const poor = await coverLookupActions.selectLocalCoverByNameAndSave(path.basename(artwork.artworkPath));
      expect([poor.updatedAlbum?.local_cover_width, poor.updatedAlbum?.local_cover_height]).toEqual([400, 400]);
      await expect(modal.artQualityAlert).toBeVisible();
      await expect(modal.artQualityAlert).toContainText('Poor art quality');

      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalResultsReady();
      const frames = await modal.startArtQualityAlertObservation();
      // Saving the 400px picture replaced cover.jpg. Its original bytes are also Art/CD.JPG, so the save made no
      // cover-existing backup and the original picture is chosen as Art/CD.JPG.
      expect(poor.replacedCoverBackup).toBeNull();
      const restored = await coverLookupActions.selectLocalCoverByNameAndSave(path.join('Art', 'CD.JPG'));
      await coverLookupActions.readDisplayedImageEvidence(modal.detailedCoverImage, 'restored Album Details cover', {
        expectedCoverPath: restored.selectedCoverPath,
        expectedCoverRevision: restored.updatedAlbum?.cover_revision,
      });
      const samples = await modal.finishArtQualityAlertObservation(frames);
      const poorSrc = samples[0]?.coverSrc;
      const firstChanged = samples.findIndex(sample => sample.coverSrc !== poorSrc);
      expect(firstChanged, JSON.stringify(samples)).toBeGreaterThan(0);
      // The alert goes with the poor cover: no frame showing the chosen cover still shows it.
      expect(samples.slice(firstChanged).filter(sample => sample.alert), JSON.stringify(samples)).toEqual([]);
      await expect(modal.artQualityAlert).toHaveCount(0);
      await trackModalActions.close();
    } finally {
      await artwork.cleanup();
    }
  });
});

test('FTC-COVERS-024 manual composer preserves staged images and exclusive choices at narrow width', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  const lookup = coverLookupActions.coverLookup;
  const pickerName = 'album-haven-cloud-vinyl.png';
  const dropName = 'remote-preview-unavailable.png';
  const pickerPath = path.resolve('music_app', 'static', 'images', pickerName);
  const dropPath = path.resolve('music_app', 'static', 'images', dropName);
  const fixtureCover = findFixtureCoverBySubtitle(Object.values(MANUAL_PROVIDER_COVER).join(' - '));
  expect(fixtureCover).not.toBeNull();
  const albumUrl = new URL(buildFixtureManualUrls(fixtureCover)[0]);
  const imageUrl = new URL(`/covers/${encodeURIComponent(fixtureCover.assetId)}`, albumUrl).href;
  const missingUrl = new URL('/manual/missing-composer-cover', albumUrl).href;

  await stepLogger.step('Open the isolated album and stage images through the picker and native file drop', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(USER_OWNED_IMPROVEMENT_TARGET))
      .toEqual(USER_OWNED_IMPROVEMENT_TARGET);
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    await expect(lookup.manualExtractButton).toBeDisabled();
    await expect(lookup.savedRemoteCoverCard).toHaveClass(/\bis-active\b/);
    await coverLookupActions.chooseComposerImages([pickerPath]);
    await expect(lookup.pendingAttachmentByName(pickerName)).toBeVisible();
    await coverLookupActions.dropComposerImage(dropPath);
    await expect(lookup.pendingAttachmentByName(dropName)).toBeVisible();
    await expect(lookup.pendingAttachments).toHaveCount(2);
    await expect(lookup.stagedCoverCards).toHaveCount(0);
    await coverLookupActions.removePendingComposerImage(dropName);
    await expect(lookup.pendingAttachments).toHaveCount(1);
    await expect(lookup.pendingAttachmentByName(pickerName)).toBeVisible();
  });

  await stepLogger.step('Copy artwork on the external fixture page and paste it through the native browser clipboard', async () => {
    await coverLookupActions.pasteComposerImageFromProvider(fixtureCover.assetId);
    await expect(lookup.pendingAttachmentByName('image.png')).toBeVisible();
    await expect(lookup.pendingAttachmentByName(pickerName)).toBeVisible();
    await expect(lookup.pendingAttachments).toHaveCount(2);
    await expect(lookup.manualUrlInput).toHaveValue('');
  });

  await stepLogger.step('Retain the valid image and pasted URL when remote extraction fails', async () => {
    await coverLookupActions.pasteManualUrl(missingUrl);
    await expect(lookup.manualExtractButton).toBeEnabled();
    await expect(lookup.manualExtractButton).toHaveAttribute('aria-disabled', 'false');
    const failed = await coverLookupActions.extractComposerLinks();
    expect(failed.status).toBe(400);
    expect(failed.payload.ok).toBe(false);
    expect(failed.payload.error).toBe('No usable cover art could be extracted from those links');
    await expect(lookup.manualStatus).toHaveText("Couldn't extract images.");
    await expect(lookup.manualStatus).toHaveAttribute('role', 'alert');
    await expect(lookup.manualUrlInput).toHaveValue(missingUrl);
    await expect(lookup.manualExtractButton).toBeEnabled();
    await expect(lookup.findBetterButton).toBeEnabled();
    await expect(lookup.stagedCoverCardByName(pickerName)).toBeVisible();
    await expect(lookup.stagedCoverCardByName('image.png')).toBeVisible();
    await expect(lookup.pendingAttachments).toHaveCount(0);
    await coverLookupActions.selectOnlyCover(lookup.stagedCoverCardByName('image.png'));
    await coverLookupActions.removeExtractedComposerImage('image.png');
    await coverLookupActions.selectOnlyCover(lookup.stagedCoverCardByName(pickerName));
  });

  await stepLogger.step('Hide manual composition on mobile, then extract on desktop without losing the staged choice', async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(lookup.manualUrlInput).toBeVisible();
    await expect(lookup.manualExtractButton).toBeVisible();
    await expect(lookup.manualDropZone).toBeVisible();
    await coverLookupActions.pasteManualUrl(imageUrl);
    await coverLookupActions.expectComposerFitsViewport();
    const mobileExtracted = await coverLookupActions.extractComposerLinks();
    expect(mobileExtracted.status).toBe(200);
    expect(mobileExtracted.payload.ok).toBe(true);
    await expect(lookup.stagedCoverCardByName(pickerName)).toHaveClass(/\bis-active\b/);
    await page.setViewportSize({ width: 1280, height: 844 });
    await expect(lookup.manualUrlInput).toBeVisible();
    await coverLookupActions.pasteManualUrl(imageUrl);
    await coverLookupActions.expectComposerFitsViewport();
    const extracted = await coverLookupActions.extractComposerLinks();
    expect(extracted.status).toBe(200);
    expect(extracted.payload.ok).toBe(true);
    await expect(lookup.manualUrlInput).toHaveValue('');
    await expect(lookup.stagedCoverCardByName(pickerName)).toHaveClass(/\bis-active\b/);
    await expect(lookup.selectedCoverCards).toHaveCount(1);
    await expect(lookup.remoteCoverCards).toHaveCount(1);
    // The card shows the proxy's 480 px preview of this fixture (cbfabb331); the original keeps its bytes.
    const preview = await coverLookupActions.readDisplayedImageEvidence(lookup.firstRemoteMatchImage, 'extensionless direct image');
    const previewUrl = new URL(preview.src);
    expect(previewUrl.searchParams.get('url')).toBe(imageUrl);
    expect(previewUrl.searchParams.get('size')).toBe('480');
    expect([preview.naturalWidth, preview.naturalHeight]).toEqual([480, 480]);
    const original = await coverLookupActions.readRemoteCardOriginalEvidence(
      lookup.firstRemoteCoverCard, 'extensionless direct image',
    );
    const originalUrl = new URL(original.src);
    expect(originalUrl.searchParams.get('url')).toBe(imageUrl);
    expect(originalUrl.searchParams.has('size')).toBe(false);
    expect([original.naturalWidth, original.naturalHeight]).toEqual([fixtureCover.width, fixtureCover.height]);
    expect(original.sha256).toBe(fixtureCover.sha256.toUpperCase());
    await trackModalActions.closeCoverLightbox();
    // Viewing the original selects nothing: the staged choice is still the only one.
    await expect(lookup.stagedCoverCardByName(pickerName)).toHaveClass(/\bis-active\b/);
    await expect(lookup.selectedCoverCards).toHaveCount(1);
  });

  await stepLogger.step('Keep exactly one local, remote, or staged cover selected and remove the staged image', async () => {
    await coverLookupActions.selectOnlyCover(lookup.firstRemoteCoverCard);
    const selectedLocalCover = lookup.localCoverCards.first();
    await lookup.localCoverActionWithin(selectedLocalCover).click();
    await expect(selectedLocalCover).toHaveClass(/\bis-active\b/);
    await expect(lookup.selectedCoverCards).toHaveCount(1);
    await expect(lookup.saveRemoteButton).toBeEnabled();
    await coverLookupActions.selectOnlyCover(lookup.stagedCoverCardByName(pickerName));
    await coverLookupActions.removeExtractedComposerImage(pickerName);
    await expect(lookup.stagedCoverCards).toHaveCount(0);
    await expect(lookup.saveRemoteButton).toBeDisabled();
    await expect(lookup.remoteCoverCards).toHaveCount(1);
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
});

// The LOCAL-order observer records the page's opaque references; assertions name the fixture files.
async function resolveObservedCoverPaths(samples) {
  const references = [...new Set(samples.flatMap((sample) => sample.paths))];
  const paths = new Map(await Promise.all(
    references.map(async (reference) => [reference, await coverPathForReference(reference)]),
  ));
  return samples.map((sample) => ({ ...sample, paths: sample.paths.map((reference) => paths.get(reference)) }));
}

// Owner (2026-11-15 handoff): after a pasted save, Fixture 09 lists its earlier cover.png, the replaced cover.jpg
// kept as cover-existing-1.jpg, and the new cover.jpg, selected, in this order on every reopen.
const PASTED_SAVE_LOCAL_ORDER = Object.freeze(['cover.png', 'cover-existing-1.jpg', 'cover.jpg']);

test('FTC-COVERS-028 pasted cover revision reconciles album details, gallery, and mobile caches', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  trackModalActions,
}) => {
  // Six owner flows in one case: the default 4-minute budget ends before the delete/fallback step.
  test.setTimeout(480_000);
  const lookup = coverLookupActions.coverLookup;
  const mobileLayout = new MobileLayoutPage(page);
  const pickerName = 'album-haven-cloud-vinyl.png';
  const pickerPath = path.resolve('music_app', 'static', 'images', pickerName);
  const expectedCover = findFixtureCoverBySubtitle(Object.values(MANUAL_PROVIDER_COVER).join(' - '));
  expect(expectedCover).not.toBeNull();
  let previousSelectedIdentity = '';
  let previousDistinctLocalCover = null;
  let savedCoverPath = '';
  let savedCoverRevision = '';
  let savedPreviewHash = '';

  await stepLogger.step('Save a staged image through the visible Cover Lookup controls', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(USER_OWNED_IMPROVEMENT_TARGET))
      .toEqual(USER_OWNED_IMPROVEMENT_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    await coverLookupActions.enterManualUrls(buildFixtureManualUrls(expectedCover));
    await coverLookupActions.startSearch();
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatus(
      USER_OWNED_IMPROVEMENT_TARGET.album,
      /^[1-9]\d* covers? found$/,
    );
    await coverLookupActions.openTask(USER_OWNED_IMPROVEMENT_TARGET.album);
    await coverLookupActions.waitForModalResultsReady();
    await lookup.albumDetailsLink.click();
    await expect(lookup.modal).toBeHidden();
    await expect(lookup.drawer).toBeVisible();
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    await expect(lookup.selectedCoverCards).toHaveCount(1);
    const previousSelectedCard = lookup.selectedCoverCards.first();
    const previousSelectedImage = lookup.localCoverImageWithin(previousSelectedCard);
    const previousSelectedSource = String(
      await previousSelectedImage.getAttribute('data-production-cover-src')
      || await previousSelectedImage.getAttribute('src')
      // The fixture's saved remote cover is unreachable by design; a failed image drops its src,
      // so fall back to the card's own preview address, which names the same cover.
      || await previousSelectedCard.getAttribute('data-cover-preview-src')
      || '',
    ).trim();
    previousSelectedIdentity = previousSelectedSource
      ? new URL(previousSelectedSource, page.url()).toString()
      : '';
    expect(previousSelectedIdentity).not.toBe('');
    const previousDistinctLocalCard = lookup.inactiveLocalCoverCards.first();
    await expect(previousDistinctLocalCard).toBeVisible();
    previousDistinctLocalCover = await coverLookupActions.readLocalCoverCardEvidence(
      previousDistinctLocalCard,
      'previous distinct local cover',
    );
    expect(previousDistinctLocalCover.isActive).toBe(false);
    const beforeSave = await coverLookupActions.readLocalSectionCoverCandidates();
    expect(beforeSave.map(card => card.name).sort()).toEqual(['cover.jpg', 'cover.png']);
    const replacedCoverBytes = beforeSave.find(card => card.name === 'cover.jpg').image.sha256;
    await coverLookupActions.chooseComposerImages([pickerPath]);
    await expect(lookup.pendingAttachmentByName(pickerName)).toBeVisible();
    await lookup.manualExtractButton.click();
    const stagedCover = lookup.stagedCoverCardByName(pickerName);
    await expect(stagedCover).toBeVisible();
    const stagedCoverEvidence = await coverLookupActions.readDisplayedImageEvidence(
      lookup.localCoverImageWithin(stagedCover),
      'staged pasted cover',
    );
    await expect(lookup.taskCardByTitle(USER_OWNED_IMPROVEMENT_TARGET.album)).not.toContainText('Art chosen');
    await coverLookupActions.selectOnlyCover(stagedCover);
    await expect(lookup.taskCardByTitle(USER_OWNED_IMPROVEMENT_TARGET.album)).not.toContainText('Art chosen');

    const otherArtGallery = lookup.otherArtGallery;

    const saveRequestPromise = page.waitForRequest((request) => (
      request.method() === 'POST'
      && new URL(request.url()).pathname === '/utilities/cover-lookup/pasted-image-save'
    ));
    const saveResponsePromise = page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/pasted-image-save'
    ));
    // Hold the real write so the first reopen happens before the save lands (owner, 2026-11-15).
    await setPastedCoverSaveHeld(test.info(), true);
    const taskStatusFrames = await lookup.startTaskStatusObservation(USER_OWNED_IMPROVEMENT_TARGET.album);
    await lookup.saveRemoteButton.click();
    await saveRequestPromise;
    await expect(lookup.drawer).toBeVisible();
    const firstReopenOrderObservation = await lookup.startLocalCoverOrderObservation();
    await trackModalActions.openCoverLookup();
    await expect(lookup.modal).toBeVisible();
    const immediateLocalCard = lookup.activeLocalCoverCard;
    await expect(immediateLocalCard).toHaveClass(/\bis-active\b/);
    await expect(lookup.selectedCoverCards).toHaveCount(1);
    await expect(otherArtGallery.getByText(pickerName, { exact: true })).toHaveCount(0);
    const immediateLocalEvidence = await coverLookupActions.readDisplayedImageEvidence(
      lookup.localCoverImageWithin(immediateLocalCard),
      'immediate reopened pasted LOCAL cover',
    );
    // Owner (2026-11-15): the temporary card is replaced in place by the saved file as soon as it exists,
    // so the reopened card shows either the pasted bytes or the stored cover.jpg (checked after the response).
    expect(immediateLocalEvidence.src).not.toBe(previousSelectedIdentity);
    const firstReopenOrders = await lookup.finishLocalCoverOrderObservation(firstReopenOrderObservation);
    expect(firstReopenOrders.length).toBeGreaterThan(0);
    for (const sample of firstReopenOrders) {
      expect(new Set(sample.paths).size).toBe(sample.paths.length);
      expect(sample.activeIndexes).toEqual([sample.paths.length - 1]);
    }
    coverLookupActions.expectLocalFramesShowOnly(firstReopenOrders, PASTED_SAVE_LOCAL_ORDER, 'first reopen, before the save lands');
    const immediateDeleteButtons = lookup.localCoverDeleteButtons;
    await expect(immediateDeleteButtons).toHaveCount(await lookup.localCoverCards.count());
    for (let index = 0; index < await immediateDeleteButtons.count(); index += 1) {
      await expect(immediateDeleteButtons.nth(index)).toBeEnabled();
    }
    await coverLookupActions.selectLocalCoverBySourcePath(previousDistinctLocalCover.sourcePath);
    await expect(lookup.saveRemoteButton).toBeEnabled();
    await coverLookupActions.closeModal();

    // Owner (UI-029, ART-CHOSEN-AFTER-ACCEPT): "Art chosen" appears only once the save is accepted.
    const heldStatusFrames = await lookup.finishFrameObservation(taskStatusFrames);
    expect(heldStatusFrames.length).toBeGreaterThan(0);
    expect(heldStatusFrames.filter(status => /Art chosen/.test(status)),
      'no frame between Save and the accepted save says Art chosen').toEqual([]);
    await setPastedCoverSaveHeld(test.info(), false);
    const saveResponse = await saveResponsePromise;
    const payload = await saveResponse.json();
    expect(saveResponse.status()).toBe(200);
    expect(payload.ok).toBe(true);
    expect(Array.isArray(payload.notification_action_taken_task_ids)).toBe(true);
    expect(payload.notification_action_taken_task_ids.length).toBeGreaterThan(0);
    savedCoverPath = await coverPathForReference(payload.selected_cover_ref);
    savedCoverRevision = String(payload.cover_revision || '').trim();
    expect(savedCoverPath).toMatch(/[\\/]cover\.jpg$/i);
    expect(savedCoverRevision).toMatch(/^[a-f0-9]{64}$/i);
    expect(await coverPathForReference(payload.updated_album?.cover_ref)).toBe(savedCoverPath);
    expect(payload.updated_album?.cover_revision).toBe(savedCoverRevision);
    expect([stagedCoverEvidence.sha256, savedCoverRevision.toUpperCase()],
      'the reopened pasted card shows the pasted picture or its stored file')
      .toContain(immediateLocalEvidence.sha256);

    const secondReopenOrderObservation = await lookup.startLocalCoverOrderObservation();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const secondReopenOrders = await lookup.finishLocalCoverOrderObservation(secondReopenOrderObservation);
    const authoritativeLocalCard = lookup.activeLocalCoverCard;
    await expect(authoritativeLocalCard).toHaveClass(/\bis-active\b/);
    await expect(authoritativeLocalCard).toContainText('cover.jpg');
    await expect(lookup.selectedCoverCards).toHaveCount(1);
    await expect(otherArtGallery.getByText('cover.jpg', { exact: true })).toHaveCount(0);
    const authoritativeLocalEvidence = await coverLookupActions.readDisplayedImageEvidence(
      lookup.localCoverImageWithin(authoritativeLocalCard),
      'authoritative reopened pasted LOCAL cover',
      {
        expectedCoverPath: savedCoverPath,
        expectedCoverRevision: savedCoverRevision,
      },
    );
    expect(authoritativeLocalEvidence.sha256).toBe(savedCoverRevision.toUpperCase());
    const authoritativeCandidates = await coverLookupActions.readLocalCoverCandidates();
    expect(authoritativeCandidates.filter((candidate) => (
      candidate.image.sha256 === authoritativeLocalEvidence.sha256
    ))).toHaveLength(1);
    expect(authoritativeCandidates.map((candidate) => candidate.name)).not.toContain(pickerName);
    const authoritativePaths = authoritativeCandidates.map(candidate => candidate.sourcePath);
    expect(secondReopenOrders.length).toBeGreaterThan(0);
    for (const sample of await resolveObservedCoverPaths(secondReopenOrders)) {
      expect(sample.paths).toEqual(authoritativePaths);
      expect(sample.activeIndexes).toEqual([sample.paths.length - 1]);
    }
    coverLookupActions.expectLocalFramesShowOnly(secondReopenOrders, PASTED_SAVE_LOCAL_ORDER, 'second reopen, after the save lands');
    // The earlier covers plus exactly one new card: the replaced cover.jpg is kept once, as its backup.
    expect(authoritativeCandidates.map(candidate => candidate.name)).toEqual(PASTED_SAVE_LOCAL_ORDER);
    expect(authoritativeCandidates).toHaveLength(beforeSave.length + 1);
    for (const earlier of beforeSave) {
      expect(authoritativeCandidates.filter(candidate => candidate.image.sha256 === earlier.image.sha256),
        `${earlier.name} is listed exactly once`).toHaveLength(1);
    }
    expect(authoritativeCandidates.find(candidate => candidate.name === 'cover-existing-1.jpg')?.image.sha256)
      .toBe(replacedCoverBytes);
    await coverLookupActions.closeModal();
    await expect(lookup.modal).toBeHidden();

    // Owner (UI-2): a reopen after waiting shows the same cards; nothing appears late or moves.
    await page.waitForTimeout(5000);
    const thirdReopenOrderObservation = await lookup.startLocalCoverOrderObservation();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const thirdReopenOrders = await lookup.finishLocalCoverOrderObservation(thirdReopenOrderObservation);
    coverLookupActions.expectLocalFramesShowOnly(thirdReopenOrders, PASTED_SAVE_LOCAL_ORDER, 'third reopen, after waiting');
    for (const sample of await resolveObservedCoverPaths(thirdReopenOrders)) {
      expect(sample.paths).toEqual(authoritativePaths);
    }
    await coverLookupActions.closeModal();
    await expect(lookup.modal).toBeHidden();
    // The notification must update while Album Details remains open.
    await expect(trackModalActions.trackModal.detailedCoverImage).toBeVisible();
    await expect(lookup.drawer).toBeVisible();
    await expect(lookup.taskCoverByTitle(USER_OWNED_IMPROVEMENT_TARGET.album))
      .toHaveAttribute('data-gallery-cover-src', new RegExp(savedCoverRevision));
    await coverLookupActions.waitForTaskCoverDecoded(USER_OWNED_IMPROVEMENT_TARGET.album);
    await trackModalActions.close();
    await coverLookupActions.closeDrawer();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatus(
      USER_OWNED_IMPROVEMENT_TARGET.album,
      'Art chosen',
    );
    await coverLookupActions.closeDrawer();
    expect(await galleryActions.selectAlbumDetailsByIdentity(USER_OWNED_IMPROVEMENT_TARGET))
      .toEqual(USER_OWNED_IMPROVEMENT_TARGET);
  });

  await stepLogger.step('Use one saved revision for Album Details and full-size artwork', async () => {
    await trackModalActions.waitForLoadedSummary();
    const detailCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'pasted Album Details cover',
      {
        expectedCoverPath: savedCoverPath,
        expectedCoverRevision: savedCoverRevision,
      },
    );
    savedPreviewHash = detailCover.sha256;
    const fullSizeCover = await coverLookupActions.readFullSizeCoverEvidence({
      coverPath: savedCoverPath,
      coverRevision: savedCoverRevision,
      label: 'pasted authoritative cover',
    });
    expect(fullSizeCover.sha256).toBe(savedCoverRevision.toUpperCase());
  });

  await stepLogger.step('Keep Album Details and the gallery card reconciled at mobile width', async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    const mobileDetailCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'mobile pasted Album Details cover',
      {
        expectedCoverPath: savedCoverPath,
        expectedCoverRevision: savedCoverRevision,
      },
    );
    expect(mobileDetailCover.sha256).toBe(savedPreviewHash);
    await trackModalActions.backFromMobilePage();
    await mobileLayout.libraryButton.click();
    await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'false');
    await mobileLayout.allArtists.click();
    await expect(mobileLayout.home).toBeHidden();
    await galleryActions.waitForGalleryReady();
    await galleryActions.scrollToAlbumUnderHeading(
      USER_OWNED_IMPROVEMENT_TARGET.artist,
      USER_OWNED_IMPROVEMENT_TARGET.album,
    );
    const cardCover = await coverLookupActions.readDisplayedImageEvidence(
      galleryActions.albumCoverByName(USER_OWNED_IMPROVEMENT_TARGET.album),
      'mobile pasted gallery cover',
      {
        expectedCoverPath: savedCoverPath,
        expectedCoverRevision: savedCoverRevision,
      },
    );
    expect(cardCover.sha256).toBe(savedPreviewHash);
  });

  await stepLogger.step('Reload the mobile gallery without reviving the prior cached cover', async () => {
    await page.reload({ waitUntil: 'domcontentloaded' });
    await galleryActions.waitForGalleryReady();
    await galleryActions.scrollToAlbumUnderHeading(
      USER_OWNED_IMPROVEMENT_TARGET.artist,
      USER_OWNED_IMPROVEMENT_TARGET.album,
    );
    const reloadedCardCover = await coverLookupActions.readDisplayedImageEvidence(
      galleryActions.albumCoverByName(USER_OWNED_IMPROVEMENT_TARGET.album),
      'reloaded mobile pasted gallery cover',
      {
        expectedCoverPath: savedCoverPath,
        expectedCoverRevision: savedCoverRevision,
      },
    );
    expect(reloadedCardCover.sha256).toBe(savedPreviewHash);
  });
  await stepLogger.step('Reopen, select the previous distinct image, and retain the replacement too', async () => {
    expect(await galleryActions.selectAlbumDetailsByIdentity(USER_OWNED_IMPROVEMENT_TARGET))
      .toEqual(USER_OWNED_IMPROVEMENT_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const candidates = await coverLookupActions.readLocalCoverCandidates();
    const previous = candidates.find(
      candidate => candidate.image.sha256 === previousDistinctLocalCover.image.sha256,
    );
    expect(previous).toBeTruthy();
    expect(previous.isActive).toBe(false);
    await coverLookupActions.selectLocalCoverByNameAndSave(previous.name);
    await expect(lookup.modal).toBeHidden();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const reopened = await coverLookupActions.readLocalCoverCandidates();
    expect(reopened.find(candidate => candidate.isActive)?.image.sha256)
      .toBe(previousDistinctLocalCover.image.sha256);
    const replacement = reopened.find(candidate => candidate.image.sha256 === savedPreviewHash);
    expect(replacement).toBeTruthy();
    expect(replacement.isActive).toBe(false);
    await coverLookupActions.selectLocalCoverByNameAndSave(replacement.name);
    await expect(lookup.modal).toBeHidden();
  });

  // Owner, 2026-11-15 (sandbox2): a slow, non-square pasted image showed twice (cover.jpg and image.png),
  // deleting it did nothing on disk, Album Details and the gallery kept it, and the fallback card loaded forever.
  await stepLogger.step('A slow non-square paste is one cover.jpg card at once; deleting it falls back everywhere', async () => {
    const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex').toUpperCase();
    const pastedSize = /^547\s*[x×]\s*365$/;
    const imagePath = path.join(test.info().outputPath('owner-paste'), 'image.png');
    await writeNonSquarePastedImage(imagePath);
    const assertOnePastedCover = (cards, stage) => {
      expect(cards.map(card => card.name), stage).not.toContain('image.png');
      expect(new Set(cards.map(card => card.sourcePath)).size,
        `${stage}: ${JSON.stringify(cards.map(card => [card.name, card.sourcePath, card.resolution, card.isActive]))}`)
        .toBe(cards.length);
      const pasted = cards.filter(card => pastedSize.test(card.resolution));
      expect(pasted.map(card => card.name), stage).toEqual(['cover.jpg']);
      expect(cards.filter(card => card.isActive).map(card => card.name), stage).toEqual(['cover.jpg']);
      return pasted[0];
    };
    const otherArtNames = () => lookup.otherArtItems.allInnerTexts();

    await page.setViewportSize(test.info().project.use.viewport || { width: 1440, height: 900 });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(USER_OWNED_IMPROVEMENT_TARGET))
      .toEqual(USER_OWNED_IMPROVEMENT_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const before = await coverLookupActions.readLocalSectionCoverCandidates();
    const priorActive = before.find(card => card.isActive);
    expect(priorActive).toBeTruthy();

    // Sandbox2 saves slowly: hold the real save on the server so the reopen happens before it lands.
    await setPastedCoverSaveHeld(test.info(), true);
    const releaseSave = () => setPastedCoverSaveHeld(test.info(), false);
    await coverLookupActions.chooseComposerImages([imagePath]);
    await lookup.manualExtractButton.click();
    const staged = lookup.stagedCoverCardByName('image.png');
    await expect(staged).toBeVisible();
    await coverLookupActions.selectOnlyCover(staged);
    const saveResponse = page.waitForResponse(response => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/pasted-image-save'
    ));
    await lookup.saveRemoteButton.click();
    await expect(lookup.modal).toBeHidden();

    // Owner: every frame from Save until after the real write shows the same cards, names and order.
    const saveFrames = await lookup.startLocalCoverOrderObservation();
    await trackModalActions.openCoverLookup();
    await expect(lookup.modal).toBeVisible();
    const pendingCards = await coverLookupActions.readLocalSectionCoverCandidates();
    assertOnePastedCover(pendingCards, 'reopened before the save is acknowledged');
    expect(pendingCards.some(card => card.image.sha256 === priorActive.image.sha256 && card.name !== 'cover.jpg'),
      'the replaced cover keeps a card under its backup name').toBe(true);
    expect(await otherArtNames()).not.toContain('image.png');
    await coverLookupActions.closeModal();

    await releaseSave();
    const saved = await (await saveResponse).json();
    expect(saved.ok).toBe(true);
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const savedCards = await coverLookupActions.readLocalSectionCoverCandidates();
    const savedPasted = assertOnePastedCover(savedCards, 'reopened after the save');
    expect(savedPasted.sourcePath).toBe(await coverPathForReference(saved.selected_cover_ref));
    expect(savedCards.map(card => card.name), 'nothing moves or is renamed once the save lands')
      .toEqual(pendingCards.map(card => card.name));
    const savedPaths = savedCards.map(card => card.sourcePath);
    const pastedIndex = savedPaths.indexOf(savedPasted.sourcePath);
    const frames = await resolveObservedCoverPaths(await lookup.finishLocalCoverOrderObservation(saveFrames));
    expect(frames.length).toBeGreaterThan(0);
    for (const frame of frames) {
      expect(frame.paths, 'every rendered frame shows the final cards in the final order').toEqual(savedPaths);
      expect(frame.activeIndexes, 'every rendered frame selects only the pasted cover').toEqual([pastedIndex]);
    }

    const deleteFrames = await lookup.startLocalCoverOrderObservation();
    const { payload: deleted } = await coverLookupActions.deleteLocalCoverBySourcePath(savedPasted.sourcePath);
    // Every remaining card must finish loading: reading candidates waits for each decoded image.
    const afterDelete = await coverLookupActions.readLocalSectionCoverCandidates();
    const remainingPaths = savedPaths.filter(sourcePath => sourcePath !== savedPasted.sourcePath);
    for (const frame of await resolveObservedCoverPaths(
      await lookup.finishLocalCoverOrderObservation(deleteFrames),
    )) {
      expect([JSON.stringify(savedPaths), JSON.stringify(remainingPaths)],
        'a delete only ever removes the deleted card').toContain(JSON.stringify(frame.paths));
      expect(frame.activeIndexes, 'one selected card in every frame').toHaveLength(1);
    }
    expect(afterDelete.map(card => card.sourcePath), 'only the deleted card leaves the gallery')
      .toEqual(savedCards.map(card => card.sourcePath).filter(sourcePath => sourcePath !== savedPasted.sourcePath));
    expect(afterDelete.filter(card => pastedSize.test(card.resolution))).toHaveLength(0);
    const fallback = afterDelete.find(card => card.isActive);
    expect(fallback?.sourcePath, 'the first remaining cover becomes the selection').toBe(afterDelete[0]?.sourcePath);
    const fallbackBytes = sha256(fs.readFileSync(fallback.sourcePath));

    await coverLookupActions.closeModal();
    const deletedAlbum = deleted.updated_album || (deleted.updated_albums || [])[0];
    const deletedAlbumCoverPath = await coverPathForReference(deletedAlbum?.cover_ref);
    expect(deletedAlbumCoverPath).toBeTruthy();
    const fallbackFullSize = await coverLookupActions.readFullSizeCoverEvidence({
      coverPath: deletedAlbumCoverPath,
      coverRevision: deletedAlbum.cover_revision,
      label: 'fallback cover after delete',
    });
    expect(fallbackFullSize.sha256).toBe(fallbackBytes);
    await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'Album Details cover after delete',
      { expectedCoverPath: deletedAlbumCoverPath, expectedCoverRevision: deletedAlbum.cover_revision },
    );
    await trackModalActions.close();
    await galleryActions.scrollToAlbumUnderHeading(
      USER_OWNED_IMPROVEMENT_TARGET.artist,
      USER_OWNED_IMPROVEMENT_TARGET.album,
    );
    await coverLookupActions.readDisplayedImageEvidence(
      galleryActions.albumCoverByName(USER_OWNED_IMPROVEMENT_TARGET.album),
      'gallery card cover after delete',
      { expectedCoverPath: deletedAlbumCoverPath, expectedCoverRevision: deletedAlbum.cover_revision },
    );

    expect(await galleryActions.selectAlbumDetailsByIdentity(USER_OWNED_IMPROVEMENT_TARGET))
      .toEqual(USER_OWNED_IMPROVEMENT_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const reopened = await coverLookupActions.readLocalSectionCoverCandidates();
    expect(reopened.map(card => card.sourcePath)).toEqual(afterDelete.map(card => card.sourcePath));
    expect(reopened.find(card => card.isActive)?.sourcePath).toBe(fallback.sourcePath);
    await expect(lookup.deleteFailureAlerts).toHaveCount(0);
  });

  // Owner, 2026-11-15: most problems happen right after Save, before the write lands. Deleting the pasted
  // cover in that window must work at once and stay deleted once the save completes.
  await stepLogger.step('Deleting a pasted cover before its save lands removes it at once and for good', async () => {
    const pastedSize = /^547\s*[x×]\s*365$/;
    const imagePath = path.join(test.info().outputPath('owner-paste'), 'image.png');
    const before = await coverLookupActions.readLocalSectionCoverCandidates();
    const beforePaths = before.map(card => card.sourcePath);
    await setPastedCoverSaveHeld(test.info(), true);
    const releaseSave = () => setPastedCoverSaveHeld(test.info(), false);
    await coverLookupActions.chooseComposerImages([imagePath]);
    await lookup.manualExtractButton.click();
    const staged = lookup.stagedCoverCardByName('image.png');
    await expect(staged).toBeVisible();
    await coverLookupActions.selectOnlyCover(staged);
    const saveResponse = page.waitForResponse(response => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/pasted-image-save'
    ));
    await lookup.saveRemoteButton.click();
    await expect(lookup.modal).toBeHidden();
    await trackModalActions.openCoverLookup();
    await expect(lookup.modal).toBeVisible();
    const pendingCards = await coverLookupActions.readLocalSectionCoverCandidates();
    const pasted = pendingCards.filter(card => pastedSize.test(card.resolution));
    expect(pasted.map(card => card.name)).toEqual(['cover.jpg']);

    const deleteResponse = page.waitForResponse(response => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/local-delete'
    ), { timeout: 60_000 });
    // parity-check: allow-read-only-measurement-evaluate -- find the rendered card index for the pasted cover reference
    const card = await lookup.localCoverCards.evaluateAll((cards, reference) => cards.findIndex(
      item => item.getAttribute('data-select-local-cover') === reference,
    ), await coverReferenceForPath(pasted[0].sourcePath));
    expect(card).toBeGreaterThanOrEqual(0);
    await lookup.localCoverDeleteWithin(lookup.localCoverCards.nth(card)).click();
    await expect(lookup.deleteConfirm).toBeVisible();
    await lookup.deleteConfirmButton.click();
    await expect(lookup.deleteConfirm).toBeHidden();
    // Immediately, while the save is still unacknowledged: the card is gone and the previous cards stay put.
    await expect.poll(async () => (await coverLookupActions.readLocalSectionCoverCandidates())
      .filter(item => pastedSize.test(item.resolution)).length, { timeout: 5_000 }).toBe(0);
    const immediately = await coverLookupActions.readLocalSectionCoverCandidates();
    expect(immediately.map(item => item.sourcePath).sort()).toEqual(beforePaths.slice().sort());
    expect(immediately.filter(item => item.isActive)).toHaveLength(1);

    await releaseSave();
    expect((await (await saveResponse).json()).ok).toBe(true);
    expect((await (await deleteResponse).json()).ok).toBe(true);
    const settled = await coverLookupActions.readLocalSectionCoverCandidates();
    expect(settled.filter(item => pastedSize.test(item.resolution)), 'the deleted paste never comes back').toHaveLength(0);
    expect(settled.map(item => item.name)).toEqual(immediately.map(item => item.name));
    await coverLookupActions.closeModal();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const reopened = await coverLookupActions.readLocalSectionCoverCandidates();
    expect(reopened.filter(item => pastedSize.test(item.resolution))).toHaveLength(0);
    expect(reopened.map(item => item.name)).toEqual(immediately.map(item => item.name));
    await expect(lookup.deleteFailureAlerts).toHaveCount(0);
  });

  // A paste save that fails after its pending cover.jpg card was deleted: the delete is sent once the save has
  // failed, the server finds no cover.jpg (404), and neither the failed paste nor a delete error comes back.
  await stepLogger.step('Deleting a pasted cover whose save then fails keeps it deleted, with no delete error', async () => {
    const pastedSize = /^547\s*[x×]\s*365$/;
    const imagePath = path.join(test.info().outputPath('owner-paste'), 'image.png');
    const before = await coverLookupActions.readLocalSectionCoverCandidates();
    const beforePaths = before.map(card => card.sourcePath);
    expect(before.map(card => card.name)).not.toContain('cover.jpg');
    await setPastedCoverSaveHeld(test.info(), true);
    await coverLookupActions.chooseComposerImages([imagePath]);
    await lookup.manualExtractButton.click();
    const staged = lookup.stagedCoverCardByName('image.png');
    await expect(staged).toBeVisible();
    await coverLookupActions.selectOnlyCover(staged);
    const saveResponse = page.waitForResponse(response => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/pasted-image-save'
    ));
    await lookup.saveRemoteButton.click();
    await expect(lookup.modal).toBeHidden();
    await trackModalActions.openCoverLookup();
    await expect(lookup.modal).toBeVisible();
    const pendingCards = await coverLookupActions.readLocalSectionCoverCandidates();
    const pasted = pendingCards.filter(card => pastedSize.test(card.resolution));
    expect(pasted.map(card => card.name)).toEqual(['cover.jpg']);

    const deleteResponse = page.waitForResponse(response => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/local-delete'
    ), { timeout: 60_000 });
    // parity-check: allow-read-only-measurement-evaluate -- find the rendered card index for the pasted cover reference
    const card = await lookup.localCoverCards.evaluateAll((cards, reference) => cards.findIndex(
      item => item.getAttribute('data-select-local-cover') === reference,
    ), await coverReferenceForPath(pasted[0].sourcePath));
    expect(card).toBeGreaterThanOrEqual(0);
    await lookup.localCoverDeleteWithin(lookup.localCoverCards.nth(card)).click();
    await expect(lookup.deleteConfirm).toBeVisible();
    await lookup.deleteConfirmButton.click();
    await expect(lookup.deleteConfirm).toBeHidden();
    await expect.poll(async () => (await coverLookupActions.readLocalSectionCoverCandidates())
      .filter(item => pastedSize.test(item.resolution)).length, { timeout: 5_000 }).toBe(0);

    const frames = await lookup.startLocalCoverOrderObservation();
    await failHeldPastedCoverSave(test.info());
    expect((await saveResponse).status()).toBe(500);
    // The save's own answer to a failed cover.jpg write; it names no path or server detail.
    await expect(lookup.errorToasts.filter({ hasText: 'Pasted cover art could not be saved. Try again.' })).toBeVisible();
    const deleted = await deleteResponse;
    expect(deleted.status(), 'the failed save wrote no cover.jpg').toBe(404);
    // The delete is this opening's own mutation: its controls come back once its answer is applied.
    await expect(lookup.localCoverDeleteButtons.first()).toBeEnabled();
    await expect(lookup.deleteFailureAlerts, 'a delete of a file that is already gone reports no error')
      .toHaveCount(0);
    const settled = await coverLookupActions.readLocalSectionCoverCandidates();
    expect(settled.map(item => item.name), 'no cover.jpg card comes back').not.toContain('cover.jpg');
    expect(settled.filter(item => pastedSize.test(item.resolution))).toHaveLength(0);
    expect(settled.map(item => item.sourcePath).sort()).toEqual(beforePaths.slice().sort());
    expect(settled.filter(item => item.isActive).map(item => item.sourcePath), 'the fallback stays Selected')
      .toEqual([settled[0].sourcePath]);
    for (const frame of await resolveObservedCoverPaths(await lookup.finishLocalCoverOrderObservation(frames))) {
      expect(frame.paths, 'no frame after the failure shows the pasted card again')
        .toEqual(settled.map(item => item.sourcePath));
      expect(frame.activeIndexes, 'the fallback is the one selected card in every frame').toEqual([0]);
    }
    await coverLookupActions.closeModal();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const reopened = await coverLookupActions.readLocalSectionCoverCandidates();
    expect(reopened.map(item => item.sourcePath)).toEqual(settled.map(item => item.sourcePath));
    expect(reopened.find(item => item.isActive)?.sourcePath).toBe(settled[0].sourcePath);
  });

});

const PASTED_PORTRAIT_FIXTURE = 'Synthetic Cover Artist 03 - Portrait Fixture 03 - 2026';
// Owner (UI-2, COVER-PASTE-DUPLICATE, COVER-PASTE-SCROLL-TO-MATCH, COV-003, COVER-OTHER-ART-NO-DOUBLE), approved for
// release PR #159 on 2026-11-29: the real clipboard paste flow on an album whose current cover bytes also exist
// as Art/CD.JPG, so the replaced cover needs no extra backup card.
test('FTC-COVERS-061 a clipboard-pasted cover reopens as one saved card at once and after waiting', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(360_000);
  const lookup = coverLookupActions.coverLookup;
  // A clipboard picture this album does not have.
  const fixtureCover = findFixtureCoverBySubtitle(PASTED_PORTRAIT_FIXTURE);
  expect(fixtureCover).not.toBeNull();
  let before = [];
  let otherArtBefore = [];
  let pastedBytes = '';
  let pendingNames = [];
  let saveResponse = null;

  await stepLogger.step('Open Cover Look Up and note the LOCAL and Other art pictures', async () => {
    await galleryActions.goto(COVER_LOOKUP_FILTERED_URL);
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET)).toEqual(COVER_LOOKUP_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    before = await coverLookupActions.readLocalSectionCoverCandidates();
    otherArtBefore = await coverLookupActions.readOtherArtCoverCandidates();
    expect(before.filter(card => card.name === 'cover.jpg')).toHaveLength(1);
    expect(otherArtBefore.length).toBeGreaterThan(0);
  });

  await stepLogger.step('Pasting a picture LOCAL already lists adds no card and reveals the LOCAL card', async () => {
    // The clipboard fixture's canonical picture is this album's own cover.jpg (and Art/CD.JPG).
    const localCopy = findFixtureCoverBySubtitle(Object.values(MANUAL_PROVIDER_COVER).join(' - '));
    expect(localCopy).not.toBeNull();
    await coverLookupActions.pasteComposerImageFromProvider(localCopy.assetId);
    await expect(lookup.pendingAttachmentByName('image.png')).toBeVisible();
    await lookup.manualExtractButton.click();
    await expect(lookup.pendingAttachments).toHaveCount(0);
    await expect(lookup.stagedCoverCards).toHaveCount(0);
    await expect(lookup.localSectionCoverCards).toHaveCount(before.length);
    await coverLookupActions.expectExistingCardRevealedAndSuggested(lookup.localCoverCardByName('cover.jpg'));
  });

  await stepLogger.step('Pasting a new picture twice keeps one PASTED card, revealed and glowing', async () => {
    await coverLookupActions.pasteComposerImageFromProvider(fixtureCover.assetId);
    await expect(lookup.pendingAttachmentByName('image.png')).toBeVisible();
    await lookup.manualExtractButton.click();
    const staged = lookup.stagedCoverCards;
    await expect(staged).toHaveCount(1);
    pastedBytes = (await coverLookupActions.readDisplayedImageEvidence(
      lookup.localCoverImageWithin(staged.first()),
      'pasted picture',
    )).sha256;
    await coverLookupActions.pasteComposerImageFromProvider(fixtureCover.assetId);
    await lookup.manualExtractButton.click();
    await expect(lookup.pendingAttachments).toHaveCount(0);
    await expect(staged).toHaveCount(1);
    await expect(lookup.localSectionCoverCards).toHaveCount(before.length);
    await coverLookupActions.expectExistingCardRevealedAndSuggested(staged.first());
  });

  await stepLogger.step('Save the pasted picture and reopen at once, before the write lands', async () => {
    await coverLookupActions.selectOnlyCover(lookup.stagedCoverCards.first());
    await setPastedCoverSaveHeld(test.info(), true);
    saveResponse = page.waitForResponse(response => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/pasted-image-save'
    ));
    await lookup.saveRemoteButton.click();
    await expect(lookup.modal).toBeHidden();
    const frames = await lookup.startLocalCoverOrderObservation();
    await trackModalActions.openCoverLookup();
    await expect(lookup.modal).toBeVisible();
    const pending = await coverLookupActions.readLocalSectionCoverCandidates();
    const samples = await lookup.finishLocalCoverOrderObservation(frames);
    pendingNames = pending.map(card => card.name);
    // The old cover.jpg bytes stay listed once, as Art/CD.JPG: no cover-existing card and no extra card.
    expect(pendingNames.slice().sort()).toEqual(before.map(card => card.name).sort());
    expect(pendingNames.filter(name => /^cover-existing-/i.test(name))).toEqual([]);
    const pasted = pending.filter(card => card.name === 'cover.jpg');
    expect(pasted).toHaveLength(1);
    expect(pasted[0].isActive).toBe(true);
    expect(pasted[0].image.sha256).toBe(pastedBytes);
    expect(pending.filter(card => card.image.sha256 === pastedBytes)).toHaveLength(1);
    await expect(lookup.stagedCoverCards).toHaveCount(0);
    coverLookupActions.expectLocalFramesShowOnly(samples, pendingNames, 'reopen before the save lands', 'cover.jpg');
    await coverLookupActions.closeModal();
  });

  await stepLogger.step('After the save lands, a reopen at once and one after waiting show the same cards', async () => {
    await setPastedCoverSaveHeld(test.info(), false);
    const saved = await (await saveResponse).json();
    expect(saved.ok).toBe(true);
    const savedCoverPath = await coverPathForReference(saved.selected_cover_ref);
    for (const [label, waitMs] of [['reopen after the save', 0], ['reopen after waiting', 5000]]) {
      if (waitMs) await page.waitForTimeout(waitMs);
      const frames = await lookup.startLocalCoverOrderObservation();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalResultsReady();
      const settled = await coverLookupActions.readLocalSectionCoverCandidates();
      coverLookupActions.expectLocalFramesShowOnly(
        await lookup.finishLocalCoverOrderObservation(frames), pendingNames, label, 'cover.jpg',
      );
      expect(settled.map(card => card.name), label).toEqual(pendingNames);
      const savedCard = settled.find(card => card.name === 'cover.jpg');
      expect(savedCard.sourcePath).toBe(savedCoverPath);
      expect(savedCard.isActive).toBe(true);
      await coverLookupActions.readDisplayedImageEvidence(
        lookup.localCoverImageWithin(lookup.activeLocalCoverCard),
        `${label}: saved cover`,
        { expectedCoverPath: savedCoverPath, expectedCoverRevision: saved.cover_revision },
      );
      // COV-003: every Other art picture listed before the paste is still listed.
      const otherArt = (await coverLookupActions.readOtherArtCoverCandidates()).map(card => card.sourcePath);
      for (const earlier of otherArtBefore) expect(otherArt, label).toContain(earlier.sourcePath);
      await coverLookupActions.closeModal();
    }
  });

  await stepLogger.step('An Other art picture chosen as the cover reopens only in LOCAL', async () => {
    const chosen = otherArtBefore[0];
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    await coverLookupActions.selectLocalCoverBySourcePathAndSave(chosen.sourcePath);
    const frames = await lookup.startLocalCoverOrderObservation();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const local = await coverLookupActions.readLocalSectionCoverCandidates();
    const otherArt = await coverLookupActions.readOtherArtCoverCandidates();
    const samples = await lookup.finishLocalCoverOrderObservation(frames);
    const active = local.find(card => card.isActive);
    expect(active?.image.sha256).toBe(chosen.image.sha256);
    // Owner 2026-12-06: "when I select already existing local cover NOTHING should get rewritten - that cover is just
    // selected". The chosen file is the one marked card in LOCAL under its own name; cover.jpg is untouched and keeps
    // its own unmarked card, under Other art here because the pasted picture is a portrait.
    expect(local.filter(card => card.isActive)).toHaveLength(1);
    expect(active.sourcePath).toBe(chosen.sourcePath);
    expect(active.name).not.toBe('cover.jpg');
    expect(local.filter(card => card.name === 'cover.jpg')).toEqual([]);
    const coverJpg = otherArt.filter(card => card.name === 'cover.jpg');
    expect(coverJpg).toHaveLength(1);
    expect(coverJpg[0].isActive).toBe(false);
    expect(coverJpg[0].image.sha256).not.toBe(chosen.image.sha256);
    expect(otherArt.filter(card => card.image.sha256 === chosen.image.sha256 || card.sourcePath === active.sourcePath),
      'the chosen picture is not also listed under Other art').toEqual([]);
    expect(samples.length).toBeGreaterThan(0);
    for (const sample of samples) {
      expect(sample.names, JSON.stringify(sample)).toEqual(local.map(card => card.name));
      expect(sample.otherArtNames, JSON.stringify(sample)).toEqual(otherArt.map(card => card.name));
    }
    await coverLookupActions.closeModal();
    await trackModalActions.close();
  });
});

// Owner-reported (sandbox1, 2026-12-05), approved: one Other art cover saved from Cover Look Up "showed for a
// split second and then disappeared, and then completely different" art showed on reopen, and saving felt slow.
// Exactly as on main: Save closes at once and the chosen picture shows in Album Details within the Save budget;
// every painted frame of a reopen, before and after its follow-up gallery read, ticks only that picture. The same
// opening from its notification card, whose thumbnail shows the album's decoded cover, ticks it "Selected" too.
test('FTC-COVERS-063 one Other art cover saves at once and reopens selected and stable, from Album Details and its notification', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(240_000);
  const lookup = coverLookupActions.coverLookup;
  const budget = performanceTimingBudget('cover-lookup.saveAcceptedMs');
  let chosen = null;
  let taskId = '';
  const reopenAndExpectChosenSelected = async (label, open) => {
    const frames = await lookup.startLocalCoverOrderObservation();
    await open();
    await coverLookupActions.waitForModalResultsReady();
    // The follow-up gallery read and the saved-selection read both answer within this wait.
    await page.waitForTimeout(3000);
    const local = await coverLookupActions.readLocalSectionCoverCandidates();
    const samples = await lookup.finishLocalCoverOrderObservation(frames);
    const active = local.filter(card => card.isActive);
    expect(active.map(card => card.image.sha256), `${label}: only the chosen picture is selected`)
      .toEqual([chosen.image.sha256]);
    await expect(lookup.localCoverActionWithin(lookup.activeLocalCoverCard), label).toHaveText('Selected');
    expect(samples.length, `${label}: painted frames`).toBeGreaterThan(0);
    const activeName = active[0].name;
    for (const sample of samples) {
      const detail = `${label}: ${JSON.stringify(sample)}`;
      // Before LOCAL has loaded nothing reads Selected; afterwards only the chosen picture, never another one.
      expect(sample.activeIndexes.every(index => sample.names[index] === activeName), detail).toBe(true);
    }
    expect(samples.at(-1).activeIndexes.map(index => samples.at(-1).names[index]), label).toEqual([activeName]);
    await coverLookupActions.closeModal();
  };

  await stepLogger.step('Open Cover Look Up, finish a lookup so the album has a notification, and note Other art', async () => {
    await galleryActions.goto(COVER_LOOKUP_FILTERED_URL);
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET)).toEqual(COVER_LOOKUP_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await coverLookupActions.setProviderFixtureMode('normal');
    taskId = String((await coverLookupActions.startSearch()).task?.id || '').trim();
    expect(taskId).not.toBe('');
    await coverLookupActions.waitForModalSearchCompleted();
    await coverLookupActions.waitForModalResultsReady();
    const otherArt = await coverLookupActions.readOtherArtCoverCandidates();
    expect(otherArt.length).toBeGreaterThan(0);
    chosen = otherArt[0];
  });

  await stepLogger.step('Save one Other art picture: the dialog closes and Album Details shows it within the Save budget', async () => {
    const reference = await coverReferenceForPath(chosen.sourcePath);
    const card = lookup.localCoverCardByReference(reference);
    await lookup.localCoverActionWithin(card).click();
    await expect(card).toHaveClass(/\bis-active\b/);
    const saveResponse = page.waitForResponse(response => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/local-select'
    ));
    const saving = await measureInteractionToPaint(
      page,
      () => lookup.saveRemoteButton.click(),
      async () => {
        await expect(lookup.modal).toBeHidden({ timeout: budget.hardCeiling });
        await expect.poll(async () => (await coverLookupActions.readDisplayedImageEvidence(
          trackModalActions.trackModal.detailedCoverImage, 'Album Details cover', { timeout: budget.hardCeiling },
        )).sha256, { timeout: budget.hardCeiling }).toBe(chosen.image.sha256);
      },
    );
    expect(saving.durationMs, `Save to the chosen cover in Album Details took ${Math.round(saving.durationMs)} ms`)
      .toBeLessThanOrEqual(budget.targetMaximum);
    const saved = await (await saveResponse).json();
    expect(saved.ok, JSON.stringify(saved)).toBe(true);
    // No ordered selection save for one cover.
    expect(String(saved.selected_cover_ref || '')).not.toBe('');
  });

  await stepLogger.step('Reopen from Album Details: the chosen picture is selected and stays selected', async () => {
    await reopenAndExpectChosenSelected('reopen from Album Details', () => trackModalActions.openCoverLookup());
    const settled = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage, 'Album Details cover after reopening',
    );
    expect(settled.sha256).toBe(chosen.image.sha256);
    await trackModalActions.close();
  });

  await stepLogger.step('The notification card shows the album cover, decoded, and opens with it Selected', async () => {
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskCoverDecodedById(taskId);
    const thumbnail = await coverLookupActions.readDisplayedImageEvidence(
      lookup.taskCoverById(taskId), 'notification card thumbnail',
    );
    expect(thumbnail.sha256, 'the card shows the album cover, not a blank square').toBe(chosen.image.sha256);
    await reopenAndExpectChosenSelected('open from the notification', () => coverLookupActions.openTaskById(taskId));
    await coverLookupActions.openDrawer();
    const taskCard = lookup.taskCardById(taskId);
    await taskCard.getByRole('button', { name: 'Delete notification', exact: true }).click();
    await expect(taskCard).toHaveCount(0);
    await coverLookupActions.closeDrawer();
  });
});

// A cover save made every open page load its whole album list again, the saving page too, while the person was
// already opening the next window. Both pages now read the one album. The other tab is scrolled away from the card:
// it stays where it is, and the card shows the saved picture when the person scrolls back to it.
test('FTC-COVERS-075 a saved cover reaches another tab\'s gallery without either tab loading its whole view', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(180_000);
  const lookup = coverLookupActions.coverLookup;
  const otherTab = await page.context().newPage();
  const otherGallery = new GalleryPage(otherTab, test.info());
  const otherActions = new GalleryActions(otherGallery);
  const otherCover = otherGallery.albumCard.coverImageByAlbumName(COVER_LOOKUP_TARGET.album);
  const requests = [];
  let chosen = null;
  let before = null;
  let place = null;

  await stepLogger.step('A second tab shows the album in its gallery and is scrolled away from it', async () => {
    // The same search under All Artists: a chosen artist's cards all stay in the page, here the gallery keeps only the
    // rows within 320 px of its window. The window is low, so the first row is further than that from the last.
    await otherTab.setViewportSize({ width: 1100, height: 420 });
    await otherTab.goto(COVER_LOOKUP_ALL_ARTISTS_URL);
    await otherActions.waitForGalleryReady();
    before = await coverLookupActions.readDisplayedImageEvidence(otherCover, 'second tab card before the save');
    place = await otherActions.scrollGalleryToLoadedEnd();
    await expect(otherCover, 'the card is far enough away to be taken out of the page').toHaveCount(0);
    await page.bringToFront();
  });

  await stepLogger.step('Open Cover Look Up and choose another picture of the album', async () => {
    await galleryActions.goto(COVER_LOOKUP_FILTERED_URL);
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET)).toEqual(COVER_LOOKUP_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const otherArt = await coverLookupActions.readOtherArtCoverCandidates();
    chosen = otherArt.find((candidate) => candidate.image.sha256 !== before.sha256);
    expect(chosen, 'the album has a picture its gallery card does not show').toBeTruthy();
    const card = lookup.localCoverCardByReference(await coverReferenceForPath(chosen.sourcePath));
    await lookup.localCoverActionWithin(card).click();
    await expect(card).toHaveClass(/\bis-active\b/);
  });

  await stepLogger.step('Save it: each tab reads the album, and neither loads its view', async () => {
    for (const [tab, watched] of [['saving tab', page], ['second tab', otherTab]]) {
      watched.on('request', (request) => requests.push(`${tab} ${new URL(request.url()).pathname}`));
    }
    const albumReads = (tab) => requests.filter((request) => request === `${tab} /album-details`).length;
    await lookup.saveRemoteButton.click();
    await expect(lookup.modal).toBeHidden();
    for (const tab of ['saving tab', 'second tab']) {
      await expect.poll(() => albumReads(tab), { message: `the ${tab} reads the album`, timeout: 15_000 }).toBeGreaterThan(0);
    }
    await expect.poll(async () => (await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage, 'Album Details cover after the save',
    )).sha256).toBe(chosen.image.sha256);
    // Longer than the pages wait before a refresh, so a whole load would have been asked for by now.
    await page.waitForTimeout(2000);
    expect(requests.filter((request) => request.endsWith(' /view-data')), 'no tab loaded its whole view').toEqual([]);
    expect(albumReads('second tab'), 'the second tab reads the album once').toBe(1);
    // The saving tab asks once more when its own picture is confirmed during the read.
    expect(albumReads('saving tab'), 'the saving tab reads the album at most twice').toBeLessThanOrEqual(2);
  });

  await stepLogger.step('The second tab kept its place and shows the saved picture on scrolling back', async () => {
    await otherTab.bringToFront();
    const { scrollTop } = await otherActions.readGalleryScrollState();
    expect(Math.abs(scrollTop - place.scrollTop), 'the second tab kept its place').toBeLessThanOrEqual(2);
    await otherActions.scrollGalleryBy(-place.scrollTop);
    await expect.poll(async () => (await coverLookupActions.readDisplayedImageEvidence(
      otherCover, 'second tab card after the save',
    )).sha256, { message: 'the second tab shows the saved picture', timeout: 15_000 }).toBe(chosen.image.sha256);
    expect(requests.filter((request) => request.endsWith(' /view-data')), 'no whole load repaired the card').toEqual([]);
    await otherTab.close();
  });
});

test('FTC-COVERS-022 cover gallery loading starts before the task list responds', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  let appleCandidate = null;
  let knownCandidateIds = [];

  await stepLogger.step('Hold real candidate image bytes at the isolated provider', async () => {
    await coverLookupActions.holdCandidateImageFixture();
  });

  await stepLogger.step('Open seeded candidates through the production album-details control', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(PROVIDER_STORAGE_POLICY_TARGET))
      .toEqual(PROVIDER_STORAGE_POLICY_TARGET);
    await trackModalActions.waitForLoadedSummary();
    const requestOrder = await trackModalActions.openCoverLookupAndReadRequestOrder();
    expect(requestOrder.indexOf('gallery-request')).toBeGreaterThanOrEqual(0);
    expect(requestOrder.indexOf('gallery-request'))
      .toBeLessThan(requestOrder.indexOf('tasks-response'));
    await coverLookupActions.waitForModalResultsReady();
    const candidates = await coverLookupActions.readRemoteCandidateSummaries();
    appleCandidate = candidates.find(
      (candidate) => candidate.source === 'Apple Music',
    );
    expect(appleCandidate?.id).toBeTruthy();
    knownCandidateIds = await coverLookupActions.readRemoteCandidateIds();
    await expect(coverLookupActions.coverLookup.remoteCoverCards).toHaveCount(knownCandidateIds.length);
    await expect(coverLookupActions.coverLookup.manualUrlInput).toBeVisible();
    await coverLookupActions.waitForCandidateImageFixtureBlocked();
    const pendingPreview = coverLookupActions.coverLookup.remotePreviewById(appleCandidate.id);
    await expect(pendingPreview).toHaveAttribute('aria-busy', 'true');
    await expect(pendingPreview).toHaveClass(/is-loading/);
  });

  await stepLogger.step('Reopen the gallery while candidate image bytes remain blocked', async () => {
    await coverLookupActions.closeModal();
    const requestOrder = await trackModalActions.openCoverLookupAndReadRequestOrder();
    expect(requestOrder).toContain('gallery-request');
    expect(requestOrder).toContain('tasks-response');
    // Known choices must stay mounted even when the provider cannot deliver image bytes yet.
    await expect(coverLookupActions.coverLookup.remoteCoverCards).toHaveCount(knownCandidateIds.length);
    expect(await coverLookupActions.readRemoteCandidateIds()).toEqual(knownCandidateIds);
    await expect(coverLookupActions.coverLookup.manualUrlInput).toBeVisible();
    await coverLookupActions.waitForModalResultsReady();
    const heldEvidence = await coverLookupActions.readProviderFixtureEvidence();
    expect(heldEvidence.candidate_image_released).toBe(false);
    expect(Number(heldEvidence.candidate_image_requests || 0)).toBeGreaterThan(0);
  });

  await stepLogger.step('Release the provider and render the actual proxied Apple image', async () => {
    await coverLookupActions.releaseCandidateImageFixture();
    const renderedImage = await coverLookupActions.readRemoteCandidateEvidence(appleCandidate.id);
    expect(renderedImage.sha256).toBeTruthy();
    const loadedPreview = coverLookupActions.coverLookup.remotePreviewById(appleCandidate.id);
    await expect(loadedPreview).toHaveAttribute('aria-busy', 'false');
    await expect(loadedPreview).not.toHaveClass(/is-loading/);
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });

  // Runs after the held-provider steps: COVER_LOOKUP_TARGET's seeded candidates share the provider-storage
  // images, so opening it first stores their card previews and no request would reach the held provider.
  await stepLogger.step('Open and reopen the indexed local gallery without false empty states or lost cards', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET))
      .toEqual(COVER_LOOKUP_TARGET);
    await trackModalActions.waitForLoadedSummary();
    const lookup = coverLookupActions.coverLookup;
    // The pinned test library also keeps its placeholder cover.png in this folder; it is a real local image.
    const expectedNames = ['cover.jpg', 'cover.png', 'Art/Back.jpg', 'Art/CD.JPG', 'Art/Front.jpg', 'Art/Front-Larger.jpg'];
    for (let opening = 0; opening < 2; opening += 1) {
      const observation = await lookup.startLocalInventoryObservation(expectedNames.length);
      let evidence;
      try {
        await trackModalActions.openCoverLookup();
        await expect(lookup.manualUrlInput).toBeVisible();
        await expect(lookup.localCoverCards).toHaveCount(expectedNames.length);
        const names = await coverLookupActions.readLocalCoverNames();
        expect(names.map(name => name.replaceAll('\\', '/')).sort()).toEqual([...expectedNames].sort());
        await coverLookupActions.waitForModalResultsReady();
      } finally {
        evidence = await lookup.finishLocalInventoryObservation(observation);
      }
      expect(evidence.sawKnownCards).toBe(true);
      const badSamples = evidence.samples.filter(sample => sample.empty || sample.wrongPlaceholderCount || sample.lostKnownCards);
      expect(badSamples, `opening ${opening + 1}: ${JSON.stringify(badSamples.slice(0, 5))}`).toEqual([]);
      await coverLookupActions.closeModal();
    }
    await trackModalActions.close();
  });
});

test('FTC-COVERS-012 fake-album fast cover search appears in the drawer and can be canceled and cleared', { tag: '@area:cover-providers' }, async ({
  galleryActions,
  coverLookupActions,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  let taskTitle = '';

  await stepLogger.step('Open the fake All Artists gallery and select the exact manifest-backed album', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const selectedAlbum = await galleryActions.selectAlbumDetailsByIdentity(CANCEL_CLEAR_TARGET);
    expect(selectedAlbum).toEqual(CANCEL_CLEAR_TARGET);
    const modal = await trackModalActions.waitForLoadedSummary();
    expect(modal.title).toBe(Object.values(CANCEL_CLEAR_TARGET).join(' • '));
  });

  await stepLogger.step('Open the cover lookup gallery for the fake album and capture its random subtitle', async () => {
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    taskTitle = CANCEL_CLEAR_TARGET.album;
    expect(taskTitle).not.toEqual('');
  });

  // The later provider (MusicBrainz) is held, so the search is still running when Cancel reaches it. Unheld, the
  // fake providers answer in about 0.4 s and the search could end first (hosted 2026-12-16: "No covers found").
  await coverLookupActions.holdLaterProviderFixture();
  try {
    await stepLogger.step('Close the gallery and trigger the fast cover search from the track modal', async () => {
      await coverLookupActions.closeModal();
      await trackModalActions.startFastCoverFetch();
      await trackModalActions.close();
    });

    await stepLogger.step('Confirm the notification badge and drawer row appear for the fake search', async () => {
      await coverLookupActions.waitForDrawerBadgeCountAtLeast(1);
      await coverLookupActions.openDrawer();
      await coverLookupActions.waitForDrawerOpen();
      await coverLookupActions.waitForTaskVisible(taskTitle);
    });

    await stepLogger.step('Cancel the search through the drawer UI and confirm the task becomes canceled', async () => {
      await coverLookupActions.cancelTask(taskTitle);
      await coverLookupActions.releaseLaterProviderFixture();
      await coverLookupActions.waitForTaskStatus(taskTitle, 'Canceled');
    });
  } finally {
    await coverLookupActions.releaseLaterProviderFixture();
  }

  await stepLogger.step('Clear the canceled task from the drawer and confirm no tasks remain', async () => {
    await coverLookupActions.clearTask(taskTitle);
    await coverLookupActions.waitForDrawerEmpty();
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
});

// A Cancel that reaches a search after it ended changes nothing: the row shows how the search ended and the user
// is told "This search had already finished.", never "Canceling..." left on a finished search.
test('FTC-COVERS-074 Cancel on a cover search that has already finished shows how it ended', { tag: '@area:cover-providers' }, async ({
  galleryActions,
  coverLookupActions,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  const taskTitle = CANCEL_CLEAR_TARGET.album;

  await stepLogger.step('Start the fast cover search for the fake album and see it running in the drawer', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(CANCEL_CLEAR_TARGET)).toEqual(CANCEL_CLEAR_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await coverLookupActions.holdLaterProviderFixture();
    await trackModalActions.startFastCoverFetch();
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatus(taskTitle, 'Searching');
  });

  let answer = null;
  try {
    await stepLogger.step('Press Stop lookup; the search ends before the cancel reaches it', async () => {
      answer = await coverLookupActions.cancelTaskThatEndsFirst(taskTitle, async (taskId) => {
        await coverLookupActions.releaseLaterProviderFixture();
        await coverLookupActions.waitForTaskEndedOnServer(taskId, 'completed');
      });
    });
  } finally {
    await coverLookupActions.releaseLaterProviderFixture();
  }

  await stepLogger.step('The row shows how the search ended, and the user is told it had already finished', async () => {
    expect(answer.status).toBe(409);
    expect(answer.payload).toMatchObject({ ok: false, code: 'cover_lookup_task_finished' });
    await expect(coverLookupActions.coverLookup.searchAlreadyFinishedToast).toBeVisible();
    await coverLookupActions.waitForTaskStatus(taskTitle, 'No covers found');
    await expect(coverLookupActions.coverLookup.taskCardByTitle(taskTitle)).not.toContainText('Canceling...');
    await expect(coverLookupActions.coverLookup.taskCancelButtonByTitle(taskTitle)).toHaveCount(0);
  });

  await stepLogger.step('Clear the finished task from the drawer', async () => {
    await coverLookupActions.clearTask(taskTitle);
    await coverLookupActions.waitForDrawerEmpty();
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
});

test('FTC-COVERS-007 lookup-start alert does not reposition the cover modal', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  stepLogger,
  trackModalActions,
}) => {
  let taskTitle = '';

  await stepLogger.step('Open Cover Look Up and start a no-result provider search', async () => {
    await coverLookupActions.setProviderFixtureMode('no-results');
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(NOTIFICATION_ACTIONED_TARGET))
      .toEqual(NOTIFICATION_ACTIONED_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    taskTitle = NOTIFICATION_ACTIONED_TARGET.album;
    expect(taskTitle).not.toEqual('');
    const expectedCover = findFixtureCoverBySubtitle(
      Object.values(MANUAL_PROVIDER_COVER).join(' - '),
    );
    expect(expectedCover).not.toBeNull();
    await coverLookupActions.enterManualUrls(buildFixtureManualUrls(expectedCover));
  });

  await stepLogger.step('Overlay the alert without changing the modal geometry', async () => {
    const toastPlacement = await coverLookupActions.startSearchAndReadToastPlacement();
    expect(toastPlacement.horizontalCenterDelta).toBeLessThanOrEqual(2);
    expect(toastPlacement.finalVisualState).toMatchObject({
      activeAnimationCount: 0,
      isVisibleClass: true,
      opacity: '1',
      transformStable: true,
    });
    expect(toastPlacement.modalGeometryDelta).toEqual({
      height: 0,
      width: 0,
      x: 0,
      y: 0,
    });
    expect(toastPlacement.overlaps.modalActions).toBe(false);
    expect(toastPlacement.overlaps.toolbarRight).toBe(false);
    expect(toastPlacement.pointerEvents).toBe('none');
    expect(toastPlacement.underlyingOverlayId).toBe('cover-lookup-modal');
    expect(toastPlacement.toastLayerZIndex)
      .toBeGreaterThan(toastPlacement.underlyingStackingZIndex);
    expect(toastPlacement.topmostAtCenter).toBe(true);
  });

  await stepLogger.step('Clear the completed lookup and restore the provider fixture', async () => {
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatus(taskTitle, /^[1-9]\d* covers? found$/);
    await coverLookupActions.clearTaskAndExpectImmediateRemoval(taskTitle);
    await coverLookupActions.waitForDrawerEmpty();
    await coverLookupActions.setProviderFixtureMode('normal');
  });
});

test('FTC-COVERS-007 bulk clear removes chosen covers and preserves unresolved work', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}, testInfo) => {
  testInfo.setTimeout(240000);
  let actionedTaskTitle = '';
  let activeTaskTitle = '';
  let failedTaskTitle = '';
  let noResultTaskTitle = '';
  let noResultAlbumHasArt = false;
  let terminalDuration = '';
  // NOTIF-ART-01 (owner 2026-12-05 and 2026-12-07): "black artboxes in notificatiins cards. There should be art".
  // Every card shows its cover; a card with no cover to show has the missing-art disc its Gallery card has.
  const expectNotificationArt = async (minimumCards) => {
    const cards = await coverLookupActions.expectEveryTaskCardShowsArt({ minimumCards });
    stepLogger.note(cards.map((card) => `${card.title}: ${card.kind}`).join(', '), 1);
    // No provider answered for this album, so its card shows the album's own art state.
    expect(cards.find((card) => card.title === noResultTaskTitle)?.kind, `${noResultTaskTitle} card art`)
      .toBe(noResultAlbumHasArt ? 'image' : 'missing-disc');
  };

  await stepLogger.step('Start a full lookup with a topmost centered alert that does not move the modal', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(NOTIFICATION_ACTIONED_TARGET))
      .toEqual(NOTIFICATION_ACTIONED_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    actionedTaskTitle = NOTIFICATION_ACTIONED_TARGET.album;
    const expectedCover = findFixtureCoverBySubtitle(
      Object.values(MANUAL_PROVIDER_COVER).join(' - '),
    );
    expect(expectedCover).not.toBeNull();
    await coverLookupActions.setProviderFixtureMode('normal');
    // The later provider is held, so the lookup is still running when the drawer opens on a fast runner: the running
    // elapsed label below is a state the test owns, not a race with the lookup's end (CI a65f8a343: the lookup
    // finished in 2 s, before the drawer opened, and showed "Took 2s").
    await coverLookupActions.holdLaterProviderFixture();
    try {
    await coverLookupActions.enterManualUrls(buildFixtureManualUrls(expectedCover).slice(1));
    const toastPlacement = await coverLookupActions.startSearchAndReadToastPlacement();
    expect(toastPlacement.horizontalCenterDelta).toBeLessThanOrEqual(2);
    expect(toastPlacement.finalVisualState).toMatchObject({
      activeAnimationCount: 0,
      isVisibleClass: true,
      opacity: '1',
      transformStable: true,
    });
    expect(toastPlacement.modalGeometryDelta).toEqual({
      height: 0,
      width: 0,
      x: 0,
      y: 0,
    });
    expect(toastPlacement.overlaps.modalActions).toBe(false);
    expect(toastPlacement.overlaps.toolbarRight).toBe(false);
    expect(toastPlacement.pointerEvents).toBe('none');
    expect(toastPlacement.underlyingOverlayId).toBe('cover-lookup-modal');
    expect(toastPlacement.toastLayerZIndex)
      .toBeGreaterThan(toastPlacement.underlyingStackingZIndex);
    expect(toastPlacement.topmostAtCenter).toBe(true);
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    await coverLookupActions.waitForDrawerBadgeCountAtLeast(1);
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskVisible(actionedTaskTitle);
    await coverLookupActions.waitForTaskCoverDecoded(actionedTaskTitle);
    await coverLookupActions.waitForLaterProviderFixtureBlocked({ requireNoCoverArtArchiveRequests: false });
    await coverLookupActions.waitForRunningTaskElapsedToAdvance(actionedTaskTitle);
    await coverLookupActions.waitForLaterProviderFixtureBlocked({ requireNoCoverArtArchiveRequests: false });
    } finally {
      await coverLookupActions.releaseLaterProviderFixture();
    }
  });

  await stepLogger.step('Select the notification card text without opening the modal and verify the completed elapsed pill', async () => {
    await coverLookupActions.waitForTaskStatus(actionedTaskTitle, /^(?:\d+ )?covers found$/u);
    const info=coverLookupActions.coverLookup.taskInfoByTitle(actionedTaskTitle);
    const clear=coverLookupActions.coverLookup.taskClearButtonByTitle(actionedTaskTitle);
    await clear.hover();
    const clearHoverBefore=await coverLookupActions.coverLookup.readTaskClearHoverStyle(actionedTaskTitle);
    await info.hover();
    await expect(info).toHaveCSS('outline-style','none');
    await expect(info).toHaveCSS('cursor','pointer');
    await clear.focus();
    await clear.press('Shift+Tab');
    await expect(info).toBeFocused();
    await expect(info).toHaveJSProperty('tabIndex',0);
    await expect(info).toHaveAttribute(
      'aria-label',
      `Open Cover Look Up: ${NOTIFICATION_ACTIONED_TARGET.album} — ${NOTIFICATION_ACTIONED_TARGET.artist} · ${NOTIFICATION_ACTIONED_TARGET.year}`,
    );
    await info.press('Tab');
    await expect(clear).toBeFocused();
    // Clear is the page's last tab stop: a Tab from it leaves the document for the browser, and the copy below
    // then has no focused document. The hover is compared with focus taken off Clear, inside the page.
    await clear.blur();
    await expect(clear).not.toBeFocused();
    await clear.hover();
    expect(await coverLookupActions.coverLookup.readTaskClearHoverStyle(actionedTaskTitle)).toEqual(clearHoverBefore);
    terminalDuration = await coverLookupActions.waitForTerminalTaskElapsed(actionedTaskTitle);
    await coverLookupActions.expectTaskElapsedStable(actionedTaskTitle, terminalDuration);
    const selection = await coverLookupActions.dragSelectTaskTitleWithoutOpeningModal(actionedTaskTitle);
    expect(selection.selectedText).toContain(actionedTaskTitle);
    expect(selection.selectedText).toContain(NOTIFICATION_ACTIONED_TARGET.artist);
    expect(selection.selectedText).toContain(String(NOTIFICATION_ACTIONED_TARGET.year));
    expect(selection.selectedText).toMatch(/(?:\d+ )?covers found/u);
    expect(selection.clipboardText).toBe(selection.selectedText);
    expect(selection.cursor).toBe('pointer');
    const elapsedPill = await coverLookupActions.readTaskElapsedPill(actionedTaskTitle);
    expect(elapsedPill.className).toMatch(/\bis-completed\b/);
    expect(elapsedPill.display).toBe('flex');
    expect(elapsedPill.borderRadius).toBeGreaterThan(0);
    expect(elapsedPill.backgroundColor).not.toBe('rgba(0, 0, 0, 0)');
    expect(elapsedPill.width).toBeGreaterThan(0);
    expect(elapsedPill.height).toBeGreaterThan(0);
  });

  await stepLogger.step('Choose the returned cover and keep the completed duration frozen', async () => {
    // Sequential cover-review workflow: Notifications intentionally stays open behind Cover Look Up,
    // so closing the lookup returns directly to the next notification.
    await coverLookupActions.openTaskWithKeyboard(actionedTaskTitle, 'Enter');
    await coverLookupActions.waitForModalReady();
    await coverLookupActions.waitForModalResultsReady();
    await expect(coverLookupActions.coverLookup.modalSubtitle).toContainText(NOTIFICATION_ACTIONED_TARGET.album);
    await coverLookupActions.coverLookup.waitForDrawerState(true);
    await coverLookupActions.closeModal();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.openTaskWithKeyboard(actionedTaskTitle, 'Space');
    await coverLookupActions.waitForModalReady();
    await coverLookupActions.waitForModalResultsReady();
    await expect(coverLookupActions.coverLookup.modalSubtitle).toContainText(NOTIFICATION_ACTIONED_TARGET.album);
    await coverLookupActions.coverLookup.waitForDrawerState(true);
    const stagedImageName = 'album-haven-cloud-vinyl.png';
    await coverLookupActions.chooseComposerImages([
      path.resolve('music_app', 'static', 'images', stagedImageName),
    ]);
    await coverLookupActions.coverLookup.manualExtractButton.click();
    await expect(coverLookupActions.coverLookup.stagedCoverCardByName(stagedImageName)).toBeVisible();
    // Extracting stages a choice; only Save may mark the finished notification as actioned.
    await expect(coverLookupActions.coverLookup.taskCardByTitle(actionedTaskTitle)).not.toContainText('Art chosen');
    await coverLookupActions.selectFirstRemoteCoverAndSave();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatus(actionedTaskTitle, 'Art chosen');
    expect(await coverLookupActions.readTaskElapsed(actionedTaskTitle)).toBe(terminalDuration);
    await coverLookupActions.closeDrawer();
  });

  await stepLogger.step('Complete a different lookup with no provider result', async () => {
    expect(await galleryActions.selectAlbumDetailsByIdentity(SECOND_COVER_LOOKUP_TARGET, { direction: -1 }))
      .toEqual(SECOND_COVER_LOOKUP_TARGET);
    noResultAlbumHasArt = (await trackModalActions.waitForLoadedSummary()).coverLoaded;
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    noResultTaskTitle = SECOND_COVER_LOOKUP_TARGET.album;
    expect(noResultTaskTitle).not.toBe(actionedTaskTitle);
    await coverLookupActions.setProviderFixtureMode('no-results');
    await coverLookupActions.startSearch();
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatus(noResultTaskTitle, 'No covers found');
    await coverLookupActions.waitForTerminalTaskElapsed(noResultTaskTitle);
    await coverLookupActions.setProviderFixtureMode('normal');
    await coverLookupActions.closeDrawer();
  });

  await stepLogger.step('Record an actual provider-data failure as failed', async () => {
    expect(await galleryActions.selectAlbumDetailsByIdentity(NOTIFICATION_FAILED_TARGET))
      .toEqual(NOTIFICATION_FAILED_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    failedTaskTitle = NOTIFICATION_FAILED_TARGET.album;
    expect(failedTaskTitle).not.toBe(actionedTaskTitle);
    expect(failedTaskTitle).not.toBe(noResultTaskTitle);
    await coverLookupActions.setProviderFixtureMode('failed');
    await coverLookupActions.startSearch();
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatus(failedTaskTitle, 'Lookup failed');
    await coverLookupActions.waitForTerminalTaskElapsed(failedTaskTitle);
    const retryIcon = coverLookupActions.coverLookup.taskRetryIconByTitle(failedTaskTitle);
    await expect(retryIcon).toBeVisible();
    await expect(retryIcon).toHaveClass(/\bui-icon--refresh\b/);
    const failedTaskCard = coverLookupActions.coverLookup.taskCardByTitle(failedTaskTitle);
    await expect(failedTaskCard).toHaveCount(1);
    await coverLookupActions.setProviderFixtureMode('normal');
    await coverLookupActions.holdLaterProviderFixture();
    try {
      await retryIcon.click();
      await expect(failedTaskCard).toHaveCount(1);
      await coverLookupActions.waitForTaskActive(failedTaskTitle);
      await expect(failedTaskCard).toHaveClass(/\bis-running\b/);
      await expect(failedTaskCard).not.toHaveClass(/\bis-(?:failed|completed)\b/);
      await expect(coverLookupActions.coverLookup.taskStatusByTitle(failedTaskTitle))
        .toHaveText(/^(Queued|Searching)$/);
      await expect(coverLookupActions.coverLookup.taskProgressWithin(failedTaskCard))
        .toHaveAttribute('style', /^width:\s*\d{1,2}(?:\.\d+)?%;?$/);
      await expect(coverLookupActions.coverLookup.taskElapsedByTitle(failedTaskTitle))
        .toHaveText(/^Elapsed [0-5]s$/);
      await coverLookupActions.waitForRunningTaskElapsedToAdvance(failedTaskTitle);
      await coverLookupActions.waitForLaterProviderFixtureBlocked({
        requireNoCoverArtArchiveRequests: false,
      });
      await coverLookupActions.setProviderFixtureMode('failed');
    } finally {
      await coverLookupActions.releaseLaterProviderFixture();
    }
    await coverLookupActions.waitForTaskStatus(failedTaskTitle, 'Lookup failed');
    await expect(failedTaskCard).toHaveCount(1);
    await coverLookupActions.setProviderFixtureMode('normal');
    await coverLookupActions.closeDrawer();
  });

  await stepLogger.step('Start another lookup and bulk-clear every finished row while it remains active', async () => {
    expect(await galleryActions.selectAlbumDetailsByIdentity(ACTIVE_COVER_LOOKUP_TARGET))
      .toEqual(ACTIVE_COVER_LOOKUP_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    activeTaskTitle = ACTIVE_COVER_LOOKUP_TARGET.album;
    expect(activeTaskTitle).not.toBe(actionedTaskTitle);
    expect(activeTaskTitle).not.toBe(noResultTaskTitle);
    expect(activeTaskTitle).not.toBe(failedTaskTitle);
    await coverLookupActions.closeModal();
    await coverLookupActions.holdLaterProviderFixture();
    await trackModalActions.startFastCoverFetch();
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskVisible(actionedTaskTitle);
    await coverLookupActions.waitForTaskStatus(noResultTaskTitle, 'No covers found');
    await coverLookupActions.waitForTaskStatus(failedTaskTitle, 'Lookup failed');
    await coverLookupActions.waitForTaskActive(activeTaskTitle);
    await coverLookupActions.waitForLaterProviderFixtureBlocked();
    await expectNotificationArt(4);
    const clearResult = await coverLookupActions.clearFinishedTasksAndPreserveActive(
      [actionedTaskTitle],
      activeTaskTitle,
    );
    expect(clearResult.requestedTaskCount).toBe(0);
    expect(clearResult.removedCount).toBe(1);
    await coverLookupActions.waitForTaskStatus(noResultTaskTitle, 'No covers found');
    await coverLookupActions.waitForTaskStatus(failedTaskTitle, 'Lookup failed');
  });

  await stepLogger.step('Reload with unresolved and active work, then clear each explicitly', async () => {
    await coverLookupActions.reloadAndOpenDrawer();
    await coverLookupActions.waitForTaskActive(activeTaskTitle);
    await coverLookupActions.expectTaskHiddenImmediately(actionedTaskTitle);
    await coverLookupActions.waitForTaskStatus(noResultTaskTitle, 'No covers found');
    await coverLookupActions.waitForTaskStatus(failedTaskTitle, 'Lookup failed');
    // After a reload the cards load their art afresh (owner: "Notification load black screen for some covers").
    await expectNotificationArt(3);
    await coverLookupActions.clearTaskAndExpectImmediateRemoval(noResultTaskTitle);
    await coverLookupActions.clearTaskAndExpectImmediateRemoval(failedTaskTitle);
    await coverLookupActions.cancelTask(activeTaskTitle);
    await coverLookupActions.releaseLaterProviderFixture();
    await coverLookupActions.waitForTaskStatus(activeTaskTitle, 'Canceled');
    await coverLookupActions.waitForLaterProviderCancellationEvidence();
    const canceledDuration = await coverLookupActions.waitForTerminalTaskElapsed(activeTaskTitle);
    await coverLookupActions.expectTaskElapsedStable(activeTaskTitle, canceledDuration);
    await coverLookupActions.clearTaskAndExpectImmediateRemoval(activeTaskTitle);
    await coverLookupActions.waitForDrawerEmpty();
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
});

test('FTC-COVERS-036 notification cards keep independent album identity after cover save', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  trackModalActions,
}, testInfo) => {
  testInfo.setTimeout(240000);
  const targets = [
    NOTIFICATION_ACTIONED_TARGET,
    PARTIAL_COVER_LOOKUP_TARGET,
    COVER_LOOKUP_TARGET,
  ];
  const expectedCovers = [
    MANUAL_PROVIDER_COVER,
    { artist: 'Synthetic Cover Artist', album: 'Secondary Cover Fixture', year: 2026 },
    { artist: 'Synthetic Cover Artist 03', album: 'Portrait Fixture 03', year: 2026 },
  ].map((identity) => findFixtureCoverBySubtitle(Object.values(identity).join(' - ')));
  expect(expectedCovers.every(Boolean)).toBe(true);

  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  const notifications = [];
  for (const [index, identity] of targets.entries()) {
    expect(await galleryActions.selectAlbumDetailsByIdentity(identity)).toEqual(identity);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await coverLookupActions.setProviderFixtureMode('normal');
    await coverLookupActions.enterManualUrls(buildFixtureManualUrls(expectedCovers[index]).slice(1));
    const start = await coverLookupActions.startSearch();
    const taskId = String(start.task?.id || '').trim();
    expect(taskId).not.toBe('');
    notifications.push({ taskId, identity });
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatusById(taskId, /^(?:\d+ )?covers found$/u);
    await coverLookupActions.waitForTaskCoverDecodedById(taskId);
    await coverLookupActions.closeDrawer();
  }

  const repeated = notifications[0];
  expect(await galleryActions.selectAlbumDetailsByIdentity(repeated.identity)).toEqual(repeated.identity);
  await trackModalActions.waitForLoadedSummary();
  await trackModalActions.openCoverLookup();
  await coverLookupActions.waitForModalReady();
  await coverLookupActions.setProviderFixtureMode('normal');
  await coverLookupActions.enterManualUrls(buildFixtureManualUrls(expectedCovers[0]).slice(1));
  const repeatedStart = await coverLookupActions.startSearch();
  expect(String(repeatedStart.task?.id || '').trim()).toBe(repeated.taskId);
  await coverLookupActions.closeModal();
  await trackModalActions.close();
  await coverLookupActions.openDrawer();
  await coverLookupActions.waitForDrawerOpen();
  await expect(coverLookupActions.coverLookup.taskCardById(repeated.taskId)).toHaveCount(1);
  await coverLookupActions.waitForTaskStatusById(repeated.taskId, /^(?:\d+ )?covers found$/u);
  const orderBeforeRestart = await coverLookupActions.readVisibleTaskIds();
  const manyManualUrls = Array.from({ length: 30 }, (_, index) => {
    const url = new URL(buildFixtureManualUrls(expectedCovers[0])[1]);
    url.searchParams.set('candidate', String(index));
    return url.toString();
  });
  for (const manualUrls of [[], buildFixtureManualUrls(expectedCovers[0]).slice(1), manyManualUrls]) {
    await coverLookupActions.openTaskById(repeated.taskId);
    await coverLookupActions.waitForModalReady();
    await coverLookupActions.waitForModalResultsReady();
    await coverLookupActions.enterManualUrls(manualUrls);
    const priorCandidateIds = await coverLookupActions.readRemoteCandidateIds();
    expect(priorCandidateIds.length).toBeGreaterThan(0);
    const continuity = await coverLookupActions.coverLookup
      .startRemoteCandidateContinuityObservation(priorCandidateIds);
    let continuityEvidence;
    let continuityFinished = false;
    let newCandidateIds = [];
    await coverLookupActions.holdLaterProviderFixture();
    try {
      const repeatedStart = await coverLookupActions.startSearch();
      expect(String(repeatedStart.task?.id || '').trim()).toBe(repeated.taskId);
      await coverLookupActions.coverLookup.waitForDrawerState(true);
      const card = coverLookupActions.coverLookup.taskCardById(repeated.taskId);
      await expect(card).toHaveCount(1);
      await expect(card).toHaveClass(/\bis-running\b/);
      await expect(card).not.toHaveClass(/\bis-(?:failed|completed)\b/);
      const status = coverLookupActions.coverLookup.taskStatusById(repeated.taskId);
      await expect(status).toHaveText(/^(Queued|Searching)$/);
      await expect(status).toHaveClass(/\bis-running\b/);
      await expect(coverLookupActions.coverLookup.taskProgressWithin(card))
        .toHaveAttribute('style', /^width:\s*\d{1,2}(?:\.\d+)?%;?$/);
      await expect(coverLookupActions.coverLookup.taskElapsedByTitle(repeated.identity.album))
        .toHaveText(/^Elapsed [0-5]s$/);
      await coverLookupActions.waitForRunningTaskElapsedToAdvance(repeated.identity.album);
      await coverLookupActions.waitForLaterProviderFixtureBlocked({
        requireNoCoverArtArchiveRequests: false,
      });
      expect(await coverLookupActions.readVisibleTaskIds()).toEqual(orderBeforeRestart);
      await expect(coverLookupActions.coverLookup.modal).toBeVisible();
      for (const candidateId of priorCandidateIds) {
        await expect(coverLookupActions.coverLookup.remoteCoverCardById(candidateId)).toBeVisible();
      }
      if (manualUrls === manyManualUrls) {
        await expect.poll(async () => {
          newCandidateIds = (await coverLookupActions.readRemoteCandidateIds())
            .filter((candidateId) => !priorCandidateIds.includes(candidateId));
          return newCandidateIds.length;
        // The provider stays held until released, so ordering, not the default 10 s poll, is the contract:
        // measuring 30 full-size (7500 px) fixture images takes about 18 s on a developer machine.
        }, { timeout: 60_000, message: 'The gallery must render all 30 new manual candidates before the held provider finishes.' })
          .toBeGreaterThanOrEqual(30);
        for (const candidateId of newCandidateIds) {
          await expect(coverLookupActions.coverLookup.remoteCoverCardById(candidateId)).toBeVisible();
        }
      }
      continuityFinished = true;
      continuityEvidence = await coverLookupActions.coverLookup
        .finishRemoteCandidateContinuityObservation(continuity);
      await coverLookupActions.closeModal();
      await coverLookupActions.waitForDrawerOpen();
      if (manualUrls.length === 0) {
        await page.reload();
        await galleryActions.waitForGalleryReady();
        await coverLookupActions.openDrawer();
        await coverLookupActions.waitForDrawerOpen();
      }
      const reopenedGalleryResponse = page.waitForResponse((response) => (
        response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/cover-lookup/gallery'
      ));
      await coverLookupActions.openTaskById(repeated.taskId);
      await (await reopenedGalleryResponse).finished();
      await coverLookupActions.waitForModalReady();
      await coverLookupActions.waitForModalResultsReady();
      await expect(card).toHaveClass(/\bis-running\b/);
      for (const candidateId of priorCandidateIds) {
        await expect(coverLookupActions.coverLookup.remoteCoverCardById(candidateId)).toBeVisible();
      }
      expect(await coverLookupActions.readVisibleTaskIds()).toEqual(orderBeforeRestart);
    } finally {
      try {
        if (!continuityFinished) {
          continuityEvidence = await coverLookupActions.coverLookup
            .finishRemoteCandidateContinuityObservation(continuity);
        }
      } finally {
        await coverLookupActions.releaseLaterProviderFixture();
      }
    }
    expect(continuityEvidence.retainedNodes).toBe(true);
    for (const visibleIds of continuityEvidence.samples) {
      expect(visibleIds).toEqual(expect.arrayContaining(priorCandidateIds));
    }
    await coverLookupActions.waitForModalSearchCompleted();
    await coverLookupActions.waitForTaskStatusById(repeated.taskId, /^(?:\d+ )?covers found$/u);
    expect(await coverLookupActions.readVisibleTaskIds()).toEqual(orderBeforeRestart);
    for (const candidateId of newCandidateIds) {
      await expect(coverLookupActions.coverLookup.remoteCoverCardById(candidateId)).toBeVisible();
    }
    await coverLookupActions.closeModal();
    if (newCandidateIds.length) {
      await page.reload();
      await galleryActions.waitForGalleryReady();
      await coverLookupActions.openDrawer();
      await coverLookupActions.waitForDrawerOpen();
      await coverLookupActions.openTaskById(repeated.taskId);
      await coverLookupActions.waitForModalReady();
      await coverLookupActions.waitForModalResultsReady();
      for (const candidateId of newCandidateIds) {
        await expect(coverLookupActions.coverLookup.remoteCoverCardById(candidateId)).toBeVisible();
      }
      expect((await coverLookupActions.readRemoteCandidateIds())
        .filter((candidateId) => newCandidateIds.includes(candidateId))).toEqual(newCandidateIds);
      expect(await coverLookupActions.readVisibleTaskIds()).toEqual(orderBeforeRestart);
      await coverLookupActions.closeModal();
    }
  }
  await coverLookupActions.closeDrawer();

  await coverLookupActions.openDrawer();
  await coverLookupActions.waitForDrawerOpen();
  await page.setViewportSize({ width: 390, height: 300 });
  const drawerScrollTop = await coverLookupActions.scrollDrawerAwayFromEdges();
  expect(drawerScrollTop).toBeGreaterThan(0);
  const readCards = async () => Object.fromEntries(await Promise.all(
    notifications.map(async ({ taskId }) => [
      taskId,
      await coverLookupActions.readTaskCardEvidenceById(taskId),
    ]),
  ));
  const before = await readCards();
  const readTargetOrder = async () => {
    const taskIds = notifications.map(({ taskId }) => taskId);
    return (await coverLookupActions.readVisibleTaskIds())
      .filter((taskId) => taskIds.includes(taskId));
  };
  const orderBeforeSave = await readTargetOrder();
  expect(new Set(Object.values(before).map((evidence) => evidence.taskId)).size).toBe(3);
  expect(new Set(Object.values(before).map((evidence) => evidence.imageSrc)).size).toBe(3);

  const verifyCardDestinations = async ({ swipeFirst = false } = {}) => {
    for (const [index, { taskId, identity }] of notifications.entries()) {
      expect(before[taskId]).toMatchObject({
        taskId,
        title: 'Cover lookups',
        byline: [identity.album, identity.artist, identity.year].filter(Boolean).join(' · '),
      });
      const taskScrollTop = await coverLookupActions.openTaskById(taskId);
      await coverLookupActions.waitForModalReady();
      await coverLookupActions.expectNotificationMobileSheet();
      expect(await coverLookupActions.readDrawerScrollTop()).toBe(taskScrollTop);
      await expect(coverLookupActions.coverLookup.modalSubtitle).toHaveText([
        identity.artist,
        identity.album,
        identity.year,
      ].filter(Boolean).join(' · '));
      if (index === 1) {
        await coverLookupActions.coverLookup.modalSubtitle.click();
        await coverLookupActions.coverLookup.waitForDrawerState(false);
        const details = await trackModalActions.waitForLoadedSummary();
        expect(details.title).toContain(identity.album);
        expect(details.subtitle).toContain(identity.artist);
        expect(details.trackRows).toBeGreaterThan(0);
        await trackModalActions.backFromMobilePage();
        await coverLookupActions.waitForDrawerOpen();
      } else if (swipeFirst && index === 0) {
        await coverLookupActions.swipeNotificationMobileSheetDown();
      } else {
        await coverLookupActions.closeModal();
      }
      await coverLookupActions.waitForDrawerOpen();
      expect(await coverLookupActions.readDrawerScrollTop()).toBe(taskScrollTop);
    }
  };

  await verifyCardDestinations({ swipeFirst: true });
  await page.setViewportSize({ width: 1280, height: 900 });
  await coverLookupActions.openTaskById(notifications[0].taskId);
  await coverLookupActions.waitForModalReady();
  await coverLookupActions.coverLookup.modalSubtitle.click();
  const desktopDetails = await trackModalActions.waitForLoadedSummary();
  expect(desktopDetails.trackRows).toBeGreaterThan(0);
  await coverLookupActions.waitForDrawerOpen();
  await trackModalActions.close();
  await coverLookupActions.waitForDrawerOpen();
  await page.setViewportSize({ width: 390, height: 844 });
  const selected = notifications.at(-1);
  // Cached candidates paint first; a save must follow the gallery response that replaces them.
  const selectedGallery = page.waitForResponse((response) => (
    response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/utilities/cover-lookup/gallery'
  ));
  const selectedTaskScrollTop = await coverLookupActions.openTaskById(selected.taskId);
  await coverLookupActions.waitForModalReady();
  await (await selectedGallery).finished();
  await coverLookupActions.waitForModalResultsReady();
  await coverLookupActions.selectFirstRemoteCoverAndSave();
  await coverLookupActions.waitForDrawerOpen();
  expect(await coverLookupActions.readDrawerScrollTop()).toBe(selectedTaskScrollTop);
  await coverLookupActions.waitForTaskStatusById(selected.taskId, 'Art chosen');
  expect(await readTargetOrder()).toEqual(orderBeforeSave);
  for (const { taskId } of notifications) {
    await coverLookupActions.waitForTaskCoverDecodedById(taskId);
  }

  // The saved card starts on the remote candidate, then settles on the local cover.
  await expect.poll(async () => (
    await coverLookupActions.readTaskCardEvidenceById(selected.taskId)
  ).imageSrc).toContain('/cover/');
  const afterSave = await readCards();
  for (const { taskId } of notifications.slice(0, -1)) {
    expect(afterSave[taskId]).toEqual(before[taskId]);
  }
  expect(afterSave[selected.taskId].imageSrc).not.toBe(before[selected.taskId].imageSrc);
  expect({
    ...afterSave[selected.taskId],
    imageSrc: before[selected.taskId].imageSrc,
  }).toEqual(before[selected.taskId]);
  expect(new Set(Object.values(afterSave).map((evidence) => evidence.imageSrc)).size).toBe(3);
  await verifyCardDestinations();

  await coverLookupActions.closeDrawer();
  await coverLookupActions.openDrawer();
  await coverLookupActions.waitForDrawerOpen();
  for (const { taskId } of notifications) {
    await coverLookupActions.waitForTaskCoverDecodedById(taskId);
  }
  expect(await readCards()).toEqual(afterSave);
  expect(await readTargetOrder()).toEqual(orderBeforeSave);
  await verifyCardDestinations();

  await coverLookupActions.closeDrawer();
  await page.reload();
  await coverLookupActions.openDrawer();
  await coverLookupActions.waitForDrawerOpen();
  expect(await readCards()).toEqual(afterSave);
  expect(await readTargetOrder()).toEqual(orderBeforeSave);
  await verifyCardDestinations();

  const siblingTaskIds = notifications.slice(0, -1).map(({ taskId }) => taskId);
  const siblingEvidenceBeforeDelete = Object.fromEntries(await Promise.all(
    siblingTaskIds.map(async (taskId) => [
      taskId,
      await coverLookupActions.readTaskCardEvidenceById(taskId),
    ]),
  ));
  const scrollBeforeDelete = await coverLookupActions.readDrawerScrollTop();
  // A cover card names its album first on its second line (cover card title).
  const selectedByline = [selected.identity.album, selected.identity.artist, selected.identity.year]
    .filter(Boolean).join(' · ');
  await coverLookupActions.clearTaskAndExpectImmediateRemoval(
    new RegExp(`^\\s*${selectedByline}\\s*$`, 'u'),
  );
  expect(await coverLookupActions.readDrawerScrollTop()).toBe(scrollBeforeDelete);
  await expect(coverLookupActions.coverLookup.taskCardById(selected.taskId)).toHaveCount(0);
  for (const taskId of siblingTaskIds) {
    await expect(coverLookupActions.coverLookup.taskCardById(taskId)).toHaveCount(1);
    expect(await coverLookupActions.readTaskCardEvidenceById(taskId))
      .toEqual(siblingEvidenceBeforeDelete[taskId]);
  }
});

test('FTC-COVERS-013 partial cover results survive drawer reopen, save cancellation, and reload', { tag: '@area:cover-providers' }, async ({
  galleryActions,
  coverLookupActions,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  let taskTitle = '';
  let partialCandidateIds = [];
  let selectedRemoteCandidateId = '';
  let selectedRemoteCover = null;

  await stepLogger.step('Open the exact manifest-backed album and then open the full cover lookup gallery', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const selectedAlbum = await galleryActions.selectAlbumDetailsByIdentity(PARTIAL_COVER_LOOKUP_TARGET);
    expect(selectedAlbum).toEqual(PARTIAL_COVER_LOOKUP_TARGET);
    const modal = await trackModalActions.waitForLoadedSummary();
    expect(modal.title).toBe(Object.values(PARTIAL_COVER_LOOKUP_TARGET).join(' • '));
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    taskTitle = PARTIAL_COVER_LOOKUP_TARGET.album;
    await coverLookupActions.setProviderFixtureMode('normal');
    await coverLookupActions.holdLaterProviderFixture();
  });

  await stepLogger.step('Use partial cover results while the deterministic later provider remains active', async () => {
    await stepLogger.substep('Start the lookup and observe the first partial candidate before completion', async () => {
      await coverLookupActions.startSearch();
      await coverLookupActions.waitForLaterProviderFixtureBlocked();
      partialCandidateIds = await coverLookupActions.waitForPartialRemoteCandidates();
      expect(partialCandidateIds.length).toBeGreaterThan(0);
      await coverLookupActions.expectNoPostgresConflictError();
      await coverLookupActions.closeModal();
      await trackModalActions.close();
    });
    await stepLogger.substep('Prove the task remains active and reopen its partial results through the drawer', async () => {
      await coverLookupActions.waitForDrawerBadgeCountAtLeast(1);
      await coverLookupActions.openDrawer();
      await coverLookupActions.waitForDrawerOpen();
      await coverLookupActions.waitForTaskActive(taskTitle);
      await coverLookupActions.expectTaskIdentity(taskTitle, PARTIAL_COVER_LOOKUP_TARGET);
      await coverLookupActions.openTask(taskTitle);
      await coverLookupActions.waitForModalReady({ timeout: 10000 });
      await coverLookupActions.waitForModalResultsReady({ timeout: 10000 });
      expect(await coverLookupActions.readRemoteCandidateIds()).toEqual(partialCandidateIds);
      await coverLookupActions.expectNoPostgresConflictError();
      await coverLookupActions.closeModal();
      expect(await galleryActions.selectAlbumDetailsByIdentity(PARTIAL_COVER_LOOKUP_TARGET))
        .toEqual(PARTIAL_COVER_LOOKUP_TARGET);
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalReady({ timeout: 10000 });
      await coverLookupActions.waitForModalResultsReady({ timeout: 10000 });
      expect(await coverLookupActions.readRemoteCandidateIds()).toEqual(partialCandidateIds);
    });
  });

  await stepLogger.step('Save the partial result and cancel unnecessary remaining fake-provider work', async () => {
    const selection = await coverLookupActions.selectFirstRemoteCoverAndSave({
      stableCoverLocator: trackModalActions.trackModal.detailedCoverImage,
    });
    selectedRemoteCandidateId = selection.candidateId;
    selectedRemoteCover = selection.candidate;
    expect(selectedRemoteCover.sha256).toBeTruthy();
    expect(selection.immediateCoverState).not.toBeNull();
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatus(taskTitle, '1 covers found', { timeout: 120000 });
    await coverLookupActions.releaseLaterProviderFixture();
    const providerEvidence = await coverLookupActions.waitForLaterProviderCancellationEvidence();
    expect(providerEvidence).toMatchObject({
      cover_art_archive_requests: 0,
      later_provider_released: true,
    });
    expect(providerEvidence.musicbrainz_started).toBeGreaterThanOrEqual(1);
    expect(providerEvidence.musicbrainz_started).toBeLessThanOrEqual(2);
    expect(providerEvidence.musicbrainz_completed).toBeGreaterThanOrEqual(0);
    expect(providerEvidence.musicbrainz_completed).toBeLessThanOrEqual(
      providerEvidence.musicbrainz_started,
    );
  });

  await stepLogger.step('Reload and prove delayed provider work neither appends nor clobbers the saved partial result', async () => {
    await coverLookupActions.reloadAndOpenDrawer();
    await coverLookupActions.waitForTaskStatus(taskTitle, '1 covers found');
    await coverLookupActions.openTask(taskTitle);
    await coverLookupActions.waitForModalReady({ timeout: 10000 });
    await coverLookupActions.waitForModalResultsReady({ timeout: 10000 });
    expect(await coverLookupActions.readRemoteCandidateIds()).toEqual(partialCandidateIds);
    await coverLookupActions.expectNoPostgresConflictError();

    const persistedSelectedRemoteCover = await coverLookupActions.readRemoteCandidateEvidence(
      selectedRemoteCandidateId,
    );
    const persistedCandidateSummary = (await coverLookupActions.readRemoteCandidateSummaries())
      .find((candidate) => candidate.id === selectedRemoteCandidateId);

    const modal = await coverLookupActions.inspectModalComponents();

    expect(modal.subtitle).toBe(Object.values(PARTIAL_COVER_LOOKUP_TARGET).join(' · '));
    expect(modal.hasFindBetterButton).toBe(true);
    expect(modal.hasSaveButton).toBe(true);
    expect(modal.hasManualInput).toBe(true);
    expect(modal.hasManualExtractButton).toBe(true);
    expect(modal.localCards).toBeGreaterThan(0);
    expect(modal.serviceCards).toBeGreaterThan(0);
    expect(modal.openLightboxButtons).toBeGreaterThan(1);
    expect(modal.savedRemoteCards).toBe(0);
    expect(modal.sectionTitles).toEqual([
      `LOCAL · ${modal.localCards} image${modal.localCards === 1 ? '' : 's'}`,
      `POSSIBLE MATCHES · ${partialCandidateIds.length} image${partialCandidateIds.length === 1 ? '' : 's'}`,
    ]);
    expect(modal.subsectionTitles).toEqual(expect.arrayContaining([
      'From services',
    ]));
    expect(modal.subsectionTitles).not.toContain('MANUAL LINKS');
    expect(modal.subsectionTitles).not.toContain('MANUAL LINKS - OTHER REMOTE ART');
    expect(modal.subsectionTitles).not.toContain('Cover Art Archive');
    expect(modal.subsectionTitles).not.toContain('OTHER COVER ART');

    const googleChip = modal.searchChips.find((chip) => chip.label.includes('Google'));
    const yandexChip = modal.searchChips.find((chip) => chip.label.includes('Yandex'));
    expect(googleChip?.href || '').toContain('google.com/search?tbm=isch');
    expect(yandexChip?.href || '').toContain('yandex.com/images/search?text=');

    expect(modal.activeLocalCover.sha256).toBeTruthy();
    // The first online cover is downloaded as the album's cover.jpg.
    expect(modal.activeLocalCover.coverPath).toMatch(/[\\/]cover\.jpg$/i);
    expect(persistedSelectedRemoteCover.sha256).toBe(selectedRemoteCover.sha256);
    expect(persistedCandidateSummary?.selected).toBe(false);
    // Owner 2026-12-06 (commit 36e19428f): a user's save of art the album already has selects that file, and a
    // larger download overwrites it in place: the fixture's online cover is the same artwork as cover.jpg, so
    // cover.jpg holds the download and no cover-existing backup is written.
    expect((await coverLookupActions.readLocalCoverNames()).filter((name) => /^cover-existing-/i.test(name)),
      'a same-art download overwrites cover.jpg in place and keeps no backup').toEqual([]);
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
});

test('FTC-COVERS-040 an online cover that cannot download keeps prior art, says so and keeps its notification', { tag: '@area:cover-providers' }, async ({
  appBarActions,
  coverLookupActions,
  galleryActions,
  trackModalActions,
}, testInfo) => {
  testInfo.setTimeout(180000);

  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  expect(await galleryActions.selectAlbumDetailsByIdentity(PARTIAL_COVER_LOOKUP_TARGET))
    .toEqual(PARTIAL_COVER_LOOKUP_TARGET);
  await trackModalActions.waitForLoadedSummary();
  const previousCover = await trackModalActions.trackModal.readDetailedCoverImageCheckpoint();
  expect(previousCover.complete).toBe(true);
  expect(previousCover.naturalWidth).toBeGreaterThan(0);

  await trackModalActions.openCoverLookup();
  await coverLookupActions.waitForModalReady();
  await coverLookupActions.setProviderFixtureMode('normal');
  await coverLookupActions.holdLaterProviderFixture();
  const started = await coverLookupActions.startSearch();
  const taskId = String(started.task?.id || '').trim();
  expect(taskId).not.toBe('');
  await coverLookupActions.waitForLaterProviderFixtureBlocked();
  await coverLookupActions.waitForPartialRemoteCandidates();
  const appleCandidate = (await coverLookupActions.readRemoteCandidateSummaries())
    .find((candidate) => /apple/i.test(candidate.source));
  expect(appleCandidate?.id).toBeTruthy();
  await coverLookupActions.selectRemoteCandidateById(appleCandidate.id);
  await coverLookupActions.setProviderFixtureMode('failed-image');

  // Owner 2026-12-05: one online cover saves as on main: Save is accepted and closes at once, the download
  // runs in the background, and a failure restores the prior art with a readable error.
  const saved = await coverLookupActions.saveSelectedRemoteCandidate({ timeout: 30000 });
  expect(String(saved.payload?.task?.id || '')).toBe(taskId);
  await expect(appBarActions.appBar.errorToasts).toHaveCount(1, { timeout: 30000 });
  await expect(appBarActions.appBar.errorToasts).toContainText(/failed|could not/i);
  await expect.poll(
    async () => (await trackModalActions.trackModal.readDetailedCoverImageCheckpoint()).productionSrc,
    { timeout: 30000 },
  ).toBe(previousCover.productionSrc);

  await trackModalActions.close();
  await coverLookupActions.openDrawer();
  await coverLookupActions.waitForDrawerOpen();
  const retainedTask = coverLookupActions.coverLookup.taskCardById(taskId);
  await expect(retainedTask).toHaveCount(1);
  await expect(retainedTask).not.toContainText('Art chosen');
  await coverLookupActions.setProviderFixtureMode('normal');
});

test('FTC-COVERS-035 persisted notification candidates remain visible and save after app restart', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  freshBrowserSession,
  galleryActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(180_000);
  let candidateId = '';
  let taskId = '';

  await stepLogger.step('Complete and persist a provider lookup before restart', async () => {
    await coverLookupActions.setProviderFixtureMode('selection-concurrency-a');
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(PROGRESSIVE_CANDIDATE_TARGET))
      .toEqual(PROGRESSIVE_CANDIDATE_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    const started = await coverLookupActions.startSearch();
    taskId = String(started.task?.id || '').trim();
    expect(taskId).not.toBe('');
    await coverLookupActions.waitForModalSearchCompleted();
    const candidates = await coverLookupActions.readRemoteCandidateSummaries();
    candidateId = String(candidates[0]?.id || '').trim();
    expect(candidateId).not.toBe('');
    await coverLookupActions.closeModal();
    await trackModalActions.close();
  });

  await stepLogger.step('Restart, show honest drawer loading, and reopen cached candidates', async () => {
    await page.goto('about:blank');
    await managedAppLifecycle.restart();
    const restarted = await freshBrowserSession.create();
    await restarted.galleryActions.goto();
    // UI-002 / UI-031 / NEW-006 (E2E backfill J-B): from the cold load on, the badge never shows a false zero and
    // no load-error alert appears, while the drawer opened before hydration settles to the real list.
    const hydration = await restarted.coverLookupActions.coverLookup.recordNotificationHydration();
    let hydrationFrames;
    try {
      const loading = await restarted.coverLookupActions.openDrawerAndObserveInitialLoading();
      expect(loading).toMatchObject({ loadingSeen: true, falseEmptySeen: false });
      await restarted.coverLookupActions.waitForTaskStatusById(taskId, /^[1-9]\d* covers? found$/);
      await restarted.coverLookupActions.waitForDrawerBadgeCountAtLeast(1);
      await restarted.galleryActions.waitForGalleryReady();
    } finally {
      hydrationFrames = await hydration.finish();
    }
    const settledIds = await restarted.coverLookupActions.readVisibleTaskIds();
    expect(new Set(settledIds).size, 'no notification row is listed twice').toBe(settledIds.length);
    await expect(restarted.coverLookupActions.coverLookup.drawerBadge).toHaveText(String(settledIds.length));
    expect(hydrationFrames.filter(frame => frame.badge === '0'), 'the badge never shows a false zero').toEqual([]);
    expect(hydrationFrames.filter(frame => frame.errors > 0), 'no notification load-error alert').toEqual([]);
    expect(hydrationFrames.filter(frame => frame.ids.length !== new Set(frame.ids).size),
      'no frame lists a notification twice').toEqual([]);

    await restarted.coverLookupActions.openTask(PROGRESSIVE_CANDIDATE_TARGET.album);
    await restarted.coverLookupActions.waitForModalReady();
    await restarted.coverLookupActions.coverLookup.waitForDrawerState(true);
    await restarted.coverLookupActions.waitForRemoteCandidateId(candidateId);
    await expect(
      restarted.coverLookupActions.coverLookup.remoteCoverCardById(candidateId),
    ).toBeVisible();

      await restarted.coverLookupActions.selectRemoteCandidateById(candidateId);
      const [findBetterBox, cancelBox, saveBox] = await Promise.all([
        restarted.coverLookupActions.coverLookup.findBetterButton.boundingBox(),
        restarted.coverLookupActions.coverLookup.cancelButton.boundingBox(),
        restarted.coverLookupActions.coverLookup.saveRemoteButton.boundingBox(),
      ]);
      expect(findBetterBox).not.toBeNull();
      expect(cancelBox).not.toBeNull();
      expect(saveBox).not.toBeNull();
      expect(Math.abs(cancelBox.y - findBetterBox.y)).toBeLessThanOrEqual(1);
      expect(Math.abs(saveBox.y - findBetterBox.y)).toBeLessThanOrEqual(1);
      expect(cancelBox.x).toBeGreaterThan(findBetterBox.x + findBetterBox.width);
      expect(saveBox.x).toBeGreaterThan(cancelBox.x + cancelBox.width);
      const saved = await restarted.coverLookupActions.saveSelectedRemoteCandidate();
    expect(saved.candidateId).toBe(candidateId);
    await restarted.coverLookupActions.waitForTaskStatusById(taskId, 'Art chosen', {
      timeout: 120_000,
    });
    await restarted.coverLookupActions.closeDrawer();
  });
});

test('FTC-COVERS-019 Spotify stays linked while a downloadable provider reopens locally', { tag: '@area:cover-providers' }, async ({
  galleryActions,
  coverLookupActions,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  let spotifyCandidate = null;
  let appleCandidate = null;
  let baselineLocalCover = null;

  await stepLogger.step('Open fixture-seeded provider candidates without starting a search', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(PROVIDER_STORAGE_POLICY_TARGET))
      .toEqual(PROVIDER_STORAGE_POLICY_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    baselineLocalCover = await coverLookupActions.readActiveLocalCoverEvidence();
    expect(baselineLocalCover.image.sha256).toBeTruthy();
    const candidates = await coverLookupActions.readRemoteCandidateSummaries();
    spotifyCandidate = candidates.find(
      (candidate) => candidate.source.toLocaleLowerCase() === 'spotify',
    );
    appleCandidate = candidates.find(
      (candidate) => candidate.source === 'Apple Music',
    );
    expect(spotifyCandidate?.id).toBeTruthy();
    expect(appleCandidate?.id).toBeTruthy();
  });

  await stepLogger.step('Save Spotify and retain it as the selected linked remote cover', async () => {
    const payload = await coverLookupActions.selectRemoteCandidateByIdAndSave(spotifyCandidate.id);
    expect(payload.remoteSource).toBe('spotify');
    const reopened = await coverLookupActions.reopenOnceAndReadSavedRemoteCover(
      () => trackModalActions.openCoverLookup(),
      'SPOTIFY',
      spotifyCandidate.id,
    );
    expect(reopened.source).toBe('SPOTIFY');
    const reopenedSpotify = reopened.remoteCandidates
      .find((candidate) => candidate.id === spotifyCandidate.id);
    expect(reopenedSpotify?.selected).toBe(false);
  });

  await stepLogger.step('Save Apple and reopen canonical local art with no selected remote card', async () => {
    const payload = await coverLookupActions.selectRemoteCandidateByIdAndSave(appleCandidate.id);
    expect(payload.savedCoverPath).toMatch(/[\\/]cover\.jpg$/i);
    expect(payload.remoteSource).toBe('apple');
    const reopened = await coverLookupActions.reopenOnceAndReadCanonicalLocalCover(
      () => trackModalActions.openCoverLookup(),
    );
    const activeLocalCover = reopened.activeLocalCover;
    expect(activeLocalCover.sourcePath).toMatch(/[\\/]cover\.jpg$/i);
    const reopenedApple = reopened.remoteCandidates
      .find((candidate) => candidate.id === appleCandidate.id);
    expect(reopenedApple?.selected).toBe(false);
    expect(reopened.remoteCandidates.some((candidate) => candidate.selected)).toBe(false);
    // The replaced cover.jpg is kept once as its backup. A folder still being re-listed after the save answers
    // with its previous listing first (owner, 2026-11-18); the page shows the new listing once it is complete.
    await expect.poll(async () => (await coverLookupActions.readLocalCoverNames())
      .filter((name) => /^cover-existing-/i.test(name)), {
      message: 'the replaced cover.jpg is listed once as its backup after the Apple save',
      timeout: 15000,
    }).toHaveLength(1);
    const localCovers = await coverLookupActions.readLocalCoverCandidates();
    expect(localCovers.filter((candidate) => candidate.isActive).map((candidate) => candidate.name))
      .toEqual(['cover.jpg']);
    const reserveCover = localCovers.find((candidate) => /^cover-existing-/i.test(candidate.name));
    expect(reserveCover?.image.sha256).toBe(baselineLocalCover.image.sha256);
    await expect(coverLookupActions.coverLookup.savedRemoteCoverCards, 'no linked remote cover is shown once the saved listing is complete')
      .toHaveCount(0);
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
});

test('FTC-COVERS-039 stale split identity stays open and chooses an exact current release', { tag: '@area:cover-providers' }, async ({
  freshBrowserSession,
  page,
  galleryActions,
  trackModalActions,
  coverLookupActions,
  tagEditorActions,
}) => {
  let splitApplied = false;
  let taskId = '';
  let candidateId = '';
  let staleSession = null;
  try {
    const artistUrl = `/?surface=albums&artist=${encodeURIComponent(SPLIT_FIXTURE.artist)}`;
    const sourceIdentity = {
      album: SPLIT_FIXTURE.album,
      artist: SPLIT_FIXTURE.artist,
      year: SPLIT_FIXTURE.year,
    };
    await galleryActions.goto(artistUrl);
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(sourceIdentity))
      .toEqual(sourceIdentity);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    await coverLookupActions.setProviderFixtureMode('split-identity');
    const task = await coverLookupActions.startSearch();
    taskId = String(task.task?.id || '').trim();
    expect(taskId).not.toBe('');
    await coverLookupActions.waitForRemoteCandidateCountAtLeast(1, { timeout: 120_000 });
    const candidates = await coverLookupActions.readRemoteCandidateSummaries();
    candidateId = String(candidates[0]?.id || '').trim();
    expect(candidateId).not.toBe('');
    await coverLookupActions.closeModal();
    await trackModalActions.closeIfOpen();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForTaskStatusById(taskId, /^[1-9]\d* covers? found$/);
    await coverLookupActions.closeDrawer();

    staleSession = await freshBrowserSession.create();
    await staleSession.galleryActions.goto(artistUrl);
    await staleSession.galleryActions.waitForGalleryReady();
    await staleSession.galleryActions.waitForAlbumVisibleUnderHeading(
      SPLIT_FIXTURE.artist,
      SPLIT_FIXTURE.album,
    );
    // Holding the source album open keeps this session stale until its own refresh,
    // so a status poll between the split and a click cannot skip the chooser.
    expect(await staleSession.galleryActions.selectAlbumDetailsByIdentity(sourceIdentity))
      .toEqual(sourceIdentity);
    await staleSession.trackModalActions.waitForLoadedSummary();
    const staleUrl = staleSession.page.url();
    const staleNavigations = [];
    staleSession.page.on('framenavigated', (frame) => {
      if (frame === staleSession.page.mainFrame()) staleNavigations.push(frame.url());
    });

    await tagEditorActions.openForAlbum({
      album: SPLIT_FIXTURE.album,
      artist: SPLIT_FIXTURE.artist,
      expectedTrackCount: 16,
      galleryActions,
      trackModalActions,
      year: SPLIT_FIXTURE.year,
    });
    await tagEditorActions.selectTracksByFilenames(SPLIT_FIXTURE.filenames);
    await tagEditorActions.setAlbumName(SPLIT_FIXTURE.splitAlbum);
    await tagEditorActions.applyAndWaitForSavedFiles();
    splitApplied = true;
    await trackModalActions.closeIfOpen();

    // Album Details opened from a gallery card never asks: it keeps the exact source
    // release, and the gallery shows the split release as its own card.
    await expect.poll(
      async () => (await staleSession.trackModalActions.readTrackTitles()).length,
      { timeout: 60_000 },
    ).toBe(16 - SPLIT_FIXTURE.filenames.length);
    await expect(staleSession.trackModalActions.trackModal.title).toContainText(SPLIT_FIXTURE.album);
    await expect(staleSession.trackModalActions.trackModal.title).not.toContainText(SPLIT_FIXTURE.splitAlbum);
    await expect(staleSession.trackModalActions.trackModal.splitChooser).toHaveCount(0);
    await staleSession.trackModalActions.closeIfOpen();
    // The gallery behind the modal picked up the split release by itself.
    await staleSession.galleryActions.waitForAlbumVisibleUnderHeading(
      SPLIT_FIXTURE.artist,
      SPLIT_FIXTURE.splitAlbum,
    );
    expect(staleSession.page.url()).toBe(staleUrl);
    expect(staleNavigations).toEqual([]);
    await staleSession.galleryActions.selectAlbumDetailsByIdentity({
      ...sourceIdentity,
      album: SPLIT_FIXTURE.splitAlbum,
    });
    const splitSummary = await staleSession.trackModalActions.waitForInteractiveSummary();
    expect(splitSummary.title).toContain(SPLIT_FIXTURE.splitAlbum);
    expect(splitSummary.trackRows).toBe(SPLIT_FIXTURE.filenames.length);
    await staleSession.trackModalActions.closeIfOpen();

    await coverLookupActions.openDrawer();
    await coverLookupActions.openTaskWithKeyboard(SPLIT_FIXTURE.album, 'Enter');
    const selector = coverLookupActions.coverLookup.splitReleaseChooser;
    await expect(selector).toBeVisible();
    await expect(coverLookupActions.coverLookup.modal).toBeHidden();
    await expect(coverLookupActions.coverLookup.splitReleaseChoices).toHaveCount(2);
    await expect(coverLookupActions.coverLookup.splitReleaseOpenButton).toBeDisabled();
    const requestPromise = page.waitForRequest((request) => (
      request.method() === 'POST'
      && new URL(request.url()).pathname === '/utilities/cover-lookup/gallery'
      && request.postDataJSON()?.album?.name === SPLIT_FIXTURE.splitAlbum
    ));
    await coverLookupActions.coverLookup.splitReleaseChoiceByTitle(SPLIT_FIXTURE.splitAlbum).click();
    await coverLookupActions.coverLookup.splitReleaseOpenButton.click();
    const request = await requestPromise;

    await expect(coverLookupActions.coverLookup.modal).toBeVisible();
    await coverLookupActions.waitForModalResultsReady();
    await expect(selector).toHaveCount(0);
    await expect(coverLookupActions.coverLookup.modalSubtitle).toContainText(SPLIT_FIXTURE.splitAlbum);
    expect(request.postDataJSON()).toMatchObject({ task_id: taskId });
    await expect(page.getByText('Lookup task does not belong to this album')).toHaveCount(0);
    await coverLookupActions.waitForRemoteCandidateId(candidateId);
    const saved = await coverLookupActions.selectRemoteCandidateByIdAndSave(candidateId);
    expect(saved).toMatchObject({ candidateId, lookupTaskId: taskId });
  } finally {
    await coverLookupActions.closeDrawer();
    await trackModalActions.closeIfOpen();
    if (splitApplied) {
      await tagEditorActions.openForAlbum({
        album: SPLIT_FIXTURE.splitAlbum,
        artist: SPLIT_FIXTURE.artist,
        expectedTrackCount: SPLIT_FIXTURE.filenames.length,
        galleryActions,
        trackModalActions,
        year: SPLIT_FIXTURE.year,
      });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(SPLIT_FIXTURE.album);
      await tagEditorActions.applyAndWaitForSavedFiles();
      await trackModalActions.closeIfOpen();
    }
    if (taskId) {
      await coverLookupActions.openDrawer();
      await coverLookupActions.clearTask(SPLIT_FIXTURE.album);
      await coverLookupActions.closeDrawer();
    }
  }
});

test('FTC-COVERS-041 unhydrated notification opens the optimistic split chooser immediately', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(180_000);
  const splitFilenames = [12, 13, 14, 15, 16].map(
    (number) => `${String(number).padStart(2, '0')}. Студийная запись ${number}.mp3`,
  );
  const artistUrl = `/?surface=albums&artist=${encodeURIComponent(SPLIT_FIXTURE.artist)}`;
  let splitApplied = false;
  let taskId = '';
  try {
    await galleryActions.goto(artistUrl);
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity({
      album: SPLIT_FIXTURE.album,
      artist: SPLIT_FIXTURE.artist,
      year: SPLIT_FIXTURE.year,
    })).toEqual({
      album: SPLIT_FIXTURE.album,
      artist: SPLIT_FIXTURE.artist,
      year: SPLIT_FIXTURE.year,
    });
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    await coverLookupActions.setProviderFixtureMode('split-identity');
    const task = await coverLookupActions.startSearch();
    taskId = String(task.task?.id || '').trim();
    expect(taskId).not.toBe('');
    await coverLookupActions.waitForModalSearchCompleted();
    await coverLookupActions.closeModal();
    await trackModalActions.closeIfOpen();

    // Reload without opening Notifications: the persisted task is not hydrated in client state.
    await galleryActions.goto(artistUrl);
    await galleryActions.waitForGalleryReady();
    await tagEditorActions.openForAlbum({
      album: SPLIT_FIXTURE.album,
      artist: SPLIT_FIXTURE.artist,
      expectedTrackCount: 16,
      galleryActions,
      trackModalActions,
      year: SPLIT_FIXTURE.year,
    });
    await tagEditorActions.selectTracksByFilenames(splitFilenames);
    await tagEditorActions.setAlbumName(SPLIT_FIXTURE.splitAlbum);
    const edit = await tagEditorActions.applyAndObserveOptimisticState({
      expectedField: 'album',
      expectedFilenames: splitFilenames,
      expectedValue: SPLIT_FIXTURE.splitAlbum,
      readOptimisticState: async (phase) => {
        if (phase !== 'before-edit-response') return { phase };
        splitApplied = true;
        await trackModalActions.closeIfOpen();
        await coverLookupActions.openDrawer();
        await coverLookupActions.waitForDrawerOpen();
        await coverLookupActions.openTask(SPLIT_FIXTURE.album);
        await expect(coverLookupActions.coverLookup.modal).toBeHidden();
        await expect(coverLookupActions.coverLookup.splitReleaseChooser).toBeVisible();
        await expect(coverLookupActions.coverLookup.splitReleaseChoices).toHaveCount(2);
        await expect(coverLookupActions.coverLookup.splitReleaseOpenButton).toBeDisabled();
        return {
          phase,
          releaseNames: await coverLookupActions.coverLookup.splitReleaseChoices
            .allTextContents(),
        };
      },
    });
    expect(edit.optimisticState.phase).toBe('before-edit-response');
    expect(edit.optimisticState.releaseNames.join(' ')).toContain(SPLIT_FIXTURE.album);
    expect(edit.optimisticState.releaseNames.join(' ')).toContain(SPLIT_FIXTURE.splitAlbum);
  } finally {
    if (await coverLookupActions.coverLookup.splitReleaseChooser.isVisible()) {
      await coverLookupActions.coverLookup.splitReleaseChooser
        .getByRole('button', { name: 'Close', exact: true })
        .click();
    }
    if (await coverLookupActions.coverLookup.modal.isVisible()) {
      await coverLookupActions.closeModal();
    }
    await coverLookupActions.closeDrawer();
    await trackModalActions.closeIfOpen();
    if (splitApplied) {
      await tagEditorActions.openForAlbum({
        album: SPLIT_FIXTURE.splitAlbum,
        artist: SPLIT_FIXTURE.artist,
        expectedTrackCount: splitFilenames.length,
        galleryActions,
        trackModalActions,
        year: SPLIT_FIXTURE.year,
      });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(SPLIT_FIXTURE.album);
      await tagEditorActions.applyAndWaitForSavedFiles();
      await trackModalActions.closeIfOpen();
    }
    if (taskId) {
      await coverLookupActions.openDrawer();
      await coverLookupActions.clearTask(SPLIT_FIXTURE.album);
      await coverLookupActions.closeDrawer();
    }
  }
});

// UI-5 (owner, 11-17): search the album, trigger a cover search, split it in Edit Tags, open the notification:
// the split chooser must show, not Cover Look Up. The owner repeats it after merging the split back.
// Owner (round 13): opened on a page that does not know its album was split, a card whose tracks now belong to
// two albums waits for its gallery answer and goes straight to the release chooser: Cover Look Up never shows.
test('FTC-COVERS-060 a split notification opened on a fresh page goes to the release chooser without showing Cover Look Up', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(300_000);
  const lookup = coverLookupActions.coverLookup;
  const splitFilenames = [12, 13, 14, 15, 16].map(
    (number) => `${String(number).padStart(2, '0')}. Студийная запись ${number}.mp3`,
  );
  const searchUrl = `/?surface=albums&q=${encodeURIComponent(SPLIT_FIXTURE.album)}`;
  const identity = { album: SPLIT_FIXTURE.album, artist: SPLIT_FIXTURE.artist, year: SPLIT_FIXTURE.year };
  const editAlbum = async ({ album, trackCount, filenames, newName }) => {
    await tagEditorActions.openForAlbum({
      ...identity, album, expectedTrackCount: trackCount, galleryActions, trackModalActions,
    });
    if (filenames) await tagEditorActions.selectTracksByFilenames(filenames);
    else await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(newName);
    await tagEditorActions.applyAndWaitForSavedFiles();
    await trackModalActions.closeIfOpen();
  };
  let split = false;
  let taskId = '';
  try {
    await galleryActions.goto(searchUrl);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity(identity);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    await coverLookupActions.setProviderFixtureMode('split-identity');
    const task = await coverLookupActions.startSearch();
    taskId = String(task.task?.id || '').trim();
    expect(taskId).not.toBe('');
    await coverLookupActions.waitForModalSearchCompleted();
    await coverLookupActions.closeModal();
    await trackModalActions.closeIfOpen();
    await editAlbum({
      album: SPLIT_FIXTURE.album, trackCount: 16, filenames: splitFilenames, newName: SPLIT_FIXTURE.splitAlbum,
    });
    split = true;

    // A fresh page knows nothing of the split; only the card's summary says its tracks now span two albums.
    await page.reload({ waitUntil: 'domcontentloaded' });
    await galleryActions.waitForGalleryReady();
    await coverLookupActions.openDrawer();
    const opening = await lookup.startOpeningObservation();
    let shown;
    try {
      await coverLookupActions.openTaskById(taskId);
      await expect(lookup.splitReleaseChooser).toBeVisible({ timeout: 10_000 });
      await expect(lookup.splitReleaseChoices).toHaveCount(2);
    } finally {
      shown = await lookup.finishOpeningObservation(opening);
    }
    expect(shown, `Cover Look Up showed before the chooser: ${JSON.stringify(shown.slice(0, 3))}`).toEqual([]);
    await expect(lookup.modal).toBeHidden();
    await expect(lookup.taskOpeningSpinnerById(taskId)).toHaveCount(0);
    await lookup.splitReleaseChooser.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(lookup.splitReleaseChooser).toBeHidden();
  } finally {
    if (await lookup.splitReleaseChooser.isVisible()) {
      await lookup.splitReleaseChooser.getByRole('button', { name: 'Close', exact: true }).click();
    }
    if (await lookup.modal.isVisible()) await coverLookupActions.closeModal();
    await coverLookupActions.closeDrawer();
    await trackModalActions.closeIfOpen();
    if (split) {
      await editAlbum({
        album: SPLIT_FIXTURE.splitAlbum, trackCount: splitFilenames.length, newName: SPLIT_FIXTURE.album,
      });
    }
    if (taskId) {
      await coverLookupActions.openDrawer();
      await coverLookupActions.clearTask(SPLIT_FIXTURE.album);
      await coverLookupActions.closeDrawer();
    }
  }
});

test('FTC-COVERS-049 an in-app split from search results opens the split chooser from the notification', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(300_000);
  const lookup = coverLookupActions.coverLookup;
  const splitFilenames = [12, 13, 14, 15, 16].map(
    (number) => `${String(number).padStart(2, '0')}. Студийная запись ${number}.mp3`,
  );
  const searchUrl = `/?surface=albums&q=${encodeURIComponent(SPLIT_FIXTURE.album)}`;
  const identity = { album: SPLIT_FIXTURE.album, artist: SPLIT_FIXTURE.artist, year: SPLIT_FIXTURE.year };
  const editAlbum = async ({ album, trackCount, filenames, newName }) => {
    await tagEditorActions.openForAlbum({
      ...identity, album, expectedTrackCount: trackCount, galleryActions, trackModalActions,
    });
    if (filenames) await tagEditorActions.selectTracksByFilenames(filenames);
    else await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(newName);
    await tagEditorActions.applyAndWaitForSavedFiles();
    await trackModalActions.closeIfOpen();
  };
  const expectChooserFromNotification = async () => {
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.openTask(SPLIT_FIXTURE.album);
    await expect(lookup.splitReleaseChooser).toBeVisible({ timeout: 10_000 });
    await expect(lookup.modal).toBeHidden();
    await expect(lookup.splitReleaseChoices).toHaveCount(2);
    const names = (await lookup.splitReleaseChoices.allTextContents()).join(' ');
    expect(names).toContain(SPLIT_FIXTURE.album);
    expect(names).toContain(SPLIT_FIXTURE.splitAlbum);
    await lookup.splitReleaseChooser.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(lookup.splitReleaseChooser).toBeHidden();
    await coverLookupActions.closeDrawer();
  };
  let split = false;
  let taskId = '';
  try {
    await galleryActions.goto(searchUrl);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity(identity);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    await coverLookupActions.setProviderFixtureMode('split-identity');
    await coverLookupActions.holdLaterProviderFixture();
    const task = await coverLookupActions.startSearch();
    taskId = String(task.task?.id || '').trim();
    expect(taskId).not.toBe('');
    await coverLookupActions.closeModal();
    await trackModalActions.closeIfOpen();

    for (const round of ['first split', 'split after merging back']) {
      await test.step(round, async () => {
        await editAlbum({
          album: SPLIT_FIXTURE.album, trackCount: 16, filenames: splitFilenames, newName: SPLIT_FIXTURE.splitAlbum,
        });
        split = true;
        await expectChooserFromNotification();
        if (round === 'first split') {
          await editAlbum({
            album: SPLIT_FIXTURE.splitAlbum, trackCount: splitFilenames.length, newName: SPLIT_FIXTURE.album,
          });
          split = false;
        }
      });
    }
  } finally {
    await coverLookupActions.releaseLaterProviderFixture();
    if (await lookup.splitReleaseChooser.isVisible()) {
      await lookup.splitReleaseChooser.getByRole('button', { name: 'Close', exact: true }).click();
    }
    if (await lookup.modal.isVisible()) await coverLookupActions.closeModal();
    await coverLookupActions.closeDrawer();
    await trackModalActions.closeIfOpen();
    if (split) {
      await editAlbum({
        album: SPLIT_FIXTURE.splitAlbum, trackCount: splitFilenames.length, newName: SPLIT_FIXTURE.album,
      });
    }
    if (taskId) {
      await coverLookupActions.openDrawer();
      await coverLookupActions.clearTask(SPLIT_FIXTURE.album);
      await coverLookupActions.closeDrawer();
    }
  }
});

for (const chooseSplitRelease of [false, true]) {
  const flowLabel = chooseSplitRelease ? 'chosen split release' : 'unanswered split chooser';
  test(`FTC-COVERS-047 split re-merge redirects ${flowLabel} notification to the survivor`, {
    tag: ['@area:cover-providers', '@area:tag-edit'],
  }, async ({ coverLookupActions, galleryActions, tagEditorActions, trackModalActions }) => {
    test.setTimeout(240_000);
    const splitFilenames = [12, 13, 14, 15, 16].map(
      (number) => `${String(number).padStart(2, '0')}. Студийная запись ${number}.mp3`,
    );
    const artistUrl = `/?surface=albums&artist=${encodeURIComponent(SPLIT_FIXTURE.artist)}`;
    const lookup = coverLookupActions.coverLookup;
    let splitApplied = false;
    let taskId = '';
    try {
      await galleryActions.goto(artistUrl);
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.selectAlbumDetailsByIdentity({
        album: SPLIT_FIXTURE.album,
        artist: SPLIT_FIXTURE.artist,
        year: SPLIT_FIXTURE.year,
      })).toEqual({
        album: SPLIT_FIXTURE.album,
        artist: SPLIT_FIXTURE.artist,
        year: SPLIT_FIXTURE.year,
      });
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalResultsReady();
      await coverLookupActions.setProviderFixtureMode('split-identity');
      const task = await coverLookupActions.startSearch();
      taskId = String(task.task?.id || '').trim();
      expect(taskId).not.toBe('');
      await coverLookupActions.waitForModalSearchCompleted();
      await coverLookupActions.closeModal();
      await trackModalActions.closeIfOpen();

      await tagEditorActions.openForAlbum({
        album: SPLIT_FIXTURE.album,
        artist: SPLIT_FIXTURE.artist,
        expectedTrackCount: 16,
        galleryActions,
        trackModalActions,
        year: SPLIT_FIXTURE.year,
      });
      await tagEditorActions.selectTracksByFilenames(splitFilenames);
      await tagEditorActions.setAlbumName(SPLIT_FIXTURE.splitAlbum);
      expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
      splitApplied = true;
      await trackModalActions.closeIfOpen();

      await coverLookupActions.openDrawer();
      await coverLookupActions.openTask(SPLIT_FIXTURE.album);
      await expect(lookup.splitReleaseChooser).toBeVisible();
      await expect(lookup.splitReleaseChoices).toHaveCount(2);
      if (chooseSplitRelease) {
        await lookup.splitReleaseChoiceByTitle(SPLIT_FIXTURE.splitAlbum).click();
        await lookup.splitReleaseOpenButton.click();
        await expect(lookup.modal).toBeVisible();
        await expect(lookup.modalSubtitle).toContainText(SPLIT_FIXTURE.splitAlbum);
        await coverLookupActions.closeModal();
      } else {
        await lookup.splitReleaseChooser.getByRole('button', { name: 'Close', exact: true }).click();
      }
      await coverLookupActions.closeDrawer();

      await tagEditorActions.openForAlbum({
        album: SPLIT_FIXTURE.splitAlbum,
        artist: SPLIT_FIXTURE.artist,
        expectedTrackCount: splitFilenames.length,
        galleryActions,
        trackModalActions,
        year: SPLIT_FIXTURE.year,
      });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(SPLIT_FIXTURE.album);
      expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
      splitApplied = false;
      await trackModalActions.closeIfOpen();

      // Reopening Notifications hydrates the terminal task after save completion and watcher reconciliation.
      await coverLookupActions.openDrawer();
      await coverLookupActions.openTask(SPLIT_FIXTURE.album);
      await expect(lookup.splitReleaseChooser).toHaveCount(0);
      await expect(lookup.modal).toBeVisible();
      await coverLookupActions.waitForModalResultsReady();
      await expect(lookup.modalSubtitle).toContainText(SPLIT_FIXTURE.album);
      await expect(lookup.modalSubtitle).not.toContainText(SPLIT_FIXTURE.splitAlbum);
      await coverLookupActions.closeModal();
      await coverLookupActions.closeDrawer();
      await galleryActions.waitForGalleryReady();
      await coverLookupActions.openDrawer();
      await coverLookupActions.openTask(SPLIT_FIXTURE.album);
      await expect(lookup.splitReleaseChooser).toHaveCount(0);
      await expect(lookup.modal).toBeVisible();
      await coverLookupActions.waitForModalResultsReady();
      await expect(lookup.modalSubtitle).toContainText(SPLIT_FIXTURE.album);
      await expect(lookup.modalSubtitle).not.toContainText(SPLIT_FIXTURE.splitAlbum);
    } finally {
      if (await lookup.splitReleaseChooser.isVisible()) {
        await lookup.splitReleaseChooser.getByRole('button', { name: 'Close', exact: true }).click();
      }
      if (await lookup.modal.isVisible()) await coverLookupActions.closeModal();
      await coverLookupActions.closeDrawer();
      await trackModalActions.closeIfOpen();
      if (splitApplied) {
        await tagEditorActions.openForAlbum({
          album: SPLIT_FIXTURE.splitAlbum,
          artist: SPLIT_FIXTURE.artist,
          expectedTrackCount: splitFilenames.length,
          galleryActions,
          trackModalActions,
          year: SPLIT_FIXTURE.year,
        });
        await tagEditorActions.selectAllTracks();
        await tagEditorActions.setAlbumName(SPLIT_FIXTURE.album);
        await tagEditorActions.applyAndWaitForSavedFiles();
        await trackModalActions.closeIfOpen();
      }
      if (taskId) {
        await coverLookupActions.openDrawer();
        await coverLookupActions.clearTask(SPLIT_FIXTURE.album);
        await coverLookupActions.closeDrawer();
      }
    }
  });
}

test('FTC-COVERS-037 local cover deletion stays foreground, works, and persists after reopen', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(180_000);
  let deletedPath = '';
  let ownedPath = '';
  let taskId = '';
  const orderedPaths = (candidates) => candidates.slice().sort((left, right) => {
    const sortKey = (candidate) => {
      const [, width = '0', height = '0'] = candidate.resolution.match(/(\d+)\s*[x×]\s*(\d+)/i) || [];
      const numericWidth = Number(width);
      const numericHeight = Number(height);
      return [
        !(numericWidth > 0 && numericHeight > 0
          && Math.abs(numericWidth - numericHeight) / Math.max(numericWidth, numericHeight) <= 0.18),
        -(numericWidth * numericHeight),
        candidate.sourcePath.replaceAll('\\', '/').split('/').length,
        candidate.sourcePath.toLowerCase(),
      ];
    };
    const leftKey = sortKey(left);
    const rightKey = sortKey(right);
    for (let index = 0; index < leftKey.length; index += 1) {
      if (leftKey[index] < rightKey[index]) return -1;
      if (leftKey[index] > rightKey[index]) return 1;
    }
    return 0;
  }).map((item) => item.sourcePath);

  try {
    await stepLogger.step('Add and select local art, then reopen its notification without stale LOCAL cards', async () => {
      await galleryActions.goto(COVER_LOOKUP_FILTERED_URL);
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET))
        .toEqual(COVER_LOOKUP_TARGET);
      await trackModalActions.waitForLoadedSummary();
      const galleryRequest = page.waitForRequest((request) => (
        request.method() === 'POST'
        && new URL(request.url()).pathname === '/utilities/cover-lookup/gallery'
      ));
      await trackModalActions.openCoverLookup();
      const { album } = (await galleryRequest).postDataJSON();
      await coverLookupActions.waitForModalReady();
      const candidates = await coverLookupActions.readLocalCoverCandidates();
      const sourceCandidate = candidates.find((item) => (
        !item.isActive && /[\\/]Art[\\/]Back\.jpg$/i.test(item.sourcePath)
      ));
      expect(sourceCandidate).not.toBeUndefined();
      expect(candidates.find((item) => item.isActive)?.sourcePath).toBeTruthy();
      await coverLookupActions.setProviderFixtureMode('no-results');
      const task = await coverLookupActions.startSearch();
      taskId = String(task.task?.id || '').trim();
      expect(taskId).not.toBe('');
      await coverLookupActions.setProviderFixtureMode('normal');
      ownedPath = path.join(path.dirname(sourceCandidate.sourcePath), `delete-e2e-${process.pid}.jpg`);
      fs.copyFileSync(sourceCandidate.sourcePath, ownedPath);
      await coverLookupActions.closeModal();
      await trackModalActions.close();
      // A file added outside the app is listed once the watcher has seen it; a lookup opened before then shows
      // the listing the server had (FTC-COVERS-037 failed reopening ~0.85 s after the copy).
      await coverLookupActions.waitForServerLocalCoverListing(album, ownedPath);
      await coverLookupActions.openDrawer();
      await coverLookupActions.openTaskById(taskId);
      await coverLookupActions.waitForModalReady();
      await expect.poll(async () => (
        (await coverLookupActions.readLocalCoverCandidates())
          .map((candidate) => candidate.sourcePath)
      ), {
        message: 'Expected newly added local art on the first notification reopen.',
        timeout: 30_000,
      }).toContain(ownedPath);
      const ownedCandidates = await coverLookupActions.readLocalSectionCoverCandidates();
      const candidate = ownedCandidates.find((item) => item.sourcePath === ownedPath);
      expect(candidate).not.toBeUndefined();
      expect(fs.existsSync(candidate.sourcePath)).toBe(true);
      const expectedOwnedOrder = orderedPaths(ownedCandidates);
      expect(ownedCandidates.map((item) => item.sourcePath)).toEqual(expectedOwnedOrder);
      await coverLookupActions.waitForModalResultsReady();
      expect((await coverLookupActions.readLocalSectionCoverCandidates()).map((item) => item.sourcePath))
        .toEqual(expectedOwnedOrder);

      await coverLookupActions.selectLocalCoverBySourcePathAndSave(ownedPath);
      await coverLookupActions.openDrawer();
      // The save's outcome on its notification, before the notification is opened again.
      await coverLookupActions.waitForTaskStatusById(taskId, 'Art chosen');
      await coverLookupActions.waitForTaskCoverDecodedById(taskId);
      await coverLookupActions.openTaskById(taskId);
      await coverLookupActions.waitForModalReady();
      const selectedReopen = await coverLookupActions.readLocalSectionCoverCandidates();
      const selectedReopenPaths = selectedReopen.map((item) => item.sourcePath);
      // LOCAL art is already in its final order.
      expect(selectedReopenPaths).toEqual(orderedPaths(selectedReopen));
      expect(selectedReopenPaths).toContain(ownedPath);
      expect(selectedReopen.find((item) => item.sourcePath === ownedPath)?.isActive).toBe(true);
      // Owner 2026-12-06: the selection wrote nothing; the untouched cover.jpg keeps its own unselected card.
      const coverJpgCards = selectedReopen.filter((item) => item.name === 'cover.jpg');
      expect(coverJpgCards).toHaveLength(1);
      expect(coverJpgCards[0].sourcePath).toBe(path.join(path.dirname(path.dirname(ownedPath)), 'cover.jpg'));
      expect(coverJpgCards[0].isActive).toBe(false);
      expect(selectedReopen.filter((item) => item.isActive)).toHaveLength(1);

      deletedPath = ownedPath;
      const deleteFrames = await coverLookupActions.coverLookup.startLocalCoverOrderObservation();
      const result = await coverLookupActions.deleteLocalCoverBySourcePath(deletedPath);

      const afterDelete = await coverLookupActions.readLocalSectionCoverCandidates();
      const fallback = afterDelete.find((item) => item.isActive);
      // Owner (COVER-DELETE-SELECTED): from the first frame without the deleted card, the first remaining card is
      // the one selection, it never changes, and Save is already enabled.
      const deletedReference = await coverReferenceForPath(deletedPath);
      const fallbackReference = await coverReferenceForPath(fallback?.sourcePath);
      const framesAfterDelete = (await coverLookupActions.coverLookup.finishLocalCoverOrderObservation(deleteFrames))
        .filter((frame) => !frame.paths.includes(deletedReference));
      expect(framesAfterDelete.length).toBeGreaterThan(0);
      for (const frame of framesAfterDelete) {
        const detail = JSON.stringify(frame);
        expect(frame.paths.length, detail).toBe(afterDelete.length);
        expect(frame.activeIndexes.map((index) => frame.paths[index]), detail).toEqual([fallbackReference]);
        expect(frame.activeIndexes, detail).toEqual([0]);
        expect(frame.saveEnabled, detail).toBe(true);
      }
      const expectedDeletedOrder = orderedPaths(afterDelete);

      expect(result.stacking.confirmationZIndex).toBeGreaterThan(result.stacking.lookupZIndex);
      expect(result.stacking.confirmationOwnsTopElement).toBe(true);
      expect(fs.existsSync(deletedPath)).toBe(false);
      await expect(coverLookupActions.coverLookup.modal).toBeVisible();
      expect(afterDelete.map((item) => item.sourcePath)).toEqual(expectedDeletedOrder);
      expect(expectedDeletedOrder).not.toContain(deletedPath);
      expect(fallback?.sourcePath).toBeTruthy();
      expect(fallback?.sourcePath).not.toBe(deletedPath);
      await expect(coverLookupActions.coverLookup.saveRemoteButton).toBeEnabled();
      expect(await coverLookupActions.coverLookup.readOtherArtLocalPaths()).not.toContain(deletedPath);

      const fallbackSaveResponse = page.waitForResponse((response) => (
        response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/cover-lookup/local-select'
      ));
      await coverLookupActions.coverLookup.saveRemoteButton.click();
      expect((await (await fallbackSaveResponse).json()).ok).toBe(true);
      await expect(coverLookupActions.coverLookup.modal).toBeHidden();

      await coverLookupActions.openDrawer();
      await coverLookupActions.openTaskById(taskId);
      await coverLookupActions.waitForModalReady();
      const deletedReopen = await coverLookupActions.readLocalSectionCoverCandidates();
      expect(deletedReopen.map((item) => item.sourcePath)).toEqual(orderedPaths(deletedReopen));
      expect(deletedReopen.map((item) => item.sourcePath)).not.toContain(deletedPath);
      expect(deletedReopen.find((item) => item.isActive)?.sourcePath).toBe(fallback.sourcePath);
      expect(await coverLookupActions.coverLookup.readOtherArtLocalPaths()).not.toContain(deletedPath);
    });

    await stepLogger.step('Reload and prove the deleted local cover does not return', async () => {
      await coverLookupActions.closeModal();
      await trackModalActions.closeIfOpen();
      await page.reload({ waitUntil: 'domcontentloaded' });
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET))
        .toEqual(COVER_LOOKUP_TARGET);
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalReady();
      const reopened = await coverLookupActions.readLocalCoverCandidates();
      expect(reopened.map((candidate) => candidate.sourcePath)).not.toContain(deletedPath);
      expect(fs.existsSync(deletedPath)).toBe(false);
      await coverLookupActions.closeModal();
      await trackModalActions.close();
      await coverLookupActions.openDrawer();
      const taskCard = coverLookupActions.coverLookup.taskCardById(taskId);
      await taskCard.getByRole('button', { name: 'Delete notification', exact: true }).click();
      await expect(taskCard).toHaveCount(0);
      await coverLookupActions.closeDrawer();
    });
  } finally {
    await coverLookupActions.setProviderFixtureMode('normal');
    if (ownedPath && fs.existsSync(ownedPath)) fs.unlinkSync(ownedPath);
  }
});

// Owner 2026-12-06: every local file is its own card and a selection writes nothing, so cover.jpg keeps its own
// picture and card beside the selected file, which alone is marked selected.
function expectSelectedSourceBesideCoverJpg(candidates, selected, originalCover) {
  const coverJpgPath = originalCover.sourcePath;
  const source = candidates.filter((candidate) => candidate.sourcePath === selected.sourcePath);
  const coverJpg = candidates.filter((candidate) => candidate.sourcePath === coverJpgPath);
  expect(source).toHaveLength(1);
  expect(coverJpg).toHaveLength(1);
  expect(source[0].name).toBe(selected.name);
  expect(coverJpg[0].name).toBe('cover.jpg');
  expect(source[0].isActive).toBe(true);
  expect(coverJpg[0].isActive).toBe(false);
  expect(coverJpg[0].image.sha256).toBe(originalCover.image.sha256);
}

test('FTC-COVERS-011 selected local art remains authoritative after rescan and app restart', { tag: '@area:cover-providers' }, async ({
  appBarActions,
  coverLookupActions,
  freshBrowserSession,
  galleryActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(180_000);

  const testStartedAtMs = Date.now();
  let originalActiveCover = null;
  let selectedLocalCover = null;
  let initialUnusedCandidatePaths = [];
  let selectedCoverPath = '';
  let originalPreviewHash = '';
  let originalPreviewRevision = '';
  let selectedPreviewHash = '';
  let selectedPreviewRevision = '';
  let selectedSourceFullSizeHash = '';
  let filteredPathAndSearch = '';
  let restartedSession = null;

  await stepLogger.step('Require the managed isolated Postgres app before changing fixture cover files', async () => {
    expect(process.env.PLAYWRIGHT_MANAGED_APP).toBe('1');
    const tempRoot = path.resolve(String(process.env.ALBUM_HAVEN_E2E_TEMP_ROOT || ''));
    const controlDirectory = path.resolve(
      String(process.env.ALBUM_HAVEN_E2E_RESTART_CONTROL_DIR || ''),
    );
    const relativeControlDirectory = path.relative(tempRoot, controlDirectory);
    expect(String(process.env.ALBUM_HAVEN_E2E_TEMP_ROOT || '')).not.toBe('');
    expect(String(process.env.ALBUM_HAVEN_E2E_RESTART_CONTROL_DIR || '')).not.toBe('');
    expect(relativeControlDirectory).not.toBe('');
    expect(relativeControlDirectory.startsWith('..')).toBe(false);
    expect(path.isAbsolute(relativeControlDirectory)).toBe(false);
    const databaseUrl = new URL(String(process.env.ALBUM_HAVEN_FAKE_E2E_DATABASE_URL || ''));
    expect(databaseUrl.pathname).toMatch(
      /^\/album_haven_(?:fake_e2e|ci_[a-z0-9]+(?:_[a-z0-9]+)*)$/,
    );
  });

  await stepLogger.step('Open filtered Crack The Skye results with canonical cover.jpg active and record the nested candidates', async () => {
    await galleryActions.goto(COVER_LOOKUP_FILTERED_URL);
    await galleryActions.waitForGalleryReady();
    const filteredLocation = new URL(page.url());
    filteredPathAndSearch = `${filteredLocation.pathname}${filteredLocation.search}`;
    expect(filteredPathAndSearch).toBe(COVER_LOOKUP_FILTERED_URL);
    await galleryActions.scrollToAlbumUnderHeading(
      COVER_LOOKUP_TARGET.artist,
      COVER_LOOKUP_TARGET.album,
    );
    const originalCardCover = await coverLookupActions.readDisplayedImageEvidence(
      galleryActions.albumCoverByName(COVER_LOOKUP_TARGET.album),
      'initial gallery card canonical cover',
    );
    expect(originalCardCover.coverPath).toMatch(/[\\/]cover\.jpg$/i);
    originalPreviewHash = originalCardCover.sha256;
    originalPreviewRevision = originalCardCover.coverRevision;
    expect(originalPreviewHash).not.toBe('');
    expect(originalPreviewRevision).not.toBe('');
    expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET))
      .toEqual(COVER_LOOKUP_TARGET);
    expect((await trackModalActions.waitForLoadedSummary()).title)
      .toBe('Mastodon • Crack The Skye • 2009');
    const originalDetailCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'initial detail canonical cover',
    );
    expect(originalDetailCover.coverPath).toMatch(/[\\/]cover\.jpg$/i);
    expect(originalDetailCover.sha256).toBe(originalPreviewHash);
    expect(originalDetailCover.coverRevision).toBe(originalPreviewRevision);
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await expect(coverLookupActions.coverLookup.saveRemoteButton).toBeDisabled();
    const candidates = await coverLookupActions.readLocalCoverCandidates();
    initialUnusedCandidatePaths = candidates
      .filter((candidate) => !candidate.isActive)
      .map((candidate) => candidate.sourcePath)
      .sort();
    expect(candidates.some((candidate) => (
      /[\\/]album-haven-preview(?:-[^\\/]*)?\.[^.\\/]+$/i.test(candidate.sourcePath)
    ))).toBe(false);
    originalActiveCover = candidates.find((candidate) => candidate.isActive) || null;
    selectedLocalCover = candidates.find((candidate) => (
      !candidate.isActive && /[\\/]Art[\\/]Front\.jpg$/i.test(candidate.sourcePath)
    )) || null;
    const originalBytesDuplicate = candidates.find((candidate) => (
      /[\\/]Art[\\/]CD\.JPG$/i.test(candidate.sourcePath)
    )) || null;
    const competingBackCover = candidates.find((candidate) => (
      /[\\/]Art[\\/]Back\.jpg$/i.test(candidate.sourcePath)
    )) || null;
    expect(originalActiveCover).not.toBeNull();
    expect(originalActiveCover.sourcePath).toMatch(/[\\/]cover\.jpg$/i);
    expect(selectedLocalCover).not.toBeNull();
    expect(originalBytesDuplicate).not.toBeNull();
    expect(competingBackCover).not.toBeNull();
    expect(originalActiveCover.image.sha256).not.toBe('');
    expect(originalActiveCover.image.sha256).toBe(originalPreviewHash);
    expect(originalPreviewRevision.toLowerCase())
      .toBe(originalActiveCover.image.coverRevision.toLowerCase());
    expect(selectedLocalCover.image.sha256).not.toBe('');
    expect(originalBytesDuplicate.image.sha256).toBe(originalActiveCover.image.sha256);
    expect(competingBackCover.image.sha256).not.toBe('');
    expect(selectedLocalCover.image.sha256).not.toBe(originalActiveCover.image.sha256);
    expect(competingBackCover.image.sha256).not.toBe(originalActiveCover.image.sha256);
    expect(competingBackCover.image.sha256).not.toBe(selectedLocalCover.image.sha256);
    expect(selectedLocalCover.sourcePath).not.toBe(originalActiveCover.sourcePath);
  });

  // Owner-approved 2026-11-30: previews follow the storage setting, Art subfolders included. Under the
  // default album_folders policy the nested Art/Front.jpg preview is written beside its source, never to app data.
  await stepLogger.step('Keep nested local-cover previews next to their source per the storage setting', async () => {
    const tempRoot = path.resolve(String(process.env.ALBUM_HAVEN_E2E_TEMP_ROOT || ''));
    expect(String(process.env.ALBUM_HAVEN_E2E_TEMP_ROOT || '')).not.toBe('');
    expect(selectedLocalCover.sourcePath).toMatch(/[\\/]Art[\\/]Front\.jpg$/i);
    const previewsUnder = (folder, sinceMs = 0) => (fs.existsSync(folder)
      ? fs.readdirSync(folder, { recursive: true })
        .map((name) => path.join(folder, String(name)))
        .filter((file) => fs.statSync(file).isFile() && fs.statSync(file).mtimeMs >= sinceMs)
      : []);
    // An earlier case in this shard may already have written the same preview, so any preview here counts.
    const nestedPreviewRoot = path.join(path.dirname(selectedLocalCover.sourcePath), '.album-haven');
    expect(previewsUnder(nestedPreviewRoot).length).toBeGreaterThan(0);
    // Only previews this case wrote count against app data; earlier cases in the shard are not its evidence.
    expect(previewsUnder(path.join(tempRoot, 'app-data', 'display-cover-cache'), testStartedAtMs)).toEqual([]);
  });

  await stepLogger.step('Select nested Front.jpg in place as the cover and verify every immediate surface', async () => {
    const saved = await coverLookupActions.selectLocalCoverByNameAndSave(
      selectedLocalCover.name,
      { stableCoverLocator: trackModalActions.trackModal.detailedCoverImage },
    );
    await expect(coverLookupActions.coverLookup.modal).toBeHidden();
    expect(saved.immediateCoverState).not.toBeNull();
    expect(saved.candidate.sourcePath).toBe(selectedLocalCover.sourcePath);
    expect(saved.candidate.image.sha256).toBe(selectedLocalCover.image.sha256);
    expect(saved.candidateFullSize.coverPath).toBe(selectedLocalCover.sourcePath);
    expect(saved.candidateFullSize.sha256).toMatch(/^[A-F0-9]{64}$/);
    selectedSourceFullSizeHash = saved.candidateFullSize.sha256;
    selectedCoverPath = saved.selectedCoverPath;
    // Owner 2026-12-06: the selected file itself is the cover; nothing is copied over cover.jpg.
    expect(selectedCoverPath).toBe(selectedLocalCover.sourcePath);
    expect(await coverPathForReference(saved.updatedAlbum?.cover_ref)).toBe(selectedCoverPath);
    selectedPreviewRevision = String(saved.updatedAlbum?.cover_revision || '').trim();
    expect(selectedPreviewRevision).not.toBe('');
    expect(selectedPreviewRevision).not.toBe(originalPreviewRevision);
    expect(selectedPreviewRevision).toMatch(/^[a-f0-9]{64}$/i);
    expect(selectedPreviewRevision.toUpperCase()).toBe(selectedSourceFullSizeHash);
    const persistedCanonicalCover = await coverLookupActions.readFullSizeCoverEvidence({
      coverPath: selectedCoverPath,
      coverRevision: selectedPreviewRevision,
      label: 'persisted canonical cover after local selection',
    });
    expect(persistedCanonicalCover.coverPath).toBe(selectedCoverPath);
    expect(persistedCanonicalCover.coverRevision).toBe(selectedPreviewRevision);
    expect(persistedCanonicalCover.sha256).toBe(selectedSourceFullSizeHash);
    await trackModalActions.waitForLoadedSummary();
    const detailCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'detail cover after local selection',
      {
        expectedCoverPath: selectedCoverPath,
        expectedCoverRevision: selectedPreviewRevision,
      },
    );
    selectedPreviewHash = detailCover.sha256;
    expect(selectedPreviewHash).not.toBe('');
    expect(selectedPreviewHash).toBe(selectedLocalCover.image.sha256);
    expect(selectedPreviewHash).not.toBe(originalPreviewHash);
    expect(detailCover.coverRevision).toBe(selectedPreviewRevision);
    await trackModalActions.close();
    await galleryActions.scrollToAlbumUnderHeading(
      COVER_LOOKUP_TARGET.artist,
      COVER_LOOKUP_TARGET.album,
    );
    const cardCover = await coverLookupActions.readDisplayedImageEvidence(
      galleryActions.albumCoverByName(COVER_LOOKUP_TARGET.album),
      'gallery card cover after local selection',
      {
        expectedCoverPath: selectedCoverPath,
        expectedCoverRevision: selectedPreviewRevision,
      },
    );
    expect(cardCover.sha256).toBe(selectedPreviewHash);
    expect(cardCover.coverRevision).toBe(selectedPreviewRevision);

    expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET))
      .toEqual(COVER_LOOKUP_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await expect(coverLookupActions.coverLookup.saveRemoteButton).toHaveText('Save');
    const reopenedCandidates = await coverLookupActions.readLocalCoverCandidates();
    // Owner 2026-12-06: the selection wrote nothing, so cover.jpg keeps its own picture and card beside the selected
    // file, which stays the marked selection.
    expect(reopenedCandidates.map((candidate) => candidate.sourcePath).sort())
      .toEqual([...initialUnusedCandidatePaths, originalActiveCover.sourcePath].sort());
    expectSelectedSourceBesideCoverJpg(reopenedCandidates, selectedLocalCover, originalActiveCover);
    const reopenedActiveCover = reopenedCandidates.find((candidate) => candidate.isActive) || null;
    const reopenedExistingCopies = reopenedCandidates.filter((candidate) => (
      /[\\/]cover-existing-\d+\.jpg$/i.test(candidate.sourcePath)
    ));
    const reopenedOriginalSource = reopenedCandidates.find((candidate) => (
      /[\\/]Art[\\/]CD\.JPG$/i.test(candidate.sourcePath)
      && candidate.image.sha256 === originalActiveCover.image.sha256
    )) || null;
    expect(reopenedActiveCover).not.toBeNull();
    expect(reopenedActiveCover.sourcePath).toBe(selectedLocalCover.sourcePath);
    expect(reopenedActiveCover.image.sha256).toBe(selectedLocalCover.image.sha256);
    expect(reopenedActiveCover.image.coverRevision).toBe(selectedPreviewRevision);
    expect(reopenedExistingCopies).toHaveLength(0);
    expect(reopenedOriginalSource).not.toBeNull();
    await coverLookupActions.closeModal();
    await trackModalActions.close();
  });

  await stepLogger.step('Reload the same app process before rescan and retain the selected cover bytes', async () => {
    const beforeReloadLocation = new URL(page.url());
    expect(`${beforeReloadLocation.pathname}${beforeReloadLocation.search}`)
      .toBe(filteredPathAndSearch);
    await page.reload({ waitUntil: 'domcontentloaded' });
    const reloadedLocation = new URL(page.url());
    expect(`${reloadedLocation.pathname}${reloadedLocation.search}`)
      .toBe(filteredPathAndSearch);
    await galleryActions.waitForGalleryReady();
    await galleryActions.scrollToAlbumUnderHeading(
      COVER_LOOKUP_TARGET.artist,
      COVER_LOOKUP_TARGET.album,
    );
    const cardCover = await coverLookupActions.readDisplayedImageEvidence(
      galleryActions.albumCoverByName(COVER_LOOKUP_TARGET.album),
      'gallery card cover after immediate page reload',
      {
        expectedCoverPath: selectedCoverPath,
        expectedCoverRevision: selectedPreviewRevision,
      },
    );
    expect(cardCover.sha256).toBe(selectedPreviewHash);
    expect(cardCover.sha256).not.toBe(originalPreviewHash);
    expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET))
      .toEqual(COVER_LOOKUP_TARGET);
    await trackModalActions.waitForLoadedSummary();
    const detailCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'detail cover after immediate page reload',
      {
        expectedCoverPath: selectedCoverPath,
        expectedCoverRevision: selectedPreviewRevision,
      },
    );
    expect(detailCover.sha256).toBe(selectedPreviewHash);
    expect(detailCover.sha256).not.toBe(originalPreviewHash);
    await trackModalActions.close();
  });

  await stepLogger.step('Run a full rescan and confirm the card and detail view still render the selected bytes', async () => {
    await appBarActions.triggerFullRescanAndWait();
    await galleryActions.goto(filteredPathAndSearch);
    await galleryActions.waitForGalleryReady();
    await galleryActions.scrollToAlbumUnderHeading(
      COVER_LOOKUP_TARGET.artist,
      COVER_LOOKUP_TARGET.album,
    );
    const cardCover = await coverLookupActions.readDisplayedImageEvidence(
      galleryActions.albumCoverByName(COVER_LOOKUP_TARGET.album),
      'gallery card cover after rescan',
      {
        expectedCoverPath: selectedCoverPath,
        expectedCoverRevision: selectedPreviewRevision,
      },
    );
    expect(cardCover.sha256).toBe(selectedPreviewHash);
    expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET))
      .toEqual(COVER_LOOKUP_TARGET);
    await trackModalActions.waitForLoadedSummary();
    const detailCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'detail cover after rescan',
      {
        expectedCoverPath: selectedCoverPath,
        expectedCoverRevision: selectedPreviewRevision,
      },
    );
    expect(detailCover.sha256).toBe(selectedPreviewHash);
    await trackModalActions.close();
  });

  await stepLogger.step('Restart the real app process and verify fresh card and detail hydration', async () => {
    await page.goto('about:blank');
    await managedAppLifecycle.restart();
    restartedSession = await freshBrowserSession.create();
    expect(restartedSession.context).not.toBe(page.context());
    await restartedSession.galleryActions.goto(filteredPathAndSearch);
    await restartedSession.galleryActions.waitForGalleryReady();
    await restartedSession.galleryActions.scrollToAlbumUnderHeading(
      COVER_LOOKUP_TARGET.artist,
      COVER_LOOKUP_TARGET.album,
    );
    const cardCover = await restartedSession.coverLookupActions.readDisplayedImageEvidence(
      restartedSession.galleryActions.albumCoverByName(COVER_LOOKUP_TARGET.album),
      'gallery card cover after app restart in a fresh browser session',
      {
        expectedCoverPath: selectedCoverPath,
        expectedCoverRevision: selectedPreviewRevision,
      },
    );
    expect(cardCover.sha256).toBe(selectedPreviewHash);
    expect(await restartedSession.galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET))
      .toEqual(COVER_LOOKUP_TARGET);
    await restartedSession.trackModalActions.waitForLoadedSummary();
    const detailCover = await restartedSession.coverLookupActions.readDisplayedImageEvidence(
      restartedSession.trackModalActions.trackModal.detailedCoverImage,
      'detail cover after app restart in a fresh browser session',
      {
        expectedCoverPath: selectedCoverPath,
        expectedCoverRevision: selectedPreviewRevision,
      },
    );
    expect(detailCover.sha256).toBe(selectedPreviewHash);
  });

  await stepLogger.step('Reopen local covers and prove the selected bytes are active without a generated existing-cover copy', async () => {
    await restartedSession.trackModalActions.openCoverLookup();
    await restartedSession.coverLookupActions.waitForModalReady();
    const candidates = await restartedSession.coverLookupActions.readLocalCoverCandidates();
    const activeCover = candidates.find((candidate) => candidate.isActive) || null;
    const existingCopies = candidates.filter((candidate) => (
      /[\\/]cover-existing-\d+\.jpg$/i.test(candidate.sourcePath)
    ));
    const originalSource = candidates.find((candidate) => (
      /[\\/]Art[\\/]CD\.JPG$/i.test(candidate.sourcePath)
      && candidate.image.sha256 === originalActiveCover.image.sha256
    )) || null;
    expect(activeCover).not.toBeNull();
    expect(activeCover.sourcePath).toBe(selectedLocalCover.sourcePath);
    expect(activeCover.image.sha256).toBe(selectedLocalCover.image.sha256);
    expect(activeCover.image.coverRevision).toBe(selectedPreviewRevision);
    expectSelectedSourceBesideCoverJpg(candidates, selectedLocalCover, originalActiveCover);
    expect(existingCopies).toHaveLength(0);
    expect(originalSource).not.toBeNull();
  });

  await stepLogger.step('Select a larger encoding of the active local art without creating another existing-cover copy', async () => {
    const beforeCandidates = await restartedSession.coverLookupActions.readLocalCoverCandidates();
    const existingCopiesBefore = beforeCandidates.filter((candidate) => (
      /[\\/]cover-existing-\d+\.jpg$/i.test(candidate.sourcePath)
    ));
    const largerSameArt = beforeCandidates.find((candidate) => (
      /[\\/]Art[\\/]Front-Larger\.jpg$/i.test(candidate.sourcePath)
    )) || null;
    expect(existingCopiesBefore).toHaveLength(0);
    expect(largerSameArt).not.toBeNull();

    const saved = await restartedSession.coverLookupActions.selectLocalCoverByNameAndSave(
      largerSameArt.name,
      { stableCoverLocator: restartedSession.trackModalActions.trackModal.detailedCoverImage },
    );
    expect(saved.immediateCoverState).not.toBeNull();
    await restartedSession.trackModalActions.waitForLoadedSummary();
    await restartedSession.trackModalActions.openCoverLookup();
    await restartedSession.coverLookupActions.waitForModalReady();
    const afterCandidates = await restartedSession.coverLookupActions.readLocalCoverCandidates();
    const existingCopiesAfter = afterCandidates.filter((candidate) => (
      /[\\/]cover-existing-\d+\.jpg$/i.test(candidate.sourcePath)
    ));
    const activeCover = afterCandidates.find((candidate) => candidate.isActive) || null;
    expect(existingCopiesAfter).toHaveLength(0);
    expect(activeCover).not.toBeNull();
    expect(activeCover.image.sha256).toBe(largerSameArt.image.sha256);
  });
});

test('FTC-COVERS-017 manual lookup progressively retains provider alternatives', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  let taskTitle = '';
  let overrideCandidateId = '';
  let partialCandidateIds = [];
  let progressiveObservation = null;
  let completedCandidateIds = [];
  let completedProviderEvidence = null;

  await stepLogger.step('Open the isolated album and start a staged all-provider lookup', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(PROGRESSIVE_CANDIDATE_TARGET))
      .toEqual(PROGRESSIVE_CANDIDATE_TARGET);
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    taskTitle = PROGRESSIVE_CANDIDATE_TARGET.album;
    const fixtureCover = findFixtureCoverBySubtitle(
      Object.values(MANUAL_PROVIDER_COVER).join(' - '),
    );
    expect(fixtureCover).not.toBeNull();
    await coverLookupActions.setProviderFixtureMode('normal');
    await coverLookupActions.enterManualUrls(buildFixtureManualUrls(fixtureCover));
    await coverLookupActions.holdLaterProviderFixture();
    await coverLookupActions.startSearch();
    await coverLookupActions.waitForLaterProviderFixtureBlocked();
    await coverLookupActions.waitForDiscogsFixtureStarted();
  });

  await stepLogger.step('Override the suggested partial candidate before later providers finish', async () => {
    const { coverLookup } = coverLookupActions;
    await coverLookupActions.waitForRemoteCandidateCountAtLeast(2);
    const partialCandidates = await coverLookupActions.readRemoteCandidateSummaries();
    partialCandidateIds = partialCandidates.map((candidate) => candidate.id);
    // The unsaved automatic pick is only suggested (green frame), never Selected, until the user picks.
    expect(partialCandidates.filter((candidate) => candidate.selected)).toEqual([]);
    const suggestedCards = coverLookup.remoteCoverCards.and(coverLookup.suggestedCoverCards);
    await expect(suggestedCards).toHaveCount(1);
    const suggestedCandidateId = String(
      await suggestedCards.getAttribute('data-select-remote-cover') || '',
    ).trim();
    expect(partialCandidateIds).toContain(suggestedCandidateId);
    const suggestedCard = coverLookup.remoteCoverCardById(suggestedCandidateId);
    await expect(suggestedCard).not.toHaveClass(/\bis-active\b/);
    await expect(suggestedCard).toHaveCSS('border-top-color', 'rgb(52, 211, 153)');
    // Remote cards carry their provider badge instead of a Select word (owner 2026-11-19, 17ec2e1a4): an
    // unpicked card shows no selection mark.
    await expect(coverLookup.artCardCheck(suggestedCard)).toHaveCount(0);
    await expect(coverLookup.saveRemoteButton).toBeDisabled();
    overrideCandidateId = partialCandidates.find(
      (candidate) => candidate.id !== suggestedCandidateId,
    )?.id || '';
    expect(overrideCandidateId).not.toBe('');
    await coverLookupActions.selectRemoteCandidateById(overrideCandidateId);
    expect(await coverLookupActions.readSelectedRemoteCandidateId()).toBe(overrideCandidateId);
    await expect(coverLookup.artCardCheck(coverLookup.remoteCoverCardById(overrideCandidateId))).toBeVisible();
    await expect(suggestedCard).not.toHaveClass(/\bis-active\b/);

    progressiveObservation = await coverLookupActions.coverLookup
      .startRemoteCandidateContinuityObservation(partialCandidateIds);
  });

  await stepLogger.step('Release later providers and preserve the pending user override', async () => {
    await coverLookupActions.releaseLaterProviderFixture();
    await coverLookupActions.waitForModalSearchCompleted();
    await coverLookupActions.waitForRemoteCandidateId(overrideCandidateId);
    await coverLookupActions.waitForSelectedRemoteCandidateId(overrideCandidateId);
    const completedCandidates = await coverLookupActions.readRemoteCandidateSummaries();
    completedCandidateIds = completedCandidates.map((candidate) => candidate.id);
    const progressiveEvidence = await coverLookupActions.coverLookup
      .finishRemoteCandidateContinuityObservation(progressiveObservation);

    expect(progressiveEvidence.samples.length).toBeGreaterThan(0);
    for (const visibleIds of progressiveEvidence.samples) {
      expect(visibleIds.slice(0, partialCandidateIds.length)).toEqual(partialCandidateIds);
    }
    expect(progressiveEvidence.retainedNodes).toBe(true);
    expect(completedCandidateIds).toContain(overrideCandidateId);
    expect(completedCandidateIds.length).toBeGreaterThanOrEqual(2);
    expect(completedCandidateIds.length).toBeLessThanOrEqual(24);
    expect(completedCandidates.every((candidate) => candidate.source.length > 0)).toBe(true);
    expect(completedCandidates.some((candidate) => candidate.source === 'Discogs')).toBe(true);
    expect(completedCandidates.some((candidate) => candidate.source === 'Cover Art Archive')).toBe(true);
    const discogsGroup = await coverLookupActions.readProviderGroupSummary('discogs');
    const archiveGroup = await coverLookupActions.readProviderGroupSummary('cover_art_archive');
    expect(discogsGroup.cards).toBeGreaterThanOrEqual(1);
    expect(discogsGroup.otherArtCards).toBeGreaterThanOrEqual(1);
    expect(archiveGroup.cards).toBeGreaterThanOrEqual(1);
    expect(archiveGroup.otherArtCards).toBeGreaterThanOrEqual(1);
    completedProviderEvidence = await coverLookupActions.readProviderFixtureEvidence();
    expect(completedProviderEvidence.apple_search_requests).toBeGreaterThan(0);
    expect(completedProviderEvidence.manual_page_requests).toBeGreaterThan(0);
    expect(completedProviderEvidence.musicbrainz_started).toBeGreaterThan(0);
    expect(completedProviderEvidence.cover_art_archive_requests).toBeGreaterThan(0);
    expect(completedProviderEvidence.discogs_search_requests).toBeGreaterThan(0);
    expect(completedProviderEvidence.discogs_detail_requests).toBeGreaterThan(0);
  });

  await stepLogger.step('Reload and reopen saved candidates without another provider search', async () => {
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    await coverLookupActions.waitForDrawerBadgeCountAtLeast(1);
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatus(taskTitle, `${completedCandidateIds.length} covers found`);
    await coverLookupActions.closeDrawer();
    await page.reload({ waitUntil: 'domcontentloaded' });
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(PROGRESSIVE_CANDIDATE_TARGET))
      .toEqual(PROGRESSIVE_CANDIDATE_TARGET);
    await trackModalActions.waitForInteractiveSummary();
    const reopenedGalleryRequests = [];
    page.on('request', (request) => {
      if (
        request.method() === 'POST'
        && new URL(request.url()).pathname === '/utilities/cover-lookup/gallery'
      ) {
        reopenedGalleryRequests.push(request.url());
      }
    });
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await coverLookupActions.waitForRemoteCandidateCountAtLeast(completedCandidateIds.length);
    const restoredCandidates = await coverLookupActions.readRemoteCandidateSummaries();
    expect(reopenedGalleryRequests).toHaveLength(1);
    expect(restoredCandidates.map((candidate) => candidate.id)).toEqual(completedCandidateIds);
    expect(restoredCandidates.length).toBeLessThanOrEqual(24);
    expect(restoredCandidates.every((candidate) => candidate.source.length > 0)).toBe(true);
    const restoredDiscogsGroup = await coverLookupActions.readProviderGroupSummary('discogs');
    const restoredArchiveGroup = await coverLookupActions.readProviderGroupSummary('cover_art_archive');
    expect(restoredDiscogsGroup.cards).toBeGreaterThanOrEqual(1);
    expect(restoredDiscogsGroup.otherArtCards).toBeGreaterThanOrEqual(1);
    expect(restoredArchiveGroup.cards).toBeGreaterThanOrEqual(1);
    expect(restoredArchiveGroup.otherArtCards).toBeGreaterThanOrEqual(1);
    const reopenedEvidence = await coverLookupActions.readProviderFixtureEvidence();
    expect(reopenedEvidence).toMatchObject({
      apple_search_requests: completedProviderEvidence.apple_search_requests,
      manual_page_requests: completedProviderEvidence.manual_page_requests,
      musicbrainz_started: completedProviderEvidence.musicbrainz_started,
      musicbrainz_completed: completedProviderEvidence.musicbrainz_completed,
      cover_art_archive_requests: completedProviderEvidence.cover_art_archive_requests,
      discogs_search_requests: completedProviderEvidence.discogs_search_requests,
      discogs_detail_requests: completedProviderEvidence.discogs_detail_requests,
    });
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);

    const archiveSecondaryCard = coverLookupActions.coverLookup
      .providerOtherArtCards('cover_art_archive')
      .first();
    await expect(archiveSecondaryCard).toBeVisible();
    const archiveSecondaryCandidateId = String(
      await archiveSecondaryCard.getAttribute('data-select-remote-cover') || '',
    ).trim();
    expect(archiveSecondaryCandidateId).not.toBe('');

    const replacementCover = findFixtureCoverBySubtitle(
      Object.values(MANUAL_PROVIDER_COVER).join(' - '),
    );
    expect(replacementCover).not.toBeNull();
    await coverLookupActions.pasteComposerImageFromProvider(replacementCover.assetId);
    await expect(
      coverLookupActions.coverLookup.pendingAttachmentByName('image.png'),
    ).toBeVisible();
    await coverLookupActions.coverLookup.manualExtractButton.click();
    const pastedCard = coverLookupActions.coverLookup.stagedCoverCardByName('image.png');
    await expect(pastedCard).toBeVisible();
    await coverLookupActions.selectOnlyCover(pastedCard);
    const pastedSaveResponsePromise = page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cover-lookup/pasted-image-save'
    ));
    await coverLookupActions.coverLookup.saveRemoteButton.click();
    const pastedSaveResponse = await pastedSaveResponsePromise;
    expect(pastedSaveResponse.status()).toBe(200);
    expect((await pastedSaveResponse.json()).ok).toBe(true);
    await expect(coverLookupActions.coverLookup.modal).toBeHidden();

    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalResultsReady();
    const reopenedSecondaryCard = coverLookupActions.coverLookup
      .remoteCoverCardById(archiveSecondaryCandidateId);
    await expect(reopenedSecondaryCard).toBeVisible();
    await expect(reopenedSecondaryCard).toHaveAttribute('data-cover-lookup-other-remote-art', '1');

    const savedSecondary = await coverLookupActions.selectRemoteCandidateByIdAndSave(
      archiveSecondaryCandidateId,
    );
    expect(savedSecondary.remoteSource).toBe('cover_art_archive');
  });
});

test('FTC-COVERS-031 a prior-generation choice survives a newer active lookup and saves unchanged', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  let generationATaskId = '';
  let generationBTaskId = '';
  // A search id is a UUID; the start response and the save request may spell it with or without hyphens.
  const searchIdentity = (value) => String(value || '').trim().replaceAll('-', '').toLowerCase();
  let generationASearchId = '';
  let generationBSearchId = '';
  let generationAChoice = null;
  let generationBCandidate = null;
  let generationBCandidateImage = null;
  let saved = null;
  let savedCoverRevision = '';

  await stepLogger.step('Complete generation A, reset provider evidence, then gate generation B', async () => {
    await coverLookupActions.setProviderFixtureMode('selection-concurrency-a');
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(PROGRESSIVE_CANDIDATE_TARGET))
      .toEqual(PROGRESSIVE_CANDIDATE_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();

    const generationA = await coverLookupActions.startSearch();
    generationATaskId = String(generationA.task?.id || '').trim();
    expect(generationATaskId).not.toBe('');
    generationASearchId = searchIdentity(generationA.task?.search_generation);
    expect(generationASearchId).not.toBe('');
    await coverLookupActions.waitForModalSearchCompleted();
    const generationACandidates = await coverLookupActions.readRemoteCandidateSummaries();
    expect(generationACandidates.length).toBeGreaterThan(0);
    generationAChoice = await coverLookupActions.readRemoteCandidateEvidence(
      generationACandidates[0].id,
    );
    generationAChoice.id = generationACandidates[0].id;
    expect(generationAChoice.sha256).toBeTruthy();

    await coverLookupActions.resetProviderFixtureEvidence();
    await coverLookupActions.setProviderFixtureMode('selection-concurrency-b');
    await coverLookupActions.holdCandidateImageFixture();
    await coverLookupActions.holdLaterProviderFixture();
    const generationB = await coverLookupActions.startSearch();
    generationBTaskId = String(generationB.task?.id || '').trim();
    expect(generationBTaskId).not.toBe('');
    // A repeated search reuses the album's finished task (as FTC-COVERS-036 asserts) and starts a new run.
    expect(generationBTaskId).toBe(generationATaskId);
    // Each run of the reused task is its own search with its own id.
    generationBSearchId = searchIdentity(generationB.task?.search_generation);
    expect(generationBSearchId).not.toBe('');
    expect(generationBSearchId).not.toBe(generationASearchId);
    await coverLookupActions.waitForCandidateImageFixtureBlocked();
    await coverLookupActions.waitForLaterProviderFixtureBlocked();
  });

  await stepLogger.step('Select and save A while B remains active after publishing its distinct candidate', async () => {
    await coverLookupActions.selectRemoteCandidateById(generationAChoice.id);
    await coverLookupActions.waitForSelectedRemoteCandidateId(generationAChoice.id);

    await coverLookupActions.releaseCandidateImageFixture();
    await expect.poll(async () => {
      const runningCandidates = await coverLookupActions.readRemoteCandidateSummaries();
      generationBCandidate = runningCandidates.find(
        (candidate) => candidate.imageSrc.includes('selection-concurrency-b'),
      ) || null;
      return generationBCandidate?.id || '';
    }, {
      message: 'Expected generation B to publish its distinct candidate while its later provider remained held.',
      timeout: 30000,
    }).not.toBe('');
    generationBCandidateImage = await coverLookupActions.readRemoteCandidateEvidence(
      generationBCandidate.id,
    );
    expect(generationBCandidateImage.sha256).toBeTruthy();
    expect(generationBCandidateImage.sha256).not.toBe(generationAChoice.sha256);
    expect(await coverLookupActions.readSelectedRemoteCandidateId()).toBe(generationAChoice.id);
    await expect(coverLookupActions.coverLookup.remoteCoverCardById(generationAChoice.id)).toBeVisible();
    await expect(coverLookupActions.coverLookup.saveRemoteButton).toBeEnabled();

    saved = await coverLookupActions.saveSelectedRemoteCandidate();
    expect(saved).toMatchObject({
      lookupTaskId: generationATaskId,
      candidateId: generationAChoice.id,
    });
    expect(searchIdentity(saved.snapshotGeneration)).toBe(generationASearchId);
    expect(searchIdentity(saved.snapshotGeneration)).not.toBe(generationBSearchId);
    expect(saved.candidateId).not.toBe(generationBCandidate.id);
    expect(saved.savedCoverPath).toMatch(/[\\/]cover\.jpg$/i);
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await expect(coverLookupActions.coverLookup.taskCardById(generationATaskId)).toHaveCount(1);
    await coverLookupActions.waitForTaskStatusById(generationATaskId, 'Art chosen', {
      timeout: 120000,
    });
    const savedTask = await coverLookupActions.readTaskById(generationATaskId);
    expect(savedTask?.selected_candidate_id).toBe(generationAChoice.id);
    await coverLookupActions.closeDrawer();
    const persistedGenerationA = await coverLookupActions.readFullSizeCoverEvidence({
      coverPath: saved.savedCoverPath,
      label: 'persisted generation-A cover before generation-B completion',
    });
    savedCoverRevision = persistedGenerationA.sha256.toLowerCase();
  });

  await stepLogger.step('Release B afterward and prove its terminal publication cannot replace persisted A', async () => {
    await coverLookupActions.releaseLaterProviderFixture();
    await coverLookupActions.openDrawer();
    // A and B share the reused task's card: after B is released it keeps the saved choice's Art chosen.
    await coverLookupActions.waitForTaskStatusById(generationBTaskId, 'Art chosen', {
      timeout: 120000,
    });
    await expect(coverLookupActions.coverLookup.taskCardById(generationBTaskId)).not.toHaveClass(/\bis-running\b/);
    await coverLookupActions.closeDrawer();

    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const reopened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
      PROGRESSIVE_CANDIDATE_TARGET,
    );
    expect(await coverPathForReference(reopened.album.cover_ref)).toBe(saved.savedCoverPath);
    expect(reopened.album.cover_selection_origin).toBe('user');
    expect(reopened.album.cover_revision).toBe(savedCoverRevision);
    await trackModalActions.waitForLoadedSummary();
    const persisted = await coverLookupActions.readFullSizeCoverEvidence({
      coverPath: await coverPathForReference(reopened.album.cover_ref),
      coverRevision: reopened.album.cover_revision,
      label: 'persisted generation-A cover after generation-B completion',
    });
    expect(persisted.sha256).toBe(savedCoverRevision.toUpperCase());
    expect(persisted.sha256.toLowerCase()).not.toBe(generationBCandidateImage.sha256.toLowerCase());

    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    const active = await coverLookupActions.readActiveLocalCoverEvidence();
    expect(active.sourcePath).toBe(await coverPathForReference(reopened.album.cover_ref));
    expect(active.image.coverRevision).toBe(savedCoverRevision);
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
});

test('FTC-COVERS-020 provider deadline keeps candidates found by earlier services', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  stepLogger,
  trackModalActions,
}) => {
  await stepLogger.step('Open the isolated album and start a lookup with a delayed manual provider', async () => {
    await coverLookupActions.setProviderFixtureMode('service-deadline');
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(PROGRESSIVE_CANDIDATE_TARGET))
      .toEqual(PROGRESSIVE_CANDIDATE_TARGET);
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    const fixtureCover = findFixtureCoverBySubtitle(
      Object.values(MANUAL_PROVIDER_COVER).join(' - '),
    );
    expect(fixtureCover).not.toBeNull();
    await coverLookupActions.enterManualUrls(buildFixtureManualUrls(fixtureCover));
    await coverLookupActions.startSearch();
  });

  await stepLogger.step('Keep the Apple candidate when the later provider crosses the shared deadline', async () => {
    await coverLookupActions.waitForModalSearchCompleted();
    await coverLookupActions.waitForRemoteCandidateCountAtLeast(1);
    const candidates = await coverLookupActions.readRemoteCandidateSummaries();
    expect(candidates.some((candidate) => candidate.source === 'Apple Music')).toBe(true);
    const evidence = await coverLookupActions.readProviderFixtureEvidence();
    expect(evidence.apple_search_requests).toBeGreaterThan(0);
    expect(evidence.manual_page_requests).toBeGreaterThan(0);
  });
});

test('FTC-COVERS-021 artist conjunction differences still publish a visible remote candidate', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  stepLogger,
  trackModalActions,
}) => {
  await stepLogger.step('Open the ampersand-credited album and start the lookup', async () => {
    await coverLookupActions.setProviderFixtureMode('artist-conjunction');
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(ARTIST_CONJUNCTION_TARGET))
      .toEqual(ARTIST_CONJUNCTION_TARGET);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await coverLookupActions.startSearch();
  });

  await stepLogger.step('Show the provider candidate despite its separator-free artist credit', async () => {
    await coverLookupActions.waitForModalSearchCompleted();
    await coverLookupActions.waitForRemoteCandidateCountAtLeast(1);
    const candidates = await coverLookupActions.readRemoteCandidateSummaries();
    expect(candidates.some(
      (candidate) => candidate.imageSrc.includes('morse-cover-to-cover-conjunction'),
    )).toBe(true);
  });
});

// Owner-approved wording (2026-11-22): the automatic lookup runs for an album the watcher finds; an existing
// album, coverless or with a user cover, is never searched (new albums only, never the whole library).
const WATCHER_FIRST_ACCEPTABLE_TARGET = Object.freeze({
  artist: 'Watcher First Acceptable Artist',
  album: 'Watcher First Acceptable Album',
  year: '2008',
});

test('FTC-COVERS-018 a new album the watcher finds gets an automatic lookup that applies the first acceptable cover and stops later providers, and an existing album with a user cover is never searched', { tag: '@area:cover-providers' }, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  navigationPanelActions,
  page,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240_000);

  let fixture;
  let originalFailure;
  let appliedCover = null;
  let neutralBaselineAlbum = null;
  let watcherStatus = null;

  try {
    await stepLogger.step('Capture the user cover of an existing album before the watcher adds a new album', async () => {
      await coverLookupActions.setProviderFixtureMode('automatic-coverless');
      await coverLookupActions.resetProviderFixtureEvidence();
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
        USER_OWNED_IMPROVEMENT_TARGET,
      );
      neutralBaselineAlbum = opened.album;
      expect(neutralBaselineAlbum.cover_selection_origin).toBe('user');
      expect(neutralBaselineAlbum.local_cover_width).toBe(640);
      expect(neutralBaselineAlbum.local_cover_height).toBe(640);
      expect(USER_COVER_LINKED_FIELDS.every((field) => neutralBaselineAlbum[field] !== null)).toBe(true);
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.waitForCoverLookupImprovementIndicator(false);
      await trackModalActions.close();
      watcherStatus = await libraryFilesystemWatcherActions.readStatus();
      expect(watcherStatus.scan_in_progress).toBe(false);
    });

    await stepLogger.step('Copy a new coverless album into the library and let the watcher index it without a scan', async () => {
      // COV-012 (E2E backfill J-B): the open gallery gains the new artist in place, with no reload.
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await expect(navigationPanelActions.navigationPanel.sidebarArtistByName(WATCHER_FIRST_ACCEPTABLE_TARGET.artist)).toHaveCount(0);
      const navigations = [];
      const recordNavigation = (frame) => { if (frame === page.mainFrame()) navigations.push(frame.url()); };
      page.on('framenavigated', recordNavigation);
      fixture = await createWatchedAlbumFixture({
        ...WATCHER_FIRST_ACCEPTABLE_TARGET,
        year: Number(WATCHER_FIRST_ACCEPTABLE_TARGET.year),
        removeEmbeddedArtwork: true,
        ownedDirectoryName: 'auto-apply-first-cover',
        context,
        managedAppLifecycle,
      });
      const committed = await libraryFilesystemWatcherActions.waitForRevisionAfter(
        watcherStatus.inventory_mutation_revision,
      );
      expect(committed.scan_in_progress).toBe(false);
      await expect.poll(async () => {
        const identity = await queryPersistedAlbumIdentity({
          ...WATCHER_FIRST_ACCEPTABLE_TARGET,
          year: Number(WATCHER_FIRST_ACCEPTABLE_TARGET.year),
        });
        return { albumCount: identity.album_ids.length, trackCounts: identity.track_counts };
      }, { timeout: 60000, intervals: [250, 500, 1000] }).toEqual({ albumCount: 1, trackCounts: [2] });
      try {
        await expect(navigationPanelActions.navigationPanel.sidebarArtistByName(WATCHER_FIRST_ACCEPTABLE_TARGET.artist))
          .toHaveCount(1, { timeout: 60000 });
      } finally {
        page.off('framenavigated', recordNavigation);
      }
      expect(navigations, 'the gallery gained the album without a reload').toEqual([]);
    });

    await stepLogger.step('Apply the first acceptable automatic cover to the new album and stop later providers', async () => {
      const providerEvidence = await coverLookupActions.waitForAutomaticProviderSearch(
        WATCHER_FIRST_ACCEPTABLE_TARGET,
      );
      expect(providerEvidence.musicbrainz_queries.some(
        (query) => String(query || '').includes(WATCHER_FIRST_ACCEPTABLE_TARGET.album),
      )).toBe(false);
      expect(providerEvidence.cover_art_archive_release_ids).not.toContain(
        'watcher-first-acceptable-primary',
      );
      let opened;
      await expect(async () => {
        await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(WATCHER_FIRST_ACCEPTABLE_TARGET.artist)}`);
        await galleryActions.waitForGalleryReady();
        // The provider search is recorded before its cover is downloaded and applied: the album is opened from a
        // gallery whose card already shows the applied cover (a gallery from before it is loaded again).
        await galleryActions.waitForAlbumCoverReadyUnderHeading(
          WATCHER_FIRST_ACCEPTABLE_TARGET.artist,
          WATCHER_FIRST_ACCEPTABLE_TARGET.album,
          { timeout: 10000 },
        );
        opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
          WATCHER_FIRST_ACCEPTABLE_TARGET,
          { timeout: 60000 },
        );
        expect(opened.album.cover_selection_origin).toBe('automatic');
        expect(await coverPathForReference(opened.album.cover_ref)).toMatch(/[\\/]cover\.jpg$/i);
      }).toPass({ timeout: 60000, intervals: [250, 500, 1000] });
      expect(opened.album.remote_cover_url).toBeNull();
      expect(opened.album.remote_cover_thumbnail_url).toBeNull();
      await trackModalActions.waitForLoadedSummary();
      appliedCover = await coverLookupActions.readDisplayedImageEvidence(
        trackModalActions.trackModal.detailedCoverImage,
        'automatically applied album cover',
        {
          expectedCoverPath: await coverPathForReference(opened.album.cover_ref),
          expectedCoverRevision: opened.album.cover_revision,
        },
      );
      expect(appliedCover.sha256).not.toBe('');
      await trackModalActions.close();
    });

    await stepLogger.step('Keep the existing album unsearched with its user cover unchanged', async () => {
      const evidence = await coverLookupActions.readProviderFixtureEvidence();
      const searchedExisting = [...(evidence.apple_search_terms || []), ...(evidence.musicbrainz_queries || [])]
        .filter((term) => [USER_OWNED_IMPROVEMENT_TARGET.album, AUTOMATIC_CANDIDATE_TARGET.album]
          .some((album) => String(term || '').includes(album)));
      expect(searchedExisting).toEqual([]);
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
        USER_OWNED_IMPROVEMENT_TARGET,
      );
      const neutralPreservedAlbum = opened.album;
      expect(neutralPreservedAlbum.cover_selection_origin).toBe(neutralBaselineAlbum.cover_selection_origin);
      expect(neutralPreservedAlbum.cover_ref).toBe(neutralBaselineAlbum.cover_ref);
      expect(neutralPreservedAlbum.cover_revision).toBe(neutralBaselineAlbum.cover_revision);
      for (const field of USER_COVER_LINKED_FIELDS) {
        expect(neutralPreservedAlbum[field]).toBe(neutralBaselineAlbum[field]);
      }
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.waitForCoverLookupImprovementIndicator(false);
      await trackModalActions.close();
      expect(await coverLookupActions.readProviderFixtureEvidence()).toEqual(evidence);
    });

    await stepLogger.step('Open the gallery and retain the published remote candidate without another search', async () => {
      await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(WATCHER_FIRST_ACCEPTABLE_TARGET.artist)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.selectAlbumDetailsByIdentity(WATCHER_FIRST_ACCEPTABLE_TARGET);
      await trackModalActions.waitForLoadedSummary();
      const evidenceBeforeOpen = await coverLookupActions.readProviderFixtureEvidence();
      expect(evidenceBeforeOpen.musicbrainz_queries.some(
        (query) => String(query || '').includes(WATCHER_FIRST_ACCEPTABLE_TARGET.album),
      )).toBe(false);
      expect(evidenceBeforeOpen.cover_art_archive_release_ids).not.toContain(
        'watcher-first-acceptable-primary',
      );
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalReady();
      await coverLookupActions.waitForRemoteCandidateCountAtLeast(1);
      const candidates = await coverLookupActions.readRemoteCandidateSummaries();
      const automaticCandidate = candidates.find(
        (candidate) => candidate.imageSrc.includes('watcher-first-acceptable-primary'),
      );
      expect(automaticCandidate).toBeTruthy();
      expect(candidates.every((candidate) => candidate.source.length > 0)).toBe(true);
      expect(await coverLookupActions.readSelectedRemoteCandidateId()).toBe('');
      // The card's image is shown and decoded before the provider evidence is read, so a provider download
      // made for this card is always counted instead of only when it outruns the read.
      const automaticCardImage = await coverLookupActions.readRemoteCandidateEvidence(automaticCandidate.id);
      expect(automaticCardImage.sha256).not.toBe('');
      const evidenceAfterOpen = await coverLookupActions.readProviderFixtureEvidence();
      expect(evidenceAfterOpen).toEqual(evidenceBeforeOpen);
      expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
      const suggestedCard = coverLookupActions.coverLookup.remoteCoverCardById(automaticCandidate.id);
      await expect(suggestedCard).toBeVisible();
      // INT-028 (owner, 11-07): opened from Album Details, the already applied automatic pick is not suggested
      // again; a suggestion follows only an unactioned search and only for sharper art than the current cover.
      await expect(suggestedCard).not.toHaveClass(/\bis-suggested\b/);
      await expect(suggestedCard).not.toHaveClass(/\bis-active\b/);
      await expect(coverLookupActions.coverLookup.activeLocalCoverCard).toHaveClass(/\bis-active\b/);
      // Owner "Approve changes", 2026-12-12 (f5d2c2a8f): the first click on the cover ticked when Cover Look Up
      // opens unticks it and saves nothing; clicking it again ticks it, and Save then saves it.
      const currentCoverCard = coverLookupActions.coverLookup.localCoverCardByName('cover.jpg');
      await expect(currentCoverCard).toHaveClass(/\bis-active\b/);
      const untickSaveRequests = [];
      const recordUntickSave = (request) => {
        const { pathname } = new URL(request.url());
        if (request.method() !== 'GET' && (pathname.startsWith('/utilities/cover-lookup/local-select')
          || /\/albums\/\d+\/selected-covers$/u.test(pathname))) untickSaveRequests.push(`${request.method()} ${pathname}`);
      };
      const lookupPage = coverLookupActions.coverLookup.page;
      lookupPage.on('request', recordUntickSave);
      await coverLookupActions.coverLookup.localCoverActionWithin(currentCoverCard).click();
      await expect(currentCoverCard).not.toHaveClass(/\bis-active\b/);
      await expect(coverLookupActions.coverLookup.selectedCoverCards).toHaveCount(0);
      lookupPage.off('request', recordUntickSave);
      expect(untickSaveRequests, 'unticking the opening cover sends no save').toEqual([]);
      await coverLookupActions.selectLocalCoverByNameAndSave('cover.jpg');
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalReady();
      await expect(suggestedCard).toBeVisible();
      await expect(suggestedCard).not.toHaveClass(/\bis-suggested\b/);
      await expect(coverLookupActions.coverLookup.activeLocalCoverCard).toHaveClass(/\bis-active\b/);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-COVERS-019 automatic improvement preserves a user-owned cover and clears after gallery open', { tag: '@area:cover-providers' }, async ({
  appBarActions,
  coverLookupActions,
  galleryActions,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  test.setTimeout(240_000);

  let baselineAlbum = null;
  let baselineCover = null;
  let upgradedAlbum = null;
  let upgradedCover = null;
  // Owner 2026-12-06: the chosen picture is itself the cover (nothing is copied to cover.jpg), so it stays on disk
  // until the test ends. Owner 2026-12-07: a same-art upgrade never overwrites it.
  let artwork = null;
  let chosenFileSha256 = null;
  const readFileSha256 = async (filePath) => createHash('sha256').update(await fs.promises.readFile(filePath)).digest('hex');
  // Each rescan's cover lookup searches only the user-owned album this case follows.
  coverPassScope = await rememberRecentCoverMissesExcept({ albums: [USER_OWNED_IMPROVEMENT_TARGET] });
  try {

  await stepLogger.step('Explicitly confirm the seeded artwork, saved under another name, through the real Save flow', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(USER_OWNED_IMPROVEMENT_TARGET);
    artwork = await createSameAlbumArtwork((await coverPathForReference(opened.album.cover_ref)), randomUUID().replaceAll('-', ''));
    chosenFileSha256 = await readFileSha256(artwork.artworkPath);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    const selected = await coverLookupActions.selectLocalCoverByNameAndSave(path.basename(artwork.artworkPath));
    expect(selected.updatedAlbum.cover_selection_origin).toBe('user');
    expect(await coverPathForReference(selected.updatedAlbum.cover_ref)).toBe(artwork.artworkPath);
    expect(selected.updatedAlbum.local_cover_width).toBe(640);
    expect(selected.updatedAlbum.local_cover_height).toBe(640);
    await trackModalActions.close();
  });

  await stepLogger.step('Capture the smaller user-owned cover and its linked metadata', async () => {
    await coverLookupActions.setProviderFixtureMode('same-art-improvement');
    await coverLookupActions.resetProviderFixtureEvidence();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
      USER_OWNED_IMPROVEMENT_TARGET,
    );
    baselineAlbum = opened.album;
    expect(baselineAlbum.cover_selection_origin).toBe('user');
    expect(baselineAlbum.local_cover_width).toBe(640);
    expect(baselineAlbum.local_cover_height).toBe(640);
    expect(USER_COVER_LINKED_FIELDS.every((field) => baselineAlbum[field] == null)).toBe(true);
    await trackModalActions.waitForLoadedSummary();
    baselineCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'user-owned cover before automatic lookup',
      {
        expectedCoverPath: await coverPathForReference(baselineAlbum.cover_ref),
        expectedCoverRevision: baselineAlbum.cover_revision,
      },
    );
    await trackModalActions.waitForCoverLookupImprovementIndicator(false);
    await trackModalActions.close();
  });

  await stepLogger.step('Keep different artwork suggestion-only while the explicit cover remains undersized', async () => {
    await coverLookupActions.setProviderFixtureMode('automatic-scan');
    await coverLookupActions.resetProviderFixtureEvidence();
    await appBarActions.triggerIncrementalScanAndWait();
    await coverLookupActions.waitForAutomaticProviderSearch(USER_OWNED_IMPROVEMENT_TARGET);
    await appBarActions.waitForScanAndCoverRefreshIdle();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(USER_OWNED_IMPROVEMENT_TARGET);
    expect(await coverPathForReference(opened.album.cover_ref)).toBe(await coverPathForReference(baselineAlbum.cover_ref));
    expect(opened.album.cover_revision).toBe(baselineAlbum.cover_revision);
    expect(opened.album.cover_selection_origin).toBe('user');
    await trackModalActions.waitForLoadedSummary();
    const retained = await coverLookupActions.readDisplayedImageEvidence(trackModalActions.trackModal.detailedCoverImage,
      'undersized selection after different-art lookup', { expectedCoverPath: await coverPathForReference(baselineAlbum.cover_ref), expectedCoverRevision: baselineAlbum.cover_revision });
    expect(retained.sha256).toBe(baselineCover.sha256);
    await trackModalActions.waitForCoverLookupImprovementIndicator(true);
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await coverLookupActions.waitForRemoteCandidateCountAtLeast(1);
    expect((await coverLookupActions.readRemoteCandidateSummaries())
      .some(candidate => candidate.imageSrc.includes('user-owned-improvement-primary'))).toBe(true);
    await trackModalActions.waitForCoverLookupImprovementIndicator(false);
    await coverLookupActions.closeModal();
    const retainedAfterView = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage, 'explicit selection after viewing a different-art suggestion',
      { expectedCoverPath: await coverPathForReference(baselineAlbum.cover_ref), expectedCoverRevision: baselineAlbum.cover_revision },
    );
    expect(retainedAfterView.sha256).toBe(baselineCover.sha256);
    await trackModalActions.close();
    await coverLookupActions.setProviderFixtureMode('same-art-improvement');
    await coverLookupActions.resetProviderFixtureEvidence();
  });

  await stepLogger.step('Write the better same artwork as cover.jpg, keep the chosen file and user ownership', async () => {
    await appBarActions.triggerIncrementalScanAndWait();
    await coverLookupActions.waitForAutomaticProviderSearch(USER_OWNED_IMPROVEMENT_TARGET);
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
      USER_OWNED_IMPROVEMENT_TARGET,
    );
    upgradedAlbum = opened.album;
    // Owner 2026-12-07: "overwrite cover.jpg (previous cover.jpg gets backed up) and replace". The upgrade is
    // written as cover.jpg and selected; the user's chosen file stays on disk byte for byte.
    expect(upgradedAlbum.cover_selection_origin).toBe('user');
    expect(await coverPathForReference(upgradedAlbum.cover_ref)).toBe(path.join(path.dirname(artwork.artworkPath), 'cover.jpg'));
    expect(await readFileSha256(artwork.artworkPath)).toBe(chosenFileSha256);
    expect(upgradedAlbum.cover_revision).not.toBe(baselineAlbum.cover_revision);
    for (const field of USER_COVER_LINKED_FIELDS) {
      expect(upgradedAlbum[field]).toBeNull();
    }
    await trackModalActions.waitForLoadedSummary();
    upgradedCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'user-owned cover after same-art automatic upgrade',
      {
        expectedCoverPath: await coverPathForReference(upgradedAlbum.cover_ref),
        expectedCoverRevision: upgradedAlbum.cover_revision,
      },
    );
    expect(upgradedCover.sha256).not.toBe(baselineCover.sha256);
    await trackModalActions.waitForCoverLookupImprovementIndicator(false);
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    const reopenedUpgrade = await coverLookupActions.inspectModalComponents();
    expect(reopenedUpgrade.activeLocalCover.coverPath).toBe(await coverPathForReference(upgradedAlbum.cover_ref));
    // The replaced cover.jpg had no other copy (the chosen file is another encoding), so exactly one backup keeps
    // it for reselection, and the chosen file is still its own card. A folder still being re-listed after the
    // save answers with its previous listing first (owner, 2026-11-18), and the page shows the new listing once
    // it is complete.
    await expect.poll(async () => (await coverLookupActions.readLocalCoverNames())
      .filter((name) => /^cover-existing-/i.test(name)), {
      message: 'the replaced cover.jpg is listed once as its backup after the same-art upgrade',
      timeout: 15000,
    }).toHaveLength(1);
    expect(await coverLookupActions.readLocalCoverNames()).toContain(path.basename(artwork.artworkPath));
    expect((await coverLookupActions.readRemoteCandidateSummaries())
      .find((candidate) => candidate.imageSrc.includes('user-owned-same-art-improvement'))
      ?.selected).toBe(false);
    await coverLookupActions.closeModal();
    await trackModalActions.close();
  });

  await stepLogger.step('Skip automatic provider queries once the selected same-art upgrade is adequate', async () => {
    await appBarActions.waitForScanAndCoverRefreshIdle();
    await coverLookupActions.setProviderFixtureMode('automatic-scan');
    await coverLookupActions.resetProviderFixtureEvidence();
    await appBarActions.triggerIncrementalScanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(USER_OWNED_IMPROVEMENT_TARGET);
    expect(opened.album.cover_selection_origin).toBe('user');
    expect(await coverPathForReference(opened.album.cover_ref)).toBe(await coverPathForReference(upgradedAlbum.cover_ref));
    expect(opened.album.cover_revision).toBe(upgradedAlbum.cover_revision);
    expect(opened.album.local_cover_width).toBeGreaterThanOrEqual(1200);
    expect(opened.album.local_cover_height).toBeGreaterThanOrEqual(1200);
    const evidence = await coverLookupActions.readProviderFixtureEvidence();
    expect((evidence.apple_search_terms || []).some(term => String(term).toLowerCase().includes(USER_OWNED_IMPROVEMENT_TARGET.album.toLowerCase()))).toBe(false);
    await trackModalActions.waitForCoverLookupImprovementIndicator(false);
    await trackModalActions.close();
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
  } finally {
    await artwork?.cleanup();
  }
});

test('FTC-COVERS-019 later automatic improvement restores the unseen indicator', { tag: '@area:cover-providers' }, async ({
  appBarActions,
  coverLookupActions,
  galleryActions,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  // Owner 2026-12-06: a chosen local picture is itself the cover (nothing is copied to cover.jpg), so it stays on
  // disk until the test ends.
  let artwork = null;
  try {
  await stepLogger.step('Independently select undersized artwork through the real Save flow', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(USER_OWNED_IMPROVEMENT_TARGET);
    artwork = await createUndersizedAlbumArtwork((await coverPathForReference(opened.album.cover_ref)), randomUUID().replaceAll('-', ''));
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    const selected = await coverLookupActions.selectLocalCoverByNameAndSave(path.basename(artwork.artworkPath));
    expect(selected.updatedAlbum.cover_selection_origin).toBe('user');
    expect(selected.updatedAlbum.local_cover_width).toBe(640);
    expect(selected.updatedAlbum.local_cover_height).toBe(640);
    await trackModalActions.close();
  });
  await stepLogger.step('Prepare a distinct later automatic improvement', async () => {
    await coverLookupActions.setProviderFixtureMode('alternate-improvement');
    await coverLookupActions.resetProviderFixtureEvidence();
  });

  await stepLogger.step('Restore the unseen indicator when a later automatic lookup finds a better result', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.waitForIncrementalScanComplete();
    await appBarActions.triggerIncrementalScanAndWait();
    await coverLookupActions.waitForAutomaticProviderSearch(USER_OWNED_IMPROVEMENT_TARGET);
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
      USER_OWNED_IMPROVEMENT_TARGET,
    );
    expect(opened.album.cover_selection_origin).toBe('user');
    expect(await coverPathForReference(opened.album.cover_ref)).toBe(artwork.artworkPath);
    await trackModalActions.waitForLoadedSummary();
    await trackModalActions.waitForCoverLookupImprovementIndicator(true);
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await trackModalActions.waitForCoverLookupImprovementIndicator(false);
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
  } finally {
    await artwork?.cleanup();
  }
});

test('FTC-COVERS-019 manual lookup leaves the user-owned cover unchanged before Save', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  stepLogger,
  thirdPartyRequestEvidence,
  trackModalActions,
}) => {
  let baselineAlbum = null;
  let baselineCover = null;
  let taskTitle = '';

  await stepLogger.step('Open the user-owned album and capture its active cover', async () => {
    await coverLookupActions.setProviderFixtureMode('normal');
    await coverLookupActions.resetProviderFixtureEvidence();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
      USER_OWNED_IMPROVEMENT_TARGET,
    );
    baselineAlbum = opened.album;
    expect(baselineAlbum.cover_selection_origin).toBe('user');
    await trackModalActions.waitForLoadedSummary();
    baselineCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'user-owned cover before manual candidate search',
      {
        expectedCoverPath: await coverPathForReference(baselineAlbum.cover_ref),
        expectedCoverRevision: baselineAlbum.cover_revision,
      },
    );
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    expect((await coverLookupActions.selectLocalCoverBySourcePath(
      await coverPathForReference(baselineAlbum.cover_ref),
    )).sourcePath).toBe(await coverPathForReference(baselineAlbum.cover_ref));
  });

  await stepLogger.step('Complete a manual all-provider lookup without changing the active cover before Save', async () => {
    taskTitle = USER_OWNED_IMPROVEMENT_TARGET.album;
    await coverLookupActions.startSearch();
    await coverLookupActions.waitForRemoteCandidateCountAtLeast(1);
    expect(await coverLookupActions.readSelectedRemoteCandidateId()).toBe('');
    expect((await coverLookupActions.readActiveLocalCoverEvidence()).sourcePath)
      .toBe(await coverPathForReference(baselineAlbum.cover_ref));
    await coverLookupActions.waitForModalSearchCompleted();
    expect(await coverLookupActions.readSelectedRemoteCandidateId()).toBe('');
    await coverLookupActions.waitForDrawerBadgeCountAtLeast(1);
    await coverLookupActions.closeModal();
    await trackModalActions.close();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await coverLookupActions.waitForTaskStatus(taskTitle, /^[1-9]\d* covers? found$/);
    await coverLookupActions.closeDrawer();

    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
      USER_OWNED_IMPROVEMENT_TARGET,
    );
    expect(opened.album.cover_selection_origin).toBe('user');
    expect(await coverPathForReference(opened.album.cover_ref)).toBe(await coverPathForReference(baselineAlbum.cover_ref));
    expect(opened.album.cover_revision).toBe(baselineAlbum.cover_revision);
    for (const field of USER_COVER_LINKED_FIELDS) {
      expect(opened.album[field]).toBe(baselineAlbum[field]);
    }
    await trackModalActions.waitForLoadedSummary();
    const preservedCover = await coverLookupActions.readDisplayedImageEvidence(
      trackModalActions.trackModal.detailedCoverImage,
      'user-owned cover after manual candidate search',
      {
        expectedCoverPath: await coverPathForReference(baselineAlbum.cover_ref),
        expectedCoverRevision: baselineAlbum.cover_revision,
      },
    );
    expect(preservedCover.sha256).toBe(baselineCover.sha256);
    await trackModalActions.waitForCoverLookupImprovementIndicator(false);
    const evidence = await coverLookupActions.readProviderFixtureEvidence();
    expect(evidence.apple_search_requests).toBeGreaterThan(0);
    expect(evidence.musicbrainz_started).toBeGreaterThan(0);
    expect(thirdPartyRequestEvidence.snapshot()).toEqual([]);
  });
});

// Owner (2026-11-18): Cover Look Up was slow and blinking on every open. Every card of an opening shows at
// once; only an image still loading inside its own card may blink, and an album without art never blinks.
// Owner (COVER-LOOKUP-FIRST-OPEN): the first opening after a page load must paint the album's own images, not
// a loading or storage-unavailable state, for an album whose files exist on disk.
// Owner (round 13, COVER-LOOKUP-FIRST-OPEN): Album Details opened Cover Look Up at once, a notification card
// 1-2 s later: the lookup stayed invisible until its gallery answered (or a 1.2 s fallback). The gallery answer
// is held on the server, so the card must open on screen within the Album Details budget without it.
test('FTC-COVERS-059 a notification card opens Cover Look Up within the Album Details budget before its gallery answers', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  trackModalActions,
}, testInfo) => {
  const lookup = coverLookupActions.coverLookup;
  const budget = performanceTimingBudget('cover-lookup.modalVisibleMs');
  let taskId = '';
  try {
    await stepLogger.step('Finish a lookup so its notification card exists', async () => {
      await galleryActions.goto('/');
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.selectAlbumDetailsByIdentity(PROVIDER_STORAGE_POLICY_TARGET))
        .toEqual(PROVIDER_STORAGE_POLICY_TARGET);
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalReady();
      await coverLookupActions.setProviderFixtureMode('normal');
      taskId = String((await coverLookupActions.startSearch()).task?.id || '').trim();
      expect(taskId).not.toBe('');
      await coverLookupActions.waitForModalSearchCompleted();
      await coverLookupActions.closeModal();
      await trackModalActions.close();
    });

    await stepLogger.step('On a fresh page, open the card while its gallery answer is held', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await galleryActions.waitForGalleryReady();
      await coverLookupActions.openDrawer();
      const gallery = { requested: 0, answered: 0 };
      const isGallery = url => new URL(url).pathname === '/utilities/cover-lookup/gallery';
      const countRequest = (request) => { if (isGallery(request.url())) gallery.requested += 1; };
      const countAnswer = (response) => { if (isGallery(response.url())) gallery.answered += 1; };
      page.on('request', countRequest);
      page.on('response', countAnswer);
      await setCoverLookupGalleryHeld(testInfo, true);
      try {
        const opening = await measureInteractionToPaint(
          page,
          () => coverLookupActions.openTaskById(taskId),
          () => expect(lookup.modalDialog).toBeVisible({ timeout: budget.hardCeiling }),
        );
        expect(gallery, 'the card asked for its gallery and showed Cover Look Up before the answer')
          .toEqual({ requested: 1, answered: 0 });
        expect(opening.durationMs, `card opening took ${Math.round(opening.durationMs)} ms`)
          .toBeLessThanOrEqual(budget.targetMaximum);
        await expect(lookup.taskOpeningSpinnerById(taskId)).toHaveCount(0);
      } finally {
        await setCoverLookupGalleryHeld(testInfo, false);
        page.off('request', countRequest);
        page.off('response', countAnswer);
      }
      await coverLookupActions.waitForModalResultsReady();
      await coverLookupActions.closeModal();
    });
  } finally {
    if (taskId) {
      await coverLookupActions.openDrawer();
      const taskCard = lookup.taskCardById(taskId);
      await taskCard.getByRole('button', { name: 'Delete notification', exact: true }).click();
      await expect(taskCard).toHaveCount(0);
      await coverLookupActions.closeDrawer();
    }
  }
});

// Owner (NEW-LOOKUP-CARD, BUGFIX-23, UI-3, COV-004, UI-024, INT-028, UI-032), approved for release PR #159 on
// 2026-11-29: a new search's card is first at once, a Searching card opens fast, the suggestion stays green and is
// never shown as selected until the user picks it, and every opening starts at its top with the selection in view.
test('FTC-COVERS-062 a new search card opens fast and its suggestion stays green until picked', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(300_000);
  const lookup = coverLookupActions.coverLookup;
  const budget = performanceTimingBudget('cover-lookup.modalVisibleMs');
  const title = PROGRESSIVE_CANDIDATE_TARGET.album;
  let suggestedId = '';
  let suggestionFrames = null;

  await stepLogger.step('Start a lookup whose later providers are still searching', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(PROGRESSIVE_CANDIDATE_TARGET))
      .toEqual(PROGRESSIVE_CANDIDATE_TARGET);
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    const fixtureCover = findFixtureCoverBySubtitle(Object.values(MANUAL_PROVIDER_COVER).join(' - '));
    expect(fixtureCover).not.toBeNull();
    await coverLookupActions.setProviderFixtureMode('normal');
    await coverLookupActions.enterManualUrls(buildFixtureManualUrls(fixtureCover));
    await coverLookupActions.holdLaterProviderFixture();
    suggestionFrames = await lookup.startRemoteSuggestionObservation();
    await coverLookupActions.startSearch();
    await coverLookupActions.waitForLaterProviderFixtureBlocked();
    await coverLookupActions.waitForRemoteCandidateCountAtLeast(2);
    const suggested = lookup.remoteCoverCards.and(lookup.suggestedCoverCards);
    await expect(suggested).toHaveCount(1);
    suggestedId = String(await suggested.getAttribute('data-select-remote-cover') || '').trim();
    expect(suggestedId).not.toBe('');
    await expect(suggested).toHaveCSS('border-top-color', 'rgb(52, 211, 153)');
    await expect(lookup.saveRemoteButton).toBeDisabled();
    await coverLookupActions.closeModal();
    await trackModalActions.close();
  });

  await stepLogger.step('The new search card is first in the drawer from its first frame', async () => {
    const drawerFrames = await lookup.startDrawerOrderObservation();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForTaskStatus(title, 'Searching');
    const frames = (await lookup.finishFrameObservation(drawerFrames)).filter(titles => titles.length);
    expect(frames.length).toBeGreaterThan(0);
    expect(frames.filter(titles => titles[0] !== title), JSON.stringify(frames)).toEqual([]);
  });

  await stepLogger.step('The Searching card opens Cover Look Up within the Album Details budget', async () => {
    const opening = await measureInteractionToPaint(
      page,
      () => coverLookupActions.openTask(title),
      () => expect(lookup.modalDialog).toBeVisible({ timeout: budget.hardCeiling }),
    );
    expect(opening.durationMs, `Searching card opening took ${Math.round(opening.durationMs)} ms`)
      .toBeLessThanOrEqual(budget.targetMaximum);
    await coverLookupActions.waitForModalResultsReady();
    await expect(lookup.remoteCoverCardById(suggestedId)).toHaveClass(/\bis-suggested\b/);
  });

  await stepLogger.step('Through the rest of the search the suggestion is never shown as selected', async () => {
    await coverLookupActions.releaseLaterProviderFixture();
    await coverLookupActions.waitForModalSearchCompleted();
    const suggested = lookup.remoteCoverCards.and(lookup.suggestedCoverCards);
    await expect(suggested).toHaveCount(1);
    await expect(suggested).toHaveCSS('border-top-color', 'rgb(52, 211, 153)');
    const frames = await lookup.finishFrameObservation(suggestionFrames);
    expect(frames.length).toBeGreaterThan(0);
    expect(frames.filter(frame => frame.active.length || frame.suggested.length > 1), JSON.stringify(frames))
      .toEqual([]);
  });

  await stepLogger.step('Picking the suggestion shows both frames; the album link opens its own Album Details', async () => {
    const suggested = lookup.remoteCoverCards.and(lookup.suggestedCoverCards);
    await lookup.localCoverActionWithin(suggested).click();
    await expect(suggested).toHaveClass(/\bis-active\b/);
    await expect(suggested).toHaveClass(/\bis-suggested\b/);
    // The remote card's provider badge replaces the Selected word (owner 2026-11-19, 17ec2e1a4); its mark shows it.
    await expect(lookup.artCardCheck(suggested)).toBeVisible();
    await expect(lookup.saveRemoteButton).toBeEnabled();
    await lookup.albumDetailsLink.hover();
    expect(await lookup.readAlbumDetailsLinkStyle()).toEqual({ background: 'rgba(0, 0, 0, 0)', decoration: 'underline' });
    await lookup.albumDetailsLink.click();
    await expect(lookup.modal).toBeHidden();
    await trackModalActions.waitForLoadedSummary();
    await expect(trackModalActions.trackModal.title).toContainText(title);
    await trackModalActions.close();
    await coverLookupActions.closeDrawer();
  });

  for (const [label, viewport] of [['desktop', null], ['phone', { width: 390, height: 844 }]]) {
    await stepLogger.step(`On ${label}, Cover Look Up opens at its top with the selected cover in view`, async () => {
      if (viewport) await page.setViewportSize(viewport);
      await galleryActions.goto(COVER_LOOKUP_FILTERED_URL);
      await galleryActions.waitForGalleryReady();
      expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET)).toEqual(COVER_LOOKUP_TARGET);
      await trackModalActions.waitForLoadedSummary();
      const painted = await coverLookupActions.observeOneOpening(() => trackModalActions.openCoverLookup());
      expect(painted.length).toBeGreaterThan(0);
      expect(painted.filter(frame => frame.scrollTop !== 0 || frame.activeInView === false), JSON.stringify(painted))
        .toEqual([]);
      expect(painted.at(-1).activeInView).toBe(true);
      // On a phone Cover Look Up is a page of its own, left with its Back button.
      if (viewport) await coverLookupActions.backFromMobilePage();
      else await coverLookupActions.closeModal();
      if (viewport) await trackModalActions.backFromMobilePage();
      else await trackModalActions.close();
    });
  }
});

test('FTC-COVERS-058 a cold Album Details opening paints every LOCAL image of an album with files', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  stepLogger,
  trackModalActions,
}) => {
  const lookup = coverLookupActions.coverLookup;
  await stepLogger.step('Open Album Details on a fresh page load, so nothing of this album is cached in the page', async () => {
    await galleryActions.goto(COVER_LOOKUP_FILTERED_URL);
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(COVER_LOOKUP_TARGET)).toEqual(COVER_LOOKUP_TARGET);
    await trackModalActions.waitForLoadedSummary();
  });

  await stepLogger.step('Open Cover Look Up and require every LOCAL card to show its own decoded image', async () => {
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await expect(lookup.localCoverCards.first()).toBeVisible();
    await expect(lookup.modalBody).not.toContainText('Local artwork storage is unavailable');
    await expect(lookup.localEmptyState).toHaveCount(0);
    const cardCount = await lookup.localCoverCards.count();
    expect(cardCount).toBeGreaterThan(0);
    // The listing is settled (its count is known), not the pending heading without one.
    await expect(lookup.sectionTitles.filter({ hasText: /^LOCAL/ })).toHaveText(/^LOCAL · \d+ images?$/);
    for (let index = 0; index < cardCount; index += 1) {
      const card = lookup.localCoverCards.nth(index);
      await card.scrollIntoViewIfNeeded();
      // parity-check: allow-read-only-measurement-evaluate -- wait for and read the displayed image's decode state
      const evidence = await lookup.localCoverPreviewImage(index).evaluate(waitForDisplayedImageDecode);
      expect(isDisplayedImageEvidenceReady(evidence), JSON.stringify(evidence)).toBe(true);
      expect(evidence.currentSrc, 'the card shows its own image, not the unavailable-preview fallback')
        .not.toContain('remote-preview-unavailable');
      await expect(lookup.localCoverPreview(index)).not.toHaveClass(/has-load-error|is-loading/);
    }
    await coverLookupActions.closeModal();
    await trackModalActions.close();
  });
});

test('FTC-COVERS-048 every Cover Look Up opening shows all of its cards at once', { tag: '@area:cover-providers' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(240_000);
  const lookup = coverLookupActions.coverLookup;
  let ownedPath = '';
  const observeOpening = async (open) => {
    const observation = await lookup.startOpeningObservation();
    let samples;
    try {
      await open();
      await coverLookupActions.waitForModalReady();
      await coverLookupActions.waitForModalResultsReady();
    } finally {
      samples = await lookup.finishOpeningObservation(observation);
    }
    return samples;
  };
  // The first painted state holding any LOCAL card already holds the settled set, each card with its own
  // preview, and LOCAL never shows more placeholders than the album's one known cover.
  const expectLocalCardsAtOnce = (samples, label) => {
    const settled = samples.at(-1);
    expect(settled?.local, `${label}: settled LOCAL cards`).toBeGreaterThan(0);
    const first = samples.find(sample => sample.local > 0);
    expect(first, `${label}: ${JSON.stringify(samples.slice(0, 6))}`).toMatchObject({
      local: settled.local,
      localPreviews: settled.local,
    });
    expect(samples.filter(sample => sample.localPlaceholders > 1), label).toEqual([]);
    expect(samples.filter(sample => sample.emptyLocal), label).toEqual([]);
    return { first, settled };
  };
  const openAlbumDetails = async (target, url) => {
    await galleryActions.goto(url);
    await galleryActions.waitForGalleryReady();
    expect(await galleryActions.selectAlbumDetailsByIdentity(target)).toEqual(target);
    await trackModalActions.waitForLoadedSummary();
  };

  try {
    await stepLogger.step('Case 1: every LOCAL card appears in the first painted listing', async () => {
      await openAlbumDetails(COVER_LOOKUP_TARGET, COVER_LOOKUP_FILTERED_URL);
      const samples = await observeOpening(() => trackModalActions.openCoverLookup());
      expectLocalCardsAtOnce(samples, 'first opening');
      await coverLookupActions.closeModal();
      await trackModalActions.close();
    });

    await stepLogger.step('Case 2: an album without art opens straight into its empty state, with nothing blinking', async () => {
      await openAlbumDetails({ artist: SPLIT_FIXTURE.artist, album: SPLIT_FIXTURE.album, year: SPLIT_FIXTURE.year });
      const observation = await lookup.startOpeningObservation();
      let samples;
      try {
        await trackModalActions.openCoverLookup();
        await coverLookupActions.waitForModalReady();
        await expect(lookup.localEmptyState).toBeVisible();
      } finally {
        samples = await lookup.finishOpeningObservation(observation);
      }
      expect(samples.at(-1)).toMatchObject({ local: 0, emptyLocal: true });
      const blinking = samples.filter(sample => (
        sample.localPlaceholders || sample.loadingLines || sample.remotePlaceholders || sample.matchPlaceholders
      ));
      expect(blinking, JSON.stringify(blinking.slice(0, 5))).toEqual([]);
      await coverLookupActions.closeModal();
      await trackModalActions.close();
    });

    await stepLogger.step('Case 3: a notification opens with every REMOTE card its search found', async () => {
      await openAlbumDetails(PROVIDER_STORAGE_POLICY_TARGET);
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalReady();
      await coverLookupActions.setProviderFixtureMode('normal');
      const taskId = String((await coverLookupActions.startSearch()).task?.id || '').trim();
      expect(taskId).not.toBe('');
      await coverLookupActions.waitForModalSearchCompleted();
      const remoteIds = await coverLookupActions.readRemoteCandidateIds();
      expect(remoteIds.length).toBeGreaterThan(0);
      await coverLookupActions.closeModal();
      await trackModalActions.close();
      // A fresh page holds no gallery of this album; the notification's own match count is all it knows.
      await page.reload({ waitUntil: 'domcontentloaded' });
      await galleryActions.waitForGalleryReady();
      await coverLookupActions.openDrawer();
      const samples = await observeOpening(() => coverLookupActions.openTaskById(taskId));
      // COVER-LOOKUP-INSTANT-01: from the first frame, POSSIBLE MATCHES holds exactly one card or placeholder per
      // candidate the search found, and REMOTE (the saved remote cover) holds none of them.
      const first = samples.find(sample => sample.remote + sample.matchPlaceholders > 0);
      const shown = samples.filter(sample => sample.remote + sample.matchPlaceholders > 0);
      expect(first?.remote + first?.matchPlaceholders, JSON.stringify(samples.slice(0, 6))).toBe(remoteIds.length);
      expect(shown.filter(sample => sample.remote + sample.matchPlaceholders !== remoteIds.length || sample.remotePlaceholders),
        JSON.stringify(shown.slice(0, 6))).toEqual([]);
      expect(await coverLookupActions.readRemoteCandidateIds()).toEqual(remoteIds);
      await coverLookupActions.closeModal();
      await coverLookupActions.openDrawer();
      const taskCard = lookup.taskCardById(taskId);
      await taskCard.getByRole('button', { name: 'Delete notification', exact: true }).click();
      await expect(taskCard).toHaveCount(0);
      await coverLookupActions.closeDrawer();
    });

    await stepLogger.step("Case 4: after a cover change the reopened lookup shows the new cover's picture at once", async () => {
      await openAlbumDetails(COVER_LOOKUP_TARGET, COVER_LOOKUP_FILTERED_URL);
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalReady();
      const source = (await coverLookupActions.readLocalCoverCandidates()).find(item => (
        !item.isActive && /[\\/]Art[\\/]Back\.jpg$/i.test(item.sourcePath)
      ));
      expect(source).not.toBeUndefined();
      ownedPath = path.join(path.dirname(source.sourcePath), `instant-open-e2e-${process.pid}.jpg`);
      fs.copyFileSync(source.sourcePath, ownedPath);
      await coverLookupActions.closeModal();
      await expect.poll(async () => {
        await trackModalActions.openCoverLookup();
        await coverLookupActions.waitForModalResultsReady();
        const paths = (await coverLookupActions.readLocalCoverCandidates()).map(item => item.sourcePath);
        if (!paths.includes(ownedPath)) await coverLookupActions.closeModal();
        return paths;
      }, { message: 'Expected the owned copy to be listed in LOCAL.', timeout: 30_000 }).toContain(ownedPath);
      await coverLookupActions.selectLocalCoverBySourcePathAndSave(ownedPath);
      const samples = await observeOpening(() => trackModalActions.openCoverLookup());
      const { first } = expectLocalCardsAtOnce(samples, 'reopening after a cover change');
      // A card names its image by its opaque cover reference, never its path.
      expect(first).toMatchObject({ activeLocal: await coverReferenceForPath(ownedPath), selectedImageComplete: true });
      expect(samples.filter(sample => sample.loadingLines), 'no placeholder cards after a change').toEqual([]);
    });

    await stepLogger.step('Case 6: deleting a cover inside the lookup shows the remaining cards at once', async () => {
      const before = (await coverLookupActions.readLocalCoverCandidates()).map(item => item.sourcePath);
      const observation = await lookup.startOpeningObservation();
      let samples;
      try {
        await coverLookupActions.deleteLocalCoverBySourcePath(ownedPath);
        await coverLookupActions.waitForModalResultsReady();
      } finally {
        samples = await lookup.finishOpeningObservation(observation);
      }
      expect(fs.existsSync(ownedPath)).toBe(false);
      const afterDelete = samples.filter(sample => sample.local !== before.length);
      expect(afterDelete[0]?.local, JSON.stringify(samples.slice(0, 6))).toBe(before.length - 1);
      expect(afterDelete.filter(sample => (
        sample.local !== before.length - 1 || sample.localPlaceholders || sample.loadingLines
      ))).toEqual([]);
      expect((await coverLookupActions.readLocalCoverCandidates()).map(item => item.sourcePath)).not.toContain(ownedPath);
      const saved = page.waitForResponse(response => (
        response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/cover-lookup/local-select'
      ));
      await lookup.saveRemoteButton.click();
      expect((await (await saved).json()).ok).toBe(true);
      await expect(lookup.modal).toBeHidden();
    });

    await stepLogger.step('Case 5: after a delete the reopened lookup shows every remaining card at once', async () => {
      const samples = await observeOpening(() => trackModalActions.openCoverLookup());
      const { settled } = expectLocalCardsAtOnce(samples, 'reopening after a delete');
      expect(samples.filter(sample => sample.loadingLines), 'no placeholder cards after a delete').toEqual([]);
      expect((await coverLookupActions.readLocalCoverCandidates()).map(item => item.sourcePath)).not.toContain(ownedPath);
      expect(settled.activeLocal).not.toBe('');
      await coverLookupActions.closeModal();
      await trackModalActions.close();
    });
  } finally {
    await coverLookupActions.setProviderFixtureMode('normal');
    if (ownedPath && fs.existsSync(ownedPath)) fs.unlinkSync(ownedPath);
  }
});
