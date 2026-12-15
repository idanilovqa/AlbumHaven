#!/usr/bin/env node
'use strict';

// Mandatory component reuse (AGENTS.md): a component owns its own shape and
// states. A stylesheet that is not the component's own file must not style the
// component's classes (root, BEM parts __x/--x, ::before/::after), and must not
// draw an indicator dot (a small round ::before/::after) on a component's
// element, whether it reaches the element through a component class or through a
// page class placed on that element in markup. The component -> owning css map
// is tests/ci/component-css-owners.json. There are no allowlists or baselines.

const fs = require('node:fs');
const path = require('node:path');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const MAP_PATH = path.join(REPO_ROOT, 'tests', 'ci', 'component-css-owners.json');

const toPosix = (value) => String(value || '').replaceAll('\\', '/');

function loadOwnerMap(mapPath = MAP_PATH) {
  return JSON.parse(fs.readFileSync(mapPath, 'utf8'));
}

// --- CSS parsing -----------------------------------------------------------

function stripComments(source) {
  // Keeps newlines so reported line numbers stay exact.
  return source.replace(/\/\*[\s\S]*?\*\//g, (comment) => comment.replace(/[^\n]/g, ' '));
}

// Returns style rules { selector, declarations, line }; descends into
// conditional group at-rules and skips the rest (@keyframes, @font-face).
function parseRules(source) {
  const text = stripComments(source);
  const rules = [];
  let line = 1;
  let preludeStart = 0;
  let preludeLine = 1;
  const stack = []; // 'group' | 'rule' | 'skip'
  let declarationsStart = 0;
  let quote = null;
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index];
    if (char === '\n') line += 1;
    if (quote) {
      if (char === '\\') index += 1;
      else if (char === quote) quote = null;
      continue;
    }
    if (char === '"' || char === "'") { quote = char; continue; }
    const inRule = stack[stack.length - 1] === 'rule';
    const inSkip = stack.includes('skip');
    if (char === '{') {
      const prelude = text.slice(preludeStart, index).trim();
      if (inSkip || inRule) stack.push('skip');
      else if (prelude.startsWith('@')) {
        stack.push(/^@(media|supports|container|layer|document|scope)\b/i.test(prelude) ? 'group' : 'skip');
      } else {
        stack.push('rule');
        rules.push({ selector: prelude, line: preludeLine + leadingNewlines(text.slice(preludeStart, index)), declarations: '' });
        declarationsStart = index + 1;
      }
      preludeStart = index + 1;
      preludeLine = line;
    } else if (char === '}') {
      const closed = stack.pop();
      if (closed === 'rule' && rules.length) rules[rules.length - 1].declarations = text.slice(declarationsStart, index);
      preludeStart = index + 1;
      preludeLine = line;
    } else if (char === ';' && !inRule && !inSkip) {
      preludeStart = index + 1; // top-level @import / @charset
      preludeLine = line;
    }
  }
  return rules;
}

function leadingNewlines(value) {
  const leading = value.match(/^\s*/)[0];
  return (leading.match(/\n/g) || []).length;
}

// Splits on a separator at the top level (outside (), [] and strings).
function splitTopLevel(value, isSeparator) {
  const parts = [];
  let depth = 0;
  let quote = null;
  let start = 0;
  for (let index = 0; index < value.length; index += 1) {
    const char = value[index];
    if (quote) {
      if (char === '\\') index += 1;
      else if (char === quote) quote = null;
      continue;
    }
    if (char === '"' || char === "'") quote = char;
    else if (char === '(' || char === '[') depth += 1;
    else if (char === ')' || char === ']') depth -= 1;
    else if (depth === 0 && isSeparator(char, index)) {
      parts.push(value.slice(start, index));
      start = index + 1;
    }
  }
  parts.push(value.slice(start));
  return parts;
}

const splitSelectorList = (selector) => splitTopLevel(selector, (char) => char === ',').map((part) => part.trim()).filter(Boolean);

// The subject compound: the part of a complex selector after its last
// top-level combinator. That compound names the element the rule styles.
function subjectCompound(complexSelector) {
  const normalized = complexSelector.replace(/\s*([>+~])\s*/g, '$1').trim();
  const parts = splitTopLevel(normalized, (char) => char === ' ' || char === '>' || char === '+' || char === '~');
  return parts.filter(Boolean).pop() || '';
}

