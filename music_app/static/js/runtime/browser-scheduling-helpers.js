function scheduleBrowserTimeout(callback, delay = 0) {
  if (typeof window?.setTimeout === 'function') {
    return window.setTimeout(callback, delay);
  }
  if (typeof callback === 'function') callback();
  return 0;
}

function clearBrowserTimeout(timeoutId) {
  if (typeof window?.clearTimeout !== 'function') return false;
  window.clearTimeout(timeoutId);
  return true;
}

let browserAnimationFrameDepth = 0;

function scheduleBrowserAnimationFrame(callback) {
  if (typeof window?.requestAnimationFrame === 'function') {
    return window.requestAnimationFrame((timestamp) => {
      browserAnimationFrameDepth += 1;
      try {
        return callback(timestamp);
      } finally {
        browserAnimationFrameDepth -= 1;
      }
    });
  }
  if (typeof callback === 'function') callback();
  return 0;
}

// True inside a frame callback scheduled above. A layout read there costs nothing extra, because
// the browser lays the page out for that frame's paint anyway; outside a frame it forces one.
function isInBrowserAnimationFrame() {
  return browserAnimationFrameDepth > 0;
}

function cancelBrowserAnimationFrame(frameId) {
  if (typeof window?.cancelAnimationFrame !== 'function') return false;
  window.cancelAnimationFrame(frameId);
  return true;
}

function waitForBrowserTimeout(delay = 0) {
  return new Promise((resolve) => {
    scheduleBrowserTimeout(resolve, delay);
  });
}
