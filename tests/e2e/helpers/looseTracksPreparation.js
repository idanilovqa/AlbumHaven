import { performance } from 'node:perf_hooks';

// Read-only /status samples while the Loose Tracks store builds: the progress it reports.
export function sampleLooseTracksPreparationStatus(galleryActions, startedAt, intervalMs = 250) {
  const samples = [];
  let stopped = false;
  const done = (async () => {
    while (!stopped) {
      try {
        const status = await galleryActions.readStatusPayload();
        const percent = Number(status?.loose_tracks_preparation?.percent);
        samples.push({ atMs: Math.round(performance.now() - startedAt), percent: Number.isFinite(percent) ? percent : null });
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