// Describes the element(s) a selector's subject can be: the class sets it
// requires, the attribute names it requires, and the pseudo-element it styles.
// :is()/:where()/:matches() arguments are alternatives for the same element;
// :not()/:has() and other functional pseudo-classes are ignored.
function subjectAlternatives(compound) {
  const pseudoElement = (compound.match(/::?(before|after)\b/i) || [])[1]?.toLowerCase() || null;
  let base = { classes: [], attributes: [] };
  let alternatives = [base];
  let index = 0;
  while (index < compound.length) {
    const rest = compound.slice(index);
    const functional = rest.match(/^:(is|where|matches|-webkit-any|not|has|nth-[a-z-]+|host|host-context|lang|dir|state)\(/i);
    if (functional) {
      const open = index + functional[0].length - 1;
      const close = matchingParen(compound, open);
      const inner = compound.slice(open + 1, close);
      if (/^(is|where|matches|-webkit-any)$/i.test(functional[1])) {
        const innerAlternatives = splitSelectorList(inner).flatMap((selector) => subjectAlternatives(subjectCompound(selector)).alternatives);
        alternatives = alternatives.flatMap((alternative) => innerAlternatives.map((innerAlternative) => ({
          classes: [...alternative.classes, ...innerAlternative.classes],
          attributes: [...alternative.attributes, ...innerAlternative.attributes],
        })));
      }
      index = close + 1;
      continue;
    }
    const classMatch = rest.match(/^\.(-?[_a-zA-Z][\w-]*)/);
    if (classMatch) {
      alternatives.forEach((alternative) => alternative.classes.push(classMatch[1]));
      index += classMatch[0].length;
      continue;
    }
    const attributeMatch = rest.match(/^\[\s*([\w-]+)/);
    if (attributeMatch) {
      alternatives.forEach((alternative) => alternative.attributes.push(attributeMatch[1]));
      index = matchingBracket(compound, index) + 1;
      continue;
    }
    index += 1;
  }
  return { pseudoElement, alternatives };
}

function matchingParen(value, open) {
  let depth = 0;
  for (let index = open; index < value.length; index += 1) {
    if (value[index] === '(') depth += 1;
    else if (value[index] === ')') { depth -= 1; if (depth === 0) return index; }
  }
  return value.length - 1;
}

function matchingBracket(value, open) {
  const close = value.indexOf(']', open);
  return close === -1 ? value.length - 1 : close;
}

// --- Component map -----------------------------------------------------------

function buildIndex(ownerMap) {
  const components = ownerMap.components.map((component) => ({
    ...component,
    css: component.css.map(toPosix),
    hostClasses: new Set(component.hostClasses || []),
    hostAttributes: new Set(component.hostAttributes || []),
  }));
  return { components, maxSizePx: ownerMap.indicator?.maxSizePx ?? 12 };
}

function classBelongsTo(className, component) {
  return component.classes.some((root) => className === root || className.startsWith(`${root}__`) || className.startsWith(`${root}--`));
}

function componentOfClass(className, components) {
  return components.find((component) => classBelongsTo(className, component)) || null;
}

// --- Declarations ------------------------------------------------------------

function declarationMap(declarations) {
  const map = new Map();
  for (const declaration of splitTopLevel(declarations, (char) => char === ';')) {
    const colon = declaration.indexOf(':');
    if (colon === -1) continue;
    map.set(declaration.slice(0, colon).trim().toLowerCase(), declaration.slice(colon + 1).replace(/!important/i, '').trim());
  }
  return map;
}

function isSmallRoundDot(declarations, maxSizePx) {
  const map = declarationMap(declarations);
  if (!/^50%$/.test(map.get('border-radius') || '')) return false;
  const sizes = ['width', 'height'].filter((name) => map.has(name)).map((name) => map.get(name));
  if (!sizes.length) return false;
  return sizes.every((value) => {
    const match = value.match(/^(\d+(?:\.\d+)?)px$/);
    return match && Number(match[1]) <= maxSizePx;
  });
}

// --- Checks ------------------------------------------------------------------

function isOwnerFile(filePath, component) {
  return component.css.includes(toPosix(filePath));
}

// Returns every violation in one stylesheet's source.
function checkStylesheet({ filePath, source, index }) {
  const file = toPosix(filePath);
  const violations = [];
  for (const rule of parseRules(source)) {
    const seen = new Set();
    const report = (ruleId, component, via) => {
      if (seen.has(`${ruleId}:${component.id}`)) return;
      seen.add(`${ruleId}:${component.id}`);
      violations.push({
        ruleId,
        file,
        line: rule.line,
        selector: rule.selector.replace(/\s+/g, ' ').trim(),
        declarations: [...declarationMap(rule.declarations)].map(([name, value]) => `${name}: ${value}`),
        component: component.id,
        componentName: component.name,
        owner: component.css,
        via,
      });
    };
    const dot = isSmallRoundDot(rule.declarations, index.maxSizePx);
    for (const selector of splitSelectorList(rule.selector)) {
      const { pseudoElement, alternatives } = subjectAlternatives(subjectCompound(selector));
      for (const alternative of alternatives) {
        for (const component of index.components) {
          if (isOwnerFile(file, component)) continue;
          const literal = alternative.classes.find((className) => classBelongsTo(className, component));
          if (literal) report('component-class', component, literal);
          if (!dot || !pseudoElement) continue;
          const host = literal
            || alternative.classes.find((className) => component.hostClasses.has(className))
            || alternative.attributes.find((attribute) => component.hostAttributes.has(attribute));
          if (host) report('indicator-dot', component, host);
        }
      }
    }
  }
  return violations;
}

// --- Host discovery (page classes placed on a component's element) -----------

const TOKEN = /^-?[_a-zA-Z][\w-]*$/;
// A recorded host is a compound page class (bare words such as `button` or
// `disabled` are generic), not a state flag or an attribute name.
const HOST_TOKEN = /^(?!(?:is|has|js|data)-)[a-z][a-z0-9]*(?:(?:--?|__?)[a-z0-9]+)+$/;

function listFiles(directory, extension, exclude, repoRoot) {
  if (!fs.existsSync(directory)) return [];
  return fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const entryPath = path.join(directory, entry.name);
    if (exclude.has(toPosix(path.relative(repoRoot, entryPath)))) return [];
    if (entry.isDirectory()) return listFiles(entryPath, extension, exclude, repoRoot);
    return entry.name.endsWith(extension) ? [entryPath] : [];
  });
}

