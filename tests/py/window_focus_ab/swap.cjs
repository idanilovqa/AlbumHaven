// Run-only, never merged: before each repetition of a hosted run it puts the app's files of the one or the other state
// in place and builds their bundle. Odd repetitions run without the cure of the windows' focus, even ones with it.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const root = path.resolve(__dirname, '..', '..', '..');
const files = {
  'music_app/static/css': ['dialog-component.css'],
  'music_app/static/js/runtime': ['bootstrap-gallery-event-handlers.js', 'browser-dialog-helpers.js', 'shell-navigation-drawer.js',
    'track-modal-lightbox-helpers.js', 'utility-renderers-and-actions.js'],
  'music_app/templates/partials': ['primary-modals.html'],
};
const held = path.join(process.env.RUNNER_TEMP || os.tmpdir(), 'window-focus-ab');
const counter = path.join(held, 'repetition');
const first = !fs.existsSync(counter);
fs.mkdirSync(held, { recursive: true });
const repetition = first ? 1 : Number(fs.readFileSync(counter, 'utf8')) + 1;
const cured = repetition % 2 === 0;
for (const [folder, names] of Object.entries(files)) {
  for (const name of names) {
    const place = path.join(root, folder, name);
    if (first) fs.copyFileSync(place, path.join(held, name));
    fs.copyFileSync(cured ? path.join(held, name) : path.join(__dirname, 'before', `${name}.txt`), place);
  }
}
execFileSync(process.execPath, [path.join(root, 'scripts', 'build-runtime-bundle.cjs')], { cwd: root, stdio: 'inherit' });
const bundle = fs.readFileSync(path.join(root, 'music_app/static/js/runtime-bundle.js'), 'utf8');
if (bundle.includes('function takeWindowFocus(') !== cured) throw new Error(`repetition ${repetition} has the wrong bundle`);
fs.writeFileSync(counter, String(repetition));
console.log(`[window-focus-ab] repetition ${repetition}: ${cured ? 'with' : 'without'} the cure`);
