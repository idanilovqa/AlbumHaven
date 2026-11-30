// Read-only measurement of the Loose Tracks surfaces: a per-frame recorder (requestAnimationFrame plus a
// MutationObserver, so a state that lasts one frame or one DOM change is still recorded). Selectors come from
// the ArtistPageSettings POM; nothing here clicks or changes the page.

/**
 * Starts recording every frame and every DOM change until `finish` is called. Each sample reads:
 * - `item`: the artist-scoped "Non-album tracks" option when visible ({ disabled, ariaDisabled, dot }), else null;
 * - `libraryWide`: every visible library-wide Loose Tracks button ({ disabled, dot });
 * - `looseTracksOpen`: the Loose Tracks page is shown;
 * - `nothingFound`: the library loader's "Nothing found" is the topmost thing at its title (what a viewer sees);
 * - `preparationNote`, `subtitle`, `rows`, `emptyState`: the visible Loose Tracks build note, header count, rows
 *   and empty-state text.
 */
export async function startLooseTracksFrameRecording(page, selectors) {
  // parity-check: allow-read-only-measurement-evaluate -- a read-only frame and mutation recorder of visible state
  return page.evaluateHandle((sel) => {
    const samples = [];
    let stopped = false;
    const shown = (node) => Boolean(node && node.checkVisibility?.({ visibilityProperty: true, opacityProperty: false }));
    const read = (source) => {
      const option = document.querySelector(sel.nonAlbumOption);
      const loader = document.querySelector(sel.loader);
      const title = document.querySelector(sel.loaderTitle);
      let nothingFound = false;
      if (shown(loader) && shown(title) && title.textContent.trim() === 'Nothing found') {
        const box = title.getBoundingClientRect();
        const top = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
        nothingFound = Boolean(top && loader.contains(top));
      }
      const overlay = document.querySelector(sel.looseTracksPage);
      samples.push({
        source,
        at: performance.now(),
        item: shown(option) ? {
          disabled: option.disabled,
          ariaDisabled: option.getAttribute('aria-disabled'),
          dot: option.dataset.searchMatch === 'true',
        } : null,
        libraryWide: [...document.querySelectorAll(sel.libraryWideButtons)].filter(shown).map((button) => ({
          disabled: button.disabled, dot: button.dataset.searchMatch === 'true',
        })),
        looseTracksOpen: Boolean(overlay && !overlay.hidden && shown(overlay)),
        nothingFound,
        preparationNote: [...document.querySelectorAll(sel.preparationNote)].filter(shown)
          .map((node) => node.textContent.trim()).join(' | '),
        subtitle: shown(document.querySelector(sel.subtitle)) ? document.querySelector(sel.subtitle).textContent.trim() : '',
        rows: [...document.querySelectorAll(sel.rows)].filter(shown).length,
        emptyState: [...document.querySelectorAll(sel.emptyState)].filter(shown)
          .map((node) => node.textContent.trim()).join(' | '),
      });
    };
    const observer = new MutationObserver(() => read('mutation'));
    observer.observe(document.documentElement, { subtree: true, childList: true, attributes: true, characterData: true });
    const frame = () => {
      if (stopped) return;
      read('frame');
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
    return { finish: () => { stopped = true; observer.disconnect(); read('final'); return samples; } };
  }, selectors);
}

export async function finishLooseTracksFrameRecording(recording) {
  // parity-check: allow-read-only-measurement-evaluate -- stop the read-only recorder and return its samples
  const samples = await recording.evaluate((handle) => handle.finish());
  await recording.dispose();
  return samples;
}
