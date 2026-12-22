'use strict';

// Question 27 (owner-approved): a functional case that asserts wall-clock time, or loads the whole
// machine, runs alone on its runner, in a single-lane pack. The @runner-exclusive tag is the decision;
// this scan only catches a forgotten tag. It reads each functional spec and fails a case whose test
// reaches a timing helper, a hand-written timing check or startCpuLoad, directly or through a function
// defined in the same spec, or whose title promises a number of milliseconds or seconds. It never fails
// a tag it cannot justify: cases it cannot see may still be tagged by hand.

const fs = require('node:fs');
const path = require('node:path');

const RUNNER_EXCLUSIVE_TAG = '@runner-exclusive';

// Every helper under tests/e2e/helpers or tests/e2e/support that asserts wall-clock time or loads the
// machine. helperInventoryErrors fails when one is added there without being listed here.
const TIMING_HELPERS = Object.freeze([
  'expectTimingBudget',
  'expectTimingBudgetOutcome',
  'evaluateTimingBudget',
  'evaluatePlaybackStartBudget',
  'assertLongWaveformTimingBudget',
  'assertTitleFollowsSound',
  'expectShownWithinBudgetAndKept',
]);
const LOAD_HELPERS = Object.freeze(['startCpuLoad']);
const HELPER_ROOTS = Object.freeze(['tests/e2e/helpers', 'tests/e2e/support']);

// Hand-written timing checks inside a test or a spec-local function.
const INLINE_TIMING = Object.freeze([
  /expect\(\s*Date\.now\(\)\s*-\s*[\w.]+\s*\)\s*\.toBeLessThan/,
  /\.toBeLessThan(?:OrEqual)?\(\s*[A-Z][A-Z0-9_]*(?:_MS|BUDGET[A-Z0-9_]*|CEILING[A-Z0-9_]*|WITHIN[A-Z0-9_]*)\s*\)/,
]);
const TITLE_TIMING = /\bwithin (?:\d[\d_,.]*\s*(?:ms|s)\b|a second\b)/i;

