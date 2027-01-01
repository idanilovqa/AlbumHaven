import { createRequire } from 'node:module';
import { expect, test } from '../support/baseFixtures.js';
import { SettingsIntegrations } from '../poms/settingsIntegrations.js';
import {
  SettingsIntegrationsLayout, expectIntegrationsLayout, expectLastfmStatus, expectLibraryRows,
} from '../poms/settingsIntegrationsLayout.js';
import { SettingsRefactorShell } from '../poms/settingsRefactorShell.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';

const require = createRequire(import.meta.url);
const { contrastRatio } = require('../../../music_app/static/js/appearance-backgrounds.js');

// Owner (11-29, INTEGRATIONS-HEADINGS, INTEGRATIONS-LIBRARY-TEXT, GOLD-LABELS-LIGHT, SCROBBLING-STATS-DIVIDER):
// each Integrations tab opens with ALL-CAPS PF-style section headings, each with the gallery divider out to the
// body edge; Library has golden MAIN LIBRARY / HOARD / NEW ARRIVALS subsection labels with no divider and no
// indent, close under LIBRARY, Add path on the label's line; Move policy and Library data corrections are
// regular sections (Album ratings removed by the owner, 2026-12-04); the Last.FM status line sits under SCROBBLING; light themes use a darker gold.
const ARTIST_PAGE = '/?surface=albums&artist=Neal%20Morse';
const TABS = [
  ['Library', ['Library', 'Move policy', 'Library data corrections', 'Convert rare lossless formats to'],
    ['Main Library', 'Hoard', 'New Arrivals']],
  // Owner (2026-12-01): the Integrations menu entry is Scrobbling; its page shows the Last.FM status line.
  ['Scrobbling', ['Scrobbling', 'Playback statistics'], []],
  ['Foobar2000', ['Foobar2000', 'Sync', 'Setup'], []],
  ['Import Local Playlist', ['Import Local Playlist'], []],
];
const LIGHT_PALETTES = ['paper', 'powderblue', 'silver', 'coollight', 'parchment-pine'];

async function readReferences(page, { galleryActions, settingsModalAppBarActions, utilityTabBarActions, utilityProblematicFilesActions }) {
  const layout = new SettingsIntegrationsLayout(page);
  await galleryActions.goto(ARTIST_PAGE);
  await galleryActions.waitForGalleryReady();
  const gallery = await layout.readGalleryLabelReference();
  expect(gallery.indent, 'gallery release-type labels are indented').toBeGreaterThan(0);
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('problematic-files');
  await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
  const shell = new SettingsRefactorShell(page);
  await shell.rows.first().click();
  await expect(layout.problemDetailTitle).toBeVisible();
  return { gallery, problemTitle: await layout.readProblemTitleTypography() };
}

test('FTC-SETTINGS-I04 Integrations tabs use PF section headings and golden Library subsections at 1440 px', {
  tag: '@area:integrations',
}, async ({ page, galleryActions, settingsModalAppBarActions, stepLogger, utilityTabBarActions,
  utilityProblematicFilesActions, utilityIntegrationsActions }) => {
  const layout = new SettingsIntegrationsLayout(page);
  const integrations = new SettingsIntegrations(page);
  const reference = await readReferences(page, { galleryActions, settingsModalAppBarActions, utilityTabBarActions, utilityProblematicFilesActions });
  await utilityTabBarActions.openTab('integrations');
  await utilityIntegrationsActions.waitForReady();
  for (const [name, ...expected] of TABS) {
    await stepLogger.step(`${name} tab`, async () => {
      await integrations.navigation(name).click();
      // All of them: Foobar2000 shows its Sync section once its status is read.
      await expect(layout.headings).toHaveText(expected[0]);
      const result = await layout.readDetailLayout();
      expectIntegrationsLayout(name, result, expected, reference);
      if (name === 'Library') expectLibraryRows(result);
      if (name === 'Scrobbling') expectLastfmStatus(result);
    });
  }
  await settingsModalAppBarActions.closeSettings();
});

