// Owner (2026-11-22): cards change at the Save click, before anything is written. Whether a save folds a
// copy into another album is the server's one rule: it is asked when the confirmation opens, shown in
// the save's first render, or as soon as it answers after a fast click. A failed or outdated decision
// keeps that copy's card and says so; it never waits for the save to finish to change the other cards,
// and the copy folds at once when the save completes (owner, 2026-11-29).
const SAVE_FOLD_STORAGE_KEY = 'albumHaven.savingTagEdits';
const SAVE_FOLD_FIELDS = ['album', 'album_artist', 'artist', 'year', 'edition', 'title', 'track_number', 'disc_number'];
const SAVE_FOLD_REQUEST_TIMEOUT_MS = 4000;
// Longer than any save is waited for; a page closed mid-save leaves nothing behind for longer.
const SAVE_FOLD_PENDING_MS = 120000;
// Owner (2026-12-04): the device keeps at most this many saves in progress; past it the oldest goes first.
const SAVE_FOLD_MAX_SAVES = 200;
const SAVE_FOLD_UNCHECKED = 'The fold couldn’t be checked, so that copy keeps its card for now.';

const saveFoldDecisions = (() => {
  let asked = null;
  let saves = readSaves();
  let showing = false;
  // Finished saves whose fold the library may not show yet: its view right after the commit can still
  // list the copy as its own card. Kept in this page only, until a view holds the fold itself.
  let settling = [];
  // The view the saves were last laid over: a render of the same view finds nothing new to lay.
  let shownView = null;

  function readSaves() {
    try {
      const stored = JSON.parse(getLocalStorageItem(SAVE_FOLD_STORAGE_KEY, '[]') || '[]');
      return Array.isArray(stored)
        ? stored.filter((save) => save?.album && save?.updates && Date.now() - Number(save.at) < SAVE_FOLD_PENDING_MS)
        : [];
    } catch (_error) {
      return [];
    }
  }

  function storeSaves() {
    const kept = [...saves].sort((left, right) => Number(left.at) - Number(right.at)).slice(-SAVE_FOLD_MAX_SAVES);
    setLocalStorageItem(SAVE_FOLD_STORAGE_KEY, JSON.stringify(kept.map(({ own, ...save }) => save)));
  }

  function knownRevision() {
    return Number(state.status?.inventory_mutation_revision) || 0;
  }

  function ask(updates) {
    if (!Object.values(updates || {}).some((values) => SAVE_FOLD_FIELDS.some((field) => field in (values || {})))) {
      asked = null;
      return null;
    }
    const question = { key: JSON.stringify(updates), revision: knownRevision(), decision: undefined };
    question.answer = fetch('/utilities/tag-editor/fold-decision', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ updates }),
      ...(typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function'
        ? { signal: AbortSignal.timeout(SAVE_FOLD_REQUEST_TIMEOUT_MS) } : {}),
    }).then(async (response) => {
      const data = await response.json();
      return response.ok && data?.ok === true && Array.isArray(data.albums) ? data : null;
    }).catch(() => null).then((decision) => {
      question.decision = decision;
      return decision;
    });
    asked = question;
    return question;
  }

  // The confirmation's question, if it asked about exactly these updates and this inventory.
  function questionFor(updates) {
    const current = asked && asked.key === JSON.stringify(updates) && asked.revision >= knownRevision();
    const question = current ? asked : ask(updates);
    asked = null;
    return question;
  }

  // A card is an album when it has the album's key, or when every track it lists is one of the album's.
  function albumMatcher(key, paths) {
    const keyText = String(key || '');
    const albumPaths = new Set(paths || []);
    return (card, cardPaths) => (Boolean(keyText) && String(card?.key || '') === keyText)
      || (cardPaths().length > 0 && cardPaths().every((path) => albumPaths.has(path)));
  }

  // Each card's track paths are read at most once per scan.
  function cardPathsReader(card) {
    let paths = null;
    return () => (paths ||= Array.from(getAlbumTrackPaths(card)));
  }

  function foldMatchers(decision) {
    const folds = decision.albums.filter((album) => album.folds_into);
    return folds.map((album) => ({
      target: albumMatcher(album.folds_into_key, album.folds_into),
      copy: albumMatcher(album.album_key, album.track_paths),
    }));
  }

  function showFolds(decision) {
    const folds = foldMatchers(decision);
    const unfolds = decision.albums.filter((album) => album.card);
    if (!folds.length && !unfolds.length) return false;
    const unfoldTargets = unfolds.map((album) => albumMatcher(album.was_folded_into_key, album.was_folded_into));
    const owns = (card, paths) => folds.some((fold) => fold.target(card, paths));
    const owned = (card, paths) => unfoldTargets.some((matches) => matches(card, paths));
    const isFolded = (card, paths) => !owns(card, paths) && folds.some((fold) => fold.copy(card, paths));
    const removed = new Set();
    let changed = false;
    const patch = {};
    for (const field of ['artist_groups', 'primary_artist_groups', 'family_artist_groups']) {
      if (!Array.isArray(state.view[field])) continue;
      patch[field] = state.view[field].map((group) => ({
        ...group,
        albums: (group.albums || []).flatMap((card) => {
          const paths = cardPathsReader(card);
          if (isFolded(card, paths)) {
            removed.add(String(card.key || card.name));
            changed = true;
            return [];
          }
          const marked = owns(card, paths) ? true : (owned(card, paths) ? false : null);
          if (marked === null || (card.has_duplicate_files === true) === marked) return [card];
          changed = true;
          return [{ ...card, has_duplicate_files: marked }];
        }),
      })).filter((group) => group.albums.length);
    }
    if (changed) {
      mergeViewPayload({
        ...patch,
        ...(removed.size ? { album_count: Math.max(0, Number(state.view.album_count || 0) - removed.size) } : {}),
      }, { trackSidebarReveal: false });
      synchronizeCurrentViewAlbumIndex();
    }
    const visible = collectVisibleAlbumsUnique().map((card) => [card, cardPathsReader(card)]);
    const appearing = unfolds
      .filter((album) => {
        const matches = albumMatcher(album.album_key, album.track_paths);
        return !visible.some(([card, paths]) => matches(card, paths));
      })
      .map((album) => album.card);
    if (appearing.length) applyUpdatedAlbumsToCurrentView(appearing, { skipRender: true });
    return changed || appearing.length > 0;
  }

  function listsFoldedCopy(decision) {
    const folds = foldMatchers(decision);
    return ['artist_groups', 'primary_artist_groups', 'family_artist_groups'].some((field) => (
      (Array.isArray(state.view[field]) ? state.view[field] : []).some((group) => (group.albums || []).some((card) => {
        const paths = cardPathsReader(card);
        return folds.some((fold) => !fold.target(card, paths) && fold.copy(card, paths));
      }))
    ));
  }

  // A view read while the save is being written still holds the album as it was. After a partial move
  // the source keeps its name, so only an edited track still in it means the view holds it as it was.
  function showEdit(save) {
    if (!Object.values(save.updates).some((values) => 'album' in values || 'album_artist' in values)) return false;
    const edited = new Set(Object.keys(save.updates));
    const unedited = collectVisibleAlbumsUnique().some((card) => {
      if (String(card.key || '') !== String(save.album.key || '')
        || String(card.name || '') !== String(save.album.name || '')
        || String(card.album_artist || '') !== String(save.album.album_artist || '')) return false;
      const paths = Array.from(getAlbumTrackPaths(card));
      if (paths.length) return paths.some((path) => edited.has(path));
      // A card without paths can only tell when the whole album was edited.
      return Array.from(getAlbumTrackPaths(save.album)).every((path) => edited.has(path));
    });
    if (!unedited) return false;
    applyUpdatedAlbumsToCurrentView(buildOptimisticUpdatedAlbumsFromEdits(save.album, save.updates), {
      skipRender: true, originalAlbum: save.album, tagEdits: save.updates,
    });
    return true;
  }

  function show() {
    // Another page's save is over once the library moves past it; that page may have closed before saying so.
    saves = saves.filter((save) => save.own || !save.revision || knownRevision() <= save.revision);
    settling = settling.filter((save) => Date.now() - save.at < SAVE_FOLD_PENDING_MS);
    if (showing || (!saves.length && !settling.length) || state.view === shownView) return false;
    showing = true;
    try {
      const changedSaves = saves.reduce((changed, save) => {
        const edited = showEdit(save);
        const folded = save.decision ? showFolds(save.decision) : false;
        return changed || edited || folded;
      }, false);
      let changedSettled = false;
      settling = settling.filter((save) => {
        // A view this page did not patch that already leaves the copy out holds the fold itself.
        if (state.view !== save.patchedView && !listsFoldedCopy(save.decision)) return false;
        changedSettled = showFolds(save.decision) || changedSettled;
        save.patchedView = state.view;
        return true;
      });
      return changedSaves || changedSettled;
    } finally {
      showing = false;
      shownView = state.view;
    }
  }

  return {
    prepare(updates) {
      ask(updates);
    },
    // Called in the click, before its first render. `stillOwns` says the view is still this save's.
    start({ album, updates, stillOwns, render }) {
      const question = questionFor(updates);
      const save = {
        id: `${Date.now()}:${Math.random()}`, own: true, at: Date.now(),
        album, updates, revision: knownRevision(), decision: question?.decision || null,
      };
      saves.push(save);
      storeSaves();
      shownView = null;
      let failed = false;
      const shown = {
        fail() {
          failed = true;
          shown.finish();
        },
        // Owner (2026-11-29, "Fold immediately"): a save whose decision failed or was outdated folds its copy
        // at once from its own answer's committed folds. True when that changed the cards.
        finish(committedFolds = null) {
          if (!saves.includes(save)) return false;
          saves = saves.filter((item) => item !== save);
          storeSaves();
          shownView = null;
          let folded = false;
          if (!failed && !save.decision && Array.isArray(committedFolds?.albums) && committedFolds.albums.length) {
            save.decision = { albums: committedFolds.albums };
            folded = stillOwns() && showFolds(save.decision);
            // This page folded this view: a render of it is not the library holding the fold.
            if (folded) save.patchedView = state.view;
          }
          if (!failed && save.decision) settling.push(save);
          return folded;
        },
        // The save's own answer lists a folded copy as an album: its card must not come back.
        keep() {
          if (save.decision && stillOwns()) showFolds(save.decision);
        },
        // After the click's render. An unchecked fold is its own notice: the save's alert keeps its
        // progress and its result (owner, 2026-12-11).
        follow() {
          if (!question) return;
          void question.answer.then((decision) => {
            if (failed || !stillOwns()) return;
            if (!decision) {
              showToast(SAVE_FOLD_UNCHECKED, 'warning', 8000);
              return;
            }
            if (save.decision === decision) return;
            save.decision = decision;
            storeSaves();
            shownView = null;
            if (showFolds(decision)) render();
          });
        },
      };
      return shown;
    },
    show,
    // Another page started, decided or finished a save.
    readOtherPages() {
      const before = saves;
      const own = before.filter((save) => save.own);
      saves = [...own, ...readSaves().filter((save) => !own.some((item) => item.id === save.id))];
      shownView = null;
      const ended = before.some((save) => !saves.some((item) => item.id === save.id));
      if (ended && typeof refreshCurrentViewAfterBackgroundCompletion === 'function') {
        void refreshCurrentViewAfterBackgroundCompletion();
      } else if (show()) {
        renderView({ preserveScroll: true });
      }
    },
  };
})();

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('storage', (event) => {
    if (event.key === SAVE_FOLD_STORAGE_KEY) saveFoldDecisions.readOtherPages();
  });
}
