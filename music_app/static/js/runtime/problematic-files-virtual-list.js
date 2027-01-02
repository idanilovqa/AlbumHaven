(function registerProblematicFilesVirtualList(global) {
  const DEFAULT_ROW_STRIDE = 68;
  const DEFAULT_OVERSCAN = 6;
  const savedOffsets = new WeakMap();
  // A held list shown at its end (see spaceRows): its first child takes the room its other ones leave.
  const HELD_AT_END = { display: 'grid', gridTemplate: 'minmax(0, 1fr) / minmax(0, 1fr)', gridAutoRows: 'max-content', alignContent: 'end' };
  const NOT_AT_END = { display: '', gridTemplate: '', gridAutoRows: '', alignContent: '' };

  function clamp(value, minimum, maximum) {
    return Math.min(Math.max(value, minimum), maximum);
  }

  function calculateRange({ count, offset, viewport, stride = DEFAULT_ROW_STRIDE, overscan = DEFAULT_OVERSCAN }) {
    if (!count) return { start: 0, end: 0 };
    const visibleStart = Math.floor(Math.max(0, offset) / stride);
    const visibleCount = Math.max(1, Math.ceil(Math.max(1, viewport) / stride));
    return {
      start: clamp(visibleStart - overscan, 0, count),
      end: clamp(visibleStart + visibleCount + overscan, 0, count),
    };
  }

  // How far the list wants rows loaded: past the visible end by four screens (at least the overscan). While it
  // holds no more rows than this it asks for the next page; past it, it reads no further ahead of the user.
  function readAheadExtent({ offset = 0, viewport, stride = DEFAULT_ROW_STRIDE, overscan = DEFAULT_OVERSCAN }) {
    const visibleStart = Math.floor(Math.max(0, offset) / stride);
    const visibleCount = Math.max(1, Math.ceil(Math.max(1, viewport) / stride));
    return visibleStart + visibleCount + Math.max(overscan, visibleCount * 4);
  }

  // Whether the user has scrolled past `node`: it starts above what they see (`visibleTop`, or the scroller's own
  // top) and less than `least` of it, not one full row, is left in view.
  function isScrolledPast(node, scroller, { visibleTop = 0, least = 0 } = {}) {
    const edge = Math.max(0, scroller.getBoundingClientRect().top, Number(visibleTop) || 0);
    const box = node.getBoundingClientRect();
    return box.height > 0 && box.top < edge && box.bottom < edge + least;
  }

  // What `node` scrolls down in, once it is scrolled down: a table that only scrolls sideways reads as a scroller
  // by its style alone.
  function scrolledDown(node) {
    let scroller = node.parentElement;
    while (scroller && !(scroller.scrollTop > 0)) scroller = scroller.parentElement;
    return scroller;
  }

  // Where what the user sees around `node` ends: at the bottom of what it scrolls down in, or the screen's.
  function visibleBottom(node, scroller = scrolledDown(node)) {
    const screen = Number(global.innerHeight);
    return scroller ? Math.min(screen, scroller.getBoundingClientRect().bottom) : screen;
  }

  // Runs `change`; when the user has scrolled past `node`, what they look at stays where it is, however much
  // `node` grew or shrank.
  function keepPlaceBelow(node, change, options) {
    const scroller = scrolledDown(node);
    const past = Boolean(scroller) && isScrolledPast(node, scroller, options);
    if (!past) {
      change(false);
      return;
    }
    const top = scroller.scrollTop;
    const height = node.getBoundingClientRect().height;
    change(true);
    const grown = node.getBoundingClientRect().height - height;
    if (grown) scrollWithGrowth(scroller, top, grown);
  }

  // What stands above the screen grew by `grown` (shrank, below nothing): the page scrolls on by as much from `top`.
  function scrollWithGrowth(scroller, top, grown) {
    // The kept room is a height of the whole page: what grew above the screen would use it up.
    if (keptRoom?.scroller === scroller) {
      keptRoom.top += grown;
      setKeptRoom(keptRoom.height + grown);
    }
    scroller.scrollTop = top + grown;
  }

  // Runs `change`; once the user has scrolled down, the first row on screen that `content` still lists stays where it
  // was, whatever came or went above it. `rows`: the mounted rows by key. `mount(key)` mounts a row still listed that
  // the change left out of its list's window, and says whether it did.
  function keepRowsPlace(content, change, { rows, visibleTop = 0, mount }) {
    const scroller = scrolledDown(content);
    if (!scroller) {
      change();
      return;
    }
    const seen = [...rows()].map(([key, row]) => ({ key, box: row.getBoundingClientRect() }))
      .filter(({ box }) => box.bottom > visibleTop && box.top < visibleBottom(content, scroller));
    change();
    const mounted = rows();
    const kept = seen.find(({ key }) => mounted.has(key)) || seen.find(({ key }) => mount(key));
    const row = kept && (mounted.get(kept.key) || rows().get(kept.key));
    const moved = row ? row.getBoundingClientRect().top - kept.box.top : 0;
    if (moved) scrollWithGrowth(scroller, scroller.scrollTop, moved);
  }

  // The element whose scroll bar the user holds: pressed beside its content, until the pointer is let go, or moves
  // holding nothing (its release was lost). The end of a scroll is no release: a script that scrolls the element
  // ends one too, under the hand. The lists waiting for the bar (`barReleased`) then take in what arrived meanwhile.
  let heldBar = null;
  const barReleased = new Set();
  let afterRelease = [];

  function takeInWaiting(bar) {
    const pulledTo = belowScreen(bar) <= 1 ? bar : null;
    const changes = afterRelease;
    afterRelease = [];
    changes.forEach((change) => change());
    barReleased.forEach((released) => released(pulledTo));
  }

  // Runs for every move of a held pointer: it only sees that the bar was let go, and the next frame does the rest.
  function releaseBar(event) {
    if (event.type === 'pointermove' && event.buttons) return;
    const bar = heldBar;
    heldBar = null;
    global.removeEventListener('pointerup', releaseBar, true);
    global.removeEventListener('pointercancel', releaseBar, true);
    global.removeEventListener('pointermove', releaseBar, true);
    global.requestAnimationFrame(() => takeInWaiting(bar));
  }

  function pressBar(event) {
    const node = event.target;
    if (heldBar || !node?.getBoundingClientRect) return;
    const box = node.getBoundingClientRect();
    if (event.clientX < box.left + node.clientLeft + node.clientWidth) return;
    if (node.scrollHeight <= node.clientHeight || event.clientX > box.right) return;
    heldBar = node;
    global.addEventListener('pointerup', releaseBar, true);
    global.addEventListener('pointercancel', releaseBar, true);
    global.addEventListener('pointermove', releaseBar, true);
  }
  global.addEventListener?.('pointerdown', pressBar, true);

  // Whether what `node` scrolls in is held by its bar now: what changes its height then moves the bar under the hand.
  const barHeld = (node) => Boolean(heldBar) && heldBar !== node && heldBar.contains(node);

  // How far what `scroller` scrolls still goes on below what is seen of it.
  function belowScreen(scroller) {
    return scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop;
  }

  // Calls `push` for each wheel turn, finger move or key that would scroll `scroller` further down, also at its very
  // end, where no scroll event tells of it. Answers what stops it.
  function watchPushDown(scroller, push) {
    let touchedAt = null;
    const wheel = (event) => { if (event.deltaY > 0 && !event.ctrlKey) push(); };
    const touch = (event) => {
      const at = event.touches.length === 1 ? event.touches[0].clientY : null;
      if (at !== null && touchedAt !== null && at < touchedAt) push();
      touchedAt = at;
    };
    const key = (event) => {
      if (/^(ArrowDown|PageDown|End)$/.test(event.key) && !event.target.closest?.('input, textarea, select')) push();
    };
    scroller.addEventListener('wheel', wheel, { passive: true });
    scroller.addEventListener('touchstart', touch, { passive: true });
    scroller.addEventListener('touchmove', touch, { passive: true });
    scroller.addEventListener('keydown', key);
    return () => {
      scroller.removeEventListener('wheel', wheel);
      scroller.removeEventListener('touchstart', touch);
      scroller.removeEventListener('touchmove', touch);
      scroller.removeEventListener('keydown', key);
    };
  }

  // Runs `change` once the bar held now is let go.
  const afterBarReleased = (change) => { afterRelease.push(change); };

  // The room below what is on screen that a section closing at the page's end would take away (see keepRoomBelow).
  let keptRoom = null;

  function setKeptRoom(height) {
    keptRoom.height = height;
    keptRoom.content.style.minHeight = `${Math.max(0, height)}px`;
  }

  // Before a section inside `content` closes: the page keeps its height down to what is on screen now, so the
  // browser has no reason to pull the clicked heading and the rows above it down. As the user scrolls up, the room
  // left behind goes (trimKeptRoom).
  function keepRoomBelow(content) {
    const scroller = scrolledDown(content);
    if (!scroller) return;
    const below = scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop;
    keptRoom = { content, scroller, top: scroller.scrollTop };
    setKeptRoom(content.getBoundingClientRect().height - below);
  }

  function trimKeptRoom() {
    if (!keptRoom || keptRoom.scroller.scrollTop >= keptRoom.top) return;
    const { top } = keptRoom;
    keptRoom.top = keptRoom.scroller.scrollTop;
    setKeptRoom(keptRoom.height - (top - keptRoom.top));
    if (keptRoom.height <= 0 || !keptRoom.content.isConnected) keptRoom = null;
  }

  function create({
    list,
    renderRow,
    // Called with each row element the list mounts, whatever mounted it (a render, a scroll, a resize).
    onRowMounted,
    // Called when a pass leaves the list within its read-ahead of the last row, with { scrolled }: whether the
    // list was scrolled since the pass before, so the caller can tell a scroll to the end from a render there.
    onNearEnd,
    rowStride = DEFAULT_ROW_STRIDE,
    overscan = DEFAULT_OVERSCAN,
    // Called after each render with the rendered end and the row count (paging ahead).
    onRangeRendered = null,
    // Called after a pass that mounted or removed rows, once: a scroll that keeps a list's rows says nothing.
    onRowsChanged = null,
    // What an item shows, as a string: a render draws a mounted row again only when it changed (left out, never).
    rowVersion = null,
    // Where the rows come into view when something is pinned over the scroller's top: its bottom edge.
    visibleTop = null,
  }) {
    if (!list || typeof renderRow !== 'function') {
      throw new TypeError('Problematic Files virtualization requires a list and row renderer.');
    }

    let items = [];
    let selectedKey = '';
    // Rows read ahead that arrived while they would have moved what the user sees or holds: they wait until they no
    // longer do (see render), with the selection and the status line that came with them.
    let heldItems = null;
    let heldTexts = null;
    let heldPush = false;
    // Whether the next pass compares the mounted rows with their items: after a render, never for a scroll.
    let compareRows = false;
    // Runs `change`, which gives the list its new items. Answers how many rows came above the first one on screen of a
    // list scrolled down: it is looked for no further than the rows that came, so a row that only moved is not followed.
    const countRowsAbove = (change) => {
      const at = scrollsItself && !horizontal ? Math.floor(Number(list.scrollTop) / getStride()) : -1;
      const first = at > 0 ? items[at] : null;
      const listed = items.length;
      change();
      if (!first) return 0;
      for (let came = 0; came <= items.length - listed; came += 1) {
        if (items[at + came]?.key === first.key) return came;
      }
      return 0;
    };
    const releaseHeld = () => {
      if (heldItems) {
        items = heldItems;
        [selectedKey, footerText] = heldTexts;
        compareRows = Boolean(rowVersion);
      }
      heldItems = null;
    };
    let frame = 0;
    let scrolledSincePass = false;
    let disposed = false;
    let spacerGeometry = '';
    let heldLength = 0;
    let footerText = '';
    const mountedRows = new Map();
    // An item may render lines attached under its row (an Edits Queue row's "Move to" line): they mount, move and
    // unmount with it.
    const attachedLines = new Map();
    const shownVersions = new Map();
    // A status line after the last row (more results loading), kept after the trailing spacer.
    const footer = list.ownerDocument.createElement('div');
    footer.className = 'utility-empty-state compact';
    footer.setAttribute('data-problematic-list-footer', '');
    footer.setAttribute('role', 'status');
    const [before, after] = ['before', 'after'].map((position) => {
      const spacer = list.ownerDocument.createElement('div');
      spacer.className = 'problematic-virtual-spacer';
      spacer.setAttribute('data-problematic-virtual-spacer', position);
      spacer.setAttribute('aria-hidden', 'true');
      return spacer;
    });
    const savedOffset = savedOffsets.get(list) || { horizontal: 0, vertical: 0 };
    list.scrollLeft = savedOffset.horizontal;
    list.scrollTop = savedOffset.vertical;

    // The list's own layout names its axis and what scrolls it: a row strip scrolls itself sideways; a
    // column scrolls itself, or, when it does not clip (the phone Settings page), moves with the page:
    // then the screen is its viewport and any scroll may move it.
    const listStyle = global.getComputedStyle?.(list) || null;
    const horizontal = Boolean(listStyle && /flex/.test(listStyle.display) && listStyle.flexDirection.startsWith('row'));
    const scrollsItself = !listStyle || /auto|scroll/.test(horizontal ? listStyle.overflowX : listStyle.overflowY);
    const scrollTarget = scrollsItself ? list : list.ownerDocument;
    // What scrolls a list that does not scroll itself. Its rows mount, unmount and arrive as it moves, so that
    // scroller may not anchor its scroll on anything (the list's stylesheet): anchored, it shifts the rows on
    // screen when rows arrive at the list's end.
    const scrollHost = (() => {
      if (scrollsItself) return null;
      for (let node = list.parentElement; node; node = node.parentElement) {
        if (/auto|scroll/.test(global.getComputedStyle?.(node)?.overflowY || '')) return node;
      }
      return list.ownerDocument?.scrollingElement || null;
    })();
    const markScrollHost = () => {
      if (scrollHost && !scrollHost.hasAttribute('data-problematic-virtual-host')) {
        scrollHost.setAttribute('data-problematic-virtual-host', '');
      }
    };
    markScrollHost();
    const scrollListenerOptions = { passive: true, capture: !scrollsItself };
    let forcedOffset = null;
    // Where the list stands, read for all lists drawn together before any of them mounts a row (see renderTogether).
    let knownPlace = null;
    // Where the list last stood while it was drawn.
    let seenPlace = null;
    // A strip's stride follows its width, which is 0 while it is not drawn: then it keeps the last one, as its place.
    let stripStride = 9;
    const getStride = () => {
      if (!horizontal) return rowStride;
      const width = Number(list.clientWidth);
      if (width) stripStride = Math.min(240, Math.max(1, width * 0.78)) + 8;
      return stripStride;
    };
    // The list's scroll offset and visible extent along its axis. `reach`: how much of that extent the list mounts.
    // One a page scrolls mounts its whole first screen of rows until it lies a screen below what is seen, then less
    // of it, and past two screens only the overscan: the lists of a long page do not add up, and the rows of one
    // that comes near are there before it is seen.
    const readViewport = () => {
      if (knownPlace) return knownPlace;
      if (forcedOffset !== null) return { offset: forcedOffset, viewport: Number(global.innerHeight) };
      // Not drawn (its window is closed), a list has no place: read as the top of the screen, every list of the page
      // would mount a whole screen of rows, to drop them one list after another when the window opens again, and one
      // scrolled down would open without the rows it stands at. What opens the window calls `moved`. It is told by the
      // sizes read here anyway: a list that is drawn is measured no more than before.
      const known = (width, height, place) => {
        if (!seenPlace || width !== 0 || height !== 0) seenPlace = place;
        return seenPlace;
      };
      if (scrollsItself) {
        const width = Number(list.clientWidth), height = Number(list.clientHeight);
        return known(width, height, horizontal ? { offset: Number(list.scrollLeft), viewport: width }
          : { offset: Number(list.scrollTop), viewport: height });
      }
      const { top, width, height } = list.getBoundingClientRect(), viewport = Number(global.innerHeight);
      return known(width, height, { offset: Math.max(0, -top), viewport, reach: clamp(2 * viewport - top, 0, viewport) });
    };
    const mountedRange = ({ offset, viewport, reach = viewport }) => (
      calculateRange({ count: items.length, offset, viewport: reach, stride: getStride(), overscan }));

    // Whether the list ends on screen, in a page scrolled down, so more rows would push what follows it.
    const endInView = () => {
      const scroller = scrollsItself ? null : scrolledDown(list);
      if (!scroller) return false;
      const { bottom } = list.getBoundingClientRect();
      return bottom > 0 && bottom < visibleBottom(list, scroller);
    };
    // At the page's very end no scroll can take the list's end off the screen: there one more push down (the bar let
    // go there is one) lists the rows that wait. It holds until the page is no longer at its end.
    let pushed = null;
    const pushedOn = () => {
      if (pushed && belowScreen(pushed) > getStride()) pushed = null;
      return Boolean(pushed);
    };
    let stopWatching = null;
    // Listens only while rows wait below the list's end.
    const watchPushes = () => {
      const scroller = heldItems && heldPush ? scrolledDown(list) : null;
      if (Boolean(scroller) === Boolean(stopWatching)) return;
      if (stopWatching) stopWatching();
      stopWatching = scroller && watchPushDown(scroller, () => {
        if (pushed || belowScreen(scroller) > 1) return;
        pushed = scroller;
        schedule();
      });
    };
    const mustWait = (pushes) => heldBar === list || barHeld(list) || (pushes && !pushedOn() && endInView());
    // A list the user has scrolled past keeps what is below it in place, and reads no further: its next page is
    // read once its end is back in view.
    // `above`: how many rows this render brought above the ones on screen. The first of these stays where it is.
    const renderNow = (above = 0) => {
      trimKeptRoom();
      pushedOn();
      if (heldItems && !mustWait(heldPush)) above = countRowsAbove(releaseHeld);
      watchPushes();
      if (scrollsItself || forcedOffset !== null) {
        renderPass(2, false);
        if (above) {
          list.scrollTop += above * getStride();
          renderPass(1, false);
        }
        return;
      }
      // The bar was let go: the list takes its own height again, and the first row on screen stays in place.
      const top = visibleTop?.() ?? 0;
      const stays = heldLength && !barHeld(list)
        ? [...mountedRows.values()].find((row) => row.getBoundingClientRect().bottom > top) : null;
      const stood = stays?.getBoundingClientRect().top;
      let scrolledPast = false;
      keepPlaceBelow(list, (past) => { scrolledPast = past; renderPass(2, past); }, { visibleTop: visibleTop?.(), least: getStride() });
      const moved = stays?.isConnected && !scrolledPast ? stays.getBoundingClientRect().top - stood : 0;
      const scroller = moved ? scrolledDown(list) : null;
      if (scroller) scroller.scrollTop += moved;
    };
    // The spacers count every row alike, and rows differ (a long title takes two lines): as its window moves, a list
    // grows or shrinks by the difference. While the bar it scrolls by is held it stays as long as it was: it has a
    // fixed height and clips the rest, without scrolling itself. Once its last rows are mounted (`toEnd`) they stand
    // at its end at their own heights: the spacer before them takes what they leave, and what they are taller than the
    // list is clipped at its top.
    const spaceRows = (beforeSize, afterSize, toEnd) => {
      const dimension = horizontal ? 'width' : 'height';
      if (heldLength) Object.assign(list.style, toEnd ? HELD_AT_END : NOT_AT_END);
      before.style.cssText = `${dimension}:${toEnd ? 0 : beforeSize}px`;
      after.style.cssText = `${dimension}:${afterSize}px`;
    };
    const holdLength = (length) => {
      heldLength = length;
      Object.assign(list.style, length ? { boxSizing: 'border-box', height: `${length}px`, overflow: 'clip' }
        : { boxSizing: '', height: '', overflow: '', ...NOT_AT_END });
    };
    // A list sized by its rows grows as they mount, so the window read before mounting can be too short: the
    // pass re-measures and mounts again in the same task, so no painted frame shows only part of the rows.
    const renderPass = (remeasures, past) => {
      if (frame) global.cancelAnimationFrame(frame);
      frame = 0;
      if (disposed) return;
      const keepsLength = !scrollsItself && barHeld(list);
      if (keepsLength && !heldLength && spacerGeometry) holdLength(list.getBoundingClientRect().height);
      const stride = getStride();
      // Read before a held list gives up its length: until its spacers are set below, the page would be too short.
      const place = readViewport();
      if (!keepsLength && heldLength) {
        holdLength(0);
        spacerGeometry = '';
      }
      const { offset, viewport } = place;
      const range = mountedRange(place);
      const beforeSize = range.start * stride;
      const afterSize = (items.length - range.end) * stride;
      const visibleItems = items.slice(range.start, range.end);
      const keys = new Set(visibleItems.map((item) => String(item.key)));
      const focused = list.ownerDocument.activeElement;
      const toEnd = Boolean(heldLength) && !afterSize && offset > 0;
      const nextSpacerGeometry = `${beforeSize}:${afterSize}:${toEnd}`;
      if (spacerGeometry !== nextSpacerGeometry) {
        spaceRows(beforeSize, afterSize, toEnd);
        spacerGeometry = nextSpacerGeometry;
      }
      if (before.parentNode !== list) list.replaceChildren(before, after);
      if (footerText) {
        if (footer.textContent !== footerText) footer.textContent = footerText;
        if (after.nextElementSibling !== footer) list.insertBefore(footer, after.nextElementSibling);
      } else if (footer.parentNode === list) footer.remove();
      let rowsChanged = false;
      const changed = compareRows ? new Set(visibleItems.filter((item) => mountedRows.has(String(item.key))
        && shownVersions.get(String(item.key)) !== rowVersion(item)).map((item) => String(item.key))) : null;
      compareRows = false;
      for (const [key, row] of mountedRows) {
        if (keys.has(key) && !changed?.has(key)) continue;
        rowsChanged = true;
        row.remove();
        attachedLines.get(key)?.forEach((line) => line.remove());
        mountedRows.delete(key);
        attachedLines.delete(key);
        shownVersions.delete(key);
      }
      let previous = before;
      for (const item of visibleItems) {
        const key = String(item.key);
        let row = mountedRows.get(key);
        if (!row) {
          const template = list.ownerDocument.createElement('template');
          template.innerHTML = renderRow(item, key === selectedKey);
          row = template.content.firstElementChild;
          const lines = [];
          for (let line = row?.nextElementSibling; line; line = line.nextElementSibling) lines.push(line);
          mountedRows.set(key, row);
          if (rowVersion) shownVersions.set(key, rowVersion(item));
          rowsChanged = true;
          if (lines.length) attachedLines.set(key, lines);
          onRowMounted?.(row, item, key === selectedKey);
        }
        for (const node of [row, ...(attachedLines.get(key) || [])]) {
          if (previous.nextElementSibling !== node) list.insertBefore(node, previous.nextElementSibling);
          previous = node;
        }
      }
      if (scrollsItself) {
        if (horizontal) list.scrollLeft = offset;
        else list.scrollTop = offset;
      }
      if (focused && list.contains(focused) && list.ownerDocument.activeElement !== focused) {
        focused.focus({ preventScroll: true });
      }
      const metadata = {
        problematicMountedCount: String(range.end - range.start),
        problematicVirtualStart: String(range.start),
        problematicVirtualEnd: String(range.end),
        problematicVirtualAxis: horizontal ? 'horizontal' : 'vertical',
      };
      if (rowsChanged) onRowsChanged?.();
      markScrollHost();
      for (const [key, value] of Object.entries(metadata)) {
        if (list.dataset[key] !== value) list.dataset[key] = value;
      }
      // Drawn together with others: the render that follows for each reads the page again and does the rest.
      if (knownPlace) return;
      if (remeasures > 0) {
        const settled = mountedRange(readViewport());
        if (settled.start !== range.start || settled.end !== range.end) {
          renderPass(remeasures - 1, past);
          return;
        }
      }
      if (typeof onRangeRendered === 'function') onRangeRendered(range.end, items.length);
      const scrolled = scrolledSincePass;
      scrolledSincePass = false;
      const loaded = (heldItems || items).length;
      if (!past && loaded && loaded <= readAheadExtent({ offset, viewport, stride, overscan })) onNearEnd?.({ scrolled });
    };

    // Also the scroll and resize listener and the resize observer's callback; only a scroll passes a scroll event.
    const schedule = (event) => {
      if (event?.type === 'scroll') scrolledSincePass = true;
      // Off the page (its Settings tab was left) or not shown (Settings is closed) a list has nothing to draw: it
      // keeps its rows for its return, and the resize that shows it again brings its next pass.
      if (disposed || frame || list.isConnected === false || list.getClientRects?.().length === 0) return;
      frame = global.requestAnimationFrame(() => renderNow());
    };

    // Opening the modal changes this viewport without resizing the window.
    const resizeObserver = typeof global.ResizeObserver === 'function'
      ? new global.ResizeObserver(schedule)
      : null;
    resizeObserver?.observe(list);

    const reveal = (key) => {
      releaseHeld();
      const index = items.findIndex((item) => String(item?.key || '') === String(key || ''));
      if (index < 0) return;
      const stride = getStride();
      if (!scrollsItself) {
        // Mount the row's window, then let the page bring the row into view.
        if (!mountedRows.has(String(key))) {
          forcedOffset = index * stride;
          renderNow();
          forcedOffset = null;
        }
        mountedRows.get(String(key))?.scrollIntoView?.({ block: 'nearest' });
        schedule();
        return;
      }
      const { offset: current, viewport } = readViewport();
      const start = index * stride;
      const end = start + stride;
      let next = current;
      if (start < current) next = start;
      else if (end > current + viewport) next = Math.max(0, end - viewport);
      if (next === current) return;
      if (horizontal) list.scrollLeft = next;
      else list.scrollTop = next;
      schedule();
    };

    // `ahead`: only rows read ahead at the list's end, which nobody asked for. While the user holds the scroll bar
    // they wait, so it does not move under the hand; and, where they push something below them (`pushes`), while the
    // list's end is on screen, so a heading never moves away from under the pointer. Then they are listed; at the page's
    // very end, by one more push down.
    // Of `next`, the rows already listed, when every other row of it is one that waits: null when it brings a row
    // that is neither, which is a change of the list and lists everything.
    const listedWhileHeld = (next) => {
      const listed = new Set(items.map((item) => String(item.key)));
      const held = new Set(heldItems.map((item) => String(item.key)));
      const others = next.filter((item) => !listed.has(String(item.key)));
      return others.length && others.every((item) => held.has(String(item.key)))
        ? next.filter((item) => listed.has(String(item.key))) : null;
    };
    const render = (nextItems, nextSelectedKey, { footer: nextFooter = '', ahead = false, pushes = true } = {}) => {
      if (ahead && mustWait(pushes)) {
        heldItems = nextItems;
        heldTexts = [String(nextSelectedKey || ''), String(nextFooter || '')];
        heldPush = pushes;
        watchPushes();
        // The list still reads ahead as far as it would with them listed.
        schedule();
        return;
      }
      // A render that only changes listed rows lets no waiting row in: those go on waiting, as they are now.
      const listed = heldItems && Array.isArray(nextItems) && mustWait(heldPush) ? listedWhileHeld(nextItems) : null;
      heldItems = listed ? nextItems : null;
      if (listed) heldTexts = [String(nextSelectedKey || ''), String(nextFooter || '')];
      const previousSelectedKey = selectedKey;
      const above = countRowsAbove(() => { items = listed || (Array.isArray(nextItems) ? nextItems : []); });
      compareRows = Boolean(rowVersion);
      selectedKey = String(nextSelectedKey || '');
      footerText = String(nextFooter || '');
      renderNow(above);
      if (selectedKey !== previousSelectedKey) {
        reveal(selectedKey);
        renderNow();
      }
    };

    const handleKeydown = (event) => {
      if (event.key !== 'Tab' || event.altKey || event.ctrlKey || event.metaKey) return;
      const row = event.target.closest?.('[data-problematic-album-key]');
      if (!row || !list.contains(row)) return;
      const index = items.findIndex((item) => String(item.key) === row.getAttribute('data-problematic-album-key'));
      const nextIndex = index + (event.shiftKey ? -1 : 1);
      if (index < 0 || nextIndex < 0 || nextIndex >= items.length) return;
      const key = String(items[nextIndex].key);
      if (mountedRows.has(key)) return;
      event.preventDefault();
      reveal(key);
      renderNow();
      mountedRows.get(key)?.focus({ preventScroll: true });
    };

    const dispose = () => {
      if (disposed) return;
      disposed = true;
      if (heldLength) holdLength(0);
      savedOffsets.set(list, {
        horizontal: Number(list.scrollLeft) || 0,
        vertical: Number(list.scrollTop) || 0,
      });
      scrollTarget.removeEventListener('scroll', schedule, scrollListenerOptions);
      list.removeEventListener('keydown', handleKeydown);
      global.removeEventListener?.('resize', schedule);
      resizeObserver?.disconnect();
      barReleased.delete(afterBar);
      stopWatching?.();
      if (frame) global.cancelAnimationFrame(frame);
      delete list.dataset.problematicMountedCount;
      delete list.dataset.problematicVirtualStart;
      delete list.dataset.problematicVirtualEnd;
      delete list.dataset.problematicVirtualAxis;
      // The scroller keeps its mark while another list in it is mounted.
      if (scrollHost && !scrollHost.querySelector('[data-problematic-virtual-axis]')) {
        scrollHost.removeAttribute('data-problematic-virtual-host');
      }
    };

    scrollTarget.addEventListener('scroll', schedule, scrollListenerOptions);
    list.addEventListener('keydown', handleKeydown);
    const afterBar = (pulledTo) => {
      if (pulledTo && pulledTo !== list && pulledTo.contains(list)) pushed = pulledTo;
      renderNow();
    };
    barReleased.add(afterBar);
    global.addEventListener?.('resize', schedule, { passive: true });
    // The caller moved the list (a restored scroll position): mount its window now, before the next paint.
    const sync = () => renderNow();

    // What stands above the list grew or shrank without a scroll: mount its window in the next frame, before its paint.
    const moved = () => schedule();

    // The steps of renderTogether. A list that scrolls itself, or in a page scrolled down, is drawn by its render alone.
    const drawsAlone = () => scrollsItself || Boolean(scrolledDown(list));
    const holdRoom = (nextItems) => {
      items = nextItems;
      list.replaceChildren(before, after);
      spaceRows(0, items.length * getStride(), false);
      spacerGeometry = `0:${items.length * getStride()}:false`;
    };
    const readPlace = () => { knownPlace = readViewport(); };
    const mountAtPlace = () => {
      renderPass(0, false);
      knownPlace = null;
    };

    return { render, reveal, sync, moved, dispose, drawsAlone, holdRoom, readPlace, mountAtPlace };
  }

  // Draws several new lists that stand below one another in a page, each given as { list, items }. One after another,
  // every list would read its place after the one above it was filled, so the page would be laid out for each. Here all
  // take their full height first, then all read their places, then all mount their rows; the render that ends it reads
  // the page once more and corrects a list whose rows were not as tall as its room.
  function renderTogether(draws) {
    if (draws.length > 1 && !draws.some(({ list }) => list.drawsAlone())) {
      draws.forEach(({ list, items }) => list.holdRoom(items));
      draws.forEach(({ list }) => list.readPlace());
      draws.forEach(({ list }) => list.mountAtPlace());
    }
    draws.forEach(({ list, items }) => list.render(items, ''));
  }

  global.ProblematicFilesVirtualList = { afterBarReleased, barHeld, calculateRange, create, keepPlaceBelow, keepRoomBelow, keepRowsPlace, readAheadExtent, renderTogether, visibleBottom };
}(window));
