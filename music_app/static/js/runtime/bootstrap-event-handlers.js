// Keep this file as a thin registration seam; feature logic belongs in
// feature-owned bootstrap handler files rather than accumulating here.
document.addEventListener('click', (event) => {
  if (consumeArtistTreeLongPressClick(event) || consumeAlbumCardLongPressClick(event)) return;
  if (handleCoverSourceBadgeClick(event)) return;
  const closeScanPageButton = event.target?.closest?.('[data-close-scan-page]') || null;
  if (closeScanPageButton) {
    event.preventDefault();
    closeScanPage();
    return;
  }
  if (handleGalleryBootstrapSearchClick(event)) return;
  if (handleSidebarArtistSelectionClick(event)) return;
  if (handleArtistsDrawerClick(event)) return;

  const cancelLibraryScanButton = event.target.closest('[data-cancel-library-scan="1"]');
  if (cancelLibraryScanButton && !cancelLibraryScanButton.disabled) {
    event.preventDefault();
    cancelLibraryScan();
    return;
  }

  const browseScannedLibraryButton = event.target.closest('[data-browse-scanned-library="1"]');
  if (browseScannedLibraryButton && !browseScannedLibraryButton.disabled) {
    event.preventDefault();
    browseScannedLibrarySnapshot();
    return;
  }

  handleUtilityBootstrapClick(event);
  if (event.defaultPrevented) return;
  handleGalleryBootstrapClick(event);
});

document.addEventListener('wheel', (event) => {
  handleGalleryBootstrapWheel(event);
}, { passive: false });

document.addEventListener('dblclick', (event) => {
  handleGalleryBootstrapDoubleClick(event);
});

document.addEventListener('pointerdown', (event) => {
  handleGalleryBootstrapPointerDown(event);
});

document.addEventListener('pointermove', (event) => {
  handleGalleryBootstrapPointerMove(event);
});

document.addEventListener('pointerup', (event) => {
  handleGalleryBootstrapPointerUp(event);
});

document.addEventListener('pointercancel', () => {
  handleGalleryBootstrapPointerCancel();
});

document.getElementById('search-form')?.addEventListener('submit', (event) => {
  handleGalleryBootstrapSearchSubmit(event);
});

document.addEventListener('submit', (event) => {
  handleUtilityBootstrapSubmit(event);
});

document.addEventListener('mousedown', (event) => {
  if (handleGalleryBootstrapSearchMouseDown(event)) return;
  handleUtilityBootstrapMouseDown(event);
});

document.addEventListener('keydown', (event) => {
  if (handleCoverSourceBadgeKeyDown(event)) return;
  handleUtilityBootstrapKeyDown(event);
});

document.addEventListener('mouseover', (event) => {
  if (handleUtilityBootstrapMouseOver(event)) return;
  handleGalleryBootstrapMouseOver(event);
});
document.addEventListener('mousemove', (event) => {
  if (handleUtilityBootstrapMouseOver(event)) event.preventDefault();
});

document.addEventListener('mouseup', (event) => {
  handleUtilityBootstrapMouseUp(event);
});

document.addEventListener('mouseout', (event) => {
  handleGalleryBootstrapMouseOut(event);
});

document.addEventListener('focusin', (event) => {
  handleGalleryBootstrapFocusIn(event);
});

document.addEventListener('focusout', (event) => {
  handleGalleryBootstrapFocusOut(event);
});

document.getElementById('albums-scroll')?.addEventListener('scroll', () => {
  handleGalleryBootstrapAlbumsScroll();
}, { passive: true });

window.addEventListener('resize', () => {
  handleGalleryBootstrapResize();
});

document.addEventListener('input', (event) => {
  handleUtilityBootstrapInput(event);
});

document.addEventListener('paste', async (event) => {
  await handleUtilityBootstrapPaste(event);
});

document.addEventListener('dragstart', (event) => {
  handleUtilityBootstrapDragStart(event);
});

document.addEventListener('dragover', (event) => {
  handleUtilityBootstrapDragOver(event);
});

document.addEventListener('drop', async (event) => {
  await handleUtilityBootstrapDrop(event);
});

document.addEventListener('dragend', () => {
  handleUtilityBootstrapDragEnd();
});

document.addEventListener('copy', (event) => {
  handleCoverLookupTaskOpenCopy(event);
});

document.addEventListener('change', (event) => {
  handleUtilityBootstrapChange(event);
});

const searchInput = document.getElementById('search-input');
searchInput?.addEventListener('search', syncSearchClear);
searchInput?.addEventListener('blur', handleGalleryBootstrapSearchBlur);
searchInput?.addEventListener('focus', handleGalleryBootstrapSearchFocus);
searchInput?.addEventListener('keydown', handleGalleryBootstrapSearchKeyDown);
searchInput?.addEventListener('input', () => {
  handleGalleryBootstrapSearchInput(searchInput.value || '');
});

window.addEventListener('popstate', () => {
  if (typeof handleImageLightboxPopState === 'function' && handleImageLightboxPopState()) return;
  if (typeof handleRatingSheetPopState === 'function' && handleRatingSheetPopState()) return;
  // A phone-width page's own Back restores its parent's exact anchor: the saved place would land beside it.
  if (typeof handleMobilePagePopState === 'function' && handleMobilePagePopState()) return;
  handleGalleryBootstrapPopState();
  if (typeof restoreTraversedPlace === 'function') restoreTraversedPlace();
});
