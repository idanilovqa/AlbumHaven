'use strict';

// JUnit reporter for the Node suites. Node's own reporter names neither the test file nor the
// parent of a subtest; here `classname` is the test file and `name` the path of titles, so the
// flake report, the bounded-interaction check and the slowest-file list can read one report.

const path = require('node:path');

const REPO_ROOT = path.resolve(__dirname, '..', '..');

function escapeXml(value) {
  return String(value ?? '')
    // XML 1.0 forbids these characters even escaped.
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/gu, '')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll('\n', '&#10;');
}

function repositoryPath(file) {
  if (!file) return '';
  return path.relative(REPO_ROOT, path.resolve(file)).replaceAll('\\', '/');
}

module.exports = async function* nodeTestReporter(source) {
  const titles = new Map(); // the open title path of each running file
  yield '<?xml version="1.0" encoding="utf-8"?>\n<testsuites>\n';
  for await (const { type, data } of source) {
    if (type !== 'test:start' && type !== 'test:pass' && type !== 'test:fail') continue;
    const file = repositoryPath(data.file);
    const parents = (titles.get(file) || []).slice(0, data.nesting);
    // A file that fails outside any test is reported under its own machine-specific path.
    const isFile = data.nesting === 0 && repositoryPath(data.name) === file;
    const title = [...parents, isFile ? '(file)' : data.name];
    if (type === 'test:start') {
      titles.set(file, title);
      continue;
    }
    const error = data.details?.error;
    // The failing subtest is reported on its own; its parent adds nothing.
    if (error?.failureType === 'subtestsFailed') continue;
    const seconds = ((data.details?.duration_ms || 0) / 1000).toFixed(6);
    const open = `  <testcase classname="${escapeXml(file)}" name="${escapeXml(title.join(' > '))}" time="${seconds}"`;
    if (type === 'test:fail' && data.todo === undefined) {
      const cause = error?.cause ?? error;
      yield `${open}><failure message="${escapeXml(cause?.message ?? cause)}">${escapeXml(cause?.stack ?? '')}</failure></testcase>\n`;
    } else if (data.skip !== undefined || data.todo !== undefined) {
      const kind = data.skip !== undefined ? 'skipped' : 'todo';
      yield `${open}><skipped type="${kind}" message="${escapeXml(data[kind === 'skipped' ? 'skip' : 'todo'])}"/></testcase>\n`;
    } else yield `${open}/>\n`;
  }
  yield '</testsuites>\n';
};
