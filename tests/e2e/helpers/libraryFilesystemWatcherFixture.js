import { execFile } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { promisify } from 'node:util';
import { createRequire } from 'node:module';

import { resolveWritableFixtureMediaRoot } from './fixtureMediaRoot.js';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { executeFixtureSql, FIXTURE_LIBRARY_SQL } from './seriesTreeFixture.js';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');
const execFileAsync = promisify(execFile);
const WATCHER_FIXTURE_PROFILES = ['functional-core', 'synthetic-large-library', 'utility-problematic-files'];
const WATCHER_FIXTURE_DIRECTORIES = [
  'watcher-reconciliation',
  'watcher-artist-collation-curly',
  'watcher-grouped-feature-credit',
  'gallery-native-response-overlap',
  'generated-preview-storage',
  'disc-part-folder-duplicates',
  'problematic-files-missing-album',
  'watcher-problematic-live',
  'watcher-rule-gone',
  'auto-apply-first-cover',
  'problematic-files-owner-defects',
  'cue-structure-boundary',
  'missing-track-playback',
  'watcher-cover-shuffle',
  'watcher-full-size-art',
  'watcher-saved-covers',
  'watcher-viewer-arrows',
  'watcher-viewer-steps',
  'files-missing',
  'watcher-release-save',
  'cue-sheet-without-album',
  'lossless-formats-playback',
  'lossy-formats-playback',
  'damaged-audio-files',
  'problematic-gone-entry',
  'loose-entry-supposed-artist',
];

export function resolveWatcherFixtureMediaRoot(environment = process.env) {
  return resolveWritableFixtureMediaRoot(environment, { allowedProfiles: WATCHER_FIXTURE_PROFILES });
}

const RETAG_SCRIPT = `
import json
import sys
from pathlib import Path
from mutagen.apev2 import APEv2
from mutagen.id3 import ID3, ID3NoHeaderError, TALB, TCMP, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK, TSST, TXXX

track = Path(sys.argv[1])
try:
    tags = ID3(track)
except ID3NoHeaderError:
    tags = ID3()
for frame in ("TALB", "TCMP", "TDRC", "TIT2", "TPE1", "TPE2", "TPOS", "TRCK", "TSST", "TXXX:Album Rating"):
    tags.delall(frame)
if sys.argv[8] == "1":
    tags.delall("APIC")
# An empty value leaves its tag out: a file without artist, album or year tags.
for frame, value in ((TPE1, sys.argv[2]), (TPE2, sys.argv[3]), (TALB, sys.argv[4]), (TDRC, sys.argv[5])):
    if value:
        tags.add(frame(encoding=3, text=[value]))
tags.add(TIT2(encoding=3, text=[sys.argv[6]]))
tags.add(TRCK(encoding=3, text=[sys.argv[7]]))
tags.add(TPOS(encoding=3, text=[sys.argv[9]]))
if sys.argv[10] == "1":
    tags.add(TCMP(encoding=3, text=["1"]))
if sys.argv[11]:
    tags.add(TSST(encoding=3, text=[sys.argv[11]]))
# The album rating tag a tagger writes (1-10); empty leaves the file unrated.
if sys.argv[12]:
    tags.add(TXXX(encoding=3, desc="Album Rating", text=[sys.argv[12]]))
tags.save(track)
# APEv2 artist values: a tag value list is stored NUL-separated.
if sys.argv[13]:
    ape = APEv2()
    values = json.loads(sys.argv[13])
    ape["Artist"] = values
    ape["Album Artist"] = values
    ape.save(track)
if sys.argv[8] == "1" and ID3(track).getall("APIC"):
    raise RuntimeError("Watcher cover fixture still contains embedded artwork")
`;

const CREATE_LOCAL_ART_SCRIPT = `
import sys
from pathlib import Path
from PIL import Image

album = Path(sys.argv[1])
Image.new("RGB", (1200, 1200), "navy").save(album / "front-scan.jpg", format="JPEG")
Image.new("RGB", (2400, 2400), "red").save(album / "booklet-page.jpg", format="JPEG")
`;

// Distinct square album-root images, one per requested file name.
const CREATE_NAMED_LOCAL_ART_SCRIPT = `
import sys
from pathlib import Path
from PIL import Image

album = Path(sys.argv[1])
for index, name in enumerate(sys.argv[2:]):
    Image.new("RGB", (1000 + index * 100, 1000 + index * 100), (40 + index * 50, 90, 160)).save(album / name, format="JPEG")
`;

