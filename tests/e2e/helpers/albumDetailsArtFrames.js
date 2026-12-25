// Read-only frame recorders for Album Details art. Each samples on every animation frame and on every DOM
// mutation, so a cover shown blank or reloaded for a single frame is still recorded.

function sampleCoverStackFrames(selectors) {
  const root = document.querySelector(selectors.root);
  const ids = new WeakMap();
  let nextId = 1;
  const idOf = (node) => {
    if (!node) return 0;
    if (!ids.has(node)) ids.set(node, nextId++);
    return ids.get(node);
  };
  const shown = (node) => Boolean(node) && node.getClientRects().length > 0
    && getComputedStyle(node).visibility === 'visible';
  // A canvas shows its picture once it is drawn: its centre is painted.
  const drawn = (canvas) => canvas.width > 0 && canvas.height > 0
    && canvas.getContext('2d').getImageData(canvas.width >> 1, canvas.height >> 1, 1, 1).data[3] > 0;
  const picture = (image) => ({
    id: idOf(image),
    src: image instanceof HTMLImageElement ? image.currentSrc || image.src : '',
    decoded: image instanceof HTMLCanvasElement ? drawn(image) : Boolean(image?.complete && image.naturalWidth > 0),
    shown: shown(image),
    // For a failure message: the element's tag and its parent's class.
    element: image ? `${image.tagName.toLowerCase()} in ${image.parentElement?.className}` : 'none',
  });
  const role = (node) => (node.closest(selectors.ghost) ? 'ghost' : (node.closest(selectors.rear) ? 'rear' : 'front'));
  // The picture's colour at its centre: which picture a cover shows, whatever its address.
  const tone = (image) => {
    if (!image?.complete || !image.naturalWidth) return '';
    const context = new OffscreenCanvas(1, 1).getContext('2d');
    context.drawImage(image, image.naturalWidth / 2, image.naturalHeight / 2, 1, 1, 0, 0, 1, 1);
    return [...context.getImageData(0, 0, 1, 1).data.slice(0, 3)].join(',');
  };
  const loads = [];
  const onLoad = (event) => {
    const image = event.target;
    if (!(image instanceof HTMLImageElement)) return;
    loads.push({ at: performance.now(), role: role(image), src: image.currentSrc || image.src });
  };
  root.addEventListener('load', onLoad, true);
  const samples = [];
  const startedAt = performance.now();
  const sample = (source) => {
    const stack = document.querySelector(selectors.stack);
    const frontImage = document.querySelector(selectors.frontImage);
    samples.push({
      at: performance.now(),
      source,
      activeIndex: stack?.getAttribute('data-album-details-cover-active-index') ?? '',
      front: { ...picture(frontImage), tone: tone(frontImage) },
      // Any image of the cover column drawn while its bytes are still arriving.
      partlyDrawn: [...document.querySelectorAll(selectors.coverImage)].filter((image) => shown(image) && !image.complete)
        .map((image) => `${role(image)}: ${image.currentSrc || image.src}`),
      rears: [...document.querySelectorAll(selectors.rear)].map((rear) => ({
        index: rear.getAttribute('data-album-details-cover-index'),
        opacity: Number(getComputedStyle(rear).opacity),
        ...picture(rear.querySelector(selectors.rearImage)),
      })),
      ghosts: [...document.querySelectorAll(selectors.ghost)].map((ghost) => ({
        opacity: Number(getComputedStyle(ghost).opacity),
        ...picture(ghost.querySelector(selectors.ghostImage)),
      })),
    });
  };
  const covers = () => ({
    front: tone(document.querySelector(selectors.frontImage)),
    rears: Object.fromEntries([...document.querySelectorAll(selectors.rear)].map((rear) => [
      rear.getAttribute('data-album-details-cover-index'), tone(rear.querySelector(selectors.rearImage)),
    ])),
  });
  const before = covers();
  let frame = requestAnimationFrame(function tick() { sample('frame'); frame = requestAnimationFrame(tick); });
  const observer = new MutationObserver(() => sample('mutation'));
  observer.observe(root, { subtree: true, childList: true, attributes: true });
  sample('start');
  return {
    finish() {
      cancelAnimationFrame(frame);
      observer.disconnect();
      root.removeEventListener('load', onLoad, true);
      sample('finish');
      // When each confirmed save of a cover selection arrived, on the samples' clock.
      const savedAt = performance.getEntriesByType('resource')
        .filter((entry) => entry.startTime >= startedAt
          && /^\/albums\/\d+\/selected-covers$/.test(new URL(entry.name).pathname))
        .map((entry) => entry.responseEnd);
      return { samples, loads, before, after: covers(), savedAt };
    },
  };
}

