// What a case does after itself so that the next case on the same app finds the library as it was. The functional
// shard runner restores the database and the media before every invocation, so after an invocation's only case nobody
// reads that state: the runner then sets ALBUM_HAVEN_E2E_LAST_CASE and these steps are skipped. A case still stops the
// app and removes its own files, which the runner's ownership check counts.
export function isLastCaseOnThisLibrary(environment = process.env) {
  return environment.ALBUM_HAVEN_E2E_LAST_CASE === '1';
}

export async function restartForNextCase(managedAppLifecycle, environment = process.env) {
  if (!isLastCaseOnThisLibrary(environment)) await managedAppLifecycle.restart();
}

export async function rescanForNextCase({ galleryActions, appBarActions }, environment = process.env) {
  if (isLastCaseOnThisLibrary(environment)) return;
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
}
