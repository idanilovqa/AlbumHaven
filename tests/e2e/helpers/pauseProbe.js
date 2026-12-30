// Diagnosis on a trial branch: asks tests/e2e/support/pauseProbe.py for the state of a save after a 30-minute pause.
import fs from 'node:fs';
import path from 'node:path';

const FOLDER = path.join('test-results', 'regression-gates', 'pause-probe');
const STATES = ['before', 'after', 'planned', 'cold plan', 'warm plan'];

// The heavy gate keeps each finished repetition in its own folder; the current one is the next number.
const kept = path.join('test-results', 'repetitions');
const repetition = (fs.existsSync(kept) ? fs.readdirSync(kept).length : 0) + 1;

export async function pauseBeforeSave(number) {
  if (process.env.GITHUB_ACTIONS !== 'true') throw new Error('The pause probe runs on GitHub only.');
  // Ten saves meet every state once as a split and once as a merge; each repetition starts one state later.
  const state = STATES[(number - 1 + repetition) % STATES.length];
  const empty = repetition > 6;
  const request = path.join(FOLDER, 'request.json');
  fs.writeFileSync(`${request}.partial`, JSON.stringify({ number, state, empty }));
  fs.renameSync(`${request}.partial`, request);
  const answerFile = path.join(FOLDER, 'answer.json');
  const deadline = Date.now() + 120_000;
  while (Date.now() < deadline) {
    if (fs.existsSync(answerFile)) {
      const answer = JSON.parse(fs.readFileSync(answerFile, 'utf8'));
      if (answer.number === number) {
        if (answer.error) throw new Error(`The pause probe failed: ${answer.error}`);
        return { repetition, number, state, empty, ...answer };
      }
    }
    await new Promise((resolve) => { setTimeout(resolve, 50); });
  }
  throw new Error('The pause probe did not answer.');
}

export function recordSaveAfterPause(probe, result) {
  const line = { ...probe, ...result };
  fs.appendFileSync(path.join(FOLDER, 'saves.jsonl'), `${JSON.stringify(line)}\n`);
  console.log(`[pause-probe] ${JSON.stringify(line)}`);
}
