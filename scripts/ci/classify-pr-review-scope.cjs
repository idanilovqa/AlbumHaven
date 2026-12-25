const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const {
  applyPerformanceChangeImpact,
  matchesPattern,
  resolveRequiredPerformanceTargets,
} = require('./performance-change-impact.cjs');
const {
  PIPELINE_WORKFLOW,
  changesAndroidJobs,
  classifyChangePaths,
  selectCiJobs,
  selectClassJobs,
  selectIntermediateJobs,
  selectPipelineTier,
} = require('./pipeline-change-class.cjs');
const { PERFORMANCE_PROFILES } = require('./resolve-ci-shard.cjs');

const INCREMENTAL_LINE_LIMIT = 250;
const FOCUSED_E2E_LABEL = 'ci:focused-e2e';
const FORCE_FULL_REVIEW_LABEL = 'ci:full-review';
const FOCUSED_RELATED_LABEL = 'ci:focused-related';
const FOCUSED_REQUEST_PATTERN = /<!--\s*album-haven-focused-e2e:({[\s\S]*?})\s*-->/gi;
// The areas a marker may name are the areas the functional registry's cases carry (tests/ci/functional-shards.json):
// a fixed list here left out every area added after it, and kept one no case has.
function supportedFocusedAreas() {
  const { functionalCaseAreas } = require('./validate-functional-shards.cjs');
  return [...new Set(require('./plan-functional-suite.cjs').readRegistry().cases.flatMap(functionalCaseAreas))];
}
// Functional labels name suites (ci:e2e:<suite>); the run plans the selected cases of the registry
// (tests/ci/functional-shards.json `cases`) into jobs (scripts/ci/plan-ci.cjs), and each runs only those.
const FUNCTIONAL_SUITE_LABELS = Object.freeze(Object.keys(require('./validate-functional-shards.cjs').FUNCTIONAL_SUITES));
const PHASE7_TARGETS = ['phase7-auth', 'phase7-admin'];
// Performance labels name fixture profiles (ci:e2e-performance:<profile>); the CI planner (scripts/ci/plan-ci.cjs)
// spreads the selected targets over jobs from their measured times.
const PERFORMANCE_PROFILE_NAMES = Object.freeze(Object.keys(PERFORMANCE_PROFILES));
const SUPPORTED_PERFORMANCE_TARGETS = Object.freeze(PERFORMANCE_PROFILE_NAMES.flatMap(
  (profile) => PERFORMANCE_PROFILES[profile].targets,
));

function profilesOwning(targets) {
  return PERFORMANCE_PROFILE_NAMES.filter((profile) => PERFORMANCE_PROFILES[profile].targets.some((target) => targets.includes(target)));
}

// The performance selection the planner receives: each profile with its selected targets in run order.
function performanceSelection({ profiles = [], targets = [] }) {
  const selection = {};
  for (const profile of PERFORMANCE_PROFILE_NAMES) {
    const selected = PERFORMANCE_PROFILES[profile].targets
      .filter((target) => profiles.includes(profile) || targets.includes(target));
    if (selected.length) selection[profile] = selected;
  }
  return selection;
}

