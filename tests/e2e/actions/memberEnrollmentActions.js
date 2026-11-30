import { randomUUID } from 'node:crypto';
import { CapabilityEditorPage } from '../phase7/poms/capabilityEditorPage.js';
import { InvitationPage } from '../phase7/poms/authPages.js';
import { invitationPathFrom, signIn } from '../phase7/actions/authActions.js';
import { assignCapabilityProfile, expectExactCapabilityProfile } from '../phase7/actions/capabilityProfileEnrollment.js';
import { SettingsModalAppBar } from '../poms/index.js';
import { SettingsModalAppBarActions } from './settingsModalAppBarActions.js';

// The owner (the suite's signed-in page) adds a member with a role profile in Users & access, as phase 7 enrolls
// one; the member accepts the invitation and signs in through the login page in its own browser. Same flow as
// the path-visibility Listener (claude/e2e-cov-lt-timing-roles): fold the two together when both land.
export async function enrollMember(ownerPage, freshBrowserSession, profile) {
  const session = await freshBrowserSession.create();
  const editor = new CapabilityEditorPage(ownerPage);
  const username = `${profile.name.toLowerCase()}-${randomUUID().slice(0, 12)}`;
  const identity = { username, email: `${username}@example.test`, password: 'Cobalt Orchard 47! Glass River' };
  await editor.open();
  await editor.openAddUser();
  await editor.fillCreateUser({ ...identity, sendInvitation: false });
  await assignCapabilityProfile(editor, profile);
  await editor.submitCreateUser();
  await ownerPage.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const invitation = await editor.copyInviteLink(username);
  await session.page.goto(invitationPathFrom(invitation));
  await new InvitationPage(session.page).complete(identity.password);
  await signIn(session.page, identity, '/');
  await editor.openEditUser(username);
  await ownerPage.reload();
  await expectExactCapabilityProfile(editor, profile);
  return {
    ...session,
    identity,
    settingsModalAppBarActions: new SettingsModalAppBarActions(new SettingsModalAppBar(session.page)),
  };
}
