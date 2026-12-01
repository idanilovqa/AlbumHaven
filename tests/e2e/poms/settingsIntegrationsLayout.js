import { expect } from '@playwright/test';
import { BasePage } from './basePage.js';

const LIBRARY_COPY = ['Folders for the music you will never listen to. Probably.', 'New Releases folders.',
  'Choose where albums are moved into your libraries.', 'Corrects text metadata across your whole library.',
  'Copy file-tag ratings into albums that do not already have an app rating. Existing app ratings remain unchanged.'];
const TYPE_PROPERTIES = ['fontFamily', 'fontSize', 'fontWeight', 'letterSpacing', 'textTransform', 'color'];

// Settings › Integrations detail layout, read from the production page, with the
// Problematic Files section title and the gallery release-type label it must match.
export class SettingsIntegrationsLayout extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.detail = page.locator('#utility-problematic-detail');
    this.firstHeading = this.detail.locator('h4').first();
    this.problemDetailTitle = this.detail.locator('.utility-detail-section-title').first();
    this.galleryLabel = page.locator('#artist-groups .artist-subsection-label').first();
    this.galleryLine = this.galleryLabel.locator('.gallery-divider__line');
    this.dialog = page.locator('#utility-modal .utility-modal-dialog');
    this.settingsLabel = this.detail.locator('.subsection-label').first();
    this.importRatings = this.detail.locator('[data-import-album-ratings]');
  }

  // Typography of the PF section title (read on Problematic Files) and of the gallery
  // release-type label with its indent and divider colour (read on the artist page).
  async readProblemTitleTypography() {
    // parity-check: allow-read-only-measurement-evaluate -- read the PF section title typography
    return this.problemDetailTitle.evaluate((title, properties) => (
      Object.fromEntries(properties.map(name => [name, getComputedStyle(title)[name]]))
    ), TYPE_PROPERTIES);
  }

  async readGalleryLabelReference() {
    const line = await this.galleryLine.elementHandle();
    // parity-check: allow-read-only-measurement-evaluate -- read the gallery release-type label and divider
    return this.galleryLabel.evaluate((label, { properties, lineNode }) => ({
      style: Object.fromEntries(properties.map(name => [name, getComputedStyle(label.firstElementChild)[name]])),
      indent: label.getBoundingClientRect().left - label.parentElement.getBoundingClientRect().left,
      line: getComputedStyle(lineNode).backgroundColor,
    }), { properties: TYPE_PROPERTIES, lineNode: line });
  }

  // Headings (h4), subsection labels (h5), the root rows with Add path, the Album
  // ratings import row, the Last.FM status line and any leftover one-sided rule.
  async readDetailLayout() {
    // parity-check: allow-read-only-measurement-evaluate -- measure the rendered Integrations detail
    return this.detail.evaluate((detail, properties) => {
      const pick = element => Object.fromEntries(properties.map(name => [name, getComputedStyle(element)[name]]));
      const box = element => {
        const rect = element.getBoundingClientRect();
        return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom, middle: rect.top + rect.height / 2, height: rect.height };
      };
      const detailBox = detail.getBoundingClientRect();
      const detailStyle = getComputedStyle(detail);
      const contentLeft = detailBox.left + detail.clientLeft + parseFloat(detailStyle.paddingLeft);
      const contentRight = detailBox.left + detail.clientLeft + detail.clientWidth - parseFloat(detailStyle.paddingRight);
      const describe = heading => {
        const title = Array.from(heading.querySelectorAll('*')).find(element => element.children.length === 0 && element.textContent.trim()) || heading;
        const line = heading.lastElementChild && heading.lastElementChild !== title ? heading.lastElementChild : null;
        return {
          text: heading.textContent.trim(), style: pick(title), visibleText: title.innerText.trim(), left: heading.getBoundingClientRect().left,
          titleBox: box(title),
          line: line && { ...box(line), background: getComputedStyle(line).backgroundColor },
        };
      };
      const plainRules = Array.from(detail.querySelectorAll('*')).filter(element => {
        if (element.matches('hr, .utility-divider')) return true;
        const style = getComputedStyle(element);
        const side = edge => parseFloat(style[`border${edge}Width`]) > 0 && style[`border${edge}Style`] !== 'none';
        return (side('Top') || side('Bottom')) && !side('Left') && !side('Right');
      }).map(element => element.outerHTML.slice(0, 120));
      const firstHeading = detail.querySelector('h4');
      const identity = detail.querySelector('.settings-lastfm-identity');
      const ratings = detail.querySelector('[data-import-album-ratings]');
      const ratingsDescription = ratings?.parentElement.querySelector('.library-settings-section-description');
      return {
        contentLeft, contentRight, plainRules,
        headings: Array.from(detail.querySelectorAll('h4')).map(describe),
        labels: Array.from(detail.querySelectorAll('h5')).map(describe),
        titleLines: detail.querySelectorAll('h1, h2, h3').length,
        subsectionRows: Array.from(detail.querySelectorAll('.library-settings-section-heading'))
          .filter(row => row.querySelector('[data-add-library-root]')).map(row => {
            const labelElement = row.querySelector('h5') || row.closest('section').querySelector('h5');
            const description = row.nextElementSibling?.matches('.library-settings-section-description') ? box(row.nextElementSibling) : null;
            return {
              label: labelElement.textContent.trim(), nameInRow: row.contains(labelElement),
              labelBox: box(labelElement), button: box(row.querySelector('[data-add-library-root]')),
              row: box(row), description,
            };
          }),
        ratings: ratings && ratingsDescription && { button: box(ratings), description: box(ratingsDescription) },
        opensWithHeading: Boolean(firstHeading) && detail.textContent.trim().startsWith(firstHeading.textContent.trim()),
        text: detail.textContent.replace(/\s+/g, ' '),
        lastfm: identity && {
          text: identity.textContent.replace(/\s+/g, ' ').trim(),
          inFirstSection: firstHeading.closest('section')?.contains(identity) === true,
          box: box(identity),
          headingBottom: firstHeading.getBoundingClientRect().bottom,
          next: identity.nextElementSibling ? box(identity.nextElementSibling) : null,
        },
        overflow: detail.scrollWidth - detail.clientWidth,
      };
    }, TYPE_PROPERTIES);
  }

  // The gold label colours and the surfaces they sit on, as hex.
  async readGoldColors() {
    const dialog = await this.dialog.elementHandle();
    const settingsLabel = await this.settingsLabel.elementHandle();
    // parity-check: allow-read-only-measurement-evaluate -- read the painted label inks and their backgrounds
    return this.galleryLabel.evaluate((galleryLabel, { dialogNode, settingsNode }) => {
      const hex = rgb => `#${rgb.match(/\d+/g).slice(0, 3).map(value => Number(value).toString(16).padStart(2, '0')).join('')}`;
      const paint = node => {
        let current = node;
        let background = getComputedStyle(current).backgroundColor;
        while (/rgba\(0, 0, 0, 0\)|transparent/u.test(background) && current.parentElement) {
          current = current.parentElement;
          background = getComputedStyle(current).backgroundColor;
        }
        return hex(background);
      };
      return {
        mode: document.documentElement.getAttribute('data-appearance-mode'),
        settings: hex(getComputedStyle(settingsNode).color),
        dialog: paint(dialogNode),
        gallery: hex(getComputedStyle(galleryLabel).color),
        surface: paint(galleryLabel),
      };
    }, { dialogNode: dialog, settingsNode: settingsLabel });
  }
}

