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

if (require.main === module) process.stdout.write(`[cpu-sample] ${JSON.stringify(sample())}\n`);

module.exports = { cpuModel, sample };
