import { test, expect } from '../support/baseFixtures.js';
import { enrollCapabilityProfile } from '../actions/capabilityProfileEnrollment.js';

const ROLE_ONLY = 'Comes with the Owner role only.';

test('FTC-CAP-AUDIT-020 Move music comes with the Owner role only and is refused as a grant of its own', async ({ page, freshBrowserSession }) => {
  const { editor } = await enrollCapabilityProfile(page, freshBrowserSession, { roles: ['Viewer'], visible: [] });
  const move = editor.capability('Move music');
  const expectNotGrantable = async () => {
    await expect(move).toBeVisible();
    await expect(move).toBeDisabled();
    await expect(move).not.toBeChecked();
    await expect(move).toHaveAttribute('title', ROLE_ONLY);
    await expect(editor.capabilities.getByText(ROLE_ONLY, { exact: true })).toBeVisible();
  };
  await expectNotGrantable();
  // No other role brings it, alone or together.
  for (const role of ['Listener', 'Musician', 'Admin']) {
    await editor.role(role).check();
    await expectNotGrantable();
  }
  await editor.rolesOnly.click();
  await expectNotGrantable();
  await editor.saveChangedAccess();
  await editor.page.reload();
  await expect(editor.role('Admin')).toBeChecked();
  await expect(editor.role('Owner')).not.toBeChecked();
  await expectNotGrantable();

  // A save written by hand that sets it for this member is refused, and nothing of it is stored.
  const cookies = await editor.page.context().cookies();
  const csrf = cookies.find((cookie) => cookie.name === '__Host-album_haven_csrf');
  const session = cookies.find((cookie) => cookie.name === '__Host-album_haven_session');
  const forged = await editor.page.context().request.patch(new URL(editor.page.url()).pathname, {
    headers: {
      Cookie: `${session.name}=${session.value}; ${csrf.name}=${csrf.value}`,
      Origin: new URL(editor.page.url()).origin,
      'X-Album-Haven-CSRF': csrf.value,
    },
    data: {
      is_active: true,
      current_library_access: true,
      role_keys: ['viewer', 'listener', 'musician', 'admin'],
      capability_keys: ['capability.move'],
      access_revision: await editor.revision.inputValue(),
    },
  });
  expect(forged.status()).toBe(400);
  await editor.page.reload();
  await expect(editor.role('Owner')).not.toBeChecked();
  await expectNotGrantable();

  // With the Owner role it is on, and still not a choice.
  await editor.role('Owner').check();
  await expect(move).toBeChecked();
  await expect(move).toBeDisabled();
  await expect(move).toHaveAttribute('title', 'Included by a selected role');
  await editor.saveChangedAccess();
  await editor.page.reload();
  await expect(editor.role('Owner')).toBeChecked();
  await expect(move).toBeChecked();
  await expect(move).toBeDisabled();
  await editor.role('Owner').uncheck();
  await expectNotGrantable();
});
