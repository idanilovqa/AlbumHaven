export class UtilityTabBarActions {
  constructor(utilityTabBar) {
    this.utilityTabBar = utilityTabBar;
  }

  async openTab(tabKey) {
    const tab = this.utilityTabBar.tabByKey(tabKey);
    await this.utilityTabBar.waitForVisible(tab);
    await tab.click();
    await this.waitForTabActive(tabKey);
  }

  // Clicks a Settings tab; the returned timing reads the page time since that click (FTC-SETTINGS-TABS-001).
  async clickTabTimed(tabKey) {
    const timing = await this.utilityTabBar.startTabClickTiming();
    await this.utilityTabBar.tabByKey(tabKey).click();
    return timing;
  }

  async waitForTabActive(tabKey, options = {}) {
    await this.utilityTabBar.waitForPageCondition((expected) => {
      const activeTab = document.querySelector(expected.activeTabSelector);
      return activeTab?.getAttribute('data-utility-tab') === expected.tabKey;
    }, {
      timeout: options.timeout || 60000,
    }, {
      tabKey,
      activeTabSelector: this.utilityTabBar.activeTabSelector,
    });
  }
}
