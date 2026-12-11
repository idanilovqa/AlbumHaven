#!/usr/bin/env node
'use strict';

// Reuses a PR Gates job's earlier success when nothing it depends on changed (P9-CI-046(b),
// owner-approved). A job's key hashes
//   - every tracked file of its declared inputs (scripts/ci/job-reuse-inputs.json),
//   - its own block of the workflow and the workflow's shared env, so a change to its steps,
//     setup actions, runner label or matrix never reuses,
//   - the runner image (ImageOS, ImageVersion, RUNNER_ARCH), read on the runner itself,
//   - the job's variant (its matrix shard).
// Only a job whose every step succeeded saves its key (`record`, then actions/cache/save), with the
// evidence files it uploads. A later job with the same key restores that evidence, uploads it as
// its own and skips its work, so a failed or cancelled job is never reused and the run still
// reports a complete set. Each reuse uploads a job-reuse-* record that the Cloud Verification Gate
// lists with the run it came from (`summary`).
//
// A job's exclusions are proven at run time: with `audit` set, the job records every repository
// path it read (Python: tests/py/job_reuse_audit.py) and `audit` fails it when one is excluded.
//
//   node scripts/ci/job-reuse.cjs key --job test_python --variant 1/5        # key=<...>
//   node scripts/ci/job-reuse.cjs record --job test_python --variant 1/5 --key <key> --out <file>
//   node scripts/ci/job-reuse.cjs audit --job test_python --reads <file>
//   node scripts/ci/job-reuse.cjs summary --dir <downloaded job-reuse-* artifacts>

const { execFileSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const repoRoot = path.resolve(__dirname, '..', '..');
const INPUTS_PATH = path.join(__dirname, 'job-reuse-inputs.json');
const KEY_PREFIX = 'job-reuse-v1';
const IMAGE_VARIABLES = ['ImageOS', 'ImageVersion', 'RUNNER_ARCH'];

function loadInputs(file = INPUTS_PATH) {
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}

function jobDeclaration(inputs, job) {
  const declaration = inputs.jobs[job];
  if (!declaration) throw new Error(`${job} has no declared inputs in job-reuse-inputs.json.`);
  return declaration;
}

function underPrefix(file, prefix) {
  return prefix === '' || (prefix.endsWith('/') ? file.startsWith(prefix) : file === prefix);
}

function isInput(declaration, file) {
  if (!declaration.include.some((prefix) => underPrefix(file, prefix))) return false;
  if (!declaration.exclude.some((prefix) => underPrefix(file, prefix))) return true;
  return declaration.keep.some((prefix) => underPrefix(file, prefix));
}

// The block of one job under `jobs:`, and the workflow's top-level `env:` block.
function workflowBlock(text, header, indent) {
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  const start = lines.findIndex((line) => line === `${' '.repeat(indent)}${header}:`);
  if (start < 0) throw new Error(`The workflow has no ${header} block.`);
  const sibling = new RegExp(`^ {0,${indent}}[A-Za-z_][\\w-]*:`);
  let end = start + 1;
  while (end < lines.length && !sibling.test(lines[end])) end += 1;
  return lines.slice(start, end).join('\n');
}

function trackedFiles() {
  // mode, blob id and path of every tracked file of the checked-out commit.
  return execFileSync('git', ['ls-files', '-s', '-z'], { cwd: repoRoot, encoding: 'utf8', maxBuffer: 256 * 1024 * 1024 })
    .split('\0').filter(Boolean)
    .map((entry) => {
      const [meta, file] = entry.split('\t');
      const [mode, blob] = meta.split(' ');
      return { mode, blob, file };
    });
}

function computeKey({ job, variant, inputs = loadInputs(), files = trackedFiles(), workflowText, env = process.env }) {
  const declaration = jobDeclaration(inputs, job);
  if (!declaration.variants.includes(variant)) throw new Error(`${job} declares no variant ${variant}.`);
  const missing = IMAGE_VARIABLES.filter((name) => !env[name]);
  if (missing.length) throw new Error(`The runner image is unknown (${missing.join(', ')} unset).`);
  const text = workflowText ?? fs.readFileSync(path.join(repoRoot, inputs.workflow), 'utf8');
  const hash = crypto.createHash('sha256');
  const add = (label, value) => hash.update(`${label}\0${value}\0`);
  add('job', job);
  add('variant', variant);
  for (const name of IMAGE_VARIABLES) add(name, env[name]);
  add('workflow-env', workflowBlock(text, 'env', 0));
  add('job-block', workflowBlock(text, job, 2));
  for (const entry of files) {
    if (isInput(declaration, entry.file)) add('file', `${entry.mode} ${entry.blob} ${entry.file}`);
  }
  return `${KEY_PREFIX}-${job}-${variant.replace(/[^\w.-]/g, '_')}-${hash.digest('hex').slice(0, 40)}`;
}

// The reads a job made inside its excluded paths. The audit records a listed directory with a
// trailing slash, so listing an excluded folder counts as reading it.
function auditViolations(declaration, reads) {
  return [...new Set(reads)]
    .filter((read) => declaration.exclude.some((prefix) => underPrefix(read, prefix))
      && !declaration.keep.some((prefix) => underPrefix(read, prefix)))
    .sort();
}

function sourceRecord({ job, variant, key, env = process.env }) {
  const server = env.GITHUB_SERVER_URL || 'https://github.com';
  return {
    job,
    variant,
    key,
    sha: env.GITHUB_SHA,
    runId: env.GITHUB_RUN_ID,
    runAttempt: env.GITHUB_RUN_ATTEMPT,
    runUrl: `${server}/${env.GITHUB_REPOSITORY}/actions/runs/${env.GITHUB_RUN_ID}/attempts/${env.GITHUB_RUN_ATTEMPT}`,
    image: Object.fromEntries(IMAGE_VARIABLES.map((name) => [name, env[name]])),
  };
}

function readRecords(directory) {
  const records = [];
  if (!fs.existsSync(directory)) return records;
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const entryPath = path.join(directory, entry.name);
    if (entry.isDirectory()) records.push(...readRecords(entryPath));
    else if (entry.name === 'job-reuse-source.json') records.push(JSON.parse(fs.readFileSync(entryPath, 'utf8')));
  }
  return records;
}

