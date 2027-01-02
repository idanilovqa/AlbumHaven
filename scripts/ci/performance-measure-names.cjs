'use strict';

// A measure that got another name keeps its history: "renamedMeasures" of tests/ci/performance-limit-rules.json gives
// each old id its name of today, and every reader of a run's metrics.json reads it under that name.
const splitId = (metricId) => {
  const dot = metricId.lastIndexOf('.');
  return { target: metricId.slice(0, dot + 1), key: metricId.slice(dot + 1) };
};

// One report's metrics with its judged rows and its raw values under the names of today, changed in place.
function underTodaysNames(metrics, renamed = {}) {
  const raw = metrics.rawMetrics || {};
  const rows = [...(raw.benchmarkValidation?.results || []), ...(raw.timingsBeforeFailure || [])];
  for (const [before, today] of Object.entries(renamed)) {
    const { target, key } = splitId(before);
    const todaysKey = splitId(today).key;
    if (!rows.some((row) => row.metricId?.startsWith(target))) continue;
    for (const row of rows.filter(({ metricId }) => metricId === before)) Object.assign(row, { metricId: today, key: todaysKey });
    if (key in raw) {
      raw[todaysKey] = raw[key];
      delete raw[key];
    }
  }
  return metrics;
}

module.exports = { underTodaysNames };
