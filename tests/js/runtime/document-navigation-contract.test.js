const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const repoRoot = path.join(__dirname, '..', '..', '..');

function source(relativePath) {
  return fs.readFileSync(path.join(repoRoot, relativePath), 'utf8');
}

test('full-document JavaScript navigation is limited to authentication and fatal startup recovery', () => {
  const allowed = new Map([
    // One address is the next sign-in page (the two-step code), the other the library.
    ['music_app/static/js/login.js', [
      'window.location.assign(reply.body.redirect)',
      'window.location.assign(reply.body.redirect)',
    ]],
    ['music_app/static/js/login-passkey.js', ['window.location.assign(address)']],
    // The account page shows the sign-in steps and passkeys the server now holds.
    ['music_app/static/js/account.js', ['window.location.reload()']],
    ['music_app/static/js/startup-progress.js', ["window.location.reload()"]],
    ['music_app/static/js/settings-navigation.js', ["window.location.assign('/login')"]],
    ['music_app/static/js/admin-members.js', ["window.location.assign('/login')"]],
    // A copy of the last view for an account no longer signed in gives way to the network page.
    ['music_app/static/js/app-copy.js', ['location.reload()']],
    // A page Back took from memory gives way to the one the server allows for who is signed in now.
    ['music_app/static/js/return-place.js', ['window.location.reload()']],
    ['music_app/static/js/runtime/discovery-center-navigation.js', ["window.location.assign('/login')"]],
    ['music_app/static/js/runtime/gallery-refresh-and-status.js', ["window.location.assign('/login')"]],
  ]);
  const roots = [
    path.join(repoRoot, 'music_app', 'static', 'js'),
    path.join(repoRoot, 'music_app', 'static', 'app.js'),
  ];
  const files = [];
  const collect = (entry) => {
    const stat = fs.statSync(entry);
    if (stat.isDirectory()) {
      for (const child of fs.readdirSync(entry)) collect(path.join(entry, child));
    } else if (entry.endsWith('.js') && !entry.endsWith('runtime-bundle.js')) files.push(entry);
  };
  roots.forEach(collect);

  const found = new Map();
  const pattern = /(?:window\.)?location\.(?:reload|assign|replace)\s*\([^)]*\)|(?:window\.)?location\.href\s*=|document\.location\s*=/g;
  for (const file of files) {
    const matches = source(path.relative(repoRoot, file)).match(pattern) || [];
    if (matches.length) found.set(path.relative(repoRoot, file).replaceAll('\\', '/'), matches);
  }

  assert.deepEqual(found, allowed);
});

test('Discovery Center diagnostic payload links cannot replace the app document', () => {
  const template = source('music_app/templates/index.html');
  for (const label of ['Summary payload', 'Entries payload', 'Preferences payload']) {
    assert.match(
      template,
      new RegExp(`<a[^>]+target="_blank"[^>]+rel="noopener"[^>]*>${label}<\\/a>`),
    );
  }
});
