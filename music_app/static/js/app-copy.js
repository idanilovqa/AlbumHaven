// The page side of the copy kept on the device (instant return; the worker is app-copy-worker.js).
// Deferred on the app page, so it runs after the document and capability-ui.js, before app.js.
// Inside the Android app it registers the worker only when the shell offers `app.copy.v1` (the
// runtime's bridge client calls adoptShell after its handshake), and saves the view whenever the app
// leaves the screen. In a browser over HTTPS or localhost it registers the server-first worker as soon
// as the page runs, saves a page it did not load once the worker runs, and saves the view when a
// tab is hidden only if it changed or ten minutes passed, since every save makes the server render
// the page.
//
// A page the worker answered from its copy is marked `content="cache"`. It asks the server which
// account is signed in: another account, or none, deletes the copy and loads the page again; no
// answer makes the copy read-only, with every write hidden, until one comes. Its notice shows only
// when the server cannot be reached: the device offline ("Offline"), or, online, a check that fails
// to connect, a gateway failure, or no answer for NO_ANSWER_MS twice in a row, while /health gets no
// answer either ("Server unavailable"; owner, 2026-12-06). Never while the server answers anything,
// its own 5xx included. Each answer lets the runtime
// bring the view up to date in place (onServerAnswer). In every tab, however it started, the notice
// also follows the runtime's reachability (setServerUnreachable).
(function appCopy(root) {
  'use strict';

  const WORKER_URL = '/app-copy-worker.js';
  const ACCOUNT_URL = '/app-copy/account';
  const HEALTH_URL = '/health';
  const WEB_WORKER_URL = `${WORKER_URL}?mode=web`;
  // While the server cannot be reached, it is asked again every few seconds, each check given up
  // after NO_ANSWER_MS, the runtime's one threshold for no answer (pending-projection-fetch.js), so a
  // tunnel holding the request never stalls the return.
  const RETRY_DELAY_MS = 2500;
  const NO_ANSWER_MS = 10000;
  // How long /health has when it is asked only after the account check failed, as the runtime's
  // confirming check (CONFIRM_CHECK_MS).
  const CONFIRM_CHECK_MS = 2000;
  const WEB_SAVE_INTERVAL_MS = 10 * 60 * 1000;
  // How long the server must stay unreachable before the line shows: a brief network drop, which
  // playback and loading ride out, never flashes it.
  const OFFLINE_NOTICE_GRACE_MS = 10000;
  // A gateway answering for a server it got no answer from (502, its own 503 page, 504, 520-530);
  // the app's own 503 is JSON. As isGatewayFailure in pending-projection-fetch.js.
  const isGatewayFailure = (response) => {
    if (response.status === 503) return /^text\//i.test(response.headers?.get?.('Content-Type') || '');
    return response.status === 502 || response.status === 504 || (response.status >= 520 && response.status <= 530);
  };

  function createAppCopyClient({
    document, window, navigator, location, fetch, setTimeout, clearTimeout, capabilities, MessageChannel,
    now = Date.now,
  }) {
    const marker = document.querySelector('meta[name="album-haven-app-copy"]');
    const startedFromCopy = marker?.getAttribute('content') === 'cache';
    const copyAccount = marker?.getAttribute('data-account') || '';
    // The copy of another address stands in for this one, which was never kept (app-copy-worker.js).
    const viewMissing = startedFromCopy && marker.getAttribute('data-view-missing') === '1';
    // The server gave no answer at all within the worker's wait, so it is unreachable already.
    const unanswered = startedFromCopy && marker.getAttribute('data-unanswered') === '1';
    const answerListeners = [];
    let tellRuntime = null;
    let shell = null;
    let readOnly = false;
    // The runtime's one reachability state: a failed request or probe, a silent playback socket, or
    // the device going offline.
    let serverUnreachable = false;
    let noticeTimer = 0;
    // The last account check got no answer at all within NO_ANSWER_MS: one more confirms it.
    let lastCheckSilent = false;
    let answered = false;
    let retryTimer = 0;
    // The account check on its way; a newer one takes its place.
    let accountCheck = null;
    // The device came back online while the line showed. Until a check made since then gets through
    // or fails, the line keeps its words: coming online says nothing about the server (run
    // 51309807004: the line said "Can't reach the server" for a moment while the server answered).
    let reconnecting = false;
    let onlineCount = 0;
    let silentSinceOnline = 0;
    // A browser's last save; a page the worker loaded from the server is already kept.
    let lastSave = marker?.getAttribute('content') === 'network' && navigator.serviceWorker?.controller
      ? { url: location.href, at: now() } : null;

    // The worker's answer to [message], or no copy when no worker runs.
    async function ask(message) {
      const worker = (await navigator.serviceWorker?.getRegistration('/'))?.active;
      if (!worker) return { stored: false };
      const channel = new MessageChannel();
      const reply = new Promise((resolve) => {
        channel.port1.onmessage = (event) => {
          channel.port1.close();
          resolve(event.data);
        };
      });
      worker.postMessage(message, [channel.port2]);
      return reply;
    }

    // The shell skips its Connecting screen only while a copy exists for this origin.
    async function tell(message) {
      const reply = await ask(message);
      try {
        await shell?.report(Boolean(reply?.stored));
      } catch (_error) {
        // The shell keeps its last answer; the next one corrects it.
      }
      return reply;
    }

    async function forget() {
      await tell({ type: 'forget' });
      return {};
    }

    // Signed out, another account, or a sandbox switch: this copy must not stay on screen, and the
    // network page (or the sign-in page) replaces it.
    async function leaveCopy() {
      await forget();
      location.reload();
    }

    // The notice, shown only while the server cannot be reached, never for a slow answer, and worded
    // for why: the device offline, or the server unavailable to a device that is online (the template
    // gives both wordings as data-offline-* and data-server-*).
    function showNotice(on) {
      const notice = document.getElementById('app-copy-offline-notice');
      if (!notice) return;
      if (on) wordNotice(notice);
      else reconnecting = false;
      notice.hidden = !on;
    }

    function isNoticeShown() {
      const notice = document.getElementById('app-copy-offline-notice');
      return Boolean(notice) && !notice.hidden;
    }

    function wordNotice(notice = document.getElementById('app-copy-offline-notice')) {
      if (!notice?.setAttribute) return;
      if (reconnecting && navigator.onLine !== false) return;
      const reason = navigator.onLine === false ? 'offline' : 'server';
      notice.setAttribute('data-reason', reason);
      for (const length of ['full', 'short']) {
        const text = notice.querySelector(`.app-bar-offline__${length} .offline-notice__text`);
        const words = notice.getAttribute(`data-${reason}-${length}`);
        if (text && words) text.textContent = words;
      }
    }

    // The server is unreachable or answers again, in any tab: the line follows. A short drop never
    // shows it: only a server still unreachable after OFFLINE_NOTICE_GRACE_MS does, and an answer
    // takes it away at once. A page started from the copy stays read-only until its own account
    // check is answered, so it asks again at once: the check from before the answer can hang on, and
    // the next would come only after it and RETRY_DELAY_MS.
    function setServerUnreachable(on) {
      if (serverUnreachable === on) return;
      serverUnreachable = on;
      clearTimeout(noticeTimer);
      noticeTimer = 0;
      if (on) {
        noticeTimer = setTimeout(() => {
          noticeTimer = 0;
          if (serverUnreachable) showNotice(true);
        }, OFFLINE_NOTICE_GRACE_MS);
      } else endNotice();
    }

    function endNotice() {
      showNotice(false);
      if (startedFromCopy && !answered) void confirmAccount();
    }

    // Any answer the runtime got from the server ends a line it did not ask for itself: the one a copy
    // starts with, or an account check's.
    function serverAnswered() {
      if (navigator.onLine !== false && isNoticeShown()) endNotice();
    }

    // An answer to this script's own checks: the line goes, one still to come is called off, and the
    // runtime learns it too, whose own check can still hang from before.
    function ownCheckAnswered() {
      clearTimeout(noticeTimer);
      noticeTimer = 0;
      serverUnreachable = false;
      showNotice(false);
      tellRuntime?.();
    }

    // What a check found that went out at reconnect number [sentAt] (reconnects() when it was sent):
    // since the device last came back online, no answer at all twice in a row, or a failure to
    // connect, is the server unavailable. A check from before then says nothing. An answer takes the
    // line away where it comes.
    function serverCheckSinceOnline(outcome, sentAt) {
      if (!reconnecting || sentAt !== onlineCount) return;
      silentSinceOnline = outcome === 'silent' ? silentSinceOnline + 1 : 0;
      if (outcome === 'down' || silentSinceOnline >= 2) {
        reconnecting = false;
        wordNotice();
      }
    }

    function setReadOnly(on) {
      if (!on) showNotice(false);
      if (readOnly === on) return;
      readOnly = on;
      capabilities()?.setReadOnly?.(on);
    }

    // Whether the server answers at all, however the account check beside this fares.
    async function serverAnswers(signal) {
      try {
        return !isGatewayFailure(await fetch(HEALTH_URL, { cache: 'no-store', headers: { Accept: 'application/json' }, signal }));
      } catch (_error) {
        return false;
      }
    }

    async function confirmAccount(isRetry = false) {
      clearTimeout(retryTimer);
      accountCheck?.abort();
      const sentAt = navigator.onLine !== false ? onlineCount : -1;
      const controller = new AbortController();
      accountCheck = controller;
      let timedOut = false;
      let giveUp = setTimeout(() => { timedOut = true; controller.abort(); }, NO_ANSWER_MS);
      // While the line shows, asking again is one request: whether the server answers at all. Its answer
      // ends the line without waiting for the account, which is asked for then.
      if (isRetry && isNoticeShown()) {
        const answers = await serverAnswers(controller.signal);
        clearTimeout(giveUp);
        if (accountCheck !== controller) return;
        lastCheckSilent = !answers && timedOut;
        if (answers) {
          ownCheckAnswered();
          await confirmAccount();
          return;
        }
        serverCheckSinceOnline(timedOut ? 'silent' : 'down', sentAt);
        retryTimer = setTimeout(() => confirmAccount(true), RETRY_DELAY_MS);
        return;
      }
      // The page starts with the line, or this check would show it after a silent one: /health is asked too.
      const health = lastCheckSilent || isNoticeShown() ? serverAnswers(controller.signal) : null;
      void health?.then((answers) => { if (answers && accountCheck === controller) ownCheckAnswered(); });
      let response = null;
      try {
        response = await fetch(ACCOUNT_URL, {
          credentials: 'same-origin', cache: 'no-store', redirect: 'manual', headers: { Accept: 'application/json' },
          signal: controller.signal,
        });
      } catch (_error) {
        // No answer: told apart below.
      }
      const silent = !response && timedOut;
      const failed = !response || isGatewayFailure(response);
      // No answer for NO_ANSWER_MS counts once the next check gets none either; any failure only when
      // /health fails too.
      const counts = failed && (!silent || lastCheckSilent);
      if (!health) {
        clearTimeout(giveUp);
        if (counts) giveUp = setTimeout(() => controller.abort(), CONFIRM_CHECK_MS);
      }
      const unreachable = counts && !await (health ?? serverAnswers(controller.signal));
      clearTimeout(giveUp);
      if (accountCheck !== controller) return;
      lastCheckSilent = silent;
      if (!failed || (counts && !unreachable)) ownCheckAnswered();
      else serverCheckSinceOnline(silent ? 'silent' : 'down', sentAt);
      if (!response || response.status >= 500) {
        // Unconfirmed, the copy stays read-only and asks again; only an unreachable server shows the line.
        setReadOnly(true);
        if (unreachable || navigator.onLine === false) showNotice(true);
        retryTimer = setTimeout(() => confirmAccount(true), RETRY_DELAY_MS);
        return;
      }
      const account = response.ok ? (await response.json().catch(() => null))?.account : null;
      if (accountCheck !== controller) return;
      if (account !== copyAccount) {
        await leaveCopy();
        return;
      }
      answered = true;
      setReadOnly(false);
      answerListeners.forEach(listener => listener());
    }

    function adoptShell(info, port) {
      const workers = navigator.serviceWorker;
      if (!workers) return;
      if (!info) {
        shell = null;
        void workers.getRegistration('/').then(async (registration) => {
          if (!registration?.active?.scriptURL?.endsWith(WORKER_URL)) return;
          await forget();
          await registration.unregister();
        });
        return;
      }
      shell = port;
      void workers.register(WORKER_URL, { scope: '/', updateViaCache: 'none' }).then(() => {
        if (!info.forget) return tell({ type: 'status' });
        // The shell switched sandbox while this origin's page was gone.
        return startedFromCopy ? leaveCopy() : forget();
      }, () => {});
    }

    // The runtime's reconciliation, run after each server answer to a copy.
    function onServerAnswer(listener) {
      answerListeners.push(listener);
      if (startedFromCopy && answered) listener();
    }

    function startInBrowser() {
      if (capabilities()?.isAndroidShell?.() || !window.isSecureContext || !navigator.serviceWorker) return false;
      // Registered at once, not on `load`: a busy device fires `load` only after every image, and a
      // connection lost before then left nothing kept. A page the worker did not load (the first
      // visit) is saved as soon as the worker runs, also before the tab is ever hidden.
      void navigator.serviceWorker.register(WEB_WORKER_URL, { scope: '/', updateViaCache: 'none' })
        .then(() => navigator.serviceWorker.ready)
        .then(saveInBrowser)
        .catch(() => {});
      return true;
    }
    const inBrowser = startInBrowser();

    function saveInBrowser() {
      if (readOnly || (lastSave?.url === location.href && now() - lastSave.at < WEB_SAVE_INTERVAL_MS)) return;
      lastSave = { url: location.href, at: now() };
      void ask({ type: 'save', url: location.href });
    }

    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState !== 'hidden') return;
      if (inBrowser) saveInBrowser();
      else if (shell && !readOnly) void tell({ type: 'save', url: location.href });
    });
    if (inBrowser) window.addEventListener('pagehide', saveInBrowser);
    window.addEventListener('online', () => {
      onlineCount += 1;
      silentSinceOnline = 0;
      reconnecting = document.getElementById('app-copy-offline-notice')?.hidden === false;
      if (readOnly) void confirmAccount();
    });
    window.addEventListener('offline', () => {
      reconnecting = false;
      wordNotice();
    });
    // A browser shows its copy only when the server could not answer, so the copy starts read-only.
    // The notice waits for the account check unless the device itself is offline or the server
    // already gave no answer for the worker's whole wait.
    if (startedFromCopy && inBrowser) {
      setReadOnly(true);
      if (navigator.onLine === false || unanswered) showNotice(true);
    // The Android app opens every page from its copy, so writes work from here, before the account answers.
    // Until now the page itself refused them (inline/app-copy-offline-line.js).
    } else if (startedFromCopy) capabilities()?.setReadOnly?.(false);
    if (startedFromCopy) void confirmAccount();

    // The covers under [references] were saved anew: the pictures kept of them are the old ones.
    function forgetCovers(references) {
      const saved = references.filter(Boolean);
      if (saved.length) void ask({ type: 'covers-saved', references: saved }).catch(() => {});
    }

    return { startedFromCopy, viewMissing, isReadOnly: () => readOnly, adoptShell, forget, forgetCovers, onServerAnswer,
      onOwnCheckAnswered: (listener) => { tellRuntime = listener; },
      setServerUnreachable, serverAnswered, serverCheckSinceOnline, reconnects: () => onlineCount };
  }

  if (typeof module === 'object' && module.exports) module.exports = { createAppCopyClient };
  if (root.document && root.navigator) {
    root.AlbumHavenAppCopy = createAppCopyClient({
      document: root.document,
      window: root,
      navigator: root.navigator,
      location: root.location,
      fetch: (...args) => root.fetch(...args),
      setTimeout: root.setTimeout.bind(root),
      clearTimeout: root.clearTimeout.bind(root),
      capabilities: () => root.AlbumHavenCapabilities,
      MessageChannel: root.MessageChannel,
    });
  }
}(typeof window === 'object' ? window : globalThis));
