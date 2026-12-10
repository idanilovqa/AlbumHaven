// PR Gates runs the ci timing contract on pull requests (forks are gated off by the workflow), on
// main's merge-queue groups and on the merged head pushed to main. Every other event or ref is
// untrusted. The performance job runs this file straight after checkout, so an untrusted run stops
// before any fixture is fetched or prepared; run-performance-playwright.cjs checks it again before
// measuring.
const UNTRUSTED_CI_RUN = 'The CI performance contract requires a trusted GitHub Actions run: a pull_request, a merge_group for main, or a push to main.';

function isTrustedCiRun(env) {
  if (env.GITHUB_ACTIONS !== 'true') return false;
  if (env.GITHUB_EVENT_NAME === 'pull_request') return true;
  if (env.GITHUB_EVENT_NAME === 'merge_group') return String(env.GITHUB_REF || '').startsWith('refs/heads/gh-readonly-queue/main/');
  return env.GITHUB_EVENT_NAME === 'push' && env.GITHUB_REF === 'refs/heads/main';
}

module.exports = { UNTRUSTED_CI_RUN, isTrustedCiRun };

if (require.main === module && !isTrustedCiRun(process.env)) {
  process.stderr.write(`::error::${UNTRUSTED_CI_RUN}\n`);
  process.exitCode = 1;
}
