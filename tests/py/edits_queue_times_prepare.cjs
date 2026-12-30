// Run-only, never merged: builds the bundle of the checkout given from its own sources, and has its long-albums case
// open the queue six times warm and print each opening and its read.
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const [root, label] = process.argv.slice(2);
execFileSync(process.execPath, [path.join(root, 'scripts', 'build-runtime-bundle.cjs')], { cwd: root, stdio: 'inherit' });
const spec = path.join(root, 'tests', 'e2e', 'utilityProblematicFiles', 'editsQueueLongAlbums.spec.js');
const text = fs.readFileSync(spec, 'utf8');
if (!text.includes('[queue-times]')) {
  const warm = "    const warm = await open('Load the page again and open the Edits Queue warm');";
  if (text.split(warm).length !== 2) throw new Error('the warm opening is not where it was');
  fs.writeFileSync(spec, text.replace(warm, `${warm}
    const opened = [cold, warm];
    for (let more = 0; more < 5; more += 1) opened.push(await open('Open the Edits Queue warm once more'));
    console.log(\`[queue-times] ${label} \${JSON.stringify(opened.map(({ elapsedMs, read }) => [Math.round(elapsedMs), read.split(' ').slice(-2)[0]]))}\`);`)
    .replace('performanceTestTimeout(240000)', '900000'));
}
