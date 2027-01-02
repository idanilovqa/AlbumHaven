import { BasePage } from './basePage.js';
import { resolveTextBaselines } from '../helpers/textBaseline.js';

// The shared GalleryBar header as each production page renders it: the library
// Gallery header, the Settings page header and the account/admin page headers.
const SLOTS = {
  headers: ['#mobile-page-header', '[data-settings-outlet] header.page-gallery-bar', '[data-gallery-bar-instance="gallery"]'],
  menu: '#mobile-library-button, #mobile-page-library-button, #mobile-settings-button, [data-settings-nav-toggle]',
  back: '[data-mobile-back], .page-gallery-bar__back',
  art: '#mobile-page-cover',
  title: '#mobile-page-title, [data-gallery-context-name], .page-gallery-bar .gallery-bar__title',
  summary: '[data-gallery-context-summary], [data-gallery-context-mobile-summary], .gallery-bar__summary',
  info: '[data-artist-info-trigger]',
  infoGlyph: '.gallery-info-button__glyph',
  actions: '.gallery-bar__actions',
};

export class PageHeaders extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.galleryHeader = page.locator('[data-gallery-bar-instance="gallery"]');
    this.galleryName = this.galleryHeader.locator('[data-gallery-context-name]');
    this.settingsPageHeader = page.locator('[data-settings-outlet] header.page-gallery-bar');
    this.settingsPageTitle = this.settingsPageHeader.locator('.gallery-bar__title');
    this.settingsPageBack = this.settingsPageHeader.locator('.page-gallery-bar__back');
    this.settingsPageScroller = page.locator('[data-settings-outlet] .settings-main');
    this.mobilePageTitle = page.locator('#mobile-page-title');
    this.seriesKindEdit = this.galleryHeader.locator('[data-series-kind-edit]');
    this.gallerySummary = this.galleryHeader.locator('[data-gallery-context-summary]');
    // The kept side panel's heading (it names the shown tree: Artists or Custom Collections).
    this.treeHeading = page.locator('#library-navigation-heading');
    this.treeFoldButton = page.locator('#artist-tree-fold-button');
    // The app bar's account menu: the library's is #settings-button, the account and admin pages prefix their
    // copy's ids, and the Users page's member rows reuse the same menu component.
    const appBar = page.locator('header.app-bar');
    this.accountMenuTrigger = appBar.locator('[data-account-menu-trigger]');
    this.accountMenu = appBar.locator('[data-account-menu]');
    this.accountMenuItems = this.accountMenu.getByRole('menuitem');
  }

  // The gap on each side of every "·" separator in the Gallery header's subtitle.
  async readSubtitleSeparatorGaps() {
    // parity-check: allow-read-only-measurement-evaluate -- measure the rendered subtitle glyph gaps
    return this.gallerySummary.evaluate(summary => {
      const range = document.createRange();
      const walker = document.createTreeWalker(summary, NodeFilter.SHOW_TEXT);
      const characters = [];
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        for (let index = 0; index < node.textContent.length; index += 1) {
          range.setStart(node, index);
          range.setEnd(node, index + 1);
          const rect = range.getBoundingClientRect();
          characters.push({ text: node.textContent[index], left: rect.left, right: rect.right, width: rect.width });
        }
      }
      const visible = characters.filter(character => character.text.trim() && character.width > 0);
      return visible.flatMap((character, index) => (character.text === '·'
        ? [{ before: character.left - visible[index - 1].right, after: visible[index + 1].left - character.right }]
        : []));
    });
  }

  // The navigation-tree header text and fold button against the Gallery title, by text baseline.
  async readTreeHeaderAlignment() {
    // parity-check: allow-read-only-measurement-evaluate -- read the tree heading, fold icon and Gallery title runs
    const runs = await this.treeHeading.evaluate((heading, { fold, title }) => {
      const range = document.createRange();
      const run = node => {
        range.selectNodeContents(node);
        const rect = range.getBoundingClientRect();
        return { top: rect.top, middle: rect.top + rect.height / 2, font: getComputedStyle(node).font, text: node.textContent.trim() };
      };
      const icon = fold.querySelector('svg').getBoundingClientRect();
      return { tree: run(heading), title: run(title), foldMiddle: icon.top + icon.height / 2 };
    }, { fold: await this.treeFoldButton.elementHandle(), title: await this.galleryName.elementHandle() });
    const [tree, title] = await resolveTextBaselines(this.page, [runs.tree, runs.title]);
    return { treeBaseline: tree, titleBaseline: title, treeMiddle: runs.tree.middle, foldMiddle: runs.foldMiddle };
  }

  /** Records for `durationMs`, frame by frame, where the shown phone header's title is drawn. */
  async startTitleRecording(durationMs = 8000) {
    // parity-check: allow-read-only-measurement-evaluate -- records the title's place in every frame of the next navigations
    this.titleRecording = await this.page.evaluateHandle(({ selectors, durationMs }) => {
      const places = [];
      const until = performance.now() + durationMs;
      let finish;
      const done = new Promise((resolve) => { finish = resolve; });
      const range = document.createRange();
      const shown = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
      const read = () => {
        const header = selectors.headers.map(selector => [...document.querySelectorAll(selector)].find(shown)).find(Boolean);
        const text = header && [...header.querySelectorAll(selectors.title)].find(node => shown(node) && node.textContent.trim());
        if (text) {
          range.selectNodeContents(text);
          const rect = range.getBoundingClientRect();
          const place = `${rect.top.toFixed(1)}:${rect.height.toFixed(1)}`;
          if (!places.includes(place)) places.push(place);
        }
        if (performance.now() < until) requestAnimationFrame(read);
      };
      requestAnimationFrame(read);
      setTimeout(finish, durationMs);
      return { places, done };
    }, { selectors: SLOTS, durationMs });
  }

  /** Waits until the recording window has passed and returns every place the title stood at. */
  async finishTitleRecording() {
    // parity-check: allow-read-only-measurement-evaluate -- wait out the read-only recording window and return its places
    const places = await this.titleRecording.evaluate(async (recording) => { await recording.done; return [...recording.places]; });
    await this.titleRecording.dispose();
    return places;
  }

  /** Where the shown header's two text lines are drawn, for comparing one screen's text with another's. */
  async readTextPlace() {
    const { title, summary } = await this.readHeader();
    return {
      title: { top: title.run.top, height: title.run.height, fontSize: title.fontSize },
      subLine: summary && { top: summary.run.top, height: summary.run.height, fontSize: summary.fontSize },
    };
  }

  // The visible header's pieces: each control's box and its icon's centre, the title
  // text run, the summary text run and the header box, plus the hamburger's resting ring.
  // A leading icon stands level with the title's lowercase letters: this far below the middle of the title's line.
  static ICON_DROP = 2;

  async readHeader() {
    // parity-check: allow-read-only-measurement-evaluate -- read the visible header's slot geometry and resting outline
    return this.page.evaluate((selectors) => {
      const shown = el => Boolean(el && !el.hidden && el.getClientRects().length
        && getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).display !== 'none');
      // The page header in front wins over the Gallery header behind it.
      const header = selectors.headers.map(selector => [...document.querySelectorAll(selector)].find(shown)).find(Boolean);
      const box = rect => ({
        left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom,
        width: rect.width, height: rect.height, middle: rect.top + rect.height / 2,
      });
      const range = document.createRange();
      const textBox = node => {
        const text = [...node.childNodes].find(child => child.nodeType === 3 && child.textContent.trim()) || node;
        range.selectNodeContents(text);
        return box(range.getBoundingClientRect());
      };
      const control = selector => {
        const node = [...header.querySelectorAll(selector)].find(shown);
        if (!node) return null;
        const style = getComputedStyle(node);
        const icon = node.querySelector('svg');
        return {
          box: box(node.getBoundingClientRect()), icon: icon ? box(icon.getBoundingClientRect()) : null,
          outlineStyle: style.outlineStyle, outlineWidth: style.outlineWidth, boxShadow: style.boxShadow,
          borderWidth: style.borderTopWidth,
        };
      };
      const title = [...header.querySelectorAll(selectors.title)].find(shown);
      const summary = [...header.querySelectorAll(selectors.summary)].find(node => shown(node) && node.textContent.trim());
      const info = [...header.querySelectorAll(selectors.info)].find(shown);
      const glyph = info?.querySelector(selectors.infoGlyph);
      const actions = [...header.querySelectorAll(selectors.actions)].find(shown);
      return {
        header: box(header.getBoundingClientRect()),
        menu: control(selectors.menu),
        back: control(selectors.back),
        art: control(selectors.art),
        title: title && { text: title.textContent.trim(), run: textBox(title), fontSize: getComputedStyle(title).fontSize },
        summary: summary && { run: textBox(summary.querySelector('.gallery-bar__summary-count') || summary), fontSize: getComputedStyle(summary).fontSize },
        info: info ? { box: box(info.getBoundingClientRect()), glyph: glyph ? box(glyph.getBoundingClientRect()) : null } : null,
        actions: actions && actions.children.length ? box(actions.getBoundingClientRect()) : null,
      };
    }, SLOTS);
  }
}
