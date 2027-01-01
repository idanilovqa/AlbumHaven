// Run-only, never merged: pictures of the full app in the Solid Black look, kept where the hosted run collects files.
import fs from 'node:fs';
import path from 'node:path';

const KEPT = path.join('test-results', 'playwright-artifacts', 'solid-black');
const PC = { width: 1400, height: 900 };
const PHONE = { width: 390, height: 844 };
const file = (name) => { fs.mkdirSync(KEPT, { recursive: true }); return path.join(KEPT, `${name.replace(/[^a-z0-9]+/gi, '-')}.png`); };
const say = (text, value) => console.log(`[solid-black] ${text} ${JSON.stringify(value)}`);

// The way the Appearance cases keep a palette: the palette, a panel of it, the shared Save, and its "Saved to your
// account". Then Settings is opened anew and asked which palette it holds. Returns whether Solid Black was kept.
export async function solidBlack({ page, settingsModalAppBarActions, utilityTabBarActions, utilityAppearanceActions }, label) {
  const [size, tab] = [page.viewportSize(), utilityAppearanceActions.utilityAppearanceTab];
  const held = {};
  try {
    await page.setViewportSize(PC);
    await page.goto('/');
    const open = async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('appearance');
      await utilityAppearanceActions.openSection('backgrounds');
    };
    await open();
    held.before = await tab.paletteButton('black').getAttribute('aria-pressed');
    if (held.before !== 'true') {
      await utilityAppearanceActions.choosePalette('black', 0);
      held.footerAfterChoice = (await tab.editorFooter.status.textContent())?.trim();
      await utilityAppearanceActions.save();
    }
    held.footerAfterSave = (await tab.editorFooter.status.textContent())?.trim();
    await settingsModalAppBarActions.closeSettings();
    await page.goto('/');
    await open();
    held.afterLoadingAnew = await tab.paletteButton('black').getAttribute('aria-pressed');
    held.footerAfterLoadingAnew = (await tab.editorFooter.status.textContent())?.trim();
    await settingsModalAppBarActions.closeSettings();
    held.background = await page.evaluate(() => [document.documentElement, document.body, document.querySelector('.shell-main-surface')]
      .map((node) => (node ? getComputedStyle(node).backgroundColor : null)));
    await page.screenshot({ path: file(`${label}-first-look`) });
  } catch (error) {
    held.failed = String(error?.message || error).slice(0, 400);
    await page.screenshot({ path: file(`${label}-palette-not-kept`) }).catch(() => {});
  } finally {
    if (size) await page.setViewportSize(size);
  }
  const kept = held.afterLoadingAnew === 'true';
  say(`${label}: Solid Black ${kept ? 'kept' : 'NOT KEPT'}`, held);
  return kept;
}

// The screen as it is now.
export async function picture(page, name) {
  try {
    // The loading screen of a page just opened covers what the picture is of.
    await page.locator('[data-startup-progress]').first().waitFor({ state: 'hidden', timeout: 60000 }).catch(() => {});
    await page.waitForTimeout(400);
    await page.screenshot({ path: file(name) });
    say('picture', name);
  } catch (error) { say(`no picture ${name}`, String(error?.message || error).slice(0, 200)); }
}

// The same address in a page of its own at a PC's and a phone's size; `ready` waits for what the picture is of.
export async function picturesAtBothSizes(page, name, address = page.url(), ready = async () => {}, only = '') {
  for (const [at, size] of [['pc', PC], ['390', PHONE]].filter(([one]) => !only || one === only)) {
    const other = await page.context().newPage();
    try {
      await other.setViewportSize(size);
      await other.goto(address);
      await other.waitForTimeout(3500);
      await ready(other);
      await other.screenshot({ path: file(`${name}-${at}`) });
      say('picture', `${name}-${at}`);
    } catch (error) {
      say(`no picture ${name}-${at}`, String(error?.message || error).slice(0, 200));
    } finally {
      await other.close();
    }
  }
}

// The screen as it is, at a PC's and a phone's size in turn, then at its own size again.
export async function picturesResized(page, name) {
  const size = page.viewportSize();
  try {
    for (const [at, other] of [['pc', PC], ['390', PHONE]]) {
      await page.setViewportSize(other);
      await page.waitForTimeout(1200);
      await picture(page, `${name}-${at}`);
    }
  } finally {
    await page.setViewportSize(size);
    await page.waitForTimeout(800);
  }
}
