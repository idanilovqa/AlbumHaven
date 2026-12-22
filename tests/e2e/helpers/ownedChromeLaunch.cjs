'use strict';

// A Chrome that a test launches itself (at a native device scale, say) must still close within the
// test. On Windows, Chrome's crashpad-handler can outlive the browser and keep Playwright's stdio pipe
// open, so browser.close() never resolves. Its command line names the browser's profile folder
// (--database=<profile>\Crashpad), which is how this helper finds the handlers of its own launch.
//
// Nothing here blocks the worker: the process queries run asynchronously, so Playwright keeps
// serving the browser and the test's timeout stays in force while they run. A query that fails or
// times out is reported and never fails the test by itself.
const { execFile } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const CLOSE_GRACE_MS = 5000;
const PROCESS_QUERY_TIMEOUT_MS = 15000;
const PROFILE_PREFIX = 'playwright_chromiumdev_profile-';
const POWERSHELL = 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe';

// Records each crashpad handler whose command line names one of the profile folders in
// OWNED_CHROME_PROFILES, with its own and its parent's start time (the parent is the browser, or
// for a handler's self-monitor, the first handler).
const FIND_HANDLERS_SCRIPT = [
  "$markers = @($env:OWNED_CHROME_PROFILES.ToLower().Split('|') | ? { $_ } | % { '\\' + $_ + '\\' });",
  '$records = @();',
  'foreach ($p in @(Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId,CommandLine)) {',
  '$line = ([string]$p.CommandLine).ToLower();',
  "if (-not $line.Contains('--type=crashpad-handler')) { continue }",
  'if (-not @($markers | ? { $line.Contains($_) }).Count) { continue }',
  '$self = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue;',
  '$parent = Get-Process -Id $p.ParentProcessId -ErrorAction SilentlyContinue;',
  'if (-not $self -or -not $parent) { continue }',
  '$records += [PSCustomObject]@{ pid = [int]$p.ProcessId; started = $self.StartTime.ToUniversalTime().Ticks.ToString();',
  'parentPid = [int]$p.ParentProcessId; parentStarted = $parent.StartTime.ToUniversalTime().Ticks.ToString() }',
  '}',
  'ConvertTo-Json -InputObject $records -Compress',
].join('\n');

// Stops the recorded handlers once the browser that started them is gone, and says whether that
// browser was still running. Only Get-Process is used here: a handler is stopped only while its
// start time still matches the record.
const RELEASE_HANDLERS_SCRIPT = [
  '$records = @(ConvertFrom-Json $env:OWNED_CHROME_HANDLERS);',
  '$pids = @($records | % { [int]$_.pid });',
  'function Test-Started($id, $started) { try { (Get-Process -Id $id -ErrorAction Stop).StartTime.ToUniversalTime().Ticks.ToString() -eq $started } catch { $false } }',
  'foreach ($r in @($records | ? { $pids -notcontains [int]$_.parentPid })) {',
  "if (Test-Started $r.parentPid $r.parentStarted) { '{\"browserAlive\":true,\"stopped\":[]}'; exit 0 }",
  '}',
  '$stopped = @();',
  'foreach ($r in $records) {',
  'if (Test-Started $r.pid $r.started) { Stop-Process -Id $r.pid -Force -ErrorAction SilentlyContinue; $stopped += [int]$r.pid }',
  '}',
  'ConvertTo-Json -InputObject ([PSCustomObject]@{ browserAlive = $false; stopped = $stopped }) -Compress',
].join('\n');

function runPowerShell(script, env) {
  return new Promise((resolve, reject) => {
    execFile(POWERSHELL, ['-NoProfile', '-NonInteractive', '-Command', script], {
      env: { ...process.env, ...env },
      timeout: PROCESS_QUERY_TIMEOUT_MS,
      windowsHide: true,
    }, (error, stdout) => {
      if (error) {
        reject(error);
        return;
      }
      try {
        resolve(JSON.parse(String(stdout || '').trim() || 'null'));
      } catch (parseError) {
        reject(parseError);
      }
    });
  });
}

async function findCrashpadHandlers(profiles) {
  const found = await runPowerShell(FIND_HANDLERS_SCRIPT, {
    OWNED_CHROME_PROFILES: profiles.map((profile) => path.basename(profile)).join('|'),
  });
  return [found ?? []].flat();
}

function releaseCrashpadHandlers(handlers) {
  return runPowerShell(RELEASE_HANDLERS_SCRIPT, { OWNED_CHROME_HANDLERS: JSON.stringify(handlers) });
}

function listProfiles(tmpdir) {
  try {
    return fs.readdirSync(tmpdir).filter((name) => name.startsWith(PROFILE_PREFIX));
  } catch {
    return [];
  }
}

// execFile reports its timeout as a kill, and its message repeats the whole script: keep the first
// line, shortened.
function errorSummary(error) {
  return {
    name: error?.name || 'Error',
    code: error?.code || (error?.killed ? 'ETIMEDOUT' : null),
    message: String(error?.message || error).split(/\r?\n/)[0].slice(0, 160),
  };
}

// Playwright creates the profile folder under os.tmpdir() during launch. A folder another worker
// created at the same moment may be listed too: only handlers whose browser is already gone are ever
// stopped, so that costs nothing. Should Playwright rename the folder, no profile is found and close
// is a plain browser.close() again. The handlers are looked up right after launch, while the test
// uses the browser, so a slow close does not wait on a fresh process query.
async function launchOwnedChrome(browserType, launchOptions, options = {}) {
  const platform = options.platform || process.platform;
  const findHandlersFn = options.findHandlersFn || findCrashpadHandlers;
  const tmpdir = os.tmpdir();
  const before = new Set(listProfiles(tmpdir));
  const browser = await browserType.launch(launchOptions);
  const profiles = listProfiles(tmpdir).filter((name) => !before.has(name))
    .map((name) => path.join(tmpdir, name));
  const handlers = platform === 'win32' && profiles.length
    ? findHandlersFn(profiles).then((found) => ({ found }), (error) => ({ error }))
    : null;
  return { browser, close: () => closeOwnedChrome(browser, handlers, options) };
}

// Closes the browser. If it has not closed after the grace period, stops the crash reporters of its
// own launch whose browser is gone, then keeps waiting: a close that still hangs fails on the test's
// timeout. A slow close reports what its release found and stopped, or why it could not, on stderr.
async function closeOwnedChrome(browser, handlers, options = {}) {
  const graceMs = options.graceMs ?? CLOSE_GRACE_MS;
  const releaseFn = options.releaseFn || releaseCrashpadHandlers;
  const warnFn = options.warnFn || ((line) => process.stderr.write(`${line}\n`));
  const closing = browser.close();
  if (!handlers) return closing;
  let timer;
  const slow = await Promise.race([
    closing.then(() => false, () => false),
    new Promise((resolve) => { timer = setTimeout(resolve, graceMs, true); }),
  ]);
  clearTimeout(timer);
  if (slow) {
    const { found, error } = await handlers;
    let outcome;
    if (error) {
      outcome = { found: null, released: [], error: errorSummary(error) };
    } else if (!found.length) {
      outcome = { found: 0, released: [] };
    } else {
      try {
        const { browserAlive, stopped } = await releaseFn(found);
        outcome = { found: found.length, browserAlive, released: [stopped ?? []].flat() };
      } catch (releaseError) {
        outcome = { found: found.length, released: [], error: errorSummary(releaseError) };
      }
    }
    warnFn(`[owned-chrome-close] ${JSON.stringify({ graceMs, ...outcome })}`);
  }
  return closing;
}

module.exports = { closeOwnedChrome, launchOwnedChrome };