const REMOVE_SCAN_SOURCE_SCRIPT = `
import os
import sys

import psycopg

with psycopg.connect(os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"]) as connection:
    row = connection.execute(
        """
        update library.local_track_files
        set metadata = metadata #- '{scan_cache,source}'
        where private_path = %s
          and scan_cache_stale is false
        returning id
        """,
        (sys.argv[1],),
    ).fetchall()
    if len(row) != 1:
        raise RuntimeError("Expected exactly one active watcher-owned track file")
`;

// The app's first change-journal read only records where the drive's journal stands, so a
// catch-up case must not stop the app before that position is stored. A drive without a
// readable journal has no position: its catch-up reconciles whole roots at every start.
const AWAIT_CHANGE_JOURNAL_POSITION_SCRIPT = `
import os
import sys
import time

import psycopg

from music_app.services.ntfs_change_journal import ChangeJournalUnavailable, VolumeChangeJournal, volume_key

volume = volume_key(sys.argv[1])
try:
    with VolumeChangeJournal(volume) as journal:
        journal.cursor()
except ChangeJournalUnavailable as unavailable:
    print(f"no-journal {unavailable.reason}")
    sys.exit(0)
deadline = time.monotonic() + float(sys.argv[2])
with psycopg.connect(os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"], autocommit=True) as connection:
    while time.monotonic() < deadline:
        stored = connection.execute(
            "select 1 from library.change_journal_checkpoints where volume_key = %s", (volume,)
        ).fetchone()
        if stored:
            print("journal")
            sys.exit(0)
        time.sleep(0.5)
raise SystemExit(f"The app stored no change-journal position for {volume}")
`;

const GENERATE_PLAYABLE_MP3_SCRIPT = `
import sys
from pathlib import Path
from tests.e2e.support.isolatedLibraryApp import ensure_playable_loop_source

ensure_playable_loop_source(Path(sys.argv[1]))
`;

// A CUE image: one synthetic tone per track, each the same length (16-bit mono WAV).
const CREATE_CUE_IMAGE_SCRIPT = `
import math
import struct
import sys
import wave

destination, seconds, track_count = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
rate = 22050
with wave.open(destination, "wb") as image:
    image.setnchannels(1)
    image.setsampwidth(2)
    image.setframerate(rate)
    for track in range(track_count):
        step = 2 * math.pi * 220 * (track + 2) / rate
        image.writeframes(b"".join(
            struct.pack("<h", int(8000 * math.sin(step * sample))) for sample in range(rate * seconds)
        ))
`;

// CD-format noise (44.1 kHz stereo, 16 bit), which FLAC cannot shrink: a stream that needs a fast
// connection for its top step.
const CREATE_NOISE_CUE_IMAGE_SCRIPT = `
import array
import os
import sys
import wave

destination, seconds, track_count = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
rate = 44100
with wave.open(destination, "wb") as image:
    image.setnchannels(2)
    image.setsampwidth(2)
    image.setframerate(rate)
    for _second in range(seconds * track_count):
        samples = array.array("h", os.urandom(rate * 4))
        image.writeframes(array.array("h", (sample >> 2 for sample in samples)).tobytes())
`;

// Tracks 1-2 WavPack and 3-4 TTA, tagged with APEv2 by FFmpeg (owner decision 2026-12-11).
const CREATE_LOSSLESS_ALBUM_SCRIPT = `
import json
import sys
from pathlib import Path

from tests.py.lossless_formats_testing import LOSSLESS_ALBUM, LOSSY_ALBUM, LOSSY_ENCODERS, write_lossless_album

names, encoders = {"lossless": (LOSSLESS_ALBUM, None), "lossy": (LOSSY_ALBUM, LOSSY_ENCODERS)}[sys.argv[6]]
paths = write_lossless_album(Path(sys.argv[1]), artist=sys.argv[2], album=sys.argv[3], year=int(sys.argv[4]),
                             seconds=int(sys.argv[5]), names=names, encoders=encoders)
print(json.dumps([path.name for path in paths]))
`;

function normalizeOwnedDirectoryName(value) {
  const name = String(value || 'watcher-reconciliation').trim();
  if (!WATCHER_FIXTURE_DIRECTORIES.includes(name)) {
    throw new Error('Watcher fixture requires a runner-owned directory identity.');
  }
  return name;
}

