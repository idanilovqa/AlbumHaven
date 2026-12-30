// Run-only: builds the bundle without the reopening cure beside this file, then the one of this commit in its place.
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const root = path.resolve(__dirname, '..', '..', '..');
const run = (command, args) => execFileSync(command, args, { cwd: root, stdio: 'inherit' });
const build = () => run(process.execPath, [path.join(root, 'scripts', 'build-runtime-bundle.cjs')]);
const patch = path.join(__dirname, 'without-the-cure.patch');
const files = ['musicbrainz-corrections.js', 'problematic-files-virtual-list.js', 'utility-loaders-and-cover-lookup.js'].map((name) => path.join(root, 'music_app/static/js/runtime', name));
const kept = files.map((file) => fs.readFileSync(file));
try {
  run('git', ['apply', '--ignore-whitespace', patch]);
  build();
  fs.copyFileSync(path.join(root, 'music_app/static/js/runtime-bundle.js'), path.join(__dirname, 'bundle.js'));
} finally {
  files.forEach((file, index) => fs.writeFileSync(file, kept[index]));
}
build();
