const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const runtime = path.resolve(__dirname, '../../../music_app/static/js/runtime');

function element(extra = {}) {
  const attributes = {};
  return {
    dataset: {},
    hidden: false,
    innerHTML: '',
    textContent: '',
    scrollTop: 0,
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute(name, value) { attributes[name] = String(value); },
    getAttribute: (name) => (name in attributes ? attributes[name] : null),
    removeAttribute(name) { delete attributes[name]; },
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
    ...extra,
  };
}

// The shared search box records every value written to it, as the page's input would show it.
function searchBox() {
  const handlers = {};
  const writes = [];
  let value = '';
  const box = element({
    disabled: false,
    readOnly: false,
    placeholder: '',
    addEventListener(type, handler) { handlers[type] = handler; },
  });
  Object.defineProperty(box, 'value', {
    get: () => value,
    set: (next) => { value = String(next); writes.push(value); },
  });
  // What a person typing does: replace the selection with the text, then the input event.
  box.typeOverSelection = (text) => { value = text; handlers.input?.(); };
  return { box, writes };
}

function setup() {
  const { box: search, writes } = searchBox();
  const tabs = ['problematic-files', 'rules', 'loops'].map((tab) => {
    const node = element({ id: `utility-tab-${tab}` });
    node.setAttribute('data-utility-tab', tab);
    return node;
  });
  const elements = {
    overlay: element(), list: element(), detail: element(), count: element(), sidebarLabel: element(), search, tabs,
  };
  const context = {
    console,
    state: {
      utility: {
        activeTab: 'rules',
        rules: [],
        selectedRuleKey: '',
        rulesSearchQuery: '',
        searchQuery: '?',
      },
    },
    getUtilityModalElements: () => elements,
    escapeHtml: (value) => String(value ?? ''),
    ButtonComponent: { renderButton: () => '' },
    buildCompactDataTable: () => '',
    bindOverlayPointerOrigin() {},
    closeUtilityModal() {},
    groupProblemIgnoreItems: () => [],
    setTimeout: () => 0,
    clearTimeout() {},
  };
  vm.createContext(context);
  for (const filename of ['utility-list-builders.js', 'utility-renderers-and-actions.js', 'track-modal-and-gallery.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, filename), 'utf8'), context);
  }
  context.syncUtilityTabAlignment = () => {};
  context.buildUtilityRuleListItem = () => '';
  context.scheduleProblematicServerSearch = () => {};
  context.attachUtilityModalEvents();
  return { context, elements, writes };
}

test('PROBLEMS-001 switching tabs shows the selected tab\'s own query before its content loads', () => {
  const { context, elements } = setup();
  context.renderUtilityRules();
  assert.equal(elements.search.value, '', 'Rules shows its own empty query');

  // The tab click renders only the shell and leaves the Rules load pending.
  context.state.utility.activeTab = 'problematic-files';
  context.renderUtilityModalShell({ shellOnly: true });

  assert.equal(elements.search.value, '?', 'the kept Problematic Files query shows at once');
  assert.equal(elements.search.placeholder, 'Filter artist, album, or track');
});

test('PROBLEMS-001 a late render after the tab switch keeps exactly what was typed', () => {
  const { context, elements, writes } = setup();
  context.renderUtilityRules();
  context.state.utility.activeTab = 'problematic-files';
  context.renderUtilityModalShell({ shellOnly: true });

  // Select all and type "?" over the kept query, as Playwright's fill() does.
  elements.search.typeOverSelection('?');
  assert.equal(context.state.utility.searchQuery, '?');
  const writesBeforeLateRender = writes.length;

  // The pending Rules load finishes and renders the active tab's content: Problematic Files
  // writes its box through the same per-tab helper.
  context.showUtilitySearchBoxForTab(elements.search, context.state.utility.activeTab);

  assert.equal(elements.search.value, '?', 'the typed value is unchanged');
  assert.equal(writes.length, writesBeforeLateRender, 'an equal value is never written again');
});

test('PROBLEMS-001 each tab restores its own query and placeholder through one helper', () => {
  const { context, elements } = setup();
  Object.assign(context.state.utility, {
    searchQuery: 'problems',
    rulesSearchQuery: 'rules',
    loopsSearchQuery: 'loops',
    appearanceSearchQuery: 'appearance',
    integrationsSearchQuery: 'integrations',
  });
  for (const [tab, query, placeholder] of [
    ['problematic-files', 'problems', 'Filter artist, album, or track'],
    ['rules', 'rules', 'Filter album, filename, or reason'],
    ['loops', 'loops', 'Filter song, artist, album, or loop'],
    ['appearance', 'appearance', 'Search settings'],
    ['integrations', 'integrations', 'Search integrations'],
  ]) {
    assert.equal(context.utilitySearchQueryForTab(tab), query);
    context.state.utility.activeTab = tab;
    context.renderUtilityModalShell({ shellOnly: true });
    assert.equal(elements.search.value, query, `${tab} query`);
    assert.equal(elements.search.placeholder, placeholder, `${tab} placeholder`);
  }
});
