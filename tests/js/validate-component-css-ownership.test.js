const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const checker = require('../../scripts/ci/validate-component-css-ownership.cjs');

const OWNER_MAP = {
  scan: ['css'],
  hostSources: { templates: ['templates'], scripts: ['js'], exclude: ['js/bundle.js'] },
  indicator: { maxSizePx: 12 },
  components: [
    {
      id: 'button',
      name: 'ActionButton',
      css: ['css/button-component.css'],
      classes: ['ui-button', 'action-button'],
      macros: ['action_button'],
      factories: ['renderActionButton'],
      hostClasses: [],
      hostAttributes: [],
    },
    {
      id: 'alerts',
      name: 'Alerts',
      css: ['css/alert-components.css'],
      classes: ['small-alert'],
      hostClasses: [],
      hostAttributes: [],
    },
  ],
};

function makeRepo(t, files) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-component-css-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  for (const [relativePath, source] of Object.entries(files)) {
    const target = path.join(root, relativePath);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, source, 'utf8');
  }
  return root;
}

function check(filePath, source, map = OWNER_MAP) {
  return checker.checkStylesheet({ filePath, source, index: checker.buildIndex(map) });
}

function withHosts(hostClasses, hostAttributes = []) {
  const map = structuredClone(OWNER_MAP);
  map.components[0].hostClasses = hostClasses;
  map.components[0].hostAttributes = hostAttributes;
  return map;
}

test('a page stylesheet styling a component root, BEM part or pseudo-element is reported with its line', () => {
  const violations = check('css/page.css', [
    '.page-panel { display: grid; }',
    '.page-panel .ui-button { height: 30px; }',
    '.page-panel .action-button__icon { width: 14px; }',
    '.toolbar > .action-button--bare::after { content: ""; }',
  ].join('\n'));
  assert.deepEqual(violations.map(({ line, via, ruleId }) => [line, via, ruleId]), [
    [2, 'ui-button', 'component-class'],
    [3, 'action-button__icon', 'component-class'],
    [4, 'action-button--bare', 'component-class'],
  ]);
  assert.match(checker.formatViolation(violations[0]), /^css\/page\.css:2 styles ActionButton class \.ui-button; extend css\/button-component\.css/);
});

test('the owning stylesheet may style its component', () => {
  assert.deepEqual(check('css/button-component.css', '.ui-button--primary:hover { color: red; }\n.action-button::after { content: ""; }'), []);
});

test('a component class used only as context, inside :not() or :has(), or as a longer name is not styled', () => {
  assert.deepEqual(check('css/page.css', [
    '.ui-button .page-label { color: red; }',
    '.page-row:has(.ui-button) { gap: 4px; }',
    '.page-row:not(.action-button) { gap: 4px; }',
    '.ui-button-group { display: flex; }',
    '@keyframes ui-button { from { opacity: 0; } }',
  ].join('\n')), []);
});

test(':is() and :where() alternatives, selector lists and @media blocks are all checked', () => {
  const violations = check('css/page.css', [
    '@media (max-width: 600px) {',
    '  .a, :root :where(.page-x, .small-alert__icon) { margin: 0; }',
    '}',
    '/* .ui-button in a comment */',
    '.b :is(.page-y, .action-button) { margin: 0; }',
  ].join('\n'));
  assert.deepEqual(violations.map(({ line, component }) => [line, component]), [[2, 'alerts'], [5, 'button']]);
});

test('a component stylesheet styling another component is reported', () => {
  const violations = check('css/alert-components.css', '.small-alert__actions .ui-button { height: 24px; }');
  assert.deepEqual(violations.map(({ component, via }) => [component, via]), [['button', 'ui-button']]);
});

test('a small round ::after on a page class placed on a component element is an indicator-dot violation', () => {
  const map = withHosts(['library-mode-action'], ['data-open-loose-tracks']);
  const dot = 'content: ""; position: absolute; top: 6px; right: 6px; width: 8px; height: 8px; border-radius: 50%;';
  const violations = check('css/app-chrome.css', [
    `:root :is(.library-mode-action, .other)[data-search-results='true']::after { ${dot} }`,
    `[data-open-loose-tracks][data-search-match="true"]::before { ${dot} }`,
    `.page-status::after { ${dot} }`,
    `.library-mode-action::after { content: ""; width: 20px; height: 20px; border-radius: 50%; }`,
    `.library-mode-action::after { content: ""; width: 8px; height: 8px; border-radius: 2px; }`,
  ].join('\n'), map);
  assert.deepEqual(violations.map(({ line, ruleId, via }) => [line, ruleId, via]), [
    [1, 'indicator-dot', 'library-mode-action'],
    [2, 'indicator-dot', 'data-open-loose-tracks'],
  ]);
  assert.match(checker.formatViolation(violations[0]), /draws an indicator dot on ActionButton \(via library-mode-action\)/);
});

test('a dot drawn directly on a component class reports both the class and the indicator rule', () => {
  const violations = check('css/page.css', '.action-button.has-match::after { width: 6px; height: 6px; border-radius: 50%; }');
  assert.deepEqual(violations.map(({ ruleId }) => ruleId), ['component-class', 'indicator-dot']);
});

test('hosts are discovered from class attributes, macro class_name and factory className, and staleness fails', (t) => {
  const root = makeRepo(t, {
    'templates/page.html': [
      '<button class="action-button action-button--bare library-mode-action is-active" data-library-mode="artists"></button>',
      "{{ action_button('Close', class_name='dialog-close', presentation='bare') }}",
      '<div class="plain-panel" data-panel></div>',
    ].join('\n'),
    'js/page.js': [
      "const html = renderActionButton({ ariaLabel: 'Back', className: 'page-back' });",
      "button.className = 'ui-button ui-button--small toolbar-apply';",
      "throw new Error('the ui-button is not ready');",
    ].join('\n'),
    'js/bundle.js': "const copy = 'ui-button bundled-copy';",
    'css/page.css': '.plain-panel { color: red; }',
  });
  const map = structuredClone(OWNER_MAP);
  const hosts = checker.discoverHosts(map, root);
  assert.deepEqual([...hosts.get('button').classes].sort(), ['dialog-close', 'library-mode-action', 'page-back', 'toolbar-apply']);
  assert.deepEqual([...hosts.get('button').attributes], ['data-library-mode']);

  const stale = checker.validateRepository({ repoRoot: root, ownerMap: map });
  assert.deepEqual(stale.staleHosts.map(({ component, field }) => [component, field]), [['button', 'hostClasses'], ['button', 'hostAttributes']]);

  const synced = checker.syncHostRecords(map, hosts);
  assert.deepEqual(checker.validateRepository({ repoRoot: root, ownerMap: synced }), { violations: [], staleHosts: [] });
});

test('the checked-in owner map names existing stylesheets and unique component ids', () => {
  const map = checker.loadOwnerMap();
  const repoRoot = path.resolve(__dirname, '..', '..');
  const ids = map.components.map(({ id }) => id);
  assert.equal(new Set(ids).size, ids.length);
  for (const component of map.components) {
    assert.ok(component.classes.length, `${component.id} lists classes`);
    for (const file of [...component.css, ...component.owners]) {
      assert.ok(fs.existsSync(path.join(repoRoot, file)), `${component.id}: ${file} exists`);
    }
  }
});
