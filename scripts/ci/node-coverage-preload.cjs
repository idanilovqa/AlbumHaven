'use strict';

// Preloaded into Node test processes only while coverage is measured: a vm script holding an
// unchanged application file is given that file's path, because V8 reports a script by name.

const path = require('node:path');
const vm = require('node:vm');
const { applicationSources, sourceMatcher } = require('./v8-coverage.cjs');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const fileOf = sourceMatcher(applicationSources());

function named(source, options) {
  const file = fileOf(source);
  if (!file) return options;
  return { ...(typeof options === 'string' ? {} : options), filename: path.join(REPO_ROOT, file) };
}

const { Script, runInContext, runInNewContext, runInThisContext } = vm;
vm.Script = class extends Script {
  constructor(source, options) { super(source, named(source, options)); }
};
vm.runInContext = (source, context, options) => runInContext(source, context, named(source, options));
vm.runInNewContext = (source, context, options) => runInNewContext(source, context, named(source, options));
vm.runInThisContext = (source, options) => runInThisContext(source, named(source, options));
