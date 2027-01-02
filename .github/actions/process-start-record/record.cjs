'use strict';
const os = require('node:os');
const { spawnSync } = require('node:child_process');

const QUIET = ['-NoProfile', '-NonInteractive', '-Command'];
const PROGRAMS = { cmd: ['cmd.exe', '/d', '/c', 'exit 0'], powershell: ['powershell.exe', ...QUIET, 'exit 0'], pwsh: ['pwsh.exe', ...QUIET, 'exit 0'] };
const FREE_COMMIT = '(Get-CimInstance Win32_OperatingSystem).FreeVirtualMemory';
const MIB = 1024 * 1024;

function start(spawn, [file, ...args]) {
  const began = Date.now();
  const result = spawn(file, args, { encoding: 'utf8', timeout: 20_000, windowsHide: true });
  // A failed start ends with the system's code, which Windows documents in hexadecimal (0xC0000142).
  const exit = result.status === null ? String(result.error?.code || 'none') : `0x${(result.status >>> 0).toString(16).toUpperCase()}`;
  return { exit, ms: Date.now() - began, output: result.status === 0 ? String(result.stdout || '') : null };
}

/** Counts and exit codes only: no program but the three named here, no path, no command line. */
function record({ spawn = spawnSync } = {}) {
  const starts = Object.fromEntries(Object.entries(PROGRAMS).map(([name, command]) => {
    const { exit, ms } = start(spawn, command);
    return [name, { exit, ms }];
  }));
  const list = start(spawn, ['tasklist.exe', '/fo', 'csv', '/nh']);
  const processes = list.output?.split(/\r?\n/).filter((line) => line.startsWith('"'));
  const commit = Number.parseInt(start(spawn, ['powershell.exe', ...QUIET, FREE_COMMIT]).output, 10);
  return {
    version: 1,
    freeMemoryMb: Math.round(os.freemem() / MIB),
    memoryMb: Math.round(os.totalmem() / MIB),
    freeCommitMb: Number.isNaN(commit) ? null : Math.round(commit / 1024),
    processes: processes?.length ?? null,
    postgresProcesses: processes?.filter((line) => /^"postgres\.exe"/i.test(line)).length ?? null,
    tasklistExit: list.exit,
    starts,
  };
}

if (require.main === module) {
  // Only GitHub's own machines: a person's computer is not described in a public log.
  if (process.env.GITHUB_ACTIONS === 'true' && process.env.RUNNER_ENVIRONMENT === 'github-hosted') {
    console.log(`[process-start] ${JSON.stringify(record())}`);
  }
}

module.exports = { record };