function assertOwnedPath(mediaRoot, candidate, ownedDirectoryName = 'watcher-reconciliation') {
  const resolved = path.resolve(candidate);
  const ownedRoot = path.resolve(
    mediaRoot,
    'cases',
    normalizeOwnedDirectoryName(ownedDirectoryName),
  );
  const relative = path.relative(ownedRoot, resolved);
  if (relative === '..' || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
    throw new Error(`Watcher fixture path escaped its owned directory: ${resolved}`);
  }
  return resolved;
}

function watcherOwnedRoot(mediaRoot, fixtureDirectory = 'watcher-reconciliation') {
  if (!WATCHER_FIXTURE_DIRECTORIES.has(fixtureDirectory)) {
    throw new Error(`Unsupported watcher fixture directory: ${fixtureDirectory}`);
  }
  return path.resolve(mediaRoot, 'cases', fixtureDirectory);
}

export async function cleanupWatchedAlbumFixture({
  mediaRoot, ownedRoot, ownedDirectoryName = 'watcher-reconciliation',
  context, managedAppLifecycle, originalFailure,
}) {
  const expectedRoot = path.resolve(
    mediaRoot,
    'cases',
    normalizeOwnedDirectoryName(ownedDirectoryName),
  );
  if (path.resolve(ownedRoot) !== expectedRoot) throw new Error('Watcher cleanup requires its exact owned directory.');
  const cleanupFailures = [];
  try { await context.close(); } catch (error) { cleanupFailures.push(error); }
  // Q48 (owner, 2026-12-21): stop the app before its watched media goes. A deletion the running watcher sees
  // starts a targeted reconciliation that the app's stop then cuts off, leaving inventory the cleanup refuses
  // (#456 run 50880356922, FTC-PREVIEW-STORAGE).
  try { await managedAppLifecycle.stop(); } catch (error) { cleanupFailures.push(error); }
  try {
    // On Windows a just-stopped app's files can stay locked for a moment.
    if (fs.existsSync(expectedRoot)) fs.rmSync(expectedRoot, { recursive: true, maxRetries: 10, retryDelay: 200 });
  } catch (error) {
    cleanupFailures.push(error);
  }
  try {
    // The runner stops any app still running (after a failed stop), removes exactly its owned inventory,
    // then starts a replacement that cannot hydrate the deleted fixture rows.
    await managedAppLifecycle.cleanupWatcherFixture(ownedDirectoryName);
  } catch (error) {
    cleanupFailures.push(error);
  }
  if (cleanupFailures.length) {
    // Error codes only: messages here carry private fixture paths.
    console.error(`[watcher-fixture-cleanup] ${JSON.stringify(cleanupFailures.map((error) => ({
      name: error?.name, code: error?.code, syscall: error?.syscall,
    })))}`);
    const failures = [...(originalFailure ? [originalFailure] : []), ...cleanupFailures];
    try { await managedAppLifecycle.reportFailure(); } catch (reportFailure) { failures.push(reportFailure); }
    if (failures.length > 1) throw new AggregateError(failures, 'Watcher scenario and fixture cleanup failed.');
    throw cleanupFailures[0];
  }
  if (originalFailure) throw originalFailure;
}

async function retag(trackPath, {
  trackArtist, albumArtist, album, year, title, trackNumber,
  discTag = '1/1', removeEmbeddedArtwork = false, isCompilation = false, discSubtitle = '', albumRating = null, apeArtistValues = null,
}) {
  await execFileAsync(resolvePlaywrightPython(process.env), [
    '-c', RETAG_SCRIPT, trackPath, trackArtist, albumArtist, album, String(year), title,
    String(trackNumber),
    removeEmbeddedArtwork ? '1' : '0',
    discTag,
    isCompilation ? '1' : '0',
    discSubtitle,
    albumRating === null ? '' : String(albumRating),
    apeArtistValues ? JSON.stringify(apeArtistValues) : '',
  ], { encoding: 'utf8', windowsHide: true });
}

