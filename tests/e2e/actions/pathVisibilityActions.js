import { randomUUID } from 'node:crypto';
import path from 'node:path';
import { expect } from '@playwright/test';
import { GlobalPlayer, SettingsModalAppBar, UtilityTabBar } from '../poms/index.js';
import { PathExposurePage } from '../poms/pathExposurePage.js';
import { GlobalPlayerActions } from './globalPlayerActions.js';
import { SettingsModalAppBarActions } from './settingsModalAppBarActions.js';
import { UtilityTabBarActions } from './utilityTabBarActions.js';
import { observePlaybackPcmTraffic } from '../helpers/gaplessPlaybackHelpers.js';
import { createPathVisibilityFixture } from '../helpers/pathVisibilityFixture.js';
import { removeAlbumSourceOwnershipFixture } from '../helpers/albumSourceOwnershipFixture.js';
import { observePathExposure, pathMarkers } from '../helpers/pathExposureEvidence.js';
import { CapabilityEditorPage } from '../phase7/poms/capabilityEditorPage.js';
import { InvitationPage } from '../phase7/poms/authPages.js';
import { invitationPathFrom, signIn } from '../phase7/actions/authActions.js';
import { assignCapabilityProfile, expectExactCapabilityProfile } from '../phase7/actions/capabilityProfileEnrollment.js';
import { ROLE_PROFILES } from '../phase7/actions/capabilityProfiles.js';

export const LISTENER = ROLE_PROFILES.find((profile) => profile.name === 'Listener');

/** Owned media written while the app is stopped, then found by the normal full scan, as a library change is. */
export async function installPathVisibilityFixture({ managedAppLifecycle, galleryActions, appBarActions }) {
  await managedAppLifecycle.stop();
  let fixture;
  try {
    fixture = await createPathVisibilityFixture(`E2E Album Source Ownership ${randomUUID().replaceAll('-', '')}`);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  return fixture;
}

export async function uninstallPathVisibilityFixture(fixture, { managedAppLifecycle, galleryActions, appBarActions }) {
  await managedAppLifecycle.stop();
  try {
    if (fixture) await removeAlbumSourceOwnershipFixture(fixture);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
}

/**
 * The owner adds a Listener in Users & access, as phase 7 enrolls a role, and the member accepts the invitation
 * and signs in through the login page in its own browser. Everything the member's page receives from that
 * sign-in on is recorded for path exposure.
 */
export async function enrollListenerMember(ownerPage, freshBrowserSession, { origin, fixture }) {
  const session = await freshBrowserSession.create();
  const editor = new CapabilityEditorPage(ownerPage);
  const username = `listener-${randomUUID().slice(0, 12)}`;
  const identity = { username, email: `${username}@example.test`, password: 'Cobalt Orchard 47! Glass River' };
  await editor.open();
  await editor.openAddUser();
  await editor.fillCreateUser({ ...identity, sendInvitation: false });
  await assignCapabilityProfile(editor, LISTENER);
  await editor.submitCreateUser();
  await ownerPage.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const invitation = await editor.copyInviteLink(username);
  await session.page.goto(invitationPathFrom(invitation));
  await new InvitationPage(session.page).complete(identity.password);
  // From the member's first sign-in on, everything its page receives is recorded.
  const markers = memberPathMarkers(fixture);
  const exposure = observePathExposure(session.page, { origin, markers });
  await signIn(session.page, identity, '/');
  await editor.openEditUser(username);
  await ownerPage.reload();
  await expectExactCapabilityProfile(editor, LISTENER);
  const playbackEvidence = observePlaybackPcmTraffic(session.page);
  return {
    ...session,
    identity,
    markers,
    exposure,
    playbackEvidence,
    pathExposurePage: new PathExposurePage(session.page),
    globalPlayerActions: new GlobalPlayerActions(new GlobalPlayer(session.page)),
    settingsModalAppBarActions: new SettingsModalAppBarActions(new SettingsModalAppBar(session.page)),
    utilityTabBarActions: new UtilityTabBarActions(new UtilityTabBar(session.page)),
  };
}

/** Every spelling of the library roots and of the fixture's folders, which a member must never receive. */
export function memberPathMarkers(fixture) {
  const roots = [fixture.mediaRoot, ...[
    'ALBUM_HAVEN_MEDIA_ROOT', 'ALBUM_HAVEN_E2E_WRITABLE_MEDIA_ROOT', 'ALBUM_HAVEN_E2E_TEMP_ROOT', 'ALBUM_HAVEN_FIXTURE_ROOT',
  ].map((name) => process.env[name])];
  // A folder name followed by a separator is a path; the artist name alone (the owned folder's name) is not.
  const ownedFolder = path.basename(fixture.owner);
  return pathMarkers([...roots, `${ownedFolder}\\`, `${ownedFolder}/`]);
}

export async function openLooseTracks(artistPageSettingsActions, trackTitle) {
  await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
  await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRowByTitle(trackTitle)).toHaveCount(1);
}

export async function readLooseTrackPath(artistPageSettingsActions, trackTitle) {
  const pathText = artistPageSettingsActions.artistPageSettings.nonAlbumTrackPathTextByTitle(trackTitle);
  await expect(pathText).toBeVisible();
  return { text: String(await pathText.textContent() || '').trim(), title: await pathText.getAttribute('title') };
}

export async function playLooseTrack(artistPageSettingsActions, trackTitle) {
  const playButton = artistPageSettingsActions.artistPageSettings.nonAlbumTrackPlayButtonByTitle(trackTitle);
  const track = {
    path: String(await playButton.getAttribute('data-track-path') || ''),
    title: String(await playButton.getAttribute('data-track-title') || ''),
  };
  await playButton.click();
  return track;
}

/** Plays a track and proves real audio reached the speakers for it. */
export async function expectTrackPlays({ playbackEvidence, globalPlayerActions }, play) {
  const mark = await playbackEvidence.playbackMark();
  const track = await play();
  await globalPlayerActions.waitForCurrentTrack({ path: track.path, trackTitle: track.title });
  const evidence = await playbackEvidence.waitForTrackPlaybackEvidence({ after: mark, path: track.path });
  expect(evidence.nonZeroSamples, `${track.title} produced audio`).toBeGreaterThan(0);
  expect(evidence.renderedFrameDelta, `${track.title} rendered audio frames`).toBeGreaterThan(0);
  await globalPlayerActions.pauseIfPlaying();
  return track;
}

export async function readDuplicateFolders(trackModalActions) {
  const { duplicateSourceTabs, duplicateFolderButtons } = trackModalActions.trackModal;
  const read = async (locator, attribute) => Promise.all((await locator.all()).map(async (item) => (
    attribute ? String(await item.getAttribute(attribute) || '') : String(await item.textContent() || '').trim()
  )));
  return {
    tabLabels: await read(duplicateSourceTabs),
    tabTitles: await read(duplicateSourceTabs, 'title'),
    folderButtonTitles: await read(duplicateFolderButtons, 'title'),
  };
}
