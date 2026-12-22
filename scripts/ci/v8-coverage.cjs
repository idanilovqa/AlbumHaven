'use strict';

// Merges V8 block coverage of the browser application's own JavaScript (P9-TESTARCH-004).
// Tests load one source under many names (a file, a vm script, an injected tag, a routed URL), so
// a script is recognised by its text as well as by its path.

const fs = require('node:fs');
const path = require('node:path');
const { fileURLToPath } = require('node:url');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const SOURCE_ROOT = 'music_app/static';
// Generated from the files measured here, or not ours.
const EXCLUDED = /^music_app\/static\/(vendor\/|js\/runtime-bundle\.js$)/;

function applicationSources(repoRoot = REPO_ROOT) {
  return new Map(fs.readdirSync(path.join(repoRoot, SOURCE_ROOT), { recursive: true })
    .map(name => `${SOURCE_ROOT}/${name.replaceAll('\\', '/')}`)
    .filter(name => name.endsWith('.js') && !EXCLUDED.test(name))
    .sort()
    .map(name => [name, fs.readFileSync(path.join(repoRoot, name), 'utf8')]));
}

/** Finds the application file a script is, or undefined. Playwright appends a sourceURL line. */
function sourceMatcher(sources) {
  const byText = new Map([...sources].map(([name, text]) => [text.trimEnd(), name]));
  return text => byText.get(String(text).replace(/\n\/\/# sourceURL=.*\s*$/, '').trimEnd());
}

class CoverageMerger {
  constructor(sources) {
    this.sources = sources;
    this.files = new Map();
  }

  /** `functions` is V8's own list: outer ranges come first and inner ones override them. */
  add(name, functions) {
    const text = this.sources.get(name);
    if (text === undefined) return;
    const mask = new Uint8Array(text.length);
    let file = this.files.get(name);
    if (!file) this.files.set(name, file = { mask: new Uint8Array(text.length), functions: new Map() });
    for (const { functionName, ranges } of functions) {
      for (const { startOffset, endOffset, count } of ranges) mask.fill(count > 0 ? 1 : 0, startOffset, endOffset);
      if (!functionName) continue;
      const key = `${functionName}@${ranges[0].startOffset}`;
      file.functions.set(key, file.functions.get(key) || ranges[0].count > 0);
    }
    for (let index = 0; index < mask.length; index += 1) file.mask[index] |= mask[index];
  }

  /** NODE_V8_COVERAGE writes one file per process. */
  addNodeDirectory(directory) {
    for (const entry of fs.readdirSync(directory).filter(name => name.endsWith('.json'))) {
      for (const { url, functions } of JSON.parse(fs.readFileSync(path.join(directory, entry), 'utf8')).result) {
        if (url.startsWith('file:')) this.add(path.relative(REPO_ROOT, fileURLToPath(url)).replaceAll('\\', '/'), functions);
      }
    }
  }

  /** The component suite writes the matched scripts of each page. */
  addComponentDirectory(directory) {
    for (const entry of fs.readdirSync(directory).filter(name => name.endsWith('.json'))) {
      for (const { file, functions } of JSON.parse(fs.readFileSync(path.join(directory, entry), 'utf8'))) this.add(file, functions);
    }
  }

  /** Every application file, a file no test loaded included. */
  summary() {
    return [...this.sources].map(([file, text]) => {
      const measured = this.files.get(file);
      const result = { file, lines: 0, coveredLines: 0, functions: 0, coveredFunctions: 0, loaded: Boolean(measured) };
      let offset = 0;
      for (const line of text.split('\n')) {
        const code = line.trim();
        // Blank lines, comments and closing punctuation are not work a test can miss.
        if (code && !/^(\/\/|\/\*|\*)/.test(code) && !/^[{}()[\];,]+$/.test(code)) {
          result.lines += 1;
          if (measured?.mask[offset + line.indexOf(code)]) result.coveredLines += 1;
        }
        offset += line.length + 1;
      }
      if (measured) {
        result.functions = measured.functions.size;
        result.coveredFunctions = [...measured.functions.values()].filter(Boolean).length;
      }
      return result;
    });
  }
}

module.exports = { CoverageMerger, applicationSources, sourceMatcher };