function regexEscape(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

// The index just past the bracket that closes source[open] ('(', '{' or '['), skipping strings, template
// literals (with their \${} parts), comments and regular-expression literals.
function closingIndex(source, open) {
  const pairs = { '(': ')', '{': '}', '[': ']' };
  const stack = [];
  let previous = '';
  for (let index = open; index < source.length; index += 1) {
    const char = source[index];
    const next = source[index + 1];
    if (stack[stack.length - 1] === '`') {
      if (char === '\\') { index += 1; continue; }
      if (char === '`') { stack.pop(); previous = '`'; if (stack.length === 0) return index + 1; }
      else if (char === '$' && next === '{') { stack.push('}'); index += 1; }
      continue;
    }
    if (char === '/' && next === '/') { index = source.indexOf('\n', index); if (index < 0) return source.length; continue; }
    if (char === '/' && next === '*') { index = source.indexOf('*/', index + 2) + 1; if (index <= 0) return source.length; continue; }
    if (char === '"' || char === "'") {
      for (index += 1; index < source.length && source[index] !== char; index += 1) if (source[index] === '\\') index += 1;
      previous = char;
      continue;
    }
    if (char === '`') { stack.push('`'); previous = char; continue; }
    if (char === '/' && /[(,=:[!&|?{};]|^$/.test(previous)) {
      for (index += 1; index < source.length && source[index] !== '/'; index += 1) {
        if (source[index] === '\\') index += 1;
        else if (source[index] === '[') while (index < source.length && source[index] !== ']') index += source[index] === '\\' ? 2 : 1;
      }
      previous = '/';
      continue;
    }
    if (pairs[char]) stack.push(pairs[char]);
    else if (char === stack[stack.length - 1]) {
      stack.pop();
      if (stack.length === 0) return index + 1;
    }
    if (!/\s/.test(char)) previous = char;
  }
  return source.length;
}

// A function's text from its definition through its body (an arrow function's expression body ends with
// its statement).
function functionText(source, start, paramsOpen) {
  let index = closingIndex(source, paramsOpen);
  while (index < source.length && /[\s=>]/.test(source[index])) index += 1;
  if (source[index] === '{') return source.slice(start, closingIndex(source, index));
  let end = index;
  while (end < source.length && !/[;\n]/.test(source[end])) {
    end = /[({[`'"]/.test(source[end]) ? closingIndex(source, end) : end + 1;
  }
  return source.slice(start, end);
}

const callPattern = (name) => new RegExp(`(?<![\\w.$])${regexEscape(name)}\\s*\\(`);

// Function definitions in one source file (declarations and arrow constants, at any depth), each with its
// own text only.
function localFunctions(source) {
  return [...source.matchAll(
    /^[ \t]*(?:export\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*(\()|^[ \t]*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(\()/gm,
  )].map((match) => {
    const paramsOpen = match.index + match[0].length - 1;
    return { name: match[1] || match[3], body: functionText(source, match.index, paramsOpen) };
  }).filter(({ body }) => /^[^]*?(?:function[^(]*\(|=>)/.test(body));
}

function reasonsIn(text, hazardNames) {
  const reasons = [];
  for (const name of hazardNames) if (callPattern(name).test(text)) reasons.push(name);
  for (const pattern of INLINE_TIMING) if (pattern.test(text)) reasons.push(`inline timing check ${pattern.source}`);
  return reasons;
}

// The spec's own functions that reach a hazard, followed to a fixpoint.
function hazardousLocalFunctions(source) {
  const functions = localFunctions(source);
  const hazards = new Map([...TIMING_HELPERS, ...LOAD_HELPERS].map((name) => [name, name]));
  let changed = true;
  while (changed) {
    changed = false;
    for (const { name, body } of functions) {
      if (hazards.has(name)) continue;
      const reached = reasonsIn(body.slice(body.indexOf('(') + 1), [...hazards.keys()]);
      if (reached.length > 0) {
        hazards.set(name, `${name} -> ${hazards.get(reached[0]) || reached[0]}`);
        changed = true;
      }
    }
  }
  return hazards;
}

// Each test call: its title as written and the call's own text.
function testChunks(source) {
  return [...source.matchAll(/^[ \t]*test(?:\.(?:slow|fixme|fail))?(\()\s*(['"`])/gm)].map((match) => {
    const quote = match[2];
    const titleStart = match.index + match[0].length;
    let end = titleStart;
    while (end < source.length && !(source[end] === quote && source[end - 1] !== '\\')) end += 1;
    const titleTemplate = source.slice(titleStart, end);
    return {
      titleTemplate,
      text: source.slice(match.index, closingIndex(source, match.index + match[0].indexOf('('))),
    };
  });
}

function constants(source) {
  return Object.fromEntries([...source.matchAll(/^const\s+([A-Z][A-Z0-9_]*)\s*=\s*(['"])([^'"\n]*)\2\s*;/gm)]
    .map((match) => [match[1], match[3]]));
}

function titleMatcher(titleTemplate, fileConstants) {
  const resolved = titleTemplate.replace(/\$\{\s*([A-Z][A-Z0-9_]*)\s*\}/g, (whole, name) => (
    Object.hasOwn(fileConstants, name) ? `\u0000${fileConstants[name]}\u0000` : whole
  ));
  const pattern = resolved.split(/\$\{[^}]*\}/).map((part) => regexEscape(part.replaceAll('\u0000', ''))).join('.+?');
  return new RegExp(`^${pattern}$`);
}

// Cases of the contract that the scan finds runner-exclusive and that carry no @runner-exclusive mark.
function runnerExclusiveScanErrors(ownedCases, { repoRoot, readFile = (file) => fs.readFileSync(file, 'utf8') }) {
  const errors = [];
  const byTest = new Map();
  for (const ownedCase of ownedCases) {
    if (!byTest.has(ownedCase.test)) byTest.set(ownedCase.test, []);
    byTest.get(ownedCase.test).push(ownedCase);
  }
  for (const [testPath, cases] of byTest) {
    const source = readFile(path.join(repoRoot, testPath)).replace(/\r\n/g, '\n');
    const hazards = hazardousLocalFunctions(source);
    const fileConstants = constants(source);
    const chunks = testChunks(source).map((chunk) => ({
      matches: titleMatcher(chunk.titleTemplate, fileConstants),
      reasons: reasonsIn(chunk.text, [...hazards.keys()]).map((name) => hazards.get(name) || name),
    }));
    for (const ownedCase of cases) {
      if (ownedCase.runnerExclusive === true) continue;
      const chunk = chunks.find((candidate) => candidate.matches.test(ownedCase.case));
      const reasons = [...(chunk?.reasons || []), ...(TITLE_TIMING.test(ownedCase.case) ? ['title promises a time'] : [])];
      if (reasons.length > 0) {
        errors.push(`functional case needs ${RUNNER_EXCLUSIVE_TAG} (${[...new Set(reasons)].join('; ')}): ${ownedCase.case}`);
      }
    }
  }
  return errors;
}

// Exported helpers under the helper roots that assert time or load the machine but are not listed above.
function helperInventoryErrors({ repoRoot, listFiles = listJavaScriptFiles, readFile = (file) => fs.readFileSync(file, 'utf8') }) {
  const listed = new Set([...TIMING_HELPERS, ...LOAD_HELPERS]);
  const errors = [];
  for (const root of HELPER_ROOTS) {
    for (const file of listFiles(path.join(repoRoot, root))) {
      const source = readFile(file).replace(/\r\n/g, '\n');
      const exported = new Set([
        ...[...source.matchAll(/module\.exports\s*=\s*\{([^}]*)\}/g)].flatMap((match) => match[1].split(',')
          .map((entry) => entry.split(':')[0].trim()).filter(Boolean)),
        ...[...source.matchAll(/^export\s+(?:async\s+)?function\s+([A-Za-z_$][\w$]*)/gm)].map((match) => match[1]),
        ...[...source.matchAll(/^exports\.([A-Za-z_$][\w$]*)\s*=/gm)].map((match) => match[1]),
      ]);
      for (const { name, body } of localFunctions(source)) {
        if (!exported.has(name) || listed.has(name)) continue;
        const own = body.slice(body.indexOf('(') + 1);
        if (callPattern('startCpuLoad').test(own) || INLINE_TIMING.some((pattern) => pattern.test(own))) {
          errors.push(`${path.relative(repoRoot, file).replaceAll('\\', '/')} exports ${name}, which asserts time or loads the machine; list it in scripts/ci/runner-exclusive-scan.cjs`);
        }
      }
    }
  }
  return errors;
}

function listJavaScriptFiles(root) {
  if (!fs.existsSync(root)) return [];
  return fs.readdirSync(root, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(root, entry.name);
    if (entry.isDirectory()) return listJavaScriptFiles(full);
    return /\.(?:c|m)?js$/.test(entry.name) ? [full] : [];
  });
}

module.exports = {
  RUNNER_EXCLUSIVE_TAG,
  TIMING_HELPERS,
  LOAD_HELPERS,
  helperInventoryErrors,
  runnerExclusiveScanErrors,
  titleMatcher,
};
