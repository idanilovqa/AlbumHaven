import { waitForState } from './clockScope.js';
export async function waitForScanDrivenGalleryReady({
  galleryActions,
  navigationPanelActions,
  sidebarHydration = 'preview',
  minimumSidebarCount = 40,
  minimumVisibleCoverCount,
}) {
  await navigationPanelActions.openArtistTree();
  const requiredSidebarCount = sidebarHydration === 'full'
    ? Number(minimumSidebarCount || 40)
    : 1;
  if (sidebarHydration === 'full') {
    await navigationPanelActions.waitForSidebarFullyHydrated({
      timeout: 60000,
      minimumSidebarCount: Math.max(0, requiredSidebarCount - 1),
    });
  } else {
    if (typeof navigationPanelActions.setArtistTreeFolded === 'function') {
      await navigationPanelActions.setArtistTreeFolded(false);
    }
    await waitForState(navigationPanelActions.navigationPanel.allArtistsLink, {
      state: 'visible',
      timeout: 60000,
    });
  }
  await waitForState(galleryActions.galleryPage.albumCards.first(), {
    state: 'visible',
    timeout: 60000,
  });
  await galleryActions.waitForVisibleGalleryCoversLoaded({
    minimumCount: Number(minimumVisibleCoverCount || 6),
    timeout: 60000,
  });
}
