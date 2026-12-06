import { execFile, execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';

import { resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);

const READ_ALBUM_TAGS_SCRIPT = `
import json
import sys
from pathlib import Path

from mutagen.id3 import ID3

album_dir = Path(sys.argv[1])
records = []
for track_path in sorted(album_dir.glob("*.mp3")):
    album_frame = ID3(track_path).get("TALB")
    records.append({
        "filename": track_path.name,
        "albumValues": [str(value) for value in album_frame.text] if album_frame else [],
    })
print(json.dumps(records))
`;

const READ_COMPLETE_TAG_SNAPSHOTS_SCRIPT = `
import json
import sys
from pathlib import Path

from mutagen.id3 import ID3

album_dir = Path(sys.argv[1])
records = []
for track_path in sorted(album_dir.glob("*.mp3")):
    tags = ID3(track_path)
    frames = {}
    for frame_key in sorted(tags.keys()):
        frame = tags[frame_key]
        text = getattr(frame, "text", None)
        frames[frame_key] = (
            [str(value) for value in text]
            if text is not None
            else [str(frame)]
        )
    records.append({
        "filename": track_path.name,
        "frames": frames,
    })
print(json.dumps(records, sort_keys=True))
`;

async function runGeneratedMp3TagScript({ artist, album, script, allowedProfiles }) {
  const mediaRoot = resolveWritableFixtureMediaRoot(process.env, { allowedProfiles });
  const preparedMediaRoot = process.env.ALBUM_HAVEN_FIXTURE_PROFILE === 'synthetic-large-library'
    && !String(process.env.ALBUM_HAVEN_E2E_WRITABLE_MEDIA_ROOT || '').trim()
    ? path.join(mediaRoot, 'writable')
    : mediaRoot;
  const albumDirectory = path.join(
    preparedMediaRoot,
    artist,
    album,
  );
  const { stdout } = await execFileAsync(
    resolvePlaywrightPython(process.env),
    ['-c', script, albumDirectory],
    { encoding: 'utf8', windowsHide: true },
  );
  return JSON.parse(stdout);
}

const READ_ALBUM_TAGS_UNDER_ROOT_SCRIPT = `
import json
import sys
from pathlib import Path

from mutagen.id3 import ID3

root = Path(sys.argv[1])
records = []
for track_path in sorted(root.rglob("*.mp3"), key=lambda path: path.name):
    album_frame = ID3(track_path).get("TALB")
    records.append({
        "filename": track_path.name,
        "albumValues": [str(value) for value in album_frame.text] if album_frame else [],
    })
print(json.dumps(records))
`;

/**
 * TALB of every MP3 anywhere under a folder outside the fixture media root, such as an owned library
 * root, by file name; a save may have moved files into another album folder.
 */
export async function readMp3AlbumTagsUnderRoot(rootDirectory) {
  const { stdout } = await execFileAsync(
    resolvePlaywrightPython(process.env),
    ['-c', READ_ALBUM_TAGS_UNDER_ROOT_SCRIPT, rootDirectory],
    { encoding: 'utf8', windowsHide: true },
  );
  return JSON.parse(stdout);
}

export async function readGeneratedMp3AlbumTags({ artist, album, allowedProfiles }) {
  return runGeneratedMp3TagScript({
    artist,
    album,
    allowedProfiles,
    script: READ_ALBUM_TAGS_SCRIPT,
  });
}

export async function readGeneratedMp3TagSnapshots({ artist, album, allowedProfiles }) {
  return runGeneratedMp3TagScript({
    artist,
    album,
    allowedProfiles,
    script: READ_COMPLETE_TAG_SNAPSHOTS_SCRIPT,
  });
}

export function changedId3Frames(beforeSnapshots, afterSnapshots) {
  const beforeByFilename = new Map(
    beforeSnapshots.map((snapshot) => [snapshot.filename, snapshot.frames]),
  );
  const afterByFilename = new Map(
    afterSnapshots.map((snapshot) => [snapshot.filename, snapshot.frames]),
  );
  const filenames = [...new Set([
    ...beforeByFilename.keys(),
    ...afterByFilename.keys(),
  ])].sort((left, right) => left.localeCompare(right));
  return filenames.map((filename) => {
    const beforeFrames = beforeByFilename.get(filename) || {};
    const afterFrames = afterByFilename.get(filename) || {};
    const frameKeys = [...new Set([
      ...Object.keys(beforeFrames),
      ...Object.keys(afterFrames),
    ])].sort((left, right) => left.localeCompare(right));
    return {
      filename,
      changedFrames: frameKeys.filter((frameKey) => (
        JSON.stringify(beforeFrames[frameKey] ?? null)
        !== JSON.stringify(afterFrames[frameKey] ?? null)
      )),
    };
  });
}

// An unwritable file stays in the library (the watcher sees no change), so a save fails at its write while the
// track keeps its place for a retry once write access returns.
export function temporarilyMakeGeneratedMp3Unwritable({ artist, album, filename }) {
  const mediaRoot = resolveWritableFixtureMediaRoot(process.env);
  const sourcePath = path.resolve(mediaRoot, String(artist), String(album), String(filename));
  const relativePath = path.relative(mediaRoot, sourcePath);
  const isContained = relativePath !== ''
    && !relativePath.startsWith(`..${path.sep}`)
    && !path.isAbsolute(relativePath);
  if (
    !isContained
    || path.extname(sourcePath).toLowerCase() !== '.mp3'
    || path.basename(sourcePath) !== String(filename)
    || !fs.statSync(sourcePath).isFile()
  ) {
    throw new Error('Refusing to alter a path that is not a test-owned generated MP3 fixture.');
  }
  denyFileWrites(sourcePath);
  let restored = false;
  return {
    sourcePath,
    restore() {
      if (restored) return;
      allowFileWrites(sourcePath);
      restored = true;
    },
  };
}

const EVERYONE_SID = '*S-1-1-0';

// A real media-write failure for a file that stays in the library: the file system refuses the write. On Windows the
// read-only flag no longer does this, because a save clears the flag on the file it writes (owner-approved
// 2026-12-02), so an ACL entry denying write and append data refuses it with "Access is denied" while reads still
// work; elsewhere the file loses its write bits.
export function denyFileWrites(filePath) {
  if (process.platform === 'win32') {
    execFileSync('icacls', [filePath, '/deny', `${EVERYONE_SID}:(WD,AD)`], { stdio: 'ignore', windowsHide: true });
  } else {
    fs.chmodSync(filePath, fs.statSync(filePath).mode & ~0o222);
  }
}

export function allowFileWrites(filePath) {
  if (process.platform === 'win32') {
    execFileSync('icacls', [filePath, '/remove:d', EVERYONE_SID], { stdio: 'ignore', windowsHide: true });
  } else {
    fs.chmodSync(filePath, fs.statSync(filePath).mode | 0o200);
  }
}

export function temporarilyMakeGeneratedMp3Unavailable({ artist, album, filename }) {
  const mediaRoot = resolveWritableFixtureMediaRoot(process.env);
  const sourcePath = path.resolve(mediaRoot, String(artist), String(album), String(filename));
  const relativePath = path.relative(mediaRoot, sourcePath);
  const isContained = relativePath !== ''
    && !relativePath.startsWith(`..${path.sep}`)
    && !path.isAbsolute(relativePath);
  if (
    !isContained
    || path.extname(sourcePath).toLowerCase() !== '.mp3'
    || path.basename(sourcePath) !== String(filename)
    || !fs.statSync(sourcePath).isFile()
  ) {
    throw new Error('Refusing to alter a path that is not a test-owned generated MP3 fixture.');
  }
  const unavailablePath = `${sourcePath}.temporarily-unavailable-${process.pid}`;
  if (fs.existsSync(unavailablePath)) {
    throw new Error(`Temporary generated MP3 path already exists: ${unavailablePath}`);
  }
  fs.renameSync(sourcePath, unavailablePath);
  fs.mkdirSync(sourcePath);
  let restored = false;
  return {
    sourcePath,
    restore() {
      if (restored) return;
      if (!fs.statSync(sourcePath).isDirectory()) {
        throw new Error('Generated MP3 write blocker was unexpectedly replaced.');
      }
      fs.rmdirSync(sourcePath);
      fs.renameSync(unavailablePath, sourcePath);
      restored = true;
    },
  };
}

const ALBUM_TAG_SCRIPT = `
import json
import sys

from mutagen.id3 import ID3, TALB

path = sys.argv[1]
tags = ID3(path)
if sys.argv[2] == "write":
    tags.delall("TALB")
    if sys.argv[3]:
        tags.add(TALB(encoding=3, text=[sys.argv[3]]))
    tags.save(path)
frame = ID3(path).get("TALB")
print(json.dumps([str(value) for value in frame.text] if frame else []))
`;

/** The TALB values of one MP3 outside the fixture media root (an owned library root), read from disk. */
export async function readMp3AlbumTag(filePath) {
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', ALBUM_TAG_SCRIPT, filePath, 'read', ''],
    { encoding: 'utf8', windowsHide: true });
  return JSON.parse(stdout);
}

/**
 * Change one owned MP3's Album tag from outside the app, as another tag editor would; an empty album removes
 * the tag. Only for files under an owned library root.
 */
export async function writeMp3AlbumTagOutsideApp(filePath, album) {
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), ['-c', ALBUM_TAG_SCRIPT, filePath, 'write', album],
    { encoding: 'utf8', windowsHide: true });
  return JSON.parse(stdout);
}
