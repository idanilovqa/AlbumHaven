'use strict';

const fs = require('node:fs');
const path = require('node:path');

// App data lives in indexed Postgres rows, so the app under test must leave no structured store file
// in its isolated DATA_DIR. The check runs after the app stops, before the runner removes the folder.
const STRUCTURED_STORE_EXTENSIONS = new Set(['.json', '.db', '.sqlite', '.pickle', '.csv']);

// Lists structured store files under dataDir, relative to it. The walk never leaves dataDir: links and
// junctions are judged by their own name and never entered. A missing dataDir holds nothing.
function findStructuredStoreFiles(dataDir) {
  const root = path.resolve(dataDir);
  const found = [];
  const pending = [root];
  while (pending.length) {
    const directory = pending.pop();
    let entries;
    try {
      entries = fs.readdirSync(directory, { withFileTypes: true });
    } catch (error) {
      if (error.code === 'ENOENT' && directory === root) return [];
      throw error;
    }
    for (const entry of entries) {
      const entryPath = path.join(directory, entry.name);
      if (entry.isDirectory()) pending.push(entryPath);
      else if (STRUCTURED_STORE_EXTENSIONS.has(path.extname(entry.name).toLowerCase())) {
        found.push(path.relative(root, entryPath));
      }
    }
  }
  return found.sort();
}

function assertNoStructuredStoreFiles(dataDir) {
  const found = findStructuredStoreFiles(dataDir);
  if (found.length) {
    throw new Error(
      `The app under test left structured data files in its DATA_DIR (${dataDir}); `
      + `app data belongs in Postgres: ${found.join(', ')}`,
    );
  }
}

module.exports = { findStructuredStoreFiles, assertNoStructuredStoreFiles };
