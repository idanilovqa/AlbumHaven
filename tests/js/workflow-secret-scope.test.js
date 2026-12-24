const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { expandAliases } = require('../../scripts/ci/workflow-source.cjs');

// Test reports can copy the environment of the server they start (Playwright's JSON and blob reports do), and this
// public repository uploads them. So a repository secret may reach only the single step that needs it, never a
// workflow or job environment, a step that runs tests, or a file that later steps read their environment from.
const WORKFLOWS = path.join(__dirname, '..', '..', '.github', 'workflows');
const SECRET = /\$\{\{[^}]*(?:\bsecrets\b|\bgithub\.token\b)[^}]*\}\}|^\s*secrets\s*:/;
const RUNS_TESTS = /playwright\s+test|pytest|node\s+--test|npm\s+(?:run\s+)?(?:-s\s+)?test|gradlew|run-(?:playwright|performance|functional|regression|bounded)[\w-]*\.(?:cjs|ps1)|dispatch-functional/i;
const PERSISTS = /GITHUB_(?:ENV|OUTPUT)/;
// Asks the gate runner which fixtures a gate needs; it starts no test.
const LISTS_ONLY = /^.*run-regression-gate\.ps1\b.*-ListFixtureProfiles\b.*$/gm;

const indentOf = line => line.length - line.trimStart().length;

/** The workflow's lines by owner: workflow level, each job's own level, and each step. */
function scopes(source) {
  const lines = source.split(/\r?\n/).filter(line => line.trim() && !line.trimStart().startsWith('#'));
  const result = [{ kind: 'workflow', name: 'workflow level', lines: [] }];
  let inJobs = false;
  let jobIndent = null;
  let stepsIndent = null;
  let stepIndent = null;
  let job = null;
  let owner = result[0];
  for (const line of lines) {
    const indent = indentOf(line);
    if (indent === 0) {
      inJobs = /^jobs\s*:/.test(line);
      [job, stepsIndent, stepIndent] = [null, null, null];
      owner = result[0];
      if (inJobs) continue;
    } else if (inJobs) {
      jobIndent ??= indent;
      if (indent === jobIndent) {
        job = { kind: 'job', name: line.trim().replace(/:.*$/, ''), lines: [] };
        result.push(job);
        [owner, stepsIndent, stepIndent] = [job, null, null];
        continue;
      }
      if (stepsIndent === null && /^\s*steps\s*:\s*$/.test(line)) {
        stepsIndent = indent;
        continue;
      }
      if (stepsIndent !== null) {
        const item = /^\s*-\s/.test(line);
        if (item && (stepIndent === null || indent === stepIndent)) {
          stepIndent = indent;
          owner = { kind: 'step', name: `${job.name}, step ${line.trim().slice(2)}`, lines: [] };
          result.push(owner);
        } else if (indent <= stepsIndent) {
          [owner, stepsIndent, stepIndent] = [job, null, null];
        }
      }
    }
    owner.lines.push(line);
  }
  return result;
}

function violations(source) {
  return scopes(source).flatMap(({ kind, name, lines }) => {
    if (!lines.some(line => SECRET.test(line))) return [];
    if (kind !== 'step') return [`${name}: a secret is visible to every step`];
    const text = lines.join('\n');
    const variables = lines.filter(line => SECRET.test(line)).map(line => /^\s*(\w+)\s*:/.exec(line)?.[1]).filter(Boolean);
    const handsOn = line => PERSISTS.test(line)
      && (SECRET.test(line) || variables.some(variable => new RegExp(`\\b${variable}\\b`).test(line)));
    return [
      ...(RUNS_TESTS.test(text.replace(LISTS_ONLY, '')) ? [`${name}: a step that runs tests holds a secret`] : []),
      ...(lines.some(handsOn) ? [`${name}: a secret is handed to later steps`] : []),
    ];
  });
}

const workflow = ({ top = '', job = '', step = 'run: echo ready' }) => [
  'name: Sample', top, 'jobs:', '  sample:', '    runs-on: ubuntu-latest', job, '    steps:',
  '      - name: First', `        ${step}`, '      - name: Last', '        run: echo done',
].filter(Boolean).join('\n');
const USE = '${{ secrets.EXAMPLE }}';

test('every workflow gives a secret only to a single step that runs no tests', () => {
  const files = fs.readdirSync(WORKFLOWS).filter(name => /\.ya?ml$/.test(name));
  assert.ok(files.length > 0);
  // Read as GitHub runs them: a copied job's aliases (`steps: *anchor`) expanded (scripts/ci/workflow-source.cjs).
  const found = files.flatMap(name => violations(expandAliases(fs.readFileSync(path.join(WORKFLOWS, name), 'utf8')))
    .map(problem => `${name}: ${problem}`));
  assert.deepEqual(found, []);
});

test('the guard reads the real workflows: it sees their jobs, steps and secret uses', () => {
  const parsed = scopes(fs.readFileSync(path.join(WORKFLOWS, 'pr-gates.yml'), 'utf8'));
  assert.ok(parsed.filter(({ kind }) => kind === 'job').length > 10);
  assert.ok(parsed.filter(({ kind }) => kind === 'step').length > 50);
  assert.ok(parsed.some(({ kind, lines }) => kind === 'step' && lines.some(line => SECRET.test(line))));
  assert.ok(parsed.some(({ kind, lines }) => kind === 'step' && RUNS_TESTS.test(lines.join('\n'))));
});

test('a secret on one ordinary step is allowed, also when the step hands on something else', () => {
  assert.deepEqual(violations(workflow({ step: `env:\n          VALUE: ${USE}\n        run: ./fetch.sh` })), []);
  assert.deepEqual(violations(workflow({
    step: `env:\n          VALUE: ${USE}\n        run: |\n          ./fetch.sh\n          echo "ROOT=$PWD" >> "$GITHUB_ENV"`,
  })), []);
});

for (const [name, sample, expected] of [
  ['the workflow environment', { top: `env:\n  VALUE: ${USE}` }, /workflow level: .*every step/],
  ['a job environment', { job: `    env:\n      VALUE: ${USE}` }, /^sample: .*every step/],
  ['a job that inherits every secret', { job: '    secrets: inherit' }, /^sample: .*every step/],
  ['a Playwright step', { step: `env:\n          VALUE: ${USE}\n        run: npx playwright test` }, /runs tests/],
  ['a pytest step', { step: `env:\n          VALUE: ${USE}\n        run: python -m pytest` }, /runs tests/],
  ['a step that uses the run token for tests', { step: 'env:\n          VALUE: ${{ github.token }}\n        run: npm test' }, /runs tests/],
  ['the whole secrets object', { step: 'env:\n          VALUE: ${{ toJSON(secrets) }}\n        run: npm run test:js' }, /runs tests/],
  ['a step that hands it to later steps', { step: `run: echo "VALUE=${USE}" >> "$GITHUB_ENV"` }, /later steps/],
  ['a step that hands its variable to later steps',
    { step: `env:\n          VALUE: ${USE}\n        run: echo "COPY=$VALUE" >> "$GITHUB_ENV"` }, /later steps/],
  ['a step that runs a gate', { step: `env:\n          VALUE: ${USE}\n        run: ./run-regression-gate.ps1 -Gate search` }, /runs tests/],
]) {
  test(`the guard rejects a secret in ${name}`, () => {
    const found = violations(workflow(sample));
    assert.equal(found.length, 1);
    assert.match(found[0], expected);
  });
}
