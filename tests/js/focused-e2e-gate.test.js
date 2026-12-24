const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { readPrGates } = require('../../scripts/ci/workflow-source.cjs');

const root = path.resolve(__dirname, '..', '..');
const validatorPath = path.join(root, 'scripts', 'ci', 'validate-focused-e2e-gate.cjs');
const workflowPath = path.join(root, '.github', 'workflows', 'pr-gates.yml');
// A focused run without performance: the performance job's lists (tests/ci/ci-waves.json) are empty.
const NO_PERFORMANCE = { e2e_performance_ci: [], e2e_performance_ci_wave3: [] };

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
});

// The performance job and its copy for wave three (tests/ci/ci-waves.json) are one family, joined by their lists.
test('the focused performance family passes when each of its definitions ran exactly its list', () => {
  const { validateFocusedE2eGate } = require(validatorPath);
  const input = (performance, copy, waveLists) => ({
    selectedFamilies: ['e2e_performance_ci'],
    waveLists,
    jobResults: {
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
  assert.match(gate, /"e2e_performance_ci_wave3": \$\{\{ needs\.review_scope\.outputs\.e2e_performance_ci_wave3_json \|\| 'null' \}\}/);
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
