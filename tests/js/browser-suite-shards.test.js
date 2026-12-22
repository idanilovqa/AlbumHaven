const assert = require('node:assert/strict');
const test = require('node:test');

const { loadContract, shardFiles, validateBrowserSuiteShards } = require('../../scripts/ci/browser-suite-shard.cjs');
const { joinShardResults } = require('../../scripts/ci/join-shard-results.cjs');

test('the approved browser suite shards own every spec file exactly once (question 41)', () => {
  const contract = loadContract();
  assert.deepEqual(validateBrowserSuiteShards(contract), []);
  assert.deepEqual(Object.fromEntries(Object.entries(contract.suites).map(([suite, { shards }]) => [suite, shards.length])), {
    components: 3, 'mobile-layout': 4, 'mobile-feedback': 4, 'phase7-admin': 2,
  });
  assert.deepEqual(shardFiles(contract, 'phase7-admin', 2), ['tests/e2e/phase7/admin-management/capabilityBoundary.spec.js']);
  assert.throws(() => shardFiles(contract, 'components', 4), /unknown browser suite shard/);
});

test('a missing, unknown or twice-owned spec file fails the shard contract', () => {
  const contract = {
    suites: {
      components: { testDir: 'tests/components', shards: [['tests/components/a.spec.js', 'tests/components/gone.spec.js'], ['tests/components/a.spec.js']] },
      'mobile-layout': { testDir: 'tests/e2e/mobile-layout', shards: [[]] },
      'mobile-feedback': { testDir: 'tests/e2e/mobile-feedback', shards: [[], []] },
    },
  };
  const listSpecFiles = (_root, testDir) => (testDir === 'tests/components' ? ['tests/components/a.spec.js', 'tests/components/b.spec.js'] : []);
  assert.deepEqual(validateBrowserSuiteShards(contract, { repoRoot: '/repo', listSpecFiles }), [
    'components: tests/components/a.spec.js is in shards 1 and 2',
    'components: tests/components/b.spec.js is in no shard',
    'components: tests/components/gone.spec.js does not exist under tests/components',
    'mobile-layout and mobile-feedback must have the same shard count',
  ]);
});

test('a sharded suite passes only when every shard passed', () => {
  assert.equal(joinShardResults(['success', 'success']), 'success');
  assert.equal(joinShardResults(['skipped', '']), 'skipped');
  assert.equal(joinShardResults(['success', 'failure']), 'failure');
  assert.equal(joinShardResults(['cancelled', 'success']), 'cancelled');
  assert.equal(joinShardResults(['failure', 'cancelled']), 'failure');
  assert.equal(joinShardResults(['success', 'skipped']), 'failure', 'a shard that did not run fails the suite');
});
