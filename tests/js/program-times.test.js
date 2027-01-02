'use strict';
// The programs beside a performance case: asked after it, in its lines, and never in a case's way.
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { PassThrough } = require('node:stream');
const test = require('node:test');

// A reader that answers each line by [answers]; undefined leaves it unanswered, null ends the reader.
function reader(answers, { ready = true } = {}) {
  const made = Object.assign(new EventEmitter(), { stdin: new PassThrough(), stdout: new PassThrough(), asked: [], killed: false });
  made.kill = () => { made.killed = true; };
  made.stdin.on('finish', () => setImmediate(() => { made.closed = true; made.emit('close'); }));
  made.stdin.on('data', (data) => {
    for (const line of String(data).split('\n').filter(Boolean)) {
      made.asked.push(line);
      const answer = answers[made.asked.length - 1];
      if (answer === null) made.stdout.end();
      else if (answer !== undefined) made.stdout.write(`${JSON.stringify(answer)}\n`);
    }
  });
  if (ready) made.stdout.write('{}\n');
  return made;
}

const started = async (made, answersWithinMs = 2000) => {
  const { startProgramTimes } = await import('../e2e/helpers/programTimes.js');
  return startProgramTimes({ on: true, start: () => made, answersWithinMs });
};

test('without its switch no program is started', async () => {
  const { startProgramTimes } = await import('../e2e/helpers/programTimes.js');
  assert.equal(await startProgramTimes({ on: false, start: () => assert.fail('started') }), null);
});

test('the case and a stretch are asked for, each with its own answer, and the reader ends with its input', async () => {
  const made = reader([{ programsOverMs: 9000 }, { programsOverMs: 400 }]);
  const programs = await started(made);
  assert.deepEqual(made.asked, [], 'nothing is asked at the start');
  assert.deepEqual(await programs.duringCase(), { programsOverMs: 9000 });
  assert.deepEqual(await programs.during({ startedAt: 1798820643874.8, lastedMs: 108 }), { programsOverMs: 400 });
  assert.deepEqual(made.asked, ['case', 'around 1798820643874.8 108']);
  await programs.stop();
  assert.ok(made.closed, 'the case waits until the reader has ended');
});

test('a reader that does not start, does not answer or ends says so and is asked nothing more', async () => {
  const missing = reader([], { ready: false });
  const { startProgramTimes } = await import('../e2e/helpers/programTimes.js');
  const start = () => {
    setImmediate(() => missing.emit('error', Object.assign(new Error('spawn some/where ENOENT'), { code: 'ENOENT' })));
    return missing;
  };
  const never = await startProgramTimes({ on: true, start });
  assert.deepEqual(await never.duringCase(), { programsUnavailable: 'ENOENT' });
  assert.deepEqual(missing.asked, []);

  const silent = reader([undefined, { programsOverMs: 1 }]);
  const late = await started(silent, 30);
  assert.deepEqual(await late.duringCase(), { programsUnavailable: 'no answer' });
  assert.deepEqual(await late.during({ startedAt: 1, lastedMs: 1 }), { programsUnavailable: 'no answer' });
  assert.deepEqual(silent.asked, ['case']);
  await late.stop();
  assert.equal(silent.killed, true);

  assert.deepEqual(await (await started(reader([null]))).duringCase(), { programsUnavailable: 'ended' });
});

test('every case writes one load line, and a slow measure\'s line carries the programs around it', async (t) => {
  const { noteTimingCheckpoint, resetClockDisturbances, startMomentWatch, writeCaseLoad, writeSlowMeasures } = await import('../e2e/helpers/interactionDisturbance.js');
  const lines = [];
  const log = (line) => lines.push(line);
  await writeCaseLoad('no-watch', log);
  assert.deepEqual(lines, [], 'without a watch nothing is known');

  resetClockDisturbances();
  const asked = [];
  const programs = {
    duringCase: async () => ({ largestPrograms: [['chrome.exe', 700]] }),
    during: async (stretch) => { asked.push(stretch); return { largestPrograms: [['scanner.exe', 90]] }; },
  };
  let busy = 0;
  const cpus = () => { busy += 30; return [{ model: 'A Processor ', times: { user: busy, nice: 0, sys: 0, irq: 0, idle: busy } }]; };
  const watch = startMomentWatch({ cpus, programs });
  t.after(watch.stop);
  await new Promise((resolve) => { setTimeout(resolve, 130); });
  await writeCaseLoad('family', log);
  const load = JSON.parse(lines[0].replace('[case-load] ', ''));
  assert.deepEqual({ ...load, busyOverMs: 0 }, {
    reportId: 'family', processor: 'A Processor', processors: 1, busyPercent: 50, busyOverMs: 0, largestPrograms: [['chrome.exe', 700]],
  });
  assert.ok(load.busyOverMs >= 100);

  noteTimingCheckpoint('open', 40);
  const row = { metricId: 'a.b', key: 'open', actual: 40, hardCeiling: 90, units: 'ms' };
  const page = { evaluate: async () => ({ now: 1e6, longTasks: [] }) };
  assert.deepEqual(await writeSlowMeasures(page, [{ ...row, targetMaximum: 50 }], log, async () => null), []);
  assert.deepEqual(asked, [], 'within the targets no program is asked for');
  const [entry] = await writeSlowMeasures(page, [{ ...row, targetMaximum: 20 }], log, async () => null);
  assert.deepEqual(entry.largestPrograms, [['scanner.exe', 90]]);
  assert.deepEqual(asked, [{ startedAt: asked[0].startedAt, lastedMs: asked[0].lastedMs }]);
  assert.ok(Math.abs(asked[0].startedAt - entry.startedAt) < 1 && Math.abs(asked[0].lastedMs - 40) < 1);
  resetClockDisturbances();
});
