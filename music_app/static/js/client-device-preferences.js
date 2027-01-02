/* Account + client-category presentation state. Never a capability source. */
(function initDevicePreferences(globalObject) {
  'use strict';
  const STORAGE_KEYS = Object.freeze({
    'albumhaven.galleryDisplayPreferences.v1': 'galleryDisplayPreferences',
    'albumhaven.galleryPlaybackPreferences.v1': 'galleryPlaybackPreferences',
    'albumhaven.shellLayoutPreferences.v1': 'shellLayoutPreferences',
    'albumhaven.combineSimilarArtists.v1': 'combineSimilarArtists',
    'albumhaven.albumOpenMode.v1': 'albumOpenMode',
    'albumhaven.compactPlayer.mode.v1': 'compactPlayerMode',
    'albumhaven.trackTableField.v1': 'trackTableField',
    'albumhaven.playerAppearance.v1': 'playerAppearance',
    'albumhaven.mobileGridColumns.v1': 'mobileGridColumns',
    'albumhaven.gallerySources.v1': 'gallerySources',
    'albumhaven.familyAllAlbums.v1': 'familyAllAlbums',
    'albumhaven.trackTableScalePercent.v1': 'trackTableScalePercent',
    'albumhaven.seriesTreeCollapsedGroups.v1': 'seriesTreeCollapsedGroups',
  });
  const STRING_FIELDS = new Set(['albumOpenMode', 'compactPlayerMode', 'trackTableField']);
  const clone = (value) => JSON.parse(JSON.stringify(value));

  function classifyProfile(options = {}) {
    if (options.clientSurfaceClass === 'tv') return 'tv';
    // A browser with no touch input is never a phone or tablet, whatever its user agent claims: Chrome's
    // device toolbar keeps reporting the phone user agent after switching back to the web layout.
    const touchless = options.maxTouchPoints !== undefined && options.maxTouchPoints !== null
      && Number(options.maxTouchPoints) === 0;
    const nativeMobile = !touchless && (options.clientSurfaceClass === 'mobile'
      || /Android|iPhone|iPad|iPod/i.test(String(options.userAgent || ''))
      || (options.platform === 'MacIntel' && Number(options.maxTouchPoints) > 1));
    return nativeMobile || Number(options.viewportWidth) <= 900 ? 'mobile' : 'web_desktop';
  }

  function resolveGalleryViewForWidth(value, viewportWidth) {
    const mode = value === 'list' || value === 'rows' ? 'list' : value === 'covers' ? 'covers' : 'cards';
    return mode === 'list' && Number(viewportWidth) > 900 ? 'cards' : mode;
  }

  function resolveMobileGalleryGeometry(options = {}) {
    if (Number(options.viewportWidth) > 900) return null;
    const width = Math.max(1, Number(options.availableWidth) || 1);
    const requestedColumns = Number(options.columns);
    const columns = options.mode === 'list' ? 1 : [1, 2, 3].includes(requestedColumns) ? requestedColumns : 3;
    const gap = Math.max(0, Number(options.gap) || 0);
    const cardTrackWidth = Math.max(1, Math.floor((width - (columns - 1) * gap) / columns));
    return {
      columns,
      cardTrackWidth,
      estimatedRowHeight: options.mode === 'list' ? 104 : options.mode === 'covers' ? cardTrackWidth : cardTrackWidth + 108,
    };
  }

  function createStore(options = {}) {
    const env = options.window || globalObject;
    const bootstrap = options.bootstrap || {};
    const accountId = Number(bootstrap.account_id);
    const enabled = Number.isSafeInteger(accountId) && accountId > 0;
    const profiles = clone(bootstrap.profiles || {});
    const pending = new Map();
    const revisions = new Map(), savedRevisions = new Map();
    let timer = null;
    let inFlight = null;
    let syncState = bootstrap.load_failed ? 'unavailable' : 'saved';
    // Why the last save failed, when the server was never reached (owner, 2026-12-06: offline and
    // server unavailable are told apart): `offline` for the device without a network, which waits for
    // it to return; `serverUnavailable` for a network error while the device is online, which retries
    // by itself like a slow or failed answer from the server, after a wait that grows to a minute
    // (owner, 2026-12-05: a slow server is not offline).
    let offline = false;
    let serverUnavailable = false;
    let retryTimer = null;
    let retryDelayMs = 0;
    const profile = () => classifyProfile({
      viewportWidth: env.innerWidth,
      userAgent: env.navigator?.userAgent,
      platform: env.navigator?.platform,
      maxTouchPoints: env.navigator?.maxTouchPoints,
      clientSurfaceClass: bootstrap.client_surface_class,
    });
    const notify = (value, failure = null) => {
      syncState = value;
      offline = Boolean(failure?.offline);
      serverUnavailable = Boolean(failure?.serverUnavailable);
      env.document?.documentElement?.setAttribute?.('data-preferences-sync', value);
      if (typeof env.CustomEvent === 'function') {
        env.document?.dispatchEvent?.(new env.CustomEvent('album-haven:preferences-sync', { detail: { state: value, offline, serverUnavailable } }));
      }
    };
    const read = (field, fallback, selected = profile()) => {
      const value = profiles[selected]?.[field];
      if (value === undefined) return fallback;
      const result = clone(value);
      if (field === 'galleryDisplayPreferences') {
        result.defaultGalleryDisplayMode = resolveGalleryViewForWidth(result.defaultGalleryDisplayMode, env.innerWidth);
      }
      return result;
    };
    const schedule = () => {
      if (timer !== null) env.clearTimeout(timer);
      timer = env.setTimeout(() => { timer = null; void flush(); }, 180);
    };
    const write = (field, value, selected = profile()) => {
      if (!enabled || !['web_desktop', 'mobile', 'tv'].includes(selected) || !Object.values(STORAGE_KEYS).includes(field)) return false;
      const current = profiles[selected] || (profiles[selected] = {});
      if (JSON.stringify(current[field]) === JSON.stringify(value)) return true;
      current[field] = clone(value);
      pending.set(selected, { ...(pending.get(selected) || {}), [field]: clone(value) });
      revisions.set(selected, (revisions.get(selected) || 0) + 1);
      notify('pending');
      schedule();
      return true;
    };
    async function flush() {
      if (!enabled) return false;
      const targets = new Map(revisions);
      if (timer !== null) env.clearTimeout(timer);
      timer = null;
      const isPending = selected => (savedRevisions.get(selected) || 0) < (targets.get(selected) || 0);
      while ([...targets.keys()].some(isPending)) {
        if (inFlight) {
          if (!await inFlight) return false;
          continue;
        }
        const [selected, changes] = [...pending].find(([candidate]) => isPending(candidate));
        const revision = revisions.get(selected);
        pending.delete(selected);
        inFlight = (async () => {
          try {
            const response = await (options.fetch || env.fetch.bind(env))('/account/layout-preferences', {
              method: 'PUT', credentials: 'same-origin', cache: 'no-store', keepalive: true,
              headers: { 'Content-Type': 'application/json', Accept: 'application/json', 'X-Album-Haven-Account': String(accountId) },
              body: JSON.stringify({ profile: selected, changes }),
            });
            if (!response.ok || response.redirected) throw new Error('Preferences were not saved.');
            savedRevisions.set(selected, revision);
            notify(pending.size ? 'pending' : 'saved');
            return true;
          } catch (error) {
            pending.set(selected, { ...changes, ...(pending.get(selected) || {}) });
            if (timer !== null) env.clearTimeout(timer);
            timer = null;
            const deviceOffline = env.navigator?.onLine === false;
            notify('unsaved', { offline: deviceOffline, serverUnavailable: !deviceOffline && error?.name === 'TypeError' });
            // Offline waits for `online` or the server's next answer; anything else retries by itself.
            if (!deviceOffline) scheduleRetry();
            return false;
          }
        })();
        try { if (!await inFlight) return false; }
        finally { inFlight = null; }
      }
      return true;
    }
    // A page the Android app opened from its copy holds the preferences of when it was kept; once the server
    // answers, the account's saved ones replace them (app-copy.js). Nothing changes while a change of this page
    // is still being saved, nor on another account's answer or none. True when a preference changed.
    async function refresh() {
      if (!enabled || pending.size || inFlight || timer !== null) return false;
      const fetch = options.fetch || env.fetch.bind(env);
      try {
        const response = await fetch('/account/layout-preferences', {
          credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' },
        });
        if (!response.ok || response.redirected) return false;
        const payload = await response.json();
        if (Number(payload?.account_id) !== accountId || pending.size || inFlight || timer !== null) return false;
        const saved = payload.profiles && typeof payload.profiles === 'object' ? payload.profiles : {};
        if (JSON.stringify(saved) === JSON.stringify(profiles)) return false;
        Object.keys(profiles).forEach((key) => { delete profiles[key]; });
        Object.assign(profiles, clone(saved));
        return true;
      } catch (_error) {
        return false;
      }
    }
    const api = {
      enabled, profile, read, write, flush, refresh,
      handles: (key) => enabled && Object.hasOwn(STORAGE_KEYS, key),
      getItem(key) {
        const field = STORAGE_KEYS[key];
        if (!enabled || !field) return null;
        const value = read(field, undefined);
        if (value === undefined) return null;
        return STRING_FIELDS.has(field) ? String(value) : JSON.stringify(value);
      },
      setItem(key, raw) {
        const field = STORAGE_KEYS[key];
        if (!enabled || !field) return false;
        try { return write(field, STRING_FIELDS.has(field) ? String(raw) : JSON.parse(raw)); }
        catch (_error) { return false; }
      },
      get syncState() { return syncState; },
      get offline() { return offline; },
      get serverUnavailable() { return serverUnavailable; },
    };
    if (enabled) notify(syncState);
    env.addEventListener?.('pagehide', () => { void flush(); });
    // Retried when the device is online again, or when the page hears from the server again: a
    // server that was down (or a tunnel restarting) never fires `online` on a device that kept its
    // network. Settings that could not be loaded are saved from then on, so the notice goes too.
    const retry = () => {
      if (retryTimer !== null) env.clearTimeout(retryTimer);
      retryTimer = null;
      void flush().then((saved) => {
        if (saved) retryDelayMs = 0;
        if (saved && syncState === 'unavailable') notify('saved');
      });
    };
    function scheduleRetry() {
      if (retryTimer !== null) return;
      retryDelayMs = Math.min(60000, retryDelayMs ? retryDelayMs * 2 : 5000);
      retryTimer = env.setTimeout(retry, retryDelayMs);
    }
    env.addEventListener?.('online', retry);
    env.addEventListener?.('album-haven:server-reachable', retry);
    return api;
  }

  const helpers = { STORAGE_KEYS, classifyProfile, resolveGalleryViewForWidth, resolveMobileGalleryGeometry, createStore };
  if (typeof module !== 'undefined' && module.exports) module.exports = helpers;
  if (globalObject) globalObject.AlbumHavenClientLayout = helpers;
  const documentObject = globalObject?.document;
  const bootstrapElement = documentObject?.getElementById?.('client-layout-preferences-bootstrap');
  if (bootstrapElement) {
    let bootstrap = {};
    try { bootstrap = JSON.parse(bootstrapElement.textContent || '{}'); } catch (_error) {}
    globalObject.AlbumHavenDevicePreferences = createStore({ bootstrap });
    documentObject.documentElement.dataset.clientProfile = globalObject.AlbumHavenDevicePreferences.profile();
  }
}(typeof window !== 'undefined' ? window : globalThis));
