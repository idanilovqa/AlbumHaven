import { expect } from '@playwright/test';

// Moves real window focus away from the app and back, the way switching to another desktop app and
// minimizing it does: the app's window blurs, stays visible, and is focused again. Playwright keeps every
// page focused unless focus emulation is off, and only a new-headless browser moves focus between pages.
export async function createWindowFocusSwitcher(page) {
  const session = await page.context().newCDPSession(page);
  await session.send('Emulation.setFocusEmulationEnabled', { enabled: false });
  const otherApp = await page.context().newPage();
  const leave = async () => {
    // A click that focused the app does not make it the browser's front page; until it is, bringing the
    // other app forward again changes nothing.
    await page.bringToFront();
    await otherApp.bringToFront();
    // parity-check: allow-read-only-measurement-evaluate -- read whether the app window lost real focus
    await expect.poll(() => page.evaluate(() => document.hasFocus()), {
      message: 'the app window loses focus to the other app',
    }).toBe(false);
  };
  return {
    // Leaves the app; the person's next click on it is what brings the window back.
    leave,
    // Leaves the app, then the other app is minimized and the app's window is focused before the person acts.
    async leaveAndReturn() {
      await leave();
      await page.bringToFront();
      await page.waitForFunction(() => document.hasFocus());
    },
    async dispose() {
      await otherApp.close();
      await session.send('Emulation.setFocusEmulationEnabled', { enabled: true });
      await session.detach();
    },
  };
}
