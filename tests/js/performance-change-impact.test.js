const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const repoRoot = path.resolve(__dirname, '..', '..');
const contract = JSON.parse(fs.readFileSync(
  path.join(repoRoot, 'tests', 'ci', 'performance-change-impact.json'),
  'utf8',
));
const targetContract = JSON.parse(fs.readFileSync(
  path.join(repoRoot, 'tests', 'ci', 'performance-targets.json'),
  'utf8',
));
const {
  HEAVY_GATES,
  applyPerformanceChangeImpact,
  resolveRequiredHeavyGates,
  resolveRequiredPerformanceTargets,
  validatePerformanceChangeImpact,
} = require('../../scripts/ci/performance-change-impact.cjs');

const knownTargets = targetContract.targets.map(({ name }) => name);

test('PR classifier applies changed-path performance ownership before selecting shards', () => {
  const source = fs.readFileSync(
    path.join(repoRoot, 'scripts', 'ci', 'classify-pr-review-scope.cjs'),
    'utf8',
  );
  assert.match(source, /applyPerformanceChangeImpact\(pipeline, changedPaths/);
  assert.ok(
    source.indexOf('applyPerformanceChangeImpact(pipeline, changedPaths')
      < source.indexOf('const performanceShards ='),
    'changed-path performance targets must be applied before shard selection',
  );
});

test('sensitive browse, sidebar, modal, status, and mobile changes select their focused targets', () => {
  const cases = [
    ['music_app/services/runtime_asset_versions.py', ['app-open-all-artists', 'artist-tree-scroll-navigation', 'utility-problematic-files', 'problematic-files-focused']],
    ['music_app/services/compressed_static_files.py', ['app-open-all-artists', 'artist-tree-scroll-navigation', 'utility-problematic-files', 'problematic-files-focused']],
    ['music_app/static/js/app-copy.js', ['app-open-all-artists', 'artist-tree-scroll-navigation']],
    ['music_app/services/http_compression.py', ['all-artists', 'selected-artist', 'root-album-browse', 'app-open-all-artists', 'artist-tree-scroll-navigation', 'artist-family', 'search-all-artists', 'search-browse', 'gallery-artwork-diversity', 'utility-problematic-files', 'problematic-files-focused']],
    // Every HTML document render reads the account's layout preferences.
    ['music_app/services/client_layout_preferences.py', ['app-open-all-artists', 'artist-tree-scroll-navigation', 'gallery-source-switch']],
    ['music_app/services/library_browse_postgres.py', ['all-artists', 'selected-artist', 'root-album-browse', 'app-open-all-artists', 'artist-tree-scroll-navigation', 'artist-family', 'search-all-artists', 'search-browse', 'gallery-artwork-diversity', 'utility-problematic-files', 'problematic-files-focused', 'cover-lookup', 'loose-tracks-open', 'search-during-scan']],
    ['music_app/static/js/runtime/cover-lookup-modal-and-drawer.js', ['cover-lookup']],
    ['music_app/services/cover_lookup_runtime.py', ['cover-lookup']],
    ['music_app/services/album_release_candidates.py', ['all-artists', 'selected-artist', 'root-album-browse', 'app-open-all-artists', 'artist-tree-scroll-navigation', 'artist-family', 'search-all-artists', 'search-browse', 'gallery-artwork-diversity', 'utility-problematic-files', 'problematic-files-focused']],
    ['music_app/static/js/runtime/virtual-artist-grid.js', ['all-artists', 'selected-artist', 'app-open-all-artists', 'artist-tree-scroll-navigation', 'gallery-artwork-diversity', 'gallery-source-switch']],
    ['music_app/static/js/runtime/bootstrap-init.js', ['all-artists', 'selected-artist', 'root-album-browse', 'app-open-all-artists', 'artist-tree-scroll-navigation', 'artist-family', 'search-all-artists', 'search-browse', 'gallery-artwork-diversity']],
    ['music_app/static/js/runtime/track-modal-lightbox-helpers.js', ['selected-artist', 'all-artists', 'gapless-playback', 'utility-problematic-files', 'problematic-files-focused']],
    ['music_app/static/js/runtime/status-ui-helpers.js', ['idle-memory', 'selected-artist', 'artist-tree-scroll-navigation']],
    ['music_app/static/css/mobile-layout.css', ['selected-artist', 'all-artists', 'artist-tree-scroll-navigation']],
    ['music_app/static/js/runtime/discovery-center-navigation.js', ['search-browse', 'all-artists', 'app-open-all-artists', 'artist-tree-scroll-navigation']],
    // Shared Postgres pool policy and the first-request warm-up reach every save and every browse, search and
    // Cover Look Up read.
    ['music_app/services/postgres_connections.py', ['edit-tags-split-merge', 'edit-tags-api-consecutive', 'all-artists', 'selected-artist', 'root-album-browse', 'app-open-all-artists', 'artist-tree-scroll-navigation', 'artist-family', 'search-all-artists', 'search-browse', 'utility-problematic-files', 'problematic-files-focused', 'cover-lookup']],
  ];
  for (const [changedPath, expectedTargets] of cases) {
    assert.deepEqual(resolveRequiredPerformanceTargets(contract, [changedPath]), expectedTargets, changedPath);
  }
});

test('structural save finalize and album rebuild changes select the Edit Tags post-save target', () => {
  for (const changedPath of ['music_app/services/save_tasks.py', 'music_app/services/edit_state.py']) {
    assert.ok(resolveRequiredPerformanceTargets(contract, [changedPath]).includes('edit-tags-post-edit'), changedPath);
  }
});

test('multiple sensitive changes deduplicate required targets in reviewed contract order', () => {
  assert.deepEqual(resolveRequiredPerformanceTargets(contract, [
    'music_app/static/js/runtime/status-ui-helpers.js',
    'music_app/static/js/runtime/notification-ui-helpers.js',
    'music_app/static/js/runtime/tag-editor-and-optimistic-updates.js',
  ]), [
    'idle-memory',
    'selected-artist',
    'artist-tree-scroll-navigation',
    'edit-tags-split-merge',
    'edit-tags-api-consecutive',
  ]);
});

test('focused CI automatically includes required performance targets and shards', () => {
  const result = applyPerformanceChangeImpact({
    pipelineMode: 'focused-e2e',
    focusedPerformanceTargets: ['scan-cached'],
    focusedPerformanceShards: ['scan-library'],
  }, ['music_app/static/js/runtime/virtual-artist-grid.js'], contract);
  assert.deepEqual(result.focusedPerformanceTargets, [
    'scan-cached', 'all-artists', 'selected-artist', 'app-open-all-artists', 'artist-tree-scroll-navigation',
    'gallery-artwork-diversity', 'gallery-source-switch',
  ]);
  assert.deepEqual(result.focusedPerformanceShards, [
    'synthetic-large-library', 'synthetic-production-library', 'scan-library', 'gallery-artwork-diversity',
  ]);
});

test('gallery virtualization, card retention, and artwork loading owners require NAV-036', () => {
  for (const changedPath of [
    'music_app/static/js/runtime/gallery-main-components.js',
    'music_app/static/js/runtime/gallery-main-state.js',
    'music_app/static/js/runtime/gallery-main-interactions.js',
    'music_app/static/js/runtime/gallery-card-component.js',
    'music_app/static/js/runtime/gallery-cover-preview-cache.js',
    'music_app/static/js/runtime/gallery-cover-load-scheduler.js',
    'music_app/static/js/runtime/render-markup-helpers.js',
    'music_app/static/js/runtime/virtual-artist-grid.js',
    'tests/e2e/syntheticLargeLibrary/longSessionGalleryMemory.spec.js',
    'tests/e2e/poms/galleryPage.js',
    'tests/e2e/helpers/realAppBenchmarkHelpers.js',
  ]) {
    const targets = resolveRequiredPerformanceTargets(contract, [changedPath]);
    assert.ok(targets.includes('gallery-artwork-diversity'), changedPath);
  }
});

test('full CI keeps its complete target selection unchanged', () => {
  const pipeline = {
    pipelineMode: 'full',
    focusedPerformanceTargets: [],
    focusedPerformanceShards: [],
  };
  assert.deepEqual(
    applyPerformanceChangeImpact(pipeline, ['music_app/static/js/runtime/status-ui-helpers.js'], contract),
    pipeline,
  );
});

test('change-impact contract rejects unknown targets, invalid patterns, and uncovered sensitive paths', () => {
  assert.deepEqual(validatePerformanceChangeImpact(contract, knownTargets), []);
  assert.match(validatePerformanceChangeImpact({
    ...contract,
    rules: [{ paths: ['music_app/**'], targets: ['missing-target'] }],
  }, knownTargets).join('\n'), /unknown performance target missing-target/);
  assert.match(validatePerformanceChangeImpact({
    ...contract,
    rules: [{ paths: ['../outside/**'], targets: ['selected-artist'] }],
  }, knownTargets).join('\n'), /invalid repository path pattern/);
  assert.match(validatePerformanceChangeImpact({
    ...contract,
    requiredPaths: [...contract.requiredPaths, 'music_app/static/js/runtime/unowned-sensitive.js'],
  }, knownTargets).join('\n'), /has no performance target mapping/);
});

test('Problematic Files dependencies require both real-app performance targets', () => {
  const paths = [
    'music_app/services/library_browse_postgres.py',
    'music_app/services/problematic_albums.py',
    'music_app/services/album_local_membership.py',
    'music_app/services/cover_provider_outcomes_postgres.py',
    'music_app/services/album_ratings_postgres.py',
    'music_app/routes/api_problematic_albums.py',
    'music_app/routes/api_read_asgi_routes.py',
    'music_app/routes/musicbrainz_enrichment_asgi.py',
    'music_app/services/scan_state.py',
    'music_app/services/edit_workflows.py',
    'music_app/static/js/runtime/utility-loaders-and-cover-lookup.js',
    'music_app/static/js/runtime/problematic-files-virtual-list.js',
    'music_app/static/js/runtime/problem-exclusion-mutations.js',
    'music_app/static/js/runtime/utility-list-builders.js',
    'music_app/static/js/runtime/utility-renderers-and-actions.js',
    'music_app/static/js/runtime/bootstrap-utility-event-handlers.js',
    'music_app/static/js/runtime/track-modal-lightbox-helpers.js',
    'music_app/static/css/runtime/utilities.css',
    'tests/e2e/helpers/utilityPerformanceHelpers.js',
    'tests/e2e/helpers/problematicPayloadEvidence.js',
    'tests/e2e/utilityProblematicFiles/utilityProblematicFiles.spec.js',
  ];
  for (const changedPath of paths) {
    const result = applyPerformanceChangeImpact({
      pipelineMode: 'focused-e2e', focusedPerformanceTargets: [], focusedPerformanceShards: [],
    }, [changedPath], contract);
    for (const target of ['utility-problematic-files', 'problematic-files-focused']) {
      assert.ok(result.focusedPerformanceTargets.includes(target), `${changedPath} must select ${target}`);
    }
    assert.ok(result.focusedPerformanceShards.includes('utility-problematic-files'), changedPath);
  }
});

test('agent guidance requires all PF performance layers without weakening the budget', () => {
  const guidance = fs.readFileSync(path.join(repoRoot, 'AGENTS.md'), 'utf8');
  const checks = fs.readFileSync(path.join(repoRoot, 'docs/problematic-files-regression-checks.md'), 'utf8');
  for (const target of ['utility-problematic-files', 'problematic-files-focused']) {
    assert.ok(guidance.includes(target));
    assert.ok(checks.includes(`--test ${target}`));
  }
  for (const required of ['test_problematic_physical_files_postgres.py', 'test_api_read_asgi_routes.py',
    'utility-problematic-load-diagnostics.test.js', 'problematicFilesVirtualFocus.spec.js',
    'functional-shards.json']) assert.ok(checks.includes(required), required);
  assert.match(guidance, /Utilities 500 ms target plus 200 ms\s+grace \(700 ms ceiling\); focused 1000 ms plus 200 ms grace/);
  assert.match(checks, /skipped test does not satisfy/);
});

test('backend publication and invalidation owners require family and search gates', () => {
  for (const owner of ['scan_cache_persistence.py', 'relation_projection_postgres.py', 'gallery_projection_postgres.py']) {
    const changedPath = `music_app/services/${owner}`;
    assert.ok(contract.requiredPaths.includes(changedPath), `${owner} must remain an explicit performance owner`);
    const targets = resolveRequiredPerformanceTargets(contract, [changedPath]);
    for (const target of ['artist-family', 'search-all-artists', 'search-browse']) {
      assert.ok(targets.includes(target), `${owner} must require ${target}`);
    }
  }
});

test('shared browse changes retain every search gate in focused CI', () => {
  for (const changedPath of [
    'music_app/services/library_browse_postgres.py',
    'music_app/routes/api_read_asgi_routes.py',
    'music_app/routes/web_asgi.py',
    'music_app/services/startup_bootstrap.py',
    'music_app/static/js/runtime/bootstrap-init.js',
    'music_app/static/js/runtime/response-state-helpers.js',
  ]) {
    const result = applyPerformanceChangeImpact({
      pipelineMode: 'focused-e2e',
      focusedPerformanceTargets: [],
      focusedPerformanceShards: [],
    }, [changedPath], contract);
    for (const target of ['artist-family', 'search-all-artists', 'search-browse']) {
      assert.ok(result.focusedPerformanceTargets.includes(target), `${changedPath} must require ${target}`);
    }
    assert.ok(result.focusedPerformanceShards.includes('synthetic-large-library'));
  }
});

test('cover and track reference owners require the search, Problematic Files and HTML reload gates', () => {
  for (const changedPath of [
    'music_app/services/cover_reference_boundary.py',
    'music_app/services/cover_references.py',
    'migrations/postgres/0201_backfill_cover_references.sql',
    'music_app/services/track_references.py',
    'migrations/postgres/0204_backfill_track_references.sql',
  ]) {
    assert.ok(contract.requiredPaths.includes(changedPath), `${changedPath} must remain an explicit performance owner`);
    const targets = resolveRequiredPerformanceTargets(contract, [changedPath]);
    for (const target of ['artist-family', 'search-all-artists', 'search-browse', 'utility-problematic-files',
      'problematic-files-focused', 'app-open-all-artists', 'artist-tree-scroll-navigation']) {
      assert.ok(targets.includes(target), `${changedPath} must require ${target}`);
    }
  }
});

test('save, publication and save-task changes select the write-footprint heavy gate', () => {
  for (const changedPath of contract.requiredGatePaths['write-footprint']) {
    assert.deepEqual(resolveRequiredHeavyGates(contract, [changedPath]), ['write-footprint'], changedPath);
  }
  assert.deepEqual(resolveRequiredHeavyGates(contract, ['music_app/static/js/runtime/status-ui-helpers.js']), []);
});

test('a save path that selects no write-footprint gate is rejected', () => {
  const unmapped = {
    ...contract,
    requiredGatePaths: { 'write-footprint': [...contract.requiredGatePaths['write-footprint'], 'music_app/services/new_save_path.py'] },
  };
  assert.deepEqual(validatePerformanceChangeImpact(unmapped, knownTargets), [
    'path music_app/services/new_save_path.py must select the write-footprint heavy gate',
  ]);
  const dropped = { ...contract, rules: contract.rules.filter((rule) => !(rule.gates || []).includes('write-footprint')) };
  assert.equal(
    validatePerformanceChangeImpact(dropped, knownTargets).filter((error) => error.endsWith('write-footprint heavy gate')).length,
    contract.requiredGatePaths['write-footprint'].length,
  );
});

test('rules name only known heavy gates, and need targets or gates', () => {
  const broken = { ...contract, rules: [...contract.rules, { paths: ['music_app/x.py'], gates: ['nightly'] }, { paths: ['music_app/y.py'] }] };
  const errors = validatePerformanceChangeImpact(broken, knownTargets);
  assert.ok(errors.includes('unknown heavy gate nightly'), errors.join('; '));
  assert.ok(errors.includes(`performance change-impact rule ${contract.rules.length + 1} must define targets or gates`), errors.join('; '));
});

test('the known heavy gates are the gates the workflow and the gate runner accept', () => {
  const workflow = fs.readFileSync(path.join(repoRoot, '.github', 'workflows', 'heavy-gates.yml'), 'utf8');
  const runner = fs.readFileSync(path.join(repoRoot, 'scripts', 'run-regression-gate.ps1'), 'utf8');
  const allowed = JSON.parse(workflow.match(/const allowed = (\[[^\]]*\]);/u)[1]);
  const validateSet = runner.match(/\[ValidateSet\(([^)]*)\)\]\s*\[string\]\$Gate/u)[1].split(',').map((value) => value.trim().replaceAll("'", ''));
  const withoutFocused = (gates) => gates.filter((gate) => gate !== 'focused');
  assert.deepEqual(withoutFocused(allowed), HEAVY_GATES);
  assert.deepEqual(withoutFocused(validateSet), HEAVY_GATES);
});
