// Diagnosis on a trial branch: asks tests/e2e/support/pauseProbe.py for a pause before each save.
import fs from 'node:fs';
import path from 'node:path';

const FOLDER = path.join('test-results', 'regression-gates', 'pause-probe');
// Sixteen saves, splits and merges in turn. The first one after the start is told apart, not compared.
const PAUSES = [
  { minutes: 0, name: 'start' },
  ...Array(4).fill({ minutes: 5, name: '5' }),
  ...Array(4).fill({ minutes: 30, name: '30' }),
  ...Array(4).fill({ minutes: 11, name: '11' }),
  { minutes: 11, name: '11 general', general: true },
  { minutes: 11, name: '11 after general' },
  { minutes: 11, name: '11 real', real: true },
];

export async function pauseBeforeSave(number) {
  if (process.env.GITHUB_ACTIONS !== 'true') throw new Error('The pause probe runs on GitHub only.');
  const pause = PAUSES[number - 1];
  const request = path.join(FOLDER, 'request.json');
  fs.writeFileSync(`${request}.partial`, JSON.stringify({
    number, minutes: pause.minutes, real: Boolean(pause.real), general: Boolean(pause.general),
  }));
  fs.renameSync(`${request}.partial`, request);
  const answerFile = path.join(FOLDER, 'answer.json');
  const deadline = Date.now() + 120_000 + (pause.real ? pause.minutes * 60_000 : 0);
  while (Date.now() < deadline) {
    if (fs.existsSync(answerFile)) {
      const answer = JSON.parse(fs.readFileSync(answerFile, 'utf8'));
      if (answer.number === number) {
        if (answer.error) throw new Error(`The pause probe failed: ${answer.error}`);
        return { pause: pause.name, ...answer };
      }
    }
    await new Promise((resolve) => { setTimeout(resolve, 50); });
  }
  throw new Error('The pause probe did not answer.');
}

export function recordSaveAfterPause(probe, result) {
  const big = path.join(FOLDER, `big-${probe.number}.json`);
  const line = { ...probe, ...result, ...(fs.existsSync(big) ? JSON.parse(fs.readFileSync(big, 'utf8')) : {}) };
  fs.appendFileSync(path.join(FOLDER, 'saves.jsonl'), `${JSON.stringify(line)}\n`);
  console.log(`[pause-probe] ${JSON.stringify(line)}`);
}
