const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { readPrGates } = require('../../scripts/ci/workflow-source.cjs');

const root = path.resolve(__dirname, '..', '..');
const validatorPath = path.join(root, 'scripts', 'ci', 'validate-focused-e2e-gate.cjs');
const workflowPath = path.join(root, '.github', 'workflows', 'pr-gates.yml');
// The lists of the split jobs the gate reads (tests/ci/ci-waves.json) in a focused functional run without performance:
// the functional jobs in the original's wave, the performance lists empty, Python and phone units as planned though
// their jobs do not run here.
const NO_PERFORMANCE = {
  e2e_performance_ci: [], e2e_performance_ci_wave3: [],
  e2e_functional: [{ name: 'functional-job-1', lanes: ['a'] }], e2e_functional_wave2: [],
  test_python: [6], test_python_wave2: [1, 2, 3, 4, 5, 7, 8, 9, 10],
  e2e_mobile: ['1', '2', '3'], e2e_mobile_wave2: [],
};
// Every copy of a job the focused gate requires skipped is skipped too.
const SKIPPED_COPIES = { test_python_wave2: 'skipped', e2e_mobile_wave2: 'skipped', e2e_functional_wave2: 'skipped' };

test('focused gate validator accepts only successful selected job families', () => {
  assert.equal(fs.existsSync(validatorPath), true, 'focused E2E gate validator must exist');
  const { validateFocusedE2eGate } = require(validatorPath);
  assert.deepEqual(validateFocusedE2eGate({
    selectedFamilies: ['e2e_functional'],
    jobResults: {
      review_scope: 'success',
      review_prerequisites: 'success',
      pr_agent_review: 'skipped',
      codex_review: 'skipped',
      test_js: 'skipped',
      test_components: 'skipped',
      test_node_windows: 'skipped',
      test_python: 'skipped',
      e2e_production_parity: 'skipped',
      e2e_mobile: 'skipped',
      e2e_functional: 'success',
      e2e_phase7_auth: 'skipped',
      e2e_phase7_admin: 'skipped',
      e2e_performance_ci: 'skipped',
      e2e_performance_ci_wave3: 'skipped',
      ...SKIPPED_COPIES,
    },
    waveLists: NO_PERFORMANCE,
  }), {
    authoritative: false,
    conclusion: 'success',
    errors: [],
  });
});

test('focused gate fails closed for absent targets, failed targets, and unselected jobs that ran', () => {
  const { validateFocusedE2eGate } = require(validatorPath);
  assert.equal(validateFocusedE2eGate({ selectedFamilies: [], jobResults: {} }).conclusion, 'failure');
  const valid = {
    selectedFamilies: ['e2e_functional'],
    jobResults: {
      review_scope: 'success',
      review_prerequisites: 'success',
      pr_agent_review: 'skipped',
      codex_review: 'skipped',
      test_js: 'skipped',
      test_components: 'skipped',
      test_node_windows: 'skipped',
      test_python: 'skipped',
      e2e_production_parity: 'skipped',
      e2e_mobile: 'skipped',
      e2e_functional: 'success',
      e2e_phase7_auth: 'skipped',
      e2e_phase7_admin: 'skipped',
      e2e_performance_ci: 'skipped',
      e2e_performance_ci_wave3: 'skipped',
      ...SKIPPED_COPIES,
    },
    waveLists: NO_PERFORMANCE,
  };
  for (const result of [undefined, 'failure', 'cancelled', 'skipped']) {
    assert.equal(validateFocusedE2eGate({ ...valid, jobResults: { ...valid.jobResults, review_prerequisites: result } }).conclusion, 'failure');
  }
  assert.equal(validateFocusedE2eGate({
    ...valid,
    jobResults: { ...valid.jobResults, e2e_functional: 'failure' },
  }).conclusion, 'failure');
  assert.equal(validateFocusedE2eGate({
    ...valid,
    jobResults: { ...valid.jobResults, e2e_phase7_auth: 'success' },
  }).conclusion, 'failure');
  assert.equal(validateFocusedE2eGate({
    ...valid,
    jobResults: { ...valid.jobResults, codex_review: 'success' },
  }).conclusion, 'failure');
  assert.equal(validateFocusedE2eGate({
    ...valid,
    jobResults: { ...valid.jobResults, test_python: 'success' },
  }).conclusion, 'failure');
  // A copy of a job the focused run skips that ran anyway is red, and so is a functional copy that ran without units.
  for (const copy of ['test_python_wave2', 'e2e_mobile_wave2', 'e2e_functional_wave2']) {
    assert.equal(validateFocusedE2eGate({ ...valid, jobResults: { ...valid.jobResults, [copy]: 'success' } }).conclusion, 'failure', copy);
  }
  // Functional units planned in the copy's wave need the copy to succeed too.
  const split = { ...valid, waveLists: { ...NO_PERFORMANCE, e2e_functional_wave2: [{ name: 'functional-job-2', lanes: ['b'] }] } };
  assert.equal(validateFocusedE2eGate({ ...split, jobResults: { ...split.jobResults, e2e_functional_wave2: 'success' } }).conclusion, 'success');
  for (const result of ['skipped', 'cancelled', 'failure']) {
    assert.equal(validateFocusedE2eGate({ ...split, jobResults: { ...split.jobResults, e2e_functional_wave2: result } }).conclusion, 'failure', result);
  }
  // Lists the gate was not handed are red.
  const { e2e_mobile_wave2: _dropped, ...withoutMobileCopy } = NO_PERFORMANCE;
  assert.equal(validateFocusedE2eGate({ ...valid, waveLists: withoutMobileCopy }).conclusion, 'failure');
});