// hosts: Map component id -> { classes: Set, attributes: Set }, filled in place.
function addHostTokens(tokens, attributes, components, hosts, component = null) {
  const valid = tokens.filter((token) => TOKEN.test(token));
  const owners = component ? [component] : components.filter((candidate) => valid.some((token) => classBelongsTo(token, candidate)));
  for (const owner of owners) {
    const found = hosts.get(owner.id);
    for (const token of valid) {
      if (HOST_TOKEN.test(token) && !componentOfClass(token, components)) found.classes.add(token);
    }
    for (const attribute of attributes) found.attributes.add(attribute);
  }
}

function discoverHostsInTemplate(source, components, hosts) {
  for (const tag of source.matchAll(/<[a-zA-Z][\w-]*\b[^>]*\bclass="([^"]*)"[^>]*>/g)) {
    const attributes = [...tag[0].matchAll(/\s(data-[\w-]+)/g)].map((match) => match[1]);
    addHostTokens(tag[1].replace(/\{[{%][\s\S]*?[%}]\}/g, ' ').split(/\s+/), attributes, components, hosts);
  }
  discoverHostsInCalls(source, components, hosts, 'macros');
}

function discoverHostsInScript(source, components, hosts) {
  for (const literal of source.matchAll(/'([^'\n]*)'|"([^"\n]*)"|`([^`]*)`/g)) {
    // Only a literal made entirely of class tokens is a class list, not prose.
    const tokens = (literal[1] ?? literal[2] ?? literal[3]).replace(/\$\{[^}]*\}/g, ' ').split(/\s+/).filter(Boolean);
    if (tokens.length > 1 && tokens.every((token) => TOKEN.test(token))) addHostTokens(tokens, [], components, hosts);
  }
  discoverHostsInCalls(source, components, hosts, 'factories');
}

// class_name='x' / className: 'x' passed to a component's macro or factory.
function discoverHostsInCalls(source, components, hosts, kind) {
  for (const component of components) {
    for (const name of component[kind] || []) {
      for (const call of source.matchAll(new RegExp(`\\b${name}\\(`, 'g'))) {
        const window = source.slice(call.index, call.index + 800);
        const args = window.slice(0, callEnd(window));
        for (const value of args.matchAll(/\bclass_?[nN]ame\s*[:=]\s*(?:'([^']*)'|"([^"]*)"|`([^`]*)`)/g)) {
          addHostTokens((value[1] ?? value[2] ?? value[3]).replace(/\$\{[^}]*\}/g, ' ').split(/\s+/), [], components, hosts, component);
        }
      }
    }
  }
}

function callEnd(window) {
  let depth = 0;
  for (let index = 0; index < window.length; index += 1) {
    if (window[index] === '(') depth += 1;
    else if (window[index] === ')') { depth -= 1; if (depth === 0) return index; }
  }
  return window.length;
}

