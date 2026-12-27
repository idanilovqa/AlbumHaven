'use strict';

// What the isolated app's own start log says each start of a performance attempt took. It is fixed work a target
// does anyway, the same every time for one fixture profile, inside the target and close to its measures: a witness
// of how the job ran that costs the job nothing. Nothing is judged by it.
//   stagingMs               the fixture staged and locked (files)
//   providerStartedMs       the provider fixture up; the job's first start also renders its artwork here
//   importsMs               the app's imports
//   importsToReadyMs        from imports done to ready (the server's own start-up)
//   poolToRelationsReadyMs  from the warm pool to the relations being ready (the same Postgres reads every start)
//   albumExclusionsMs       the album-exclusions recovery pass
const PREPARE = /\[isolated-app-prepare\] (\{[^\n]*\})/u;
const STAGE = /Startup timing stage=([\w-]+) elapsed_ms=(\d+)/u;
const RECOVERY = /Startup recovery step=album-exclusions elapsed_ms=(\d+)/u;

function appStartWitness(output) {
  const starts = [];
  let current = null;
  for (const line of String(output || '').split(/\r?\n/u)) {
    const prepare = PREPARE.exec(line);
    if (prepare) {
      let step;
      try {
        step = JSON.parse(prepare[1]);
      } catch (_error) {
        continue;
      }
      if (step.step === 'fixture-staged-and-locked') {
        current = { stagingMs: step.ms, providerStartedMs: null, stages: {}, albumExclusionsMs: null };
        starts.push(current);
      } else if (current && step.step === 'provider-started') {
        current.providerStartedMs = step.ms;
      }
      continue;
    }
    if (!current) continue;
    const stage = STAGE.exec(line);
    if (stage) {
      current.stages[stage[1]] = Number(stage[2]);
      continue;
    }
    const recovery = RECOVERY.exec(line);
    if (recovery) current.albumExclusionsMs = Number(recovery[1]);
  }
  const between = (stages, from, to) => (from in stages && to in stages ? stages[to] - stages[from] : null);
  return starts.map(({ stagingMs, providerStartedMs, stages, albumExclusionsMs }) => ({
    stagingMs,
    providerStartedMs,
    importsMs: stages.imports ?? null,
    importsToReadyMs: between(stages, 'imports', 'ready'),
    poolToRelationsReadyMs: between(stages, 'warmup-pool', 'warmup-relations-ready'),
    albumExclusionsMs,
  }));
}

module.exports = { appStartWitness };
