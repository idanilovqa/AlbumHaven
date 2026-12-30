import { expect } from '@playwright/test';

export class LoginPage {
  constructor(page) {
    this.page = page;
    this.username = page.getByLabel('Username');
    this.password = page.getByLabel('Password', { exact: true });
    this.submit = page.getByRole('button', { name: 'Sign in', exact: true });
    this.startupProgress = page.getByRole('region', { name: 'Loading Album Haven' });
  }

  async open(returnTo = '/') {
    await this.page.goto(`/login?return_to=${encodeURIComponent(returnTo)}`);
    await expect(this.submit).toBeVisible();
  }

  async signIn(username, password) {
    await this.username.fill(username);
    await this.password.fill(password);
    // The sign-in script posts in the background; its answer carries the session cookie (or the
    // rejection), so a caller's next request never races it.
    const [response] = await Promise.all([
      this.page.waitForResponse((answer) => new URL(answer.url()).pathname === '/login'
        && answer.request().method() === 'POST'),
      this.submit.click(),
    ]);
    // An accepted sign-in navigates on to its return path or its next step; a caller's next navigation must not abort it.
    if (response.ok()) {
      await this.page.waitForURL((url) => url.pathname !== '/login' || url.searchParams.has('step'));
    }
  }
}

export class RecoveryPage {
  constructor(page) {
    this.page = page;
  }

  async request(candidate) {
    await this.page.goto('/forgot-password');
    const formToken = await this.page.locator('input[name="csrf_token"]').inputValue();
    const cookies = await this.page.context().cookies();
    const csrfCookie = cookies.find(
      (cookie) => cookie.name === '__Host-album_haven_forgot_csrf',
    );
    expect(csrfCookie).toBeTruthy();
    expect(csrfCookie.value).toBe(formToken);
    await this.page.getByLabel('Username or email').fill(candidate);
    const responsePromise = this.page.waitForResponse(
      (response) => response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/forgot-password',
    );
    await this.page.getByRole('button', { name: 'Send reset link' }).click();
    const response = await responsePromise;
    expect(response.status()).toBe(200);
    await expect(this.page.getByRole('heading', { name: 'Check your email' })).toBeVisible();
  }

  async complete(newPassword) {
    await this.page.getByLabel('New password', { exact: true }).fill(newPassword);
    await this.page.getByLabel('Confirm new password').fill(newPassword);
    await this.page.getByRole('button', { name: 'Change password' }).click();
    await expect(this.page.getByRole('heading', { name: 'Password changed' })).toBeVisible();
  }
}

export class InvitationPage {
  constructor(page) {
    this.page = page;
    this.newPassword = page.getByLabel('New password', { exact: true });
    this.confirmPassword = page.getByLabel('Confirm new password');
    this.submit = page.getByRole('button', { name: 'Set password' });
  }

  async complete(password) {
    await expect(
      this.page.getByRole('heading', { name: 'Accept invitation' }),
    ).toBeVisible();
    await this.newPassword.fill(password);
    await this.confirmPassword.fill(password);
    const responsePromise = this.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/accept-invitation'
    ));
    await this.submit.click();
    const response = await responsePromise;
    expect(response.status()).toBe(200);
    await expect(
      this.page.getByRole('heading', { name: 'Your password has been created.' }),
    ).toBeVisible();
  }
}

export class MembersPage {
  constructor(page) {
    this.page = page;
    this.allowedActions = page.locator('#admin-allowed-actions');
    this.documentBody = page.locator('body');
    this.navigation = page.getByRole('complementary', { name: 'Settings navigation' });
    this.usersLink = this.navigation.getByRole('link', { name: 'Users', exact: true });
    this.myAccountLink = this.navigation.getByRole('link', { name: 'My account', exact: true });
    this.placeholderEntries = this.navigation.getByText(/Email delivery|Security|Audit log/);
    this.capabilityRole = page.getByRole('combobox', { name: 'Capability role', exact: true });
    this.roles = page.getByRole('group', { name: 'Roles', exact: true });
    this.assignedRoles = this.roles.getByRole('checkbox', { checked: true });
    this.savedStatus = page.locator('[data-admin-form-status]');
    this.backToUsers = page.getByRole('link', { name: /Back to users/ });
    this.permissions = page.getByRole('group', { name: 'Capabilities', exact: true });
    this.capabilitySwitches = this.permissions.getByRole('checkbox');
    this.checkedCapabilitySwitches = this.permissions.getByRole('checkbox', { checked: true });
    this.ownerFullAccess = page.getByText(/^Owner\s*·\s*Full access$/);
    this.libraryAccess = page.getByRole('checkbox', { name: 'Current library access', exact: true });
    this.saveChanges = page.getByRole('button', { name: 'Save changes', exact: true });
    this.adminForm = page.locator('[data-admin-account-form]');
    this.confirmIdentity = page.getByRole('dialog', { name: 'Confirm it\u2019s you', exact: true });
    this.openActionMenus = page.locator('[data-member-menu]:not([hidden])');
  }

  async menuItemsAreHitTestable(menu) {
    // parity-check: allow-read-only-measurement-evaluate -- inspect menu hit targets within the existing Settings outlet
    return menu.evaluate((element) => {
      const bounds = element.closest('.settings-outlet').getBoundingClientRect();
      return [...element.querySelectorAll('[role="menuitem"]')].every((item) => {
        const rect = item.getBoundingClientRect();
        const hit = document.elementFromPoint((rect.left + rect.right) / 2, (rect.top + rect.bottom) / 2);
        return rect.left >= bounds.left && rect.right <= bounds.right && rect.top >= bounds.top
          && rect.bottom <= Math.min(bounds.bottom, innerHeight) && item.contains(hit);
      });
    });
  }