export function expectIntegrationsLayout(name, result, expected, reference) {
  const [headings, labels] = expected;
  expect(result.headings.map(heading => heading.text), name).toEqual(headings);
  expect(result.titleLines, `${name} has no tab title line besides its headings`).toBe(0);
  expect(result.opensWithHeading, `${name} opens with its first section heading`).toBe(true);
  expect(result.plainRules, `${name} keeps no standalone plain divider`).toEqual([]);
  expect(result.overflow, `${name} does not scroll sideways`).toBeLessThanOrEqual(1);
  for (const heading of result.headings) {
    const label = `${name} ${heading.text}`;
    expect(heading.style, `${label} uses the PF section title typography`).toEqual(reference.problemTitle);
    expect(heading.visibleText, `${label} renders in capitals`).toBe(heading.text.toUpperCase());
    expect(Math.abs(heading.left - result.contentLeft), `${label} starts at the body edge`).toBeLessThanOrEqual(1);
    expect(heading.line, `${label} divider`).not.toBeNull();
    expect(heading.line.height, `${label} divider thickness`).toBeCloseTo(1, 0);
    expect(heading.line.background, `${label} divider is the gallery divider colour`).toBe(reference.gallery.line);
    expect(heading.line.left, `${label} divider follows the title`).toBeGreaterThan(heading.titleBox.right);
    expect(heading.line.middle, `${label} divider shares the title line`).toBeGreaterThan(heading.titleBox.top);
    expect(heading.line.middle, `${label} divider shares the title line`).toBeLessThan(heading.titleBox.bottom);
    expect(Math.abs(heading.line.right - result.contentRight), `${label} divider reaches the body edge`).toBeLessThanOrEqual(1);
  }
  expect(result.labels.map(item => item.text), `${name} subsection labels`).toEqual(labels);
  for (const item of result.labels) {
    const label = `${name} ${item.text}`;
    expect(item.style, `${label} uses the gallery release-type label style and golden token`).toEqual(reference.gallery.style);
    expect(item.visibleText, `${label} renders in capitals`).toBe(item.text.toUpperCase());
    expect(Math.abs(item.left - result.contentLeft), `${label} has no indent`).toBeLessThanOrEqual(1);
    expect(item.line, `${label} has no divider`).toBeNull();
  }
}

