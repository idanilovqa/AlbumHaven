import { expect } from '../helpers/clockExpect.js';
import { PointerMenus } from '../poms/pointerMenus.js';

export class PointerMenuActions {
  constructor(page, testInfo = null) {
    this.pointerMenus = new PointerMenus(page, testInfo);
  }

  // Right-clicks the lowest target just above the player and returns where its menu opened.
  async openMenuJustAbovePlayer(targetSelector, menu) {
    const point = await this.pointerMenus.readPointJustAbovePlayer(targetSelector);
    expect(point).not.toBeNull();
    await this.pointerMenus.page.mouse.click(point.x, point.y, { button: 'right' });
    await expect(menu).toBeVisible();
    return { point, ...(await this.pointerMenus.readMenuPlacement(menu)) };
  }

  async closeMenu(menu) {
    await this.pointerMenus.neutralTarget.click();
    await expect(menu).toBeHidden();
  }
}
