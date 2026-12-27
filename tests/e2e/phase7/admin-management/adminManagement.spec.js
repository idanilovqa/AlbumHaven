import { AccountPage, InvitationPage, MembersPage } from '../poms/authPages.js';
import { SettingsModalAppBar } from '../../poms/settingsModalAppBar.js';
import { SettingsModalAppBarActions } from '../../actions/settingsModalAppBarActions.js';
import { UtilityAppearanceTab } from '../../poms/utilityAppearanceTab.js';
import { UtilityAppearanceActions } from '../../actions/utilityAppearanceActions.js';
import { UtilityTabBar } from '../../poms/utilityTabBar.js';
import { UtilityTabBarActions } from '../../actions/utilityTabBarActions.js';
import { GlobalPlayer } from '../../poms/globalPlayer.js';
import { authenticatedPageGet } from '../../helpers/authenticatedPageRequest.js';
import { invitationPathFrom, OWNER, signIn } from '../actions/authActions.js';
import {
  databaseAction,
  databaseState,
  expect,
  test,
  waitForMessage,
} from '../support/baseFixtures.js';

const LISTENER = Object.freeze({
  username: 'listener.plus',
  email: 'listener+phase7@example.test',
  password: 'Cobalt Tundra 47! Glass Harbor',
});

const SMTP_LISTENER = Object.freeze({
  username: 'smtp.listener',
  email: 'smtp.listener+phase7@example.test',
  password: 'Amber Quasar 82! Frosted Pine',
});

const MENU_LISTENER = Object.freeze({
  username: 'menu.listener',
  email: 'menu.listener+phase7@example.test',
  password: 'Copper Orchard 68! Silent Moon',
});

const LISTENER_CAPABILITIES = Object.freeze([
  'View library',
  'Play music',
]);

