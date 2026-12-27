'use strict';
// A small fixed CPU measurement at the start of a CI job, so that a slow machine shows as a number in the job's log
// instead of being inferred from slow tests. It reroutes nothing and changes no budget. The same work every time:
// SHA-256 over 64 MiB (native code) and 25 million integer steps (the JavaScript engine). About 0.4 s on a usual
// hosted runner.
const crypto = require('node:crypto');
const os = require('node:os');

const HASH_BLOCK = Buffer.alloc(16 * 1024 * 1024, 7);
const HASH_ROUNDS = 4;
const LOOP_STEPS = 25_000_000;

// The machine's CPU model, as each time report records it (scripts/ci/ci-times.cjs): the same hosted job runs
// on several models of different speed.
function cpuModel() {
  return os.cpus()[0]?.model?.trim() || 'unknown';
}

function sample() {
  let started = process.hrtime.bigint();
  for (let round = 0; round < HASH_ROUNDS; round += 1) crypto.createHash('sha256').update(HASH_BLOCK).digest();
  const hashMs = Number(process.hrtime.bigint() - started) / 1e6;
  started = process.hrtime.bigint();
  let value = 0;
  for (let step = 0; step < LOOP_STEPS; step += 1) value = (value * 31 + step) | 0;
  const loopMs = Number(process.hrtime.bigint() - started) / 1e6;
  const cpus = os.cpus();
  return {
    version: 1,
    hashMs: Math.round(hashMs),
    loopMs: Math.round(loopMs),
    cpus: cpus.length,
    model: cpuModel(),
    checksum: value,
  };
}

// The same work several times over, reported by its fastest round: a round that another process slowed moves the
// spread (slowest minus fastest), not the figure. Taken right before and right after a performance target's cases
// (scripts/ci/run-performance-shard.ps1), so a machine that changes speed in the job shows. About 2 s for 5 rounds.
// hashMs is the processor's SHA-256 speed, which differs by model far more than general speed does; loopMs is the
// JavaScript engine on one core.
function steadySample({ rounds = 5, measure = sample } = {}) {
  const taken = Array.from({ length: rounds }, () => measure());
  const fastest = (field) => Math.min(...taken.map((round) => round[field]));
  const spread = (field) => Math.max(...taken.map((round) => round[field])) - fastest(field);
  return {
    version: 2,
    rounds,
    hashMs: fastest('hashMs'),
    loopMs: fastest('loopMs'),
    hashSpreadMs: spread('hashMs'),
    loopSpreadMs: spread('loopMs'),
    cpus: os.cpus().length,
    model: cpuModel(),
  };
}

if (require.main === module) {
  process.stdout.write(process.argv.includes('--steady')
    ? `${JSON.stringify(steadySample())}\n`
    : `[cpu-sample] ${JSON.stringify(sample())}\n`);
}

module.exports = { cpuModel, sample, steadySample };