function sampleLightboxFrames(selectors) {
  const overlay = document.querySelector(selectors.overlay);
  const image = document.querySelector(selectors.image);
  const loading = document.querySelector(selectors.loading);
  let clickedAt = null;
  const onClick = (event) => {
    if (clickedAt === null && event.target?.closest?.(selectors.trigger)) clickedAt = performance.now();
  };
  document.addEventListener('click', onClick, true);
  const samples = [];
  const sample = (source) => {
    const rect = image.getBoundingClientRect();
    samples.push({
      at: performance.now(),
      source,
      open: !overlay.hidden,
      imageShown: !image.hidden && rect.width > 0 && rect.height > 0
        && getComputedStyle(image).visibility === 'visible' && Number(getComputedStyle(image).opacity) > 0,
      src: image.currentSrc || image.src,
      decoded: Boolean(image.complete && image.naturalWidth > 0),
      naturalWidth: image.naturalWidth,
      loadingShown: Boolean(loading) && !loading.hidden,
    });
  };
  let frame = requestAnimationFrame(function tick() { sample('frame'); frame = requestAnimationFrame(tick); });
  const observer = new MutationObserver(() => sample('mutation'));
  observer.observe(overlay, { subtree: true, attributes: true, childList: true });
  return {
    finish() {
      cancelAnimationFrame(frame);
      observer.disconnect();
      document.removeEventListener('click', onClick, true);
      sample('finish');
      return { clickedAt, samples };
    },
  };
}

// `installed` is the handle of a sampler its caller installed by name, so each sampler is read where it is sent.
async function startRecording(installed) {
  const handle = await installed;
  let finished = null;
  return {
    async finish() {
      if (finished) return finished;
      try {
        // parity-check: allow-read-only-measurement-evaluate -- collect the sampler's frames and stop it
        finished = await handle.evaluate((recording) => recording.finish());
      } finally {
        await handle.dispose();
      }
      return finished;
    },
  };
}

/** Every frame of the first artbox's cover stack, every image load inside the cover column, and each cover's
 * picture (its centre colour) before and after. */
export function recordCoverStackFrames(trackModal) {
  // parity-check: allow-read-only-measurement-evaluate -- install a read-only frame, mutation and load sampler
  return startRecording(trackModal.page.evaluateHandle(sampleCoverStackFrames, trackModal.coverStackFrameSelectors));
}

/** Every frame of the full-size viewer from the click on an artbox: whether it shows an image, which, decoded. */
export function recordLightboxFrames(trackModal) {
  // parity-check: allow-read-only-measurement-evaluate -- install a read-only frame, mutation and load sampler
  return startRecording(trackModal.page.evaluateHandle(sampleLightboxFrames, {
    overlay: trackModal.lightboxSelector,
    image: trackModal.lightboxImageSelector,
    loading: trackModal.lightboxLoadingSelector,
    trigger: trackModal.artboxArtSelectors.lightboxTrigger,
  }));
}

