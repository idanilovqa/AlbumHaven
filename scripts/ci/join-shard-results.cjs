#!/usr/bin/env node
'use strict';

// One suite's gate result from the results of the jobs that each ran a shard of it (question 41):
// any failure fails it, then any cancellation; it succeeds only when every shard succeeded and is
// skipped only when every shard was skipped. A mix of success and skipped means a shard that should
// have run did not, so it fails.
//
//   node scripts/ci/join-shard-results.cjs <result> <result> ...

function joinShardResults(results) {
  const values = results.map((result) => String(result || 'skipped').trim() || 'skipped');
  if (values.includes('failure')) return 'failure';
  if (values.includes('cancelled')) return 'cancelled';
  if (values.every((value) => value === 'success')) return 'success';
  if (values.every((value) => value === 'skipped')) return 'skipped';
  return 'failure';
}

module.exports = { joinShardResults };

if (require.main === module) {
  process.stdout.write(`${joinShardResults(process.argv.slice(2))}\n`);
}
