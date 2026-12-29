import fs from 'node:fs';
import path from 'node:path';

import { generatePlayableMp3Source, materializeTaggedAlbum, materializeTaggedTrack } from './libraryFilesystemWatcherFixture.js';

// Writes one tagged, playable album into a test-owned library root folder before the
// root is added through Settings, so the production scan reads it like any library.
// `artist` is the album artist; each track names its own artist and title. A null `trackNumber` leaves its number tag empty.
export async function writeOwnedSourceAlbum(ownedRoot, { artist, album, tracks, folder = artist }) {
  const sourceRoot = fs.mkdtempSync(path.join(path.dirname(ownedRoot), '.source-album-'));
  try {
    const source = path.join(sourceRoot, 'source.mp3');
    await generatePlayableMp3Source(source);
    await materializeTaggedAlbum({
      stagingParent: path.dirname(ownedRoot),
      destination: path.join(ownedRoot, folder, album),
      buildAlbum: async albumFolder => {
        for (const [index, track] of tracks.entries()) {
          await materializeTaggedTrack({
            source,
            destination: path.join(albumFolder, `${String(index + 1).padStart(2, '0')} - ${track.title}.mp3`),
            metadata: { trackArtist: track.artist, albumArtist: artist, album, year: 2026, title: track.title,
              trackNumber: track.trackNumber === undefined ? index + 1 : track.trackNumber ?? '' },
          });
        }
      },
    });
  } finally {
    fs.rmSync(sourceRoot, { recursive: true });
  }
}

export function removeOwnedRoot(ownedRoot) {
  if (ownedRoot && fs.existsSync(ownedRoot)) fs.rmSync(ownedRoot, { recursive: true, maxRetries: 10, retryDelay: 200 });
}
