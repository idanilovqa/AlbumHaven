import { expect, test as base } from '../support/baseFixtures.js';
import { AnchoredDropdowns } from '../poms/anchoredDropdowns.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { SettingsIntegrations } from '../poms/settingsIntegrations.js';
import { StartupProgress } from '../poms/startupProgress.js';
import { AnchoredDropdownActions } from '../actions/anchoredDropdownActions.js';
import { expectJoinedOutline } from '../helpers/anchorJoinGeometry.js';
import { chromeFailureDiagnosticsFixtures, chromeLoggingLaunchOptions } from '../helpers/chromeFailureDiagnostics.js';

// Owner (BUGFIX-11, DROPDOWN-CORNER-JOINS, PF-FILTER-ANCHOR-SEAM/ICON, SETTINGS-DROPDOWN-CONNECTORS,
// ASK-PERF-MISSING-ALBUMS, APPEARANCE-SECTION-DROPDOWN): every anchored dropdown joins its trigger in one
// continuous outline with square corners and one line width, its right side present, no grey or rounded
// bits, and the ring stays the open colour while the pointer is still on the trigger. Measured from the
// painted pixels of the real application, opened through each real control.
const ARTIST_PAGE = '/?surface=albums&artist=Neal%20Morse';

// Chrome closed during page.screenshot here twice in CI; a failure attaches why (Chrome's log, Windows events).
const test = base.extend(chromeFailureDiagnosticsFixtures);
test.use({ launchOptions: chromeLoggingLaunchOptions });

for (const deviceScaleFactor of [1, 1.25, 2]) {
  test.describe(`desktop dropdowns at DPR ${deviceScaleFactor}`, () => {
    test.use({ deviceScaleFactor });

    test(`FTC-ANCHOR-JOIN-001 every desktop dropdown joins its trigger in one square outline at 1440 px and DPR ${deviceScaleFactor}`, {
      tag: '@area:settings',
    }, async ({
      page: emulatedPage, galleryActions: emulatedGalleryActions, settingsModalAppBarActions: emulatedAppBarActions,
      utilityTabBarActions: emulatedTabBarActions, utilityProblematicFilesActions: emulatedProblematicFilesActions,
      utilityLogHistoryActions: emulatedLogHistoryActions, utilityIntegrationsActions: emulatedIntegrationsActions,
      nativeDeviceScaleSession, stepLogger, chromeFailureDiagnostics,
    }) => {
      test.setTimeout(240000);
      // A fractional ratio runs in a browser at that real device scale: an emulated one lays the page out on whole
      // CSS pixels and scales it, which no product line placement can keep on whole device pixels.
      const {
        page, galleryActions, settingsModalAppBarActions, utilityTabBarActions,
        utilityProblematicFilesActions, utilityLogHistoryActions, utilityIntegrationsActions,
      } = Number.isInteger(deviceScaleFactor) ? {
        page: emulatedPage, galleryActions: emulatedGalleryActions, settingsModalAppBarActions: emulatedAppBarActions,
        utilityTabBarActions: emulatedTabBarActions, utilityProblematicFilesActions: emulatedProblematicFilesActions,
        utilityLogHistoryActions: emulatedLogHistoryActions, utilityIntegrationsActions: emulatedIntegrationsActions,
      } : await nativeDeviceScaleSession.create(deviceScaleFactor);
      chromeFailureDiagnostics.watch(page);
      const dropdowns = new AnchoredDropdowns(page);
      const actions = new AnchoredDropdownActions(dropdowns);
      const label = `@1440 DPR ${deviceScaleFactor}`;

      await stepLogger.step('Gallery: Album Types, Artist Family, Library check, Settings and Sources', async () => {
        await galleryActions.goto(ARTIST_PAGE);
        await galleryActions.waitForGalleryReady();
        for (const dropdown of actions.galleryDropdowns()) {
          await actions.open(dropdown);
          await expectJoinedOutline(page, dropdown, label);
          await dropdown.close();
        }
      });

      await settingsModalAppBarActions.openSettings();
      await stepLogger.step('Problematic Files filter, then the same filter with a selection', async () => {
        await utilityTabBarActions.openTab('problematic-files');
        await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
        const closedIcon = await dropdowns.readIconBox();
        await actions.openProblemFilter();
        await expectJoinedOutline(page,
          { name: 'PF filter', trigger: dropdowns.problemFilterTrigger, surface: dropdowns.problemFilterMenu }, label);
        expect(await dropdowns.readIconBox(), 'PF filter icon stays put when the menu opens').toEqual(closedIcon);
        await actions.selectFirstProblemFilter();
        await expectJoinedOutline(page,
          { name: 'PF filter with a selection', trigger: dropdowns.problemFilterTrigger, surface: dropdowns.problemFilterMenu }, label);
        expect(await dropdowns.readIconBox(), 'PF filter icon stays put with a selection').toEqual(closedIcon);
        await actions.closeProblemFilter();
        expect(await dropdowns.readIconBox(), 'PF filter icon stays put closed with a selection').toEqual(closedIcon);
      });

      await stepLogger.step('Log History Period after a PF filter, and both of its calendars', async () => {
        await utilityTabBarActions.openTab('log-history');
        await utilityLogHistoryActions.waitForReady();
        await actions.openPeriod();
        await expectJoinedOutline(page,
          { name: 'Log History filter after a PF filter', trigger: dropdowns.problemFilterTrigger, surface: dropdowns.periodDialog }, label);
        for (const field of ['from', 'to']) {
          await actions.toggleCalendar(field);
          await expectJoinedOutline(page,
            { name: `Log History ${field} calendar`, trigger: dropdowns.calendarTrigger(field), surface: dropdowns.calendar }, label);
          await actions.toggleCalendar(field);
        }
        await actions.closePeriod();
      });

      await stepLogger.step('Settings choice dropdown: Integrations, Library destination', async () => {
        await utilityTabBarActions.openTab('integrations');
        await utilityIntegrationsActions.waitForReady();
        const integrations = new SettingsIntegrations(page);
        await integrations.navigation('Library').click();
        // The destination is a choice only with a second Main Library folder and Auto Move on. A third keeps
        // the side line in the open colour over the 12 px the join is measured on: its fade is a share of the
        // list's height. None of this is saved.
        for (const folder of ['Unsaved second Main Library folder', 'Unsaved third Main Library folder']) {
          await integrations.add('Main Library');
          await integrations.roots('Main Library').last().fill(folder);
        }
        await integrations.setMovePolicyEnabled('Library destination', true);
        await actions.toggleSettingsChoice();
        await expectJoinedOutline(page,
          { name: 'Library destination', trigger: dropdowns.settingsChoiceTrigger, surface: dropdowns.settingsChoiceMenu }, label);
        await actions.toggleSettingsChoice();
      });

      await utilityTabBarActions.openTab('problematic-files');
      await actions.clearProblemFilters();
      await settingsModalAppBarActions.closeSettings();
    });
  });
}

