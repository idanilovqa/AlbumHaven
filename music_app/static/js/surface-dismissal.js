/* A dismissal gesture never also activates the surface underneath it. */
(function (scope) {
  'use strict';
  // A window blur reserves the next backdrop click to only restore app focus.
  // Switching back from another browser tab is not such a refocus: the tab was
  // hidden, so the user's first click is already a deliberate dismissal.
  function create(resolve, { isDocumentHidden = () => false } = {}) {
    let gesture = null;
    let suppressClick = false;
    let refocusPending = false;
    const consume = event => { event.preventDefault(); event.stopImmediatePropagation(); };
    const inside = (active, target) => active.contains ? active.contains(target)
      : active.surface.contains(target) || Boolean(active.anchor?.contains(target));
    const backdrop = (active, target) => Boolean(active.isBackdrop?.(target));
    const reset = () => { gesture = null; suppressClick = false; };
    return {
      pointerdown(event) {
        if (event.isPrimary === false) return;
        reset();
        if (event.button !== 0) return;
        const active = resolve();
        if (!active) return;
        gesture = { active, outside: !inside(active, event.target), id: event.pointerId,
          x: event.clientX, y: event.clientY };
        gesture.dismissOnly = gesture.outside && backdrop(active, event.target);
        gesture.refocusOnly = gesture.dismissOnly && refocusPending;
        refocusPending = false;
        // Stop underlying pointer handlers and focus, not only delegated clicks.
        if (gesture.dismissOnly) consume(event);
      },
      pointerup(event) {
        if (!gesture || gesture.id !== event.pointerId) return;
        if (!gesture.dismissOnly) return;
        consume(event);
        suppressClick = true;
        const started = gesture;
        gesture = null;
        if (!started.refocusOnly
            && Math.hypot(event.clientX - started.x, event.clientY - started.y) <= 8) {
          // Preserve the pending click guard while the owner's close callback may
          // synchronously click an internal Cancel button to settle a promise.
          started.active.dismiss();
        }
      },
      click(event) {
        if (event.detail !== 0 && suppressClick) {
          consume(event); reset(); return;
        }
        const started = gesture;
        gesture = null;
        if (event.detail !== 0 && started && !started.outside) {
          if (!inside(started.active, event.target)) {
            consume(event); return;
          }
          // A press that began and ended inside the open surface activates its own content and can
          // dismiss nothing, so the surface is not resolved again: resolving walks every open
          // surface's stacking and forces a layout, about 150 ms of a song press at 4x CPU
          // (sandbox5 r28, 2026-11-21).
          if (!refocusPending) return;
        }
        // The pointerdown of this gesture already resolved the foreground
        // surface; resolving again forced a second full style pass per click.
        const active = started ? started.active : resolve();
        if (refocusPending) {
          refocusPending = false;
          if (active && !inside(active, event.target) && backdrop(active, event.target)) {
            consume(event); return;
          }
        }
        if (active && !inside(active, event.target) && backdrop(active, event.target)) {
          consume(event);
          active.dismiss();
        }
      },
      pointercancel: reset,
      keydown() { refocusPending = false; reset(); },
      blur() { reset(); refocusPending = Boolean(resolve()) && !isDocumentHidden(); },
      visibilitychange() { if (isDocumentHidden()) refocusPending = false; },
    };
  }
  function bind(window, resolve) {
    const handlers = create(resolve, {
      isDocumentHidden: () => window.document?.visibilityState === 'hidden',
    });
    const listeners = { ...handlers, blur(event) {
      // Restoring the opener's focus emits a descendant blur during dismissal.
      // Only loss of window focus may release the pending native-click guard.
      if (event.target === window) handlers.blur();
    } };
    for (const [type, handler] of Object.entries(listeners)) {
      window.addEventListener(type, handler, { capture: true, passive: false });
    }
    return () => {
      for (const [type, handler] of Object.entries(listeners)) window.removeEventListener(type, handler, true);
      handlers.blur();
    };
  }
  const api = { create, bind };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else scope.AlbumHavenSurfaceDismissal = api;
})(globalThis);
