// The ways into Album Haven and out of it, one group per flow: each outcome a person can meet, through the real pages.
// Around them stand a mail capture, an authenticator app, a device with passkeys and a clock the database moves.
// The password alone, its reset and its throttle also have cases in authLifecycle.spec.js, invitations in
// adminManagement.spec.js. The Android app shows these same pages; its own sign-in runs in its instrumentation tests.
import { AccountPage, InvitationPage, LoginPage, MembersPage, RecoveryPage } from '../poms/authPages.js';
import { AddSecondStepPage, SecondStepPage, TwoStepSection, TwoStepSetUp } from '../poms/twoStepPages.js';
import { invitationPathFrom, LISTENER, OWNER, resetLinkFrom, signIn } from '../actions/authActions.js';
import { PasskeyDevice } from '../support/signInDevices.js';
import {
  databaseAction, databaseState, expect, messages, noticesFor, serverCommand, test, waitForMessage,
} from '../support/baseFixtures.js';

const LEAKED_PASSWORD = 'Everyone Knows This Passphrase 2026!';
const NEW_PASSWORD = 'Second Harbour Replacement Passphrase 2026!';
const SESSION_COOKIE = '__Host-album_haven_session';
const REFUSED = 'Sign-in failed. Check your credentials and try again.';

async function expectSignedIn(page, credentials = LISTENER) {
  await page.goto('/account');
  await expect(new AccountPage(page).signedInIdentity).toHaveText(new RegExp(`^${credentials.username}$`, 'i'));
}

async function expectSignedOut(page) {
  await page.goto('/');
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByRole('form', { name: 'Album Haven sign in' })).toBeVisible();
}

// Each security email goes the way FTC-SIGN-IN-021 follows to the mailbox; here it is on its way.
async function expectEmail(account, kind) {
  await expect.poll(() => noticesFor(account.username)).toContain(kind);
}

async function typePassword(page, credentials = LISTENER, returnTo = '/account') {
  const login = new LoginPage(page);
  await login.open(returnTo);
  await login.signIn(credentials.username, credentials.password);
}

async function openCodePage(page, credentials = LISTENER) {
  await typePassword(page, credentials);
  const step = new SecondStepPage(page);
  await expect(step.appHeading).toBeVisible();
  return step;
}

async function useApp(page, credentials = LISTENER) {
  await signIn(page, credentials, '/account');
  const twoStep = new TwoStepSection(page);
  return { twoStep, ...await twoStep.addFirstApp() };
}

async function usePasskeyOnly(page, credentials = LISTENER) {
  const device = await PasskeyDevice.on(page);
  await signIn(page, credentials, '/account');
  const twoStep = new TwoStepSection(page);
  return { device, twoStep, recoveryCodes: await twoStep.addFirstPasskey() };
}

