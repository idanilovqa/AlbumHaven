/* A dismissal gesture never also activates the surface underneath it, and the
   press that brings the window to the front never acts on the page. */
(function (scope) {
  'use strict';
  // Owner 2026-12-09, "Guard the focusing click": a press on the page that brings the browser window
  // back from another app only activates the window. Chromium stamps that press before the window's
  // focus event (0.8-1.4 ms earlier, measured); a press once the window is already in front comes after
  // it (34 ms or more, even when Playwright drives it). So a window that came back without a click acts
  // on the very next click or key. Returning from another browser tab hides the page, and a hidden page
  // never arms the guard: that first click acts too (4c8557c2a).
  const ACTIVATION_PRESS_TOLERANCE_MS = 10;
  function createActivationGuard({ hasFocus = () => true, isHidden = () => false } = {}) {
    let away = false;
    let focusedAt = null;
    let swallowing = false;
    const consume = event => { event.preventDefault(); event.stopImmediatePropagation(); };
    const swallow = event => { if (swallowing) consume(event); };
    const settle = () => { away = false; focusedAt = null; };
    return {
      // Focus moving into a frame of the page blurs the window too, but the page still has focus.
      blur() { away = !hasFocus() && !isHidden(); focusedAt = null; },
      focus(event) { if (away) focusedAt = event.timeStamp; away = false; },
      visibilitychange() { if (isHidden()) settle(); },
      pointerdown(event) {
        if (event.isPrimary === false) return;
        // A press while the window is still away is the activating press, whichever event comes first.
        swallowing = away || (focusedAt !== null && event.timeStamp <= focusedAt + ACTIVATION_PRESS_TOLERANCE_MS);
        settle();
        // Cancelling the press also keeps it from focusing a field or starting a drag.
        if (swallowing) consume(event);
      },
      pointerup: swallow,
      auxclick: swallow,
      contextmenu: swallow,
      click(event) {
        if (!swallowing || event.detail === 0) return;
        swallowing = false;
        consume(event);
      },
      keydown() { settle(); swallowing = false; },
    };
  }
  const guardedWindows = new WeakSet();
  // Installed once per window, before any page script, so its capture listeners run first.
  function guardWindowActivation(window) {
    if (guardedWindows.has(window)) return;
    guardedWindows.add(window);
    const { document } = window;
    const handlers = createActivationGuard({
      hasFocus: () => document.hasFocus(),
      isHidden: () => document.visibilityState === 'hidden',
    });
    for (const [type, handler] of Object.entries(handlers)) {
      const windowOnly = type === 'blur' || type === 'focus';
      window.addEventListener(type, windowOnly ? event => { if (event.target === window) handler(event); } : handler,
        { capture: true, passive: false });
    }
  }
  function create(resolve) {
    let gesture = null;
    let suppressClick = false;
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
        if (Math.hypot(event.clientX - started.x, event.clientY - started.y) <= 8) {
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
          return;
        }
        // The pointerdown of this gesture already resolved the foreground
        // surface; resolving again forced a second full style pass per click.
        const active = started ? started.active : resolve();
        if (active && !inside(active, event.target) && backdrop(active, event.target)) {
          consume(event);
          active.dismiss();
        }
      },
      pointercancel: reset,
      keydown: reset,
      blur: reset,
    };
  }
  function bind(window, resolve) {
    const handlers = create(resolve);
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
  const api = { create, bind, createActivationGuard, guardWindowActivation };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else {
    scope.AlbumHavenSurfaceDismissal = api;
    if (scope.window === scope && scope.document) guardWindowActivation(scope);
  }
})(globalThis);
