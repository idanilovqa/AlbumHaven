'use strict';

// Preloaded into the Node test processes of a mutation run only (mutation-javascript.cjs). Stryker
// switches a mutant on through `globalThis.__stryker__.activeMutant`, which it reads from
// process.env. The runtime tests load an application file into a vm context of their own, whose
// global has no `process`, so every mutant would stay switched off there and be reported as
// surviving. This hands each context the active mutant before a script runs in it.

const vm = require('node:vm');

const ACTIVE_MUTANT = process.env.__STRYKER_ACTIVE_MUTANT__;
const NAMESPACE = '__stryker__';

function mark(context) {
  if (ACTIVE_MUTANT === undefined || context === null || typeof context !== 'object' || Object.hasOwn(context, NAMESPACE)) return;
  try {
    // Not enumerable: a test that lists its context's globals sees what it saw before.
    Object.defineProperty(context, NAMESPACE, { value: { activeMutant: ACTIVE_MUTANT }, writable: true, configurable: true });
  } catch {
    // A frozen context cannot be told; its mutants are reported as surviving.
  }
}

const { createContext, runInContext, runInNewContext } = vm;
const { runInContext: scriptRunInContext, runInNewContext: scriptRunInNewContext } = vm.Script.prototype;
vm.createContext = function (context, ...rest) {
  mark(context);
  return createContext.call(this, context, ...rest);
};
vm.runInContext = function (source, context, ...rest) {
  mark(context);
  return runInContext.call(this, source, context, ...rest);
};
vm.runInNewContext = function (source, context = {}, ...rest) {
  mark(context);
  return runInNewContext.call(this, source, context, ...rest);
};
vm.Script.prototype.runInContext = function (context, ...rest) {
  mark(context);
  return scriptRunInContext.call(this, context, ...rest);
};
vm.Script.prototype.runInNewContext = function (context = {}, ...rest) {
  mark(context);
  return scriptRunInNewContext.call(this, context, ...rest);
};