// A phone (390 px, touch, DPR 3): the gallery dropdowns, the Settings section picker,
// the PF filter and Log History with its calendars.
test.describe('phone dropdowns', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, deviceScaleFactor: 3 });

  test('FTC-ANCHOR-JOIN-002 every phone dropdown joins its trigger in one square outline at 390 px', {
    tag: '@area:settings',
  }, async ({ page, galleryActions, stepLogger, utilityLogHistoryActions, chromeFailureDiagnostics }) => {
    test.setTimeout(240000);
    chromeFailureDiagnostics.watch(page);
    const dropdowns = new AnchoredDropdowns(page);
    const actions = new AnchoredDropdownActions(dropdowns);
    const mobile = new MobileLayoutPage(page);
    const label = '@390 phone';

    await stepLogger.step('Gallery: Album Types, Artist Family, Settings and Sources', async () => {
      await galleryActions.goto(ARTIST_PAGE);
      await galleryActions.waitForGalleryReady();
      await mobile.revealHeaderActions();
      for (const dropdown of actions.galleryDropdowns({ phone: true })) {
        await actions.open(dropdown);
        await expectJoinedOutline(page, dropdown, label);
        await dropdown.close();
      }
    });

    await stepLogger.step('Settings section picker on Appearance is the shared dropdown and joins its menu', async () => {
      await galleryActions.goto('/?mobile_page=utilities&utility_tab=appearance');
      // The page is in front once the startup progress has released it.
      await expect(new StartupProgress(page).overlay).toBeHidden();
      await expect(mobile.pageTitle).toHaveText('Appearance');
      // Owner (APPEARANCE-SECTION-DROPDOWN): the picker is the Edit Tags dropdown component.
      const picker = await dropdowns.readDropdownFieldStyle(dropdowns.sectionPickerInput);
      expect(picker).toMatchObject({ wrapper: true, tag: 'INPUT', role: 'combobox', readOnly: true, fieldClasses: '' });
      expect(picker).toEqual(await dropdowns.readDropdownFieldStyle(dropdowns.editTagsExceptionField));
      await actions.toggleSectionPicker();
      await expectJoinedOutline(page,
        { name: 'Appearance sections', trigger: dropdowns.sectionPicker, surface: dropdowns.sectionPickerMenu }, label);
      await actions.toggleSectionPicker();
    });

    await stepLogger.step('Problematic Files filter, with and without a selection', async () => {
      await mobile.selectUtility('problematic-files');
      await expect(dropdowns.problemFilterTrigger).toBeVisible();
      const closedIcon = await dropdowns.readIconBox();
      await actions.openProblemFilter();
      await expectJoinedOutline(page,
        { name: 'PF filter', trigger: dropdowns.problemFilterTrigger, surface: dropdowns.problemFilterMenu }, label);
      expect(await dropdowns.readIconBox(), 'PF filter icon stays put when the menu opens').toEqual(closedIcon);
      await actions.selectFirstProblemFilter();
      await expectJoinedOutline(page,
        { name: 'PF filter with a selection', trigger: dropdowns.problemFilterTrigger, surface: dropdowns.problemFilterMenu }, label);
      expect(await dropdowns.readIconBox(), 'PF filter icon stays put with a selection').toEqual(closedIcon);
      await actions.closeProblemFilter();
      expect(await dropdowns.readIconBox(), 'PF filter icon stays put closed with a selection').toEqual(closedIcon);
    });

    await stepLogger.step('Log History Period after a PF filter, and both of its calendars', async () => {
      await mobile.selectUtility('log-history');
      // A phone shows the Log History list first; its console opens with an entry, so the list is the ready page.
      await expect(utilityLogHistoryActions.utilityLogHistoryTab.listItems.first()).toBeVisible();
      await expect(dropdowns.problemFilterTrigger).toBeEnabled();
      await actions.openPeriod();
      await expectJoinedOutline(page,
        { name: 'Log History filter after a PF filter', trigger: dropdowns.problemFilterTrigger, surface: dropdowns.periodDialog }, label);
      for (const field of ['from', 'to']) {
        await actions.toggleCalendar(field);
        await expectJoinedOutline(page,
          { name: `Log History ${field} calendar`, trigger: dropdowns.calendarTrigger(field), surface: dropdowns.calendar }, label);
        await actions.toggleCalendar(field);
      }
      await actions.closePeriod();
      await mobile.selectUtility('problematic-files');
      await actions.clearProblemFilters();
    });
  });
});