// The performance job and its copy for wave three (tests/ci/ci-waves.json) are one family, joined by their lists.
test('the focused performance family passes when each of its definitions ran exactly its list', () => {
  const { validateFocusedE2eGate } = require(validatorPath);
  const input = (performance, copy, waveLists) => ({
    selectedFamilies: ['e2e_performance_ci'],
    waveLists: waveLists && { ...NO_PERFORMANCE, ...waveLists },
    jobResults: {
      ...SKIPPED_COPIES,
      review_scope: 'success', review_prerequisites: 'success', pr_agent_review: 'skipped', codex_review: 'skipped',
      test_js: 'skipped', test_components: 'skipped', test_node_windows: 'skipped', test_python: 'skipped',
      e2e_production_parity: 'skipped', e2e_mobile: 'skipped', e2e_functional: 'skipped',
      e2e_phase7_auth: 'skipped', e2e_phase7_admin: 'skipped',
      e2e_performance_ci: performance, e2e_performance_ci_wave3: copy,
    },
  });
  const both = { e2e_performance_ci: ['scan-library'], e2e_performance_ci_wave3: ['playback-media'] };
  const original = { e2e_performance_ci: ['scan-library'], e2e_performance_ci_wave3: [] };
  const conclusion = (...args) => validateFocusedE2eGate(input(...args)).conclusion;
  assert.equal(conclusion('success', 'success', both), 'success');
  assert.equal(conclusion('success', 'skipped', original), 'success');
  // A planned copy that did not run, a copy that ran without a list, a failure, or lists the gate was not handed.
  for (const copy of ['skipped', 'cancelled', 'failure']) assert.equal(conclusion('success', copy, both), 'failure', copy);
  assert.equal(conclusion('success', 'success', original), 'failure');
  assert.equal(conclusion('success', 'success', undefined), 'failure');
  // Not selected: both skipped, whatever the lists.
  assert.equal(validateFocusedE2eGate({ ...input('skipped', 'skipped', both), selectedFamilies: ['e2e_functional'],
    jobResults: { ...input('skipped', 'skipped', both).jobResults, e2e_functional: 'success' } }).conclusion, 'success');
  const workflow = readPrGates();
  const gate = workflow.slice(workflow.indexOf('  focused_e2e_gate:'), workflow.indexOf('  start_wave_two:'));
  assert.match(gate, /^      - e2e_performance_ci_wave3$/m);
  assert.match(gate, /e2e_performance_ci_wave3 = \$env:PERFORMANCE_WAVE3_RESULT/);
  // The gate needs every definition whose lists it reads, takes each one's result, and is handed each one's list.
  const ciWaves = require('../../scripts/ci/ci-waves.cjs');
  for (const definition of Object.keys(NO_PERFORMANCE)) {
    assert.match(gate, new RegExp(`^      - ${definition}\\r?$`, 'm'), definition);
    assert.match(gate, new RegExp(`^ {14}${definition} = \\$env:\\w+_RESULT\\r?$`, 'm'), definition);
    assert.ok(gate.includes(`"${definition}": \${{ needs.review_scope.outputs.${ciWaves.listOutput(definition)} || 'null' }}`), definition);
  }
  assert.match(gate, /waveLists = \$env:WAVE_LISTS_JSON \| ConvertFrom-Json/);
});

test('workflow keeps focused verification non-authoritative and leaves promotion to an authenticated operator', () => {
  const workflow = readPrGates();
  assert.match(workflow, /focused_e2e_gate:\s*\r?\n\s+name: Focused E2E Verification/);
  const focusedGate = workflow.slice(
    workflow.indexOf('  focused_e2e_gate:'),
    workflow.indexOf('  cloud_verification_gate:'),
  );
  assert.match(focusedGate, /validate-focused-e2e-gate\.cjs/);
  assert.match(focusedGate, /authenticated release operator/);
  assert.doesNotMatch(focusedGate, /issues:\s+write/);
  assert.doesNotMatch(focusedGate, /pull-requests:\s+write/);
  assert.doesNotMatch(focusedGate, /setLabels|pulls\.update|createWorkflowDispatch/);
  assert.doesNotMatch(focusedGate, /album-haven-reviewed-head/);

  const fullGate = workflow.slice(workflow.indexOf('  cloud_verification_gate:'));
  assert.match(fullGate, /if: \$\{\{ !cancelled\(\) && needs\.review_scope\.result != 'skipped' \}\}/);
  assert.match(fullGate, /PIPELINE_MODE: \$\{\{ needs\.review_scope\.outputs\.pipeline_mode \}\}/);
  assert.match(fullGate, /album-haven-reviewed-head/);
});