async function signOut(page) {
  await page.goto('/account');
  await page.getByRole('button', { name: 'Sign Out', exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);
}

async function openMember(page, username) {
  const members = new MembersPage(page);
  await members.open();
  await members.openEditUser(username);
  return members;
}

test.describe('Opening a page', () => {
  test('FTC-SIGN-IN-011 without a sign-in only the sign-in pages and public files answer', async ({ page }) => {
    await expectSignedOut(page);
    for (const [path, heading] of [
      ['/forgot-password', 'Reset your password'],
      ['/accept-invitation', 'Invitation link is invalid or expired.'],
    ]) {
      await page.goto(path);
      await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible();
    }
    const answers = {};
    for (const path of ['/static/images/album-haven-cloud-vinyl.png', '/account', '/status', '/track?path=x', '/cover?path=x']) {
      answers[path] = (await page.request.get(path, { maxRedirects: 0 })).status();
    }
    expect(answers).toEqual({
      '/static/images/album-haven-cloud-vinyl.png': 200, '/account': 401, '/status': 401, '/track?path=x': 401, '/cover?path=x': 401,
    });
  });

  test('FTC-SIGN-IN-012 a listener opens the library, and a page for administrators says it is not permitted', async ({ page }) => {
    await signIn(page, LISTENER);
    await expect(page).toHaveURL((url) => url.pathname === '/');
    const denied = await page.goto('/admin/members');
    expect(denied.status()).toBe(403);
    await expect(page.getByText('Action not permitted.')).toBeVisible();
  });
});

test.describe('Signing in with a password', () => {
  test('FTC-SIGN-IN-021 a new browser is reported by email once, and a known one is not', async ({ page }) => {
    await signIn(page, LISTENER, '/account');
    // The server sends what waits every 30 seconds.
    await waitForMessage(LISTENER.email, ({ subject }) => subject === 'New sign-in to Album Haven', 60000);
    await signOut(page);
    await signIn(page, LISTENER, '/account');
    expect(await noticesFor(LISTENER.username)).toEqual(['new_device']);
  });

  test('FTC-SIGN-IN-022 a stranger’s wrong guesses close the account for strangers, not for a browser it knows', async ({ page, freshBrowserSession }) => {
    await signIn(page, LISTENER, '/account');
    await signOut(page);
    const stranger = await freshBrowserSession.create();
    for (let guess = 0; guess < 5; guess += 1) {
      await typePassword(stranger.page, { ...LISTENER, password: 'Not the right passphrase 2026!' });
    }
    await typePassword(stranger.page);
    await expect(stranger.page.getByRole('alert')).toHaveText(REFUSED);

    await signIn(page, LISTENER, '/account');
    await expectSignedIn(page);
  });
});

test.describe('The second step', () => {
  test('FTC-SIGN-IN-031 a code from the app finishes the sign-in, and works once', async ({ page, freshBrowserSession }) => {
    const { app } = await useApp(page);
    await databaseAction('allow-used-app-codes');
    const second = await freshBrowserSession.create();
    let step = await openCodePage(second.page);
    // The password alone opens nothing.
    expect((await second.page.request.get('/account')).status()).toBe(401);
    await step.submit(app.wrongCode());
    await expect(step.refusal).toBeVisible();
    const code = app.code();
    await step.submit(code);
    await expect(second.page).toHaveURL(/\/account$/);
    await expectSignedIn(second.page);

    const third = await freshBrowserSession.create();
    step = await openCodePage(third.page);
    await step.submit(code);
    await expect(step.refusal).toBeVisible();
    await expectSignedOut(third.page);
  });

  test('FTC-SIGN-IN-032 five wrong codes end the sign-in, and the password comes first again', async ({ page, freshBrowserSession }) => {
    const { app } = await useApp(page);
    await databaseAction('allow-used-app-codes');
    const other = await freshBrowserSession.create();
    const step = await openCodePage(other.page);
    for (let attempt = 1; attempt < 5; attempt += 1) {
      await step.submit(app.wrongCode());
      await expect(step.refusal).toBeVisible();
    }
    await step.submit(app.wrongCode());
    await expect(new LoginPage(other.page).password).toBeVisible();
    await expect(step.code.first()).toHaveAccessibleName('Username');
    await expectSignedOut(other.page);
  });

  test('FTC-SIGN-IN-033 the code page closes after five minutes', async ({ page, freshBrowserSession }) => {
    const { app } = await useApp(page);
    await databaseAction('allow-used-app-codes');
    const other = await freshBrowserSession.create();
    const step = await openCodePage(other.page);
    await databaseAction('expire-code-pages');
    await step.submit(app.code());
    await expect(new LoginPage(other.page).password).toBeVisible();
    await expectSignedOut(other.page);
  });

  test('FTC-SIGN-IN-034 a recovery code signs in once, and an email says it was used', async ({ page, freshBrowserSession }) => {
    const { recoveryCodes } = await useApp(page);
    const other = await freshBrowserSession.create();
    await (await openCodePage(other.page)).submitRecoveryCode(recoveryCodes[0]);
    await expectSignedIn(other.page);
    await expect(new TwoStepSection(other.page).recoveryCodes).toContainText('9 of 10 left');
    await expectEmail(LISTENER, 'recovery_code_used');

    const again = await freshBrowserSession.create();
    const step = await openCodePage(again.page);
    await step.submitRecoveryCode(recoveryCodes[0]);
    await expect(step.refusal).toBeVisible();
    await expectSignedOut(again.page);
  });

  test('FTC-SIGN-IN-035 a remembered browser needs no code for 30 days, and other browsers still do', async ({ page, freshBrowserSession }) => {
    const { app } = await useApp(page);
    await signOut(page);
    await databaseAction('allow-used-app-codes');
    const step = await openCodePage(page);
    await step.remember.check();
    await step.submit(app.code());
    await expectSignedIn(page);
    await signOut(page);

    await typePassword(page);
    await expect(page).toHaveURL(/\/account$/);
    await openCodePage((await freshBrowserSession.create()).page);

    await signOut(page);
    await databaseAction('expire-remembered-browsers');
    await openCodePage(page);
  });

  test('FTC-SIGN-IN-036 a passkey finishes the second step, and a refused finger does not', async ({ page }) => {
    const device = await PasskeyDevice.on(page);
    const { twoStep } = await useApp(page);
    await twoStep.reloads(() => page.getByRole('button', { name: 'Add passkey', exact: true }).click());
    await signOut(page);
    const step = await openCodePage(page);
    await device.recognizes(false);
    await step.usePasskey.click();
    await expect(page.getByRole('alert')).toContainText('No passkey was used. Try again.');
    await device.recognizes(true);
    await step.usePasskey.click();
    await expect(page).toHaveURL(/\/account$/);
    await expectSignedIn(page);
  });

  test('FTC-SIGN-IN-037 someone with only a passkey is asked for it, and elsewhere for a recovery code', async ({ page, freshBrowserSession }) => {
    const { recoveryCodes } = await usePasskeyOnly(page);
    await signOut(page);
    const step = new SecondStepPage(page);
    await typePassword(page);
    await expect(step.passkeyHeading).toBeVisible();
    await expect(step.code).toHaveCount(0);
    await step.usePasskey.click();
    await expect(page).toHaveURL(/\/account$/);

    const other = await freshBrowserSession.create();
    await typePassword(other.page);
    await new SecondStepPage(other.page).submitRecoveryCode(recoveryCodes[3]);
    await expectSignedIn(other.page);
  });
});

test.describe('Signing in with a passkey alone', () => {
  const passkeyButton = (page) => page.getByRole('button', { name: 'Sign in with a passkey', exact: true });

  test('FTC-SIGN-IN-041 one press signs in without a name, password or code, also from an old page', async ({ page, freshBrowserSession }) => {
    const { device } = await usePasskeyOnly(page);
    await signOut(page);
    // Wrong passwords from elsewhere make no difference to a passkey.
    const stranger = await freshBrowserSession.create();
    for (let guess = 0; guess < 6; guess += 1) {
      await typePassword(stranger.page, { ...LISTENER, password: 'Not the right passphrase 2026!' });
    }
    await new LoginPage(page).open('/account');
    await databaseAction('expire-login-tokens');
    await passkeyButton(page).click();
    await expect(page).toHaveURL(/\/account$/);
    await expectSignedIn(page);

    // The same passkey on another device, which this account has not used yet.
    const other = await freshBrowserSession.create();
    await device.copyPasskeysTo(await PasskeyDevice.on(other.page));
    await new LoginPage(other.page).open('/account');
    await passkeyButton(other.page).click();
    await expect(other.page).toHaveURL(/\/account$/);
    expect(await noticesFor(LISTENER.username)).toEqual(['new_device', 'two_step_on', 'new_device']);
  });

  test('FTC-SIGN-IN-042 a removed passkey and a refused finger do not sign in', async ({ page, freshBrowserSession }) => {
    const { device, twoStep } = await usePasskeyOnly(page);
    const other = await freshBrowserSession.create();
    const otherDevice = await PasskeyDevice.on(other.page);
    await device.copyPasskeysTo(otherDevice);
    const login = new LoginPage(other.page);

    await login.open();
    await otherDevice.recognizes(false);
    await passkeyButton(other.page).click();
    await expect(other.page.getByRole('alert')).toContainText('No passkey was used. Try again.');
    await otherDevice.recognizes(true);

    await twoStep.reloads(() => twoStep.agreeTo(/^Remove /));
    await login.open();
    await passkeyButton(other.page).click();
    await expect(other.page.getByRole('alert')).toContainText('That passkey was not accepted.');
    await expectSignedOut(other.page);
  });

  test('FTC-SIGN-IN-043 the passkey of a disabled account is refused in the same words', async ({ page }) => {
    await usePasskeyOnly(page, OWNER);
    await signOut(page);
    await databaseAction('disable-owner');
    await new LoginPage(page).open();
    await passkeyButton(page).click();
    await expect(page.getByRole('alert')).toContainText('That passkey was not accepted.');
    await expectSignedOut(page);
  });
});

test.describe('Administrators without a second step', () => {
  test('FTC-SIGN-IN-051 before the date an administrator is reminded with the date and goes on with Later', async ({ page }) => {
    await typePassword(page, OWNER, '/');
    const add = new AddSecondStepPage(page);
    await expect(add.reminder).toBeVisible();
    await expect(page.getByText(/Administrator accounts need two-step sign-in from [A-Z][a-z]+ \d+, \d{4}\./)).toBeVisible();
    await add.later.click();
    await expect(page).toHaveURL((url) => url.pathname === '/');
    await expectSignedIn(page, OWNER);
  });

  test('FTC-SIGN-IN-052 after the date nothing else opens until the second step is there', async ({ page }) => {
    await signIn(page, OWNER);
    await databaseAction('pass-the-second-step-date');
    const add = new AddSecondStepPage(page);
    // A session from before the date is held to the rule as well.
    for (const path of ['/', '/account', '/admin/members']) {
      await page.goto(path);
      await expect(add.requirement).toBeVisible();
    }
    await expect(add.later).toHaveCount(0);
    expect((await page.request.get('/status')).status()).toBe(403);

    await new TwoStepSetUp(page).addFirstApp();
    await page.goto('/admin/members');
    await expect(page.getByRole('heading', { name: 'Users & access' })).toBeVisible();
  });

  test('FTC-SIGN-IN-053 after the date an administrator can log out instead, and a listener is not asked', async ({ page }) => {
    await databaseAction('pass-the-second-step-date');
    await typePassword(page, OWNER, '/');
    await new AddSecondStepPage(page).logOut.click();
    await expect(page).toHaveURL(/\/login$/);
    await typePassword(page, LISTENER);
    await expect(page).toHaveURL(/\/account$/);
  });
});

test.describe('Adding an app or a passkey', () => {
  test('FTC-SIGN-IN-061 the first app gives recovery codes, signs other devices out and is reported', async ({ page, freshBrowserSession }) => {
    const other = await freshBrowserSession.create();
    await signIn(other.page, LISTENER, '/account');
    await signIn(page, LISTENER, '/account');
    const twoStep = new TwoStepSection(page);
    const app = await twoStep.openApp();
    await twoStep.typeCode(app.wrongCode());
    await expect(twoStep.dialogError).not.toBeEmpty();
    expect(await noticesFor(LISTENER.username)).not.toContain('two_step_on');
    await twoStep.typeCode(app.code());
    await twoStep.saveRecoveryCodes();
    await expect(twoStep.appRow).toContainText('On');
    await expect(twoStep.recoveryCodes).toContainText('10 of 10 left');
    await expectSignedOut(other.page);
    await expectSignedIn(page);
    await expectEmail(LISTENER, 'two_step_on');
  });

  test('FTC-SIGN-IN-062 a new app replaces the old one only once its code is accepted', async ({ page, freshBrowserSession }) => {
    const { app: oldApp, twoStep } = await useApp(page);
    const newApp = await twoStep.openApp();
    await databaseAction('expire-app-set-up');
    await twoStep.typeCode(newApp.code());
    await expect(twoStep.dialogError).not.toBeEmpty();
    await databaseAction('allow-used-app-codes');
    const other = await freshBrowserSession.create();
    await (await openCodePage(other.page)).submit(oldApp.code());
    await expectSignedIn(other.page);

    await twoStep.open();
    const latestApp = await twoStep.openApp();
    await twoStep.reloads(() => twoStep.typeCode(latestApp.code()));
    // The recovery codes stay, so none are shown again.
    await expect(twoStep.recoveryCodes).toContainText('10 of 10 left');
    await databaseAction('allow-used-app-codes');
    const last = await freshBrowserSession.create();
    const step = await openCodePage(last.page);
    await step.submit(oldApp.code());
    await expect(step.refusal).toBeVisible();
    await step.submit(latestApp.code());
    await expectSignedIn(last.page);
  });

  test('FTC-SIGN-IN-063 passkeys are added, named and refused twice on one device', async ({ page }) => {
    const { device, twoStep } = await usePasskeyOnly(page);
    await expect(twoStep.passkeyRows).toHaveCount(1);
    await twoStep.section.getByRole('button', { name: 'Add passkey', exact: true }).click();
    await expect(twoStep.error).toContainText('This device already has a passkey for your account.');
    await twoStep.section.getByRole('button', { name: /^Rename / }).click();
    const rename = page.getByRole('dialog', { name: 'Rename passkey', exact: true });
    await rename.getByLabel('Name', { exact: true }).fill('Kitchen laptop');
    await twoStep.reloads(() => rename.getByRole('button', { name: 'Rename', exact: true }).click());
    await expect(twoStep.passkeyRows).toContainText('Kitchen laptop');
    expect(await device.passkeys()).toHaveLength(1);
  });

  test('FTC-SIGN-IN-064 a passkey the device refuses changes nothing', async ({ page }) => {
    const device = await PasskeyDevice.on(page);
    await device.recognizes(false);
    await signIn(page, LISTENER, '/account');
    const twoStep = new TwoStepSection(page);
    await twoStep.section.getByRole('button', { name: 'Add passkey', exact: true }).click();
    await expect(twoStep.error).toContainText('No passkey was used. Try again.');
    await twoStep.open();
    await expect(twoStep.passkeyRows).toHaveCount(0);
    expect(await noticesFor(LISTENER.username)).toEqual(['new_device']);
  });
});

test.describe('Removing an app or a passkey', () => {
  test('FTC-SIGN-IN-071 with another one left the recovery codes stay; the last one turns it off', async ({ page, freshBrowserSession }) => {
    await PasskeyDevice.on(page);
    const { app, twoStep } = await useApp(page);
    await twoStep.reloads(() => page.getByRole('button', { name: 'Add passkey', exact: true }).click());
    await databaseAction('allow-used-app-codes');
    const other = await freshBrowserSession.create();
    const step = await openCodePage(other.page);
    await step.remember.check();
    await step.submit(app.code());
    await expectSignedIn(other.page);

    await twoStep.reloads(() => twoStep.agreeTo(/^Remove /));
    await expect(twoStep.recoveryCodes).toContainText('10 of 10 left');
    await expectSignedOut(other.page);
    // The browser it remembered is forgotten too.
    await openCodePage(other.page);

    await twoStep.reloads(() => twoStep.agreeTo('Turn off the authenticator app'));
    await expect(twoStep.recoveryCodes).toHaveCount(0);
    await expectEmail(LISTENER, 'two_step_off');
    await typePassword(other.page);
    await expect(other.page).toHaveURL(/\/account$/);
  });

  test('FTC-SIGN-IN-072 an administrator past the date keeps the last second step', async ({ page }) => {
    const { twoStep } = await useApp(page, OWNER);
    await databaseAction('pass-the-second-step-date');
    await twoStep.agreeTo('Turn off the authenticator app');
    await expect(twoStep.error).toContainText('Add another second step before you remove this one.');
    await twoStep.open();
    await expect(twoStep.appRow).toContainText('On');
  });

  test('FTC-SIGN-IN-073 new recovery codes end the old ones and sign nobody out', async ({ page, freshBrowserSession }) => {
    const { app, recoveryCodes: oldCodes, twoStep } = await useApp(page);
    await databaseAction('allow-used-app-codes');
    const other = await freshBrowserSession.create();
    await (await openCodePage(other.page)).submit(app.code());
    await twoStep.agreeTo('Get new codes');
    const newCodes = await twoStep.saveRecoveryCodes();
    await expectSignedIn(other.page);

    const last = await freshBrowserSession.create();
    const step = await openCodePage(last.page);
    await step.submitRecoveryCode(oldCodes[0]);
    await expect(step.refusal).toBeVisible();
    await step.submit(newCodes[0]);
    await expectSignedIn(last.page);
  });
});

test.describe('Confirm it’s you', () => {
  test('FTC-SIGN-IN-081 ten minutes after signing in, a security change asks for the password and a code', async ({ page }) => {
    const { app, twoStep } = await useApp(page);
    await databaseAction('age-authentication');
    await databaseAction('allow-used-app-codes');
    await twoStep.agreeTo('Get new codes');
    await expect(twoStep.confirmation).toBeVisible();
    await twoStep.confirmWith('Not the right passphrase 2026!', app.code());
    await expect(twoStep.dialogError).not.toBeEmpty();
    await twoStep.confirmWith(LISTENER.password, app.wrongCode());
    await expect(twoStep.dialogError).not.toBeEmpty();
    await expect(twoStep.codesDialog).toBeHidden();
    await databaseAction('allow-used-app-codes');
    await twoStep.confirmWith(LISTENER.password, app.code());
    await twoStep.saveRecoveryCodes();

    // Not asked again for the next ten minutes.
    await twoStep.agreeTo('Get new codes');
    await twoStep.saveRecoveryCodes();
  });

  test('FTC-SIGN-IN-082 a passkey confirms it in place of the password', async ({ page }) => {
    const { twoStep } = await usePasskeyOnly(page);
    await databaseAction('age-authentication');
    await twoStep.agreeTo('Get new codes');
    await twoStep.confirmation.getByRole('button', { name: 'Use a passkey', exact: true }).click();
    await twoStep.saveRecoveryCodes();
  });
});

test.describe('Changing your password', () => {
  test('FTC-SIGN-IN-091 a wrong, short or leaked password changes nothing; a good one signs the others out', async ({ page, request, freshBrowserSession }) => {
    const other = await freshBrowserSession.create();
    await signIn(other.page, LISTENER, '/account');
    await signIn(page, LISTENER, '/account');
    const account = new TwoStepSection(page);
    await account.typeNewPassword('Not the right passphrase 2026!', NEW_PASSWORD);
    await expect(page.getByText('The current password was not accepted.')).toBeVisible();
    await account.typeNewPassword(LISTENER.password, LEAKED_PASSWORD);
    await expect(page.getByText('Choose a long, unique password that is not breached or based on your account details.')).toBeVisible();
    await expect(new AccountPage(page).newPassword).toHaveAttribute('minlength', '15');
    await expectSignedIn(other.page);

    await new RecoveryPage((await freshBrowserSession.create()).page).request(LISTENER.username);
    const openLink = resetLinkFrom(await waitForMessage(LISTENER.email, ({ subject }) => /^Reset/.test(subject)));
    await page.goto('/account');
    await account.typeNewPassword(LISTENER.password, NEW_PASSWORD);
    await expect(page.getByText('Your password was changed. Other sessions have been signed out.')).toBeVisible();
    await expectSignedIn(page);
    await expectSignedOut(other.page);
    const link = await request.get(openLink, { maxRedirects: 0 });
    expect(link.headers().location).toBe('/reset-password?invalid=1');
    await expectEmail(LISTENER, 'password_changed');
    await signIn(other.page, { ...LISTENER, password: NEW_PASSWORD }, '/account');
  });

  test('FTC-SIGN-IN-092 with a second step a new password may have eight characters', async ({ page }) => {
    const { twoStep } = await useApp(page);
    await expect(new AccountPage(page).newPassword).toHaveAttribute('minlength', '8');
    await twoStep.typeNewPassword(LISTENER.password, 'kV7#mQ2x');
    await expect(page.getByText('Your password was changed. Other sessions have been signed out.')).toBeVisible();
  });
});

test.describe('Forgotten password', () => {
  test('FTC-SIGN-IN-101 a reset refuses a leaked password, reports the change and keeps the second step', async ({ page, freshBrowserSession }) => {
    const { app } = await useApp(page);
    const other = await freshBrowserSession.create();
    await new RecoveryPage(other.page).request(LISTENER.email);
    const message = await waitForMessage(LISTENER.email, ({ subject }) => /^Reset/.test(subject));
    await other.page.goto(resetLinkFrom(message));
    await other.page.getByLabel('New password', { exact: true }).fill(LEAKED_PASSWORD);
    await other.page.getByLabel('Confirm new password').fill(LEAKED_PASSWORD);
    await other.page.getByRole('button', { name: 'Change password' }).click();
    await expect(other.page.getByText('Choose a different password that meets the requirements.')).toBeVisible();
    await new RecoveryPage(other.page).complete(NEW_PASSWORD);
    await expectSignedOut(page);
    await expectEmail(LISTENER, 'password_changed');
    await databaseAction('allow-used-app-codes');
    await (await openCodePage(other.page, { ...LISTENER, password: NEW_PASSWORD })).submit(app.code());
    await expectSignedIn(other.page);
  });

  test('FTC-SIGN-IN-102 an old link, a disabled account and a sixth request in an hour lead nowhere', async ({ page }) => {
    const recovery = new RecoveryPage(page);
    await recovery.request(LISTENER.username);
    const message = await waitForMessage(LISTENER.email, ({ subject }) => /^Reset/.test(subject));
    await databaseAction('expire-reset-links');
    await page.goto(resetLinkFrom(message));
    await expect(page).toHaveURL(/\/reset-password\?invalid=1$/);

    const queued = async () => (await databaseState()).outbox.filter((row) => row.message_category === 'password_reset').length;
    for (let request = 2; request <= 5; request += 1) await recovery.request(LISTENER.username);
    await expect.poll(queued).toBe(5);
    await recovery.request(LISTENER.username);
    await databaseAction('disable-owner');
    await recovery.request(OWNER.username);
    expect(await queued()).toBe(5);
    expect((await messages()).filter(({ to }) => to === 'rendref@example.test')).toEqual([]);
  });
});

test.describe('Invitation to a new account', () => {
  const GUEST = Object.freeze({
    username: 'flow.guest', email: 'flow.guest@example.test', password: 'Violet Meadow Guest Passphrase 2026!',
  });

  test('FTC-SIGN-IN-111 the invited person chooses a password that is not leaked and signs in', async ({ page, freshBrowserSession }) => {
    await signIn(page, OWNER);
    const members = new MembersPage(page);
    await members.open();
    await members.openAddUser();
    await databaseAction('age-authentication');
    await members.fillCreateUser({ ...GUEST, sendInvitation: true });
    await page.getByRole('button', { name: 'Create user' }).click();
    await members.confirmIdentityWith(OWNER.password);
    await expect(page).toHaveURL(/\/admin\/members\?created=1$/);

    const guest = await freshBrowserSession.create();
    await guest.page.goto(invitationPathFrom(await waitForMessage(GUEST.email)));
    const invitation = new InvitationPage(guest.page);
    await invitation.newPassword.fill(LEAKED_PASSWORD);
    await invitation.confirmPassword.fill(LEAKED_PASSWORD);
    await invitation.submit.click();
    await expect(guest.page.getByText('Choose a different password and try again.')).toBeVisible();
    await invitation.complete(GUEST.password);
    await signIn(guest.page, GUEST, '/account');
    await expectSignedIn(guest.page, GUEST);
  });

  test('FTC-SIGN-IN-112 the link of an old invitation or of a disabled account opens nothing', async ({ page, freshBrowserSession }) => {
    await signIn(page, OWNER);
    const members = new MembersPage(page);
    for (const [username, ended] of [
      ['late.guest', () => databaseAction('expire-invitations')],
      ['unwanted.guest', async () => {
        await openMember(page, 'unwanted.guest');
        page.once('dialog', (question) => question.accept());
        await page.getByRole('button', { name: 'Disable account', exact: true }).click();
        await expect(page.getByRole('button', { name: 'Enable account', exact: true })).toBeVisible();
      }],
    ]) {
      await members.open();
      await members.openAddUser();
      await members.createUser({ username, email: `${username}@example.test`, sendInvitation: true });
      const link = invitationPathFrom(await waitForMessage(`${username}@example.test`));
      await ended();
      const guest = await freshBrowserSession.create();
      await guest.page.goto(link);
      await expect(guest.page.getByText('Invitation link is invalid or expired.')).toBeVisible();
    }
  });
});

test.describe('How a sign-in ends', () => {
  test('FTC-SIGN-IN-121 signing a device out from the account page ends it and forgets that browser', async ({ page, freshBrowserSession }) => {
    const { app } = await useApp(page);
    await databaseAction('allow-used-app-codes');
    const other = await freshBrowserSession.create();
    const step = await openCodePage(other.page);
    await step.remember.check();
    await step.submit(app.code());
    await expectSignedIn(other.page);

    await page.goto('/account');
    await new AccountPage(page).activeSessions.getByRole('button', { name: /^Sign out / }).click();
    await expect(new AccountPage(page).activeSessions.getByRole('article')).toHaveCount(1);
    expect((await other.page.request.get('/track?path=x')).status()).toBe(401);
    await expectSignedOut(other.page);
    await openCodePage(other.page);
    await expectSignedIn(page);
  });

  test('FTC-SIGN-IN-122 an eleventh device ends the oldest one, and age ends the rest', async ({ page, context }) => {
    const cookies = [];
    for (let device = 0; device < 11; device += 1) {
      await context.clearCookies();
      await signIn(page, LISTENER, '/account');
      cookies.push((await context.cookies()).find(({ name }) => name === SESSION_COOKIE));
    }
    const answerFor = async (cookie) => {
      await context.clearCookies();
      await context.addCookies([cookie]);
      return (await page.request.get('/account')).status();
    };
    expect([await answerFor(cookies[0]), await answerFor(cookies[1]), await answerFor(cookies[10])]).toEqual([401, 200, 200]);
    await databaseAction('end-sessions-by-age');
    expect(await answerFor(cookies[10])).toBe(401);
  });

  test('FTC-SIGN-IN-123 an administrator signs a person out and disables the account', async ({ page, freshBrowserSession }) => {
    const listener = await freshBrowserSession.create();
    await signIn(listener.page, LISTENER, '/account');
    await signIn(page, OWNER);
    await openMember(page, LISTENER.username);
    const press = async (name, path) => {
      page.once('dialog', (question) => question.accept());
      const [answer] = await Promise.all([
        page.waitForResponse((response) => response.request().method() !== 'GET' && path.test(new URL(response.url()).pathname)),
        page.getByRole('button', { name, exact: true }).click(),
      ]);
      expect(answer.ok()).toBe(true);
    };
    await press('Revoke sessions', /\/sessions\/revoke$/);
    await expect(page.getByText('This user is signed out everywhere.')).toBeVisible();
    await expectSignedOut(listener.page);
    await signIn(listener.page, LISTENER, '/account');

    await openMember(page, LISTENER.username);
    await press('Disable account', /^\/admin\/accounts\/\d+/);
    await expectSignedOut(listener.page);
    await typePassword(listener.page);
    await expect(listener.page.getByRole('alert')).toHaveText(REFUSED);
  });
});

test.describe('Lost phone', () => {
  test('FTC-SIGN-IN-131 a recovery code opens the account, and a new phone takes the old one’s place', async ({ page, freshBrowserSession }) => {
    const { recoveryCodes } = await useApp(page);
    await signOut(page);
    await (await openCodePage(page)).submitRecoveryCode(recoveryCodes[0]);
    await expectSignedIn(page);
    const twoStep = new TwoStepSection(page);
    const newPhone = await twoStep.openApp();
    await twoStep.reloads(() => twoStep.typeCode(newPhone.code()));
    await databaseAction('allow-used-app-codes');
    const other = await freshBrowserSession.create();
    await (await openCodePage(other.page)).submit(newPhone.code());
    await expectSignedIn(other.page);
  });

  test('FTC-SIGN-IN-132 an administrator resets it: signed out everywhere, and the password alone signs in', async ({ page, freshBrowserSession }) => {
    const listener = await freshBrowserSession.create();
    await useApp(listener.page);
    await signIn(page, OWNER);
    await openMember(page, LISTENER.username);
    page.once('dialog', (question) => question.accept());
    const reset = page.getByRole('button', { name: 'Reset two-step sign-in', exact: true });
    await reset.click();
    await expectEmail(LISTENER, 'two_step_reset');
    await expect(page.getByText('Two-step sign-in was reset. This user is signed out everywhere.')).toBeVisible();
    await expect(reset).toHaveCount(0);
    await expectSignedOut(listener.page);
    await signIn(listener.page, LISTENER, '/account');
    await expect(new TwoStepSection(listener.page).recoveryCodes).toHaveCount(0);
  });
});

test.describe('When the owner cannot get in', () => {
  test('FTC-SIGN-IN-141 the reset command at the server takes the second step off', async ({ page }) => {
    await useApp(page, OWNER);
    await serverCommand('reset-two-step');
    await expectSignedOut(page);
    await signIn(page, OWNER, '/account');
    await expectSignedIn(page, OWNER);
  });

  test('FTC-SIGN-IN-142 the emergency password replaces the old one and signs the owner out everywhere', async ({ page }) => {
    await signIn(page, OWNER);
    await serverCommand('emergency-password');
    await expectSignedOut(page);
    await typePassword(page, OWNER);
    await expect(page.getByRole('alert')).toHaveText(REFUSED);
    await signIn(page, { ...OWNER, password: 'Emergency Lighthouse Passphrase 2026!' }, '/account');
    await expectSignedIn(page, OWNER);
  });
});
