// The CI planner's time store (P9-CI planner): measured seconds per test unit and per setup, kept in
// the Actions cache under the prefix ci-times-v1-. The cache's own scope is the trust rule: a push run
// on main saves the entry every branch and pull request reads; a pull request's run saves an entry only
// that pull request's later runs read, so neither a fork nor another pull request writes what others plan
// from. tests/ci/ci-times-fallback.json is read only when no entry can be restored, and the plan says so.
//
// Each unit keeps its last SAMPLES_KEPT passing samples. The planner uses their median, leaving out a
// sample above OUTLIER_FACTOR times the median of all samples, so one slow runner does not move a plan.
const fs = require('node:fs');
const path = require('node:path');

const SCHEMA_VERSION = 1;
const SAMPLES_KEPT = 5;
const OUTLIER_FACTOR = 3;
const FALLBACK_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'ci-times-fallback.json');

function median(values) {
  const sorted = [...values].sort((left, right) => left - right);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

// The planning value of a unit's samples: their median without samples above OUTLIER_FACTOR times it.
function plannedSeconds(samples) {
  if (!Array.isArray(samples) || !samples.length) return null;
  const all = median(samples);
  return median(samples.filter((sample) => sample <= OUTLIER_FACTOR * all));
}

function emptyStore() {
  return { schemaVersion: SCHEMA_VERSION, savedBy: null, units: {}, setups: {}, plan: null };
}

function validateStore(store) {
  if (!store || store.schemaVersion !== SCHEMA_VERSION) throw new Error('ci times store has another schema version');
  for (const field of ['units', 'setups']) {
    if (!store[field] || typeof store[field] !== 'object' || Array.isArray(store[field])) {
      throw new Error(`ci times store needs an object ${field}`);
    }
    for (const [key, samples] of Object.entries(store[field])) {
      if (!Array.isArray(samples) || !samples.length || samples.some((value) => !Number.isFinite(value) || value < 0)) {
        throw new Error(`ci times store ${field} ${key} needs non-negative samples`);
      }
    }
  }
  return store;
}

// Reads the restored store, or the checked-in fallback when none was restored. Never throws for a
// missing store: a run without one plans from the fallback and says so.
function readStore(storePath, fallbackPath = FALLBACK_PATH) {
  if (storePath && fs.existsSync(storePath)) {
    try {
      return { store: validateStore(JSON.parse(fs.readFileSync(storePath, 'utf8'))), source: 'store' };
    } catch (error) {
      return { store: validateStore(JSON.parse(fs.readFileSync(fallbackPath, 'utf8'))), source: 'fallback', reason: `unreadable store: ${error.message}` };
    }
  }
  return { store: validateStore(JSON.parse(fs.readFileSync(fallbackPath, 'utf8'))), source: 'fallback', reason: 'no store restored' };
}

function appendSamples(existing, seconds) {
  return [...(existing || []), ...seconds].slice(-SAMPLES_KEPT);
}

// Merges one run's measurements into the store. Only passed units give samples; a unit the run did not
// run (an intermediate or focused selection) keeps its samples untouched. The plan field is replaced only
// when the run brings one (main's plan, planned or inherited).
function mergeMeasurements(store, measurements, { savedBy = null, plan } = {}) {
  validateStore(store);
  const merged = {
    schemaVersion: SCHEMA_VERSION,
    savedBy,
    units: { ...store.units },
    setups: { ...store.setups },
    plan: plan === undefined ? store.plan : plan,
  };
  for (const [key, entry] of Object.entries(measurements.units || {})) {
    if (entry.passed !== true || !Number.isFinite(entry.seconds) || entry.seconds < 0) continue;
    merged.units[key] = appendSamples(merged.units[key], [entry.seconds]);
  }
  for (const [key, seconds] of Object.entries(measurements.setups || {})) {
    const values = (Array.isArray(seconds) ? seconds : [seconds]).filter((value) => Number.isFinite(value) && value >= 0);
    if (values.length) merged.setups[key] = appendSamples(merged.setups[key], values);
  }
  return merged;
}

// The seconds the planner uses for a unit, and where they came from: its own samples, else the median of
// its siblings (the units of its own file or target), else the suite's median unit. A unit planned without
// samples of its own is named in the plan, so a new test is visible on its first run.
function unitSeconds(store, key, { siblings = [], suite = [] } = {}) {
  const own = plannedSeconds(store.units[key]);
  if (own !== null) return { seconds: own, source: 'measured' };
  const near = median(siblings.map((name) => plannedSeconds(store.units[name])).filter((value) => value !== null));
  if (near !== null) return { seconds: near, source: 'sibling estimate' };
  const wide = median(suite.map((name) => plannedSeconds(store.units[name])).filter((value) => value !== null));
  if (wide !== null) return { seconds: wide, source: 'suite estimate' };
  return { seconds: 0, source: 'no estimate' };
}

function setupSeconds(store, key) {
  return plannedSeconds(store.setups[key]);
}

function sampleCount(store, key) {
  return (store.units[key] || []).length;
}

module.exports = {
  FALLBACK_PATH,
  OUTLIER_FACTOR,
  SAMPLES_KEPT,
  SCHEMA_VERSION,
  emptyStore,
  median,
  mergeMeasurements,
  plannedSeconds,
  readStore,
  sampleCount,
  setupSeconds,
  unitSeconds,
  validateStore,
};
