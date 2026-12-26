'use strict';

// Every count limit of the bounded-interaction contracts (tests/ci/bounded-interactions.json) beside what its own test
// measured, from the evidence files a run wrote:
//   node scripts/ci/count-limits.cjs --evidence <file> [--summary <file>]
// A repeated run counts the same, so a count limit needs little room: the report lists each budget above its measured
// count, widest first, and marks the ones above the margin of the time limits. It only reports and exits 0.
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..', '..');
const readJson = (file) => JSON.parse(fs.readFileSync(path.join(ROOT, 'tests', 'ci', file), 'utf8'));

const readEvidence = (file) => (fs.existsSync(file)
  ? fs.readFileSync(file, 'utf8').split(/\r?\n/u).filter(Boolean).map((line) => JSON.parse(line)) : []);

// The largest count a budget judged, over every measurement of the entry by its own test; null when none did. An
// operation the small cardinality was not judged for (unjudgedSmall) counts at the production cardinality only.
function measuredCount(entry, operation, lines) {
  const counts = lines.filter((line) => !line.focused && line.id === entry.id && line.test === entry.testIdentity)
    .flatMap((line) => Object.entries(line.counts || {})
      .filter(([size]) => Number(size) !== entry.cardinalities.small || !line.unjudgedSmall?.includes(operation))
      .map(([, count]) => count[operation]))
    .filter((count) => typeof count === 'number');
  return counts.length ? Math.max(...counts) : null;
}

function countLimitRows(registry, lines) {
  const width = (row) => (row.measured === 0 ? row.budget * 1e6 : row.budget / row.measured);
  return registry.interactions.filter((entry) => entry.proof === 'contract').flatMap((entry) => (
    Object.entries(entry.budgets).flatMap(([operation, budget]) => {
      const measured = measuredCount(entry, operation, lines);
      return measured === null ? [] : [{ id: entry.id, operation, measured, budget }];
    }))).sort((a, b) => width(b) - width(a) || a.id.localeCompare(b.id) || a.operation.localeCompare(b.operation));
}

function formatCountLimits(rows, margin) {
  const above = rows.filter((row) => row.budget > row.measured);
  const wide = (row) => row.budget > row.measured * margin;
  const heading = '## Count limits beside their measured count';
  if (!rows.length) return `${heading}\n\nNo measured count in this evidence.\n`;
  return [
    heading, '',
    `${rows.length} count limits measured: ${rows.filter((row) => row.budget === row.measured).length} equal their count, ${above.length} are above it, `
      + `${above.filter(wide).length} of those more than ${margin} times (marked). Report only.`, '',
    ...(above.length ? [
      '| | interaction | operation | measured | limit | ratio |',
      '|---|---|---|---|---|---|',
      ...above.map((row) => `| ${wide(row) ? 'WIDE ' : ''}| ${row.id} | ${row.operation} | ${row.measured} | ${row.budget} | `
        + `${row.measured ? Math.round((row.budget / row.measured) * 100) / 100 : 'none measured'} |`),
      '',
    ] : []),
  ].join('\n');
}

function main(argv) {
  const option = (name) => (argv.includes(name) ? argv[argv.indexOf(name) + 1] : null);
  if (!option('--evidence')) throw new Error('usage: count-limits.cjs --evidence <file> [--summary <file>]');
  const text = formatCountLimits(countLimitRows(readJson('bounded-interactions.json'), readEvidence(option('--evidence'))),
    readJson('performance-limit-rules.json').margin);
  if (option('--summary')) fs.appendFileSync(option('--summary'), `\n${text}`, 'utf8');
  else process.stdout.write(text);
}

if (require.main === module) main(process.argv.slice(2));

module.exports = { countLimitRows, formatCountLimits };