export function expectLibraryRows(result) {
  expect(result.subsectionRows.map(row => row.label), 'root subsections').toEqual(['Main Library', 'Hoard', 'New Arrivals']);
  expect(result.subsectionRows[0].row.top - result.headings[0].titleBox.bottom, 'MAIN LIBRARY sits close under LIBRARY')
    .toBeLessThanOrEqual(6);
  for (const row of result.subsectionRows) {
    expect(row.nameInRow, `${row.label} Add path shares a row with the name`).toBe(true);
    expect(Math.abs(row.button.middle - row.labelBox.middle), `${row.label} Add path on the name's line`).toBeLessThanOrEqual(2);
    expect(row.button.left, `${row.label} Add path right of the name`).toBeGreaterThan(row.labelBox.right);
    if (row.description) expect(row.description.top - row.row.bottom, `${row.label} description close under the name`).toBeLessThanOrEqual(4);
  }
  for (const copy of LIBRARY_COPY) expect(result.text, `library copy ${copy}`).toContain(copy);
  // Owner: "Import ratings" sits beside its description, on its line.
  expect(result.ratings, 'Album ratings import row').not.toBeNull();
  expect(result.ratings.button.left, 'Import ratings right of its description').toBeGreaterThanOrEqual(result.ratings.description.right);
  expect(result.ratings.button.middle, 'Import ratings beside its description').toBeGreaterThan(result.ratings.description.top);
  expect(result.ratings.button.middle, 'Import ratings beside its description').toBeLessThan(result.ratings.description.bottom);
}

export function expectLastfmStatus(result) {
  expect(result.lastfm, 'Last.FM status line').not.toBeNull();
  expect(result.lastfm.text, 'Last.FM status line').toMatch(/^Last\.FM/u);
  expect(result.lastfm.inFirstSection, 'Last.FM status belongs to Scrobbling').toBe(true);
  expect(result.lastfm.box.top, 'Last.FM status sits under the Scrobbling heading').toBeGreaterThanOrEqual(result.lastfm.headingBottom);
  expect(result.lastfm.box.bottom, 'Last.FM status is the first line of Scrobbling').toBeLessThanOrEqual(result.lastfm.next.top);
}
