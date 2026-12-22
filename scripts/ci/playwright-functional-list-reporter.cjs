const path = require('node:path');
// RUNNER_EXCLUSIVE_TAG in runner-exclusive-scan.cjs; Playwright loads this reporter on its own.
const RUNNER_EXCLUSIVE_TAG = '@runner-exclusive';

class FunctionalListReporter {
  onBegin(_config, suite) {
    for (const test of suite.allTests()) {
      process.stdout.write(`ALBUM_HAVEN_FUNCTIONAL_CASE=${JSON.stringify({
        project: test.parent.project()?.name || '',
        test: path.relative(process.cwd(), test.location.file).replaceAll('\\', '/'),
        case: test.title,
        areas: test.tags
          .filter((tag) => tag.startsWith('@area:'))
          .map((tag) => tag.slice('@area:'.length)),
        runnerExclusive: test.tags.includes(RUNNER_EXCLUSIVE_TAG),
      })}\n`);
    }
    // validate-functional-shards.cjs refuses a listing without this line, or with another count: a cut-off
    // listing must fail discovery, never drop a case.
    process.stdout.write(`ALBUM_HAVEN_FUNCTIONAL_LIST_END=${JSON.stringify({ count: suite.allTests().length })}\n`);
  }

  // A test file that fails to load reaches only the reporter: without this, discovery saw no cases and no reason.
  onError(error) {
    process.stderr.write(`Playwright listing error: ${error.stack || error.message || String(error)}\n`);
  }
}

module.exports = FunctionalListReporter;
