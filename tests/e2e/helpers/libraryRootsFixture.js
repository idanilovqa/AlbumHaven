import { execFile } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { promisify } from 'node:util';

import {
  generatePlayableMp3Source,
  materializeTaggedAlbum,
  materializeTaggedTrack,
} from './libraryFilesystemWatcherFixture.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);

// Library roots chosen in Settings live as direct children of the app's folder-picker base. Each
// case owns uniquely named children of that base and removes exactly those.
const OWNED_PREFIX = 'Roots E2E ';

function assertOwnedRoot(pickerBase, folderName) {
  if (!folderName.startsWith(OWNED_PREFIX) || /[\\/]/u.test(folderName)) {
    throw new Error('Library-roots fixtures own only "Roots E2E" children of the picker base.');
  }
  const base = path.resolve(pickerBase);
  if (path.basename(base) !== 'settings-root-picker-fixture') {
    throw new Error('Library-roots fixtures require the app-owned folder-picker base.');
  }
  return path.join(base, folderName);
}

export function createLibraryRootsFixture(pickerBase) {
  const owned = new Set();
  let sourcePromise;
  const sourceRoot = fs.mkdtempSync(path.join(path.dirname(path.resolve(pickerBase)), '.roots-source-'));
  const playableSource = () => {
    sourcePromise ||= (async () => {
      const source = path.join(sourceRoot, 'source.mp3');
      await generatePlayableMp3Source(source);
      return source;
    })();
    return sourcePromise;
  };

  return {
    /** Create (empty) an owned folder that Settings can pick as a library root. */
    root(folderName) {
      const directory = assertOwnedRoot(pickerBase, folderName);
      fs.mkdirSync(directory, { recursive: true });
      owned.add(directory);
      return directory;
    },

    /**
     * Write a tagged album into `directory` (a folder inside an owned root). A null year writes an
     * empty year tag.
     */
    async album({ directory, artist, album, year, titles }) {
      const source = await playableSource();
      await materializeTaggedAlbum({
        stagingParent: sourceRoot,
        destination: directory,
        buildAlbum: async (staged) => {
          for (const [index, title] of titles.entries()) {
            await materializeTaggedTrack({
              source,
              destination: path.join(staged, `${String(index + 1).padStart(2, '0')} - ${title}.mp3`),
              metadata: {
                trackArtist: artist, albumArtist: artist, album, year: year ?? '', title, trackNumber: index + 1,
              },
            });
          }
        },
      });
      return directory;
    },

    /**
     * Write one folder (inside an owned root) holding any mix of tracks and images. Each track names its
     * own path below the folder, album, year and disc, so one folder can hold two editions or disc
     * subfolders. Each image is a solid square of `color`.
     */
    async folder({ directory, artist, tracks, images = [] }) {
      const source = await playableSource();
      await materializeTaggedAlbum({
        stagingParent: sourceRoot,
        destination: directory,
        buildAlbum: async (staged) => {
          for (const track of tracks) {
            const destination = path.join(staged, track.file);
            fs.mkdirSync(path.dirname(destination), { recursive: true });
            await materializeTaggedTrack({
              source,
              destination,
              metadata: {
                trackArtist: artist, albumArtist: artist, album: track.album, year: track.year, title: track.title,
                trackNumber: track.trackNumber, discTag: track.discTag || '1/1',
              },
            });
          }
          for (const image of images) {
            const destination = path.join(staged, image.file);
            fs.mkdirSync(path.dirname(destination), { recursive: true });
            await execFileAsync(resolvePlaywrightPython(process.env), ['-c',
              'from PIL import Image; import sys; edge = int(sys.argv[2]); Image.new("RGB", (edge, edge), sys.argv[3]).save(sys.argv[1])',
              destination, String(image.edge || 1400), image.color], { windowsHide: true });
          }
        },
      });
      return directory;
    },

    cleanup() {
      for (const directory of owned) {
        if (fs.existsSync(directory)) fs.rmSync(directory, { recursive: true, maxRetries: 10, retryDelay: 200 });
      }
      if (fs.existsSync(sourceRoot)) fs.rmSync(sourceRoot, { recursive: true, maxRetries: 10, retryDelay: 200 });
    },
  };
}

/** Rename an owned root away so it looks like an unplugged drive, and plug it back later. */
export function unplugOwnedRoot(directory) {
  if (!path.basename(directory).startsWith(OWNED_PREFIX)) throw new Error('Only an owned root can be unplugged.');
  const unplugged = `${directory} (unplugged)`;
  fs.renameSync(directory, unplugged);
  return { plugBack() { fs.renameSync(unplugged, directory); }, unplugged };
}
