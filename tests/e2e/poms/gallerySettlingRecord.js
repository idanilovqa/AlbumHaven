// What moves the phone gallery when a pinch hands over to the settled grid, kept only when the case fails.
// While it runs it notes style changes, scroll events and the grid's own events, and never asks the page for a
// layout. Heights and positions are read once, after the failure.
const KEPT_ENTRIES = 600;

export async function recordGallerySettling(scrollLocator) {
  // parity-check: allow-read-only-measurement-evaluate -- passive observers of the gallery's own styles and scroll events
  const record = await scrollLocator.evaluateHandle((scroll, kept) => {
    const notes = { entries: [], dropped: 0, sequence: 0 };
    const grid = scroll.querySelector('#artist-groups');
    const spacer = scroll.querySelector('#albums-spacer-top');
    const note = (kind, details) => {
      if (notes.entries.length >= kept) {
        notes.entries.shift();
        notes.dropped += 1;
      }
      notes.entries.push({ atMs: performance.now(), kind, details });
    };
    const noteGridEvents = () => {
      for (const event of globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__?.events || []) {
        if (event.sequence <= notes.sequence) continue;
        notes.sequence = event.sequence;
        note('grid', event);
      }
    };
    const styles = new MutationObserver(() => {
      noteGridEvents();
      note('style', { translate: grid.style.translate, preview: grid.hasAttribute('data-mobile-pinch-preview'),
        topSpacer: spacer.style.height });
    });
    for (const node of [grid, spacer]) styles.observe(node, { attributes: true, attributeFilter: ['style', 'data-mobile-pinch-preview'] });
    const onScroll = () => {
      noteGridEvents();
      note('scroll', { scrollTop: scroll.scrollTop, translate: grid.style.translate });
    };
    scroll.addEventListener('scroll', onScroll, { passive: true });
    return { notes, noteGridEvents, scroll, grid, spacer,
      stop: () => { styles.disconnect(); scroll.removeEventListener('scroll', onScroll); } };
  }, KEPT_ENTRIES);

  // parity-check: allow-read-only-measurement-evaluate -- after a failure only: the record, and each mounted row as calculated and as drawn
  const read = () => record.evaluate(({ notes, noteGridEvents, scroll, grid, spacer }) => {
    noteGridEvents();
    const round = (value) => (Number.isFinite(value) ? Math.round(value * 1e4) / 1e4 : null);
    const origin = spacer.getBoundingClientRect().top;
    const sections = [...grid.children].map((node) => {
      const rows = [...node.querySelectorAll('.album-row[data-section-key][data-block-index]')];
      const model = virtualGrid.sectionByKey.get(rows[0]?.dataset.sectionKey);
      return {
        index: model?.layoutIndex ?? null,
        calculatedTop: round(model?.top),
        drawnTop: round(node.getBoundingClientRect().top - origin),
        rows: rows.map((row) => {
          const box = row.getBoundingClientRect();
          const index = Number(row.dataset.blockIndex);
          return {
            index,
            calculatedTop: round(model && model.top + virtualGrid.sectionHeaderHeight + model.blockOffsets[index]),
            drawnTop: round(box.top - origin),
            calculatedHeight: round(model?.blockHeights[index]),
            drawnHeight: round(box.height),
            measured: Boolean(model?.measuredBlockKeys?.[index]),
          };
        }),
      };
    });
    const kept = ({ sequence, type, epoch, scrollTop, from, phaseBefore, phaseAfter, offsetTop, capturedScrollTop, caller,
      topSpacerHeight, force, rowMeasurements }) => ({ sequence, type, eventAtMs: round(epoch - performance.timeOrigin),
      scrollTop, from, phaseBefore, phaseAfter, offsetTop, capturedScrollTop, caller, topSpacerHeight, force,
      changedRows: rowMeasurements?.filter(row => !row.skipped && row.modeledHeight !== row.measuredHeight)
        .map(({ blockIndex, modeledHeight, measuredHeight }) => ({ blockIndex, modeledHeight, measuredHeight })) });
    return {
      atMs: round(performance.now()),
      scrollTop: scroll.scrollTop,
      galleryTop: round(scroll.getBoundingClientRect().top),
      translate: grid.style.translate,
      remainder: round(virtualGrid._scrollAnchorVisualPhase),
      columns: virtualGrid.columns,
      droppedEntries: notes.dropped,
      sections,
      entries: notes.entries.map(({ atMs, kind, details }) => ({
        atMs: round(atMs), kind, ...(kind === 'grid' ? kept(details) : details),
      })),
    };
  });

  return {
    /** Runs [check]; when it fails, attaches the record and lets the failure stand. */
    async keepIfFailed(testInfo, check) {
      try {
        await check();
      } catch (error) {
        const body = await read().then(value => JSON.stringify(value, null, 1),
          problem => `The record could not be read: ${problem?.name}`);
        await testInfo.attach('pinch-settling.json', { body, contentType: 'application/json' });
        throw error;
      }
      // parity-check: allow-read-only-measurement-evaluate -- ends the passive observers
      await record.evaluate(({ stop }) => stop());
      await record.dispose();
    },
  };
}
