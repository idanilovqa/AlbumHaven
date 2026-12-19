const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

function assertMediaRoots(sourceMediaRoot, writableMediaRoot) {
  const sourceRoot = path.resolve(String(sourceMediaRoot || '').trim());
  const writableRoot = path.resolve(String(writableMediaRoot || '').trim());
  if (sourceRoot === writableRoot) {
    throw new Error('functional source and writable media roots must be distinct');
  }
  if (path.basename(sourceRoot).toLowerCase() !== 'media'
    || path.basename(writableRoot).toLowerCase() !== 'media'
    || path.basename(path.dirname(writableRoot)).toLowerCase() !== 'shared') {
    throw new Error('functional checkpoint paths must be source and shared writable media roots');
  }
  const sourceToWritable = path.relative(sourceRoot, writableRoot);
  const writableToSource = path.relative(writableRoot, sourceRoot);
  if ((!sourceToWritable.startsWith('..') && !path.isAbsolute(sourceToWritable))
    || (!writableToSource.startsWith('..') && !path.isAbsolute(writableToSource))) {
    throw new Error('functional source and writable media roots must not overlap');
  }
  for (const [label, root] of [['source', sourceRoot], ['writable', writableRoot]]) {
    const stats = fs.lstatSync(root, { throwIfNoEntry: false });
    if (!stats?.isDirectory() || stats.isSymbolicLink()) {
      throw new Error(`functional ${label} media root must be a normal directory`);
    }
  }
  return { sourceRoot, writableRoot };
}

function sha256(filePath) {
  const hash = crypto.createHash('sha256');
  hash.update(fs.readFileSync(filePath));
  return hash.digest('hex');
}

// `known`: hashes stored for this tree by path; a file that still has the stored size and modified time keeps
// its stored hash instead of being read again.
function inventoryTree(root, { hash = true, known = new Map() } = {}) {
  const files = new Map();
  const directories = [];
  const canonicalPaths = new Set();
  const visit = (directory, relativeDirectory = '') => {
    const entries = fs.readdirSync(directory, { withFileTypes: true })
      .sort((left, right) => left.name.localeCompare(right.name, 'en'));
    for (const entry of entries) {
      const relativePath = relativeDirectory
        ? `${relativeDirectory}/${entry.name}`
        : entry.name;
      const canonical = relativePath.toLowerCase();
      if (canonicalPaths.has(canonical)) {
        throw new Error(`functional media contains a canonical path collision: ${relativePath}`);
      }
      canonicalPaths.add(canonical);
      const absolutePath = path.join(directory, entry.name);
      const stats = fs.lstatSync(absolutePath, { bigint: true });
      if (stats.isSymbolicLink()) {
        throw new Error(`functional media links are forbidden: ${relativePath}`);
      }
      if (stats.isDirectory()) {
        directories.push(relativePath);
        visit(absolutePath, relativePath);
      } else if (stats.isFile()) {
        const stored = known.get(relativePath);
        const reusable = stored && stored.size === Number(stats.size) && stored.mtimeNs === String(stats.mtimeNs);
        files.set(relativePath, {
          absolutePath,
          size: Number(stats.size),
          // Kept exactly: the app's playback caches key a file by its size and modified time, so a restored
          // file must keep both or the prepared cache rows go stale (P9-CI-033).
          mtimeNs: stats.mtimeNs,
          sha256: !hash ? null : reusable ? stored.sha256 : sha256(absolutePath),
          read: hash && !reusable,
        });
      } else {
        throw new Error(`functional media entry type is forbidden: ${relativePath}`);
      }
    }
  };
  visit(root);
  return { files, directories };
}

function containedPath(root, relativePath) {
  const resolved = path.resolve(root, ...relativePath.split('/'));
  const relative = path.relative(root, resolved);
  if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) {
    throw new Error(`functional media path escapes its root: ${relativePath}`);
  }
  return resolved;
}

function pruneEmptyDirectories(root, directories) {
  for (const relativePath of [...directories].sort((left, right) => right.length - left.length)) {
    const directory = containedPath(root, relativePath);
    if (fs.existsSync(directory) && fs.readdirSync(directory).length === 0) {
      fs.rmdirSync(directory);
    }
  }
}

