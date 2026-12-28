import { expect } from '@playwright/test';

const controlURL = String(process.env.PHASE7_AUTH_CONTROL_URL || '').replace(/\/$/, '');

export async function control(path) {
  const response = await fetch(`${controlURL}${path}`, { method: 'POST' });
  if (!response.ok) {
    throw new Error(`Phase 7 E2E control ${path} failed: ${await response.text()}`);
  }
}

export async function messages() {
  const response = await fetch(`${controlURL}/messages`);
  if (!response.ok) throw new Error('Could not read Phase 7 SMTP capture.');
  return (await response.json()).messages;
}

export async function databaseState() {
  const response = await fetch(`${controlURL}/state`);
  if (!response.ok) throw new Error('Could not read Phase 7 database state.');
  return response.json();
}

export async function waitForMessage(recipient, matcher = () => true, timeout = 10000) {
  let matched;
  await expect.poll(async () => {
    matched = (await messages()).find(
      (message) => message.to === recipient && matcher(message),
    );
    return Boolean(matched);
  }, { timeout }).toBe(true);
  return matched;
}

export async function holdMail() {
  await control('/smtp/hold');
}

export async function releaseMail() {
  await control('/smtp/release');
}

export async function databaseAction(action) {
  await control(`/database/${action}`);
}

export async function serverCommand(name) {
  await control(`/server-command/${name}`);
}

// The kinds of security email queued for one account, oldest first. A sign-in or a change queues its email at once.
export async function noticesFor(username) {
  const { accounts, outbox } = await databaseState();
  const { id } = accounts.find((account) => account.username_display.toLowerCase() === username);
  return outbox.filter((row) => row.account_id === id && row.notice_kind).map((row) => row.notice_kind);
}

export { expect } from '@playwright/test';
