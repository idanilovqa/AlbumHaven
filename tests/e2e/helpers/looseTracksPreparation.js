import { performance } from 'node:perf_hooks';

// Read-only /status samples while the one-time Loose Tracks build runs: the progress it reports.
export function sampleLooseTracksPreparationStatus(galleryActions, startedAt, intervalMs = 250) {
  const samples = [];
  let stopped = false;
  const done = (async () => {
    while (!stopped) {
      try {
        const status = await galleryActions.readStatusPayload();
        const preparation = status?.loose_tracks_preparation;
        samples.push({
          atMs: Math.round(performance.now() - startedAt),
          percent: preparation && Number.isFinite(Number(preparation.percent)) ? Number(preparation.percent) : null,
        });
      } catch (error) {
        samples.push({ atMs: Math.round(performance.now() - startedAt), error: String(error?.message || error) });
      }
      await new Promise((resolve) => setTimeout(resolve, intervalMs));
    }
  })();
  return { samples, async stop() { stopped = true; await done; } };
}

const NOTE = /^Preparing Loose Tracks… (\d+)%$/u;

// The build note's percentages, in frame order, from a Loose Tracks frame recording.
export function readPreparationNotePercents(frames) {
  return frames.filter((frame) => frame.preparationNote).map((frame) => {
    const match = frame.preparationNote.match(NOTE);
    return match ? Number(match[1]) : Number.NaN;
  });
}
