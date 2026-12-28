// What a Chrome trace says, without the trace: event names with their counts and durations, and the
// longest single events with the thread they ran on. The repository's artifacts are public, and a raw
// trace carries every event's arguments (addresses, paths, page text), so a run keeps this instead.
const TASK_LIMIT = 80;
const LONGEST_LIMIT = 40;

const round = (microseconds) => Math.round(microseconds / 100) / 10;

function traceEvents(trace) {
  const parsed = JSON.parse(Buffer.isBuffer(trace) ? trace.toString('utf8') : trace);
  return Array.isArray(parsed) ? parsed : parsed.traceEvents || [];
}

export function summarizeChromeTrace(trace) {
  const events = traceEvents(trace);
  const threads = new Map();
  const open = new Map();
  const spans = [];
  let firstAt = Infinity;
  for (const event of events) {
    const thread = `${event.pid}:${event.tid}`;
    if (event.ph === 'M') {
      if (event.name === 'thread_name') threads.set(thread, String(event.args?.name || ''));
      continue;
    }
    if (typeof event.ts !== 'number') continue;
    firstAt = Math.min(firstAt, event.ts);
    if (event.ph === 'X' && typeof event.dur === 'number') {
      spans.push({ name: event.name, category: event.cat, thread, startedAt: event.ts, duration: event.dur });
    } else if (event.ph === 'B') {
      if (!open.has(thread)) open.set(thread, []);
      open.get(thread).push(event);
    } else if (event.ph === 'E') {
      const began = open.get(thread)?.pop();
      if (began) spans.push({ name: began.name, category: began.cat, thread, startedAt: began.ts, duration: event.ts - began.ts });
    }
  }
  const byName = new Map();
  for (const span of spans) {
    const key = `${span.category}\n${span.name}`;
    const task = byName.get(key) || { name: String(span.name), category: String(span.category || ''), count: 0, total: 0, longest: 0 };
    task.count += 1;
    task.total += span.duration;
    task.longest = Math.max(task.longest, span.duration);
    byName.set(key, task);
  }
  const tasks = [...byName.values()].sort((a, b) => b.total - a.total).slice(0, TASK_LIMIT)
    .map((task) => ({ name: task.name, category: task.category, count: task.count, totalMs: round(task.total), longestMs: round(task.longest) }));
  const longest = [...spans].sort((a, b) => b.duration - a.duration).slice(0, LONGEST_LIMIT)
    .map((span) => ({
      name: String(span.name),
      category: String(span.category || ''),
      thread: threads.get(span.thread) || '',
      startedMs: round(span.startedAt - firstAt),
      durationMs: round(span.duration),
    }));
  return { events: events.length, timed: spans.length, names: byName.size, tasks, longest };
}
