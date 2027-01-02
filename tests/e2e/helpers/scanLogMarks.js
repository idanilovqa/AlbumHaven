import fs from 'node:fs';

// When the app logged each step of a scan, seen in the runner's copy of its log (ALBUM_HAVEN_SCAN_APP_LOG_PATH): the
// app is not asked, so the marks cost it nothing. Only lines written after this call count. `look()` reads what
// came since the last look; `at[name]` is the epoch time of the look that first saw the step, or undefined.
export function watchScanLog(steps, logPath = process.env.ALBUM_HAVEN_SCAN_APP_LOG_PATH) {
  if (!logPath) throw new Error('ALBUM_HAVEN_SCAN_APP_LOG_PATH is required to read the scan app log.');
  const longest = Math.max(...Object.values(steps).map((text) => text.length));
  let offset = fs.existsSync(logPath) ? fs.statSync(logPath).size : 0;
  let tail = '';
  const at = {};
  return {
    at,
    look() {
      const size = fs.existsSync(logPath) ? fs.statSync(logPath).size : 0;
      if (size <= offset) return at;
      const chunk = Buffer.alloc(size - offset);
      const file = fs.openSync(logPath, 'r');
      try {
        offset += fs.readSync(file, chunk, 0, chunk.length, offset);
      } finally {
        fs.closeSync(file);
      }
      // A line can be cut between two looks.
      const text = tail + chunk.toString('latin1');
      for (const [name, line] of Object.entries(steps)) if (!at[name] && text.includes(line)) at[name] = Date.now();
      tail = text.slice(-longest);
      return at;
    },
  };
}
