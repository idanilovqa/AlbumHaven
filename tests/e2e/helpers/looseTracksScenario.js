import fs from 'node:fs';
import path from 'node:path';

import { resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';

// What the looseTracks fixture scenario (tests/ci/fixture-scenarios.json) seeds before the app starts, as the
// pages show it: one Non-album rarity whose sibling stays in its album, and a whole album of Interviews.
export const RARITY_ARTIST = 'E2E Rarity Artist';
export const RARITY_ALBUM = 'Two Track Rarity Fixture';
export const RARITY_YEAR = '2026';
export const RARITY_TRACK = 'Apply Rarity Here';
export const INTERVIEW_ALBUM = 'Rarity Outtakes Archive';
export const INTERVIEW_TRACKS = Array.from({ length: 18 }, (_, index) => `Rarity Outtakes Archive Track ${index + 1}`);

// Library-wide Loose Tracks: every row title and each section's title and count.
export const LIBRARY_WIDE_LOOSE_TRACKS = Object.freeze({
  titles: [RARITY_TRACK, ...INTERVIEW_TRACKS],
  sections: [{ title: 'Non-album rarity', count: 1 }, { title: 'Interviews', count: INTERVIEW_TRACKS.length }],
});

// The seeded Interview whose file LIB-011 deletes on disk, relative to the case's own fixture media copy.
export const DELETED_INTERVIEW = Object.freeze({
  title: INTERVIEW_TRACKS[17],
  mediaPath: ['Various Artists', 'Rarity Outtakes Archive', '18 - Track 18.mp3'],
});

// Deletes a seeded loose track's file from this case's fixture media copy, as a user deleting it on disk would;
// the runner restores the media before the next case.
export function deleteSeededLooseTrackFile({ mediaPath }) {
  const mediaRoot = resolveWritableFixtureMediaRoot();
  const file = path.resolve(mediaRoot, ...mediaPath);
  const relative = path.relative(mediaRoot, file);
  if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) {
    throw new Error('A seeded loose track must stay inside the fixture media root.');
  }
  fs.rmSync(file);
}
