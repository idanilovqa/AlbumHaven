import { expect } from '@playwright/test';
import { AuthenticatorApp } from '../support/signInDevices.js';

/** The page after a correct password, while a code or a passkey is still missing. */
export class SecondStepPage {
  constructor(page) {
    this.page = page;
    this.appHeading = page.getByRole('heading', { name: 'Enter your code', exact: true });
    this.recoveryHeading = page.getByRole('heading', { name: 'Enter a recovery code', exact: true });
    this.passkeyHeading = page.getByRole('heading', { name: 'Use your passkey', exact: true });
    this.code = page.getByRole('textbox');
    this.remember = page.getByRole('checkbox', { name: /Don.t ask for a code on this device for 30 days/ });
    this.usePasskey = page.getByRole('button', { name: 'Use a passkey', exact: true });
    this.useRecoveryCode = page.getByRole('link', { name: 'Use a recovery code', exact: true });
    this.refusal = page.getByText('That code was not accepted.');
  }

  async submit(code) {
    await this.code.fill(code);
    await Promise.all([
      this.page.waitForResponse((response) => new URL(response.url()).pathname === '/login/code'),
      this.page.getByRole('button', { name: 'Continue', exact: true }).click(),
    ]);
  }

  async submitRecoveryCode(code) {
    await this.useRecoveryCode.click();
    await expect(this.recoveryHeading).toBeVisible();
    await this.submit(code);
  }
}

/** What an administrator without a second step sees after the password. */
export class AddSecondStepPage {
  constructor(page) {
    this.page = page;
    this.reminder = page.getByRole('heading', { name: 'Add a second step', exact: true });
    this.requirement = page.getByRole('heading', { name: 'Add a second step to continue', exact: true });
    this.later = page.getByRole('link', { name: 'Later', exact: true });
    this.logOut = page.getByRole('button', { name: 'Log out', exact: true });
  }
}

/** The dialogs that set up an authenticator app or a passkey, on the account page and on the page above. */
export class TwoStepSetUp {
  constructor(page) {
    this.page = page;
    this.dialog = page.getByRole('dialog', { name: 'Set up your authenticator app', exact: true });
    this.dialogError = page.locator('#app-form-error');
    this.codesDialog = page.getByRole('dialog', { name: 'Save your recovery codes', exact: true });
  }

  async openApp() {
    await this.page.getByRole('button', { name: /^(Set up an|Replace the) authenticator app$/ }).click();
    await expect(this.dialog).toBeVisible();
    await expect(this.dialog.getByRole('img', { name: 'Picture to scan with your authenticator app' })).toBeVisible();
    return new AuthenticatorApp(await this.dialog.locator('p code').textContent());
  }

  async typeCode(code) {
    await this.dialog.getByLabel('Code from the app', { exact: true }).fill(code);
    await this.dialog.getByRole('button', { name: 'Turn on', exact: true }).click();
  }

  async saveRecoveryCodes() {
    await expect(this.codesDialog).toBeVisible();
    const codes = await this.codesDialog.locator('.two-step-codes code').allTextContents();
    expect(new Set(codes).size).toBe(10);
    await this.reloads(() => this.codesDialog.getByRole('button', { name: 'I saved them', exact: true }).click());
    return codes;
  }

  /** The page loads again and shows what the server now holds. */
  async reloads(action) {
    await Promise.all([this.page.waitForEvent('load'), action()]);
  }

  async addFirstApp() {
    const app = await this.openApp();
    await this.typeCode(app.code());
    return { app, recoveryCodes: await this.saveRecoveryCodes() };
  }

  async addFirstPasskey() {
    await this.page.getByRole('button', { name: 'Add passkey', exact: true }).click();
    return this.saveRecoveryCodes();
  }
}

/** "Two-step sign-in" on the account page. */
export class TwoStepSection extends TwoStepSetUp {
  constructor(page) {
    super(page);
    this.section = page.getByRole('region', { name: 'Two-step sign-in', exact: true });
    this.appRow = this.section.getByRole('article').filter({ hasText: 'Authenticator app' });
    this.recoveryCodes = this.section.getByRole('article').filter({ hasText: 'Recovery codes' });
    this.passkeyRows = this.section.locator('.two-step-passkey');
    this.error = this.section.getByRole('alert');
    this.changePassword = page.getByRole('button', { name: 'Change password', exact: true });
    this.confirmation = page.getByRole('dialog', { name: 'Confirm it\u2019s you', exact: true });
  }

  async open() {
    await this.page.goto('/account');
    await expect(this.section).toBeVisible();
  }

  /** Presses a button whose question the person answers with OK. */
  async agreeTo(name) {
    this.page.once('dialog', (question) => question.accept());
    await this.section.getByRole('button', { name }).click();
  }

  async confirmWith(password, code) {
    await this.confirmation.getByLabel('Current password', { exact: true }).fill(password);
    if (code) await this.confirmation.getByLabel(/^(Code from your authenticator app|Recovery code)$/).fill(code);
    await this.confirmation.getByRole('button', { name: 'Confirm', exact: true }).click();
  }

  async typeNewPassword(current, next) {
    await this.page.getByLabel(/^\s*Current password/).fill(current);
    await this.page.getByLabel(/^\s*New password/).fill(next);
    await this.page.getByLabel(/^\s*Confirm new password/).fill(next);
    await this.changePassword.click();
  }
}
