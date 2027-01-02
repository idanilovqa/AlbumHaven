// The programs that used the processors while a case ran: scripts/ci/program_times.py reads them beside it and is asked
// after the case only. Off unless ALBUM_HAVEN_PROGRAM_TIMES is 1 (scripts/ci/run-performance-shard.ps1, on GitHub).
import { spawn } from 'node:child_process';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');

const READER = fileURLToPath(new URL('../../../scripts/ci/program_times.py', import.meta.url));
const ANSWERS_WITHIN_MS = 5000;

const startReader = () => spawn(resolvePlaywrightPython(process.env), ['-I', READER], {
  stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true,
});

// Waits until the reader reads, so that its own start is over before the case begins. A reader that does not start or
// answer costs the case nothing but its part of the lines, which then says so.
export async function startProgramTimes({ on = process.env.ALBUM_HAVEN_PROGRAM_TIMES === '1', start = startReader, answersWithinMs = ANSWERS_WITHIN_MS } = {}) {
  if (!on) return null;
  const reader = start();
  const lines = createInterface({ input: reader.stdout })[Symbol.asyncIterator]();
  let unavailable = null;
  let failed;
  const failure = new Promise((resolve) => { failed = resolve; });
  reader.once('error', (error) => failed(error?.code || 'error'));
  reader.stdin.on('error', () => failed('ended'));
  const inTime = async (...awaited) => {
    let timer;
    const late = new Promise((resolve) => { timer = setTimeout(resolve, answersWithinMs, 'no answer'); });
    try {
      return await Promise.race([...awaited, late]);
    } finally {
      clearTimeout(timer);
    }
  };
  const answer = async () => {
    const seen = await inTime(lines.next().then(({ value, done }) => (done ? 'ended' : JSON.parse(value))), failure);
    if (typeof seen !== 'string') return seen;
    // One missed answer would be taken for the next one's: nothing more is asked.
    unavailable = seen;
    return { programsUnavailable: unavailable };
  };
  const ask = async (line) => {
    if (unavailable) return { programsUnavailable: unavailable };
    reader.stdin.write(`${line}\n`);
    return answer();
  };
  await answer();
  return {
    duringCase: () => ask('case'),
    during: ({ startedAt, lastedMs }) => ask(`around ${startedAt} ${lastedMs}`),
    // No program of the case's outlives it.
    async stop() {
      const ended = new Promise((resolve) => { reader.once('close', resolve); });
      reader.stdin.end();
      if (!unavailable) await inTime(ended);
      reader.kill();
    },
  };
}
