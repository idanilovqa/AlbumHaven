'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

/**
 * spawnSync with stdout written to a file and read back once the process has exited, for the reason below.
 * Returns spawnSync's result with that file's text as stdout.
 */
function spawnSyncWithFileStdout(executable, args, options = {}) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'playwright-list-'));
  const listing = path.join(directory, 'stdout.txt');
  try {
    const output = fs.openSync(listing, 'w');
    let result;
    try {
      result = spawnSync(executable, args, { ...options, encoding: 'utf8', stdio: ['ignore', output, 'pipe'] });
    } finally {
      fs.closeSync(output);
    }
    return { ...result, stdout: fs.readFileSync(listing, 'utf8') };
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
}

/**
 * Runs `playwright test --list` for one config. The listing goes to a file: Playwright ends with
 * process.exit, which on a busy Linux machine can drop what a pipe has not taken yet, still with
 * status 0, and the component listing is larger than a pipe holds.
 */
function listPlaywrightTests(repoRoot, config, env = {}) {
  const result = spawnSyncWithFileStdout(process.execPath, [
    path.join(repoRoot, 'node_modules', '@playwright', 'test', 'cli.js'),
    'test', '--list', '--reporter=line', `--config=${config}`,
  ], {
    cwd: repoRoot,
    env: { ...process.env, ALBUM_HAVEN_PLAYWRIGHT_INVENTORY_DISCOVERY: '1', ...env },
    windowsHide: true,
  });
  if (result.error || result.signal || result.status !== 0) {
    const detail = [result.stdout, result.stderr, result.error?.message].filter(Boolean).join('\n').trim();
    throw new Error(`Playwright discovery failed for ${config}: ${detail}`);
  }
  return result.stdout;
}

module.exports = { listPlaywrightTests, spawnSyncWithFileStdout };
