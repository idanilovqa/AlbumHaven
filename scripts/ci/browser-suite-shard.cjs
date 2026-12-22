#!/usr/bin/env node
'use strict';

// The browser suites PR Gates splits across runners by file (owner-approved question 41):
// tests/ci/browser-suite-shards.json names every spec file of each suite's testDir in exactly one shard.
//
//   node scripts/ci/browser-suite-shard.cjs <suite> <shard>   prints that shard's spec files, one a line
//   node scripts/ci/browser-suite-shard.cjs --validate        fails on a file missing, unknown or owned twice

const fs = require('node:fs');
const path = require('node:path');

const REPO_ROOT = path.join(__dirname, '..', '..');
const CONTRACT_PATH = path.join(REPO_ROOT, 'tests', 'ci', 'browser-suite-shards.json');

function loadContract(contractPath = CONTRACT_PATH) {
  return JSON.parse(fs.readFileSync(contractPath, 'utf8'));
}

function specFiles(repoRoot, testDir) {
  const root = path.join(repoRoot, testDir);
  if (!fs.existsSync(root)) return [];
  const walk = (directory) => fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(directory, entry.name);
    if (entry.isDirectory()) return walk(full);
    return /\.spec\.[cm]?[jt]s$/.test(entry.name) ? [path.relative(repoRoot, full).replaceAll('\\', '/')] : [];
  });
  return walk(root).sort();
}

function validateBrowserSuiteShards(contract, { repoRoot = REPO_ROOT, listSpecFiles = specFiles } = {}) {
  const errors = [];
  for (const [suite, { testDir, shards }] of Object.entries(contract.suites || {})) {
    if (!Array.isArray(shards) || shards.length < 1) {
      errors.push(`${suite} must have at least one shard`);
      continue;
    }
    const owners = new Map();
    shards.forEach((files, index) => {
      for (const file of files) {
        if (owners.has(file)) errors.push(`${suite}: ${file} is in shards ${owners.get(file)} and ${index + 1}`);
        else owners.set(file, index + 1);
      }
    });
    const onDisk = listSpecFiles(repoRoot, testDir);
    for (const file of onDisk) if (!owners.has(file)) errors.push(`${suite}: ${file} is in no shard`);
    for (const file of owners.keys()) if (!onDisk.includes(file)) errors.push(`${suite}: ${file} does not exist under ${testDir}`);
  }
  const shardCounts = (names) => new Set(names.map((name) => contract.suites[name]?.shards?.length));
  // The phone suites share one job per shard, so both name the same shard count.
  if (shardCounts(['mobile-layout', 'mobile-feedback']).size !== 1) errors.push('mobile-layout and mobile-feedback must have the same shard count');
  return errors;
}

function shardFiles(contract, suite, shard) {
  const shards = contract.suites?.[suite]?.shards;
  const index = Number(shard) - 1;
  if (!shards || !Number.isInteger(index) || index < 0 || index >= shards.length) {
    throw new Error(`unknown browser suite shard ${suite} ${shard}`);
  }
  return shards[index];
}

function main(argv) {
  const contract = loadContract();
  if (argv[0] === '--validate') {
    const errors = validateBrowserSuiteShards(contract);
    for (const error of errors) process.stderr.write(`browser-suite-shards: ${error}\n`);
    return errors.length ? 1 : 0;
  }
  for (const file of shardFiles(contract, argv[0], argv[1])) process.stdout.write(`${file}\n`);
  return 0;
}

module.exports = { loadContract, shardFiles, validateBrowserSuiteShards };

if (require.main === module) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (error) {
    process.stderr.write(`${error.message}\n`);
    process.exitCode = 2;
  }
}