  capabilitySwitch(label) {
    return this.permissions.getByRole('checkbox', { name: label, exact: true });
  }

  async openEditUser(username) {
    const escapedUsername = username.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const actions = this.page.getByRole('button', {
      name: new RegExp(`^Actions for ${escapedUsername}$`, 'i'),
    });
    const row = this.page.getByRole('row').filter({ has: actions });
    await actions.click();
    await row.getByRole('menuitem', { name: 'Edit', exact: true }).click();
    await expect(this.page.getByRole('heading', { name: 'Edit user', exact: true })).toBeVisible();
  }

  async saveWithoutLeaving() {
    const address = this.page.url();
    await this.saveChanges.click();
    await expect(this.savedStatus).toHaveText('Changes saved.');
    await expect(this.page).toHaveURL(address);
    await expect(this.saveChanges).toBeEnabled();
  }

  async confirmIdentityWith(password) {
    await this.confirmIdentity.getByLabel('Current password', { exact: true }).fill(password);
    await this.confirmIdentity.getByRole('button', { name: 'Confirm', exact: true }).click();
  }

  async submitAccountChanges() {
    await this.saveWithoutLeaving();
    // Navigation is now a deliberate administrator action, never a save effect.
    await this.backToUsers.click();
    await expect(this.page).toHaveURL(/\/admin\/members$/);
    await expect(this.page.getByRole('heading', { name: 'Users & access' })).toBeVisible();
  }

  async open() {
    await this.page.goto('/admin/members');
    await expect(this.page.getByRole('heading', { name: 'Users & access' })).toBeVisible();
  }

  async openAddUser() {
    await this.page.getByRole('link', { name: /Add user/ }).click();
    await expect(this.page.getByRole('heading', { name: 'Add user' })).toBeVisible();
  }

  async openMyAccount() {
    await this.myAccountLink.click();
    await expect(this.page).toHaveURL(/\/account$/);
    return new AccountPage(this.page);
  }

  async fillCreateUser({ username, email, sendInvitation = false }) {
    await this.page.getByLabel('Username').fill(username);
    await this.page.getByLabel('Email address').fill(email);
    await this.page.locator('input[name="send_invitation"]')
      .setChecked(sendInvitation);
  }

  async submitCreateUser() {
    await this.page.getByRole('button', { name: 'Create user' }).click();
    await expect(this.page).toHaveURL(/\/admin\/members\?created=1$/);
  }

  async createUser(values) {
    await this.fillCreateUser(values);
    await this.submitCreateUser();
  }

  async copyInviteLink(username) {
    const row = this.page.getByRole('row').filter({ hasText: username });
    const actions = row.getByRole('button', { name: `Actions for ${username}` });
    if (await actions.getAttribute('aria-expanded') !== 'true') {
      await actions.click();
    }
    const responsePromise = this.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname.endsWith('/invitation/copy')
    ));
    await row.getByRole('menuitem', { name: 'Copy invite link' }).click();
    const response = await responsePromise;
    expect(response.status()).toBe(200);
    const expectedUrl = String((await response.json()).invitation_url || '');
    expect(expectedUrl).toMatch(/^https:\/\/[^/]+\/accept-invitation\?/);

    const fallback = this.page.getByLabel('Invitation link', { exact: true });
    let copiedUrl = '';
    await expect.poll(async () => {
      if (await fallback.isVisible()) {
        copiedUrl = await fallback.inputValue();
        return copiedUrl;
      }
      // parity-check: allow-read-only-measurement-evaluate -- read the clipboard result of the real menu action
      copiedUrl = await this.page.evaluate(() => navigator.clipboard.readText());
      return copiedUrl;
    }).toBe(expectedUrl);
    return copiedUrl;
  }

  async readAllowedActions() {
    return JSON.parse(await this.allowedActions.textContent());
  }

  async readDocumentText() {
    return this.documentBody.innerText();
  }
}

export class AccountPage {
  constructor(page) {
    this.page = page;
    this.navigation = page.getByRole('complementary', { name: 'Settings navigation' });
    this.myAccountLink = this.navigation.getByRole('link', { name: 'My account', exact: true });
    this.usersLink = this.navigation.getByRole('link', { name: 'Users', exact: true });
    this.heading = page.getByRole('heading', { name: 'Password', exact: true });
    this.signedInIdentity = page.locator('[data-settings-outlet]:has(> .account-main) > [data-gallery-bar-instance="page"] .gallery-bar__summary');
    this.currentPassword = page.getByLabel(/^\s*Current password/);
    this.newPassword = page.getByLabel(/^\s*New password/);
    this.confirmPassword = page.getByLabel(/^\s*Confirm new password/);
    this.activeSessions = page.getByRole('region', { name: 'Active sessions', exact: true });
    this.currentDevice = this.activeSessions.getByRole('article').filter({ hasText: 'This device' });
  }

  async openUsers() {
    await this.usersLink.click();
    await expect(this.page).toHaveURL(/\/admin\/members$/);
    return new MembersPage(this.page);
  }
}
