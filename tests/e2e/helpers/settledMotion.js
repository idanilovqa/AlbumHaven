// A drawer or sheet is visible from the first frame of its slide, so a single
// read right after it opens can land before or during the motion. Let the style
// change that starts the motion reach two frames, then wait for every finite
// animation and transition on the surface to finish. The caller then measures
// the resting surface with its exact assertions.
// A transition on the document root (the bottom player's `--player-height`)
// resizes the surface from outside its subtree, so the root's own motion counts too.
export async function waitForSettledMotion(surface) {
  // parity-check: allow-read-only-measurement-evaluate -- wait for the surface's slide to start and finish before measuring it
  await surface.evaluate(async (node) => {
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const animations = new Set([
      ...node.getAnimations({ subtree: true }),
      ...document.documentElement.getAnimations(),
    ]);
    await Promise.all([...animations]
      .filter((animation) => Number.isFinite(animation.effect?.getComputedTiming().endTime))
      // A motion replaced by a newer one settles with it.
      .map((animation) => animation.finished.then(() => 'finished', () => 'replaced')));
  });
}
