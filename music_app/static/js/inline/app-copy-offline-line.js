// The Offline line's own way back. A page the copy showed after the server gave no answer arrives
// with the line already shown (app-copy-worker.js), and app-copy.js normally takes it from there.
// That script can itself be stuck behind the stopped server, so this one is written into the page
// (index.html includes it inline) and needs no download: until app-copy.js runs, it asks the server
// every few seconds, each check given up after a few more, and takes the line away at the first
// answer.
// Jinja reads this file as a template (index.html includes it), so it never holds Jinja's
// delimiters, and its marker selector is unquoted so the page's text names the marker only once.
(function appCopyOfflineLine(root) {
  'use strict';

  const CHECK_URL = '/health';
  const RETRY_DELAY_MS = 2000;
  const CHECK_TIMEOUT_MS = 3000;

  // Any page from the copy starts read-only here, before app-copy.js, whose request can fail; only that
  // script, once the account is confirmed, ends it. In the Android app, which opens every page from the copy,
  // the refused writes stay shown. If the script has not run by DOMContentLoaded, the line shows.
  function startReadOnly({ document, navigator, capabilities, appCopy }) {
    const marker = document.querySelector('meta[name=album-haven-app-copy]');
    if (marker?.getAttribute('content') !== 'cache') return false;
    const ui = capabilities();
    ui?.setReadOnly?.(true, { shown: ui.isAndroidShell() });
    document.addEventListener('DOMContentLoaded', () => {
      if (appCopy()) return;
      ui?.setReadOnly?.(true);
      const notice = document.getElementById('app-copy-offline-notice');
      if (!notice) return;
      if (navigator.onLine === false) {
        notice.setAttribute('data-reason', 'offline');
        for (const length of ['full', 'short']) {
          const text = notice.querySelector(`.app-bar-offline__${length} .offline-notice__text`);
          if (text) text.textContent = notice.getAttribute(`data-offline-${length}`);
        }
      }
      notice.hidden = false;
    });
    return true;
  }

  // Returns whether the page is such a copy (and is being watched).
  function watchOfflineLine({ document, fetch, setTimeout, clearTimeout, appCopy }) {
    const marker = document.querySelector('meta[name=album-haven-app-copy]');
    if (marker?.getAttribute('content') !== 'cache' || marker.getAttribute('data-unanswered') !== '1') return false;

    async function check() {
      if (appCopy()) return;
      const controller = new AbortController();
      const giveUp = setTimeout(() => controller.abort(), CHECK_TIMEOUT_MS);
      let response = null;
      try {
        response = await fetch(CHECK_URL, { cache: 'no-store', signal: controller.signal });
      } catch (_error) {
        response = null;
      } finally {
        clearTimeout(giveUp);
      }
      if (appCopy()) return;
      // A gateway answering for the stopped server is still no answer.
      if (response && response.status < 500) {
        const notice = document.getElementById('app-copy-offline-notice');
        if (notice) notice.hidden = true;
        return;
      }
      setTimeout(check, RETRY_DELAY_MS);
    }

    setTimeout(check, RETRY_DELAY_MS);
    return true;
  }

  if (typeof module === 'object' && module.exports) module.exports = { startReadOnly, watchOfflineLine };
  else if (root.document) {
    const appCopy = () => root.AlbumHavenAppCopy;
    startReadOnly({
      document: root.document, navigator: root.navigator, capabilities: () => root.AlbumHavenCapabilities, appCopy,
    });
    watchOfflineLine({
      document: root.document,
      fetch: (...args) => root.fetch(...args),
      setTimeout: root.setTimeout.bind(root),
      clearTimeout: root.clearTimeout.bind(root),
      appCopy,
    });
  }
}(typeof window === 'object' ? window : globalThis));
