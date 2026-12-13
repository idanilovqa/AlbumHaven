const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const root = path.resolve(__dirname, '..', '..');
const playwrightCli = path.join(root, 'node_modules', '@playwright', 'test', 'cli.js');

// Playwright's default git capture, on a GitHub pull request, runs `git fetch origin <base> --depth=1` in
// the checkout. That marks the base commit shallow, so a pull request whose base moved on after it forked
// has no merge-base any more, and every later step that reads one (the Android release classifier) fails.
function staleBaseCheckout(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'playwright-git-capture-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const git = (cwd, args) => execFileSync('git', args, { cwd, encoding: 'utf8' }).trim();
  const origin = path.join(dir, 'origin');
  fs.mkdirSync(origin);
  git(origin, ['init', '--quiet', '--initial-branch=main']);
  git(origin, ['config', 'user.email', 'ci@example.invalid']);
  git(origin, ['config', 'user.name', 'CI']);
  const commit = (name) => {
    fs.writeFileSync(path.join(origin, name), `${name}\n`);
    git(origin, ['add', '-A']);
    git(origin, ['commit', '--quiet', '-m', name]);
    return git(origin, ['rev-parse', 'HEAD']);
  };
  const fork = commit('fork');
  git(origin, ['switch', '--quiet', '-c', 'feature']);
  const head = commit('feature');
  git(origin, ['switch', '--quiet', 'main']);
  const base = commit('main-moves-on');

  const checkout = path.join(dir, 'checkout');
  git(dir, ['clone', '--quiet', '--no-local', origin, checkout]);
  git(checkout, ['checkout', '--quiet', '--detach', head]);
  fs.writeFileSync(path.join(checkout, 'a.spec.js'), "require('@playwright/test').test('a', () => {});\n");
  const event = path.join(dir, 'event.json');
  fs.writeFileSync(event, JSON.stringify({ pull_request: { title: 'stale', number: 1, base: { sha: base } } }));

  const runWith = (config) => {
    fs.writeFileSync(path.join(checkout, 'pw.config.js'), `module.exports = ${JSON.stringify({ testDir: '.', ...config })};\n`);
    const env = { ...process.env, GITHUB_ACTIONS: 'true', GITHUB_EVENT_PATH: event, NODE_PATH: path.join(root, 'node_modules') };
    const result = spawnSync(process.execPath, [playwrightCli, 'test', '--config', 'pw.config.js', '--reporter=line'], { cwd: checkout, env, encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr || result.stdout);
  };
  const mergeBase = () => spawnSync('git', ['merge-base', base, head], { cwd: checkout, encoding: 'utf8' });
  return { checkout, fork, runWith, mergeBase };
}

test('Playwright without diff capture leaves a stale-base pull request its merge-base', (t) => {
  const repo = staleBaseCheckout(t);
  repo.runWith({ captureGitInfo: { diff: false } });
  assert.equal(fs.existsSync(path.join(repo.checkout, '.git', 'shallow')), false);
  assert.equal(repo.mergeBase().stdout.trim(), repo.fork);
});

test('Playwright with its default git capture cuts a stale-base pull request off from its merge-base', (t) => {
  const repo = staleBaseCheckout(t);
  repo.runWith({});
  assert.equal(fs.existsSync(path.join(repo.checkout, '.git', 'shallow')), true);
  assert.equal(repo.mergeBase().status, 1);
});

// Read, not loaded: some configs refuse to load outside their own invocation.
test('every Playwright config turns off git diff capture, itself or through the config it spreads', () => {
  const configs = fs.readdirSync(root).filter((name) => /^playwright\..*config\.c?js$/.test(name));
  assert.ok(configs.length > 0);
  const turnsOff = (name) => {
    const text = fs.readFileSync(path.join(root, name), 'utf8').replaceAll('\r\n', '\n');
    if (/\n {2}captureGitInfo: \{ diff: false \},\n/.test(text)) return true;
    const base = /const (\w+) = require\('\.\/(playwright\.[^']+)'\);/.exec(text);
    return Boolean(base) && text.includes(`{\n  ...${base[1]},\n`) && turnsOff(base[2]);
  };
  for (const name of configs) assert.ok(turnsOff(name), name);
});
