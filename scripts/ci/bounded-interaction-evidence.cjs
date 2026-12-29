'use strict';

// What the contract tests of the bounded-interaction registry are, and what counts as their evidence: shared by the
// gate that runs them (scripts/run-bounded-interactions.cjs) and the reader of a PR Gates run's results
// (scripts/ci/proven-contracts.cjs), so both hold a contract to the same measurements. It needs no installed package.

const TEST_SELECTION = /^tests\/.+\.(js|cjs|py)(::.+)?$/;

// Test files and pytest node ids (`file::test`) a contract command names.
function testSelections(command) {
  return String(command || '').split(/\s+/)
    .map(token => token.replaceAll('\\', '/'))
    .filter(token => TEST_SELECTION.test(token));
}

const fileOf = selection => selection.split('::')[0];
const isPython = selection => fileOf(selection).endsWith('.py');

// A pytest node id as JUnit names it: { classname, name }.
function pytestIdentity(node) {
  const [file, ...parts] = node.split('::');
  const module = file.replace(/\.py$/, '').replaceAll('/', '.');
  return { module, classname: [module, ...parts.slice(0, -1)].join('.'), name: parts.at(-1) };
}

const evidenceLines = text => text.split(/\r?\n/).filter(Boolean).map(line => JSON.parse(line));

// The first budgeted operation of an entry that a line gives no count for, as "<operation> at <cardinality>".
function missingCount(entry, counts) {
  for (const cardinality of [entry.cardinalities?.small, entry.cardinalities?.production]) {
    for (const operation of Object.keys(entry.budgets || {})) {
      if (typeof counts?.[cardinality]?.[operation] !== 'number') return `${operation} at ${cardinality}`;
    }
  }
  return null;
}

// Each selected entry's own test must have measured the entry's id, or every id
// in its explicit `measures` list. A line that measured the entry's own id also
// carries the count of every budgeted operation at both cardinalities.
// A `focused` line was measured against the test's own registry: it is there
// for its counts and proves no entry.
function measurementErrors(entries, recorded) {
  const lines = recorded.filter(line => !line.focused);
  return entries.flatMap(entry => (entry.measures || [entry.id]).flatMap((id) => {
    const measured = lines.filter(line => line.id === id && line.test === entry.testIdentity);
    if (!measured.length) return [`${entry.id}: its test "${entry.testIdentity}" did not measure ${id}`];
    if (id !== entry.id) return [];
    const missing = measured.map(line => missingCount(entry, line.counts));
    return missing.includes(null) ? [] : [`${entry.id}: its test "${entry.testIdentity}" recorded no count of ${missing[0]}`];
  }));
}

const XML_ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };

function junitTestcases(xml) {
  const cases = [];
  const pattern = /<testcase\b([^>]*?)(\/>|>([\s\S]*?)<\/testcase>)/g;
  for (const [, attributes, , body = ''] of xml.matchAll(pattern)) {
    const attribute = name => (new RegExp(`\\b${name}="([^"]*)"`).exec(attributes)?.[1] ?? '')
      .replace(/&(amp|lt|gt|quot|apos);/g, (_, entity) => XML_ENTITIES[entity]);
    const skipped = /<skipped\b[^>]*\btype="([^"]*)"/.exec(body);
    cases.push({ classname: attribute('classname'), name: attribute('name'), skipped: skipped ? skipped[1] : null, passed: !/<(?:failure|error|skipped)\b/.test(body) });
  }
  return cases;
}

module.exports = { evidenceLines, fileOf, isPython, junitTestcases, measurementErrors, pytestIdentity, testSelections };