function sameFile(left, right) {
  return Boolean(left && right)
    && left.size === right.size && left.mtimeNs === right.mtimeNs && left.sha256 === right.sha256;
}

// Gives a copied file its source's modified time. Windows copies keep it to the 100 ns; elsewhere it is
// set again from the time in seconds, which a file system holds exactly only when the source's time came
// the same way (or is whole). A time that still differs fails the restore rather than leave a file the
// prepared cache rows no longer match.
function keepModifiedTime(mtimeNs, destination) {
  const modified = () => fs.statSync(destination, { bigint: true }).mtimeNs;
  if (modified() === mtimeNs) return;
  const seconds = Number(mtimeNs) / 1e9;
  fs.utimesSync(destination, seconds, seconds);
  if (modified() !== mtimeNs) {
    throw new Error(`functional media copy did not keep the modified time: ${destination}`);
  }
}

function copyWithModifiedTime(sourceFile, destination) {
  fs.copyFileSync(sourceFile.absolutePath, destination);
  keepModifiedTime(sourceFile.mtimeNs, destination);
}

function verifyMediaTree(sourceMediaRoot, writableMediaRoot) {
  const { sourceRoot, writableRoot } = assertMediaRoots(sourceMediaRoot, writableMediaRoot);
  const source = inventoryTree(sourceRoot);
  const writable = inventoryTree(writableRoot);
  if (source.files.size !== writable.files.size) {
    throw new Error('functional writable media differs from the source file count');
  }
  for (const [relativePath, sourceFile] of source.files) {
    if (!sameFile(writable.files.get(relativePath), sourceFile)) {
      throw new Error(`functional writable media differs: ${relativePath}`);
    }
  }
  return { files: source.files.size };
}

// The source tree a restore returns to is not written during a run, so its hashes are stored once beside the
// run's work (`inventoryPath`, under RUNNER_TEMP) and read back by later restores (P9-CI-033). A file whose
// size or modified time moved is read again, and the stored inventory follows it.
function storedSourceInventory(sourceRoot, inventoryPath) {
  if (!inventoryPath) return inventoryTree(sourceRoot);
  let known = new Map();
  if (fs.existsSync(inventoryPath)) {
    const stored = JSON.parse(fs.readFileSync(inventoryPath, 'utf8'));
    if (stored.root === sourceRoot) known = new Map(stored.files.map((file) => [file.path, file]));
  }
  const source = inventoryTree(sourceRoot, { known });
  if (known.size !== source.files.size || [...source.files.values()].some((file) => file.read)) {
    fs.mkdirSync(path.dirname(inventoryPath), { recursive: true });
    fs.writeFileSync(inventoryPath, JSON.stringify({
      root: sourceRoot,
      files: [...source.files].map(([relativePath, file]) => ({
        path: relativePath, size: file.size, mtimeNs: String(file.mtimeNs), sha256: file.sha256,
      })),
    }));
  }
  return source;
}

// After a restore: the writable tree holds the source's paths, and every repaired file matches its source.
// The files the restore left alone were compared byte for byte a moment before.
function verifyRestoredPaths(source, writableRoot, changed) {
  const writable = inventoryTree(writableRoot, { hash: false });
  if (writable.files.size !== source.files.size
    || [...source.files.keys()].some((relativePath) => !writable.files.has(relativePath))) {
    throw new Error('functional writable media differs from the source paths after the restore');
  }
  for (const relativePath of changed) {
    const sourceFile = source.files.get(relativePath);
    if (!sourceFile) continue;
    const writableFile = writable.files.get(relativePath);
    if (!sameFile({ ...writableFile, sha256: sha256(writableFile.absolutePath) }, sourceFile)) {
      throw new Error(`functional writable media differs: ${relativePath}`);
    }
  }
}