test.describe('phone Integrations', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test('FTC-SETTINGS-I05 phone Integrations sections keep PF headings and golden Library subsections at 390 px', {
    tag: '@area:integrations',
  }, async ({ page, galleryActions, stepLogger }) => {
    const layout = new SettingsIntegrationsLayout(page);
    const integrations = new SettingsIntegrations(page);
    const mobile = new MobileLayoutPage(page);
    await galleryActions.goto(ARTIST_PAGE);
    await galleryActions.waitForGalleryReady();
    const gallery = await layout.readGalleryLabelReference();
    await galleryActions.goto('/?mobile_page=utilities&utility_tab=problematic-files');
    await expect(mobile.settingsSectionsButton).toBeVisible();
    await new SettingsRefactorShell(page).rows.first().click();
    await expect(layout.problemDetailTitle).toBeVisible();
    const reference = { gallery, problemTitle: await layout.readProblemTitleTypography() };
    await mobile.selectUtility('integrations');
    for (const [name, ...expected] of TABS) {
      await stepLogger.step(`${name} section`, async () => {
        await integrations.openNavigationSection(name);
        // All of them: Foobar2000 shows its Sync section once its status is read.
        await expect(layout.headings).toHaveText(expected[0]);
        const result = await layout.readDetailLayout();
        expectIntegrationsLayout(name, result, expected, reference);
        if (name === 'Library') expectLibraryRows(result);
        if (name === 'Scrobbling') expectLastfmStatus(result);
      });
    }
  });
});

test('FTC-SETTINGS-I06 golden subsection labels keep 4.5:1 contrast in every light theme and stay unchanged in dark', {
  tag: '@area:integrations',
}, async ({ page, appearancePreferenceIsolation, galleryActions, settingsModalAppBarActions,
  stepLogger, utilityAppearanceActions, utilityIntegrationsActions, utilityTabBarActions }) => {
  test.setTimeout(240000);
  const layout = new SettingsIntegrationsLayout(page);
  const integrations = new SettingsIntegrations(page);
  await galleryActions.goto(ARTIST_PAGE);
  await galleryActions.waitForGalleryReady();
  await appearancePreferenceIsolation.capture();
  const readWith = async (palette, panel) => {
    await utilityTabBarActions.openTab('appearance');
    await utilityAppearanceActions.waitForReady();
    await utilityAppearanceActions.openSection('backgrounds');
    await utilityAppearanceActions.choosePalette(palette, panel);
    if (await utilityAppearanceActions.utilityAppearanceTab.editorFooter.primary.root.isEnabled()) await utilityAppearanceActions.save();
    await utilityTabBarActions.openTab('integrations');
    await utilityIntegrationsActions.waitForReady();
    await integrations.navigation('Library').click();
    await expect(layout.settingsLabel).toBeVisible();
    return layout.readGoldColors();
  };
  await settingsModalAppBarActions.openSettings();
  await stepLogger.step('Dark theme gold is unchanged', async () => {
    const dark = await readWith('steelblue', 0);
    expect(dark.mode).toBe('dark');
    expect(dark.settings, 'dark Settings gold is unchanged').toBe('#d6c8ab');
    expect(dark.gallery, 'dark gallery gold is unchanged').toBe('#d6c8ab');
  });
  for (const palette of LIGHT_PALETTES) {
    for (const panel of [0, 1, 2]) {
      await stepLogger.step(`${palette} panel ${panel}`, async () => {
        const colors = await readWith(palette, panel);
        expect(colors.mode).toBe('light');
        expect(contrastRatio(colors.settings, colors.dialog), `${palette}/${panel} Settings label ${colors.settings} on ${colors.dialog}`)
          .toBeGreaterThanOrEqual(4.5);
        expect(contrastRatio(colors.gallery, colors.surface), `${palette}/${panel} gallery label ${colors.gallery} on ${colors.surface}`)
          .toBeGreaterThanOrEqual(4.5);
      });
    }
  }
  await settingsModalAppBarActions.closeSettings();
});
