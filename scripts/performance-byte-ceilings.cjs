'use strict';

// A benchmark's byte ceiling under the selected performance contract. The ceilings written in the benchmarks
// (tests/e2e/helpers/syntheticPerformanceBenchmark.js) were measured on a full-size library and are the "local"
// contract. A hosted run measures far less, so the "ci" contract has its own ceilings, generated from the recorded
// runs by scripts/ci/performance-recorded-maxima.cjs (tests/ci/performance-byte-ceilings.json). A "ci" ceiling
// never exceeds the benchmark's own, and a measure the file does not hold keeps the benchmark's.
const path = require('node:path');

const BYTE_CEILINGS_PATH = path.join(__dirname, '..', 'tests', 'ci', 'performance-byte-ceilings.json');

function performanceByteCeiling(metricId, contractName, ownCeiling) {
  const ceilings = require(BYTE_CEILINGS_PATH);
  const recorded = contractName === ceilings.contract ? ceilings.ceilings[metricId] : undefined;
  return recorded === undefined ? ownCeiling : Math.min(ownCeiling, recorded);
}

module.exports = { BYTE_CEILINGS_PATH, performanceByteCeiling };
