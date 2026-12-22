// A read-only frame recorder: on every animation frame and every DOM mutation it counts, for each named
// target, the visible elements matching `selector` whose label (`labelSelector`, or the element itself)
// contains `name`. A target shown for a single frame is still recorded.

function recordNamedElements(targets) {
  const visible = (node) => Boolean(node) && !node.hidden && node.getClientRects().length > 0;
  const normalize = (value) => String(value || '').replace(/\s+/gu, ' ').trim();
  const samples = [];
  const sample = (source) => {
    const counts = {};
    for (const [key, { selector, labelSelector, name }] of Object.entries(targets)) {
      counts[key] = [...document.querySelectorAll(selector)].filter((node) => visible(node) && normalize(
        (labelSelector ? node.querySelector(labelSelector) : node)?.textContent,
      ).includes(name)).length;
    }
    samples.push({ at: performance.now(), source, counts });
  };
  let frame = requestAnimationFrame(function tick() { sample('frame'); frame = requestAnimationFrame(tick); });
  const observer = new MutationObserver(() => sample('mutation'));
  observer.observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
  sample('start');
  return {
    finish() {
      cancelAnimationFrame(frame);
      observer.disconnect();
      sample('finish');
      return samples;
    },
  };
}

/** Start recording `targets` ({ key: { selector, labelSelector?, name } }); `finish()` returns every frame. */
export async function recordNamedElementFrames(page, targets) {
  // parity-check: allow-read-only-measurement-evaluate -- install a read-only frame and mutation sampler
  const handle = await page.evaluateHandle(recordNamedElements, targets);
  let finished = null;
  return {
    async finish() {
      if (finished) return finished;
      try {
        // parity-check: allow-read-only-measurement-evaluate -- collect the sampler's frames and stop it
        finished = await handle.evaluate((recorder) => recorder.finish());
      } finally {
        await handle.dispose();
      }
      return finished;
    },
  };
}

/** The frames in which any of `keys` was shown. */
export function framesShowing(frames, keys) {
  return frames.filter((frame) => keys.some((key) => frame.counts[key] > 0));
}
