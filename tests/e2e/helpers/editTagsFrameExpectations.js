import { expect } from '@playwright/test';

// Owner (2026-11-29): an "immediately" or "never shows" check must catch a wrong state that lasts one frame.
// These read the per-frame recordings of the Album Details, notification and gallery recorders.

// Optimistic edits change what they change within 150 ms of the Save click, with 200 ms of grace (FTC-TAGS-034).
export const OPTIMISTIC_BUDGET_MS = 150 + 200;

// A split notification opens the release chooser and never paints Cover Look Up; any other opens Cover Look Up
// for its own album and never paints the chooser.
export function expectOnlyNotificationSurface(frames, surface, { album, notAlbum } = {}) {
  const other = surface === 'chooser' ? 'lookup' : 'chooser';
  expect(frames.some(frame => frame[surface]), `The notification never showed its ${surface}.`).toBe(true);
  expect(frames.filter(frame => frame[other]).map(({ at }) => at),
    `The notification painted the ${other} (ms after the click).`).toEqual([]);
  const firstShown = frames.findIndex(frame => frame[surface]);
  expect(frames.slice(firstShown).filter(frame => !frame[surface]).map(({ at }) => at),
    `The ${surface} went away again.`).toEqual([]);
  if (surface === 'lookup') {
    const subtitles = [...new Set(frames.filter(frame => frame.lookup).map(({ subtitle }) => subtitle))];
    for (const subtitle of subtitles) {
      if (album) expect(subtitle, 'Cover Look Up opened for another album.').toContain(album);
      if (notAlbum) expect(subtitle, 'Cover Look Up opened for the split release.').not.toContain(notAlbum);
    }
  }
}

// Every frame in which the opened Album Details lists tracks lists exactly ``rows`` (number, title and the
// artist under the title): no partial, reordered, renumbered or wrongly credited list, even for one frame.
export function expectEveryAlbumDetailsFrame(frames, { title, rows }) {
  const listed = frames.filter(frame => frame.visible && frame.rows?.length);
  expect(listed.length, 'Album Details never listed its tracks.').toBeGreaterThan(0);
  const wrong = listed
    .filter(frame => (title && !frame.title.includes(title)) || JSON.stringify(frame.rows) !== JSON.stringify(rows))
    .map(({ at, title: shownTitle, rows: shown }) => ({ at: Math.round(at), title: shownTitle, rows: shown }));
  expect(wrong, 'Album Details drew another track list before or after the right one.').toEqual([]);
}

// From ``since`` on, the first frame matching ``shows`` comes within the budget and no later frame differs.
export function expectShownWithinBudgetAndKept(frames, shows, what, { since = 0, within = OPTIMISTIC_BUDGET_MS } = {}) {
  const later = frames.filter(frame => frame.at >= since);
  const first = later.findIndex(shows);
  expect(first, `${what} never showed; the last frames: ${JSON.stringify(later.slice(-2)).slice(0, 2000)}`)
    .toBeGreaterThanOrEqual(0);
  expect(later[first].at - since, `${what} showed too long after the click.`).toBeLessThanOrEqual(within);
  expect(later.slice(first).filter(frame => !shows(frame)).map(({ at, ...shown }) => ({ at: Math.round(at), ...shown })),
    `${what} went away again.`).toEqual([]);
}

// UI-5 #3 (owner, 11-11): while the server searches the card says Searching; Queued only before a search has
// started, Downloading only while art downloads after a save. ``labels`` are the distinct labels in order.
export function expectTruthfulSearchLabels(labels, { finished }) {
  const sequence = labels.map(({ label }) => label);
  expect(sequence[0], 'The running lookup never said Searching.').toBe('Searching');
  const finishedAt = sequence.findIndex(label => finished.test(label));
  const searching = finishedAt < 0 ? sequence : sequence.slice(0, finishedAt);
  expect(searching.filter(label => label !== 'Searching'),
    'The card showed another label while the lookup was searching.').toEqual([]);
  expect(sequence.filter(label => label === 'Queued' || label === 'Downloading'),
    'The card showed Queued or Downloading for a search that had started and saved nothing.').toEqual([]);
}
