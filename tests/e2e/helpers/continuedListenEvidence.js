// Diagnostics for a listen heard in parts across a reload: what each part reported and what the server stored,
// from the journey requests the test already observed. Read-only; it names no paths.

const PART_FIELDS = [
  'session_id', 'sequence', 'measured_listened_seconds', 'max_measured_contiguous_seconds',
  'finalized', 'finished_fully', 'started_at', 'ended_at', 'segments',
];

function pick(source, fields) {
  return Object.fromEntries(fields.filter((field) => source?.[field] !== undefined).map((field) => [field, source[field]]));
}

function describeEvent(kind, event) {
  const entry = event.response?.entry;
  return {
    kind,
    status: event.status,
    sent: {
      ...pick(event.request, PART_FIELDS),
      continues: event.request?.continues ? pick(event.request.continues, ['session_id', 'sequence']) : null,
    },
    stored: entry ? {
      id: entry.id,
      ...pick(entry, ['measured_listened_seconds', 'finalized', 'finished_fully', 'scrobble_eligible', 'scrobbled']),
      listen_parts: (entry.listen_parts || []).map((part) => pick(part, PART_FIELDS)),
    } : (event.response ? pick(event.response, ['ok', 'error', 'detail']) : null),
  };
}

/** The listen's parts as each write sent them, every stored listen the responses named, and the statistics change. */
export function describeContinuedListen({ journey, statistics, statisticsBaseline }) {
  const events = [
    ...journey.scrobbles.map((event) => describeEvent('scrobble', event)),
    ...journey.completions.map((event) => describeEvent('complete', event)),
  ];
  const storedListens = new Map();
  for (const event of events) {
    if (event.stored?.id) storedListens.set(event.stored.id, event.stored);
  }
  const statisticsChange = Object.fromEntries(Object.entries(statistics || {})
    .filter(([key, value]) => typeof value === 'number' && typeof statisticsBaseline?.[key] === 'number')
    .map(([key, value]) => [key, value - statisticsBaseline[key]]));
  return JSON.stringify({ statisticsChange, storedListens: [...storedListens.values()], writes: events });
}
