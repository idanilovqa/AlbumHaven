// The functional write guard's attribution (P9-CI-033): charges the rows and files an invocation changed
// to the cases that own them. functional_write_guard.py resolves each changed row to an owner (media
// folders, an account, or a kind); this module decides whether the invocation's cases own it.
//
// A folder owner is charged to the case that declares it (mutationOwnership.filesystemCopy, or a
// P9-CI-011 owns.files path on the media root), whenever the row landed; it is a violation only when no
// case of the invocation declares it. Account rows pass only for an account the invocation created; the
// worker account is shared by every case. Aggregate rows pass beside an owned folder write, append
// tables accept new rows, ephemeral rows are never charged, and global rows always are, unless the
// shared allowlist (tests/ci/functional-write-allowlist.json) names the table and operation.
//
// tests/ci/functional-known-polluters.json lists the cases whose violations are already known, each with
// the fix item that removes it. The list grants nothing: a listed case is still reported, and it always
// runs in an invocation of its own.

const fs = require('node:fs');
const path = require('node:path');

const KNOWN_POLLUTERS_PATH = path.join(__dirname, '..', '..', 'tests', 'ci', 'functional-known-polluters.json');
const FIX_ITEMS = new Set(['a', 'b', 'c', 'd', 'e', 'f']);
const SAMPLES = 5;

