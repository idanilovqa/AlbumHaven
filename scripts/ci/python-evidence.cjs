// The Cloud Verification Gate's Python contract evidence: every Python shard's bounded-interactions-evidence.jsonl,
// downloaded from this run or the run main reused, combined into one file for run-bounded-interactions.cjs.
//
//   node scripts/ci/python-evidence.cjs --dir <downloaded artifacts> --out <combined file>
//
// Each shard of the plan (tests/ci/ci-waves.json's units of test_python) must bring its file in at least one attempt's
// artifact (foundation-versions-python-windows-<shard>-<attempt>). A missing shard fails here, by name: otherwise
// every contract it ran would only read "did not measure" (run 51474791425's download saw 100 of 182 artifacts).
const fs = require('node:fs');
const path = require('node:path');
const { unitsOf } = require('./ci-waves.cjs');

const ARTIFACT = /^foundation-versions-python-windows-(\d+)-\d+$/;
const FILE = 'bounded-interactions-evidence.jsonl';

const list = (items) => (items.length > 1 ? `${items.slice(0, -1).join(', ')} and ${items.at(-1)}` : String(items[0]));

function main(args = process.argv.slice(2)) {
  const dir = args[args.indexOf('--dir') + 1];
  const out = args[args.indexOf('--out') + 1];
  const files = fs.readdirSync(dir).filter((name) => ARTIFACT.test(name) && fs.existsSync(path.join(dir, name, FILE)))
    .sort().map((name) => ({ shard: Number(ARTIFACT.exec(name)[1]), file: path.join(dir, name, FILE) }));
  const shards = unitsOf('test_python');
  const found = shards.filter((shard) => files.some((file) => file.shard === shard));
  const missing = shards.filter((shard) => !found.includes(shard));
  if (missing.length) {
    process.stderr.write(`Python contract evidence is incomplete: shards ${list(missing)} of ${shards.length} brought no ${FILE} `
      + `(artifact foundation-versions-python-windows-<shard>-<attempt>). ${found.length ? `Found shards ${list(found)}.` : 'Found none.'}\n`);
    return 1;
  }
  fs.writeFileSync(out, files.map(({ file }) => `${fs.readFileSync(file, 'utf8').trimEnd()}\n`).join(''), 'utf8');
  return 0;
}

if (require.main === module) process.exitCode = main();
module.exports = { main };
