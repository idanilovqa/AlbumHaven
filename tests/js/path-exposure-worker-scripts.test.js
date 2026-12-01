import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';

import { observeWorkerBlobScripts } from '../e2e/helpers/pathExposureEvidence.js';

const RELAY = 'blob:http://127.0.0.1:1/relay';

/** A DevTools session with one worker that parsed `scripts` ({ url: source }); `failEnable` refuses its debugger. */
function fakeSession(scripts, { failEnable = false } = {}) {
  const session = new EventEmitter();
  session.sent = [];
  const reply = (sessionId, message) => setImmediate(() => session.emit('Target.receivedMessageFromTarget', {
    sessionId, message: JSON.stringify(message),
  }));
  session.send = async (method, params) => {
    session.sent.push(method === 'Target.sendMessageToTarget' ? JSON.parse(params.message).method : method);
    if (method === 'Target.setAutoAttach') {
      setImmediate(() => session.emit('Target.attachedToTarget', {
        sessionId: 'w1', targetInfo: { type: 'worker', url: RELAY },
      }));
      return {};
    }
    const { id, method: inner, params: innerParams } = JSON.parse(params.message);
    if (inner === 'Debugger.enable') {
      if (failEnable) return reply('w1', { id, error: { message: 'refused' } });
      reply('w1', { id, result: {} });
      Object.keys(scripts).forEach((url, index) => reply('w1', {
        method: 'Debugger.scriptParsed', params: { url, scriptId: String(index) },
      }));
      return {};
    }
    if (inner === 'Debugger.getScriptSource') {
      return reply('w1', { id, result: { scriptSource: Object.values(scripts)[Number(innerParams.scriptId)] } });
    }
    throw new Error(`unexpected ${inner}`);
  };
  return session;
}

test("a worker's revoked blob: script is read from the source its debugger parsed", async () => {
  const session = fakeSession({ [RELAY]: 'self.onmessage = () => {};', 'http://127.0.0.1:1/static/x.js': 'x' });
  const scripts = await observeWorkerBlobScripts(session, { waitMs: 1000 });

  assert.equal(await scripts.read(RELAY), 'self.onmessage = () => {};');
  assert.deepEqual(session.sent, ['Target.setAutoAttach', 'Debugger.enable', 'Debugger.getScriptSource'],
    'the worker is never paused or changed: it is only asked for what it parsed');
  scripts.stop();
});

test('a blob: script no worker parsed, or a worker whose debugger refused, stays unread with the reason', async () => {
  const unparsed = await observeWorkerBlobScripts(fakeSession({}), { waitMs: 50 });
  await assert.rejects(unparsed.read(RELAY), /no worker parsed this blob: script/);

  const refused = await observeWorkerBlobScripts(fakeSession({ [RELAY]: 'x' }, { failEnable: true }), { waitMs: 50 });
  await assert.rejects(refused.read(RELAY), /Debugger\.enable failed: refused/);
});
