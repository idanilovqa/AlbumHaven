'use strict';

// pr-gates.yml read as text by the validators. A copied job (tests/ci/ci-waves.json) holds aliases of its original's
// keys (`steps: *performance-steps`); jobSource expands them, so a rule that reads a job sees what GitHub runs, never an
// alias it would pass over because nothing matched. GitHub takes YAML anchors and aliases, not merge keys (`<<:`).

const fs = require('node:fs');
const path = require('node:path');

const PR_GATES_PATH = path.join(__dirname, '..', '..', '.github', 'workflows', 'pr-gates.yml');
const indentOf = (line) => line.length - line.trimStart().length;

// The workflow with every `key: *anchor` replaced by the anchored value: an inline one on the same line, a block one
// as the lines under the anchor, re-indented to the alias's key.
function expandAliases(workflow) {
  const lines = String(workflow || '').replace(/\r\n/g, '\n').split('\n');
  const anchors = new Map();
  lines.forEach((line, index) => {
    const found = /^(\s*)([A-Za-z0-9_-]+): &([A-Za-z0-9_-]+)(?: (.*))?$/.exec(line);
    if (!found) return;
    const indent = found[1].length;
    let end = index + 1;
    while (end < lines.length && (lines[end].trim() === '' || indentOf(lines[end]) > indent)) end += 1;
    while (end > index + 1 && lines[end - 1].trim() === '') end -= 1;
    anchors.set(found[3], { indent, inline: found[4], block: lines.slice(index + 1, end) });
  });
  if (/^\s*<<:/m.test(lines.join('\n'))) throw new Error('pr-gates.yml must not use YAML merge keys: GitHub refuses them');
  return lines.flatMap((line) => {
    const alias = /^(\s*)([A-Za-z0-9_-]+): \*([A-Za-z0-9_-]+)\s*$/.exec(line);
    if (!alias) return [line.replace(/: &[A-Za-z0-9_-]+(?= |$)/, ':')];
    const anchor = anchors.get(alias[3]);
    if (!anchor) throw new Error(`pr-gates.yml uses the alias *${alias[3]} without its anchor`);
    if (anchor.inline !== undefined) return [`${alias[1]}${alias[2]}: ${anchor.inline}`];
    const shift = alias[1].length - anchor.indent;
    return [`${alias[1]}${alias[2]}:`, ...anchor.block.map((own) => (own.trim() === '' ? own
      : shift >= 0 ? ' '.repeat(shift) + own : own.slice(-shift)))];
  }).join('\n');
}

// A job's source, found by its name: from its key to the next job key at the same indentation, aliases expanded. Jobs
// may be reordered, so no rule may depend on which job follows another. `raw` keeps the aliases.
function jobSource(workflow, jobName, { raw = false } = {}) {
  const text = raw ? String(workflow || '').replace(/\r\n/g, '\n') : `${expandAliases(workflow)}\n`;
  const header = new RegExp(`^  ${jobName}:\\n`, 'm').exec(text);
  if (!header) return '';
  const rest = text.slice(header.index + header[0].length);
  const next = /^  [A-Za-z0-9_-]+:\n/m.exec(rest);
  return text.slice(header.index, header.index + header[0].length + (next ? next.index : rest.length));
}

function needsOf(source) {
  const block = /^    needs:\n((?:      - [A-Za-z0-9_-]+\n)+)/m.exec(source);
  return block ? [...block[1].matchAll(/- ([A-Za-z0-9_-]+)/g)].map((match) => match[1]) : [];
}

// A job's keys at `indent` (4: the job's own, 6: under strategy) with each one's text.
function keysOf(source, indent) {
  const keys = {};
  let current = null;
  for (const line of source.split('\n').slice(1)) {
    const key = new RegExp(`^ {${indent}}([A-Za-z0-9_-]+):`).exec(line);
    if (key && indentOf(line) === indent) {
      current = key[1];
      keys[current] = [line];
    } else if (current && (line.trim() === '' || indentOf(line) > indent)) keys[current].push(line);
    else current = null;
  }
  return Object.fromEntries(Object.entries(keys).map(([key, own]) => [key, own.join('\n').trimEnd()]));
}

// pr-gates.yml as GitHub runs it, for a reader that scans its text: aliases expanded, LF line ends.
function readPrGates() {
  return expandAliases(fs.readFileSync(PR_GATES_PATH, 'utf8'));
}

module.exports = { PR_GATES_PATH, expandAliases, jobSource, keysOf, needsOf, readPrGates };
