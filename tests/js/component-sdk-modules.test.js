const assert = require('node:assert/strict');
const test = require('node:test');

const { modulesFor } = require('../components/sdk');
const { loadManifest } = require('../../scripts/component-manifest.cjs');

test('a mount loads every module its modules require, bundled or not', () => {
  const { components, modules } = loadManifest();
  for (const key of Object.keys(components)) {
    const loaded = modulesFor(components[key], []);
    const missing = loaded.flatMap((file) => modules[file].requires.filter((required) => !loaded.includes(required)));
    assert.deepEqual([...new Set(missing)], [], key);
  }
  // The Log History page draws its tree with a module that is not in the bundle.
  assert.ok(modulesFor(components.Button, ['js/runtime/utility-log-history-ui.js']).includes('js/navigation-tree.js'));
});
