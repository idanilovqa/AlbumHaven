// A copy of the last library view kept on the device (instant return), registered at the origin root
// so it answers navigations to the app page (app-copy.js registers it).
//
// It keeps, for the one signed-in account, the app page as the server rendered it for a copy
// request, the versioned assets that page loads, cover thumbnails already seen, and the library data
// it read while online (gallery pages, artist views, Home, album details), so a reload without the
// server still opens every view already seen. Data is always server first. Two modes for the page:
// - `app` (the Android app): a navigation to a page kept recently is answered from the copy at once;
//   the page then brings itself up to date. Once the server's data names another build, kept pages
//   of older builds go and a tab opened from one loads once more from the server (serverBuild).
//   Back and Forward wait for the server as `web` does: nothing of the library paints before it answers.
//   With nothing kept to show and the server unreachable, the page is loaded once more past the worker:
//   the app hears only of a failed load the worker had no part in, and then shows its own Retry screen.
// - `web` (a browser, `?mode=web`): the server answers first, however slowly; the copy answers only
//   when the server cannot be reached or fails at its gateway.
// A copy is shown for at most seven days, and never past the end of the session the server named.
// Only responses the server marked as copies for an account are kept, and no asset or cover that
// is no-store. A page or a data answer always is: its mark alone lets it be kept, and the worker
// answers every page no-store too. Signing in or out deletes every copy, as does a page for another
// account. The copy is only for showing: every write goes to the server.
//
// No file path is stored on the device: the server marks no page that carries one (app_copy.py,
// fits_app_copy), and names covers by opaque reference (`/cover/<reference>`, 22 random
// characters). Their bytes are kept under that reference and size, least recently seen out first
// past 200 MB, and any `cover_path` or `music_dir` left in a page is emptied. Data loses every
// field the server lists as a path; an answer still holding one is not kept.
(function appCopyWorker(root) {
  'use strict';

  const COPY_HEADER = 'X-Album-Haven-App-Copy';
  // The page already found the server unreachable (runtime/pending-projection-fetch.js): kept data
  // answers at once instead of after the wait that tells a busy server from a cut network.
  const PAGE_UNREACHABLE_HEADER = 'X-Album-Haven-Unreachable';
  // On kept data, the worker's verdict that the server is unavailable (no answer for NO_ANSWER_MS,
  // confirmed, a network error, or a gateway failure): only then does the page switch state. Kept
  // data shown sooner, while the server is merely silent, carries no verdict.
  const SERVER_VERDICT_HEADER = 'X-Album-Haven-Server';
  const VERSION_HEADER = 'X-Album-Haven-Asset-Version';
  const EXPIRES_HEADER = 'X-Album-Haven-App-Copy-Expires';
  const COPY_FAMILY = 'album-haven-app-copy-';
  // v2.1: covers kept by server reference, and only pages that fit a copy are marked. Copies of
  // earlier formats (v1, v1.1, v2) go on activation.
  const CACHE_PREFIX = `${COPY_FAMILY}v2.1:`;
  const META_PATH = '/__app-copy__/meta';
  const MAX_COPY_AGE_MS = 7 * 24 * 60 * 60 * 1000;
  const MAX_PAGES = 4;
  const MAX_COVER_BYTES = 200 * 1024 * 1024;
  const KEPT_COVER_PREFIX = '/__album-haven-cover/';
  // How a kept cover's key ends at the page's display size (DISPLAY_COVER_MAX_SIZE).
  const DISPLAY_COVER_KEY_END = '/480';
  const MAX_COVER_FILLS = 120;
  const KEEP_WAIT_MS = 200;
  // The one threshold for no answer (owner, 2026-12-06), shared with the page
  // (runtime/pending-projection-fetch.js): a request with no answer at all for this long, confirmed
  // by a reachability check sent CHECK_TIMEOUT_MS before it ends that fails to connect or gets no
  // answer either, finds the server unavailable. Any answer to that check keeps waiting.
  const NO_ANSWER_MS = 10000;
  // A referenced cover URL as an attribute (`&amp;`) or in the bootstrap JSON (`&`).
  const COVER_URL = /\/cover\/[A-Za-z0-9_-]{22}(?=[?"'\s<>&\\]|$)[^"'\s<>]*/g;
  // A versioned asset the page loads, as a relative or absolute URL.
  const VERSIONED_ASSET_URL = /(?:https?:\/\/[^/"'\s<>]+)?\/static\/[^"'\s<>?]+\?v=[^"'\s<>&]+/g;
  const PATH_FIELDS = /("(?:cover_path|music_dir)":\s*)"(?:[^"\\]|\\.)*"/g;
  const PATH_ATTRIBUTES = /(data-cover-path=)"[^"]*"/g;
  // A cover named by its file path; the server stopped sending these, and a page with one is not kept.
  const PATH_COVER_URL = /\/cover\?path=/;
  // The only covers the worker handles: a server reference, at a numeric size or none. Anything
  // else under /cover/ goes to the network untouched, so a key never holds other text.
  const COVER_PATH = /^\/cover\/[A-Za-z0-9_-]{22}$/;
  const COVER_SIZE = /^\d{1,5}$/;
  const NETWORK_MARKER = '<meta name="album-haven-app-copy" content="network"';
  const COPY_MARKER = '<meta name="album-haven-app-copy" content="cache"';
  // The page's Offline line as its template writes it, hidden.
  const HIDDEN_OFFLINE_LINE = /(<[^>]*\bid="app-copy-offline-notice"[^>]*?)\s+hidden(?=[\s>])/;
  // The page's own app-copy.js as its template loads it, and text no inline script may hold.
  const CLIENT_TAG = /<script src="(\/static\/js\/app-copy\.js\?v=[^"]+)" defer><\/script>/;
  const CLIENT_PATH = '/static/js/app-copy.js';
  // On a kept page: its app-copy.js is inside it, or was not kept, so an ordinary start shows it as stored.
  const CLIENT_SETTLED_HEADER = 'X-Album-Haven-App-Copy-Client';
  const ENDS_INLINE_SCRIPT = /<\/script|<!--/i;
  const SIGN_IN_PAGES = /^\/(?:login|accept-invitation|password-reset|password-recovery)(?:\/|$)/;
  const SIGN_IN_POSTS = new Set(['/login', '/logout']);
  // Library data the page reads: kept as answered, so views already seen open again offline.
  const DATA_PATHS = new Set(['/view-data', '/album-details', '/home-data']);
  // Searches and file-path lookups are never kept (a path must not name a kept entry).
  const UNKEPT_DATA_PARAMS = ['q', 'track_path'];
  // The server's list of fields whose values are file paths; the worker never stores those values.
  const REDACT_HEADER = 'X-Album-Haven-App-Copy-Redact';
  const DATA_INDEX_PATH = '/__app-copy__/data';
  const INITIAL_GALLERY_PATH = '/__app-copy__/initial-gallery';
  // The data the app page starts with (index.html), as its template writes it.
  const BOOTSTRAP_PAYLOAD = /window\.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__ = (\{[\s\S]*?\});\n/;
  // Approved limits (2026-11-17): least recently opened out first.
  const MAX_DATA_VIEWS = 150;
  const MAX_DATA_ALBUMS = 600;
  const MAX_DATA_BYTES = 40 * 1024 * 1024;
  const MAX_DATA_ENTRY_BYTES = 2 * 1024 * 1024;
  // How long the confirming reachability check may take, as the page's CONFIRM_CHECK_MS.
  const CHECK_TIMEOUT_MS = 2000;
  // Instant return: data the device already keeps answers once the server has said nothing for
  // KEPT_DATA_WAIT_MS and a quick check (KEPT_CHECK_MS) gets nothing either, as before the 10 s
  // threshold; that is no verdict on the server, and the request goes on and is kept when it answers.
  // Only data never kept waits for the verdict.
  const KEPT_CHECK_MS = 800;
  const KEPT_DATA_WAIT_MS = 3000 - KEPT_CHECK_MS;
  // After a check found the server unavailable, data requests this soon after ask at once instead of
  // waiting first: the copy still answers only after a check fails, so a server that answers is
  // waited for.
  const UNREACHABLE_KNOWN_MS = 60000;
  // How soon the load sent past the worker follows; one that never came sends no later opening past it.
  const PAST_WORKER_MS = 5000;
  // What places one page of the paged gallery, or names one artist in it, rather than naming a
  // different gallery (other categories, scope or display).
  const GALLERY_PAGE_PARAMS = [
    'gallery_cursor', 'gallery_anchor_artist', 'gallery_page_direction', 'gallery_page_size', 'omit_sidebar',
    'payload_tier', 'all_artists',
  ];
  const ARTIST_VIEW_PARAMS = ['artist', 'family_display'];
  // An artist view narrowed further than the artist (a search or a filter) is never made up.
  const NARROWING_PARAMS = ['q', 'related_artist', 'primary_filter', 'genre', 'mood', 'style', 'duration_min', 'duration_max'];
  // A file path that escaped the server's list, alone or as a URL parameter: the answer is then not
  // kept at all. A POSIX path needs two folders, so app links like /home/recent-albums are not one.
  const FILE_PATH = /(?:^|[?&=])(?:[A-Za-z]:[\\/]|\\\\[^\\]|\/(?:home|mnt|media|Users|Volumes|srv|data|music|var|opt|tmp|run|net|nas|share|storage|library)\/[^/?#\s]+\/)/i;
  const namesFilePath = (text) => {
    if (FILE_PATH.test(text)) return true;
    try {
      return text.includes('%') && FILE_PATH.test(decodeURIComponent(text));
    } catch (_error) {
      return false;
    }
  };
  // Busy paths the copy will never keep (audio, playback, server checks, downloads): Chrome sends
  // them straight to the network. Never route "everything but what this version keeps" there:
  // a tab keeps the routes of the version it started under, so a later version could not keep a
  // new path in tabs already open until they reload.
  const NETWORK_PATHS = ['/track', '/playback/*', '/health', '/status', '/downloads/*'];

  const noStore = response => /(?:^|,)\s*no-store\b/i.test(response.headers.get('Cache-Control') || '');
  const immutable = response => /\bimmutable\b/i.test(response.headers.get('Cache-Control') || '');
  // Home and the library (/albums). The library's old address, /?surface=albums, is not a page: the
  // server redirects it to /albums, which a copy request reads as signed out.
  const isAppPage = url => url.pathname === '/albums'
    || (url.pathname === '/' && url.searchParams.get('surface')?.trim().toLowerCase() !== 'albums');
  const pageKey = url => `${url.pathname}${url.search}`;
  const quietly = promise => promise.catch(() => {});
  const STYLE_URL = /url\(\s*(['"]?)(\/static\/[^'")\s]+)\1\s*\)/g;
  const NO_ANSWER = Symbol('no answer');
  const CHECKED = Symbol('the server answered a check');
  // What a page being written is waited for under (an asset is waited for under its URL).
  const PAGES = Symbol('pages');
  // A gateway answering for a server it got no answer from (502, its own 503 page, 504, 520-530
  // including 524); the app's own 503 ("not ready yet") is JSON. As isGatewayFailure in
  // runtime/pending-projection-fetch.js.
  const gatewayFailure = (response) => {
    if (response.status === 503) return /^text\//i.test(response.headers.get('Content-Type') || '');
    return response.status === 502 || response.status === 504 || (response.status >= 520 && response.status <= 530);
  };

  function createAppCopyWorker({
    caches, fetch, origin, now = Date.now, maxCoverBytes = MAX_COVER_BYTES, mode = 'app', noAnswerMs = NO_ANSWER_MS,
    dataLimits = {}, checkMs = CHECK_TIMEOUT_MS, keptWaitMs = KEPT_DATA_WAIT_MS, keptCheckMs = KEPT_CHECK_MS, clients = null,
  }) {
    const limits = {
      views: MAX_DATA_VIEWS, albums: MAX_DATA_ALBUMS, bytes: MAX_DATA_BYTES, entryBytes: MAX_DATA_ENTRY_BYTES,
      ...dataLimits,
    };
    const dataIndexUrl = new URL(DATA_INDEX_PATH, origin).href;
    const metaUrl = new URL(META_PATH, origin).href;
    // What the copy keeps, listed from the cache once per worker so no later request or message lists
    // it again: covers by key in least-recently-seen order with their sizes and total, and the URLs
    // of versioned assets.
    let keptIndex = null;
    // The kept data entries by key, read once per worker like keptIndex.
    let dataIndex = null;
    // Covers named by kept pages, by key, to fetch once while online. Held in memory only.
    const unseenCovers = new Map();
    // Versioned assets kept pages load, to fetch once while online: a page kept by a save may be of
    // a build no page has run here yet. Held in memory only.
    const unseenAssets = new Set();
    // Kept stylesheets already read for the images they draw (icons as CSS masks), once per worker.
    const readStyles = new Set();
    // Every change to the copy but a cover runs alone, in order, so tabs saving at once cannot lose a page.
    let queue = Promise.resolve();
    const exclusive = (task) => {
      const run = queue.then(task);
      queue = quietly(run);
      return run;
    };
    // Covers are written in a turn of their own: a page, asset or data answer being kept never
    // queues behind the many covers a page just loaded, so an offline tab waiting for those writes
    // is not held by covers (a new tab offline right after sign-in took 11-13 s).
    let coverQueue = Promise.resolve();
    const coverTurn = (task) => {
      const run = coverQueue.then(task);
      coverQueue = quietly(run);
      return run;
    };
    // Raised by every forget: a page or cover fetched before it is never stored after it.
    let generation = 0;
    // Raised by every forget and by every cover saved anew: a cover asked for before it may be the old
    // picture, and is not kept.
    let coverGeneration = 0;
    // When a reachability check last found the server down; 0 once the server answers one.
    let unreachableAt = 0;
    // The server has answered a page or library data since it was last found down.
    let answeredSince = false;
    const heardFrom = (response) => {
      if (!gatewayFailure(response)) answeredSince = true;
      return response;
    };
    const foundUnreachable = () => {
      unreachableAt = now();
      answeredSince = false;
    };
    // The one page load sent past the worker (loadPastWorker), until it comes.
    let pastWorker = null;
    // The Android app's tabs opened from a kept page, by client id, with the build that page loads.
    const openedFromCopy = new Map();
    // The build the server last named on its data; kept pages of another build go once (serverBuild).
    let serverVersion = '';

    // Work that continues after the answer; a storage failure only means nothing is kept.
    const keeping = new Set();
    const later = (event, task) => {
      const work = quietly(task());
      keeping.add(work);
      void work.then(() => keeping.delete(work));
      event?.waitUntil?.(work);
      return work;
    };
    // Data answers waiting for their turn to be written, by key: an offline request answers from
    // them at once, so neither it nor a navigation waits behind the covers queued before them.
    const pendingData = new Map();
    // Pages and versioned assets being written to the copy, under PAGES or the asset's URL (covers
    // and data are not waited for).
    const writing = new Map();
    const written = (key, work) => {
      const works = writing.get(key) || new Set();
      writing.set(key, works.add(work));
      void quietly(work).then(() => {
        works.delete(work);
        if (!works.size && writing.get(key) === works) writing.delete(key);
      });
      return work;
    };
    // What was already arriving when the server became unreachable is kept before the copy is
    // read: a connection lost just after the page loaded still leaves that page for a new tab.
    // Downloads get a short wait, so one that hangs rather than fails never holds the copy up; what
    // [key] reads (PAGES, or one asset's URL) and arrived is then being written, which touches only
    // storage and is waited for in full. Nothing else being written is: right after a first visit
    // the copy is being filled with every asset of the page, and an offline tab waited for all of
    // them, as it once did for covers (up to 30 s on a busy computer).
    const keptSoFar = async (key) => {
      await Promise.race([
        Promise.all(Array.from(keeping)),
        new Promise(resolve => setTimeout(resolve, KEEP_WAIT_MS)),
      ]);
      await Promise.all(Array.from(writing.get(key) || [], quietly));
    };

    async function accountCache() {
      const name = (await caches.keys()).find(key => key.startsWith(CACHE_PREFIX));
      return name ? { name, cache: await caches.open(name) } : null;
    }

    async function deleteCopies() {
      keptIndex = null;
      dataIndex = null;
      unseenCovers.clear();
      unseenAssets.clear();
      readStyles.clear();
      const names = (await caches.keys()).filter(key => key.startsWith(COPY_FAMILY));
      await Promise.all(names.map(name => caches.delete(name)));
      // A read that overlapped the deletion must not carry the old copy's index into the next one.
      dataIndex = null;
    }

    function forget() {
      generation += 1;
      coverGeneration += 1;
      pendingData.clear();
      return exclusive(async () => {
        await coverQueue;
        await deleteCopies();
      });
    }

    // Where a referenced cover's bytes are kept: its reference and size, whatever the version.
    // Null for anything but a reference at a numeric size (or none), so a key holds no other text.
    function coverKey(requested) {
      const url = new URL(requested);
      const size = url.searchParams.get('size');
      if (!COVER_PATH.test(url.pathname) || (size !== null && !COVER_SIZE.test(size))) return null;
      return new URL(`${KEPT_COVER_PREFIX}${url.pathname.slice('/cover/'.length)}/${size || 'original'}`, origin).href;
    }

    function withoutPaths(html) {
      for (const [raw] of html.matchAll(COVER_URL)) {
        const url = new URL(raw.replaceAll('\\u0026', '&').replaceAll('&amp;', '&'), origin);
        const key = coverKey(url);
        if (key) unseenCovers.set(key, url.href);
      }
      for (const [raw] of html.matchAll(VERSIONED_ASSET_URL)) {
        const url = new URL(raw.replaceAll('&amp;', '&'), origin);
        if (url.origin === origin) unseenAssets.add(url.href);
      }
      return html.replace(PATH_FIELDS, '$1""').replace(PATH_ATTRIBUTES, '$1""');
    }

    async function readMeta(cache) {
      const saved = await cache.match(metaUrl);
      return saved ? saved.json() : { pages: {}, served: '' };
    }

    const writeMeta = (cache, meta) => cache.put(metaUrl, new Response(JSON.stringify(meta), {
      headers: { 'Content-Type': 'application/json' },
    }));

    // A copy kept "later" than now (the clock was set back) cannot be aged, so it is not shown.
    const isFresh = (page) => {
      if (!page) return false;
      const age = now() - page.savedAt;
      return age >= 0 && age <= MAX_COPY_AGE_MS && !(now() > page.expiresAt);
    };

    async function hasFreshCopy() {
      const target = await accountCache();
      if (!target) return false;
      return Object.values((await readMeta(target.cache)).pages).some(isFresh);
    }

    // Assets of a version no kept page and not the running page uses.
    async function pruneAssets(cache, meta) {
      const kept = new Set([meta.served, ...Object.values(meta.pages).map(page => page.version)].filter(Boolean));
      const { assets } = await readKeptIndex(cache);
      for (const asset of assets) {
        if (kept.has(new URL(asset).searchParams.get('v'))) continue;
        assets.delete(asset);
        await cache.delete(asset);
      }
    }

    // [html] with the kept app-copy.js of its own build in place of that script's tag, so the page never
    // depends on a request for it. As an inline module it runs once, in the tag's deferred place. The tag
    // stays when the script is not kept or cannot stand inside a page.
    async function withClient(cache, html) {
      const tag = CLIENT_TAG.exec(html);
      const kept = tag ? await cache.match(new URL(tag[1], origin).href).catch(() => null) : null;
      const client = kept ? await kept.text() : '';
      if (!client || ENDS_INLINE_SCRIPT.test(client)) return html;
      return html.replace(tag[0], () => `<script type="module">${client}</script>`);
    }

    const putPage = (cache, key, html) => cache.put(new URL(key, origin).href, new Response(html, {
      headers: { 'Content-Type': 'text/html; charset=utf-8', [CLIENT_SETTLED_HEADER]: '1' },
    }));

    const settlePage = async (cache, key, page) => putPage(cache, key, await withClient(cache, await page.text()));

    // The app-copy.js of build [version] was just kept: the pages of that build kept before it get it now,
    // once per build, so showing one never costs more than reading it.
    async function settlePages(cache, version) {
      const { pages } = await readMeta(cache);
      for (const key of Object.keys(pages).filter(kept => pages[kept].version === version)) {
        const page = await cache.match(new URL(key, origin).href);
        if (page) await settlePage(cache, key, page);
      }
    }

    // The pages an earlier worker kept get their app-copy.js once this one has taken over, so no start has to
    // add it. Each is read and written in a turn of its own: a page saved meanwhile is found as saved, other
    // writes wait for one page at most, and a page that fails stays as it was. A start waits for none of it.
    async function settleEarlierPages() {
      const kept = await accountCache();
      if (!kept) return;
      for (const key of Object.keys((await readMeta(kept.cache)).pages)) {
        await quietly(exclusive(async () => {
          const target = await accountCache();
          const page = await target?.cache.match(new URL(key, origin).href);
          if (page && !page.headers.has(CLIENT_SETTLED_HEADER)) await settlePage(target.cache, key, page);
        }));
      }
    }

    // [page.running]: the page is the one starting now, so its version's assets stay while it runs.
    // [page.beside]: Home kept beside the saved view, which stays the last view.
    // True when this page started the copy.
    async function keepPage(url, response, page, fetchedIn) {
      const text = await response.text();
      if (PATH_COVER_URL.test(text)) return false;
      let started = false;
      let initial = null;
      await written(PAGES, exclusive(async () => {
        if (fetchedIn !== generation) return;
        const html = withoutPaths(text.replace(NETWORK_MARKER, COPY_MARKER));
        const account = response.headers.get(COPY_HEADER);
        let target = await accountCache();
        if (target && target.name !== CACHE_PREFIX + account) {
          await deleteCopies();
          target = null;
        }
        started = !target;
        const cache = target ? target.cache : await caches.open(CACHE_PREFIX + account);
        const key = pageKey(url);
        await putPage(cache, key, await withClient(cache, html));
        const meta = await readMeta(cache);
        const version = response.headers.get(VERSION_HEADER) || '';
        const expiresAt = Number(response.headers.get(EXPIRES_HEADER)) || undefined;
        meta.pages[key] = { savedAt: now(), version, expiresAt };
        if (page.running) meta.served = version;
        if (!page.beside) meta.last = key;
        const others = Object.keys(meta.pages).filter(other => other !== '/')
          .sort((a, b) => meta.pages[a].savedAt - meta.pages[b].savedAt);
        const overflow = Object.keys(meta.pages).length - MAX_PAGES;
        for (const evicted of others.slice(0, Math.max(0, overflow))) {
          delete meta.pages[evicted];
          await cache.delete(new URL(evicted, origin).href);
        }
        await writeMeta(cache, meta);
        await pruneAssets(cache, meta);
        initial = { cache, name: CACHE_PREFIX + account, key, html, expiresAt };
      }));
      // Outside the page's turn: an offline tab waits for the page being written, never for reading
      // its gallery (100-170 ms of the worker's one thread).
      if (initial) await keepInitialGallery(initial, fetchedIn);
      return started;
    }

    // The app page as a copy request, answered as soon as it arrives; [page.kept] settles once the
    // copy has been updated from it, and keeps the worker alive until then, also after a browser was
    // answered from the copy. A redirect means signed out, which leaves nothing to keep.
    function fetchPage(url, page, event) {
      const fetchedIn = generation;
      // The copy is cloned before anyone reads the answer.
      const arrived = fetch(new Request(url.href, {
        headers: { [COPY_HEADER]: '1' }, credentials: 'same-origin', cache: 'no-store', redirect: 'manual',
      })).then(heardFrom).then(answer => ({
        answer,
        signedOut: answer.type === 'opaqueredirect' || (answer.status >= 300 && answer.status < 400),
        copy: answer.status === 200 && answer.headers.get(COPY_HEADER)
          && (answer.headers.get('Content-Type') || '').startsWith('text/html') ? answer.clone() : null,
      }));
      page.kept = later(event, async () => {
        const { signedOut, copy } = await arrived;
        if (signedOut) await forget();
        // The page's own stylesheets arrived before the copy existed, so none were kept, and a page
        // the worker loaded is never saved again (app-copy.js): the copy it starts is filled now,
        // or the close X and other icons stay missing offline until the tab is hidden.
        else if (copy && await keepPage(url, copy, page, fetchedIn)) await fillAssets(fetchedIn);
      });
      return arrived.then(({ answer }) => answer);
    }

    // The kept copy of [url] when it may still be shown, read without changing anything; null otherwise.
    async function readCopy(url) {
      const target = await accountCache();
      if (!target) return null;
      const meta = await readMeta(target.cache);
      const page = meta.pages[pageKey(url)];
      const response = isFresh(page) ? await target.cache.match(url.href) : null;
      return response ? { response, version: page.version, served: meta.served, cache: target.cache } : null;
    }

    // [copy] is shown: its version is now the one running. Recorded in turn with the other writes,
    // never awaited: on a busy computer that turn can take seconds.
    function shown(copy) {
      if (copy.served === copy.version) return;
      void quietly(exclusive(async () => {
        const current = await readMeta(copy.cache);
        current.served = copy.version;
        await writeMeta(copy.cache, current);
      }));
    }

    async function freshCopy(url) {
      const copy = await readCopy(url);
      if (!copy) return null;
      shown(copy);
      return keptAnswer(copy.cache, copy.response);
    }

    // With the server unreachable, an address never kept (an artist opened after the last save) is
    // answered at that address by Home, or the last view, kept and marked as standing in: the page
    // then shows the view asked for, named and saying why it cannot load, never another view.
    async function standInCopy(url, ...attributes) {
      const target = await accountCache();
      if (!target) return null;
      const meta = await readMeta(target.cache);
      for (const key of ['/', meta.last]) {
        if (!key || key === pageKey(url) || !isFresh(meta.pages[key])) continue;
        const kept = await target.cache.match(new URL(key, origin).href);
        if (kept) return keptAnswer(target.cache, kept, ...attributes, 'data-view-missing');
      }
      return null;
    }

    // [copy] as it is shown: as stored, or with each of [attributes]="1" on its copy marker, for the page to
    // read (app-copy.js). A copy shown because the server gave no answer also arrives with its Offline line
    // shown: a script still loaded by tag may be held behind that server, and the line never waits for one
    // (the page's inline app-copy-offline-line.js takes it away again at the server's first answer). A page
    // of an earlier worker that settleEarlierPages has not reached yet gets its app-copy.js here.
    async function keptAnswer(cache, copy, ...attributes) {
      const settled = copy.headers.has(CLIENT_SETTLED_HEADER);
      if (settled && !attributes.length) return copy;
      let html = await copy.text();
      if (attributes.length) html = html.replace(COPY_MARKER, [COPY_MARKER, ...attributes.map(name => `${name}="1"`)].join(' '));
      if (attributes.includes('data-unanswered')) html = html.replace(HIDDEN_OFFLINE_LINE, '$1');
      return new Response(settled ? html : await withClient(cache, html), { headers: copy.headers });
    }

    // A browser waits for the server, however slow, while it can answer: a slow connection is not
    // an offline one. An unreachable server or a gateway error falls back to the copy. No answer
    // within noAnswerMs, confirmed by a check (answeredOrUnreachable), shows the copy with its
    // Server unavailable line; a check that answers waits on. The server's answer is still waited
    // for and kept.
    async function serverFirst(url, event) {
      const network = fetchPage(url, { running: true }, event);
      const answered = network.catch(() => null);
      // The answer for no answer, prepared while waiting so it is ready the moment the wait ends:
      // on a busy computer reading the cache alone took seconds.
      const ready = (async () => {
        const kept = await readCopy(url);
        const response = kept ? await keptAnswer(kept.cache, kept.response, 'data-unanswered')
          : await standInCopy(url, 'data-unanswered');
        return response ? { kept, response } : null;
      })().catch(() => null);
      const answer = await answeredOrUnreachable(answered);
      if (answer === NO_ANSWER) {
        const prepared = await ready;
        if (!prepared) return network;
        if (prepared.kept) shown(prepared.kept);
        return prepared.response;
      }
      if (answer && answer.status < 500) return answer;
      await keptSoFar(PAGES);
      return (await freshCopy(url)) || (await standInCopy(url)) || network;
    }

    // A kept page is stored with no policy of its own, and would then be restorable from memory by
    // Back, whoever is signed in by then: it is answered no-store, as the server's page is.
    function pageAnswer(response) {
      if (response.status !== 200 || noStore(response)) return response;
      const headers = new Headers(response.headers);
      headers.set('Cache-Control', 'private, no-store');
      return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
    }

    // The Android app only: [network], or, when the server cannot be reached and nothing kept was there to show,
    // the same address again, which [route] then leaves to the network. That load's result stands, so there
    // is never a second time round.
    async function loadPastWorker(url, network) {
      const response = await network.catch((error) => {
        if (mode === 'web') throw error;
        return null;
      });
      if (response && (mode === 'web' || !gatewayFailure(response))) return response;
      pastWorker = { key: pageKey(url), at: now() };
      return Response.redirect(url.href, 302);
    }

    function comesPastWorker(url) {
      const expected = pastWorker;
      if (expected?.key !== pageKey(url)) return false;
      pastWorker = null;
      return now() - expected.at < PAST_WORKER_MS;
    }

    async function navigate(request, event) {
      const url = new URL(request.url);
      const throughHistory = request.isHistoryNavigation === true || request.cache === 'force-cache';
      if (mode === 'web' || throughHistory) return pageAnswer(await loadPastWorker(url, serverFirst(url, event)));
      const copy = await readCopy(url);
      if (!copy) return pageAnswer(await loadPastWorker(url, fetchPage(url, { running: true }, event)));
      if (event?.resultingClientId) openedFromCopy.set(event.resultingClientId, copy.version);
      shown(copy);
      return pageAnswer(await keptAnswer(copy.cache, copy.response));
    }

    // The Android app opens a kept page at once, of the build it was kept under: after a deploy, a
    // page of the previous build, which only a save of that same address would replace (owner,
    // 2026-12-14: the app kept the drawer of the build before). The first data the server answers
    // names its build; when that differs, kept pages of other builds go, and each tab opened from
    // one loads once more from the server, which keeps the new page. A worker still running from
    // before the deploy knows only the old build, so every tab opened from a copy is checked.
    async function serverBuild(version) {
      if (mode !== 'app' || !version) return;
      const outdated = Array.from(openedFromCopy).filter(([, kept]) => kept !== version).map(([id]) => id);
      openedFromCopy.clear();
      if (version !== serverVersion) await dropOtherBuilds(version);
      for (const id of outdated) {
        const client = await clients?.get(id);
        if (client?.navigate) await quietly(client.navigate(client.url));
      }
    }

    async function dropOtherBuilds(version) {
      serverVersion = version;
      await exclusive(async () => {
        const target = await accountCache();
        if (!target) return;
        const meta = await readMeta(target.cache);
        const stale = Object.keys(meta.pages).filter(key => meta.pages[key].version !== version);
        if (!stale.length) return;
        for (const key of stale) {
          delete meta.pages[key];
          await target.cache.delete(new URL(key, origin).href);
        }
        await writeMeta(target.cache, meta);
      });
    }

    // [answered]'s outcome, or NO_ANSWER once it has had none for noAnswerMs ([firstWaitMs] the first
    // time, 0 once the server is known unavailable) and the check sent checkMs before that ends fails
    // to connect or gets no answer either. A check that answers, however slow the request, waits on,
    // checked the same way again. [progress].checked is set once a check was sent.
    async function answeredOrUnreachable(answered, firstWaitMs = noAnswerMs, progress = {}) {
      let waitMs = firstWaitMs;
      while (true) {
        const timers = [];
        const after = ms => new Promise((resolve) => { timers.push(setTimeout(resolve, Math.max(0, ms))); });
        const ended = after(waitMs);
        const verdict = after(waitMs - checkMs).then(() => {
          progress.checked = true;
          return serverReachable();
        }).then(async (server) => {
          await ended;
          return server === 'reachable' ? CHECKED : NO_ANSWER;
        });
        const answer = await Promise.race([answered, verdict]);
        timers.forEach(clearTimeout);
        if (answer === NO_ANSWER) foundUnreachable();
        if (answer !== CHECKED) return answer;
        unreachableAt = 0;
        waitMs = noAnswerMs;
      }
    }

    // Stores [response] for [request] unless signing out came after [fetchedIn]. The body is read
    // before its turn to write, so a download cut off by going offline never blocks the copy (and
    // an offline page waiting on it).
    async function storeAsset(cache, request, response, fetchedIn) {
      const kept = new Response(await response.arrayBuffer(), { headers: response.headers });
      const url = new URL(typeof request === 'string' ? request : request.url, origin);
      await written(url.href, exclusive(async () => {
        if (fetchedIn !== generation) return;
        await cache.put(request, kept);
        if (url.pathname.startsWith('/static/') && url.searchParams.has('v')) (await listedIndex())?.assets.add(url.href);
        if (url.pathname === CLIENT_PATH) await settlePages(cache, url.searchParams.get('v'));
      }));
    }

    // Keeps [response] for [request] after the answer.
    function keepAsset(event, cache, request, response) {
      const fetchedIn = generation;
      later(event, () => storeAsset(cache, request, response, fetchedIn));
    }

    // A version names exactly one build of an asset: kept once the server marks it immutable. One
    // the copy lacks fails once the server is found unreachable (answeredOrUnreachable), rather than
    // holding every script after it on the page for as long as the server stays away. A server that
    // answers is waited for.
    async function versionedAsset(request, event) {
      const target = await accountCache();
      const kept = target ? await target.cache.match(request) : null;
      if (kept) return kept;
      let response;
      try {
        response = await answeredOrUnreachable(fetch(request));
        if (response === NO_ANSWER) throw new TypeError('Album Haven cannot be reached for a versioned asset');
      } catch (error) {
        await keptSoFar(request.url);
        const keptSince = target ? await target.cache.match(request) : null;
        if (keptSince) return keptSince;
        throw error;
      }
      if (target && response.status === 200 && immutable(response)) {
        keepAsset(event, target.cache, request, response.clone());
      }
      return response;
    }

    // [arrived], or what [readKept] finds once it has had no answer for noAnswerMs, at once while the
    // server is known unavailable: a page's `load` waits for its images, and a held one kept it
    // loading for minutes. Sends no check of its own, so many covers never ask many times. The request
    // goes on, and its answer is kept when it comes; with nothing kept it is waited for.
    async function answeredOrKept(arrived, event, readKept) {
      const known = unreachableAt && !answeredSince && now() - unreachableAt < UNREACHABLE_KNOWN_MS;
      if (!known) {
        let timer;
        const waited = new Promise((resolve) => { timer = setTimeout(() => resolve(NO_ANSWER), noAnswerMs); });
        try {
          const answer = await Promise.race([arrived, waited]);
          if (answer !== NO_ANSWER) return answer;
        } finally {
          clearTimeout(timer);
        }
      }
      event?.waitUntil?.(quietly(arrived));
      return (await readKept()) || arrived;
    }

    // Unversioned assets (images, fonts) stay network-first; the copy only stands in when the server
    // cannot be reached, gives no answer, or fails at its gateway (a tunnel without its server answers 530).
    async function asset(request, event) {
      const target = await accountCache();
      const readKept = async () => (target ? await target.cache.match(request) : null);
      const arrived = fetch(request).then((response) => {
        if (target && response.status === 200 && !noStore(response)) keepAsset(event, target.cache, request, response.clone());
        return response;
      });
      let response;
      try {
        response = await answeredOrKept(arrived, event, readKept);
      } catch (error) {
        await keptSoFar(request.url);
        const kept = await readKept();
        if (kept) return kept;
        throw error;
      }
      if (target && response.status >= 500) return (await target.cache.match(request)) || response;
      return response;
    }

    // Each cover is stored as `<key>?bytes=<size>`, so the sizes come from the key names alone.
    // Concurrent first reads share one listing; a failed listing is tried again by the next read.
    function readKeptIndex(cache) {
      if (keptIndex) return keptIndex;
      const listing = cache.keys().then((requests) => {
        const index = { covers: new Map(), coverBytes: 0, assets: new Set() };
        for (const request of requests) {
          const url = new URL(request.url);
          if (url.pathname.startsWith(KEPT_COVER_PREFIX)) {
            const bytes = Number(url.searchParams.get('bytes') || 0);
            index.covers.set(`${url.origin}${url.pathname}`, bytes);
            index.coverBytes += bytes;
          } else if (url.pathname.startsWith('/static/') && url.searchParams.has('v')) {
            index.assets.add(request.url);
          }
        }
        return index;
      });
      keptIndex = listing;
      listing.catch(() => {
        if (keptIndex === listing) keptIndex = null;
      });
      return listing;
    }

    // The index once listed, without listing it: null before the first read or after a failed one,
    // which the next read lists again with everything kept since.
    const listedIndex = () => keptIndex?.catch(() => null) ?? null;

    // The cover under [key], now the most recently seen (in memory; a restart keeps the stored
    // order); null when none is kept.
    async function seenCover(cache, key) {
      const kept = await cache.match(key, { ignoreSearch: true });
      const covers = kept ? (await listedIndex())?.covers : null;
      if (covers?.has(key)) {
        const bytes = covers.get(key);
        covers.delete(key);
        covers.set(key, bytes);
      }
      return kept || null;
    }

    // The cover under [key], or for the display size the original under the
    // same reference: a copy may hold no other of a cover only a player has shown. A sharper size gets
    // none: an original kept before a save would replace the newer small cover on the page.
    async function keptCover(cache, key) {
      const kept = await seenCover(cache, key);
      return kept || !key.endsWith(DISPLAY_COVER_KEY_END) ? kept
        : seenCover(cache, `${key.slice(0, -DISPLAY_COVER_KEY_END.length)}/original`);
    }

    async function keepCover(key, response, fetchedIn) {
      const body = await response.arrayBuffer();
      await coverTurn(async () => {
        const target = await accountCache();
        if (!target || fetchedIn !== coverGeneration) return;
        const { cache } = target;
        const index = await readKeptIndex(cache);
        if (index.covers.get(key) !== body.byteLength) {
          await cache.delete(key, { ignoreSearch: true });
          await cache.put(`${key}?bytes=${body.byteLength}`, new Response(body, {
            headers: { 'Content-Type': response.headers.get('Content-Type') || 'application/octet-stream' },
          }));
        }
        index.coverBytes += body.byteLength - (index.covers.get(key) || 0);
        index.covers.delete(key);
        index.covers.set(key, body.byteLength);
        for (const [evicted, bytes] of index.covers) {
          if (index.coverBytes <= maxCoverBytes) break;
          index.covers.delete(evicted);
          index.coverBytes -= bytes;
          await cache.delete(evicted, { ignoreSearch: true });
        }
      });
    }

    // Drops every size kept under [references]: a saved cover keeps its reference while its file is rewritten.
    async function forgetCovers(references) {
      const saved = new Set(references);
      const isSaved = key => saved.has(key.split('/').at(-2));
      const savedIn = generation;
      coverGeneration += 1;
      for (const key of unseenCovers.keys()) if (isSaved(key)) unseenCovers.delete(key);
      await coverTurn(async () => {
        const target = await accountCache();
        if (!target || savedIn !== generation) return;
        const index = await readKeptIndex(target.cache);
        for (const [key, bytes] of index.covers) {
          if (!isSaved(key)) continue;
          index.covers.delete(key);
          index.coverBytes -= bytes;
          await target.cache.delete(key, { ignoreSearch: true });
        }
      });
    }

    // A cover from the server, as today, kept under its reference; offline or on a gateway error,
    // the one kept there; with no answer too (answeredOrKept).
    async function cover(request, event) {
      const target = await accountCache();
      const key = coverKey(request.url);
      if (!target || !key) return fetch(request);
      const fetchedIn = coverGeneration;
      const arrived = fetch(request).then((response) => {
        if (response.status === 200 && !noStore(response)) {
          const copy = response.clone();
          later(event, () => keepCover(key, copy, fetchedIn));
        }
        return response;
      });
      let response;
      try {
        response = await answeredOrKept(arrived, event, () => keptCover(target.cache, key));
      } catch (error) {
        const kept = await keptCover(target.cache, key);
        if (kept) return kept;
        throw error;
      }
      if (response.status >= 500) return (await keptCover(target.cache, key)) || response;
      return response;
    }

    // The kept pages' versioned assets not yet kept, fetched once while online; only the build the
    // server marks immutable is kept.
    // Signing out after [filledIn] stops it before its next request.
    async function fillAssets(filledIn = generation) {
      const target = await accountCache();
      if (!target || filledIn !== generation) return;
      const images = new Set();
      for (const href of Array.from(unseenAssets)) {
        if (filledIn !== generation) return;
        unseenAssets.delete(href);
        let style = await target.cache.match(href);
        if (!style) {
          const fetchedIn = generation;
          const response = await fetch(new Request(href, { credentials: 'same-origin' }));
          if (response.status !== 200 || !immutable(response)) continue;
          style = response.clone();
          await storeAsset(target.cache, href, response, fetchedIn);
        }
        if (!href.split('?')[0].endsWith('.css') || readStyles.has(href)) continue;
        readStyles.add(href);
        for (const image of styleImages(await style.text())) images.add(image);
      }
      // Images a stylesheet draws (the close X and other icons are CSS masks) load only when their
      // button first appears; kept now, so a view never opened online still has them offline.
      for (const href of images) {
        if (filledIn !== generation) return;
        if (await target.cache.match(href)) continue;
        const fetchedIn = generation;
        const response = await fetch(new Request(href, { credentials: 'same-origin' }));
        if (response.status === 200 && !noStore(response)) await storeAsset(target.cache, href, response, fetchedIn);
      }
    }

    // Same-origin /static/ images a stylesheet refers to with url(...), as absolute URLs.
    function styleImages(css) {
      const found = [];
      for (const [, , raw] of css.matchAll(STYLE_URL)) {
        const url = new URL(raw, origin);
        if (url.origin === origin && url.pathname.startsWith('/static/')) found.push(url.href);
      }
      return found;
    }

    // The kept pages' covers not yet kept, fetched once while online, top of the page first.
    // Signing out after [filledIn] stops it before its next request.
    async function fillCovers(filledIn = generation) {
      const target = await accountCache();
      if (!target || filledIn !== generation) return;
      const { covers } = await readKeptIndex(target.cache);
      // In place, so a save reads one batch however long the backlog; each cover leaves it when read.
      let read = 0;
      for (const [key, url] of unseenCovers) {
        if (read === MAX_COVER_FILLS || filledIn !== generation) break;
        read += 1;
        unseenCovers.delete(key);
        if (covers.has(key)) continue;
        const fetchedIn = coverGeneration;
        const response = await fetch(new Request(url, { credentials: 'same-origin' }));
        if (response.status === 200 && !noStore(response)) await keepCover(key, response, fetchedIn);
      }
    }

    // ----- Library data (gallery pages, artist views, Home, album details) -----

    // One key per answer: the address with its parameters in order.
    function dataKey(url) {
      const params = Array.from(url.searchParams).sort(([a, x], [b, y]) => (a === b ? x.localeCompare(y) : a.localeCompare(b)));
      return `${url.pathname}?${new URLSearchParams(params)}`;
    }

    // An album without a reference is asked for by its paths: those never name a kept entry either.
    const keepsData = url => DATA_PATHS.has(url.pathname)
      && !UNKEPT_DATA_PARAMS.some(name => url.searchParams.has(name))
      && !Array.from(url.searchParams.values()).some(namesFilePath);

    // The gallery [url] belongs to, without what places a page in it or names an artist.
    function galleryBase(url) {
      const base = new URL(url.href);
      for (const name of [...GALLERY_PAGE_PARAMS, ...ARTIST_VIEW_PARAMS]) base.searchParams.delete(name);
      return dataKey(base);
    }

    // A page of the unfiltered gallery: one place in it, named by a cursor or an artist.
    function galleryPlace(url) {
      if (url.pathname !== '/view-data' || url.searchParams.get('surface') !== 'albums') return null;
      if (url.searchParams.has('artist') || !url.searchParams.has('gallery_page_size')) return null;
      return {
        base: galleryBase(url),
        cursor: readCursor(url.searchParams.get('gallery_cursor')),
        previous: url.searchParams.get('gallery_page_direction') === 'previous',
        artist: (url.searchParams.get('gallery_anchor_artist') || '').trim(),
      };
    }

    // The server's gallery cursor: [1, revision, offset] as unpadded URL-safe base64 JSON.
    function readCursor(cursor) {
      if (!cursor) return null;
      try {
        const [version, revision, offset] = JSON.parse(atob(cursor.replaceAll('-', '+').replaceAll('_', '/')));
        return version === 1 && Number.isInteger(offset) ? { revision, offset } : null;
      } catch (_error) {
        return null;
      }
    }

    const writeCursor = (revision, offset) => btoa(`[1, ${JSON.stringify(revision)}, ${offset}]`)
      .replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');

    // Where a kept gallery page sits: [start, end) in the gallery's albums, its artists, its revision.
    function galleryPageSpan(place, payload) {
      const page = payload?.gallery_page;
      if (!page?.revision || !Array.isArray(payload.artist_groups)) return null;
      const albums = payload.artist_groups.reduce((sum, group) => sum + (group.albums?.length || 0), 0);
      const next = readCursor(page.next_cursor);
      const end = page.has_more ? next?.offset ?? null : null;
      let start = null;
      if (place.cursor && !place.previous) start = place.cursor.offset;
      else if (end !== null) start = end - albums;
      else if (!place.cursor && !place.artist) start = 0;
      return {
        base: place.base,
        revision: page.revision,
        start,
        end,
        size: Number(page.page_size) || 50,
        artists: payload.artist_groups.map(group => String(group.artist || '')),
      };
    }

    // [value] with every value of a [redacted] field replaced by a token, and so every other string
    // equal to one (a track's key is its path): the same token for the same path within one answer,
    // so rows stay distinct and lists still match. Null when any other string still names a file
    // path, also inside a URL, which keeps nothing rather than a path.
    function withoutDataPaths(value, redacted) {
      const tokens = new Map();
      const collect = (node, field) => {
        if (typeof node === 'string') {
          if (node && redacted.has(field) && !tokens.has(node)) tokens.set(node, `offline:${tokens.size + 1}`);
        } else if (Array.isArray(node)) {
          node.forEach(item => collect(item, field));
        } else if (node && typeof node === 'object') {
          for (const [key, item] of Object.entries(node)) collect(item, key);
        }
      };
      collect(value, '');
      let leaked = false;
      const walk = (node, field) => {
        if (typeof node === 'string') {
          if (tokens.has(node)) return tokens.get(node);
          if (namesFilePath(node)) leaked = true;
          return node;
        }
        if (Array.isArray(node)) return node.map(item => walk(item, field));
        if (!node || typeof node !== 'object') return node;
        // A listed field holding an object (not a path or a list of them) is dropped whole.
        if (redacted.has(field)) return null;
        const out = {};
        for (const [key, item] of Object.entries(node)) {
          if (namesFilePath(key)) leaked = true;
          out[key] = walk(item, key);
        }
        return out;
      };
      const result = walk(value, '');
      return leaked ? null : result;
    }

    async function readDataIndex(cache) {
      if (!dataIndex) {
        const reading = cache.match(dataIndexUrl).then(saved => (saved ? saved.json() : null))
          .then(saved => ({ entries: saved?.entries || {} }));
        dataIndex = reading;
        reading.catch(() => {
          if (dataIndex === reading) dataIndex = null;
        });
      }
      return dataIndex;
    }

    const writeDataIndex = (cache, index) => cache.put(dataIndexUrl, new Response(JSON.stringify(index), {
      headers: { 'Content-Type': 'application/json' },
    }));

    // Least recently opened out first, until every limit holds; stale entries go first of all.
    async function evictData(cache, index) {
      const entries = Object.entries(index.entries).sort(([, a], [, b]) => a.seenAt - b.seenAt);
      const totals = { views: 0, albums: 0, bytes: 0 };
      for (const [, entry] of entries) {
        totals[entry.kind === 'album' ? 'albums' : 'views'] += 1;
        totals.bytes += entry.bytes;
      }
      for (const [key, entry] of entries) {
        const kind = entry.kind === 'album' ? 'albums' : 'views';
        if (isFresh(entry) && totals[kind] <= limits[kind] && totals.bytes <= limits.bytes) continue;
        delete index.entries[key];
        totals[kind] -= 1;
        totals.bytes -= entry.bytes;
        await cache.delete(new URL(key, origin).href);
      }
    }

    // [payload] as it may be kept: without file paths and within the entry limit; null otherwise.
    function keepable(payload, redacted) {
      const kept = withoutDataPaths(payload, redacted);
      if (!kept || kept.ok === false) return null;
      const body = JSON.stringify(kept);
      const bytes = new TextEncoder().encode(body).byteLength;
      return bytes > limits.entryBytes ? null : { kept, body, bytes };
    }

    // Writes [prepared] under [key] with its index [entry], then holds the data to its limits.
    // Runs in its turn (exclusive), with [cache] the account's copy.
    async function storeData(cache, key, prepared, entry) {
      const index = await readDataIndex(cache);
      await cache.put(new URL(key, origin).href, new Response(prepared.body, { headers: { 'Content-Type': 'application/json' } }));
      index.entries[key] = { ...entry, bytes: prepared.bytes, savedAt: now(), seenAt: now() };
      await evictData(cache, index);
      await writeDataIndex(cache, index);
    }

    // Keeps a data answer the server marked as a copy for an account, without its file paths.
    async function keepData(url, response, fetchedIn, event) {
      const account = response.headers.get(COPY_HEADER);
      const redacted = new Set((response.headers.get(REDACT_HEADER) || '').split(',').map(name => name.trim()).filter(Boolean));
      const text = await response.text();
      if (text.length > limits.entryBytes) return;
      const prepared = keepable(JSON.parse(text), redacted);
      if (!prepared) return;
      const place = galleryPlace(url);
      const key = dataKey(url);
      const pending = { account, kept: prepared.kept };
      if (fetchedIn === generation) pendingData.set(key, pending);
      const write = quietly(exclusive(async () => {
        if (fetchedIn !== generation) return;
        let target = await accountCache();
        if (target && target.name !== CACHE_PREFIX + account) {
          await deleteCopies();
          target = null;
        }
        const cache = target ? target.cache : await caches.open(CACHE_PREFIX + account);
        await storeData(cache, key, prepared, {
          kind: url.pathname === '/album-details' ? 'album' : 'view',
          expiresAt: Number(response.headers.get(EXPIRES_HEADER)) || undefined,
          gallery: place ? galleryPageSpan(place, prepared.kept) : null,
        });
      })).then(() => {
        if (pendingData.get(key) === pending) pendingData.delete(key);
      });
      event?.waitUntil?.(write);
    }

    // The first block of the gallery a kept app page shows, from its bootstrap, kept as gallery data
    // so the artists in it open offline like those scrolled to. Its gallery is not named by data
    // parameters (base null), so it stands in for any. Read outside any turn; only storing takes one.
    async function keepInitialGallery({ cache, name, key, html, expiresAt }, fetchedIn) {
      const match = html.match(BOOTSTRAP_PAYLOAD);
      if (!match) return;
      let view;
      try {
        view = JSON.parse(match[1])?.initial_view;
      } catch (_error) {
        return;
      }
      if (!view?.gallery_page || view.selected_artist || !Array.isArray(view.artist_groups)) return;
      const prepared = keepable(view, new Set());
      if (!prepared) return;
      const gallery = galleryPageSpan({ base: null, cursor: null, previous: false, artist: '' }, prepared.kept);
      await quietly(exclusive(async () => {
        if (fetchedIn !== generation || (await accountCache())?.name !== name) return;
        await storeData(cache, `${INITIAL_GALLERY_PATH}?page=${encodeURIComponent(key)}`, prepared, { kind: 'view', expiresAt, gallery });
      }));
    }

    // Data the server never answered within the wait, as a gateway would say it, marked as the
    // worker's own verdict so the page needs no second confirmation (isDeviceCopyGiveUp).
    const unansweredData = () => new Response(JSON.stringify({ ok: false, error: 'Album Haven cannot be reached' }), {
      status: 504, headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', [COPY_HEADER]: 'unanswered' },
    });

    // A kept answer as the page reads it, marked as coming from the copy.
    const dataAnswer = payload => new Response(JSON.stringify(payload), {
      headers: { 'Content-Type': 'application/json', [COPY_HEADER]: 'cache' },
    });

    // The kept gallery page just before [entry], as a cursor the page can ask for next; without
    // one, the page's own link (or none when its place is unknown).
    function previousLink(index, entry, page) {
      const { gallery } = entry;
      if (gallery.start === 0) return { previous_cursor: null, has_previous: false };
      if (gallery.start === null) return { previous_cursor: page.previous_cursor || null, has_previous: Boolean(page.has_previous) };
      const before = Object.values(index.entries).find(other => isFresh(other) && other.gallery
        && other.gallery.base === gallery.base && other.gallery.revision === gallery.revision
        && other.gallery.end === gallery.start && other.gallery.start !== null);
      const offset = before ? before.gallery.start : Math.max(0, gallery.start - gallery.size);
      return { previous_cursor: writeCursor(gallery.revision, offset), has_previous: true };
    }

    // A gallery place never asked for while online, answered from the pages kept around it: a jump
    // to an artist whose albums were scrolled past, or the page before or after a kept one.
    async function keptGalleryPlace(cache, index, place) {
      const pages = Object.entries(index.entries)
        .filter(([, entry]) => isFresh(entry) && entry.gallery?.base === place.base)
        .sort(([, a], [, b]) => b.savedAt - a.savedAt);
      let found = null;
      if (place.cursor) {
        found = pages.find(([, entry]) => entry.gallery.revision === place.cursor.revision
          && entry.gallery.start === place.cursor.offset);
      } else if (place.artist) {
        const wanted = place.artist.toLocaleLowerCase();
        found = pages.find(([, entry]) => entry.gallery.artists.includes(place.artist))
          || pages.find(([, entry]) => entry.gallery.artists.some(artist => artist.toLocaleLowerCase() === wanted));
      }
      if (!found) return null;
      const [key, entry] = found;
      const kept = await cache.match(new URL(key, origin).href);
      if (!kept) return null;
      const payload = await kept.json();
      const page = { ...payload.gallery_page, ...previousLink(index, entry, payload.gallery_page) };
      if (place.artist) {
        Object.assign(page, { anchor_artist: place.artist, anchor_group_artist: String(artistGroup(payload, place.artist).artist) });
      }
      return { key, payload: { ...payload, gallery_page: page } };
    }

    // An artist's own view, asked for from the tree or a card, in the gallery it belongs to.
    function artistPlace(url) {
      if (url.pathname !== '/view-data' || url.searchParams.get('surface') !== 'albums') return null;
      const artist = (url.searchParams.get('artist') || '').trim();
      if (!artist || NARROWING_PARAMS.some(name => url.searchParams.has(name))) return null;
      return { base: galleryBase(url), artist };
    }

    // The group of [artist] in a kept gallery answer: the exact name first, then ignoring case.
    function artistGroup(payload, artist) {
      const groups = Array.isArray(payload?.artist_groups) ? payload.artist_groups : [];
      const wanted = artist.toLocaleLowerCase();
      return groups.find(group => String(group.artist || '') === artist)
        || groups.find(group => String(group.artist || '').toLocaleLowerCase() === wanted) || null;
    }

    // An artist view never opened online, made from the newest kept gallery page that shows the
    // artist's albums: those albums alone, as the artist's own view, with nothing else made up
    // (no family, no tracks outside albums).
    async function keptArtistView(cache, index, place) {
      const wanted = place.artist.toLocaleLowerCase();
      // This gallery's pages first, then the first block of a kept app page, then any other gallery.
      const rank = entry => (entry.gallery.base === place.base ? 0 : entry.gallery.base === null ? 1 : 2);
      const pages = Object.entries(index.entries)
        .filter(([, entry]) => isFresh(entry) && entry.gallery
          && entry.gallery.artists.some(artist => artist.toLocaleLowerCase() === wanted))
        .sort(([, a], [, b]) => rank(a) - rank(b) || b.savedAt - a.savedAt);
      for (const [key] of pages) {
        const kept = await cache.match(new URL(key, origin).href);
        if (!kept) continue;
        const { gallery_page: _page, ...view } = await kept.json();
        const group = artistGroup(view, place.artist);
        if (!group) continue;
        return {
          key,
          payload: {
            ...view,
            selected_artist: String(group.artist),
            all_artists_active: false,
            artist_groups: [group],
            primary_artist_groups: [group],
            family_artist_groups: [],
            related_filter_base_primary_groups: [group],
            related_filter_base_family_groups: [],
            related_artists: [],
            artist_family_filters: [],
            artist_page: null,
            artist_count: 1,
            album_count: (group.albums || []).length,
            non_album_tracks: [],
            library_non_album_tracks: [],
            non_album_tracks_deferred: false,
            payload_tier: 'gallery_summary',
          },
        };
      }
      return null;
    }

    // The kept answer for [url], or one made from kept gallery pages; null when nothing was kept.
    async function keptData(url) {
      const target = await accountCache();
      const key = dataKey(url);
      const pending = pendingData.get(key);
      if (pending && (!target || target.name === CACHE_PREFIX + pending.account)) return dataAnswer(pending.kept);
      if (!target) return null;
      const index = await readDataIndex(target.cache);
      let answer = null;
      if (isFresh(index.entries[key])) {
        const kept = await target.cache.match(new URL(key, origin).href);
        if (kept) answer = { key, payload: await kept.json() };
      }
      const place = answer ? null : galleryPlace(url);
      if (place && (place.cursor || place.artist)) answer = await keptGalleryPlace(target.cache, index, place);
      const artist = answer ? null : artistPlace(url);
      if (artist) answer = await keptArtistView(target.cache, index, artist);
      if (!answer) return null;
      // Opened again: the last to go. Recorded in turn, never awaited, and never after a forget.
      const readIn = generation;
      void quietly(exclusive(async () => {
        const entry = index.entries[answer.key];
        if (!entry || readIn !== generation) return;
        entry.seenAt = now();
        await writeDataIndex(target.cache, index);
      }));
      return dataAnswer(answer.payload);
    }

    // Whether the server answers at all, asked of the account check within [limitMs]: 'reachable'
    // for any answer of its own; 'down' for a network error or a gateway failure; 'silent' for no
    // answer in time, which counts as unavailable only once a request has had none for noAnswerMs.
    async function serverReachable(limitMs = checkMs) {
      const controller = new AbortController();
      let timer;
      // The limit ends the check even where a held request ignores its abort.
      const limit = new Promise((_resolve, reject) => {
        timer = setTimeout(() => {
          controller.abort();
          reject(new DOMException('No answer in time', 'AbortError'));
        }, limitMs);
      });
      try {
        const response = await Promise.race([fetch(new Request(new URL('/app-copy/account', origin).href, {
          credentials: 'same-origin', cache: 'no-store', redirect: 'manual', signal: controller.signal,
        })), limit]);
        return gatewayFailure(response) ? 'down' : 'reachable';
      } catch (_error) {
        return controller.signal.aborted ? 'silent' : 'down';
      } finally {
        clearTimeout(timer);
      }
    }

    // Library data, server first: an answer the server marks is kept as it passes. The copy answers
    // only when the server cannot be reached (a network error, a gateway failure, or no answer found
    // unreachable by answeredOrUnreachable, at once once the server is known unavailable). A server
    // that answers its check is waited for. Anything never kept fails as it would have, or answers
    // 504 when the server was found unreachable.
    async function data(request, event) {
      const url = new URL(request.url);
      if (!keepsData(url)) return fetch(request);
      const headers = new Headers(request.headers);
      headers.set(COPY_HEADER, '1');
      const fetchedIn = generation;
      // Past the browser's HTTP cache, like the page: it would store the answer with its file paths.
      const arrived = fetch(new Request(request, { headers, cache: 'no-store' })).then(heardFrom).then((response) => {
        if (response.status === 200 && response.headers.get(COPY_HEADER)) {
          const copy = response.clone();
          later(event, () => keepData(url, copy, fetchedIn, event));
          later(event, () => serverBuild(response.headers.get(VERSION_HEADER) || ''));
        }
        return response;
      });
      const settled = arrived.then(response => ({ response }), error => ({ error }));
      const started = Date.now();
      // Kept data with the worker's verdict that the server is unavailable.
      const keptUnavailable = async () => {
        const kept = await keptData(url);
        kept?.headers.set(SERVER_VERDICT_HEADER, 'unavailable');
        return kept;
      };
      // A page that already knows the server is unreachable scrolls its kept gallery page by page,
      // each page at once; the request still goes on, and its answer is kept if one comes.
      const pageKnowsUnreachable = request.headers.get(PAGE_UNREACHABLE_HEADER) === '1';
      if (pageKnowsUnreachable) {
        const kept = await keptUnavailable();
        if (kept) return kept;
      }
      const known = pageKnowsUnreachable || (unreachableAt && now() - unreachableAt < UNREACHABLE_KNOWN_MS);
      // Instant return for data already kept: silent for keptWaitMs and a quick check, it opens from the device.
      if (!known) {
        let timer;
        const early = await Promise.race([
          settled,
          new Promise((resolve) => { timer = setTimeout(() => resolve(NO_ANSWER), Math.min(keptWaitMs, noAnswerMs - checkMs)); }),
        ]);
        clearTimeout(timer);
        const kept = early === NO_ANSWER ? await keptData(url) : null;
        if (kept) {
          const checked = await Promise.race([settled, serverReachable(keptCheckMs)]);
          // A check that fails to connect is the verdict already; one with no answer yet is not.
          if (checked === 'down') {
            foundUnreachable();
            kept.headers.set(SERVER_VERDICT_HEADER, 'unavailable');
          }
          if (checked === 'down' || checked === 'silent') return kept;
        }
      }
      const progress = {};
      const outcome = await answeredOrUnreachable(settled, known ? 0 : noAnswerMs - (Date.now() - started), progress);
      // Unreachable: kept data, or, never kept, give up now. Giving up answers a gateway's 504 and
      // never rejects: the page's fetch (session-csrf-fetch.js) repeats a rejected read, which
      // would wait the whole time again. So does an error after a check was sent.
      if (outcome === NO_ANSWER) return (await keptUnavailable()) || unansweredData();
      if (progress.checked && outcome.error && outcome.error?.name !== 'AbortError' && !request.signal?.aborted) {
        return (await keptUnavailable()) || unansweredData();
      }
      if (outcome.error) {
        if (outcome.error?.name === 'AbortError' || request.signal?.aborted) throw outcome.error;
        await keptSoFar(dataKey(url));
        const kept = await keptUnavailable();
        if (kept) return kept;
        throw outcome.error;
      }
      // A gateway failure falls back to kept data; never kept, it is passed on for the page to
      // confirm with its own health checks (pending-projection-fetch.js).
      if (gatewayFailure(outcome.response)) return (await keptUnavailable()) || outcome.response;
      return outcome.response;
    }

    // Which handler answers [request]; null leaves it to the network untouched.
    function route(request) {
      const url = new URL(request.url);
      if (url.origin !== origin) return null;
      if (request.method === 'POST' && SIGN_IN_POSTS.has(url.pathname)) return 'forget';
      if (request.method !== 'GET') return null;
      if (request.mode === 'navigate') {
        if (isAppPage(url)) return comesPastWorker(url) ? null : 'page';
        return SIGN_IN_PAGES.test(url.pathname) ? 'forget' : null;
      }
      if (url.pathname.startsWith('/static/')) return url.searchParams.has('v') ? 'versioned-asset' : 'asset';
      if (DATA_PATHS.has(url.pathname)) return 'data';
      const size = url.searchParams.get('size');
      return COVER_PATH.test(url.pathname) && (size === null || COVER_SIZE.test(size)) ? 'cover' : null;
    }

    const handlers = {
      page: navigate, 'versioned-asset': versionedAsset, asset, cover, data, forget,
    };
    const handle = (name, request, event) => handlers[name](request, event);

    // A save reads its answer to the end (unread, a no-store one never finishes), then waits for the
    // copy to be updated from it.
    async function savePage(url, page) {
      await (await fetchPage(url, page)).arrayBuffer();
      await page.kept;
    }

    // The page asks to keep its current view, to forget every copy or the covers it saved anew, or
    // whether a copy exists. This worker asks itself to settle the pages kept before it.
    async function message(data) {
      if (data?.type === 'forget') await forget();
      if (data?.type === 'covers-saved') await forgetCovers(data.references);
      if (data?.type === 'settle-pages') await settleEarlierPages();
      if (data?.type === 'save') {
        const url = new URL(String(data.url || ''), origin);
        if (url.origin === origin && isAppPage(url)) {
          // Signing out during the save ends it: nothing more is fetched or written for it.
          const savedIn = generation;
          try {
            const page = { running: false };
            await savePage(url, page);
            if (savedIn !== generation) return { stored: await hasFreshCopy() };
            // A full restart opens Home, so "a copy exists" must cover it too.
            const target = await accountCache();
            if (pageKey(url) !== '/' && !(target && isFresh((await readMeta(target.cache)).pages['/']))) {
              await savePage(new URL('/', origin), { running: false, beside: true });
            }
            await fillAssets(savedIn);
            await fillCovers(savedIn);
          } catch (_error) {
            // Offline: the copy kept before stays as it is.
          }
        }
      }
      return { stored: await hasFreshCopy() };
    }

    // Chrome's static routing: busy requests the copy never keeps go to the network without waking
    // the worker. Browsers without it dispatch them here, where they pass through untouched.
    async function install(event) {
      if (typeof event.addRoutes !== 'function') return;
      await quietly(event.addRoutes({
        condition: { or: NETWORK_PATHS.map(pathname => ({ urlPattern: { pathname } })) },
        source: 'network',
      }));
    }

    // Copies kept by earlier versions of the worker are never shown, so they go now. True when one
    // went: the pages open then have none until they save.
    async function activate() {
      const names = (await caches.keys()).filter(key => key.startsWith(COPY_FAMILY) && !key.startsWith(CACHE_PREFIX));
      await Promise.all(names.map(name => caches.delete(name)));
      return names.length > 0;
    }

    return {
      route, handle, message, install, activate,
    };
  }

  const exported = {
    createAppCopyWorker, CACHE_PREFIX, COPY_HEADER, VERSION_HEADER, EXPIRES_HEADER, MAX_COPY_AGE_MS,
  };
  if (typeof module === 'object' && module.exports) module.exports = exported;

  if (root.registration && typeof root.addEventListener === 'function') {
    const mode = new URL(root.location.href).searchParams.get('mode') === 'web' ? 'web' : 'app';
    const worker = createAppCopyWorker({
      caches: root.caches, fetch: root.fetch.bind(root), origin: root.location.origin, mode, clients: root.clients,
    });
    root.addEventListener('install', event => event.waitUntil(worker.install(event).then(() => root.skipWaiting())));
    // After a new format, the open app pages save as their own saves do; within one, the pages kept so far
    // are settled. Each is a message to this worker: activation holds every request, and this work must not.
    root.addEventListener('activate', event => event.waitUntil(worker.activate().then(async (replaced) => {
      await root.clients.claim();
      if (!replaced) {
        root.registration.active?.postMessage({ type: 'settle-pages' });
        return;
      }
      const open = (await root.clients.matchAll({ type: 'window' })).map(client => client.url)
        .filter(url => isAppPage(new URL(url)));
      for (const url of Array.from(new Set(open)).slice(0, MAX_PAGES)) {
        root.registration.active?.postMessage({ type: 'save', url });
      }
    })));
    root.addEventListener('fetch', (event) => {
      const name = worker.route(event.request);
      // Sign-in and sign-out requests go on unchanged; only the copy goes, at once.
      if (name === 'forget') event.waitUntil(worker.handle(name, event.request, event));
      else if (name) event.respondWith(worker.handle(name, event.request, event));
    });
    root.addEventListener('message', (event) => {
      const port = event.ports?.[0];
      event.waitUntil(worker.message(event.data).then(
        reply => port?.postMessage(reply),
        () => port?.postMessage({ stored: false }),
      ));
    });
  }
}(typeof self === 'object' ? self : globalThis));
