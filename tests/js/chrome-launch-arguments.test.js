'use strict';

// Chrome crashed in page.screenshot because it was sampling its own main thread (scripts/playwright-runtime-flags.cjs).
// The argument that stops it helps only if no launch misses it.
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const root = path.join(__dirname, '..', '..');
const { CHROME_LAUNCH_ARGS, offscreenHeadlessArgs } = require('../../scripts/playwright-runtime-flags.cjs');
const tracked = execFileSync('git', ['ls-files', '--', '*.js', '*.cjs', '*.mjs'], { cwd: root, encoding: 'utf8' })
  .split('\n').filter(Boolean);
const configs = tracked.filter((file) => /^playwright\..*config\.c?js$/u.test(file));

// The arguments of each project, as Playwright reads them from the config.
function launchedWith(config, browser) {
  const script = `process.argv = [process.execPath, 'playwright-cli', '--list', '--browser=${browser}'];
    const config = require('./${config}');
    const projects = config.projects?.length ? config.projects : [{}];
    process.stdout.write('\\n' + JSON.stringify(projects.map((project) => (
      { ...config.use, ...project.use }.launchOptions?.args || []))));`;
  const result = spawnSync(process.execPath, ['-e', script], {
    cwd: root, encoding: 'utf8', windowsHide: true,
    env: { ...process.env, PLAYWRIGHT_BROWSER: browser, ALBUM_HAVEN_PLAYWRIGHT_INVENTORY_DISCOVERY: '1' },
  });
  assert.equal(result.status, 0, `${config}: ${result.stderr}`);
  return JSON.parse(result.stdout.trim().split('\n').at(-1));
}

test('every Playwright config launches Chrome without its stack profiler', () => {
  assert.deepEqual([...CHROME_LAUNCH_ARGS], ['--disable-stack-profiler', ...offscreenHeadlessArgs()]);
  assert.ok(configs.length >= 16, `found ${configs.length} configs`);
  for (const config of configs) {
    for (const [index, args] of launchedWith(config, 'chrome').entries()) {
      for (const argument of CHROME_LAUNCH_ARGS) {
        assert.equal(args.filter((entry) => entry === argument).length, 1, `${config}, project ${index}: ${argument}`);
      }
    }
  }
});

// A launch in a test, fixture or script passes on the launch options it got, or starts its own arguments with the shared ones.
const LAUNCH = /\.launch(?:Server|PersistentContext)?\(\s*|launchOwnedChrome\([^,()]+(?:\([^()]*\))?,\s*|launchOptions:\s*(?=\{)/gu;
const PASSED_ON = /^(?:crashDumpLaunchOptions\(|chromeLoggingLaunchOptions|launchOptions\b|\{\s*\.\.\.\(?(?:\w+\.)*launchOptions)/u;

test('a launch with arguments of its own starts them with the shared ones', () => {
  const own = tracked.filter((file) => !file.startsWith('tests/js/') && !file.startsWith('music_app/') && !configs.includes(file));
  const missing = [];
  let launches = 0;
  for (const file of own) {
    const source = fs.readFileSync(path.join(root, file), 'utf8');
    if (!/playwright|launchOwnedChrome|launchOptions/u.test(source)) continue;
    for (const match of source.matchAll(LAUNCH)) {
      const options = source.slice(match.index + match[0].length, match.index + match[0].length + 600);
      launches += 1;
      if (PASSED_ON.test(options)) continue;
      const args = options.match(/\bargs: (\[\.\.\.)?(\w+)/u);
      if (args?.[2] !== 'CHROME_LAUNCH_ARGS') missing.push(`${file}: ${options.slice(0, 80).replace(/\s+/gu, ' ')}`);
    }
  }
  assert.ok(launches >= 6, `the scan found ${launches} launches`);
  assert.deepEqual(missing, []);
});
