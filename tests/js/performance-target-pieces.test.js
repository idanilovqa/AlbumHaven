const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const { _private, PERFORMANCE_TARGETS } = require('../../scripts/run-performance-playwright.cjs');

const NAME = 'artist-tree-scroll-navigation';
const REST = 'native-response-overlap+native-scroll-stability+presentation-anchor+search-home-anchor+mobile-pinch';

test('a piece of a split target runs only its groups\' spec files and cases, under the target\'s filter', () => {
  const piece = _private.resolvePerformanceTarget(`${NAME}#${REST}`);
  const base = PERFORMANCE_TARGETS[NAME];
  assert.deepEqual(piece.piece, { target: NAME, groups: REST.split('+') });
  assert.equal(piece.aliasNames[0], `${NAME}#${REST}`);
  assert.equal(piece.reportId, base.reportId);
  assert.deepEqual(piece.casePatterns, base.split.groups.slice(1).flatMap((group) => group.cases));
  const args = _private.buildTargetRunnerArgs(piece, { browser: 'chromium', headless: true });
  assert.deepEqual(args.slice(1, 6), base.split.groups.slice(1).map((group) => `${base.specPath}/${group.specs[0]}`));
  assert.ok(args.includes(`--grep=${base.grep}`));
});

test('the first piece keeps its order and its own artifact folder', () => {
  const piece = _private.resolvePerformanceTarget(`${NAME}#back-and-scroll`);
  const args = _private.buildTargetRunnerArgs(piece, { browser: 'chromium' });
  assert.deepEqual(args.slice(1, 4), ['artistTreeDesktopBack.spec.js', 'artistTreeMobileBack.spec.js', 'artistTreeScrollNavigation.spec.js']
    .map((spec) => `${PERFORMANCE_TARGETS[NAME].specPath}/${spec}`));
  assert.notEqual(_private.resolvePerformanceTargetArtifactRoot(piece),
    _private.resolvePerformanceTargetArtifactRoot(PERFORMANCE_TARGETS[NAME]));
  // The shard runner and the workflow name a target's folder and artifacts by the plan's name, the piece's
  // '#' and '+' included, so the runner's folder must be that name.
  assert.equal(path.basename(_private.resolvePerformanceTargetArtifactRoot(piece)), `${NAME}#back-and-scroll`);
  const pair = _private.resolvePerformanceTarget(`${NAME}#${REST}`);
  assert.equal(path.basename(_private.resolvePerformanceTargetArtifactRoot(pair)), `${NAME}#${REST}`);
});

test('a piece that cuts where the target does not allow, or names no declared group, is refused', () => {
  assert.throws(() => _private.resolvePerformanceTarget(`${NAME}#native-response-overlap`), /not a declared piece/);
  assert.throws(() => _private.resolvePerformanceTarget(`${NAME}#native-scroll-stability+presentation-anchor+search-home-anchor+mobile-pinch`), /not a declared piece/);
  assert.throws(() => _private.resolvePerformanceTarget(`${NAME}#pinch`), /not a declared piece/);
  assert.throws(() => _private.resolvePerformanceTarget('cold-start#start'), /declares no split/);
});
