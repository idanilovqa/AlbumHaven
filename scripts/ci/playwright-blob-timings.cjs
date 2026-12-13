// Reads per-test and per-invocation timings from Playwright blob reports (one zip per
// functional invocation, as `validate-functional-shards.cjs --run-shard` writes them).
// Dependency-free: a blob is a plain zip holding report.jsonl, read with zlib.
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');

function zipEntries(buffer) {
  const endSignature = 0x06054b50;
  let end = buffer.length - 22;
  while (end >= 0 && buffer.readUInt32LE(end) !== endSignature) end -= 1;
  if (end < 0) throw new Error('not a zip archive');
  const count = buffer.readUInt16LE(end + 10);
  let offset = buffer.readUInt32LE(end + 16);
  const entries = new Map();
  for (let index = 0; index < count; index += 1) {
    const method = buffer.readUInt16LE(offset + 10);
    const compressedSize = buffer.readUInt32LE(offset + 20);
    const nameLength = buffer.readUInt16LE(offset + 28);
    const extraLength = buffer.readUInt16LE(offset + 30);
    const commentLength = buffer.readUInt16LE(offset + 32);
    const localOffset = buffer.readUInt32LE(offset + 42);
    const name = buffer.toString('utf8', offset + 46, offset + 46 + nameLength);
    const dataStart = localOffset + 30
      + buffer.readUInt16LE(localOffset + 26) + buffer.readUInt16LE(localOffset + 28);
    const data = buffer.subarray(dataStart, dataStart + compressedSize);
    if (method !== 0 && method !== 8) throw new Error(`unsupported zip method ${method} for ${name}`);
    entries.set(name, method === 8 ? zlib.inflateRawSync(data) : data);
    offset += 46 + nameLength + extraLength + commentLength;
  }
  return entries;
}

function collectTests(entries, file, into) {
  for (const entry of entries || []) {
    if (entry.testId) into.set(entry.testId, { file, title: entry.title });
    else collectTests(entry.entries, file, into);
  }
}

// One blob report: the Playwright run's own span and every test result in it.
function readBlobReport(zipPath) {
  const entries = zipEntries(fs.readFileSync(zipPath));
  const jsonl = [...entries].find(([name]) => name.endsWith('.jsonl'));
  if (!jsonl) throw new Error(`blob report without report.jsonl: ${zipPath}`);
  const tests = new Map();
  const results = new Map();
  let run = null;
  let project = '';
  let config = '';
  for (const line of jsonl[1].toString('utf8').split('\n')) {
    if (!line.trim()) continue;
    const event = JSON.parse(line);
    if (event.method === 'onConfigure') {
      config = path.basename(String(event.params.config.configFile || '').replaceAll('\\', '/'));
    } else if (event.method === 'onProject') {
      project = event.params.project.name;
      for (const suite of event.params.project.suites || []) {
        collectTests(suite.entries, suite.title, tests);
      }
    } else if (event.method === 'onTestEnd') {
      const testId = event.params.test.testId;
      const previous = results.get(testId) || { seconds: 0, status: null };
      results.set(testId, {
        seconds: previous.seconds + event.params.result.duration / 1000,
        status: event.params.result.status,
      });
    } else if (event.method === 'onEnd') {
      run = event.params.result;
    }
  }
  if (!run) throw new Error(`blob report did not finish: ${zipPath}`);
  return {
    name: path.basename(zipPath, '.zip'),
    config,
    project,
    startMs: run.startTime,
    endMs: run.startTime + run.duration,
    tests: [...results].map(([testId, result]) => ({
      file: tests.get(testId)?.file || '',
      title: tests.get(testId)?.title || '',
      ...result,
    })),
  };
}

// Every invocation of one job, in run order. Each invocation's wall time runs from the
// previous invocation's end (or its own start, for the first) to its own end, so it
// includes the harness work between runs: restores, fixture loads and app startup.
function readShardBlobs(directory) {
  const reports = fs.readdirSync(directory)
    .filter((name) => name.endsWith('.zip'))
    .map((name) => readBlobReport(path.join(directory, name)))
    .sort((left, right) => left.startMs - right.startMs);
  let previousEnd = null;
  return reports.map((report) => {
    const wallSeconds = (report.endMs - (previousEnd ?? report.startMs)) / 1000;
    previousEnd = report.endMs;
    return { ...report, wallSeconds };
  });
}

module.exports = { readBlobReport, readShardBlobs, zipEntries };
