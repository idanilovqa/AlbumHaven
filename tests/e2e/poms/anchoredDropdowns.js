import { BasePage } from './basePage.js';

// Every owner-reported anchored dropdown in the production shell: its trigger and the
// panel that joins it (runtime/trigger-anchor.css).
export class AnchoredDropdowns extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    const galleryBar = page.locator('[data-gallery-bar-instance="gallery"]');
    this.albumTypesTrigger = galleryBar.locator('[data-gallery-bar-action="album-types"]');
    this.albumTypesMenu = page.locator('#gallery-album-types-menu');
    this.familyTrigger = galleryBar.locator('[data-gallery-bar-action="artist-family"]');
    this.familyPanel = page.locator('#artist-family-panel');
    this.statusTrigger = page.locator('#scan-indicator');
    this.statusMenu = page.locator('#status-context-menu');
    this.settingsTrigger = page.locator('#app-shell #settings-button');
    this.settingsMenu = page.locator('#app-shell #account-menu');
    this.sourcesTrigger = page.locator('#gallery-sources-button');
    this.sourcesMenu = page.locator('#gallery-sources-menu');
    this.problemFilterTrigger = page.locator('#utility-problem-filter-button');
    this.problemFilterIcon = this.problemFilterTrigger.locator('svg');
    this.problemFilterMenu = page.locator('#utility-problem-filter-menu');
    this.problemFilterOptions = this.problemFilterMenu.locator('[data-problem-filter-value]');
    this.selectedProblemFilterOptions = this.problemFilterMenu.locator('[data-problem-filter-value][aria-selected="true"]');
    this.periodDialog = page.locator('#app-form-modal .confirm-modal-dialog');
    this.periodCancel = page.locator('#app-form-cancel');
    this.calendarTrigger = field => page.locator(`#app-form-modal [data-calendar-trigger="${field}Date"]`);
    this.calendar = page.locator('#app-form-modal .calendar-picker');
    this.settingsChoiceTrigger = page.locator('#utility-problematic-detail [data-library-policy-trigger="preferred_main_write_root"]');
    this.settingsChoiceMenu = page.locator('.settings-foobar-format-menu');
    this.sectionPicker = page.locator('.mobile-settings-section-control');
    this.sectionPickerInput = page.locator('#mobile-settings-section-button');
    this.sectionPickerMenu = page.locator('#mobile-settings-subsection-menu');
    this.editTagsExceptionField = page.locator('#tag-editor-exception-input');
  }

  // The trigger (or its dropdown control) once it carries the open ring.
  openRing(trigger) {
    return trigger.locator('xpath=ancestor-or-self::*[contains(concat(" ", normalize-space(@class), " "), " trigger-anchor-open ")][1]');
  }

  // Computed presentation of a dropdown field: the shared component owns it, not page-local classes.
  async readDropdownFieldStyle(field) {
    // parity-check: allow-read-only-measurement-evaluate -- read the rendered dropdown field's component presentation
    return field.evaluate(input => {
      const style = getComputedStyle(input);
      return {
        wrapper: input.parentElement.classList.contains('ui-dropdown-control'),
        tag: input.tagName, type: input.type, role: input.getAttribute('role'), readOnly: input.readOnly,
        // Presentation comes from the component, not a page-local class on its field.
        fieldClasses: input.className,
        radius: ['TopLeft', 'TopRight', 'BottomRight', 'BottomLeft'].map(corner => style[`border${corner}Radius`]),
        borderWidth: style.borderTopWidth, borderStyle: style.borderTopStyle,
      };
    });
  }

  async readIconBox() {
    // parity-check: allow-read-only-measurement-evaluate -- read the PF filter icon's painted box
    return this.problemFilterIcon.evaluate(icon => {
      const { left, top, width, height } = icon.getBoundingClientRect();
      return { left, top, width, height };
    });
  }
}
