// Run-only: builds the bundle of the earlier queue code beside this file, then the one of this commit in its place.
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const root = path.resolve(__dirname, '..', '..', '..');
const runtime = path.join(root, 'music_app', 'static', 'js', 'runtime');
const build = () => execFileSync(process.execPath, [path.join(root, 'scripts', 'build-runtime-bundle.cjs')], { cwd: root, stdio: 'inherit' });
const names = ['musicbrainz-corrections.js', 'edits-queue-filter.js'];
const kept = names.map((name) => fs.readFileSync(path.join(runtime, name)));
try {
  // The queue before both cures, then (redo/) with the Redo cure alone: its filter code is this commit's.
  for (const folder of [__dirname, path.join(__dirname, 'redo')]) {
    names.forEach((name, index) => {
      const earlier = path.join(folder, `${name}.txt`);
      fs.writeFileSync(path.join(runtime, name), fs.existsSync(earlier) ? fs.readFileSync(earlier) : kept[index]);
    });
    build();
    fs.copyFileSync(path.join(root, 'music_app', 'static', 'js', 'runtime-bundle.js'), path.join(folder, 'bundle.js'));
  }
} finally {
  names.forEach((name, index) => fs.writeFileSync(path.join(runtime, name), kept[index]));
}
build();
