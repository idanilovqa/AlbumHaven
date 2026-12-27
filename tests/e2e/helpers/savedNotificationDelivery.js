import { expect } from './clockExpect.js';

export async function acknowledgeSavedNotification(tagEditor, expectedMessage, { timeout }) {
  await expect(tagEditor.repairAlertMessage).toHaveText(expectedMessage, { timeout });
  await expect(tagEditor.repairAlert).toBeVisible({ timeout });
  expect(await tagEditor.readRepairAlertOverlap()).toEqual({ rendered: true, withinViewport: true, overlaps: [] });
  await tagEditor.repairAlertDismiss.click();
  await expect(tagEditor.repairAlert).toBeHidden({ timeout });
}

// A completed save shows a timed toast that can close before the test reads it, so it is proven from the
// presentations recorded on the page where it appeared: one must carry its message and have been fully on
// screen, and it must then close on its own. It floats over the gallery there, so what lies under it is not judged.
export async function confirmTimedSavedNotification(tagEditor, presentations, expectedMessage, { timeout }) {
  await expect.poll(() => presentations.jsonValue(), { timeout })
    .toContainEqual(expect.objectContaining({ message: expectedMessage, rendered: true, withinViewport: true }));
  await expect(tagEditor.repairAlert).toBeHidden({ timeout });
}