function normalizePath(filePath) {
  return String(filePath || '').replaceAll('\\', '/').replace(/^\.\//, '');
}

function isDocumentationPath(filePath) {
  const normalized = normalizePath(filePath);
  const lower = normalized.toLowerCase();
  // Downloadable helpers remain executable code even when shipped under docs/.
  if (/\.(?:ps1|py)$/.test(lower)) return false;
  return lower.startsWith('docs/') || (!normalized.includes('/') && lower.endsWith('.md'));
}

// Native owners, hybrid bridge/playback owners, shared contracts, and this classifier can change
// Android behavior or test selection. Markdown under native paths remains documentation-only.
const ANDROID_PATH_PATTERNS = Object.freeze([
  'apps/android-shell/**',
  'packages/native/**',
  'music_app/static/js/runtime/android-bridge-client.js',
  'music_app/static/js/runtime/playback-engine.js',
  'music_app/static/js/runtime/player-browser-playback-integration.js',
  'music_app/static/js/runtime/player-streaming-engine.js',
  'music_app/static/js/runtime/player-state-persistence-helpers.js',
  'scripts/ci/classify-pr-review-scope.cjs',
  'tests/fixtures/android-bridge/**',
  // Every fixture a Kotlin test reads beside a server or JS test (pr-review-scope.test.js guards this).
  'tests/fixtures/listen-sessions-v1.json',
  'tests/fixtures/playback-handover-yield-v1.json',
  'tests/fixtures/playback-protocol-v1.json',
  'tests/fixtures/playback-seek-table-v1.json',
  'scripts/ci/android-update-e2e.py',
  'tests/py/test_playback_decoder_conformance.py',
  // The emulator's real-server cases' own web side and runner.
  'tests/e2e/android-handover/**',
  'playwright.android-handover.config.js',
  'scripts/ci/android-real-server-e2e.sh',
  'scripts/ci/make-test-server-certificate.sh',
  'scripts/ci/check-release-network-security.sh',
  // Server owners the phone's real-server cases drive (owner, 2026-11-30): playback claims,
  // handover, the playback routes and the listen write.
  'music_app/services/playback_claims_postgres.py',
  'music_app/services/playback_handover.py',
  'music_app/routes/playback_*.py',
  'music_app/services/lastfm_sync_bridge.py',
  // The seek-table reference SeekTableTest pins the phone's lookup against.
  'music_app/services/playback_seek_table.py',
]);
// A release bump (scripts/prepare_release.py always writes version.py) names the version stable
// promotion builds and the changelog it requires; promotion accepts only a head whose own run
// passed the Android jobs, so a release head always runs them.
const RELEASE_BUMP_PATHS = Object.freeze(['version.py']);
function isAndroidPath(filePath) {
  const normalized = normalizePath(filePath);
  return RELEASE_BUMP_PATHS.includes(normalized) || (!normalized.toLowerCase().endsWith('.md')
    && ANDROID_PATH_PATTERNS.some((pattern) => matchesPattern(normalized, pattern)));
}

function parseNumstat(numstat) {
  return String(numstat || '')
    .split(/\r?\n/)
    .filter(Boolean)
    .map((line) => {
      const firstTab = line.indexOf('\t');
      const secondTab = line.indexOf('\t', firstTab + 1);
      if (firstTab < 1 || secondTab <= firstTab + 1 || secondTab === line.length - 1) {
        throw new Error(`Invalid git numstat line: ${line}`);
      }
      const additionsText = line.slice(0, firstTab);
      const deletionsText = line.slice(firstTab + 1, secondTab);
      const binary = additionsText === '-' || deletionsText === '-';
      if (!binary && (!/^\d+$/.test(additionsText) || !/^\d+$/.test(deletionsText))) {
        throw new Error(`Invalid git numstat counts: ${line}`);
      }
      return {
        additions: binary ? 0 : Number(additionsText),
        deletions: binary ? 0 : Number(deletionsText),
        binary,
        path: normalizePath(line.slice(secondTab + 1)),
      };
    });
}

function requireValue(value, name) {
  if (!String(value || '').trim()) throw new Error(`${name} is required`);
  return String(value).trim();
}

function classifyReviewScope({
  action,
  baseSha,
  lastReviewedSha,
  headSha,
  numstat,
  forceFullReview = false,
}) {
  const eventAction = requireValue(action, 'action');
  const prBaseSha = requireValue(baseSha, 'baseSha');
  const prHeadSha = requireValue(headSha, 'headSha');
  const successfulBaselineSha = String(lastReviewedSha || '').trim();
  const hasSuccessfulBaseline = eventAction === 'synchronize' && successfulBaselineSha.length > 0;
  const comparisonBaseSha = hasSuccessfulBaseline ? successfulBaselineSha : prBaseSha;
  const functionalFiles = parseNumstat(numstat).filter((entry) => !isDocumentationPath(entry.path));
  const functionalChange = functionalFiles.length > 0;
  const functionalLines = functionalFiles.reduce(
    (total, entry) => total + entry.additions + entry.deletions,
    0,
  );
  const hasBinaryFunctionalChange = functionalFiles.some((entry) => entry.binary);

  let mode = 'none';
  if (functionalChange) {
    mode = hasSuccessfulBaseline
      && !forceFullReview
      && !hasBinaryFunctionalChange
      && functionalLines < INCREMENTAL_LINE_LIMIT
      ? 'incremental'
      : 'full';
  }

  return {
    mode,
    baseSha: mode === 'full' ? prBaseSha : comparisonBaseSha,
    headSha: prHeadSha,
    functionalChange,
    functionalLines,
    hasBinaryFunctionalChange,
  };
}

function normalizeLabels(labels) {
  if (!Array.isArray(labels)) throw new Error('labels must be an array');
  return [...new Set(labels.map((label) => String(label || '').trim()).filter(Boolean))];
}

// The named case ids the functional registry owns. A marker may also name cases of other runners (Phase 7,
// performance) for the focused label's own flow; the intermediate tier runs no job for those.
function functionalCaseIds(caseIds) {
  if (!caseIds.length) return [];
  const titles = require('./plan-functional-suite.cjs').readRegistry().cases.map((ownedCase) => String(ownedCase.case));
  return caseIds.filter((caseId) => titles.some((title) => title === caseId || title.startsWith(`${caseId} `)));
}

function parseFocusedE2eRequest(body) {
  const matches = [...String(body || '').matchAll(FOCUSED_REQUEST_PATTERN)];
  if (!matches.length) return {
    exactCases: [], areas: [], performanceTargets: [], promotion: null,
  };
  if (matches.length !== 1) throw new Error('Focused E2E request must contain exactly one marker');
  const match = matches[0];
  if (match[1].length > 4096) throw new Error('Focused E2E request exceeds 4096 characters');
  let parsed;
  try {
    parsed = JSON.parse(match[1]);
  } catch (error) {
    throw new Error(`Focused E2E request must contain valid JSON: ${error.message}`);
  }
  const exactCases = [...new Set((Array.isArray(parsed.exactCases) ? parsed.exactCases : [])
    .map((value) => String(value || '').trim()).filter(Boolean))];
  const areas = [...new Set((Array.isArray(parsed.areas) ? parsed.areas : [])
    .map((value) => String(value || '').trim()).filter(Boolean))];
  const performanceTargets = [...new Set(
    (Array.isArray(parsed.performanceTargets) ? parsed.performanceTargets : [])
      .map((value) => String(value || '').trim()).filter(Boolean),
  )];
  const supportedAreas = areas.length ? supportedFocusedAreas() : [];
  const unsupported = areas.find((area) => !supportedAreas.includes(area));
  if (unsupported) throw new Error(`Unsupported focused E2E area: ${unsupported}. The registry's areas are: ${supportedAreas.join(', ')}`);
  const invalidCase = exactCases.find((caseId) => !/^FTC-[A-Z0-9-]+$/.test(caseId));
  if (invalidCase) throw new Error(`Focused E2E case must be an exact FTC ID: ${invalidCase}`);
  const unsupportedPerformanceTarget = performanceTargets.find(
    (target) => !SUPPORTED_PERFORMANCE_TARGETS.includes(target),
  );
  if (unsupportedPerformanceTarget) {
    throw new Error(`Unsupported focused performance target: ${unsupportedPerformanceTarget}`);
  }
  let promotion = null;
  if (parsed.promotion != null) {
    if (!parsed.promotion || typeof parsed.promotion !== 'object' || Array.isArray(parsed.promotion)) {
      throw new Error('Focused E2E promotion must be an object');
    }
    const stage = String(parsed.promotion.stage || '').trim();
    const headSha = String(parsed.promotion.headSha || '').trim().toLowerCase();
    if (!['related', 'full'].includes(stage)) {
      throw new Error('Focused E2E promotion stage must be related or full');
    }
    if (!/^[0-9a-f]{40}$/.test(headSha)) {
      throw new Error('Focused E2E promotion head must be a 40-character Git SHA');
    }
    promotion = { stage, headSha };
  }
  return { exactCases, areas, performanceTargets, promotion };
}

function classifyPipelineLabels(
  labels,
  request = {
    exactCases: [], areas: [], performanceTargets: [], promotion: null,
  },
  action = '',
  headSha = '',
) {
  const normalized = normalizeLabels(labels);
  const labelSet = new Set(normalized);
  const promotion = request.promotion || null;
  const performanceTargets = Array.isArray(request.performanceTargets)
    ? request.performanceTargets
    : [];
  const promotionMatchesHead = Boolean(
    promotion && promotion.headSha === String(headSha || '').trim().toLowerCase(),
  );
  const unreadyFullPromotion = labelSet.has(FORCE_FULL_REVIEW_LABEL)
    && promotion?.stage === 'full'
    && (!promotionMatchesHead || action !== 'synchronize');
  const focused = labelSet.has(FOCUSED_E2E_LABEL) || unreadyFullPromotion;
  const focusedStage = focused
    ? labelSet.has(FOCUSED_RELATED_LABEL)
      && promotion?.stage === 'related'
      && promotionMatchesHead
      && action === 'labeled'
      ? 'related'
      : 'exact'
    : 'full';
  const focusedFunctionalSuites = FUNCTIONAL_SUITE_LABELS.filter((suite) => labelSet.has(`ci:e2e:${suite}`));
  const focusedPhase7Targets = PHASE7_TARGETS.filter((target) => (
    labelSet.has(`ci:e2e:${target}`)
  ));
  const focusedPerformanceProfiles = PERFORMANCE_PROFILE_NAMES.filter((profile) => labelSet.has(`ci:e2e-performance:${profile}`));

  if (focused) {
    const targetPrefixes = ['ci:e2e:', 'ci:e2e-performance:'];
    const supportedTargetLabels = new Set([
      ...FUNCTIONAL_SUITE_LABELS.map((suite) => `ci:e2e:${suite}`),
      ...PHASE7_TARGETS.map((target) => `ci:e2e:${target}`),
      ...PERFORMANCE_PROFILE_NAMES.map((profile) => `ci:e2e-performance:${profile}`),
    ]);
    const unsupported = normalized.find((label) => (
      targetPrefixes.some((prefix) => label.startsWith(prefix))
      && !supportedTargetLabels.has(label)
    ));
    if (unsupported) throw new Error(`Unsupported focused E2E target label: ${unsupported}`);
    const functionalMarkerSelection = request.areas.length > 0;
    if (functionalMarkerSelection && (!request.exactCases.length || !request.areas.length)) {
      throw new Error(`${FOCUSED_E2E_LABEL} marker requires both exact cases and related areas`);
    }
    if (
      request.exactCases.length
      && !request.areas.length
      && !focusedPhase7Targets.length
    ) {
      throw new Error(
        `${FOCUSED_E2E_LABEL} exact cases require related areas or a Phase 7 target label`,
      );
    }
    if (
      focusedFunctionalSuites.length
      + focusedPhase7Targets.length
      + focusedPerformanceProfiles.length === 0
      && request.exactCases.length + request.areas.length + performanceTargets.length === 0
    ) {
      throw new Error(`${FOCUSED_E2E_LABEL} requires at least one supported target label`);
    }
  }

  return {
    pipelineMode: focused ? 'focused-e2e' : 'full',
    focusedStage,
    focusedExactCases: focused ? request.exactCases : [],
    focusedAreas: focused ? request.areas : [],
    focusedPerformanceTargets: focused ? performanceTargets : [],
    forceFullReview: !focused && labelSet.has(FORCE_FULL_REVIEW_LABEL),
    focusedFunctionalSuites: focused ? focusedFunctionalSuites : [],
    focusedPhase7Targets: focused ? focusedPhase7Targets : [],
    focusedPerformanceProfiles: focused ? focusedPerformanceProfiles : [],
  };
}

function requireSha(value, name) {
  const sha = requireValue(value, name);
  if (!/^[0-9a-f]{40}$/i.test(sha)) throw new Error(`${name} must be a 40-character Git SHA`);
  return sha;
}

function isUsableBaseline(lastReviewedSha, headSha, runGit = execFileSync) {
  try {
    runGit('git', ['cat-file', '-e', `${lastReviewedSha}^{commit}`], { stdio: 'ignore' });
    runGit('git', ['merge-base', '--is-ancestor', lastReviewedSha, headSha], { stdio: 'ignore' });
    return true;
  } catch {
    return false;
  }
}

function selectReviewDiffBase({ action, baseSha, lastReviewedSha, forceFullReview = false }) {
  if (forceFullReview) return baseSha;
  return action === 'synchronize' && lastReviewedSha ? lastReviewedSha : baseSha;
}

function applyPipelineSkips(scope, { labels = [], repository, headRepository } = {}) {
  const trusted = Boolean(repository && repository === headRepository);
  const selected = new Set(normalizeLabels(labels));
  const runReviews = trusted && selected.has('run_reviews');
  const skipReviews = trusted && !runReviews;
  const skipTests = trusted && selected.has('skip_tests');
  return { ...scope, mode: skipReviews ? 'none' : scope.mode, skipReviews, skipTests };
}

/** The checked-out repository a CI-only change is traced through. */
function readRepository() {
  const files = execFileSync('git', ['ls-files', '-z'], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 })
    .split(String.fromCharCode(0)).filter(Boolean);
  const read = (file) => {
    try { return fs.readFileSync(path.resolve(file), 'utf8'); } catch { return ''; }
  };
  return { files, read, npmScripts: JSON.parse(read('package.json') || '{}').scripts || {} };
}