const EDITABLE_CAPABILITIES = Object.freeze([
  'View library',
  'Play music',
  'Edit audio tags',
  'Change covers',
  'Delete covers and missing inventory',
  'Administer users and access',
  'Create loops',
  'Practice with loops',
  'Repair files, rules and logs',
  'Move music',
]);

 test('FTC-ADMIN-WEB-001 an administrator confirms once after ten minutes, then saves repeatedly in place', async ({ page }) => {
  await signIn(page, OWNER, '/admin/members');
  const members = new MembersPage(page);
  await members.openAddUser();
  await members.createUser({ username: 'keyboard.listener', email: 'keyboard.listener@example.test' });
  const row = page.getByRole('row').filter({ hasText: 'keyboard.listener' });
  await row.getByRole('button', { name: 'Actions for keyboard.listener' }).click();
  await row.getByRole('menuitem', { name: 'Edit', exact: true }).click();
  await expect(members.adminForm).toBeVisible();
  await databaseAction('age-owner-authentication');
  const mutations = [];
  page.on('request', (request) => {
    const pathname = new URL(request.url()).pathname;
    if (pathname === '/account/confirm-identity' || request.method() === 'PATCH' && /^\/admin\/accounts\/\d+$/.test(pathname)) {
      mutations.push({ pathname, method: request.method() });
    }
  });
  await members.saveChanges.click();
  await members.confirmIdentityWith('not the password');
  await expect(members.confirmIdentity).toContainText('The password was not accepted.');
  await members.confirmIdentityWith(OWNER.password);
  await expect(members.confirmIdentity).not.toBeVisible();
  await expect(members.savedStatus).toHaveText('Changes saved.');
  await members.capabilitySwitch('Repair files, rules and logs').check();
  await members.saveWithoutLeaving();
  expect(mutations.map(({ method }) => method)).toEqual(['PATCH', 'POST', 'POST', 'PATCH', 'PATCH']);
  await page.reload();
  await expect(members.capabilitySwitch('Repair files, rules and logs')).toBeChecked();
});

 test('FTC-ADMIN-WEB-002 admin last-row actions remain usable in the scrolling tablet roster', async ({ page }) => {
  await signIn(page, OWNER, '/admin/members');
  const members = new MembersPage(page);
  await members.openAddUser();
  await members.createUser({ username: 'zzz.menu', email: 'zzz.menu@example.test' });
  await page.setViewportSize({ width: 800, height: 720 });
  const row = page.getByRole('row').last();
  await expect(row).toContainText('zzz.menu');
  const trigger = row.getByRole('button', { name: 'Actions for zzz.menu' });
  await trigger.scrollIntoViewIfNeeded();
  const table = page.getByRole('table', { name: 'Managed users' });
  // parity-check: allow-read-only-measurement-evaluate -- compare native table scroll geometry before and after opening its menu
  const before = await table.evaluate((element) => ({ top: element.scrollTop, height: element.scrollHeight }));
  await trigger.click();
  const menu = row.getByRole('menu');
  await expect(menu.getByRole('menuitem')).toHaveCount(3);
  await expect.poll(() => members.menuItemsAreHitTestable(menu)).toBe(true);
  // parity-check: allow-read-only-measurement-evaluate -- opening the floating menu must not expand or scroll the table vertically
  expect(await table.evaluate((element) => ({ top: element.scrollTop, height: element.scrollHeight }))).toEqual(before);
  await menu.getByRole('menuitem').first().press('Escape');
  await expect(trigger).toBeFocused();
  await expect(menu).toBeHidden();
  await trigger.click();
  const tableBox = await table.boundingBox();
  await page.mouse.move(tableBox.x + tableBox.width / 2, tableBox.y + tableBox.height / 2);
  await page.mouse.wheel(-100, 0);
  await expect(menu).toBeHidden();
  await trigger.click();
  await page.setViewportSize({ width: 810, height: 720 });
  await expect(menu).toBeHidden();
  await trigger.click();
  await menu.getByRole('menuitem', { name: 'Edit', exact: true }).click();
  await expect(members.adminForm).toBeVisible();
  await expect(members.openActionMenus).toHaveCount(0);
});

 test('FTC-PERMISSIONS-011 owner discovers Settings and Users through the shared rounded menu', async ({ page }) => {
  await signIn(page);
  const menu = new SettingsModalAppBar(page);
  const actions = new SettingsModalAppBarActions(menu);
  await expect(menu.toolbarAdminLink).toBeHidden();
  await menu.settingsButton.click();
  await expect(menu.accountMenu).toBeVisible();
  await expect(menu.accountMenu.getByRole('menuitem')).toHaveCount(3);
  await expect(menu.accountMenu.getByRole('menuitem').nth(0)).toHaveAccessibleName('Settings');
  await expect(menu.accountMenu.getByRole('menuitem').nth(1)).toHaveAccessibleName('Admin Panel');
  await expect(menu.accountMenu.getByRole('menuitem').nth(2)).toHaveAccessibleName('Sign Out');
  await expect(menu.settingsButton).toHaveAttribute('aria-expanded', 'true');
  await expect(menu.settingsMenuItem).not.toBeFocused();
  await menu.settingsButton.press('Escape');
  await expect(menu.accountMenu).toBeHidden();
  await menu.settingsButton.press('ArrowDown');
  await expect(menu.accountMenu).toBeVisible();
  await expect(menu.settingsMenuItem).toBeFocused();
  await menu.adminPanelMenuItem.hover();
  await expect(menu.adminPanelMenuItem).toHaveCSS('border-radius', '9px');
  await expect.poll(async () => {
    const { actual, expected } = await menu.readAdminHoverTheme();
    return actual.every((channel, index) => Math.abs(channel - expected[index]) <= 1);
  }).toBe(true);
  await menu.settingsMenuItem.press('Escape');
  await expect(menu.accountMenu).toBeHidden();
  await expect(menu.settingsButton).toBeFocused();
  await actions.openSettings();
  await expect(menu.modal).toBeVisible();
  await expect(menu.accountMenu).toBeHidden();
  await expect(menu.modal.getByRole('link', { name: 'Users & access' })).toHaveCount(0);
  await actions.closeSettings();
  await menu.settingsButton.click();
  await menu.adminPanelMenuItem.click();
  await expect(page).toHaveURL(/\/admin\/members$/);
  await expect(page.getByRole('link', { name: 'Users', exact: true })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByRole('link', { name: 'Back to library', exact: true })).toBeVisible();
  const members = new MembersPage(page);
  await expect(members.placeholderEntries).toHaveCount(0);
  const account = await members.openMyAccount();
  await expect(account.heading).toBeVisible();
  await expect(account.signedInIdentity).toContainText(new RegExp(OWNER.username, 'i'));
  await expect(account.myAccountLink).toHaveAttribute('aria-current', 'page');
  await expect(account.currentPassword).toBeEditable();
  await expect(account.newPassword).toBeEditable();
  await expect(account.confirmPassword).toBeEditable();
  await expect(account.activeSessions).toBeVisible();
  await expect(account.currentDevice).toContainText('Active now');
  await expect(account.currentDevice).toContainText('Current');
  const returnedMembers = await account.openUsers();
  await expect(returnedMembers.usersLink).toHaveAttribute('aria-current', 'page');
  await expect(returnedMembers.placeholderEntries).toHaveCount(0);
});

 test('FTC-PERMISSIONS-012 limited member sees no Admin Panel and signs out through the shared menu', async ({ page, freshBrowserSession }) => {
  await signIn(page);
  const members = new MembersPage(page);
  await members.open();
  await members.openAddUser();
  await members.fillCreateUser({ ...MENU_LISTENER, sendInvitation: false });
  await members.submitCreateUser();
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const invite = await members.copyInviteLink(MENU_LISTENER.username);
  const recipient = await freshBrowserSession.create();
  await recipient.page.goto(invitationPathFrom(invite));
  await new InvitationPage(recipient.page).complete(MENU_LISTENER.password);
  await signIn(recipient.page, MENU_LISTENER);
  const menu = new SettingsModalAppBar(recipient.page);
  await menu.settingsButton.click();
  await expect(menu.accountMenu).toBeVisible();
  await expect(menu.settingsMenuItem).toBeVisible();
  await expect(menu.adminPanelMenuItem).toHaveCount(0);
  await expect(menu.signOutMenuItem).toBeVisible();
  const statusResponse = await authenticatedPageGet(recipient.page, '/status');
  expect(statusResponse.ok()).toBe(true);
  expect((await statusResponse.json()).allowed_actions).not.toHaveProperty('library.loops.create');
  await menu.settingsMenuItem.click();
  const appearance = new UtilityAppearanceTab(recipient.page);
  const appearanceActions = new UtilityAppearanceActions(appearance);
  await new UtilityTabBarActions(new UtilityTabBar(recipient.page)).openTab('appearance');
  await appearanceActions.waitForReady();
  await appearanceActions.openSection('seekbar');
  await expect(appearance.loopStyleButton('capsule')).toHaveCount(0);
  await expect(appearance.loopStyleButton('companion')).toHaveCount(0);
  await expect(new GlobalPlayer(recipient.page).loopScissorsButton).toBeHidden();
  await appearanceActions.openSection('backgrounds');
  await appearanceActions.choosePalette('harbor-mint');
  await appearanceActions.save();
  const preferences = await authenticatedPageGet(recipient.page, '/account/appearance');
  expect(preferences.ok()).toBe(true);
  expect((await preferences.json()).palette_id).toBe('harbor-mint');
  await menu.closeButton.click();
  await menu.settingsButton.click();
  await menu.signOutMenuItem.click();
  await expect(recipient.page).toHaveURL(/\/login$/);
  const protectedAccount = await recipient.page.goto('/account');
  expect(protectedAccount.status()).toBe(401);
  await expect(recipient.page.getByText('Authentication required.')).toBeVisible();
});

