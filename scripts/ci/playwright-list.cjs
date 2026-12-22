'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

/**
 * Runs `playwright test --list` for one config. The listing goes to a file: Playwright ends with
 * process.exit, which on a busy Linux machine can drop what a pipe has not taken yet, still with
 * status 0, and the component listing is larger than a pipe holds.
 */
function listPlaywrightTests(repoRoot, config, env = {}) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'playwright-list-'));
  const listing = path.join(directory, 'listing.txt');
  try {
    const output = fs.openSync(listing, 'w');
    let result;
    try {
      result = spawnSync(process.execPath, [
        path.join(repoRoot, 'node_modules', '@playwright', 'test', 'cli.js'),
        'test', '--list', '--reporter=line', `--config=${config}`,
      ], {
        cwd: repoRoot,
        encoding: 'utf8',
        env: { ...process.env, ALBUM_HAVEN_PLAYWRIGHT_INVENTORY_DISCOVERY: '1', ...env },
        stdio: ['ignore', output, 'pipe'],
        windowsHide: true,
      });
    } finally {
      fs.closeSync(output);
    }
    const stdout = fs.readFileSync(listing, 'utf8');
    if (result.error || result.signal || result.status !== 0) {
      const detail = [stdout, result.stderr, result.error?.message].filter(Boolean).join('\n').trim();
      throw new Error(`Playwright discovery failed for ${config}: ${detail}`);
    }
    return stdout;
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
}

module.exports = { listPlaywrightTests };