function runCli(env = process.env) {
  // The merged head runs as a push to main and a merge-queue group as merge_group; everything else
  // is a pull-request event.
  const eventName = ['push', 'merge_group'].includes(env.PR_EVENT_NAME) ? env.PR_EVENT_NAME : 'pull_request';
  const action = requireValue(env.PR_EVENT_ACTION, 'PR_EVENT_ACTION');
  const baseSha = requireSha(env.PR_BASE_SHA, 'PR_BASE_SHA');
  const headSha = requireSha(env.PR_HEAD_SHA, 'PR_HEAD_SHA');
  let lastReviewedSha = String(env.PR_LAST_REVIEWED_SHA || '').trim();
  if (lastReviewedSha) {
    lastReviewedSha = requireSha(lastReviewedSha, 'PR_LAST_REVIEWED_SHA');
    if (!isUsableBaseline(lastReviewedSha, headSha)) {
      process.stderr.write('The last reviewed commit is unavailable or not an ancestor; forcing a whole-PR review.\n');
      lastReviewedSha = '';
    }
  }
  let labels;
  try {
    labels = JSON.parse(String(env.PR_LABELS_JSON || '[]'));
  } catch (error) {
    throw new Error(`PR_LABELS_JSON must be valid JSON: ${error.message}`);
  }
  const focusedRequest = parseFocusedE2eRequest(env.PR_BODY || '');
  const pipeline = classifyPipelineLabels(labels ?? [], focusedRequest, action, headSha);
  labels = normalizeLabels(labels ?? []);
  if (pipeline.pipelineMode === 'full' && selectPipelineTier({
    eventName, action, isDraft: env.PR_DRAFT === 'true', labels,
  }) === 'intermediate') {
    Object.assign(pipeline, {
      pipelineMode: 'intermediate', focusedStage: 'related', focusedAreas: focusedRequest.areas,
      focusedExactCases: functionalCaseIds(focusedRequest.exactCases),
    });
  }
  const testsRun = ['full', 'intermediate'].includes(pipeline.pipelineMode);
  const selectedBase = selectReviewDiffBase({ action, baseSha, lastReviewedSha, forceFullReview: pipeline.forceFullReview });
  // Whole-PR scope excludes commits added only to the target branch.
  const mergeBase = requireSha(execFileSync('git', ['merge-base', baseSha, headSha], { encoding: 'utf8' }).trim(), 'merge base');
  const diffBase = selectedBase === baseSha ? mergeBase : selectedBase;
  const changedNumstat = (from) => execFileSync(
    'git',
    ['diff', '--numstat', '--no-renames', from, headSha],
    { encoding: 'utf8' },
  );
  const numstat = changedNumstat(diffBase);
  const changedPaths = parseNumstat(numstat).map(({ path: changedPath }) => changedPath);
  // Job selection covers the whole pull request, so an incremental review never drops a job.
  const wholePrPaths = diffBase === mergeBase
    ? changedPaths
    : parseNumstat(changedNumstat(mergeBase)).map(({ path: changedPath }) => changedPath);
  const headWorkflow = () => execFileSync('git', ['show', `${headSha}:${PIPELINE_WORKFLOW}`], { encoding: 'utf8' });
  const workflowDiff = wholePrPaths.includes(PIPELINE_WORKFLOW)
    ? execFileSync('git', ['diff', '--unified=0', '--no-renames', mergeBase, headSha, '--', PIPELINE_WORKFLOW], { encoding: 'utf8' })
    : '';
  const runAndroid = wholePrPaths.some(isAndroidPath)
    || (Boolean(workflowDiff) && changesAndroidJobs(workflowDiff, headWorkflow()));
  const performanceChangeImpact = JSON.parse(fs.readFileSync(
    path.join(__dirname, '..', '..', 'tests', 'ci', 'performance-change-impact.json'),
    'utf8',
  ));
  Object.assign(
    pipeline,
    applyPerformanceChangeImpact(pipeline, changedPaths, performanceChangeImpact),
  );
  let changeClass = classifyChangePaths(wholePrPaths, isDocumentationPath);
  let ciJobs = [];
  if (changeClass === 'ci-only') {
    ciJobs = selectCiJobs({
      changedPaths: wholePrPaths, workflowDiff, headWorkflow: headWorkflow(), repo: readRepository(),
    });
    if (!ciJobs) changeClass = 'full';
  }
  const impactTargets = resolveRequiredPerformanceTargets(performanceChangeImpact, wholePrPaths);
  const classJobs = testsRun ? selectClassJobs({
    changeClass, runAndroid, ciJobs: ciJobs || [], impactPerformance: impactTargets.length > 0,
  }) : [];
  const selectedJobs = pipeline.pipelineMode === 'intermediate'
    ? selectIntermediateJobs(classJobs, { impactTargets, areas: pipeline.focusedAreas, cases: pipeline.focusedExactCases })
    : classJobs;
  if (pipeline.pipelineMode === 'intermediate') pipeline.focusedPerformanceTargets = impactTargets;
  const runs = (job) => selectedJobs.includes(job);
  const review = classifyReviewScope({
    action,
    baseSha,
    lastReviewedSha,
    headSha,
    numstat,
    forceFullReview: pipeline.forceFullReview,
  });
  // Hosted reviews belong to the merge candidate of a pull request.
  if (pipeline.pipelineMode !== 'full' || eventName !== 'pull_request') review.mode = 'none';
  const { functionalUnit, readRegistry } = require('./plan-functional-suite.cjs');
  const registry = readRegistry();
  let focusedSelection = { selectedCases: [] };
  if ((pipeline.pipelineMode === 'focused-e2e' || runs('e2e_functional'))
    && (pipeline.focusedAreas.length || pipeline.focusedFunctionalSuites.length || pipeline.focusedExactCases.length)) {
    const { selectFunctionalCases } = require('./validate-functional-shards.cjs');
    focusedSelection = selectFunctionalCases(registry,
      pipeline.focusedStage === 'exact'
        ? { exactCases: pipeline.focusedExactCases, suites: pipeline.focusedFunctionalSuites }
        // The intermediate tier runs the marker's cases and its areas together; a promoted "related" stage its areas.
        : { exactCases: pipeline.pipelineMode === 'intermediate' ? pipeline.focusedExactCases : [],
          areas: pipeline.focusedAreas, suites: pipeline.focusedFunctionalSuites });
  }
  // The selected registry cases, for the plan (plan-ci.cjs --functional-cases): a full run all of them, an
  // intermediate or focused run the named areas', suites' or cases'. A file, not an output: the plan step of this
  // job reads it, and the list grows with the registry.
  const functionalCases = {
    full: runs('e2e_functional') ? registry.cases : [],
    intermediate: focusedSelection.selectedCases,
    'focused-e2e': focusedSelection.selectedCases,
  }[pipeline.pipelineMode].map(functionalUnit);
  const functionalCasesFile = env.FUNCTIONAL_CASES_FILE
    || require('node:path').join(env.RUNNER_TEMP || require('node:os').tmpdir(), 'ci-plan', 'functional-cases.json');
  fs.mkdirSync(require('node:path').dirname(functionalCasesFile), { recursive: true });
  fs.writeFileSync(functionalCasesFile, `${JSON.stringify(functionalCases)}\n`, 'utf8');
  // A shared-fixture change runs every target of each profile it reaches; an intermediate run, only the impact
  // targets; a focused run, its labelled profiles whole and its named targets alone at the exact stage.
  const performance = performanceSelection({
    full: runs('e2e_performance_ci')
      ? { profiles: changeClass === 'shared-fixture' ? profilesOwning(impactTargets) : PERFORMANCE_PROFILE_NAMES } : {},
    intermediate: runs('e2e_performance_ci') ? { targets: impactTargets } : {},
    'focused-e2e': pipeline.focusedStage === 'exact'
      ? { profiles: pipeline.focusedPerformanceProfiles, targets: pipeline.focusedPerformanceTargets }
      : { profiles: [...pipeline.focusedPerformanceProfiles, ...profilesOwning(pipeline.focusedPerformanceTargets)] },
  }[pipeline.pipelineMode]);
  const runPerformance = Object.keys(performance).length > 0;
  const runPhase7Auth = runs('e2e_phase7_auth') || pipeline.focusedPhase7Targets.includes('phase7-auth');
  const runPhase7Admin = runs('e2e_phase7_admin') || pipeline.focusedPhase7Targets.includes('phase7-admin');
  const event = env.GITHUB_EVENT_PATH
    ? JSON.parse(fs.readFileSync(env.GITHUB_EVENT_PATH, 'utf8')) : {};
  const result = applyPipelineSkips({ ...review, ...pipeline }, {
    labels,
    repository: env.GITHUB_REPOSITORY,
    // A push to main and a merge-queue group are this repository's own heads.
    headRepository: eventName !== 'pull_request' ? env.GITHUB_REPOSITORY : event.pull_request?.head?.repo?.full_name,
  });
  const outputPath = requireValue(env.GITHUB_OUTPUT, 'GITHUB_OUTPUT');
  const output = [
    `mode=${result.mode}`,
    `skip_reviews=${String(result.skipReviews)}`,
    `skip_tests=${String(result.skipTests)}`,
    `base_sha=${result.baseSha}`,
    `head_sha=${result.headSha}`,
    `functional_change=${String(result.functionalChange)}`,
    `functional_lines=${result.functionalLines}`,
    `binary_functional_change=${String(result.hasBinaryFunctionalChange)}`,
    `pipeline_mode=${pipeline.pipelineMode}`,
    `focused_stage=${pipeline.focusedStage}`,
    `focused_exact_cases_json=${JSON.stringify(pipeline.focusedExactCases)}`,
    `focused_areas_json=${JSON.stringify(pipeline.focusedAreas)}`,
    `focused_suites_json=${JSON.stringify(pipeline.focusedFunctionalSuites)}`,
    `focused_performance_targets_json=${JSON.stringify(pipeline.focusedPerformanceTargets)}`,
    `focused_run_cases_json=${JSON.stringify(focusedSelection.selectedCases.map((ownedCase) => ownedCase.case))}`,
    `functional_cases_file=${functionalCasesFile}`,
    `functional_case_count=${functionalCases.length}`,
    `performance_selection_json=${JSON.stringify(performance)}`,
    `change_class=${changeClass}`,
    `selected_jobs_json=${JSON.stringify(selectedJobs)}`,
    `run_test_js=${String(runs('test_js'))}`,
    `run_components=${String(runs('test_components'))}`,
    `run_node_windows=${String(runs('test_node_windows'))}`,
    `run_python=${String(runs('test_python'))}`,
    `run_production_parity=${String(runs('e2e_production_parity'))}`,
    `run_functional=${String(functionalCases.length > 0)}`,
    `run_performance=${String(runPerformance)}`,
    `run_phase7_auth=${String(runPhase7Auth)}`,
    `run_phase7_admin=${String(runPhase7Admin)}`,
    // Owner-approved (2026-11-29): the phone suites run on every full pull-request pipeline.
    `run_mobile_e2e=${String(runs('e2e_mobile'))}`,
    `run_android=${String(runs('test_android'))}`,
    `selected_families_json=${JSON.stringify([
      ...(functionalCases.length ? ['e2e_functional'] : []),
      ...(runPhase7Auth ? ['e2e_phase7_auth'] : []),
      ...(runPhase7Admin ? ['e2e_phase7_admin'] : []),
      ...(runPerformance ? ['e2e_performance_ci'] : []),
    ])}`,
  ].join('\n');
  fs.appendFileSync(outputPath, `${output}\n`, 'utf8');
  process.stdout.write(`${JSON.stringify(result)}\n`);
  return result;
}

if (require.main === module) runCli();

module.exports = {
  FOCUSED_E2E_LABEL,
  FOCUSED_RELATED_LABEL,
  FORCE_FULL_REVIEW_LABEL,
  INCREMENTAL_LINE_LIMIT,
  PERFORMANCE_PROFILE_NAMES,
  PHASE7_TARGETS,
  classifyPipelineLabels,
  applyPipelineSkips,
  parseFocusedE2eRequest,
  changesAndroidJobs,
  isAndroidPath,
  isDocumentationPath,
  parseNumstat,
  classifyReviewScope,
  isUsableBaseline,
  selectReviewDiffBase,
  runCli,
};