// A replacement app replays the removal of a watched album some seconds after it is ready, and every gallery opened
// before then starts over. A case that needs one unchanged gallery waits for the replay first.
export async function waitForReplayedLibraryChanges({ timeoutMs = 60_000 } = {}) {
  const deadline = Date.now() + timeoutMs;
  let waiting = 0;
  do {
    waiting = Number(await executeFixtureSql(
      `select count(*) from library.local_relation_dirty_albums where library_id = (${FIXTURE_LIBRARY_SQL})`));
    if (!waiting) return;
    await new Promise(resolve => setTimeout(resolve, 250));
  } while (Date.now() < deadline);
  throw new Error(`${waiting} changed albums were still waiting for their replay after ${timeoutMs} ms.`);
}

export async function awaitChangeJournalPosition(mediaRoot, { timeoutSeconds = 120 } = {}) {
  resolveIsolatedE2ESetupConnection(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL);
  const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), [
    '-c', AWAIT_CHANGE_JOURNAL_POSITION_SCRIPT, mediaRoot, String(timeoutSeconds),
  ], { encoding: 'utf8', windowsHide: true });
  return String(stdout).trim();
}

export async function generatePlayableMp3Source(destination) {
  await execFileAsync(resolvePlaywrightPython(process.env), [
    '-c', GENERATE_PLAYABLE_MP3_SCRIPT, destination,
  ], { encoding: 'utf8', windowsHide: true });
}

export async function materializeTaggedTrack({
  source,
  destination,
  metadata,
  retagTrack = retag,
}) {
  const stagedPath = `${destination}.pending`;
  if (fs.existsSync(stagedPath)) fs.rmSync(stagedPath);
  try {
    fs.copyFileSync(source, stagedPath);
    await retagTrack(stagedPath, metadata);
    fs.renameSync(stagedPath, destination);
  } catch (error) {
    if (fs.existsSync(stagedPath)) fs.rmSync(stagedPath);
    throw error;
  }
}

export async function materializeTaggedAlbum({ stagingParent, destination, buildAlbum }) {
  const stagingRoot = fs.mkdtempSync(path.join(stagingParent, '.watcher-album-'));
  const stagedAlbum = path.join(stagingRoot, 'album');
  try {
    fs.mkdirSync(stagedAlbum);
    await buildAlbum(stagedAlbum);
    fs.mkdirSync(path.dirname(destination), { recursive: true });
    fs.renameSync(stagedAlbum, destination);
  } finally {
    if (fs.existsSync(stagingRoot)) fs.rmSync(stagingRoot, { recursive: true });
  }
}

export async function createWatchedAlbumFixture(options = {}) {
  const mediaRoot = resolveWatcherFixtureMediaRoot();
  const ownedDirectoryName = normalizeOwnedDirectoryName(options.ownedDirectoryName);
  const ownedRoot = assertOwnedPath(
    mediaRoot,
    path.join(mediaRoot, 'cases', ownedDirectoryName),
    ownedDirectoryName,
  );
  try {
    return await buildWatchedAlbumFixture(options);
  } catch (originalFailure) {
    await cleanupWatchedAlbumFixture({
      mediaRoot, ownedRoot, ownedDirectoryName, context: options.context,
      managedAppLifecycle: options.managedAppLifecycle, originalFailure,
    });
  }
}

