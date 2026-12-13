/**
 * Records the rendered state of POM-owned probes on every animation frame and on every DOM mutation,
 * from `start` until `finish`, so a brief wrong state cannot slip past a retrying assertion.
 *
 * A probe is `{ selector, visibleOnly?, attributes?, properties?, styles?, text?, rect?, animations?, matches? }`:
 * - `attributes`, `properties`, `styles`: names read from the first (or first visible) matching node;
 * - `matches`: selectors counted inside the whole document (for example `.album-card:focus-visible`);
 * - `count`: the number of nodes matching `selector`.
 * Read-only: it observes the rendered nodes and never changes them.
 */
export async function startFrameStateRecorder(page, probes, { maxEntries = 4000 } = {}) {
  const recorder = await page.evaluateHandle(({ probes, maxEntries }) => {
    const entries = [];
    const startedAt = performance.now();
    let stopped = false;
    let last = '';
    const shown = (node) => {
      if (!node.isConnected || !node.getClientRects().length || node.closest('[hidden]')) return false;
      const style = getComputedStyle(node);
      return style.visibility !== 'hidden' && Number(style.opacity) > 0.01;
    };
    const read = () => {
      const state = {};
      for (const [name, probe] of Object.entries(probes)) {
        const nodes = [...document.querySelectorAll(probe.selector)];
        const node = probe.visibleOnly ? nodes.find(shown) : nodes[0];
        const result = { present: Boolean(node) };
        if (probe.count) result.count = nodes.length;
        for (const selector of probe.matches || []) result[selector] = document.querySelectorAll(selector).length;
        if (node) {
          result.visible = shown(node);
          const style = getComputedStyle(node);
          for (const attribute of probe.attributes || []) result[attribute] = node.getAttribute(attribute);
          for (const property of probe.properties || []) result[property] = node[property];
          for (const styleName of probe.styles || []) result[styleName] = style[styleName];
          if (probe.text) result.text = node.textContent.trim().replace(/\s+/g, ' ');
          if (probe.rect) {
            const box = node.getBoundingClientRect();
            result.rect = { x: Math.round(box.x), y: Math.round(box.y), width: Math.round(box.width), height: Math.round(box.height) };
          }
          if (probe.animations) {
            result.animations = node.getAnimations().map((animation) => animation.animationName || 'transition').sort().join(',');
          }
        }
        state[name] = result;
      }
      return state;
    };
    const record = (source) => {
      if (stopped || entries.length >= maxEntries) return;
      const state = read();
      const key = JSON.stringify(state);
      if (key === last) return;
      last = key;
      entries.push({ at: Math.round(performance.now() - startedAt), source, state });
    };
    const observer = new MutationObserver(() => record('mutation'));
    observer.observe(document.documentElement, { subtree: true, childList: true, attributes: true, characterData: true });
    const tick = () => {
      if (stopped) return;
      record('frame');
      requestAnimationFrame(tick);
    };
    record('start');
    requestAnimationFrame(tick);
    return {
      stop() {
        record('stop');
        stopped = true;
        observer.disconnect();
        return { entries, overflowed: entries.length >= maxEntries };
      },
    };
  }, { probes, maxEntries });
  return {
    /** Stops recording and returns every distinct recorded state in order. */
    async finish() {
      // parity-check: allow-read-only-measurement-evaluate -- stop the read-only frame recorder and return its entries
      const { entries, overflowed } = await recorder.evaluate((handle) => handle.stop());
      await recorder.dispose();
      if (overflowed) throw new Error(`Frame recorder reached ${maxEntries} states before it was finished.`);
      return entries;
    },
  };
}

/** The recorded states from the first one that satisfies `predicate` onward (empty when none does). */
export function framesFrom(entries, predicate) {
  const index = entries.findIndex(predicate);
  return index < 0 ? [] : entries.slice(index);
}