function restoreMediaTree({ sourceMediaRoot, writableMediaRoot, sourceInventory = '' }) {
  const { sourceRoot, writableRoot } = assertMediaRoots(sourceMediaRoot, writableMediaRoot);
  const source = storedSourceInventory(sourceRoot, sourceInventory);
  const writable = inventoryTree(writableRoot);
  let restored = 0;
  let removed = 0;
  let unchanged = 0;
  const changed = [];

  for (const [relativePath, writableFile] of writable.files) {
    if (!source.files.has(relativePath)) {
      fs.chmodSync(writableFile.absolutePath, 0o666);
      fs.rmSync(writableFile.absolutePath);
      removed += 1;
      changed.push(relativePath);
    }
  }
  for (const [relativePath, sourceFile] of source.files) {
    if (sameFile(writable.files.get(relativePath), sourceFile)) {
      unchanged += 1;
      continue;
    }
    const destination = containedPath(writableRoot, relativePath);
    fs.mkdirSync(path.dirname(destination), { recursive: true });
    if (fs.existsSync(destination)) fs.chmodSync(destination, 0o666);
    copyWithModifiedTime(sourceFile, destination);
    restored += 1;
    changed.push(relativePath);
  }
  pruneEmptyDirectories(writableRoot, writable.directories);
  verifyRestoredPaths(source, writableRoot, changed);
  // Every restored or removed path, so the runner can check it against the invocation's ownership.
  return { restored, removed, unchanged, changed: changed.sort() };
}

// Copies the writable media, as one settled start left it, to a new source tree that restores of the
// started golden image use (P9-CI-033). The target must not exist yet.
function captureMediaTree({ writableMediaRoot, targetMediaRoot }) {
  const writableRoot = path.resolve(String(writableMediaRoot || '').trim());
  const targetRoot = path.resolve(String(targetMediaRoot || '').trim());
  if (path.basename(targetRoot).toLowerCase() !== 'media'
    || path.basename(path.dirname(writableRoot)).toLowerCase() !== 'shared') {
    throw new Error('functional media capture needs the shared writable media and a new media target');
  }
  if (fs.existsSync(targetRoot)) throw new Error('functional media capture target already exists');
  const relative = path.relative(writableRoot, targetRoot);
  if (!relative.startsWith('..') && !path.isAbsolute(relative)) {
    throw new Error('functional media capture target must not be inside the writable media');
  }
  fs.mkdirSync(path.dirname(targetRoot), { recursive: true });
  fs.cpSync(writableRoot, targetRoot, { recursive: true, errorOnExist: true, verbatimSymlinks: true });
  for (const [relativePath, file] of inventoryTree(writableRoot, { hash: false }).files) {
    keepModifiedTime(file.mtimeNs, containedPath(targetRoot, relativePath));
  }
  return verifyMediaTree(targetRoot, writableRoot);
}

function argumentValue(argv, name) {
  const prefix = `${name}=`;
  return argv.find((argument) => String(argument).startsWith(prefix))?.slice(prefix.length) || '';
}

function main(argv = process.argv.slice(2)) {
  const mode = argumentValue(argv, '--mode');
  const sourceMediaRoot = argumentValue(argv, '--source-media-root');
  const writableMediaRoot = argumentValue(argv, '--writable-media-root');
  if (mode === 'restore') {
    const sourceInventory = argumentValue(argv, '--source-inventory');
    process.stdout.write(`${JSON.stringify(restoreMediaTree({ sourceMediaRoot, writableMediaRoot, sourceInventory }))}\n`);
    return 0;
  }
  if (mode === 'verify') {
    process.stdout.write(`${JSON.stringify(verifyMediaTree(sourceMediaRoot, writableMediaRoot))}\n`);
    return 0;
  }
  if (mode === 'capture') {
    const targetMediaRoot = argumentValue(argv, '--target-media-root');
    process.stdout.write(`${JSON.stringify(captureMediaTree({ writableMediaRoot, targetMediaRoot }))}\n`);
    return 0;
  }
  throw new Error('functional media restore mode must be restore, verify or capture');
}

module.exports = {
  captureMediaTree,
  inventoryTree,
  restoreMediaTree,
  verifyMediaTree,
};

if (require.main === module) {
  process.exitCode = main();
}
