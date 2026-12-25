'use strict';
// When the cover-lookup actions read the bytes of the pictures a page was served.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', '..', file), 'utf8').replace(/\r\n/gu, '\n');

// The cover-lookup actions keep evidence of which image bytes the page was served. Read for every response, that is
// one protocol call a cover inside whatever the test is timing; a performance case reads a body only when asked.
const imageResponse = (url, body, reads, { resourceType = 'image', fail = null } = {}) => ({
  request: () => ({ resourceType: () => resourceType }),
  url: () => url,
  finished: async () => null,
  ok: () => true,
  status: () => 200,
  body: async () => { reads.push(url); if (fail) throw new Error(fail); return body; },
});

test('a performance case reads a cover body only when its evidence is asked for', async () => {
  const { createHash } = require('node:crypto');
  const { EventEmitter } = require('node:events');
  const { CoverLookupActions } = await import('../e2e/actions/coverLookupActions.js');
  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const actions = new CoverLookupActions({ page }, { imageEvidence: 'on-demand' });
  const reads = [];
  const first = 'http://127.0.0.1:4173/cover/fixtureCoverReference0?size=480';
  const second = 'http://127.0.0.1:4173/cover/fixtureCoverReference1?size=480';
  page.emit('response', imageResponse(first, Buffer.from('first bytes'), reads));
  page.emit('response', imageResponse(second, Buffer.from('second bytes'), reads, { resourceType: 'fetch' }));
  page.emit('response', imageResponse('http://127.0.0.1:4173/api/view', Buffer.from('{}'), reads, { resourceType: 'fetch' }));
  await new Promise((resolve) => { setImmediate(resolve); });
  assert.deepEqual(reads, [], 'no body is read as responses arrive');
  assert.equal(actions.imageEvidenceFor('http://127.0.0.1:4173/cover/never-served'), null);
  const sha = (text) => createHash('sha256').update(Buffer.from(text)).digest('hex').toUpperCase();
  assert.deepEqual(await actions.imageEvidenceFor(first), { value: { src: first, sha256: sha('first bytes') }, error: null });
  await actions.imageEvidenceFor(first);
  assert.deepEqual(reads, [first], 'asked twice, read once');
  // A newer response for the same address is the one a later question reads.
  page.emit('response', imageResponse(first, Buffer.from('newer bytes'), reads));
  assert.equal((await actions.imageEvidenceFor(first)).value.sha256, sha('newer bytes'));
  // A body the browser no longer holds is an error the asking assertion throws, as a failed read always was.
  page.emit('response', imageResponse(second, null, reads, { fail: 'No resource with given identifier found' }));
  const gone = await actions.imageEvidenceFor(second);
  assert.equal(gone.value, null);
  assert.match(gone.error.message, /No resource with given identifier found/u);
});

test('every other case reads each cover body as it arrives, as before; only the performance fixtures ask for on-demand', async () => {
  const { EventEmitter } = require('node:events');
  const { CoverLookupActions } = await import('../e2e/actions/coverLookupActions.js');
  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const actions = new CoverLookupActions({ page });
  const reads = [];
  const url = 'http://127.0.0.1:4173/cover/fixtureCoverReference0?size=480';
  page.emit('response', imageResponse(url, Buffer.from('bytes'), reads));
  await actions.imageResponseEvidence.get(url);
  assert.deepEqual(reads, [url]);
  assert.equal((await actions.imageEvidenceFor(url)).error, null);
  assert.deepEqual(reads, [url]);
  assert.throws(() => new CoverLookupActions({ page }, { imageEvidence: 'lazy' }), /imageEvidence must be "eager" or "on-demand"/u);
  const actionsSource = read('tests/e2e/actions/coverLookupActions.js');
  assert.match(actionsSource, /const pendingEvidence = this\.imageEvidenceFor\(src\);\n\s+if \(!pendingEvidence\) return false;/u);
  const base = read('tests/e2e/support/baseFixtures.js');
  assert.match(base, /coverImageEvidence: \['eager', \{ option: true \}\],/u);
  assert.match(base, /coverLookupActions: async \(\{ page, coverImageEvidence \}, use, testInfo\) => \{\n\s+const actions = new CoverLookupActions\(new CoverLookup\(page, testInfo\), \{ imageEvidence: coverImageEvidence \}\);/u);
  // The session's own browser reads covers the same way: a performance case's extra tab read every body.
  assert.match(base, /freshBrowserSession: async \(\{[^}]*\bcoverImageEvidence,[^}]*\}, use, testInfo\)/u);
  assert.match(base, /coverLookupActions: new CoverLookupActions\(new CoverLookup\(page, testInfo\), \{ imageEvidence: coverImageEvidence \}\),/u);
  assert.match(read('tests/e2e/support/performanceFixtures.js'), /coverImageEvidence: \['on-demand', \{ option: true \}\],/u);
});