async function createListener(page) {
  const members = new MembersPage(page);
  await members.open();
  await members.openAddUser();
  await members.fillCreateUser({
    username: LISTENER.username,
    email: LISTENER.email,
    sendInvitation: true,
  });
  const requestSeen = page.waitForRequest(
    (request) => request.method() === 'POST'
      && new URL(request.url()).pathname === '/admin/accounts',
  );
  const creation = members.submitCreateUser();
  await requestSeen;
  await expect.poll(async () => (
    (await databaseState()).accounts.some(
      (account) => account.username_display === LISTENER.username,
    )
  )).toBe(true);
  return { completion: creation };
}

 test('FTC-ADMIN-WEB-003 creates, rotates, accepts, and signs in through a copied invitation', async ({ page, freshBrowserSession }) => {
  await signIn(page);
  const members = new MembersPage(page);
  await members.open();
  await members.openAddUser();
  await members.fillCreateUser({ ...LISTENER, sendInvitation: false });
  await members.submitCreateUser();

  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const firstUrl = await members.copyInviteLink(LISTENER.username);
  const secondUrl = await members.copyInviteLink(LISTENER.username);

  const recipient = await freshBrowserSession.create();
  await recipient.page.goto(invitationPathFrom(firstUrl));
  await expect(
    recipient.page.getByText('Invitation link is invalid or expired.'),
  ).toBeVisible();

  await recipient.page.goto(invitationPathFrom(secondUrl));
  await new InvitationPage(recipient.page).complete(LISTENER.password);
  await signIn(recipient.page, LISTENER, '/account');
  await expect(
    new AccountPage(recipient.page).heading,
  ).toBeVisible();

  const account = new AccountPage(recipient.page);
  await expect(account.myAccountLink).toHaveAttribute('aria-current', 'page');
  await expect(account.usersLink).toHaveCount(0);
  await expect(account.signedInIdentity).toContainText(LISTENER.username);
  await expect(account.currentPassword).toBeEditable();
  await expect(account.activeSessions).toBeVisible();
  await expect(account.currentDevice).toContainText('Current');

  await recipient.page.goto(invitationPathFrom(secondUrl));
  await expect(
    recipient.page.getByText('Invitation link is invalid or expired.'),
  ).toBeVisible();
});

 test('FTC-ADMIN-WEB-004 delivers a usable invitation through the local SMTP capture server', async ({ page, freshBrowserSession }) => {
  await signIn(page);
  const members = new MembersPage(page);
  await members.open();
  await members.openAddUser();
  await members.fillCreateUser({ ...SMTP_LISTENER, sendInvitation: true });
  await members.submitCreateUser();

  const message = await waitForMessage(SMTP_LISTENER.email);
  expect(message.body).not.toContain(SMTP_LISTENER.password);

  const recipient = await freshBrowserSession.create();
  await recipient.page.goto(invitationPathFrom(message.body));
  await new InvitationPage(recipient.page).complete(SMTP_LISTENER.password);
  await signIn(recipient.page, SMTP_LISTENER, '/account');
  await expect(
    new AccountPage(recipient.page).heading,
  ).toBeVisible();
});

 test('FTC-PERMISSIONS-009 denies limited administration and preserves owner-only authority', async ({ page, freshBrowserSession }) => {
  await signIn(page);
  const { completion } = await createListener(page);
  await completion;
  const invitationMessage = await waitForMessage(
    LISTENER.email,
    (message) => /invitation/i.test(message.subject),
  );

  const ownerState = await databaseState();
  const ownerId = ownerState.owner.id;
  await page.goto('/admin/accounts/new');
  await expect(page.getByText('system.admin')).toHaveCount(0);
  const newMember = new MembersPage(page);
  await expect(newMember.capabilityRole).toHaveCount(0);
  await expect(newMember.roles.getByRole('checkbox')).toHaveCount(5);
  await expect(newMember.assignedRoles).toHaveCount(1);
  await expect(newMember.roles.getByRole('checkbox', { name: 'Listener', exact: true })).toBeChecked();

  const listenerSession = await freshBrowserSession.create();
  const listenerPage = listenerSession.page;
  await listenerPage.goto(invitationPathFrom(invitationMessage));
  await new InvitationPage(listenerPage).complete(LISTENER.password);
  await signIn(listenerPage, {
    username: LISTENER.username,
    password: LISTENER.password,
  }, '/account');
  const denied = await listenerPage.goto('/admin/members');
  expect(denied.status()).toBe(403);
  await expect(listenerPage.getByText('Action not permitted.')).toBeVisible();

  await page.goto(`/admin/accounts/${ownerId}`);
  const members = new MembersPage(page);
  await expect(members.capabilityRole).toHaveCount(0);
  await expect(members.roles).toHaveCount(0);
  await expect(members.ownerFullAccess).toBeVisible();
  await expect(members.libraryAccess).toBeChecked();
  await expect(members.libraryAccess).toBeDisabled();
  await expect(members.capabilitySwitches).toHaveCount(EDITABLE_CAPABILITIES.length);
  for (const label of EDITABLE_CAPABILITIES) {
    // Move remains a visible, unavailable placeholder even for the owner.
    await expect(members.capabilitySwitch(label)).toBeChecked({ checked: label !== 'Move music' });
    await expect(members.capabilitySwitch(label)).toBeDisabled();
  }
  await expect(page.getByRole('button', { name: 'Send email', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Resend email', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Revoke sessions' })).toBeVisible();
  await expect(page.getByRole('button', { name: /Disable account/ })).toHaveCount(0);
  const allowed = await members.readAllowedActions();
  expect(allowed['accounts.manage']).toBe(true);
  expect(allowed['accounts.membership.manage']).toBe(true);
  expect(allowed['accounts.capabilities.manage']).toBe(true);
  expect(allowed['accounts.welcome.send']).toBe(true);
  expect(allowed['accounts.password_reset.send']).toBe(true);
  expect(allowed['system.admin']).toBeUndefined();

  const csrf = (await page.context().cookies()).find(
    (cookie) => cookie.name === '__Host-album_haven_csrf',
  );
  const session = (await page.context().cookies()).find(
    (cookie) => cookie.name === '__Host-album_haven_session',
  );
  const ownerMutation = await page.context().request.patch(`/admin/accounts/${ownerId}`, {
    headers: {
      Cookie: `${session.name}=${session.value}; ${csrf.name}=${csrf.value}`,
      Origin: new URL(page.url()).origin,
      'X-Album-Haven-CSRF': csrf.value,
    },
    data: {
      is_active: false,
      current_library_access: false,
      capability_keys: ['library.browse.read'],
      confirm_disable: true,
      confirm_remove_access: true,
    },
  });
  expect(ownerMutation.status()).toBe(403);
  expect((await databaseState()).owner.is_active).toBe(true);

  await page.goto('/admin/members');
  const listenerRow = page.getByRole('row').filter({ hasText: LISTENER.username });
  await listenerRow.getByRole('button', {
    name: `Actions for ${LISTENER.username}`,
  }).click();
  await listenerRow.getByRole('menuitem', { name: 'Edit' }).click();
  await expect(members.capabilityRole).toHaveCount(0);
  await expect(members.assignedRoles).toHaveCount(1);
  await expect(members.roles.getByRole('checkbox', { name: 'Listener', exact: true })).toBeChecked();
  await expect(members.libraryAccess).toBeChecked();
  await expect(members.libraryAccess).toBeEnabled();
  await expect(members.capabilitySwitches).toHaveCount(EDITABLE_CAPABILITIES.length);
  await expect(members.checkedCapabilitySwitches).toHaveCount(LISTENER_CAPABILITIES.length);
  for (const label of EDITABLE_CAPABILITIES) {
    const inherited = LISTENER_CAPABILITIES.includes(label);
    await expect(members.capabilitySwitch(label)).toBeChecked({ checked: inherited });
    if (inherited || label === 'Move music') {
      await expect(members.capabilitySwitch(label)).toBeDisabled();
    } else {
      await expect(members.capabilitySwitch(label)).toBeEnabled();
    }
  }
  await expect(
    page.getByRole('button', { name: 'Resend email', exact: true }),
  ).toHaveCount(0);
  await page.getByRole('button', { name: 'Send email', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('If delivery is available');
  const resetMessage = await waitForMessage(
    LISTENER.email,
    (message) => /reset/i.test(message.subject),
  );
  expect(page.url()).not.toContain('token=');
  expect(await members.readDocumentText()).not.toContain('purpose=password-reset');
  expect(resetMessage.body).not.toContain(LISTENER.password);
});

 test('FTC-PERMISSIONS-009 Owner save preserves inherited capabilities and membership', async ({ page }) => {
  await signIn(page);
  const members = new MembersPage(page);
  await members.open();
  await members.openEditUser(OWNER.username);
  const before = await databaseState();
  expect(before.owner_membership_role).toBe('owner');
  await expect(members.capabilityRole).toHaveCount(0);
  await expect(members.ownerFullAccess).toBeVisible();
  await expect(members.libraryAccess).toBeChecked();
  await expect(members.libraryAccess).toBeDisabled();

  await members.submitAccountChanges();
  await members.openEditUser(OWNER.username);
  await expect(members.capabilityRole).toHaveCount(0);
  await expect(members.roles).toHaveCount(0);
  await expect(members.ownerFullAccess).toBeVisible();
  await expect(members.libraryAccess).toBeChecked();
  await expect(members.libraryAccess).toBeDisabled();
  await expect(members.capabilitySwitches).toHaveCount(EDITABLE_CAPABILITIES.length);
  for (const label of EDITABLE_CAPABILITIES) {
    // Move remains a visible, unavailable placeholder even for the owner.
    await expect(members.capabilitySwitch(label)).toBeChecked({ checked: label !== 'Move music' });
    await expect(members.capabilitySwitch(label)).toBeDisabled();
  }
  const after = await databaseState();
  expect(after.owner_membership_role).toBe(before.owner_membership_role);
  expect(after.owner_capabilities).toEqual(before.owner_capabilities);
  expect(after.owner).toEqual(before.owner);
});
