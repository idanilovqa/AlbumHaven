const { PERFORMANCE_SHARDS } = require('./resolve-ci-shard.cjs');

function normalizePath(value) {
  return String(value || '').replaceAll('\\', '/').replace(/^\.\//, '');
}

function patternRegex(pattern) {
  const escaped = normalizePath(pattern).replace(/[.+^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`^${escaped.replaceAll('**', '\0').replaceAll('*', '[^/]*').replaceAll('\0', '.*')}$`);
}

function matchesPattern(filePath, pattern) {
  return patternRegex(pattern).test(normalizePath(filePath));
}

// The heavy gates a rule may select (`.github/workflows/heavy-gates.yml`, `scripts/run-regression-gate.ps1`).
const HEAVY_GATES = ['search', 'problematic-files', 'html-reload', 'edit-tags', 'bounded-interactions', 'write-footprint'];

function validatePerformanceChangeImpact(contract, knownTargets) {
  const errors = [];
  if (contract?.schemaVersion !== 1) errors.push('performance change-impact schemaVersion must be 1');
  const targets = new Set(knownTargets || []);
  const rules = Array.isArray(contract?.rules) ? contract.rules : [];
  const requiredPaths = Array.isArray(contract?.requiredPaths) ? contract.requiredPaths : [];
  if (!rules.length) errors.push('performance change-impact contract must define rules');
  for (const [index, rule] of rules.entries()) {
    if (!Array.isArray(rule?.paths) || !rule.paths.length) errors.push(`performance change-impact rule ${index} must define paths`);
    const hasTargets = Array.isArray(rule?.targets) && rule.targets.length > 0;
    const hasGates = Array.isArray(rule?.gates) && rule.gates.length > 0;
    if (!hasTargets && !hasGates) errors.push(`performance change-impact rule ${index} must define targets or gates`);
    for (const gate of rule?.gates || []) {
      if (!HEAVY_GATES.includes(gate)) errors.push(`unknown heavy gate ${gate}`);
    }
    for (const pattern of rule?.paths || []) {
      const normalized = normalizePath(pattern);
      if (!normalized || normalized.startsWith('/') || normalized.startsWith('../') || normalized.includes('/../')) {
        errors.push(`invalid repository path pattern: ${pattern}`);
      }
    }
    for (const target of rule?.targets || []) {
      if (!targets.has(target)) errors.push(`unknown performance target ${target}`);
    }
  }
  for (const requiredPath of requiredPaths) {
    if (!rules.some((rule) => (rule.targets || []).length
      && (rule.paths || []).some((pattern) => matchesPattern(requiredPath, pattern)))) {
      errors.push(`sensitive path ${requiredPath} has no performance target mapping`);
    }
  }
  for (const [gate, gatePaths] of Object.entries(contract?.requiredGatePaths || {})) {
    if (!HEAVY_GATES.includes(gate)) errors.push(`unknown heavy gate ${gate}`);
    for (const gatePath of gatePaths || []) {
      if (!resolveRequiredHeavyGates(contract, [gatePath]).includes(gate)) {
        errors.push(`path ${gatePath} must select the ${gate} heavy gate`);
      }
    }
  }
  return errors;
}

function resolveRequiredHeavyGates(contract, changedPaths) {
  const selected = [];
  for (const rule of contract?.rules || []) {
    const matched = (changedPaths || []).some((filePath) => (
      (rule.paths || []).some((pattern) => matchesPattern(filePath, pattern))
    ));
    if (!matched) continue;
    for (const gate of rule.gates || []) {
      if (!selected.includes(gate)) selected.push(gate);
    }
  }
  return selected;
}

function resolveRequiredPerformanceTargets(contract, changedPaths) {
  const selected = [];
  const seen = new Set();
  for (const rule of contract?.rules || []) {
    const matched = (changedPaths || []).some((filePath) => (
      (rule.paths || []).some((pattern) => matchesPattern(filePath, pattern))
    ));
    if (!matched) continue;
    for (const target of rule.targets || []) {
      if (!seen.has(target)) {
        seen.add(target);
        selected.push(target);
      }
    }
  }
  return selected;
}

function applyPerformanceChangeImpact(pipeline, changedPaths, contract) {
  if (pipeline.pipelineMode !== 'focused-e2e') return pipeline;
  const focusedPerformanceTargets = [...(pipeline.focusedPerformanceTargets || [])];
  for (const target of resolveRequiredPerformanceTargets(contract, changedPaths)) {
    if (!focusedPerformanceTargets.includes(target)) focusedPerformanceTargets.push(target);
  }
  const selected = new Set(focusedPerformanceTargets);
  const focusedPerformanceShards = Object.entries(PERFORMANCE_SHARDS)
    .filter(([, config]) => config.targets.some((target) => selected.has(target)))
    .map(([shard]) => shard);
  return { ...pipeline, focusedPerformanceTargets, focusedPerformanceShards };
}

module.exports = {
  HEAVY_GATES,
  applyPerformanceChangeImpact,
  matchesPattern,
  resolveRequiredHeavyGates,
  resolveRequiredPerformanceTargets,
  validatePerformanceChangeImpact,
};
