'use strict';

// A Chrome that a test launches itself (at a native device scale, say) must still close within the
// test. On Windows, Chrome's crashpad-handler can outlive the browser and keep Playwright's stdio pipe
// open, so browser.close() never resolves. Its command line names the browser's profile folder
// (--database=<profile>\Crashpad), which is how this helper finds the handlers of its own launch.
//
// The worker's shared browser closes the same way (ownedBrowserTest.cjs): there a close that never
// resolves holds the worker until Playwright kills it after 300 s and fails the job.
//
// Nothing here blocks the worker: the process queries run asynchronously, so Playwright keeps
// serving the browser and the test's timeout stays in force while they run. A query that fails or
// times out is reported and never fails the test by itself.
const { execFile } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const CLOSE_GRACE_MS = 5000;
const CLOSE_LIMIT_MS = 60000;
const PROCESS_QUERY_TIMEOUT_MS = 15000;
const PROFILE_PREFIX = 'playwright_chromiumdev_profile-';
const POWERSHELL = 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe';

// Records each helper process of a browser that uses one of the profile folders in OWNED_CHROME_PROFILES:
// its crashpad handlers, whose command line names the folder, and the children of the browsers in
// OWNED_CHROME_BROWSERS. Each comes with its type and its own and its parent's start time (the parent is the
// browser, or for a handler's self-monitor, the first handler); a parent that is gone has none.
const FIND_HANDLERS_SCRIPT = [
  "$markers = @($env:OWNED_CHROME_PROFILES.ToLower().Split('|') | ? { $_ } | % { '\\' + $_ + '\\' });",
  "$browsers = @($env:OWNED_CHROME_BROWSERS.Split('|') | ? { $_ } | % { [int]$_ });",
  '$records = @();',
  'foreach ($p in @(Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId,CommandLine)) {',
  '$line = ([string]$p.CommandLine).ToLower();',
  "if ($line -notmatch '--type=([a-z-]+)') { continue }",
  '$type = $Matches[1];',
  "$ours = $type -eq 'crashpad-handler' -and @($markers | ? { $line.Contains($_) }).Count;",
  'if (-not $ours -and $browsers -notcontains [int]$p.ParentProcessId) { continue }',
  '$self = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue;',
  '$parent = Get-Process -Id $p.ParentProcessId -ErrorAction SilentlyContinue;',
  'if (-not $self) { continue }',
  '$records += [PSCustomObject]@{ pid = [int]$p.ProcessId; type = $type; started = $self.StartTime.ToUniversalTime().Ticks.ToString();',
  "parentPid = [int]$p.ParentProcessId; parentStarted = $(if ($parent) { $parent.StartTime.ToUniversalTime().Ticks.ToString() } else { '' }) }",
  '}',
  'ConvertTo-Json -InputObject $records -Compress',
].join('\n');

// Stops the recorded processes once the browser that started them is gone, and says whether that
// browser was still running. Only Get-Process is used here: a process is stopped only while its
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

async function findCrashpadHandlers(profiles, browserPids = []) {
  const found = await runPowerShell(FIND_HANDLERS_SCRIPT, {
    OWNED_CHROME_PROFILES: profiles.map((profile) => path.basename(profile)).join('|'),
    OWNED_CHROME_BROWSERS: browserPids.join('|'),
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
  const lookUp = (browserPids) => findHandlersFn(profiles, browserPids).then((found) => ({ found }), (error) => ({ error }));
  const handlers = platform === 'win32' && profiles.length ? lookUp() : null;
  return { browser, close: () => closeOwnedChrome(browser, handlers, { lookUp, ...options }) };
}

// Closes the browser. While it has not closed after the grace period, stops the helper processes of its own
// launch whose browser is gone and waits again. The first round uses the handlers found at launch; later ones
// look again, because the browser may still have been exiting, or that query may have timed out. Each slow
// round reports what it found and ended (type, id and parent), or why it could not, on stderr. A browser that
// still has not closed at the limit fails the close.
async function closeOwnedChrome(browser, handlers, options = {}) {
  const graceMs = options.graceMs ?? CLOSE_GRACE_MS;
  const limitMs = options.limitMs ?? CLOSE_LIMIT_MS;
  const releaseFn = options.releaseFn || releaseCrashpadHandlers;
  const warnFn = options.warnFn || ((line) => process.stderr.write(`${line}\n`));
  const closing = browser.close();
  if (!handlers) return closing;
  const startedAt = Date.now();
  const browserPids = new Set();
  let known = handlers;
  let survivors = [];
  while (await isStillClosing(closing, graceMs)) {
    if (Date.now() - startedAt >= limitMs) {
      throw new Error(`Chrome did not close within ${limitMs} ms; still running: ${survivors.map(describe).join(', ') || 'nothing found'}`);
    }
    const { found, error } = await known;
    for (const { type, parentPid } of found || []) if (type === 'crashpad-handler') browserPids.add(parentPid);
    survivors = found || [];
    let outcome;
    if (error) {
      outcome = { found: null, released: [], error: errorSummary(error) };
    } else if (!found.length) {
      outcome = { found: 0, released: [] };
    } else {
      try {
        const { browserAlive, stopped } = await releaseFn(found);
        const ended = [stopped ?? []].flat();
        outcome = { found: found.length, browserAlive, released: found.filter(({ pid }) => ended.includes(pid)).map(describe) };
      } catch (releaseError) {
        outcome = { found: found.length, released: [], error: errorSummary(releaseError) };
      }
    }
    warnFn(`[owned-chrome-close] ${JSON.stringify({ graceMs, ...outcome })}`);
    if (options.lookUp) known = options.lookUp([...browserPids]);
  }
  return closing;
}

const describe = ({ pid, type, parentPid }) => `${type} ${pid} (parent ${parentPid})`;

async function isStillClosing(closing, graceMs) {
  let timer;
  const slow = await Promise.race([
    closing.then(() => false, () => false),
    new Promise((resolve) => { timer = setTimeout(resolve, graceMs, true); }),
  ]);
  clearTimeout(timer);
  return slow;
}

module.exports = { closeOwnedChrome, launchOwnedChrome };