// Page classes and data attributes that markup places on each component's
// element. Recorded in the owner map (so the edit-time hook needs no scan) and
// re-derived here so a stale record fails CI.
function discoverHosts(ownerMap, repoRoot = REPO_ROOT) {
  const { components } = buildIndex(ownerMap);
  const hosts = new Map(components.map((component) => [component.id, { classes: new Set(), attributes: new Set() }]));
  const exclude = new Set((ownerMap.hostSources?.exclude || []).map(toPosix));
  const read = (directory, extension) => listFiles(path.join(repoRoot, directory), extension, exclude, repoRoot)
    .map((file) => fs.readFileSync(file, 'utf8'));
  for (const directory of ownerMap.hostSources?.templates || []) {
    for (const source of read(directory, '.html')) discoverHostsInTemplate(source, components, hosts);
  }
  for (const directory of ownerMap.hostSources?.scripts || []) {
    for (const source of read(directory, '.js')) discoverHostsInScript(source, components, hosts);
  }
  return hosts;
}

function staleHostRecords(ownerMap, hosts) {
  const stale = [];
  for (const component of ownerMap.components) {
    const found = hosts.get(component.id);
    for (const [field, discovered] of [['hostClasses', found.classes], ['hostAttributes', found.attributes]]) {
      const recorded = new Set(component[field] || []);
      const missing = [...discovered].filter((value) => !recorded.has(value));
      const gone = [...recorded].filter((value) => !discovered.has(value));
      if (missing.length || gone.length) stale.push({ component: component.id, field, missing, gone });
    }
  }
  return stale;
}

function syncHostRecords(ownerMap, hosts) {
  for (const component of ownerMap.components) {
    const found = hosts.get(component.id);
    component.hostClasses = [...found.classes].sort();
    component.hostAttributes = [...found.attributes].sort();
  }
  return ownerMap;
}

// --- Entry point ---------------------------------------------------------------

function mapPathFor(repoRoot) {
  return path.join(repoRoot, 'tests', 'ci', 'component-css-owners.json');
}

function validateRepository({ repoRoot = REPO_ROOT, ownerMap = loadOwnerMap(mapPathFor(repoRoot)) } = {}) {
  const index = buildIndex(ownerMap);
  const staleHosts = staleHostRecords(ownerMap, discoverHosts(ownerMap, repoRoot));
  const violations = [];
  for (const directory of ownerMap.scan) {
    for (const file of listFiles(path.join(repoRoot, directory), '.css', new Set(), repoRoot).sort()) {
      const relative = toPosix(path.relative(repoRoot, file));
      violations.push(...checkStylesheet({ filePath: relative, source: fs.readFileSync(file, 'utf8'), index }));
    }
  }
  return { violations, staleHosts };
}

function formatViolation(violation) {
  const what = violation.ruleId === 'indicator-dot'
    ? `draws an indicator dot on ${violation.componentName} (via ${violation.via})`
    : `styles ${violation.componentName} class .${violation.via}`;
  return `${violation.file}:${violation.line} ${what}; extend ${violation.owner.join(' or ')} with a variant, option or state instead. Selector: ${violation.selector}`;
}

function main(argv) {
  if (argv.includes('--sync-hosts')) {
    const ownerMap = loadOwnerMap();
    fs.writeFileSync(MAP_PATH, `${JSON.stringify(syncHostRecords(ownerMap, discoverHosts(ownerMap)), null, 2)}\n`);
    console.log(`Recorded component host classes in ${toPosix(path.relative(REPO_ROOT, MAP_PATH))}.`);
    return 0;
  }
  const { violations, staleHosts } = validateRepository();
  for (const stale of staleHosts) {
    console.error(`tests/ci/component-css-owners.json ${stale.component}.${stale.field} is stale (missing: ${stale.missing.join(' ') || '-'}; gone: ${stale.gone.join(' ') || '-'}). Run node scripts/ci/validate-component-css-ownership.cjs --sync-hosts.`);
  }
  if (argv.includes('--json')) {
    process.stdout.write(`${JSON.stringify(violations, null, 2)}\n`);
  } else {
    for (const violation of violations) console.error(formatViolation(violation));
  }
  if (violations.length || staleHosts.length) {
    console.error(`\n${violations.length} component CSS ownership violation(s). Extend the owning component instead of styling it from another stylesheet (AGENTS.md, Mandatory component reuse).`);
    return 1;
  }
  console.log('Component CSS ownership: no violations.');
  return 0;
}

module.exports = {
  MAP_PATH,
  buildIndex,
  checkStylesheet,
  discoverHosts,
  formatViolation,
  loadOwnerMap,
  parseRules,
  staleHostRecords,
  syncHostRecords,
  validateRepository,
};

if (require.main === module) process.exitCode = main(process.argv.slice(2));