// One album as a single image file and an external CUE sheet that splits it into equal tracks. Without
// `sheetAlbumTags` the sheet names no performer, title or date, so its untagged image has no album.
export async function createWatchedCueAlbumFixture({
  artist, album, year, trackTitles, secondsPerTrack = 10, signal = 'tones', sheetAlbumTags = true,
  ownedDirectoryName = 'cue-structure-boundary', context, managedAppLifecycle,
}) {
  const imageScript = { tones: CREATE_CUE_IMAGE_SCRIPT, noise: CREATE_NOISE_CUE_IMAGE_SCRIPT }[signal];
  if (!imageScript) throw new Error(`no CUE image signal ${signal}`);
  const mediaRoot = resolveWatcherFixtureMediaRoot();
  const owned = normalizeOwnedDirectoryName(ownedDirectoryName);
  const ownedRoot = assertOwnedPath(mediaRoot, path.join(mediaRoot, 'cases', owned), owned);
  const cleanup = (options) => cleanupWatchedAlbumFixture({ mediaRoot, ownedRoot, ownedDirectoryName: owned, ...options });
  const imageName = `${album}.wav`;
  const timestamp = (seconds) => `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}:00`;
  const sheet = [
    ...(sheetAlbumTags ? [`PERFORMER "${artist}"`, `TITLE "${album}"`, `REM DATE ${year}`] : []),
    `FILE "${imageName}" WAVE`,
    ...trackTitles.flatMap((title, index) => [
      `  TRACK ${String(index + 1).padStart(2, '0')} AUDIO`,
      `    TITLE "${title}"`,
      `    INDEX 01 ${timestamp(index * secondsPerTrack)}`,
    ]),
    '',
  ].join('\n');
  try {
    if (fs.existsSync(ownedRoot)) fs.rmSync(ownedRoot, { recursive: true });
    const albumDirectory = assertOwnedPath(mediaRoot, path.join(ownedRoot, artist, album), owned);
    await materializeTaggedAlbum({
      stagingParent: path.dirname(mediaRoot),
      destination: albumDirectory,
      async buildAlbum(stagedAlbum) {
        await execFileAsync(resolvePlaywrightPython(process.env), [
          '-c', imageScript, path.join(stagedAlbum, imageName),
          String(secondsPerTrack), String(trackTitles.length),
        ], { encoding: 'utf8', windowsHide: true });
        fs.writeFileSync(path.join(stagedAlbum, `${album}.cue`), sheet, 'utf8');
      },
    });
    return { mediaRoot, albumDirectory, imageName, cleanup };
  } catch (originalFailure) {
    return cleanup({ context, managedAppLifecycle, originalFailure });
  }
}

// One folder holding `files` (name to bytes) as they are: no tags, and no sound a reader finds.
export async function createDamagedFilesFixture({ folder, files, ownedDirectoryName, context, managedAppLifecycle }) {
  const mediaRoot = resolveWatcherFixtureMediaRoot();
  const owned = normalizeOwnedDirectoryName(ownedDirectoryName);
  const ownedRoot = assertOwnedPath(mediaRoot, path.join(mediaRoot, 'cases', owned), owned);
  const cleanup = (options) => cleanupWatchedAlbumFixture({ mediaRoot, ownedRoot, ownedDirectoryName: owned, ...options });
  try {
    if (fs.existsSync(ownedRoot)) fs.rmSync(ownedRoot, { recursive: true });
    const directory = assertOwnedPath(mediaRoot, path.join(ownedRoot, folder), owned);
    await materializeTaggedAlbum({
      stagingParent: path.dirname(mediaRoot),
      destination: directory,
      async buildAlbum(staged) {
        for (const [name, bytes] of Object.entries(files)) {
          fs.mkdirSync(path.dirname(path.join(staged, name)), { recursive: true });
          fs.writeFileSync(path.join(staged, name), bytes);
        }
      },
    });
    return { directory, pathOf: (name) => path.join(directory, name), cleanup };
  } catch (originalFailure) {
    return cleanup({ context, managedAppLifecycle, originalFailure });
  }
}

// One album of WavPack and TTA tracks (`formats: 'lossy'`: an Ogg Vorbis, an Ogg Opus and an AAC track), `seconds` each.
export async function createWatchedLosslessAlbumFixture({
  artist, album, year, seconds, formats = 'lossless', ownedDirectoryName = `${formats}-formats-playback`, context,
  managedAppLifecycle,
}) {
  const mediaRoot = resolveWatcherFixtureMediaRoot();
  const owned = normalizeOwnedDirectoryName(ownedDirectoryName);
  const ownedRoot = assertOwnedPath(mediaRoot, path.join(mediaRoot, 'cases', owned), owned);
  const cleanup = (options) => cleanupWatchedAlbumFixture({ mediaRoot, ownedRoot, ownedDirectoryName: owned, ...options });
  try {
    if (fs.existsSync(ownedRoot)) fs.rmSync(ownedRoot, { recursive: true });
    const albumDirectory = assertOwnedPath(mediaRoot, path.join(ownedRoot, artist, album), owned);
    let fileNames = [];
    await materializeTaggedAlbum({
      stagingParent: path.dirname(mediaRoot),
      destination: albumDirectory,
      async buildAlbum(stagedAlbum) {
        const { stdout } = await execFileAsync(resolvePlaywrightPython(process.env), [
          '-c', CREATE_LOSSLESS_ALBUM_SCRIPT, stagedAlbum, artist, album, String(year), String(seconds), formats,
        ], { encoding: 'utf8', windowsHide: true });
        fileNames = JSON.parse(stdout);
      },
    });
    return { mediaRoot, albumDirectory, fileNames, cleanup };
  } catch (originalFailure) {
    return cleanup({ context, managedAppLifecycle, originalFailure });
  }
}

