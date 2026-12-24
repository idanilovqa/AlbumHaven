const { expect } = require('@playwright/test');

const CONTROLS = 'button, a[href], input, select, textarea, [tabindex]';

// Page half: a short readable name for the focused element, and whether focus shows on it or on what frames it.
function describeFocus(element) {
  const cue = (node) => {
    const style = getComputedStyle(node);
    return [style.outlineStyle, style.outlineWidth, style.outlineColor, style.boxShadow, style.borderColor, style.backgroundColor].join('|');
  };
  const frames = [element, element.parentElement, element.parentElement?.parentElement].filter(Boolean);
  const focused = frames.map(cue);
  element.blur();
  const idle = frames.map(cue);
  element.focus({ preventScroll: true, focusVisible: true });
  return {
    name: element.getAttribute('aria-label') || element.labels?.[0]?.textContent.trim() || element.textContent.trim() || element.id || element.tagName.toLowerCase(),
    cue: focused.some((value, index) => value !== idle[index]),
  };
}

class Focus {
  constructor(page) { this.page = page; }

  // Presses Tab from the top of the page until focus leaves the last control, and returns what it met inside root.
  async #walk(root) {
    await this.page.evaluate(() => { document.activeElement?.blur?.(); getSelection().removeAllRanges(); });
    await this.page.evaluate(() => { document.body.tabIndex = -1; document.body.focus(); document.body.removeAttribute('tabindex'); });
    const visited = [];
    const limit = await this.page.locator(CONTROLS).count() + 2;
    await root.evaluate(() => { window.__componentVisited = new Set(); });
    for (let press = 0; press < limit; press += 1) {
      await this.page.keyboard.press('Tab');
      const state = await root.evaluate((element) => {
        const active = document.activeElement;
        if (!active || active === document.body || window.__componentVisited.has(active)) return 'end';
        window.__componentVisited.add(active);
        return element.contains(active) ? 'inside' : 'outside';
      });
      if (state === 'end') break;
      if (state === 'inside') visited.push(await this.page.locator('*:focus').evaluate(describeFocus));
    }
    return visited;
  }

  async tabOrder(root) { return (await this.#walk(root)).map(item => item.name); }

  // Every visible, enabled control under root takes keyboard focus and shows it. A radio group is one stop, and a
  // control its component takes out of the Tab order on purpose (tabindex -1) is not expected.
  async expectEveryVisibleControlReachable(root) {
    const visited = await this.#walk(root);
    const missed = await root.locator(CONTROLS).evaluateAll((elements) => {
      const groupReached = radio => radio.name && [...window.__componentVisited].some(item => item.type === 'radio' && item.name === radio.name);
      return elements.filter(element => element.checkVisibility({ visibilityProperty: true }) && !element.disabled && element.tabIndex >= 0
        && !window.__componentVisited.has(element) && !(element.type === 'radio' && groupReached(element)))
        .map(element => element.getAttribute('aria-label') || element.textContent.trim() || element.id || element.tagName.toLowerCase());
    });
    expect(missed, 'visible controls the keyboard does not reach').toEqual([]);
    expect(visited.filter(item => !item.cue).map(item => item.name), 'controls that take focus without showing it').toEqual([]);
    return visited.map(item => item.name);
  }

  async expectReturnTo(locator) { await expect(locator).toBeFocused(); }
}

module.exports = { Focus };
