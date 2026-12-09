'use strict';

const fs = require('node:fs');

// The runner and the spec exchange managed-app control files: each side replaces its own file (delete,
// then rename) while the other polls it. On Windows an open that races the delete finds the file pending
// deletion and fails with EPERM (or EBUSY on a sharing violation), and the next poll reads the
// replacement. Only a short run of these is a race; past the limit the error is real and is thrown.
const REPLACING_CODES = new Set(['EPERM', 'EBUSY']);
const REPLACING_READ_LIMIT = 20;

// Returns a reader for one polled control file: its parsed JSON, or undefined (which JSON never parses
// to) while it is absent or being replaced. Each reader counts its own consecutive replacing reads.
function createControlFileReader() {
  let replacingReads = 0;
  return function readControlFile(filePath) {
    if (!fs.existsSync(filePath)) return undefined;
    let value;
    try {
      value = JSON.parse(fs.readFileSync(filePath, 'utf8'));
    } catch (error) {
      if (error?.code === 'ENOENT') return undefined;
      if (REPLACING_CODES.has(error?.code) && replacingReads < REPLACING_READ_LIMIT) {
        replacingReads += 1;
        return undefined;
      }
      throw error;
    }
    replacingReads = 0;
    return value;
  };
}

module.exports = { createControlFileReader, REPLACING_READ_LIMIT };