// Call only while the managed application is stopped.
export async function stageLegacyTrackFileWithoutScanSource(trackPath) {
  resolveIsolatedE2ESetupConnection(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL);
  const mediaRoot = resolveWritableFixtureMediaRoot(process.env);
  const ownedPath = assertOwnedPath(mediaRoot, trackPath);
  await execFileAsync(resolvePlaywrightPython(process.env), [
    '-c',
    REMOVE_SCAN_SOURCE_SCRIPT,
    ownedPath,
  ], { encoding: 'utf8', windowsHide: true });
}

async function buildWatchedAlbumFixture({
  artist = 'Watcher Reconciliation Artist',
  trackArtist = artist,
  albumArtist = artist,
  album = 'Watcher Reconciliation Album',
  albumFolderName = album,
  year = 2004,
  trackTitles = ['Watcher First Signal', 'Watcher Second Signal'],
  trackArtists = null,
  discNumbers = null,
  discFolderName = null,
  discSubtitles = null,
  trackAlbums = null,
  trackNumbers = null,
  isCompilation = false,
  albumRating = null,
  removeEmbeddedArtwork = false,
  createLocalArt = false,
  localArtNames = [],
  ownedDirectoryName = 'watcher-reconciliation',
} = {}) {
  const mediaRoot = resolveWatcherFixtureMediaRoot();
  const normalizedOwnedDirectoryName = normalizeOwnedDirectoryName(ownedDirectoryName);
  const ownedRoot = assertOwnedPath(
    mediaRoot,
    path.join(mediaRoot, 'cases', normalizedOwnedDirectoryName),
    normalizedOwnedDirectoryName,
  );
  if (fs.existsSync(ownedRoot)) fs.rmSync(ownedRoot, { recursive: true });
  const createAlbum = async ({
    album: albumName,
    folderName = albumName,
    year: albumYear,
    trackTitles: titles,
    trackArtist: defaultTrackArtist = trackArtist,
    trackArtists: albumTrackArtists = null,
    albumArtist: albumOwner = albumArtist,
    discNumbers: albumDiscNumbers = discNumbers,
    discFolderName: albumDiscFolderName = discFolderName,
    localArtNames: albumLocalArtNames = localArtNames,
    discSubtitles: albumDiscSubtitles = discSubtitles,
    // Per-track album tags: a disc folder can belong to another album (an album holding only some discs).
    trackAlbums: albumTrackAlbums = null,
    // Per-track number tags; by default the tracks are numbered 1..N in order.
    trackNumbers: albumTrackNumbers = null,
    // Disc folders are "CD1", "CD2"... unless an album names them otherwise ("Часть 1", "Part 2").
    discFolderPrefix = 'CD',
    isCompilation: albumCompilation = false,
    // APEv2 Artist and Album Artist values, written NUL-separated beside the ID3 tag.
    apeArtistValues = null,
  }) => {
    const directory = assertOwnedPath(
      mediaRoot,
      path.join(ownedRoot, artist, folderName),
      normalizedOwnedDirectoryName,
    );
    const createdTracks = [];
    const normalizedDiscNumbers = titles.map((_, index) => Number(albumDiscNumbers?.[index]) || 1);
    const discTotal = Math.max(...normalizedDiscNumbers);
    const sourceRoot = fs.mkdtempSync(path.join(path.dirname(mediaRoot), '.watcher-source-'));
    try {
      const source = path.join(sourceRoot, 'source.mp3');
      await generatePlayableMp3Source(source);
      await materializeTaggedAlbum({
        stagingParent: path.dirname(mediaRoot),
        destination: directory,
        async buildAlbum(stagedAlbum) {
          if (createLocalArt) {
            await execFileAsync(resolvePlaywrightPython(process.env), [
              '-c', CREATE_LOCAL_ART_SCRIPT, stagedAlbum,
            ], { encoding: 'utf8', windowsHide: true });
          }
          if (albumLocalArtNames.length) {
            await execFileAsync(resolvePlaywrightPython(process.env), [
              '-c', CREATE_NAMED_LOCAL_ART_SCRIPT, stagedAlbum, ...albumLocalArtNames,
            ], { encoding: 'utf8', windowsHide: true });
          }
          for (const [index, title] of titles.entries()) {
            const discNumber = normalizedDiscNumbers[index];
            const filename = `${String(index + 1).padStart(2, '0')} - ${title}.mp3`;
            const relativePath = discTotal > 1
              ? path.join(albumDiscFolderName ? albumDiscFolderName(discNumber) : `${discFolderPrefix}${discNumber}`, filename)
              : filename;
            const destination = assertOwnedPath(
              mediaRoot,
              path.join(directory, relativePath),
              normalizedOwnedDirectoryName,
            );
            const stagedDestination = path.join(stagedAlbum, relativePath);
            fs.mkdirSync(path.dirname(stagedDestination), { recursive: true });
            await materializeTaggedTrack({
              source,
              destination: stagedDestination,
              metadata: {
                trackArtist: albumTrackArtists?.[index] || defaultTrackArtist,
                albumArtist: albumOwner,
                album: albumTrackAlbums?.[index] || albumName,
                year: albumYear,
                title,
                trackNumber: albumTrackNumbers?.[index] ?? index + 1,
                discTag: `${discNumber}/${discTotal}`,
                discSubtitle: albumDiscSubtitles?.[index] || '',
                removeEmbeddedArtwork,
                isCompilation: albumCompilation,
                albumRating,
                apeArtistValues,
              },
            });
            createdTracks.push({
              filename, title, path: destination, discNumber, discTotal,
              discSubtitle: albumDiscSubtitles?.[index] || '',
            });
          }
        },
      });
    } finally {
      if (fs.existsSync(sourceRoot)) fs.rmSync(sourceRoot, { recursive: true });
    }
    return { album: albumName, year: albumYear, albumDirectory: directory, tracks: createdTracks };
  };
  const target = await createAlbum({
    album,
    folderName: albumFolderName,
    year,
    trackTitles,
    trackArtists,
    discNumbers,
    discSubtitles,
    trackAlbums,
    trackNumbers,
    isCompilation,
  });
  const albumDirectory = target.albumDirectory;
  const tracks = target.tracks;
  return {
    mediaRoot,
    artist,
    album,
    year,
    albumDirectory,
    tracks,
    async renameTrack(index, title) {
      const track = tracks[index];
      await retag(track.path, {
        trackArtist, albumArtist, album, year, title, trackNumber: index + 1,
        discTag: `${track.discNumber}/${track.discTotal}`,
        discSubtitle: track.discSubtitle,
        removeEmbeddedArtwork,
        isCompilation,
      });
      track.title = title;
    },
    // An external tag editor rewrites one track with a different (or an empty) year.
    async retagTrackYear(index, trackYear) {
      const track = tracks[index];
      await retag(track.path, {
        trackArtist, albumArtist, album, year: trackYear, title: track.title, trackNumber: index + 1,
        discTag: `${track.discNumber}/${track.discTotal}`,
        discSubtitle: track.discSubtitle,
        removeEmbeddedArtwork,
        isCompilation,
      });
    },
    // Moves one track into another album on disk (the watcher then reports the album as split).
    async retagTrackAlbum(index, albumName) {
      const track = tracks[index];
      await retag(track.path, {
        trackArtist, albumArtist, album: albumName, year, title: track.title, trackNumber: index + 1,
        discTag: `${track.discNumber}/${track.discTotal}`,
        removeEmbeddedArtwork,
        isCompilation,
      });
    },
    createSiblingAlbum(options) {
      return createAlbum(options);
    },
    deleteTrack(index) {
      fs.rmSync(assertOwnedPath(mediaRoot, tracks[index].path, normalizedOwnedDirectoryName));
    },
    deleteAlbum() {
      fs.rmSync(albumDirectory, { recursive: true });
    },
    // Removes this album and every sibling created beside it (the artist's whole owned folder).
    deleteArtistFolder() {
      const artistDirectory = assertOwnedPath(mediaRoot, path.join(ownedRoot, artist), normalizedOwnedDirectoryName);
      if (artistDirectory === ownedRoot) throw new Error('An artist folder needs an artist name.');
      fs.rmSync(artistDirectory, { recursive: true });
    },
    cleanup(options) {
      return cleanupWatchedAlbumFixture({
        mediaRoot,
        ownedRoot,
        ownedDirectoryName: normalizedOwnedDirectoryName,
        ...options,
      });
    },
  };
}
