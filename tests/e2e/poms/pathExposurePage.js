import { BasePage } from './basePage.js';

// Where a person can read a path on the page: its text and the attributes a pointer or a screen reader shows.
const TOOLTIP_ATTRIBUTES = ['title', 'aria-label', 'aria-description', 'data-tooltip'];
const NON_TEXT_PARENTS = ['SCRIPT', 'STYLE', 'NOSCRIPT'];
// A Windows drive or share path inside readable text.
const DRIVE_PATH = String.raw`(?:^|[\s("'=])(?:[A-Za-z]:[\\/]|\\\\[\w.$-]+\\)`;

export class PathExposurePage extends BasePage {
  /**
   * Records every readable path from now until `finishDomRecording`: the whole document now, every DOM change
   * as it happens (so a path shown for a single change is still caught) and the whole document at the end.
   */
  async startDomRecording(markers) {
    // parity-check: allow-read-only-measurement-evaluate -- a read-only mutation recorder of readable text and tooltips
    this.domRecording = await this.page.evaluateHandle(({ needles, attributes, skipped, drivePath }) => {
      const drive = new RegExp(drivePath, 'u');
      const findings = [];
      const names = (value) => {
        const text = String(value || '');
        const lowered = text.toLowerCase();
        return needles.some((needle) => lowered.includes(needle)) || drive.test(text);
      };
      const describe = (element) => (element
        ? `${element.tagName.toLowerCase()}${element.id ? `#${element.id}` : ''}${[...element.classList].slice(0, 2).map((name) => `.${name}`).join('')}`
        : '');
      const record = (source, kind, element, value) => findings.push({
        source, kind, element: describe(element), value: String(value).slice(0, 240),
      });
      const scanText = (source, node) => {
        const parent = node.parentElement;
        if (parent && skipped.includes(parent.tagName)) return;
        if (names(node.data)) record(source, 'text', parent, node.data);
      };
      const scanTree = (source, root) => {
        if (root.nodeType === Node.TEXT_NODE) {
          scanText(source, root);
          return;
        }
        if (root.nodeType !== Node.ELEMENT_NODE) return;
        for (const element of [root, ...root.querySelectorAll('*')]) {
          for (const attribute of attributes) {
            if (element.hasAttribute(attribute) && names(element.getAttribute(attribute))) {
              record(source, `attribute:${attribute}`, element, element.getAttribute(attribute));
            }
          }
        }
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) scanText(source, node);
      };
      scanTree('initial', document.documentElement);
      const observer = new MutationObserver((mutations) => {
        for (const mutation of mutations) {
          if (mutation.type === 'attributes') {
            const value = mutation.target.getAttribute(mutation.attributeName);
            if (names(value)) record('mutation', `attribute:${mutation.attributeName}`, mutation.target, value);
          } else if (mutation.type === 'characterData') {
            scanText('mutation', mutation.target);
          } else {
            for (const node of mutation.addedNodes) scanTree('mutation', node);
          }
        }
      });
      observer.observe(document.documentElement, {
        subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: attributes,
      });
      return {
        finish: () => {
          observer.disconnect();
          scanTree('final', document.documentElement);
          return findings;
        },
      };
    }, { needles: markers, attributes: TOOLTIP_ATTRIBUTES, skipped: NON_TEXT_PARENTS, drivePath: DRIVE_PATH });
  }

  async finishDomRecording() {
    // parity-check: allow-read-only-measurement-evaluate -- stop the read-only recorder and return what it saw
    const findings = await this.domRecording.evaluate((recording) => recording.finish());
    await this.domRecording.dispose();
    this.domRecording = null;
    return findings;
  }
}
