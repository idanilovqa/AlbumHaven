import { execFile } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';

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

const WRITE_COVER_SCRIPT = `
import sys
from PIL import Image
Image.new("RGB", (600, 600), sys.argv[2]).save(sys.argv[1], format="JPEG")
`;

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

    /** A New Arrivals, a Hoard and a Main Library root for album moves. */
    moveRoots(prefix) {
      return {
        arrivals: this.root(`Roots E2E ${prefix} Arrivals`),
        hoard: this.root(`Roots E2E ${prefix} Hoard`),
        main: this.root(`Roots E2E ${prefix} Main`),
      };
    },

    /**
     * Write a tagged album into `directory` (a folder inside an owned root). A null year writes an
     * empty year tag. `cover` writes a folder cover.jpg in that colour.
     */
    async album({ directory, artist, album, year, titles, cover = null }) {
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
          if (cover) {
            await execFileAsync(resolvePlaywrightPython(process.env), [
              '-c', WRITE_COVER_SCRIPT, path.join(staged, 'cover.jpg'), cover,
            ], { windowsHide: true });
          }
        },
      });
      return directory;
    },

    /** Files directly or recursively inside `directory`, relative and sorted, for on-disk checks. */
    listFiles(directory) {
      if (!fs.existsSync(directory)) return [];
      return fs.readdirSync(directory, { recursive: true, withFileTypes: true })
        .filter((entry) => entry.isFile())
        .map((entry) => path.relative(directory, path.join(entry.parentPath ?? entry.path, entry.name)))
        .sort();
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
