const test = require('node:test');
const assert = require('node:assert/strict');
const childProcess = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const repoRoot = path.resolve(__dirname, '..', '..');
const HOOK_PATH = path.join(repoRoot, 'scripts', 'hooks', 'component-css-ownership-hook.cjs');

const OWNER_MAP = {
  scan: ['music_app/static/css'],
  components: [
    {
      id: 'button',
      name: 'Button / ActionButton',
      css: ['music_app/static/css/button-component.css'],
      classes: ['ui-button', 'action-button'],
      hostClasses: ['library-mode-action'],
      hostAttributes: [],
    },
  ],
};

const PAGE_CSS = [
  '.page-panel { display: grid; }',
  '.page-panel .ui-button { height: 30px; margin: 0; }',
  '',
].join('\n');

function makeRepo(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-css-hook-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const write = (relative, text) => {
    fs.mkdirSync(path.dirname(path.join(root, relative)), { recursive: true });
    fs.writeFileSync(path.join(root, relative), text, 'utf8');
  };
  write('tests/ci/component-css-owners.json', JSON.stringify(OWNER_MAP));
  write('music_app/static/css/page.css', PAGE_CSS);
  write('music_app/static/css/button-component.css', '.ui-button { height: 34px; }\n');
  return root;
}

function runHook(payload) {
  const result = childProcess.spawnSync(process.execPath, [HOOK_PATH], { input: JSON.stringify(payload), encoding: 'utf8' });
  return { status: result.status, stderr: result.stderr };
}

const css = (root, name) => path.join(root, 'music_app', 'static', 'css', name);

test('an Edit adding a component selector to a page stylesheet is blocked with the owning file named', (t) => {
  const root = makeRepo(t);
  const result = runHook({
    tool_name: 'Edit',
    cwd: root,
    tool_input: { file_path: css(root, 'page.css'), old_string: '.page-panel { display: grid; }', new_string: '.page-panel { display: grid; }\n.toolbar .action-button--bare { width: 40px; }' },
  });
  assert.equal(result.status, 2);
  assert.match(result.stderr, /music_app\/static\/css\/page\.css:2 styles Button \/ ActionButton \(\.action-button--bare\)/);
  assert.match(result.stderr, /Owning file: music_app\/static\/css\/button-component\.css/);
  assert.match(result.stderr, /Extend the owning component instead/);
});

test('a Write drawing an indicator dot on a host class of a component is blocked', (t) => {
  const root = makeRepo(t);
  const result = runHook({
    tool_name: 'Write',
    cwd: root,
    tool_input: {
      file_path: css(root, 'chrome.css'),
      content: '.library-mode-action[data-search]::after { content: ""; width: 6px; height: 6px; border-radius: 50%; }\n',
    },
  });
  assert.equal(result.status, 2);
  assert.match(result.stderr, /draws an indicator dot on Button \/ ActionButton \(through \.library-mode-action\)/);
});

test('editing the owner file, deleting or shrinking an existing violation, and unrelated edits pass', (t) => {
  const root = makeRepo(t);
  const cases = [
    { tool_name: 'Edit', tool_input: { file_path: css(root, 'button-component.css'), old_string: 'height: 34px;', new_string: 'height: 34px; } .ui-button--tall { height: 40px;' } },
    { tool_name: 'Edit', tool_input: { file_path: css(root, 'page.css'), old_string: '.page-panel .ui-button { height: 30px; margin: 0; }', new_string: '' } },
    { tool_name: 'Edit', tool_input: { file_path: css(root, 'page.css'), old_string: ' margin: 0;', new_string: '' } },
    { tool_name: 'Edit', tool_input: { file_path: css(root, 'page.css'), old_string: 'display: grid;', new_string: 'display: flex;' } },
    { tool_name: 'Write', tool_input: { file_path: path.join(root, 'notes.md'), content: '.ui-button { color: red; }' } },
    { tool_name: 'Write', tool_input: { file_path: path.join(root, 'tests', 'fixture.css'), content: '.ui-button { color: red; }' } },
    { tool_name: 'Read', tool_input: { file_path: css(root, 'page.css') } },
  ];
  for (const payload of cases) {
    const result = runHook({ cwd: root, ...payload });
    assert.equal(result.status, 0, `${payload.tool_name} ${payload.tool_input.file_path}: ${result.stderr}`);
  }
});

test('a changed declaration in an existing violating rule and a MultiEdit that adds one are blocked', (t) => {
  const root = makeRepo(t);
  const grown = runHook({
    tool_name: 'Edit',
    cwd: root,
    tool_input: { file_path: css(root, 'page.css'), old_string: 'height: 30px;', new_string: 'height: 44px;' },
  });
  assert.equal(grown.status, 2);
  const multi = runHook({
    tool_name: 'MultiEdit',
    cwd: root,
    tool_input: {
      file_path: css(root, 'page.css'),
      edits: [
        { old_string: '.page-panel { display: grid; }', new_string: '.page-panel { display: flex; }' },
        { old_string: 'display: flex; }', new_string: 'display: flex; }\n.page-panel .ui-button__content { gap: 2px; }' },
      ],
    },
  });
  assert.equal(multi.status, 2);
});

test('the checked-in settings register the hook for Edit, Write and MultiEdit', () => {
  const settings = JSON.parse(fs.readFileSync(path.join(repoRoot, '.claude', 'settings.json'), 'utf8'));
  const entries = settings.hooks.PreToolUse.filter((entry) => entry.hooks.some((hook) => hook.command.includes('scripts/hooks/component-css-ownership-hook.cjs')));
  assert.equal(entries.length, 1);
  assert.deepEqual(entries[0].matcher.split('|').sort(), ['Edit', 'MultiEdit', 'Write']);
});
