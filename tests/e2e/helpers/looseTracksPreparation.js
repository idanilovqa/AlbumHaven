const NOTE = /^Preparing Loose Tracks… (\d+)%$/u;

// The one-time Loose Tracks build note's percentages, in frame order, from a Loose Tracks frame recording.
export function readPreparationNotePercents(frames) {
  return frames.filter((frame) => frame.preparationNote).map((frame) => {
    const match = frame.preparationNote.match(NOTE);
    return match ? Number(match[1]) : Number.NaN;
  });
}
