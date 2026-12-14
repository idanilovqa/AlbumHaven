#!/usr/bin/env node
'use strict';

// Claude Code PreToolUse hook (Edit, Write, MultiEdit), registered in
// .claude/settings.json. It blocks (exit 2) an edit that makes a stylesheet style
// a component it does not own, by the rules of
// scripts/ci/validate-component-css-ownership.cjs and the map in
// tests/ci/component-css-owners.json. It reads only that map and the edited
// file: it compares the file's violations before and after the edit and blocks
// a new one, or a changed one that gains declarations. Deleting or shrinking an
// existing violation, and any edit of an owning file, passes.

const fs = require('node:fs');
const path = require('node:path');
const { buildIndex, checkStylesheet } = require('../ci/validate-component-css-ownership.cjs');

const MAP_RELATIVE = path.join('tests', 'ci', 'component-css-owners.json');
const toPosix = (value) => String(value || '').replaceAll('\\', '/');

// The checkout that holds the file: a worktree has its own map.
function repositoryRootOf(filePath) {
  for (let directory = path.dirname(filePath); ; directory = path.dirname(directory)) {
    if (fs.existsSync(path.join(directory, MAP_RELATIVE))) return directory;
    if (path.dirname(directory) === directory) return null;
  }
}

function replaceText(source, oldText, newText, replaceAll) {
  if (!oldText) return newText;
  if (!source.includes(oldText)) return null;
  return replaceAll ? source.split(oldText).join(newText) : source.replace(oldText, () => newText);
}

// The file's text after the tool runs, or null when the edit cannot apply (the
// tool reports that itself).
function editedText(toolName, input, before) {
  if (toolName === 'Write') return String(input.content ?? '');
  const edits = toolName === 'MultiEdit' ? input.edits || [] : [input];
  let text = before;
  for (const edit of edits) {
    text = replaceText(text, String(edit.old_string ?? ''), String(edit.new_string ?? ''), Boolean(edit.replace_all));
    if (text === null) return null;
  }
  return text;
}

const keyOf = (violation) => `${violation.ruleId}|${violation.component}|${violation.selector}`;

function introducedViolations(beforeViolations, afterViolations) {
  const before = new Map();
  for (const violation of beforeViolations) {
    const list = before.get(keyOf(violation)) || [];
    list.push(new Set(violation.declarations));
    before.set(keyOf(violation), list);
  }
  return afterViolations.filter((violation) => !(before.get(keyOf(violation)) || [])
    .some((declarations) => violation.declarations.every((declaration) => declarations.has(declaration))));
}

function evaluate(payload) {
  const toolName = payload?.tool_name;
  const input = payload?.tool_input || {};
  if (!['Edit', 'Write', 'MultiEdit'].includes(toolName)) return { block: false };
  const filePath = path.resolve(payload.cwd || process.cwd(), String(input.file_path || ''));
  if (path.extname(filePath).toLowerCase() !== '.css') return { block: false };
  const repoRoot = repositoryRootOf(filePath);
  if (!repoRoot) return { block: false };
  const ownerMap = JSON.parse(fs.readFileSync(path.join(repoRoot, MAP_RELATIVE), 'utf8'));
  const relative = toPosix(path.relative(repoRoot, filePath));
  if (!ownerMap.scan.some((directory) => relative.startsWith(`${toPosix(directory)}/`))) return { block: false };

  const before = fs.existsSync(filePath) ? fs.readFileSync(filePath, 'utf8') : '';
  const after = editedText(toolName, input, before);
  if (after === null) return { block: false };
  const index = buildIndex(ownerMap);
  const introduced = introducedViolations(
    checkStylesheet({ filePath: relative, source: before, index }),
    checkStylesheet({ filePath: relative, source: after, index }),
  );
  if (!introduced.length) return { block: false };
  const lines = introduced.map((violation) => {
    const what = violation.ruleId === 'indicator-dot'
      ? `draws an indicator dot on ${violation.componentName} (through .${violation.via})`
      : `styles ${violation.componentName} (.${violation.via})`;
    return `- ${relative}:${violation.line} ${what}. Owning file: ${violation.owner.join(' or ')}. Selector: ${violation.selector}`;
  });
  return {
    block: true,
    message: [
      'Blocked by the component CSS ownership hook (AGENTS.md, Mandatory component reuse):',
      ...lines,
      'Extend the owning component instead: add a variant, option, tone or state in its own stylesheet and use it from the page. Do not restyle the component from this file.',
    ].join('\n'),
  };
}

function main() {
  let raw = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => { raw += chunk; });
  process.stdin.on('end', () => {
    let result;
    try {
      result = evaluate(JSON.parse(raw.replace(/^﻿/, '') || '{}'));
    } catch (error) {
      // A broken hook must not stop unrelated work; the repository check still reports violations.
      process.stderr.write(`component CSS ownership hook skipped: ${error.message}\n`);
      process.exit(0);
    }
    if (result.block) {
      process.stderr.write(`${result.message}\n`);
      process.exit(2);
    }
    process.exit(0);
  });
}

module.exports = { evaluate, editedText, introducedViolations };

if (require.main === module) main();
