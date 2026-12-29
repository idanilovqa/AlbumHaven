const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync, spawnSync } = require('node:child_process');
const {
  WORK_CLASSES,
  describeSelection,
  endpointMatches,
  interactionsForPaths,
  loadRegistry,
  readChangedPaths,
  validateInventory,
  validateSchema,
} = require('../../scripts/ci/validate-bounded-interactions.cjs');

const OWNER = 'music_app/static/js/runtime/album-track-table.js';
const KEY = `js:${OWNER}#install:event:pointermove`;
const TEST_FILE = 'tests/js/runtime/bounded-interaction-contracts.test.js';
const files = {
  [OWNER]: '',
  [TEST_FILE]: "test('BI-H01 adjacent drag stays delta-bounded at production scale', () => {});",
  'music_app/services/relations.py': '',
};
const io = {
  fileExists: file => Object.hasOwn(files, file),
  readFile: file => files[file],
};

function contractEntry(overrides = {}) {
  return {
    id: 'BI-H01-loose-track-drag',
    action: 'Drag across one adjacent Loose Tracks row',
    entrypoints: [KEY],
    owners: [OWNER],
    rules: ['BI-01', 'BI-03'],
    workClass: 'delta',
    proof: 'contract',
    cardinalities: { small: 20, production: 1000 },
    budgets: { itemsVisited: 3, domQueries: 0, domMutations: 2, outputEmissions: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
    command: `node --test --test-concurrency=1 ${TEST_FILE}`,
    testIdentity: 'BI-H01 adjacent drag stays delta-bounded at production scale',
    performanceTargets: [],
    rollback: 'Revert the selection-owner change; retain this contract.',
    ...overrides,
  };
}

function registry(interactions, extra = {}) {
  return { schemaVersion: 1, allowedWorkClasses: WORK_CLASSES, libraryScaleOperations: [], interactions, ...extra };
}

const entrypoint = (key = KEY, extra = {}) => ({ key, path: OWNER, kind: 'event', trigger: 'pointermove', ...extra });

test('accepts a minimal contract entry', () => {
  assert.deepEqual(validateSchema(registry([contractEntry()]), io), []);
});

test('accepts a static entry and rejects contract fields on it', () => {
  const entry = { id: 'static', action: 'Toggle', entrypoints: [KEY], owners: [OWNER], rules: ['BI-03'], workClass: 'constant', proof: 'static' };
  assert.deepEqual(validateSchema(registry([entry]), io), []);
  assert.match(validateSchema(registry([{ ...entry, budgets: { requests: 1 } }]), io).join('\n'), /static proof must not declare budgets/);
});

for (const [name, mutate, expected] of [
  ['duplicate ids', reg => reg.interactions.push(contractEntry()), /duplicate id/],
  ['library-size work class', reg => { reg.interactions[0].workClass = 'library-size'; }, /unsupported work class library-size/],
  ['absent owner path', reg => { reg.interactions[0].owners = ['music_app/missing.js']; }, /owner music_app\/missing\.js does not exist/],
  ['entrypoint outside owners', reg => { reg.interactions[0].entrypoints = ['js:music_app/other.js#x:event:scroll']; }, /outside its owners/],
  ['missing test identity', reg => { reg.interactions[0].testIdentity = 'BI-H01 not written yet'; }, /is not defined in/],
  ['missing test file', reg => { reg.interactions[0].command = 'node --test tests/js/missing.test.js'; }, /does not exist/],
  ['missing production cardinality', reg => { delete reg.interactions[0].cardinalities.production; }, /cardinalities/],
  ['production not larger than small', reg => { reg.interactions[0].cardinalities.production = 20; }, /production > small/],
  ['negative budget', reg => { reg.interactions[0].budgets.itemsVisited = -1; }, /nonnegative number/],
  ['unbudgeted growth metric', reg => { reg.interactions[0].growth.metric = 'requests'; }, /growth metric/],
  ['out-of-range rule', reg => { reg.interactions[0].rules = ['BI-15']; }, /BI-01\.\.BI-14/],
  ['unknown interaction key', reg => { reg.interactions[0].notes = 'x'; }, /unknown key notes/],
  ['unknown top-level key', reg => { reg.extra = true; }, /unknown top-level key extra/],
  ['unknown proof', reg => { reg.interactions[0].proof = 'manual'; }, /proof must be/],
  ['top-level allowlist', reg => { reg.allowlist = []; }, /exemption field is not allowed: \$\.allowlist/],
  ['nested waiver', reg => { reg.interactions[0].budgets.waiverUntil = 1; }, /exemption field is not allowed/],
  ['skipped contract', reg => { reg.interactions[0].skip = true; }, /exemption field is not allowed/],
  ['library-scale operation without reason', reg => { reg.libraryScaleOperations = [{ operation: 'py:music_app/services/relations.py#build' }]; }, /must give a reason/],
  ['query in endpoint', reg => { reg.interactions[0].requestOwnership = { allowed: ['/view-data?surface=home'], forbidden: [] }; }, /without query/],
  ['bare slash wildcard endpoint', reg => { reg.interactions[0].requestOwnership = { allowed: ['/home-data', '/*'], forbidden: [] }; }, /endpoint \/\* is a bare wildcard/],
  ['nested bare wildcard endpoint', reg => { reg.interactions[0].requestOwnership = { allowed: ['/*/*'], forbidden: [] }; }, /endpoint \/\*\/\* is a bare wildcard/],
  ['star endpoint', reg => { reg.interactions[0].requestOwnership = { allowed: ['*'], forbidden: [] }; }, /endpoint \* is a bare wildcard/],
  ['request-capture contract outside JavaScript', (reg) => {
    Object.assign(reg.interactions[0], { requestOwnership: { allowed: ['/home-data'], forbidden: [] }, command: 'python -m pytest tests/py/test_bounded_interaction_counter.py' });
  }, /a request-capture contract must be a JavaScript test/],
]) {
  test(`rejects ${name}`, () => {
    const candidate = registry([contractEntry()]);
    mutate(candidate);
    assert.match(validateSchema(candidate, io).join('\n'), expected);
  });
}

test('a test identity must name a real test declaration, never a substring of one', () => {
  const declared = source => validateSchema(registry([contractEntry()]), { ...io, readFile: () => source });
  const identity = 'BI-H01 adjacent drag stays delta-bounded at production scale';
  for (const source of [
    `test("${identity}", () => {});`,
    `require('node:test')('${identity}', async () => {});`,
    `it(\`${identity}\`, () => {});`,
    // A test declared in a loop matches through its template holes.
    "for (const size of ['production']) test(`BI-H01 adjacent drag stays delta-bounded at ${size} scale`, () => {});",
  ]) assert.deepEqual(declared(source), [], source);
  for (const source of [
    `test('${identity} with a longer name', () => {});`,
    `// ${identity}\ntest('another test', () => {});`,
    `const label = '${identity}';`,
    `test('BI-H01 adjacent drag', () => {}); // ${identity}`,
  ]) assert.match(declared(source).join('\n'), /is not defined in/, source);
  const python = { ...io, fileExists: () => true, readFile: () => 'def test_route_contract_at_production_size(app):\n    pass\n' };
  const pyEntry = name => registry([contractEntry({ command: 'python -m pytest tests/py/test_b.py', testIdentity: name })]);
  assert.deepEqual(validateSchema(pyEntry('test_route_contract_at_production_size'), python), []);
  assert.match(validateSchema(pyEntry('test_route_contract'), python).join('\n'), /is not defined in/);
});

test('measures names registered contract entries and only a contract may declare it', () => {
  const other = contractEntry({ id: 'other-contract', entrypoints: [`js:${OWNER}#install:event:wheel`] });
  assert.deepEqual(validateSchema(registry([contractEntry({ measures: ['other-contract'] }), other]), io), []);
  assert.match(validateSchema(registry([contractEntry({ measures: ['py:services/helper.py#helper'] })]), io).join('\n'), /measures py:services\/helper\.py#helper, which is not a registered contract/);
  assert.match(validateSchema(registry([contractEntry({ measures: [] })]), io).join('\n'), /measures must be a nonempty list/);
  const entry = { id: 'static', action: 'Toggle', entrypoints: [KEY], owners: [OWNER], rules: ['BI-03'], workClass: 'constant', proof: 'static', measures: ['x'] };
  assert.match(validateSchema(registry([entry]), io).join('\n'), /static proof must not declare measures/);
});

test('rejects unregistered, stale, and doubly registered entrypoints', () => {
  const reg = registry([contractEntry(), contractEntry({ id: 'second' })]);
  reg.interactions[1].entrypoints = [KEY, `js:${OWNER}#install:event:scroll`];
  const errors = validateInventory(reg, { entrypoints: [entrypoint(), entrypoint(`js:${OWNER}#install:event:wheel`)], hazards: [] }).join('\n');
  assert.match(errors, /registered by both BI-H01-loose-track-drag and second/);
  assert.match(errors, /stale entrypoint .*event:scroll/);
  assert.match(errors, /unregistered entrypoint .*event:wheel/);
});

test('rejected hazards fail even for a registered contract entry', () => {
  const errors = validateInventory(registry([contractEntry()]), {
    entrypoints: [entrypoint()],
    hazards: [{ entrypoint: KEY, rule: 'BI-01', operation: 'querySelectorAll', path: OWNER, line: 4, reject: true, via: [] }],
  });
  assert.deepEqual(errors, [`rejected BI-01 querySelectorAll at ${OWNER}:4 from ${KEY}`]);
});

test('a static proof with reachable hazards requires a runtime contract', () => {
  const entry = contractEntry({ proof: 'static' });
  const errors = validateInventory(registry([entry]), {
    entrypoints: [entrypoint()],
    hazards: [{ entrypoint: KEY, rule: 'BI-01', operation: 'forEach', path: OWNER, line: 9, reject: false, via: ['sync'] }],
  });
  assert.match(errors.join('\n'), /1 reachable hazard\(s\) need a runtime contract \(forEach at .*:9\)/);
});

test('only hot-path hazards require a contract; a hazard without the mark always counts', () => {
  const entry = contractEntry({ proof: 'static' });
  const hazard = { entrypoint: KEY, rule: 'BI-01', operation: 'forEach', path: OWNER, line: 9, reject: false, via: ['sync'] };
  const errorsFor = extra => validateInventory(registry([entry]), { entrypoints: [entrypoint()], hazards: [{ ...hazard, ...extra }] });
  assert.deepEqual(errorsFor({ hot: false }), []);
  assert.match(errorsFor({ hot: true }).join('\n'), /1 reachable hazard\(s\) need a runtime contract/);
  // Python routes and background entrypoints report hazards without the mark.
  assert.match(errorsFor({}).join('\n'), /1 reachable hazard\(s\) need a runtime contract/);
});

test('a one-shot entrypoint still fails route ownership, request ownership, and dynamic targets', () => {
  const click = `js:${OWNER}#install:event:click`;
  const request = `js:${OWNER}#install:request:fetch`;
  const entry = {
    id: 'one-shot', action: 'Open Home', entrypoints: [click, request], owners: [OWNER], rules: ['BI-03'], workClass: 'constant', proof: 'static',
    requestOwnership: { allowed: ['/home-data'], forbidden: ['/view-data'] },
  };
  const discovery = target => ({
    entrypoints: [
      entrypoint(click, { trigger: 'click', hot: false }),
      entrypoint(request, { kind: 'request', trigger: 'fetch', hot: false, targets: [{ target, line: 3 }] }),
    ],
    hazards: [{
      entrypoint: `js:${OWNER}#install:route:route-owner:/view-data?surface=home`, rule: 'BI-04', operation: 'route-owner:/view-data?surface=home',
      path: OWNER, line: 3, reject: true, hot: true, via: [],
    }],
  });
  const errors = validateInventory(registry([entry]), discovery('/view-data?surface=home')).join('\n');
  assert.match(errors, /rejected BI-04 route-owner:\/view-data\?surface=home/);
  assert.match(errors, /request target \/view-data is not an allowed endpoint/);
  assert.match(validateInventory(registry([entry]), discovery(null)).join('\n'), /needs a request-capture contract/);
});

test('a contract covers hazards in helper files without listing them as owners', () => {
  const errors = validateInventory(registry([contractEntry()]), {
    entrypoints: [entrypoint()],
    hazards: [{ entrypoint: KEY, rule: 'BI-01', operation: 'forEach', path: 'music_app/static/js/runtime/helpers.js', line: 2, reject: false, via: ['scan'] }],
  });
  assert.deepEqual(errors, []);
});

test('a change to a file hosting a reachable hazard selects the contract', () => {
  const helper = 'music_app/static/js/runtime/helpers.js';
  const discovery = { hazards: [{ entrypoint: KEY, path: helper }] };
  const reg = registry([contractEntry()]);
  assert.deepEqual(interactionsForPaths(reg, [helper], discovery), ['BI-H01-loose-track-drag']);
  assert.deepEqual(interactionsForPaths(reg, [helper]), []);
  assert.deepEqual(interactionsForPaths(reg, ['music_app/static/js/runtime/other.js'], discovery), []);
});

test('bare wildcards are recognized by segment, not by containing a star', () => {
  const { isBareWildcard } = require('../../scripts/ci/validate-bounded-interactions.cjs');
  assert.deepEqual(['/*', '*', '/*/*', '/**'].map(isBareWildcard), [true, true, true, true]);
  assert.deepEqual(['/', '/albums/*', '/utilities/save-task/*'].map(isBareWildcard), [false, false, false]);
});

test('request ownership allows declared endpoints and rejects others', () => {
  const requestKey = `js:${OWNER}#openHome:request:fetch`;
  const entry = {
    id: 'home', action: 'Open Home', entrypoints: [requestKey], owners: [OWNER], rules: ['BI-13'], workClass: 'page', proof: 'static',
    requestOwnership: { allowed: ['/home-data'], forbidden: ['/view-data'] },
  };
  const request = target => ({ key: requestKey, path: OWNER, kind: 'request', trigger: 'fetch', line: 3, targets: [{ target, line: 3 }] });
  assert.deepEqual(validateInventory(registry([entry]), { entrypoints: [request('/home-data?omit_sidebar=1')], hazards: [] }), []);
  assert.match(validateInventory(registry([entry]), { entrypoints: [request('/view-data')], hazards: [] }).join('\n'), /not an allowed endpoint/);
  assert.match(validateInventory(registry([entry]), { entrypoints: [request(null)], hazards: [] }).join('\n'), /needs a request-capture contract/);
});

test('endpoint patterns match one path segment per wildcard', () => {
  assert.equal(endpointMatches('/utilities/save-task/${}', '/utilities/save-task/*'), true);
  assert.equal(endpointMatches('/utilities/save-task/1/cancel', '/utilities/save-task/*'), false);
});

test('changed owners select contract interactions only', () => {
  const reg = registry([contractEntry(), { ...contractEntry({ id: 'static', proof: 'static' }) }]);
  assert.deepEqual(interactionsForPaths(reg, [OWNER, 'README.md']), ['BI-H01-loose-track-drag']);
});

test('the checked-in registry satisfies the schema', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const root = path.resolve(__dirname, '..', '..');
  const errors = validateSchema(loadRegistry(root), {
    fileExists: file => fs.existsSync(path.join(root, file)),
    readFile: file => fs.readFileSync(path.join(root, file), 'utf8'),
  });
  assert.deepEqual(errors, []);
});

test('sync registers new entrypoints, drops stale ones, and keeps reviewed fields', () => {
  const { syncRegistry } = require('../../scripts/ci/bounded-interaction-registry-sync.cjs');
  const reviewed = contractEntry({ id: 'js:runtime/album-track-table.js#install', requestOwnership: { allowed: ['/home-data'], forbidden: ['/view-data'] } });
  reviewed.entrypoints = [KEY, `js:${OWNER}#install:event:stale`];
  const discovered = [
    { key: KEY, language: 'javascript', path: OWNER, owner: 'install', kind: 'event', trigger: 'pointermove' },
    { key: `js:${OWNER}#install:request:fetch`, language: 'javascript', path: OWNER, owner: 'install', kind: 'request', trigger: 'fetch', targets: [{ target: '/view-data', line: 9 }] },
    { key: `js:${OWNER}#openMenu:event:click`, language: 'javascript', path: OWNER, owner: 'openMenu', kind: 'event', trigger: 'click' },
  ];
  const { registry: synced, added, removed } = syncRegistry(registry([reviewed]), discovered);
  assert.deepEqual(removed, [`js:${OWNER}#install:event:stale`]);
  assert.deepEqual(added, [`js:${OWNER}#install:request:fetch`, `js:${OWNER}#openMenu:event:click`]);
  const [install, installRequest, openMenu] = synced.interactions;
  // A contract never absorbs an entrypoint its budgets did not measure.
  assert.deepEqual(install.entrypoints, [KEY]);
  assert.deepEqual(install.requestOwnership, { allowed: ['/home-data'], forbidden: ['/view-data'] });
  assert.equal(install.proof, 'contract');
  assert.deepEqual([installRequest.id, installRequest.proof, installRequest.entrypoints], [
    'js:runtime/album-track-table.js#install#2', 'static', [`js:${OWNER}#install:request:fetch`],
  ]);
  assert.deepEqual(installRequest.requestOwnership, { allowed: [], forbidden: [] });
  assert.deepEqual([openMenu.id, openMenu.proof, openMenu.workClass], ['js:runtime/album-track-table.js#openMenu', 'static', 'constant']);
});

test('sync never grants endpoints, so a synced request fails validation until its owner is reviewed', () => {
  const { syncRegistry } = require('../../scripts/ci/bounded-interaction-registry-sync.cjs');
  const requestKey = `js:${OWNER}#openHome:request:fetch`;
  const request = { key: requestKey, language: 'javascript', path: OWNER, owner: 'openHome', kind: 'request', trigger: 'fetch', line: 3, targets: [{ target: '/home-data', line: 3 }] };
  const { registry: synced } = syncRegistry(registry([]), [request]);
  assert.deepEqual(synced.interactions[0].requestOwnership, { allowed: [], forbidden: [] });
  assert.match(validateInventory(synced, { entrypoints: [request], hazards: [] }).join('\n'), /needs requestOwnership\.allowed/);
});

test('sync adds a reviewable empty endpoint list when a request joins a static entry', () => {
  const { syncRegistry } = require('../../scripts/ci/bounded-interaction-registry-sync.cjs');
  const id = 'js:runtime/album-track-table.js#openHome';
  const click = { key: `js:${OWNER}#openHome:event:click`, language: 'javascript', path: OWNER, owner: 'openHome', kind: 'event', trigger: 'click' };
  const request = { key: `js:${OWNER}#openHome:request:fetch`, language: 'javascript', path: OWNER, owner: 'openHome', kind: 'request', trigger: 'fetch', targets: [{ target: '/home-data', line: 3 }] };
  const existing = { id, action: 'Open Home', entrypoints: [click.key], owners: [OWNER], rules: ['BI-03'], workClass: 'constant', proof: 'static' };
  const { registry: synced } = syncRegistry(registry([existing]), [click, request]);
  assert.deepEqual(synced.interactions.map(entry => [entry.id, entry.entrypoints, entry.requestOwnership]), [
    [id, [click.key, request.key], { allowed: [], forbidden: [] }],
  ]);
});

test('a navigation entrypoint needs a request-capture contract with alreadyShown, and only navigation declares it', () => {
  const navigating = { entrypoints: [entrypoint(KEY, { navigation: true })], hazards: [] };
  const requestCapture = contractEntry({ requestOwnership: { allowed: ['/view-data'], forbidden: [] } });
  assert.match(validateInventory(registry([contractEntry()]), navigating).join('\n'),
    /^BI-H01-loose-track-drag: navigation entrypoint .*event:pointermove needs a request-capture contract with alreadyShown: /);
  assert.match(validateInventory(registry([requestCapture]), navigating).join('\n'), /needs a request-capture contract with alreadyShown/);
  assert.deepEqual(validateInventory(registry([{ ...requestCapture, alreadyShown: true }]), navigating), []);
  assert.deepEqual(validateInventory(registry([{ ...requestCapture, alreadyShown: true }]), { entrypoints: [entrypoint()], hazards: [] }),
    ['BI-H01-loose-track-drag: alreadyShown is declared but no entrypoint navigates']);
});

// A source file passed in place of the list was read as paths: it selected nothing, and the run looked like a proof.
function changedPathsRepository(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'changed-paths-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const git = (...args) => execFileSync('git', ['-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid', ...args], { cwd: root, encoding: 'utf8' });
  const write = (name, body) => fs.writeFileSync(path.join(root, name), body);
  git('init', '-q');
  for (const name of ['kept.js', 'gone.js', 'removed.js']) write(name, `// ${name}\n`);
  write('.gitignore', 'ignored.js\n');
  git('add', '.');
  git('commit', '-qm', 'main');
  git('update-ref', 'refs/remotes/origin/main', 'HEAD');
  git('rm', '-q', 'gone.js');
  git('commit', '-qm', 'branch');
  fs.rmSync(path.join(root, 'removed.js'));
  write('new.js', '');
  write('ignored.js', '');
  return (body) => {
    const list = path.join(os.tmpdir(), `${path.basename(root)}.txt`);
    t.after(() => fs.rmSync(list, { force: true }));
    fs.writeFileSync(list, body);
    return readChangedPaths(list, root);
  };
}

test('--changed-paths reads a list of paths git knows: tracked, deleted on the branch or in the worktree, and new', (t) => {
  const read = changedPathsRepository(t);
  assert.deepEqual(read('kept.js\r\n\r\ngone.js\n./removed.js\nnew.js\n'), ['kept.js', 'gone.js', 'removed.js', 'new.js']);
});

test('--changed-paths refuses a file that is not such a list', (t) => {
  const read = changedPathsRepository(t);
  assert.throws(() => read("const fs = require('node:fs');\n"), /line 1 is not a path git knows: const fs = require/);
  assert.throws(() => read('kept.js\nignored.js\n'), /line 2 is not a path git knows: ignored\.js/);
  assert.throws(() => read('\n \n'), /names no path/);
  assert.throws(() => readChangedPaths(undefined), /--changed-paths needs a file listing the changed paths, one per line/);
});

test('both guard commands refuse a source file passed as the list', () => {
  const repo = path.resolve(__dirname, '../..');
  for (const script of ['scripts/run-bounded-interactions.cjs', 'scripts/ci/validate-bounded-interactions.cjs']) {
    const run = spawnSync(process.execPath, [script, '--changed-paths', 'scripts/run-bounded-interactions.cjs'], { cwd: repo, encoding: 'utf8' });
    assert.equal(run.status, 1, script);
    assert.match(run.stderr, /line 1 is not a path git knows/, script);
  }
});

const SQL_LIMIT = 'SQL text kept in a class attribute, or returned by a method, is not followed to the modules that run it; nor is a JavaScript callback stored for later.';

test('each changed path says which contracts it selected, or why it selected none', () => {
  const entry = (id, proof, owner) => ({ id, proof, owners: [owner], entrypoints: [`js:${owner}#${id}`] });
  const reg = { interactions: [entry('drag', 'contract', 'a.js'), entry('click', 'static', 'a.js'), entry('open', 'static', 'b.js')] };
  const discovery = { hazards: [
    { entrypoint: 'js:a.js#drag', path: 'helper.js' },
    { entrypoint: 'js:b.js#open', path: 'one-shot.js' },
  ] };
  assert.equal(describeSelection(reg, ['a.js', 'helper.js', 'b.js', 'one-shot.js', 'README.md'], discovery), [
    'changed paths read: 5; contracts selected: 1',
    'a.js: drag',
    'helper.js: drag',
    'b.js: has registry entries, all proven statically (open)',
    'one-shot.js: has registry entries, all proven statically (open)',
    'README.md: no registry entry',
    SQL_LIMIT,
    '',
  ].join('\n'));
  assert.equal(describeSelection(reg, ['README.md'], discovery), `changed paths read: 1; contracts selected: 0\nREADME.md: no registry entry\n${SQL_LIMIT}\n`);
});

test('a file whose SQL text another module runs selects the contracts that reach it, and names those modules', () => {
  const entry = (id, proof, owner) => ({ id, proof, owners: [owner], entrypoints: [`py:${owner}#${id}`] });
  const reg = { interactions: [entry('save', 'contract', 'saver.py'), entry('refresh', 'static', 'links.py'), entry('count', 'static', 'counter.py')] };
  const discovery = { hazards: [], sqlText: {
    'links.py': { runners: ['relations.py'], entrypoints: ['py:saver.py#save'] },
    'counts.py': { runners: ['counter.py'], entrypoints: ['py:counter.py#count'] },
    'unused.py': { runners: ['tool.py'], entrypoints: [] },
  } };
  assert.deepEqual(interactionsForPaths(reg, ['links.py'], discovery), ['save']);
  assert.equal(describeSelection(reg, ['links.py', 'counts.py', 'unused.py'], discovery), [
    'changed paths read: 3; contracts selected: 1',
    'links.py: save; its SQL text is run by relations.py',
    'counts.py: has registry entries, all proven statically (count); its SQL text is run by counter.py',
    'unused.py: no registry entry; its SQL text is run by tool.py',
    SQL_LIMIT,
    '',
  ].join('\n'));
});

test('contracts that reach a changed file without being selected are named, so a green run is not read as covering them', () => {
  const entry = (id, proof = 'contract') => ({ id, proof, owners: [`${id}.py`], entrypoints: [`py:${id}.py#run`] });
  const reg = { interactions: [entry('save'), entry('combine'), entry('page'), entry('watch', 'static')] };
  const reached = ['save', 'combine', 'watch'].reduce((all, id) => ({ ...all, [`py:${id}.py#run`]: [`${id}.py`, 'shared.py'] }), {});
  const discovery = { hazards: [{ path: 'shared.py', entrypoint: 'py:save.py#run' }], reached };
  assert.deepEqual(interactionsForPaths(reg, ['shared.py'], discovery), ['save'], 'reach alone selects nothing');
  assert.match(describeSelection(reg, ['shared.py'], discovery), /^NOT RUN: 1 more contract reaches a changed file .*: combine$/m);
  assert.doesNotMatch(describeSelection(reg, ['shared.py', 'combine.py'], discovery), /NOT RUN/);
});