// Every frame: whether Album Details is open, its active release tab, the page's toasts, and for each artbox
// (first, second) the picture it shows: shown, decoded, and its centre colour.
function sampleArtboxPictureFrames(selectors) {
  const tone = (image) => {
    if (!image?.complete || !image.naturalWidth) return '';
    const context = new OffscreenCanvas(1, 1).getContext('2d');
    context.drawImage(image, image.naturalWidth / 2, image.naturalHeight / 2, 1, 1, 0, 0, 1, 1);
    return [...context.getImageData(0, 0, 1, 1).data.slice(0, 3)].join(',');
  };
  const artbox = (shell) => {
    const image = shell.querySelector(selectors.picture);
    const rect = image?.getBoundingClientRect();
    return {
      second: shell.classList.contains(selectors.second),
      shown: Boolean(image) && rect.width > 0 && rect.height > 0 && getComputedStyle(image).visibility === 'visible'
        && Number(getComputedStyle(image).opacity) > 0,
      decoded: Boolean(image?.complete && image.naturalWidth > 0),
      src: image ? image.currentSrc || image.src : '',
      tone: tone(image),
    };
  };
  // The gallery card of the album behind Album Details: the one whose title names the album and, when given, its year.
  const card = () => {
    if (!selectors.card) return null;
    const cards = [...document.querySelectorAll(selectors.cards)].filter((node) => (
      node.querySelector(selectors.cardTitle)?.textContent.includes(selectors.card.name)));
    return cards.find((node) => node.querySelector(selectors.cardYear)?.textContent.includes(selectors.card.year))
      || cards[0] || null;
  };
  // The picture's drawn opacity: its own and every ancestor's up to the card (a fade-in starts near 0).
  const drawnOpacity = (image, node) => {
    let opacity = 1;
    for (let element = image; element && element !== node.parentElement; element = element.parentElement) {
      opacity *= Number(getComputedStyle(element).opacity);
    }
    return opacity;
  };
  const cardPicture = () => {
    const node = card();
    const image = node?.querySelector(selectors.cardImage);
    return {
      present: Boolean(node),
      placeholder: Boolean(node?.querySelector(selectors.cardPlaceholder)),
      opacity: image ? drawnOpacity(image, node) : 0,
      width: image?.naturalWidth || 0,
      shown: Boolean(image) && image.getClientRects().length > 0 && getComputedStyle(image).visibility === 'visible',
      decoded: Boolean(image?.complete && image.naturalWidth > 0),
      src: image ? image.currentSrc || image.src : '',
      production: image?.getAttribute('data-production-cover-src') || '',
      tone: tone(image),
    };
  };
  const samples = [];
  const sample = (source) => {
    const modal = document.querySelector(selectors.modal);
    samples.push({
      card: cardPicture(),
      at: performance.now(),
      source,
      open: Boolean(modal) && !modal.hidden,
      tab: document.querySelector(selectors.activeTab)?.textContent.trim() || '',
      toasts: [...document.querySelectorAll(selectors.toasts)].map((toast) => toast.textContent.trim()),
      artboxes: [...document.querySelectorAll(selectors.shells)].map(artbox),
    });
  };
  let frame = requestAnimationFrame(function tick() { sample('frame'); frame = requestAnimationFrame(tick); });
  const observer = new MutationObserver(() => sample('mutation'));
  observer.observe(document.body, { subtree: true, childList: true, attributes: true });
  sample('start');
  return {
    finish() {
      cancelAnimationFrame(frame);
      observer.disconnect();
      sample('finish');
      return { samples };
    },
  };
}

/** Every frame of both artboxes from now on: each one's shown picture, Album Details' tab, the toasts, and with
 * `card` ({ name, year }) the picture of that album's gallery card behind Album Details. */
export function recordArtboxPictureFrames(trackModal, { card = null } = {}) {
  // parity-check: allow-read-only-measurement-evaluate -- install a read-only frame, mutation and load sampler
  return startRecording(trackModal.page.evaluateHandle(sampleArtboxPictureFrames, { ...trackModal.artboxPictureFrameSelectors, card }));
}

/** Watches the page's requests for cover art from now on. */
export function observeCoverRequests(page) {
  const requests = [];
  const onRequest = (request) => {
    const url = new URL(request.url());
    if (url.pathname === '/cover' || url.pathname.startsWith('/cover/')) requests.push({ url: request.url(), at: Date.now() });
  };
  page.on('request', onRequest);
  return {
    requests,
    stop() { page.off('request', onRequest); return requests; },
  };
}