function regexEscape(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

// A media-root-relative glob ('**' any depth, '*' within one folder) as an anchored, case-insensitive
// pattern; a pattern without a wildcard also owns everything below it, like a declared folder copy.
function mediaPattern(glob) {
  const normalized = String(glob || '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
  if (!normalized) return null;
  const source = normalized.split('**').map((part) => part.split('*').map(regexEscape).join('[^/]*')).join('.*');
  return new RegExp(`^${source}${/\*/.test(normalized) ? '' : '(?:/.*)?'}$`, 'i');
}

// The media paths a matrix row declares it owns, relative to the media root.
function declaredMediaPaths(row) {
  const copy = String(row.mutationOwnership?.filesystemCopy || '').replace(/\\/g, '/');
  const owned = (row.preparationAudit?.owns?.files || [])
    .filter((entry) => entry.root === 'media')
    .map((entry) => String(entry.path || '').replace(/\\/g, '/'));
  return [...(copy.toLowerCase().startsWith('media/') ? [copy.slice('media/'.length)] : []), ...owned]
    .filter(Boolean);
}

function loadKnownPolluters(filePath = KNOWN_POLLUTERS_PATH) {
  const list = JSON.parse(fs.readFileSync(filePath, 'utf8'));
  for (const entry of list.entries || []) {
    if (!entry.case || !FIX_ITEMS.has(entry.fix) || !Array.isArray(entry.violations) || !entry.violations.length) {
      throw new Error(`known polluter needs a case, a fix item (a-f) and its violations: ${JSON.stringify(entry)}`);
    }
  }
  return list;
}

// The cases that must keep an invocation of their own until their known-polluter entry is removed.
function knownPolluterCases(list = loadKnownPolluters()) {
  return new Set((list.entries || []).map((entry) => entry.case));
}

// Why a changed row is not owned by any of the invocation's cases, or null when it is; `owners` names
// the cases a folder row is charged to.
// An allowlist entry names its operations, and may limit them to row keys and changed columns: then the
// whole write group must be inside them, from a report with detail (every key listed, the columns of
// its updates), or the group is not allowed.
function allowedWrite(write, entry) {
  if (!entry?.ops?.includes(write.op)) return false;
  if (entry.keys && !(write.keys_complete && write.keys?.every((key) => entry.keys.includes(key)))) return false;
  if (entry.columns && !(Array.isArray(write.columns) && write.columns.every((column) => entry.columns.includes(column)))) {
    return false;
  }
  return true;
}

function rowVerdict(write, cases, allowlist, ownedFolderWrite) {
  if (allowedWrite(write, allowlist.tables?.[write.table])) return { reason: null, owners: [] };
  const owner = write.owner || {};
  if (owner.moved) {
    const from = rowVerdict({ ...write, owner: owner.moved.from }, cases, allowlist, ownedFolderWrite);
    const to = rowVerdict({ ...write, owner: owner.moved.to }, cases, allowlist, ownedFolderWrite);
    return { reason: from.reason || to.reason, owners: [...new Set([...from.owners, ...to.owners])] };
  }
  if (owner.folders) {
    const ownersOf = (folder) => cases.filter((entry) => entry.patterns.some((pattern) => pattern.test(folder)));
    // match 'all': a folder -> rows map of rows that each need every folder owned; only the rows in
    // unowned folders are charged. match 'any': one row group owned when any of its folders is.
    const folders = Array.isArray(owner.folders) ? owner.folders : Object.keys(owner.folders);
    const charged = folders.map(ownersOf);
    const owners = [...new Set(charged.flat().map((entry) => entry.case))];
    if (owner.match === 'any') return { reason: charged.some((list) => list.length) ? null : 'unowned-folder', owners };
    const unowned = folders.filter((_folder, index) => !charged[index].length);
    if (!unowned.length) return { reason: null, owners };
    return {
      reason: 'unowned-folder',
      owners,
      folders: unowned,
      rows: Array.isArray(owner.folders) ? write.rows : unowned.reduce((sum, folder) => sum + owner.folders[folder], 0),
    };
  }
  if (owner.account) {
    return { reason: owner.account === 'created' ? null : `${owner.account}-account`, owners: [] };
  }
  if (owner.unresolved) return { reason: 'unresolved', owners: [] };
  switch (owner.kind) {
    case 'ephemeral':
      return { reason: null, owners: [] };
    case 'append':
      return { reason: write.op === 'insert' ? null : 'changed-image-row', owners: [] };
    case 'aggregate':
      return { reason: ownedFolderWrite ? null : 'aggregate-without-owned-change', owners: [] };
    case 'unclassified':
      return { reason: 'unclassified-table', owners: [] };
    default:
      return { reason: 'global', owners: [] };
  }
}

// The invocation's ownership violations from a `writes` report, one per table, operation and reason
// (a full rescan touches every folder), each marked known when a known-polluter entry of one of its
// cases names the same `table:reason`.
function invocationViolations(report, matrixRows, allowlist, knownPolluters = { entries: [] }) {
  const cases = matrixRows.map((row) => ({
    case: row.case,
    patterns: declaredMediaPaths(row).map(mediaPattern).filter(Boolean),
  }));
  const writes = report.writes || [];
  const verdicts = writes.map((write) => (write.owner?.folders ? rowVerdict(write, cases, allowlist, false) : null));
  const ownedFolderWrite = verdicts.some((verdict) => verdict && !verdict.reason);
  const invocationCases = new Set(cases.map((entry) => entry.case));
  const knownViolations = new Set((knownPolluters.entries || [])
    .filter((entry) => invocationCases.has(entry.case))
    .flatMap((entry) => entry.violations));
  const grouped = new Map();
  writes.forEach((write, index) => {
    const verdict = verdicts[index] || rowVerdict(write, cases, allowlist, ownedFolderWrite);
    if (!verdict.reason) return;
    const key = `${write.table}:${verdict.reason}`;
    const id = `${key}:${write.op}`;
    const violation = grouped.get(id) || {
      table: write.table, op: write.op, reason: verdict.reason, rows: 0, folders: [], samples: [],
      known: knownViolations.has(key),
    };
    violation.rows += Number(verdict.rows ?? write.rows) || 0;
    const folders = verdict.folders || (Array.isArray(write.owner?.folders) ? write.owner.folders : []);
    for (const folder of folders) {
      if (violation.folders.length < SAMPLES && !violation.folders.includes(folder)) violation.folders.push(folder);
    }
    for (const sample of write.samples || []) {
      if (violation.samples.length < SAMPLES) violation.samples.push(sample);
    }
    grouped.set(id, violation);
  });
  const violations = [...grouped.values()];
  for (const problem of report.catalog_problems || []) {
    violations.push({ reason: 'catalog', detail: problem, known: false });
  }
  return violations;
}

// Declared media paths no code creates: neither in the immutable fixture, nor changed by the run, nor
// named by the case's spec or the E2E helpers. A case that creates and removes its own copy within the
// run leaves no trace on disk, so its spec or a helper must at least name the folder.
function declaredPathsNeverCreated(matrixRows, { fixtureMediaRoot, changedPaths = [], sourceText }) {
  const changed = changedPaths.map((entry) => String(entry).replace(/\\/g, '/').toLowerCase());
  const missing = [];
  for (const row of matrixRows) {
    for (const declared of declaredMediaPaths(row)) {
      if (/\*/.test(declared)) continue;
      const lower = declared.toLowerCase();
      if (fs.existsSync(path.join(fixtureMediaRoot, ...declared.split('/')))) continue;
      if (changed.some((entry) => entry === lower || entry.startsWith(`${lower}/`))) continue;
      const leaf = declared.split('/').pop();
      if (leaf && sourceText(row).includes(leaf)) continue;
      missing.push({ case: row.case, path: `media/${declared}` });
    }
  }
  return missing;
}

module.exports = {
  declaredMediaPaths,
  declaredPathsNeverCreated,
  invocationViolations,
  knownPolluterCases,
  loadKnownPolluters,
  mediaPattern,
  regexEscape,
};
