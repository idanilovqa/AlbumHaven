// Records the named elements' boxes as they were painted in each frame: a message sent in a frame is answered after
// that frame's paint and before the next one's. `stop()` on the returned handle gives the frames; an element not on the
// page in a frame is null in it.
export function startPaintedFrames(page, selectors) {
  // parity-check: allow-read-only-measurement-evaluate -- records the named boxes once per painted frame; reads only
  return page.evaluateHandle((named) => {
    const box = (selector) => {
      const element = document.querySelector(selector);
      if (!element) return null;
      const { left, right, bottom, top } = element.getBoundingClientRect();
      return { left, right, bottom, top };
    };
    const frames = [];
    let running = true;
    const painted = new MessageChannel();
    painted.port1.onmessage = () => {
      frames.push(Object.fromEntries(Object.entries(named).map(([name, selector]) => [name, box(selector)])));
    };
    const next = () => {
      if (!running) return;
      painted.port2.postMessage(0);
      requestAnimationFrame(next);
    };
    requestAnimationFrame(next);
    return { stop() { running = false; painted.port1.close(); return frames; } };
  }, selectors);
}
