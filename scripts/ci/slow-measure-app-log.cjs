'use strict';
// What the app was doing while a slow measure ran: its slowest request, its slow waits for a database connection, and
// whether a connection was opened before or after that request began. Read from the output of a start that has ended, so
// it costs the measures nothing. Names only the log's own fixed words and numbers, never what was asked for.
const MOST_NAMED = 5;
const round = (value) => Math.round(value * 10) / 10;

// The app's log lines with their times since 1970. It stamps them in the machine's own time zone; where Playwright
// starts the app, its name stands before the stamp.
function linesOf(output) {
  return [...output.matchAll(/^.{0,40}?\b(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d),(\d{3}) \[\w+\] (.*)$/gmu)]
    .map(([, year, month, day, hour, minute, second, ms, text]) => ({
      at: new Date(year, month - 1, day, hour, minute, second, ms).getTime(), text,
    }));
}

// A whole request, logged as it ends.
function requestOf({ at, text }) {
  const what = /\b((?:View data|Index) request completed|Loose Tracks response prepared)\b/u.exec(text)?.[1];
  const serverMs = Number(/"elapsed_ms": ([\d.]+)/u.exec(text)?.[1]);
  return what && Number.isFinite(serverMs) ? { what, serverMs, beganAt: at - serverMs, endedAt: at } : null;
}

function slowLeaseOf({ at, text }) {
  const [, workload, waited] = /\bSlow Postgres lease workload=([\w-]+) wait_ms=(\d+)/u.exec(text) || [];
  return workload ? { workload, waitMs: Number(waited), beganAt: at - Number(waited), endedAt: at } : null;
}

function slowMeasuresOf(output) {
  return [...output.matchAll(/^\[slow-measure\] (\{.*\})/gmu)].flatMap(([, text]) => {
    try {
      const entry = JSON.parse(text);
      return Number.isFinite(entry.startedAt) ? [entry] : [];
    } catch {
      return [];
    }
  });
}

// One entry for each [slow-measure] line whose stretch is known. A connection opened before the slowest request began
// (a negative time) was not opened because that request was slow.
function slowMeasuresInAppLog(output) {
  const measures = slowMeasuresOf(output);
  if (!measures.length) return [];
  const lines = linesOf(output);
  const requests = lines.map(requestOf).filter(Boolean);
  const leases = lines.map(slowLeaseOf).filter(Boolean);
  return measures.map(({ metricId, startedAt, lookedOverMs, connectionsOpened }) => {
    const inStretch = (each) => each.beganAt < startedAt + lookedOverMs && each.endedAt > startedAt;
    const slowest = requests.filter(inStretch).reduce((best, each) => (best && best.serverMs >= each.serverMs ? best : each), null);
    const beganAfterStartMs = slowest && round(slowest.beganAt - startedAt);
    return {
      metricId,
      slowestRequest: slowest && { what: slowest.what, serverMs: round(slowest.serverMs), beganAfterStartMs },
      slowLeases: leases.filter(inStretch).slice(0, MOST_NAMED)
        .map(({ workload, waitMs, endedAt }) => ({ workload, waitMs, endedAfterStartMs: round(endedAt - startedAt) })),
      ...(slowest && connectionsOpened?.length ? {
        connectionsAfterSlowestRequestBeganMs: connectionsOpened.map((afterStartMs) => round(afterStartMs - beganAfterStartMs)),
      } : {}),
    };
  });
}

module.exports = { slowMeasuresInAppLog };
