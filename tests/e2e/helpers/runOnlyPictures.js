// Run-only, never merged: pictures of the full app in the Solid Black palette, on a PC and at 390 px wide.
// A picture that cannot be taken is written down and fails nothing: the case's own assertions stay the proof.
const SIZES = [['pc', { width: 1400, height: 900 }], ['390', { width: 390, height: 844 }]];

export async function chooseSolidBlack({ page, testArtifacts, utilityTabBarActions, utilityAppearanceActions }) {
  try {
    await utilityTabBarActions.openTab('appearance');
    const saved = page.waitForResponse((response) => response.request().method() === 'PUT'
      && new URL(response.url()).pathname === '/account/appearance', { timeout: 20000 });
    await utilityAppearanceActions.choosePalette('black');
    await saved;
  } catch (error) {
    testArtifacts.queueTextAttachment('picture-palette-error.txt', String(error?.stack || error));
  }
}

export async function pictureBothSizes(page, testArtifacts, name) {
  const before = page.viewportSize();
  try {
    for (const [label, size] of SIZES) {
      await page.setViewportSize(size);
      await page.waitForTimeout(600);
      testArtifacts.queueAttachment({ name: `picture-${name}-${label}.png`, contentType: 'image/png', body: await page.screenshot() });
    }
  } catch (error) {
    testArtifacts.queueTextAttachment(`picture-${name}-error.txt`, String(error?.stack || error));
  } finally {
    if (before) await page.setViewportSize(before).catch(() => {});
    await page.waitForTimeout(300);
  }
}
