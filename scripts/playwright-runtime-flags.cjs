const rawArgv = process.argv.slice(2);
const DEFAULT_PLAYWRIGHT_BROWSER = 'chromium';
// What every Chrome a test launches is started with. The configs get it from resolveBrowserProjectUse; a launch that
// sets its own arguments starts them with these (tests/js/chrome-launch-arguments.test.js).
//   --disable-stack-profiler: for its first 30 s Chrome for Testing samples its own main thread every 100 ms, as the
//   Chrome people use does not at every start, and a sample taken while a screenshot is encoded can crash the browser
//   (0xC0000005 in ntdll.dll, https://github.com/microsoft/playwright/issues/43327). Playwright 1.61 does not pass it.
//   --window-position: see offscreenHeadlessArgs; only in a local headless run on Windows.
const CHROME_LAUNCH_ARGS = Object.freeze(['--disable-stack-profiler', ...offscreenHeadlessArgs()]);

function consumeBooleanFlag(flagName, args) {
  let found = false;
  const passthrough = [];
  for (const arg of args) {
    if (arg === flagName) {
      found = true;
      continue;
    }
    passthrough.push(arg);
  }
  return {
    found,
    passthrough,
  };
}

function consumeValueFlag(flagName, args) {
  let value = null;
  const passthrough = [];

  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index];
    if (arg === flagName) {
      value = index + 1 < args.length ? args[index + 1] : '';
      index += 1;
      continue;
    }
    if (arg.startsWith(`${flagName}=`)) {
      value = arg.slice(flagName.length + 1);
      continue;
    }
    passthrough.push(arg);
  }

  return {
    value,
    passthrough,
  };
}

function normalizeBrowserSelection(rawValue, env = process.env) {
  const value = String(rawValue || env.PLAYWRIGHT_BROWSER || '').trim().toLowerCase();
  if (!value) {
    return DEFAULT_PLAYWRIGHT_BROWSER;
  }
  if (value === 'chromium') {
    return 'chromium';
  }
  if (value === 'chrome') {
    return 'chrome';
  }
  if (value === 'edge' || value === 'msedge') {
    return 'edge';
  }
  throw new Error(
    `Unsupported Playwright browser "${rawValue}". `
    + 'Use --browser=chromium (default, Playwright-managed), --browser=chrome, or --browser=edge.',
  );
}

// Every suite runs without the app's device-copy service worker, so a test sees the server's page
// and its own routes; the instant-return specs allow it (`test.use({ serviceWorkers: 'allow' })`),
// and PLAYWRIGHT_SERVICE_WORKERS=allow measures a whole suite with it.
function resolveBrowserProjectUse(browser, env = process.env) {
  const selectedBrowser = normalizeBrowserSelection(browser, {});
  const serviceWorkers = env.PLAYWRIGHT_SERVICE_WORKERS === 'allow' ? 'allow' : 'block';
  const launchOptions = { args: [...CHROME_LAUNCH_ARGS] };
  const base = { browserName: 'chromium', serviceWorkers, launchOptions };
  if (selectedBrowser === 'chrome') {
    const verifiedChromeExecutable = String(env.PLAYWRIGHT_CHROME_EXECUTABLE || '').trim();
    if (verifiedChromeExecutable) {
      return { ...base, launchOptions: { ...launchOptions, executablePath: verifiedChromeExecutable } };
    }
    return { ...base, channel: 'chrome' };
  }
  if (selectedBrowser === 'edge') {
    return { ...base, channel: 'msedge' };
  }
  return base;
}

function resolveRuntimeFlags(argv = rawArgv, env = process.env) {
  const realAppFlag = consumeBooleanFlag('--real-app', argv);
  const serveRealAppFlag = consumeBooleanFlag('--serve-real-app', realAppFlag.passthrough);
  const realAppPortFlag = consumeValueFlag('--real-app-port', serveRealAppFlag.passthrough);
  const headlessFlag = consumeBooleanFlag('--headless', realAppPortFlag.passthrough);
  const headedFlag = consumeBooleanFlag('--headed', headlessFlag.passthrough);
  const browserFlag = consumeValueFlag('--browser', headedFlag.passthrough);
  const runTimeoutFlag = consumeValueFlag('--run-timeout-ms', browserFlag.passthrough);
  const envHeadlessRaw = String(env.PLAYWRIGHT_HEADLESS || '').trim().toLowerCase();
  const envHasHeadlessOverride = envHeadlessRaw !== '';
  const envHeadless = ['1', 'true', 'yes', 'on'].includes(envHeadlessRaw);
  const resolvedRealAppPort = Number(realAppPortFlag.value || env.PLAYWRIGHT_REAL_APP_PORT || 5001);
  const resolvedSupportAppPort = Number(env.PLAYWRIGHT_PORT || 4173);
  const resolvedProviderPort = Number(env.PLAYWRIGHT_PROVIDER_PORT || resolvedSupportAppPort + 2);
  const resolvedRunTimeoutMs = Number(runTimeoutFlag.value || env.PLAYWRIGHT_RUN_TIMEOUT_MS || 0);

  return {
    isRealApp: realAppFlag.found || env.PLAYWRIGHT_REAL_APP === '1',
    serveRealApp: serveRealAppFlag.found || env.PLAYWRIGHT_SERVE_REAL_APP === '1',
    realAppPort: Number.isFinite(resolvedRealAppPort) ? resolvedRealAppPort : 5001,
    supportAppPort: Number.isFinite(resolvedSupportAppPort) ? resolvedSupportAppPort : 4173,
    providerPort: Number.isFinite(resolvedProviderPort) ? resolvedProviderPort : 4175,
    runTimeoutMs: Number.isFinite(resolvedRunTimeoutMs) && resolvedRunTimeoutMs > 0 ? resolvedRunTimeoutMs : null,
    browser: normalizeBrowserSelection(browserFlag.value, env),
    headlessOverride: headlessFlag.found
      ? true
      : headedFlag.found
        ? false
      : (envHasHeadlessOverride ? envHeadless : null),
    passthroughArgv: runTimeoutFlag.passthrough,
  };
}

// Full Chrome opens a hidden window for every headless page, and Windows often draws its blank frame over
// whatever the person at the computer is doing. A local headless run keeps those windows off the screen.
function offscreenHeadlessArgs({ argv = rawArgv, env = process.env, platform = process.platform } = {}) {
  // Workers load the config again without the command line, so a headed run is passed on to them.
  if (argv.includes('--headed')) env.PLAYWRIGHT_HEADLESS = 'false';
  const { headlessOverride } = resolveRuntimeFlags([], { PLAYWRIGHT_HEADLESS: env.PLAYWRIGHT_HEADLESS });
  const isHeaded = headlessOverride === false || Boolean(env.PWDEBUG);
  return platform === 'win32' && !env.CI && !isHeaded ? ['--window-position=-32000,-32000'] : [];
}

module.exports = {
  CHROME_LAUNCH_ARGS,
  DEFAULT_PLAYWRIGHT_BROWSER,
  normalizeBrowserSelection,
  offscreenHeadlessArgs,
  resolveBrowserProjectUse,
  resolveRuntimeFlags,
};
