// What the looseTracks fixture scenario (tests/ci/fixture-scenarios.json) seeds before the app starts, as the
// pages show it: one Non-album rarity whose sibling stays in its album, and a whole album of Interviews.
export const RARITY_ARTIST = 'E2E Rarity Artist';
export const RARITY_ALBUM = 'Two Track Rarity Fixture';
export const RARITY_YEAR = '2026';
export const RARITY_TRACK = 'Apply Rarity Here';
export const INTERVIEW_TRACKS = Array.from({ length: 18 }, (_, index) => `Rarity Outtakes Archive Track ${index + 1}`);

// Library-wide Loose Tracks: every row title and each section's title and count.
export const LIBRARY_WIDE_LOOSE_TRACKS = Object.freeze({
  titles: [RARITY_TRACK, ...INTERVIEW_TRACKS],
  sections: [{ title: 'Non-album rarity', count: 1 }, { title: 'Interviews', count: INTERVIEW_TRACKS.length }],
});
