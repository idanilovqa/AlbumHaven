import { BasePage } from './basePage.js';
import { NavigationPanel } from './navigationPanel.js';

// Context menus opened at the pointer, and the persistent player they must stay above.
export class PointerMenus extends BasePage {
  constructor(page, testInfo = null) {
    super(page, testInfo);
    this.navigationPanel = new NavigationPanel(page, testInfo);
    this.player = page.locator('[data-shell-slot="bottom_player"]');
    this.albumCardMenu = page.locator('#album-card-context-menu');
    this.artistTreeMenu = page.locator('#artist-tree-context-menu');
    // A plain spot that dismisses a menu without acting: the Gallery header's name.
    this.neutralTarget = page.locator('[data-gallery-bar-instance="gallery"] [data-gallery-context-name]');
  }

  get albumCardSelector() { return '#albums-scroll .album-card'; }

  get artistTreeRowSelector() { return this.navigationPanel.sidebarArtistSelector; }

  // A point inside the lowest visible target that shows above the player, as close to the player's top
  // as a target reaches (at least `inset` px above it).
  async readPointJustAbovePlayer(targetSelector, inset = 6) {
    // parity-check: allow-read-only-measurement-evaluate -- measure where the lowest visible target meets the player
    return this.page.evaluate(({ selector, playerSelector, nearest }) => {
      const playerTop = document.querySelector(playerSelector)?.getBoundingClientRect().top;
      if (!Number.isFinite(playerTop)) return null;
      const boxes = [...document.querySelectorAll(selector)].map(node => node.getBoundingClientRect())
        .filter(box => box.width > 0 && box.height > 0);
      for (let y = Math.floor(playerTop - nearest); y > playerTop - 160; y -= 4) {
        const box = boxes.find(candidate => candidate.top < y && candidate.bottom > y);
        if (box) return { x: Math.round(box.left + box.width / 2), y };
      }
      return null;
    }, { selector: targetSelector, playerSelector: '[data-shell-slot="bottom_player"]', nearest: inset });
  }

  async readMenuPlacement(menu) {
    const [menuBox, playerBox] = await Promise.all([menu.boundingBox(), this.player.boundingBox()]);
    const viewport = this.page.viewportSize();
    return {
      menuTop: menuBox.y,
      menuBottom: menuBox.y + menuBox.height,
      menuRight: menuBox.x + menuBox.width,
      playerTop: playerBox.y,
      viewportWidth: viewport.width,
    };
  }
}