function summaryMarkdown(records) {
  if (records.length === 0) return '### Reused jobs\n\nNone: every job ran in this run.\n';
  const rows = records
    .sort((left, right) => `${left.job} ${left.variant}`.localeCompare(`${right.job} ${right.variant}`))
    .map((record) => `| ${record.job} | ${record.variant} | [run ${record.runId} attempt ${record.runAttempt}](${record.runUrl}) | \`${record.sha}\` | \`${record.key}\` |`);
  return [
    '### Reused jobs',
    '',
    'Each passed earlier with the same declared inputs, job definition and runner image.',
    '',
    '| Job | Variant | Passed in | Commit | Key |',
    '| --- | --- | --- | --- | --- |',
    ...rows,
    '',
  ].join('\n');
}

function option(argv, name, required = true) {
  const index = argv.indexOf(`--${name}`);
  const value = index >= 0 ? argv[index + 1] : undefined;
  if (required && !value) throw new Error(`--${name} is required.`);
  return value;
}

function main(argv = process.argv.slice(2)) {
  const [command, ...rest] = argv;
  if (command === 'key') {
    process.stdout.write(`key=${computeKey({ job: option(rest, 'job'), variant: option(rest, 'variant') })}\n`);
  } else if (command === 'record') {
    const record = sourceRecord({ job: option(rest, 'job'), variant: option(rest, 'variant'), key: option(rest, 'key') });
    fs.mkdirSync(path.dirname(option(rest, 'out')), { recursive: true });
    fs.writeFileSync(option(rest, 'out'), `${JSON.stringify(record, null, 2)}\n`);
  } else if (command === 'audit') {
    const declaration = jobDeclaration(loadInputs(), option(rest, 'job'));
    const reads = fs.readFileSync(option(rest, 'reads'), 'utf8').split('\n').filter(Boolean);
    if (reads.length === 0) throw new Error('The audit recorded no reads; it did not run.');
    const violations = auditViolations(declaration, reads);
    if (violations.length) {
      throw new Error(`The job read excluded paths; add them to "keep" in job-reuse-inputs.json:\n  ${violations.join('\n  ')}`);
    }
    process.stdout.write(`Audit: ${reads.length} repository paths read, none excluded.\n`);
  } else if (command === 'summary') {
    process.stdout.write(summaryMarkdown(readRecords(option(rest, 'dir'))));
  } else {
    throw new Error('Usage: job-reuse.cjs key|record|audit|summary ...');
  }
}

if (require.main === module) {
  try {
    main();
  } catch (error) {
    console.error(error.message);
    process.exit(1);
  }
}

module.exports = { auditViolations, computeKey, isInput, readRecords, sourceRecord, summaryMarkdown, workflowBlock };
