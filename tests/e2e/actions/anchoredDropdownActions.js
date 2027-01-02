import { expect } from '../helpers/clockExpect.js';

// Opens and closes each anchored dropdown through its production control, the way a
// person does: a click (or the context-menu gesture for the library check).
export class AnchoredDropdownActions {
  constructor(anchoredDropdowns) {
    this.dropdowns = anchoredDropdowns;
  }

  // The gallery invocations, in the owner's BUGFIX-11 list. `phone` drops the library
  // check, which is a desktop context menu (phones have no context menu).
  galleryDropdowns({ phone = false } = {}) {
    const d = this.dropdowns;
    const toggle = (name, trigger, surface) => ({
      name, trigger, surface,
      open: async () => { await trigger.click(); },
      close: async () => {
        await trigger.click();
        await expect(surface).toBeHidden();
      },
    });
    return [
      toggle('Album Types', d.albumTypesTrigger, d.albumTypesMenu),
      toggle('Artist Family', d.familyTrigger, d.familyPanel),
      ...(phone ? [] : [{
        name: 'Library check', trigger: d.statusTrigger, surface: d.statusMenu,
        open: async () => { await d.statusTrigger.click({ button: 'right' }); },
        close: async () => {
          await d.page.keyboard.press('Escape');
          await expect(d.statusMenu).toBeHidden();
        },
      }]),
      toggle('Settings', d.settingsTrigger, d.settingsMenu),
      toggle('Sources', d.sourcesTrigger, d.sourcesMenu),
    ];
  }

  async open(dropdown) {
    await dropdown.open();
    await expect(dropdown.surface).toBeVisible();
    await expect(this.dropdowns.openRing(dropdown.trigger)).toHaveCount(1);
  }

  async openProblemFilter() {
    await this.dropdowns.problemFilterTrigger.click();
    await expect(this.dropdowns.problemFilterMenu).toBeVisible();
  }

  // Ticks the first listed problem type and keeps the multi-select menu open.
  async selectFirstProblemFilter() {
    const option = this.dropdowns.problemFilterOptions.first();
    await option.click();
    await expect(option).toHaveAttribute('aria-selected', 'true');
    await expect(this.dropdowns.problemFilterMenu).toBeVisible();
    return option.getAttribute('data-problem-filter-value');
  }

  async closeProblemFilter() {
    await this.dropdowns.problemFilterTrigger.click();
    await expect(this.dropdowns.problemFilterMenu).toBeHidden();
  }

  async clearProblemFilters() {
    await this.openProblemFilter();
    while (await this.dropdowns.selectedProblemFilterOptions.count()) {
      const before = await this.dropdowns.selectedProblemFilterOptions.count();
      await this.dropdowns.selectedProblemFilterOptions.first().click();
      await expect(this.dropdowns.selectedProblemFilterOptions).toHaveCount(before - 1);
    }
    await this.closeProblemFilter();
  }

  // Log History relabels the same field button as its "Period" anchor.
  async openPeriod() {
    await this.dropdowns.problemFilterTrigger.click();
    await expect(this.dropdowns.periodDialog).toBeVisible();
  }

  async closePeriod() {
    await this.dropdowns.periodCancel.click();
    await expect(this.dropdowns.periodDialog).toBeHidden();
  }

  async toggleSettingsChoice() {
    const wasOpen = await this.dropdowns.settingsChoiceMenu.isVisible();
    await this.dropdowns.settingsChoiceTrigger.click();
    if (wasOpen) await expect(this.dropdowns.settingsChoiceMenu).toHaveCount(0);
    else await expect(this.dropdowns.settingsChoiceMenu).toBeVisible();
  }

  async toggleCalendar(field) {
    const trigger = this.dropdowns.calendarTrigger(field);
    const wasOpen = await this.dropdowns.calendar.isVisible();
    await trigger.click();
    if (wasOpen) await expect(this.dropdowns.calendar).toBeHidden();
    else await expect(this.dropdowns.calendar).toBeVisible();
  }


  async toggleSectionPicker() {
    const wasOpen = await this.dropdowns.sectionPickerMenu.isVisible();
    await this.dropdowns.sectionPickerInput.click();
    if (wasOpen) await expect(this.dropdowns.sectionPickerMenu).toBeHidden();
    else await expect(this.dropdowns.sectionPickerMenu).toBeVisible();
  }
}
