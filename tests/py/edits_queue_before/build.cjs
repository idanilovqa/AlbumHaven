// Run-only: builds the bundle of the earlier queue code beside this file, then the one of this commit in its place.
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const root = path.resolve(__dirname, '..', '..', '..');
const scripts = path.join(root, 'music_app', 'static', 'js');
const build = () => execFileSync(process.execPath, [path.join(root, 'scripts', 'build-runtime-bundle.cjs')], { cwd: root, stdio: 'inherit' });
const names = ['musicbrainz-corrections.js', 'edits-queue-filter.js'];
const kept = names.map((name) => fs.readFileSync(path.join(scripts, 'runtime', name)));
try {
  names.forEach((name) => fs.copyFileSync(path.join(__dirname, `${name}.txt`), path.join(scripts, 'runtime', name)));
  build();
  fs.copyFileSync(path.join(scripts, 'runtime-bundle.js'), path.join(__dirname, 'bundle.js'));
} finally {
  names.forEach((name, index) => fs.writeFileSync(path.join(scripts, 'runtime', name), kept[index]));
}
build();
