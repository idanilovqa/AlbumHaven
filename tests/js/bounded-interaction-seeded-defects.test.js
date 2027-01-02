// The guard's own regression suite: reintroduce the historical unbounded
// mechanisms into real application sources (in memory only) and require the
// real registry validator to report every one of them. A defect the guard
// does not catch fails this test. Each defect lands in its own function so
// one report can never stand in for another, and the unmodified repository
// must validate cleanly, so a defect is never "caught" by a pre-existing error.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { validateRepository } = require('../../scripts/ci/validate-bounded-interactions.cjs');
const { STORAGE_RULE, analyzeJavaScriptSources } = require('../../scripts/ci/bounded-interaction-discovery.cjs');

const ROOT = path.resolve(__dirname, '..', '..');

function inject(overrides, file, anchor, replacement) {
  const source = overrides[file] ?? fs.readFileSync(path.join(ROOT, file), 'utf8').replaceAll('\r\n', '\n');
  assert.ok(source.includes(anchor), `seeded defect anchor is missing from ${file}: ${anchor}`);
  overrides[file] = source.replace(anchor, replacement);
}

// A fenced set joined as a set (BI-21): the tracks of every related album behind `offset 0`, joined to the
// batch's songs by a plain join. Such a join can turn a seconds-long statement into minutes when the planner
// under-estimates it. The keyed lookup beside it, a lateral, is the bounded form and must pass.
const SEEDED_FENCED_SET_JOIN = `from __future__ import annotations

_ALBUM_TRACKS = """
    select tracks.id, tracks.album_id, tracks.title, tracks.track_number
    from library.local_tracks tracks
    where tracks.album_id = any(%(album_ids)s::bigint[])
"""


def songs_held_elsewhere_sql() -> str:
    return f"""
      select other.id, other.album_id, song.title
      from (select distinct title, track_number from batch_songs) song
      -- Kept as a comment: join (select 1 offset 0) ignored on true
      join ({_ALBUM_TRACKS} offset 0) other
        on other.title = song.title and other.track_number = song.track_number
      cross join lateral (
        select files.id from library.local_track_files files where files.track_id = other.id offset 0
      ) files"""
`;

// Copies of deleted structured file stores, as they were on main (BI-16).
// `CoverSearchCache` before #141 (music_app/services/cover_provider_cache.py).
const SEEDED_COVER_SEARCH_CACHE = `from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path

_LOGGER = logging.getLogger(__name__)


class CoverSearchCache:
    def __init__(self, cache_path: Path):
        self.cache_path = cache_path
        self._payload = self._read()
        self._dirty = False
        self._lock = threading.Lock()

    def _read(self) -> dict[str, dict[str, object]]:
        try:
            if not self.cache_path.exists():
                return {"queries": {}}
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("queries"), dict):
                return payload
        except Exception:
            pass
        return {"queries": {}}

    def set(self, key: str, value: dict[str, object]) -> None:
        with self._lock:
            queries = self._payload.setdefault("queries", {})
            if isinstance(queries, dict):
                queries[key] = dict(value)
                self._dirty = True

    def save(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            temporary_path: Path | None = None
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.cache_path.parent,
                    prefix=f".{self.cache_path.name}.", suffix=".tmp", delete=False,
                ) as temporary_file:
                    temporary_path = Path(temporary_file.name)
                    temporary_file.write(json.dumps(self._payload, indent=2))
                    temporary_file.flush()
                    os.fsync(temporary_file.fileno())
                os.replace(temporary_path, self.cache_path)
                temporary_path = None
            finally:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)
            self._dirty = False
`;

// `json_files.save_json_file`, deleted in #155.
const SEEDED_JSON_FILES = `from __future__ import annotations

import json
from pathlib import Path
import time
from uuid import uuid4


def save_json_file(path: Path | str, payload: object, *, sort_keys: bool = True) -> None:
    resolved_path = Path(path).expanduser().resolve(strict=False)
    resolved_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = resolved_path.with_name(f".{resolved_path.name}.{uuid4().hex}.tmp")
    try:
        temp_path.write_text(
            json.dumps(payload, indent=2, sort_keys=sort_keys, ensure_ascii=False),
            encoding="utf-8",
        )
        for attempt in range(3):
            try:
                temp_path.replace(resolved_path)
                break
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.01)
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
`;

// `revoked_serials` before #152 (music_app/services/android_artifact_access.py), called per attestation.
const SEEDED_SQLITE_STORE = `import sqlite3


def open_store(path):
    return sqlite3.connect(path)
`;

const SEEDED_REVOKED_SERIALS = `from __future__ import annotations

import json
import os

ATTESTATION_STATUS_ENV = "ALBUM_HAVEN_ANDROID_ATTESTATION_STATUS_FILE"


class ArtifactAccessError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def revoked_serials(environ=None) -> frozenset[str]:
    path = str((os.environ if environ is None else environ).get(ATTESTATION_STATUS_ENV) or "").strip()
    if not path:
        return frozenset()
    try:
        with open(path, "rb") as handle:
            entries = json.load(handle).get("entries", {})
    except (OSError, ValueError, AttributeError):
        entries = None
    if not isinstance(entries, dict):
        raise ArtifactAccessError(503, "attestation_unavailable")
    return frozenset(str(serial).lower().lstrip("0") or "0" for serial in entries)
`;

const DEFECTS = [
  {
    // Owner, 11-18 (PR #107): navigation that reloads the view already on screen. A request whose own
    // function records the view in history navigates, and navigation needs the already-shown proof.
    id: 'navigation: a status poll that records its view in history becomes navigation without an already-shown contract',
    language: 'js',
    file: 'music_app/static/js/runtime/gallery-refresh-and-status.js',
    anchor: 'async function pollStatus() {\n',
    replacement: 'async function pollStatus() {\n  pushBrowserViewState(state.view);\n',
    expected: /^js:runtime\/gallery-refresh-and-status\.js#pollStatus: navigation entrypoint js:music_app\/static\/js\/runtime\/gallery-refresh-and-status\.js#pollStatus:request:fetch needs a request-capture contract with alreadyShown: /,
  },
  {
    id: 'BI-H01 direct row scan inside a registered scroll handler',
    language: 'js',
    file: 'music_app/static/js/runtime/problematic-files-virtual-list.js',
    anchor: "scrollTarget.addEventListener('scroll', schedule, scrollListenerOptions);",
    replacement: "scrollTarget.addEventListener('scroll', () => { list.querySelectorAll('[data-problematic-row]').forEach(row => row.classList.add('seen')); schedule(); }, scrollListenerOptions);",
    expected: /^rejected BI-01 querySelectorAll at music_app\/static\/js\/runtime\/problematic-files-virtual-list\.js:\d+ from js:music_app\/static\/js\/runtime\/problematic-files-virtual-list\.js#create:event:scroll$/,
  },
  {
    id: 'BI-01 a reverse loop over shared albums inside a wheel handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.addEventListener('wheel', (event) => {",
    replacement: "document.addEventListener('wheel', (event) => {\n  for (let index = state.albums.length - 1; index >= 0; index -= 1) state.albums[index].seen = true;",
    expected: /^rejected BI-01 indexed-loop at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:wheel$/,
  },
  {
    id: 'BI-01 a count-down loop from a shared length inside a pointermove handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.addEventListener('pointermove', (event) => {",
    replacement: "document.addEventListener('pointermove', (event) => {\n  let remaining = state.albums.length; while (remaining--) state.albums[remaining].seen = true;",
    expected: /^rejected BI-01 indexed-loop at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:pointermove$/,
  },
  {
    id: 'BI-01 a loop bounded by a copy of a shared length inside a mousemove handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.addEventListener('mousemove', (event) => {",
    replacement: "document.addEventListener('mousemove', (event) => {\n  const total = state.albums.length; for (let index = 0; index < total; index += 1) state.albums[index].seen = true;",
    expected: /^rejected BI-01 indexed-loop at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:mousemove$/,
  },
  {
    id: 'BI-01 a reverse loop stepping by assignment inside a wheel handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.addEventListener('wheel', (event) => {",
    replacement: "document.addEventListener('wheel', (event) => {\n  for (let index = state.albums.length - 1; index >= 0; index = index - 1) state.albums[index].seen = true;",
    expected: /^rejected BI-01 indexed-loop at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:wheel$/,
  },
  {
    id: 'BI-01 a loop up to a copied length stepping by assignment inside a pointermove handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.addEventListener('pointermove', (event) => {",
    replacement: "document.addEventListener('pointermove', (event) => {\n  const total = state.albums.length; for (let index = 0; index < total; index = index + 1) state.albums[index].seen = true;",
    expected: /^rejected BI-01 indexed-loop at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:pointermove$/,
  },
  {
    id: 'BI-01 a loop up to a destructured length inside a mousemove handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.addEventListener('mousemove', (event) => {",
    replacement: "document.addEventListener('mousemove', (event) => {\n  const { length } = state.albums; for (let index = 0; index < length; index += 1) state.albums[index].seen = true;",
    expected: /^rejected BI-01 indexed-loop at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:mousemove$/,
  },
  {
    id: 'BI-01 structuredClone of shared albums inside a scroll handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.getElementById('albums-scroll')?.addEventListener('scroll', () => {",
    replacement: "document.getElementById('albums-scroll')?.addEventListener('scroll', () => {\n  structuredClone(state.albums);",
    expected: /^rejected BI-01 structuredClone at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:scroll$/,
  },
  {
    id: 'BI-01 reduceRight over shared albums inside a scroll handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.getElementById('albums-scroll')?.addEventListener('scroll', () => {",
    replacement: "document.getElementById('albums-scroll')?.addEventListener('scroll', () => {\n  state.albums.reduceRight((count, album) => count + album.size, 0);",
    expected: /^rejected BI-01 reduceRight at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:scroll$/,
  },
  {
    id: 'BI-01 findLastIndex over shared albums inside a resize handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "window.addEventListener('resize', () => {",
    replacement: "window.addEventListener('resize', () => {\n  state.albums.findLastIndex(Boolean);",
    expected: /^rejected BI-01 findLastIndex at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:resize$/,
  },
  {
    id: 'BI-01 lastIndexOf over shared albums inside a input handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.addEventListener('input', (event) => {",
    replacement: "document.addEventListener('input', (event) => {\n  state.albums.lastIndexOf(event.target);",
    expected: /^rejected BI-01 lastIndexOf at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:input$/,
  },
  {
    id: 'BI-01 toSorted copy of shared albums inside a dragover handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.addEventListener('dragover', (event) => {",
    replacement: "document.addEventListener('dragover', (event) => {\n  state.albums.toSorted();",
    expected: /^rejected BI-01 toSorted at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:dragover$/,
  },
  {
    id: 'BI-01 toReversed copy of shared albums inside a wheel handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "document.addEventListener('wheel', (event) => {",
    replacement: "document.addEventListener('wheel', (event) => {\n  state.albums.toReversed();",
    expected: /^rejected BI-01 toReversed at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#[^:]+:event:wheel$/,
  },
  {
    id: 'BI-01 toSpliced copy of shared albums inside a pointermove handler',
    language: 'js',
    file: 'music_app/static/js/runtime/compact-player-controller.js',
    anchor: "els.compact?.addEventListener('pointermove', event => {",
    replacement: "els.compact?.addEventListener('pointermove', event => {\n  state.albums.toSpliced(0, 1);",
    expected: /^rejected BI-01 toSpliced at music_app\/static\/js\/runtime\/compact-player-controller\.js:\d+ from js:music_app\/static\/js\/runtime\/compact-player-controller\.js#[^:]+:event:pointermove$/,
  },
  {
    id: 'BI-01 flat copy of shared albums inside a pointermove handler',
    language: 'js',
    file: 'music_app/static/js/runtime/compact-player-controller.js',
    anchor: "els.cover?.addEventListener('pointermove', event => {",
    replacement: "els.cover?.addEventListener('pointermove', event => {\n  state.albums.flat();",
    expected: /^rejected BI-01 flat at music_app\/static\/js\/runtime\/compact-player-controller\.js:\d+ from js:music_app\/static\/js\/runtime\/compact-player-controller\.js#[^:]+:event:pointermove$/,
  },
  {
    id: 'BI-01 concat copy of shared albums inside a scroll handler',
    language: 'js',
    file: 'music_app/static/js/runtime/gallery-main-interactions.js',
    anchor: "scroll?.addEventListener('scroll', () => {",
    replacement: "scroll?.addEventListener('scroll', () => {\n  state.albums.concat([]);",
    expected: /^rejected BI-01 concat at music_app\/static\/js\/runtime\/gallery-main-interactions\.js:\d+ from js:music_app\/static\/js\/runtime\/gallery-main-interactions\.js#[^:]+:event:scroll$/,
  },
  {
    id: 'BI-01 a borrowed Array.prototype.forEach over shared albums inside a pointermove handler',
    language: 'js',
    file: 'music_app/static/js/runtime/player-loop-playback.js',
    anchor: "document.addEventListener('pointermove', (event) => {",
    replacement: "document.addEventListener('pointermove', (event) => {\n  Array.prototype.forEach.call(state.albums, album => { album.seen = true; });",
    expected: /^rejected BI-01 Array\.prototype\.forEach at music_app\/static\/js\/runtime\/player-loop-playback\.js:\d+ from js:music_app\/static\/js\/runtime\/player-loop-playback\.js#[^:]+:event:pointermove$/,
  },
  {
    id: 'BI-H01 library-wide row sync reached through a helper from a statically proven handler',
    language: 'js',
    file: 'music_app/static/js/runtime/utility-loaders-and-cover-lookup.js',
    anchor: "  form.addEventListener('scroll', closeOnScroll, { once: true });",
    replacement: "  form.addEventListener('scroll', () => { closeOnScroll(); syncSeededLooseTrackRows(); }, { once: true });\n"
      + "  function syncSeededLooseTrackRows() { state.view.non_album_tracks.forEach(track => track.visible = true); }",
    expected: /^js:runtime\/utility-loaders-and-cover-lookup\.js#openTagEditorExceptionMenu: \d+ reachable hazard\(s\) need a runtime contract \(.*forEach at /,
  },
  {
    id: 'BI-H17 Home URL routed through generic view-data',
    language: 'js',
    file: 'music_app/static/js/runtime/view-state-helpers.js',
    anchor: "options.omitSidebar ? '/home-data?omit_sidebar=1' : '/home-data';",
    replacement: "options.omitSidebar ? '/home-data?omit_sidebar=1' : '/view-data?surface=home';",
    expected: /^rejected BI-04 route-owner:\/view-data\?surface=home at music_app\/static\/js\/runtime\/view-state-helpers\.js:\d+/,
  },
  {
    id: 'BI-H17 Home routed through generic view-data from a one-shot click handler',
    language: 'js',
    file: 'music_app/static/js/runtime/mobile-navigation.js',
    anchor: "    if (event.target.closest?.('[data-mobile-back]')) navigateMobileBack();\n",
    replacement: "    if (event.target.closest?.('[data-mobile-back]')) navigateMobileBack();\n"
      + "    if (event.target.closest?.('[data-mobile-home]')) void fetch('/view-data?surface=home');\n",
    expected: /^rejected BI-04 route-owner:\/view-data\?surface=home at music_app\/static\/js\/runtime\/mobile-navigation\.js:\d+ from js:music_app\/static\/js\/runtime\/mobile-navigation\.js#/,
  },
  {
    id: 'BI-H13 status poll that also fetches broad library data',
    language: 'js',
    file: 'music_app/static/js/runtime/gallery-refresh-and-status.js',
    anchor: "const response = await fetch('/status');",
    replacement: "const response = await fetch('/status');\n    await fetch('/view-data?include_non_album=1');",
    expected: /^js:runtime\/gallery-refresh-and-status\.js#pollStatus: request target \/view-data is not an allowed endpoint$/,
  },
  {
    id: 'BI-H13 new unregistered poller',
    language: 'js',
    file: 'music_app/static/js/runtime/gallery-refresh-and-status.js',
    anchor: 'async function pollStatus() {',
    replacement: 'function startSeededGalleryPoll() { setInterval(() => refreshCurrentView(), 2000); }\n\nasync function pollStatus() {',
    expected: /^unregistered entrypoint js:music_app\/static\/js\/runtime\/gallery-refresh-and-status\.js#startSeededGalleryPoll:timer:setInterval$/,
  },
  {
    // A hot path: the foreground-ready probe waits for paint with
    // requestAnimationFrame and reschedules itself until the document is healthy.
    id: 'BI-H13 timer callback that sweeps every pending entry (timers were never analyzed)',
    language: 'js',
    file: 'music_app/static/js/runtime/android-bridge-client.js',
    anchor: "    if (document.visibilityState !== 'hidden') {\n",
    replacement: "    androidBridge.pending.forEach(entry => entry.reject(new Error('Android bridge timed out.')));\n    if (document.visibilityState !== 'hidden') {\n",
    expected: /^js:runtime\/android-bridge-client\.js#afterPaint: \d+ reachable hazard\(s\) need a runtime contract \(.*forEach at music_app\/static\/js\/runtime\/android-bridge-client\.js:\d+/,
  },
  {
    // A hot path: the startup progress animation reschedules its own frame
    // until the bar reaches its target.
    id: 'BI-H13 requestAnimationFrame animation loop that rescans every gallery card each frame',
    language: 'js',
    // A statically proven animation loop: a contract entry would leave the new
    // hazard to its runtime contract instead of reporting it here.
    file: 'music_app/static/js/runtime/utility-renderers-and-actions.js',
    anchor: '      const result = scrollFocusedRowsIntoView();\n',
    replacement: '      const result = scrollFocusedRowsIntoView();\n'
      + "      document.querySelectorAll('.album-card').forEach(card => card.classList.toggle('dimmed', !result.layoutReady));\n",
    expected: /^js:runtime\/utility-renderers-and-actions\.js#finishFocusedNavigation: \d+ reachable hazard\(s\) need a runtime contract \(.*querySelectorAll at music_app\/static\/js\/runtime\/utility-renderers-and-actions\.js:\d+/,
  },
  {
    id: 'BI-H13 self-rescheduling setTimeout poller that rescans every loop range',
    language: 'js',
    file: 'music_app/static/js/runtime/loop-range-controls.js',
    anchor: '      if (!pointerWithin && !retained()) renderEngagement(false);\n    }, 500);',
    replacement: '      if (!pointerWithin && !retained()) renderEngagement(false);\n'
      + "      document.querySelectorAll('[data-loop-range]').forEach(range => range.classList.remove('engaged'));\n"
      + '      leave();\n    }, 500);',
    expected: /^js:runtime\/loop-range-controls\.js#leave: \d+ reachable hazard\(s\) need a runtime contract \(.*querySelectorAll at music_app\/static\/js\/runtime\/loop-range-controls\.js:\d+/,
  },
  {
    id: 'BI-09 resize observer that rescans every gallery card (observers were never analyzed)',
    language: 'js',
    file: 'music_app/static/js/runtime/gallery-main-interactions.js',
    anchor: '  const observer = new ResizeObserver(update);\n  observer.observe(player);',
    replacement: "  const observer = new ResizeObserver(() => { document.querySelectorAll('.album-card').forEach(card => card.classList.remove('panel-overlap')); update(); });\n  observer.observe(player);",
    expected: /^js:runtime\/gallery-main-interactions\.js#observeArtistFamilyPanelBounds: \d+ reachable hazard\(s\) need a runtime contract \(.*querySelectorAll at music_app\/static\/js\/runtime\/gallery-main-interactions\.js:\d+/,
  },
  {
    id: 'BI-01 direct card scan inside a mouseover handler',
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-event-handlers.js',
    anchor: "  if (handleUtilityBootstrapMouseOver(event)) return;\n  handleGalleryBootstrapMouseOver(event);",
    replacement: "  document.querySelectorAll('.album-card.hovered').forEach(card => card.classList.remove('hovered'));\n  if (handleUtilityBootstrapMouseOver(event)) return;\n  handleGalleryBootstrapMouseOver(event);",
    expected: /^rejected BI-01 querySelectorAll at music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js:\d+ from js:music_app\/static\/js\/runtime\/bootstrap-event-handlers\.js#<top-level>:event:mouseover$/,
  },
  {
    id: 'BI-01 direct surface scan inside a resize handler',
    language: 'js',
    file: 'music_app/static/js/runtime/trigger-anchor.js',
    anchor: "globalThis.addEventListener?.('resize', syncActiveTriggerSurfaces);",
    replacement: "globalThis.addEventListener?.('resize', () => { document.querySelectorAll('[data-trigger-anchor]').forEach(surface => surface.removeAttribute('data-placed')); syncActiveTriggerSurfaces(); });",
    expected: /^rejected BI-01 querySelectorAll at music_app\/static\/js\/runtime\/trigger-anchor\.js:\d+ from js:music_app\/static\/js\/runtime\/trigger-anchor\.js#<top-level>:event:resize$/,
  },
  {
    id: 'BI-01 card scan reached through an optional call on the virtualGrid singleton',
    language: 'js',
    file: 'music_app/static/js/runtime/utility-renderers-and-actions.js',
    anchor: '      if (!event.ctrlKey && (event.deltaY || event.deltaX)) relinquish();',
    replacement: '      if (!event.ctrlKey && (event.deltaY || event.deltaX)) relinquish();\n      virtualGrid?.captureScrollAnchor?.();',
    expected: /^js:runtime\/utility-renderers-and-actions\.js#bindProblematicFocusUserInput: \d+ reachable hazard\(s\) need a runtime contract \(.*at music_app\/static\/js\/runtime\/virtual-artist-grid\.js:\d+/,
  },
  {
    id: 'BI-01 tab scan reached through a window.fn() call',
    language: 'js',
    file: 'music_app/static/js/runtime/utility-renderers-and-actions.js',
    anchor: "    strip.addEventListener('scroll', update, { passive: true });",
    replacement: "    strip.addEventListener('scroll', () => { update(); window.syncSeededUtilityTabs(); }, { passive: true });\n"
      + "    function syncSeededUtilityTabs() { document.querySelectorAll('[data-utility-tab]').forEach(tab => tab.classList.add('seen')); }",
    expected: /^js:runtime\/utility-renderers-and-actions\.js#syncUtilityTabAlignment: \d+ reachable hazard\(s\) need a runtime contract \(.*querySelectorAll at music_app\/static\/js\/runtime\/utility-renderers-and-actions\.js:\d+/,
  },
  {
    id: 'BI-01 helper chain deeper than the call-depth limit',
    language: 'js',
    file: 'music_app/static/js/runtime/utility-list-builders.js',
    anchor: "      list.addEventListener?.('wheel', releaseRetainedGeometry, { passive: true });",
    replacement: "      list.addEventListener?.('wheel', () => { releaseRetainedGeometry(); seededDepth1(); }, { passive: true });\n"
      + [1, 2, 3, 4, 5, 6, 7].map(level => `      function seededDepth${level}() { seededDepth${level + 1}(); }`).join('\n')
      + "\n      function seededDepth8() { return list.scrollTop; }",
    expected: /^js:runtime\/utility-list-builders\.js#settleProblematicSaveTaskMutation: \d+ reachable hazard\(s\) need a runtime contract \(.*call-depth-exceeded at music_app\/static\/js\/runtime\/utility-list-builders\.js:\d+/,
  },
  {
    id: 'BI-01 includes() over a shared collection from an input handler',
    language: 'js',
    file: 'music_app/static/js/account.js',
    anchor: "  confirmation?.addEventListener('input', validateMatch);",
    replacement: "  confirmation?.addEventListener('input', () => { validateMatch(); seededPasswordReused(); });\n"
      + '  function seededPasswordReused() { return window.knownPasswordHashes.includes(password.value); }',
    expected: /^js:account\.js#mount: \d+ reachable hazard\(s\) need a runtime contract \(.*includes at music_app\/static\/js\/account\.js:\d+/,
  },
  {
    id: 'BI-01 indexed loop bounded by a shared collection length from an input handler',
    language: 'js',
    file: 'music_app/static/js/runtime/search-input.js',
    anchor: "    updateSearchClearAction(event.target);\n  }\n});",
    replacement: "    updateSearchClearAction(event.target);\n    countSeededMatches(event.target.value);\n  }\n});\n"
      + 'function countSeededMatches(query) { let found = 0; for (let index = 0; index < state.view.non_album_tracks.length; index += 1) found += Number(query === state.view.non_album_tracks[index].title); return found; }',
    expected: /^js:runtime\/search-input\.js#<top-level>: \d+ reachable hazard\(s\) need a runtime contract \(.*indexed-loop at music_app\/static\/js\/runtime\/search-input\.js:\d+/,
  },
  {
    id: 'BI-01 card scan reached through a local const alias of a helper (aliased calls were treated as hazard-free)',
    language: 'js',
    file: 'music_app/static/js/admin-members.js',
    anchor: "  window.addEventListener?.('wheel', closeOnLayoutChange, { capture: true, passive: true });",
    replacement: "  window.addEventListener?.('wheel', () => { closeOnLayoutChange(); const seededSync = seededSyncAdminRows; seededSync(); }, { capture: true, passive: true });\n"
      + "  function seededSyncAdminRows() { document.querySelectorAll('[data-account-row]').forEach(row => row.classList.add('seen')); }",
    expected: /^js:admin-members\.js#mount: \d+ reachable hazard\(s\) need a runtime contract \(.*querySelectorAll at music_app\/static\/js\/admin-members\.js:\d+/,
  },
  {
    id: 'BI-01 grid relayout reached through a local alias of the virtualGrid singleton',
    language: 'js',
    // The pinch handler is proved by its own windowed contract now; the alias is planted in a statically
    // proved touchmove handler so the singleton's resolution stays covered.
    file: 'music_app/static/js/runtime/album-details-components.js',
    anchor: "  stack.addEventListener('pointermove', (event) => {\n    // The shuffle measured the settled stack; the covers keep that pose until it ends.\n    if (stack.classList?.contains('is-shuffling')) return;\n    const bounds = stack.getBoundingClientRect();\n",
    replacement: "  stack.addEventListener('pointermove', (event) => {\n    // The shuffle measured the settled stack; the covers keep that pose until it ends.\n    if (stack.classList?.contains('is-shuffling')) return;\n    const bounds = stack.getBoundingClientRect();\n"
      + '    const seededGrid = virtualGrid;\n    seededGrid.captureScrollAnchor();\n',
    expected: /^js:runtime\/album-details-components\.js#bindAlbumDetailsCoverStackPointer: \d+ reachable hazard\(s\) need a runtime contract \(.*at music_app\/static\/js\/runtime\/virtual-artist-grid\.js:\d+/,
  },
  {
    id: 'BI-01 thumbnail scan reached through an object literal hook from a touchmove handler',
    language: 'js',
    file: 'music_app/static/js/runtime/track-modal-lightbox-helpers.js',
    anchor: "  overlay.addEventListener('touchmove', event => {\n    if (event.touches.length !== 1 || state.lightbox.zoom > 1) start = null;\n",
    replacement: "  const seededLightboxHooks = { onSwipe() { document.querySelectorAll('.lightbox-thumb').forEach(thumb => thumb.classList.add('seen')); } };\n"
      + "  overlay.addEventListener('touchmove', event => {\n    if (event.touches.length !== 1 || state.lightbox.zoom > 1) start = null;\n"
      + '    seededLightboxHooks.onSwipe();\n',
    expected: /^js:runtime\/track-modal-lightbox-helpers\.js#bindLightboxSwipe: \d+ reachable hazard\(s\) need a runtime contract \(.*querySelectorAll at music_app\/static\/js\/runtime\/track-modal-lightbox-helpers\.js:\d+/,
  },
  {
    id: 'BI-01 resize handler that dispatches through a computed hook nobody can resolve',
    language: 'js',
    file: 'music_app/static/js/settings-navigation.js',
    anchor: '    const syncDrawerLayout = () => closeDrawer(false);',
    replacement: '    const syncDrawerLayout = () => { closeDrawer(false); window.seededDrawerHooks[document.body.dataset.layout](); };',
    expected: /^js:settings-navigation\.js#create: \d+ reachable hazard\(s\) need a runtime contract \(.*unresolved-call:…\[…\] at music_app\/static\/js\/settings-navigation\.js:\d+/,
  },
  {
    id: 'BI-01 scroll listener installed from a constant event list (non-literal event names were never discovered)',
    language: 'js',
    file: 'music_app/static/js/runtime/trigger-anchor.js',
    anchor: "  document.addEventListener('selectionchange', confine);\n",
    replacement: "  document.addEventListener('selectionchange', confine);\n"
      + "  for (const seededType of ['scroll']) document.addEventListener(seededType, () => document.querySelectorAll('[data-trigger-anchor]').forEach(anchor => anchor.removeAttribute('data-placed')));\n",
    expected: /^rejected BI-01 querySelectorAll at music_app\/static\/js\/runtime\/trigger-anchor\.js:\d+ from js:music_app\/static\/js\/runtime\/trigger-anchor\.js#installPanelSelectionBoundary:event:scroll$/,
  },
  {
    id: 'BI-13 listener whose event name cannot be resolved',
    language: 'js',
    file: 'music_app/static/js/settings-navigation.js',
    anchor: "    window.addEventListener('resize', syncDrawerLayout);",
    replacement: "    window.addEventListener('resize', syncDrawerLayout);\n    window.addEventListener(window.seededLayoutEvent, syncDrawerLayout);",
    expected: /^unresolved-trigger at music_app\/static\/js\/settings-navigation\.js:\d+: /,
  },
  {
    id: 'BI-H05/H06/H14 status request that synchronously rebuilds relation views',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    library_state = _library_state(request)\n    # Status is observational',
    replacement: '    library_state = _library_state(request)\n    build_relation_views(list(library_state.get("albums") or []), request.app.state.config)\n    # Status is observational',
    prelude: 'from music_app.services.relations import build_relation_views\n',
    expected: /^rejected BI-04 library-scale:py:music_app\/services\/relations\.py#build_relation_views at music_app\/services\/relations\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#status:route:GET \/status via build_relation_views$/,
  },
  {
    // 6.5 (11-23): the component builder has its own affected-set name; the library-scale one stays protected.
    id: 'BI-04 status request that builds relation views from every source row',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    // The BI-H05/H06/H14 case above already seeds the same line, so this one anchors on the comment alone.
    anchor: '    # Status is observational',
    replacement: '    build_postgres_relation_views([])\n    # Status is observational',
    prelude: 'from music_app.services.relation_projection_builder import build_postgres_relation_views\n',
    expected: /^rejected BI-04 library-scale:py:music_app\/services\/relation_projection_builder\.py#build_postgres_relation_views at music_app\/services\/relation_projection_builder\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#status:route:GET \/status via build_postgres_relation_views$/,
  },
  {
    id: 'BI-06 read request that walks the music root',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    normalized_work_ref = str(work_ref or "").strip()\n',
    replacement: '    normalized_work_ref = str(work_ref or "").strip()\n    list(os.walk(normalized_work_ref))\n',
    prelude: 'import os\n',
    expected: /^rejected BI-06 os\.walk at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#works_read_reserved:route:GET \/works\/\{work_ref\}$/,
  },
  {
    id: 'BI-H11 settings read that parses media through a helper',
    language: 'py',
    file: 'music_app/routes/api_wave_a_asgi_routes.py',
    anchor: '    scope = await root_request_scope(request)\n    return JSONResponse(',
    replacement: '    scope = await root_request_scope(request)\n    _probe_seeded_tracks(request.app.state.config)\n    return JSONResponse(',
    prelude: 'from mutagen import File as MutagenFile\n\n\ndef _probe_seeded_tracks(config):\n    return [MutagenFile(path) for path in config.get("TRACK_PATHS", [])]\n',
    expected: /^py:routes\/api_wave_a_asgi_routes\.py#library_settings_read: \d+ reachable hazard\(s\) need a runtime contract \(.*mutagen\.File at /,
  },
  {
    id: 'BI-04 new unregistered debug rebuild route',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '@router.get("/status")',
    replacement: '@router.get("/debug/library-rebuild")\ndef debug_library_rebuild(request: Request):\n    return build_relation_views([], {})\n\n\n@router.get("/status")',
    expected: /^unregistered entrypoint py:music_app\/routes\/api_read_asgi_routes\.py#debug_library_rebuild:route:GET \/debug\/library-rebuild$/,
  },
  {
    id: 'BI-04 read request that hydrates the whole library state',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    normalized_person_ref = str(person_ref or "").strip()\n',
    replacement: '    normalized_person_ref = str(person_ref or "").strip()\n    hydrate_library_state_for_config(request.app.state.library_state, request.app.state.config)\n',
    prelude: 'from music_app.services.state import hydrate_library_state_for_config\n',
    expected: /^rejected BI-04 library-scale:py:music_app\/services\/state\.py#hydrate_library_state_for_config at music_app\/services\/state\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#people_read_reserved:route:GET \/people\/\{person_ref\} via hydrate_library_state_for_config$/,
  },
  {
    id: 'BI-04 read request that waits on an executor-run relation rebuild',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    normalized_soundtrack_ref = str(soundtrack_ref or "").strip()\n',
    replacement: '    normalized_soundtrack_ref = str(soundtrack_ref or "").strip()\n    _SEEDED_POOL.submit(build_relation_views_for_seed, [], request.app.state.config).result()\n',
    prelude: 'from music_app.services.relations import build_relation_views as build_relation_views_for_seed\n_SEEDED_POOL = ThreadPoolExecutor(max_workers=1)\n',
    expected: /^rejected BI-04 library-scale:py:music_app\/services\/relations\.py#build_relation_views at music_app\/services\/relations\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#soundtracks_read_reserved:route:GET \/soundtracks\/\{soundtrack_ref\} via build_relation_views$/,
  },
  {
    id: 'BI-04 read request that waits on a relation rebuild run through a copied context',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    normalized_work_ref = str(work_ref or "").strip()\n',
    replacement: '    normalized_work_ref = str(work_ref or "").strip()\n    _SEEDED_CONTEXT_POOL.submit(_seeded_contextvars.copy_context().run, _seeded_context_rebuild, [], {}).result()\n',
    prelude: 'import contextvars as _seeded_contextvars\nfrom music_app.services.relations import build_relation_views as _seeded_context_rebuild\n_SEEDED_CONTEXT_POOL = ThreadPoolExecutor(max_workers=1)\n',
    expected: /^rejected BI-04 library-scale:py:music_app\/services\/relations\.py#build_relation_views at music_app\/services\/relations\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#works_read_reserved:route:GET \/works\/\{work_ref\} via build_relation_views$/,
  },
  {
    id: 'BI-06 folder walk behind a method name defined by two classes',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    normalized_company_ref = str(company_ref or "").strip()\n',
    replacement: '    normalized_company_ref = str(company_ref or "").strip()\n    request.app.state.seeded_index.seeded_collect(normalized_company_ref)\n',
    prelude: 'class _SeededFolderIndex:\n    def seeded_collect(self, root):\n        return list(os.walk(root))\n\n\n'
      + 'class _SeededMemoryIndex:\n    def seeded_collect(self, root):\n        return []\n',
    expected: /^py:routes\/api_read_asgi_routes\.py#companies_read_reserved: \d+ reachable hazard\(s\) need a runtime contract \(.*os\.walk at music_app\/routes\/api_read_asgi_routes\.py:\d+/,
  },
  {
    id: 'BI-06 per-track existence probe in a read request',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    normalized_album_ref = str(album_ref or "").strip()\n',
    replacement: '    normalized_album_ref = str(album_ref or "").strip()\n    [path for path in _SEEDED_TRACK_PATHS if Path(path).exists()]\n',
    prelude: 'from pathlib import Path\n_SEEDED_TRACK_PATHS: list[str] = []\n',
    expected: /^py:routes\/api_read_asgi_routes\.py#album_opinions_crowd_read_reserved: \d+ reachable hazard\(s\) need a runtime contract \(.*Path\.exists at music_app\/routes\/api_read_asgi_routes\.py:\d+/,
  },
  {
    id: 'BI-07 gallery rebuild queued as a lambda through a helper parameter (helper-launched work was invisible)',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: "        payload = await request.json()\n        if not isinstance(payload, dict):\n            raise LogHistoryQueryError('Invalid history export request')\n",
    replacement: "        payload = await request.json()\n        if not isinstance(payload, dict):\n            raise LogHistoryQueryError('Invalid history export request')\n"
      + '        _seeded_queue(_app_config(request), "rebuild", lambda: _seeded_rebuild_gallery(_app_config(request)))\n',
    prelude: '_SEEDED_QUEUE_POOL = ThreadPoolExecutor(max_workers=1)\n\n\ndef _seeded_queue(config, key, action):\n    return _SEEDED_QUEUE_POOL.submit(action)\n\n\n'
      + 'def _seeded_rebuild_gallery(config):\n    return None\n',
    expected: /^unregistered entrypoint py:music_app\/routes\/api_read_asgi_routes\.py#_seeded_rebuild_gallery:background:executor$/,
  },
  {
    // Owner, 12-04 ("alias by key"): a request loaded the library's whole relation alias map (about 19k names) to
    // group the few artists it showed; a cache miss cost 640 ms of a search on the owner's library.
    id: 'BI-18 suggested tag validation that loads the whole relation alias map instead of its names by key',
    language: 'py',
    file: 'music_app/services/library_browse_postgres.py',
    anchor: '            relation_alias_maps = self._load_keyed_alias_maps(connection=connection)\n            include_alias_names(relation_alias_maps, artist_names)\n',
    replacement: '            relation_alias_maps = self._load_relation_alias_maps(connection=connection)\n            include_alias_names(relation_alias_maps, artist_names)\n',
    expected: /^rejected BI-18 whole-alias-map:_load_relation_alias_maps at music_app\/services\/library_browse_postgres\.py:\d+ from py:music_app\/routes\/[^ ]+:route:/,
  },
  {
    // Owner, 12-04 ("updated on the fly, even with restore case"): a quick scan's end rebuilt whole gallery scopes
    // (whole alias map, whole membership snapshot) whenever a startup preparation had published behind it.
    id: 'BI-18 quick scan end that rebuilds the gallery scopes instead of catching their headers up by key',
    language: 'py',
    file: 'music_app/services/gallery_projection_postgres.py',
    anchor: '            result = catch_up.catch_up_lagging_headers(connection, config, read_current_keys=tried > 0)\n',
    replacement: '            result = ensure_gallery_projection_ready(config) or catch_up.catch_up_lagging_headers(connection, config, read_current_keys=tried > 0)\n',
    expected: /^rejected BI-04 forbidden-work:py:music_app\/services\/gallery_projection_postgres\.py#_ensure_gallery_projection_ready at .* from py:music_app\/services\/gallery_projection_postgres\.py#refresh_gallery_after_quick_scan:refresh:name/,
  },
  {
    // Owner, 12-04: the status poll notices a live restore, but only schedules the coverage check; run inline, every
    // polling tab would read and write the catch-up on its request.
    id: 'BI-18 status poll that runs the gallery coverage check inline instead of scheduling it',
    language: 'py',
    file: 'music_app/services/gallery_membership_catch_up.py',
    anchor: '    _EXECUTOR.submit(check_coverage, dict(config), connect)\n',
    replacement: '    check_coverage(dict(config), connect)\n',
    expected: /^rejected BI-04 forbidden-work:py:music_app\/services\/gallery_membership_catch_up\.py#check_coverage at .* from py:music_app\/routes\/api_read_asgi_routes\.py#status:route:GET \/status/,
  },
  {
    // Owner, 12-04: the relation drain realigned a header behind the journal from a whole-scope snapshot.
    id: 'BI-18 relation drain that republishes a lagging gallery scope from a whole snapshot',
    language: 'py',
    file: 'music_app/services/gallery_membership_catch_up.py',
    anchor: '    if uncovered:\n',
    replacement: '    if uncovered:\n        gallery._republish_headers_from_snapshot(connection, context, None, uncovered, {}, "behind")\n',
    expected: /^rejected BI-04 forbidden-work:py:music_app\/services\/gallery_projection_postgres\.py#_republish_headers_from_snapshot at .* from py:music_app\/services\/scoped_relation_projection\.py#publish_affected_relation_projection:publisher:name/,
  },
  {
    // Background work out of the server process (design slice 1, owner 12-09): a route only enqueues a job; one that
    // ran a job handler itself would put the background work back on the request path it was moved off.
    id: 'BI-19 status read that runs a background job handler inline instead of enqueueing it',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    # Where background work runs, its workers and its live jobs',
    replacement: '    _seeded_rebuild_job(None)\n    # Where background work runs, its workers and its live jobs',
    prelude: 'from music_app.worker.runner import JobKind as _SeededJobKind\n\n\ndef _seeded_rebuild_job(context):\n    return None\n\n\n'
      + 'def _seeded_register(registry):\n    registry.add_kind(_SeededJobKind("seeded.rebuild", "projections", _seeded_rebuild_job))\n',
    expected: /^rejected BI-19 job-handler:py:music_app\/routes\/api_read_asgi_routes\.py#_seeded_rebuild_job at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#status:route:GET \/status/,
  },
  {
    // Owner, 11-18 (PR #107): every page render read layout settings through a new connection, 112-590 ms each.
    id: 'BI-15 page render whose layout repository opens its own Postgres connection instead of leasing the pool',
    language: 'py',
    file: 'music_app/services/client_layout_preferences.py',
    anchor: 'from music_app.services.postgres_connections import pooled_connection as _connect\n',
    replacement: '\n\ndef _connect(database_url: str):\n    return _seeded_psycopg.connect(database_url)\n',
    prelude: 'import psycopg as _seeded_psycopg\n',
    expected: /^rejected BI-15 database-connect-per-request:psycopg\.connect at music_app\/services\/client_layout_preferences\.py:\d+ from py:music_app\/[^ ]+:route:GET \/ via .*_connect$/,
  },
  {
    // Owner, 11-18 (PR #107): the preview storage state, polled every 60 s (every 2 s during a move), opened a connection per tick.
    id: 'BI-15 polled preview storage read that opens its own Postgres connection per tick',
    language: 'py',
    file: 'music_app/services/generated_preview_storage_postgres.py',
    anchor: 'def _connect(database_url: str):\n    return _leased_connection(database_url)\n',
    replacement: 'def _connect(database_url: str):\n    return _lock_session_connect(database_url)\n',
    expected: /^rejected BI-15 database-connect-per-request:psycopg\.connect at music_app\/services\/generated_preview_storage_postgres\.py:\d+ from py:music_app\/routes\/admin_asgi\.py#get_preview_storage:route:GET \/admin\/server\/preview-storage via /,
  },
  {
    // The save's prevalidator reaches its caller inside **options, through a spread and a forwarded
    // **kwargs. A full preparation there (#65's gallery rebuild before a save) was never reported.
    id: 'BI-04 tag save prevalidation, passed inside unpacked options, that rebuilds the library',
    language: 'py',
    file: 'music_app/services/cache.py',
    anchor: '    return _select_runtime_scan_cache_adapter(config).validate_structural_tag_edit(\n',
    replacement: '    _seeded_prevalidation_rebuild([], config)\n    return _select_runtime_scan_cache_adapter(config).validate_structural_tag_edit(\n',
    prelude: 'from music_app.services.relations import build_relation_views as _seeded_prevalidation_rebuild\n',
    expected: /^rejected BI-04 library-scale:py:music_app\/services\/relations\.py#build_relation_views at music_app\/services\/relations\.py:\d+ from py:music_app\/routes\/api_wave_a_asgi_routes\.py#utilities_edit_tags:route:POST \/utilities\/edit-tags via .*validate_structural_tag_edit_for_config/,
  },
  {
    id: 'BI-04 background reconciler that rebuilds every relation view without a batching contract',
    language: 'py',
    file: 'music_app/services/cover_lookup_tasks.py',
    anchor: '    claimed_at = monotonic()\n    with _STALE_COVER_LOOKUP_RECONCILIATION_LOCK:\n',
    replacement: '    claimed_at = monotonic()\n    _seeded_build_relation_views([], config)\n    with _STALE_COVER_LOOKUP_RECONCILIATION_LOCK:\n',
    prelude: 'from music_app.services.relations import build_relation_views as _seeded_build_relation_views\n',
    expected: /^py:services\/cover_lookup_tasks\.py#_reconcile_stale_cover_lookup_tasks: \d+ reachable hazard\(s\) need a runtime contract \(.*library-scale:py:music_app\/services\/relations\.py#build_relation_views at /,
  },
  {
    id: 'BI-04 read route that scans every album in the in-memory library state',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    return JSONResponse({"ok": True, "loops": [project_loop_for_client(item)',
    replacement: '    library_state = request.app.state.library_state\n'
      + '    [album for album in library_state.get("albums", []) if getattr(album, "loops", None)]\n'
      + '    return JSONResponse({"ok": True, "loops": [project_loop_for_client(item)',
    // A route never walks the whole in-memory library (audit 2026-12-09, H24/H25): rejected, not contracted.
    expected: /^rejected BI-04 library-state-scan:albums at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#utilities_loops:route:GET \/utilities\/loops/,
  },
  {
    // Audit 2026-12-09 H25: confirming one missing album's removal rebuilt the list of every in-memory album.
    id: 'BI-04 a route dropping one album by copying every in-memory album',
    language: 'py',
    file: 'music_app/routes/api_wave_a_asgi_routes.py',
    anchor: '    from music_app.services.policy_asgi import can_browse_server_folders\n    await root_request_scope(request)\n',
    replacement: '    from music_app.services.policy_asgi import can_browse_server_folders\n    await root_request_scope(request)\n'
      + '    _seeded_state = request.app.state.library_state\n'
      + '    _seeded_state["albums"] = [album for album in _seeded_state.get("albums", []) if album is not path]\n',
    expected: /^rejected BI-04 library-state-scan:albums at music_app\/routes\/api_wave_a_asgi_routes\.py:\d+ from py:music_app\/routes\/api_wave_a_asgi_routes\.py#library_settings_browse:route:GET \/library-settings\/browse$/,
  },
  {
    // Audit 2026-12-09 (H3, H13, H14): a statement that aggregates every album returns one row, so a contract that
    // counts returned rows passes it. A request that reads library tables must budget the table rows Postgres read.
    id: 'BI-20 a contracted route reading library tables without a scanned-rows budget',
    language: 'py',
    file: 'music_app/routes/api_wave_a_asgi_routes.py',
    anchor: '    return JSONResponse({"ok": True, **await run_in_threadpool(bounded_directories, config, path)})\n',
    replacement: '    _seeded_album_count(config)\n'
      + '    return JSONResponse({"ok": True, **await run_in_threadpool(bounded_directories, config, path)})\n',
    prelude: 'def _seeded_album_count(config):\n'
      + '    return "select count(*) from library.local_albums albums join library.local_tracks tracks on tracks.album_id = albums.id"\n',
    expected: /^py:routes\/api_wave_a_asgi_routes\.py#library_settings_browse: reads library tables \(library-sql:local_albums at music_app\/routes\/api_wave_a_asgi_routes\.py:\d+.*\); its contract must budget scanned_rows$/,
  },
  {
    // An event-loop task started outside any route (a worker's start()) runs its loop on the loop
    // thread, so it is an entrypoint of its own whatever its name.
    id: 'BI-07 event-loop task loop that escapes name-based background discovery',
    language: 'py',
    file: 'music_app/routes/library_data_corrections_asgi.py',
    anchor: '        self._task = asyncio.create_task(self._run(), name="albumhaven-library-data-corrections")\n',
    replacement: '        self._task = asyncio.create_task(self._run(), name="albumhaven-library-data-corrections")\n        _seeded_asyncio.create_task(_seeded_drain_forever())\n',
    prelude: 'import asyncio as _seeded_asyncio\n\n\nasync def _seeded_drain_forever():\n    while True:\n        await _seeded_asyncio.sleep(1)\n',
    expected: /^unregistered entrypoint py:music_app\/routes\/library_data_corrections_asgi\.py#_seeded_drain_forever:background:task$/,
  },
  {
    // The same task loop blocking: BI-08 judges it as it judges an async route.
    id: 'BI-08 event-loop task loop sleeping on the loop thread',
    language: 'py',
    file: 'music_app/services/auth_welcome_worker.py',
    anchor: '            self.task = asyncio.create_task(self._run(), name="albumhaven-welcome-retry")\n',
    replacement: '            self.task = asyncio.create_task(self._run(), name="albumhaven-welcome-retry")\n            asyncio.ensure_future(_seeded_retry_forever())\n',
    prelude: 'import time as _seeded_time\n\n\nasync def _seeded_retry_forever():\n    while True:\n        _seeded_time.sleep(5)\n',
    expected: /^rejected BI-08 event-loop-blocking:sleep:time\.sleep@music_app\/services\/auth_welcome_worker\.py:\d+ at music_app\/services\/auth_welcome_worker\.py:\d+ from py:music_app\/services\/auth_welcome_worker\.py#_seeded_retry_forever:background:task$/,
  },
  {
    id: 'BI-07 thread target that escapes name-based background discovery',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    headers = {"Cache-Control": "no-store"}\n',
    replacement: '    headers = {"Cache-Control": "no-store"}\n    threading.Thread(target=_seeded_rebuild_library, daemon=True).start()\n',
    prelude: 'import threading\n\n\ndef _seeded_rebuild_library():\n    return None\n',
    expected: /^unregistered entrypoint py:music_app\/routes\/api_read_asgi_routes\.py#_seeded_rebuild_library:background:thread$/,
  },
  {
    // An async route that runs the file-backed Home build on the event loop
    // serves no other request until the build finishes. home_data is already
    // async and hands its build to the thread pool; the defect calls it inline.
    id: 'BI-08 Home builder called directly inside async def home_data',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '        payload = await run_in_threadpool(_build_home_data_payload, request, request_started_at)\n',
    replacement: '        payload = _build_home_data_payload(request, request_started_at)\n',
    expected: /^rejected BI-08 event-loop-blocking:\w+:\S+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#home_data:route:GET \/home-data via _build_home_data_payload > /,
  },
  {
    id: 'BI-08 async route that builds the Home payload directly on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: '    scope = await history_scope_for_request(request)\n    try:\n        fields = ',
    replacement: '    scope = await history_scope_for_request(request)\n'
      + '    build_home_payload(query_args=_AsgiQueryArgs(request.query_params), config=_app_config(request), logger=_app_logger(request), library_state=_library_state(request), client_surface_class="desktop")\n'
      + '    try:\n        fields = ',
    // The routes no longer import the in-memory Home builder; the defect brings it back.
    prelude: 'from music_app.services.view_payloads import build_home_payload\n',
    expected: /^rejected BI-08 event-loop-blocking:\w+:\S+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#utilities_log_history:route:GET \/utilities\/log-history via build_home_payload > /,
  },
  {
    id: 'BI-08 async route reaching psycopg connect through a sync helper chain',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def album_notes_create_reserved() -> JSONResponse:\n',
    replacement: 'async def album_notes_create_reserved() -> JSONResponse:\n    _seeded_note_count()\n',
    prelude: 'import psycopg as _seeded_psycopg\n\n\ndef _seeded_note_count():\n    return _seeded_note_rows("postgresql://seeded")\n\n\n'
      + 'def _seeded_note_rows(database_url):\n    with _seeded_psycopg.connect(database_url) as connection:\n        return connection.execute("select 1").fetchall()\n',
    expected: /^rejected BI-08 event-loop-blocking:database:psycopg\.connect@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#album_notes_create_reserved:route:POST \/album-notes via _seeded_note_count > _seeded_note_rows$/,
  },
  {
    // A log-history write on the event loop: `append` shares a builtin list
    // method's name, so it was followed only once its receiver, a constructor
    // call of an app class, resolved.
    id: 'BI-08 async route reaching a connection through a container-named method on a constructed adapter',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def album_note_replies_create_reserved() -> JSONResponse:\n',
    replacement: 'async def album_note_replies_create_reserved() -> JSONResponse:\n'
      + '    _SeededHistoryAdapter({}).append({"action": "seeded"}, scope=None)\n',
    prelude: 'from music_app.services.log_history_postgres import LogHistoryPostgresAdapter as _SeededHistoryAdapter\n',
    expected: /^rejected BI-08 event-loop-blocking:database:\S+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#album_note_replies_create_reserved:route:POST \/album-note-replies via LogHistoryPostgresAdapter\.append/,
  },
  {
    // `Path(path).resolve()` per requested track is filesystem work; on the
    // event loop a burst of such requests stalls every other request.
    id: 'BI-08 async route resolving each requested path on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def album_notes_mutate_reserved(note_ref: str) -> JSONResponse:\n',
    replacement: 'async def album_notes_mutate_reserved(note_ref: str) -> JSONResponse:\n    _seeded_reservation_keys([note_ref])\n',
    prelude: 'from pathlib import Path\n\n\ndef _seeded_reservation_keys(track_paths):\n'
      + '    return {str(Path(path).resolve()) for path in track_paths}\n',
    expected: /^rejected BI-08 event-loop-blocking:filesystem:Path\.resolve@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#album_notes_mutate_reserved:route:DELETE \/album-notes\/\{note_ref\} via _seeded_reservation_keys$/,
  },
  {
    id: 'BI-08 async route removing a folder tree on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def companies_read_reserved(request: Request, company_ref: str) -> JSONResponse:\n',
    replacement: 'async def companies_read_reserved(request: Request, company_ref: str) -> JSONResponse:\n    _seeded_shutil.rmtree(company_ref)\n',
    prelude: 'import shutil as _seeded_shutil\n',
    expected: /^rejected BI-08 event-loop-blocking:filesystem:shutil\.rmtree@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#companies_read_reserved:route:GET \/companies\/\{company_ref\}$/,
  },
  {
    // Run 51058187926: an async route logged a failed read with `exc_info=True`; formatting that traceback read
    // every frame's source file (linecache) on the event loop, 256 ms on a cold runner with 16 ms of CPU.
    id: 'BI-08 async route logging a caught exception with its traceback on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def works_read_reserved(work_ref: str) -> JSONResponse:\n',
    replacement: 'async def works_read_reserved(work_ref: str) -> JSONResponse:\n'
      + '    try:\n        _seeded_work_count(work_ref)\n    except Exception:\n'
      + '        logging.getLogger(__name__).warning("The work could not be read.", exc_info=True)\n',
    prelude: '\n\ndef _seeded_work_count(work_ref):\n    return int(work_ref)\n',
    expected: /^rejected BI-08 event-loop-blocking:traceback:logging\.exc_info@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#works_read_reserved:route:GET \/works\/\{work_ref\}$/,
  },
  {
    // `.exception()` logs the caught traceback too.
    id: 'BI-08 async route logging with exception() on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def album_note_replies_mutate_reserved(reply_ref: str) -> JSONResponse:\n',
    replacement: 'async def album_note_replies_mutate_reserved(reply_ref: str) -> JSONResponse:\n'
      + '    try:\n        int(reply_ref)\n    except ValueError:\n'
      + '        _app_logger_seeded.exception("The reply could not be read.")\n',
    prelude: '\n_app_logger_seeded = logging.getLogger("seeded")\n',
    expected: /^rejected BI-08 event-loop-blocking:traceback:logging\.exception@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#album_note_replies_mutate_reserved:route:\w+ \/album-note-replies\/\{reply_ref\}$/,
  },
  {
    // A sync helper the route calls formats the traceback itself.
    id: 'BI-08 async route formatting a traceback through a sync helper',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def album_opinions_crowd_read_reserved(album_ref: str) -> JSONResponse:\n',
    replacement: 'async def album_opinions_crowd_read_reserved(album_ref: str) -> JSONResponse:\n    _seeded_failure_text()\n',
    prelude: 'import traceback as _seeded_traceback\n\n\ndef _seeded_failure_text():\n    return _seeded_traceback.format_exc()\n',
    expected: /^rejected BI-08 event-loop-blocking:traceback:traceback\.format_exc@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#album_opinions_crowd_read_reserved:route:GET \/album-opinions\/[^ ]+ via _seeded_failure_text$/,
  },
  {
    id: 'BI-08 async route deleting a file through os on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def companies_read_reserved(request: Request, company_ref: str) -> JSONResponse:\n',
    replacement: 'async def companies_read_reserved(request: Request, company_ref: str) -> JSONResponse:\n    _seeded_os.remove(company_ref)\n',
    prelude: 'import os as _seeded_os\n',
    expected: /^rejected BI-08 event-loop-blocking:filesystem:os\.remove@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#companies_read_reserved:route:GET \/companies\/\{company_ref\}$/,
  },
  {
    id: 'BI-08 async route creating a folder through a path on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def companies_read_reserved(request: Request, company_ref: str) -> JSONResponse:\n',
    replacement: 'async def companies_read_reserved(request: Request, company_ref: str) -> JSONResponse:\n    _SeededPath(company_ref).mkdir(parents=True)\n',
    prelude: 'from pathlib import Path as _SeededPath\n',
    expected: /^rejected BI-08 event-loop-blocking:filesystem:Path\.mkdir@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#companies_read_reserved:route:GET \/companies\/\{company_ref\}$/,
  },
  {
    id: 'BI-08 async route constructing an app class whose __init__ reads a file',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def works_read_reserved(work_ref: str) -> JSONResponse:\n',
    replacement: 'async def works_read_reserved(work_ref: str) -> JSONResponse:\n    _SeededLoader(work_ref)\n',
    prelude: 'class _SeededLoader:\n    def __init__(self, path):\n        self.text = open(path).read()\n\n\n',
    expected: /^rejected BI-08 event-loop-blocking:filesystem:open@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#works_read_reserved:route:GET \/works\/\{work_ref\} via _SeededLoader\.__init__$/,
  },
  {
    // update is also a dict method: the receiver resolves through the factory that returns it.
    id: 'BI-08 async route calling a container-named method on an object a factory returns',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def soundtracks_read_reserved(request: Request, soundtrack_ref: str) -> JSONResponse:\n',
    replacement: 'async def soundtracks_read_reserved(request: Request, soundtrack_ref: str) -> JSONResponse:\n'
      + '    repository = _seeded_repository(request)\n    repository.update(soundtrack_ref)\n',
    prelude: 'import psycopg as _seeded_pg\n\n\nclass _SeededRepository:\n    def update(self, value):\n'
      + '        with _seeded_pg.connect(value) as connection:\n            connection.execute("select 1")\n\n\n'
      + 'def _seeded_repository(request):\n    return _SeededRepository()\n\n\n',
    expected: /^rejected BI-08 event-loop-blocking:database:psycopg\.connect@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#soundtracks_read_reserved:route:GET \/soundtracks\/\{soundtrack_ref\} via _SeededRepository\.update$/,
  },
  {
    id: 'BI-08 async route calling blocking work through a module-level alias',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def people_read_reserved(request: Request, person_ref: str) -> JSONResponse:\n',
    replacement: 'async def people_read_reserved(request: Request, person_ref: str) -> JSONResponse:\n    _SEEDED_READ(person_ref)\n',
    prelude: 'def _seeded_read(path):\n    return open(path).read()\n\n\n_SEEDED_READ = _seeded_read\n',
    expected: /^rejected BI-08 event-loop-blocking:filesystem:open@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#people_read_reserved:route:GET \/people\/\{person_ref\} via _seeded_read$/,
  },
  {
    id: 'BI-08 async route calling blocking work through a module-level dispatch table',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def album_opinions_crowd_read_reserved(album_ref: str) -> JSONResponse:\n',
    replacement: 'async def album_opinions_crowd_read_reserved(album_ref: str) -> JSONResponse:\n    _SEEDED_HANDLERS["read"](album_ref)\n',
    prelude: 'def _seeded_handler(path):\n    return open(path).read()\n\n\n_SEEDED_HANDLERS = {"read": _seeded_handler}\n',
    expected: /^rejected BI-08 event-loop-blocking:filesystem:open@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#album_opinions_crowd_read_reserved:route:GET \/album-opinions\/\{album_ref\}\/crowd via _seeded_handler$/,
  },
  {
    id: 'BI-08 async route waiting on a threading event on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def album_note_replies_mutate_reserved(reply_ref: str) -> JSONResponse:\n',
    replacement: 'async def album_note_replies_mutate_reserved(reply_ref: str) -> JSONResponse:\n    _SEEDED_READY.wait(1)\n',
    prelude: 'import threading as _seeded_threading\n\n\n_SEEDED_READY = _seeded_threading.Event()\n',
    expected: /^rejected BI-08 event-loop-blocking:wait:Event\.wait@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#album_note_replies_mutate_reserved:route:(PATCH|DELETE) \/album-note-replies\/\{reply_ref\}$/,
  },
  {
    id: 'BI-05 root settings reloaded through a new connection per requested path',
    language: 'py',
    file: 'music_app/routes/api_wave_c_asgi_routes.py',
    anchor: 'def news_center_preferences(request: Request) -> JSONResponse:\n',
    replacement: 'def news_center_preferences(request: Request) -> JSONResponse:\n'
      + '    [_seeded_track_root(_app_config(request), path) for path in request.query_params.getlist("path")]\n',
    prelude: 'from music_app.services.library_roots import load_library_root_settings as _seeded_load_roots\n\n\n'
      + 'def _seeded_track_root(config, path):\n    return _seeded_load_roots(config)\n',
    expected: /^rejected BI-05 database-connect-per-item:\S+ at music_app\/routes\/api_wave_c_asgi_routes\.py:\d+ from py:music_app\/routes\/api_wave_c_asgi_routes\.py#news_center_preferences:route:GET \/news-center\/preferences via _seeded_track_root > /,
  },
  {
    // The repair route scanned every album through `st = get_state()`: the
    // receiver is library state by evidence (a getter returning
    // `request.app.state.library_state`), not by its name.
    id: 'BI-04 library-state scan through an injected getter and a renamed receiver',
    language: 'py',
    file: 'music_app/routes/api_wave_c_asgi_routes.py',
    anchor: 'def recent_discovery_lookups(request: Request) -> JSONResponse:\n',
    replacement: 'def recent_discovery_lookups(request: Request) -> JSONResponse:\n'
      + '    _seeded_album_count(get_state=lambda: _seeded_state(request))\n',
    prelude: 'def _seeded_state(request):\n    return request.app.state.library_state\n\n\n'
      + 'def _seeded_album_count(*, get_state):\n    st = get_state()\n    return sum(1 for album in st["albums"] if album)\n',
    // A route's whole in-memory library scan is rejected outright, not left to a contract.
    expected: /^rejected BI-04 library-state-scan:albums at music_app\/routes\/api_wave_c_asgi_routes\.py:\d+ from py:music_app\/routes\/api_wave_c_asgi_routes\.py#recent_discovery_lookups:route:GET \/discovery-lookups\/recent via _seeded_album_count$/,
  },
  {
    // The cover pass snapshot copied the whole file cache through
    // `cache if selected is None else subset`: a conditional expression
    // hid the registered collection from the scan.
    id: 'BI-04 library-state collection chosen by a conditional expression',
    language: 'py',
    file: 'music_app/routes/api_wave_c_asgi_routes.py',
    anchor: 'def discovery_lookup_detail(request: Request, lookup_ref: str) -> JSONResponse:\n',
    replacement: 'def discovery_lookup_detail(request: Request, lookup_ref: str) -> JSONResponse:\n'
      + '    _seeded_cover_snapshot(request.app.state.library_state, None)\n',
    prelude: 'def _seeded_cover_snapshot(library_state, selected):\n'
      + '    source = library_state.get("file_cache") or {} if selected is None else selected\n'
      + '    return {path: dict(entry) for path, entry in source.items()}\n',
    // A route's whole in-memory library scan is rejected outright, not left to a contract.
    expected: /^rejected BI-04 library-state-scan:file_cache at music_app\/routes\/api_wave_c_asgi_routes\.py:\d+ from py:music_app\/routes\/api_wave_c_asgi_routes\.py#discovery_lookup_detail:route:GET \/discovery-lookups\/\{lookup_ref\} via _seeded_cover_snapshot$/,
  },
  {
    // A structural tag save's finalizer that resolves the cover path of every
    // cached file (on a network share, minutes per save), reached through
    // `_post_commit_value(..., lambda:
    // state_guard(refresh_runtime_state))`, a getter passed through
    // `**kwargs`, and a sibling closure. The pre-0211ed0bf shape: the whole
    // live file cache is the candidate set and every entry is resolved.
    id: 'BI-04 a structural save finalizer resolving every cached file cover path',
    language: 'py',
    file: 'music_app/services/save_tasks.py',
    anchor: '                        candidate_paths=affected_album_track_paths(\n'
      + '                            st,\n'
      + '                            previous_file_cache,\n'
      + '                            current_file_cache,\n'
      + '                            inherited_paths,\n'
      + '                            current_separate_release_keys,\n'
      + '                        ),\n',
    replacement: '                        candidate_paths=st.get("file_cache", {}) or {},\n',
    also: [[
      '        for path in candidate_paths\n'
        + '        if album_identity(entry := file_cache.get(path)) in inherited_albums\n'
        + '        and cover_identity(entry) in inherited_identities\n',
      '        for path in candidate_paths\n'
        + '        if album_identity(entry := file_cache.get(path)) is not None\n'
        + '        and cover_identity(entry) in inherited_identities\n',
    ], [
      // The historical defect resolved each cover path on disk; the cover identity is lexical since 2026-12-08.
      '        return local_path_key(cover_path)\n',
      '        return os.path.normcase(str(Path(cover_path).resolve(strict=False)))\n',
    ]],
    expected: /^rejected BI-04 library-state-scan-io:file_cache \(Path\.resolve@music_app\/services\/save_tasks\.py:\d+\) at music_app\/services\/save_tasks\.py:\d+ from py:music_app\/services\/save_tasks\.py#finalize_structural_tag_edit_save_task:background:executor via .*refresh_runtime_state > _structurally_inherited_cover_entries.* \(work class affected-set cannot do per-item I\/O over the whole library state\)$/,
  },
  {
    // A pasted album link expands through provider helpers that log per URL
    // and per probe. Handing them the history-writing app logger makes every
    // logged event open its own log-history connection: one request, N
    // connections. The logger arrives as a plain function argument.
    id: 'BI-05 a history-writing logger passed as an argument to per-URL provider helpers',
    language: 'py',
    file: 'music_app/services/cover_manual_links.py',
    anchor: '                extract_album_page_metadata=cover_provider_fallback_web.extract_genius_album_page_metadata,\n'
      + '                log_event=cover_provider_runtime.log_provider_event,\n',
    replacement: '                extract_album_page_metadata=cover_provider_fallback_web.extract_genius_album_page_metadata,\n'
      + '                log_event=_seeded_log_history_event,\n',
    prelude: 'from music_app.services.log_history import append_log_history as _seeded_append_log_history\n\n\n'
      + 'def _seeded_log_history_event(config, logger, action, **fields):\n'
      + '    _seeded_append_log_history(config, {"action": action, **fields})\n',
    expected: /^rejected BI-05 database-connect-per-item:\S+log_history_postgres\.py:\d+ at music_app\/services\/cover_manual_links\.py:\d+ from py:music_app\/routes\/api_wave_d_asgi_routes\.py#utilities_cover_lookup_add_remote:route:POST \/utilities\/cover-lookup\/add-remote via .*_seeded_log_history_event > /,
  },
  {
    // A store whose methods open a pooled connection (`with self._connect(...)
    // as connection: connection.execute(...)`), called on the event loop. The
    // store's module imports no database driver, and another app class also
    // defines `execute`, so the evidence is the pooled-connection import and
    // the `with` binding, not the method name.
    id: 'BI-08 a pooled-connection store queried on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def people_read_reserved(request: Request, person_ref: str) -> JSONResponse:\n',
    replacement: 'async def people_read_reserved(request: Request, person_ref: str) -> JSONResponse:\n'
      + '    request.app.state.cover_reference_store.is_named_cover(1, person_ref)\n',
    expected: /^rejected BI-08 event-loop-blocking:database:db\.(execute|fetchone)@music_app\/services\/cover_references\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#people_read_reserved:route:GET \/people\/\{person_ref\} via CoverReferenceStore\.is_named_cover$/,
  },
  {
    id: 'BI-08 a statement on a pool connection bound by a with block on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def soundtracks_read_reserved(request: Request, soundtrack_ref: str) -> JSONResponse:\n',
    replacement: 'async def soundtracks_read_reserved(request: Request, soundtrack_ref: str) -> JSONResponse:\n'
      + '    with request.app.state.pool.connection() as connection:\n'
      + '        connection.execute("select 1")\n',
    expected: /^rejected BI-08 event-loop-blocking:database:db\.execute@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#soundtracks_read_reserved:route:GET \/soundtracks\/\{soundtrack_ref\}$/,
  },
  {
    // A save finalizer's cache merge that runs one statement per cached file.
    id: 'BI-04 a save finalizer running one statement per cached file',
    language: 'py',
    file: 'music_app/services/library_album_index.py',
    anchor: '    file_cache = library_state.get("file_cache")\n    if not isinstance(file_cache, dict):\n',
    replacement: '    with library_state["pool"].connection() as connection:\n'
      + '        for path in library_state["file_cache"]:\n'
      + '            connection.execute("select %s", (path,))\n'
      + '    file_cache = library_state.get("file_cache")\n    if not isinstance(file_cache, dict):\n',
    expected: /^rejected BI-04 library-state-scan-io:file_cache \(db\.execute@music_app\/services\/library_album_index\.py:\d+\) at music_app\/services\/library_album_index\.py:\d+ from py:music_app\/services\/save_tasks\.py#finalize_structural_tag_edit_save_task:background:executor via .* \(work class affected-set cannot do per-item I\/O over the whole library state\)$/,
  },
  {
    // A blocking callable handed through an intermediate helper before it runs.
    id: 'BI-08 a blocking function passed through a helper that hands it to another',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def works_read_reserved(work_ref: str) -> JSONResponse:\n',
    replacement: 'async def works_read_reserved(work_ref: str) -> JSONResponse:\n    _seeded_outer(_seeded_block)\n',
    prelude: 'import time as _seeded_time\n\n\ndef _seeded_inner(action):\n    return action()\n\n\n'
      + 'def _seeded_outer(action):\n    return _seeded_inner(action)\n\n\ndef _seeded_block():\n    _seeded_time.sleep(1)\n',
    expected: /^rejected BI-08 event-loop-blocking:sleep:time\.sleep@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#works_read_reserved:route:GET \/works\/\{work_ref\} via _seeded_block$/,
  },
  {
    // The Last.fm retry worker holds this lock across provider calls.
    id: 'BI-08 a thread lock taken on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def album_opinions_crowd_read_reserved(album_ref: str) -> JSONResponse:\n',
    replacement: 'async def album_opinions_crowd_read_reserved(album_ref: str) -> JSONResponse:\n'
      + '    with _seeded_retry_lock:\n        pass\n',
    prelude: 'from music_app.services.lastfm_retry import _RETRY_LOCK as _seeded_retry_lock\n',
    expected: /^rejected BI-08 event-loop-blocking:wait:Lock\.acquire@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#album_opinions_crowd_read_reserved:route:GET \/album-opinions\/\{album_ref\}\/crowd$/,
  },
  {
    // 0.11.45 (PR #113): the Edit Tags intent held its session advisory lock on a shared request lease.
    id: 'BI-15 session advisory lock taken on a lease the next request borrows',
    language: 'py',
    file: 'music_app/services/tag_edit_intents_postgres.py',
    anchor: '        self._lock_connect = connect or session_connection\n',
    replacement: '        self._lock_connect = connect or _connect\n',
    expected: /^rejected BI-15 session-state-on-shared-connection:advisory-lock at music_app\/services\/tag_edit_intents_postgres\.py:\d+ from py:music_app\/services\/tag_edit_intents_postgres\.py#_TagEditIntentLease\._acquire$/,
  },
  {
    // The family of 0.11.45's autocommit leak, in the form the pool cannot restore.
    id: 'BI-15 session setting changed on a shared lease',
    language: 'py',
    file: 'music_app/services/listen_history.py',
    anchor: '        connection.autocommit = True\n',
    replacement: '        connection.autocommit = True\n        connection.execute("set statement_timeout = 0")\n',
    expected: /^rejected BI-15 session-state-on-shared-connection:set at music_app\/services\/listen_history\.py:\d+ from py:music_app\/services\/listen_history\.py#listen_history_connection$/,
  },
  {
    id: 'BI-08 waiting for executor futures on the event loop',
    language: 'py',
    file: 'music_app/routes/api_read_asgi_routes.py',
    anchor: 'async def album_notes_mutate_reserved(note_ref: str) -> JSONResponse:\n',
    replacement: 'async def album_notes_mutate_reserved(note_ref: str) -> JSONResponse:\n'
      + '    _seeded_futures.wait([_seeded_futures.ThreadPoolExecutor().submit(len, note_ref)])\n',
    prelude: 'import concurrent.futures as _seeded_futures\n',
    expected: /^rejected BI-08 event-loop-blocking:wait:concurrent\.futures\.wait@music_app\/routes\/api_read_asgi_routes\.py:\d+ at music_app\/routes\/api_read_asgi_routes\.py:\d+ from py:music_app\/routes\/api_read_asgi_routes\.py#album_notes_mutate_reserved:route:(PATCH|DELETE) \/album-notes\/\{note_ref\}$/,
  },
  {
    // Reported 2026-11-21 (backlog case 31): Cover Look Up opened very slowly after a cover save.
    // Each save copied the whole file cache and walked every album for the saved tracks.
    id: 'BI-04 a cover save copying the library file cache',
    language: 'py',
    file: 'music_app/services/cover_state.py',
    anchor: '    merge_file_cache_entries(library_state, updated_entries)\n'
      + '    for album in library_album_index(library_state).albums_with_any_track(updated_entries):\n',
    replacement: '    library_state["file_cache"] = {**dict(library_state.get("file_cache", {}) or {}), **updated_entries}\n'
      + '    for album in library_album_index(library_state).albums_with_any_track(updated_entries):\n',
    expected: /^rejected BI-04 library-state-scan:file_cache at music_app\/services\/cover_state\.py:\d+ from py:music_app\/routes\/api_wave_d_asgi_routes\.py#utilities_cover_lookup_pasted_image_save:route:/,
  },
  {
    id: 'BI-04 a cover save walking every album to find the saved one',
    language: 'py',
    file: 'music_app/services/cover_state.py',
    anchor: '    for album in library_album_index(library_state).albums_with_any_track(normalized_paths):\n',
    replacement: '    for album in list(library_state.get("albums", []) or []):\n',
    expected: /^rejected BI-04 library-state-scan:albums at music_app\/services\/cover_state\.py:\d+ from py:music_app\/routes\/api_wave_d_asgi_routes\.py#utilities_cover_lookup_local_select:route:/,
  },
  {
    id: 'BI-04 a cover save dropping every utility projection',
    language: 'py',
    file: 'music_app/services/cover_state.py',
    anchor: '    from music_app.services.problematic_albums import drop_problematic_albums_payload_cache\n',
    replacement: '    from music_app.services.problematic_albums import drop_problematic_albums_payload_cache, invalidate_problematic_albums_payload_cache\n'
      + '    invalidate_problematic_albums_payload_cache(library_state)\n',
    expected: /^rejected BI-04 forbidden-work:py:music_app\/services\/library_browse_postgres\.py#invalidate_postgres_utility_projection_cache at .* from py:music_app\/routes\/api_wave_d_asgi_routes\.py#utilities_cover_lookup_pasted_image_save:route:/,
  },
  {
    // The whole-library gallery refresh in place of the keyed journal drain the cover save owns.
    id: 'BI-04 a cover save queuing the full gallery refresh',
    language: 'py',
    file: 'music_app/services/cache.py',
    anchor: '        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain\n\n'
      + '        queue_journaled_relation_drain(config)\n',
    replacement: '        from music_app.services.gallery_projection_postgres import schedule_full_gallery_projection_refresh\n\n'
      + '        schedule_full_gallery_projection_refresh(config)\n',
    expected: /^rejected BI-04 forbidden-work:py:music_app\/services\/gallery_projection_postgres\.py#schedule_full_gallery_projection_refresh at .* from py:music_app\/routes\/api_wave_d_asgi_routes\.py#utilities_cover_lookup_(pasted_image_save|local_select|local_delete):route:/,
  },
  {
    id: 'BI-04 a cover-only watcher commit refreshing every library projection',
    language: 'py',
    file: 'music_app/services/state.py',
    anchor: '        invalidate_targeted_cover_projections(\n            library_state,\n',
    replacement: '        invalidate_targeted_library_projections(\n            library_state,\n            config,\n',
    expected: /^rejected BI-04 forbidden-work:py:music_app\/services\/state\.py#invalidate_targeted_library_projections at .* from py:music_app\/services\/state\.py#(_drain_watcher_cover_refresh_queue:background:while|_refresh_scan_cover_page:refresh:name|_refresh_covers_for_track_paths:refresh:name)/,
  },
  // A planner fence around a set that is then joined (the shape that ran without end on a real library).
  {
    id: 'BI-21 a fenced set joined by a plain join',
    language: 'py',
    file: 'music_app/services/seeded_fenced_set_join.py',
    source: SEEDED_FENCED_SET_JOIN,
    expected: /^rejected BI-21 fenced-set-join \(an "offset 0" subquery joined as a set: key it by the outer row in a lateral, or compute it once in a materialized CTE\) at music_app\/services\/seeded_fenced_set_join\.py:15 from py:music_app\/services\/seeded_fenced_set_join\.py#songs_held_elsewhere_sql$/,
  },
  // Structured file stores. Copies of deleted code, added as modules of their own, so the cases
  // survive the code's removal. The rule judges every runtime module, reachable or not.
  {
    // Before #141: the cover provider cache read its whole JSON file at construction...
    id: 'BI-16 cover search cache reads its whole JSON file at construction',
    language: 'py',
    file: 'music_app/services/seeded_cover_search_cache.py',
    source: SEEDED_COVER_SEARCH_CACHE,
    expected: /^rejected BI-16 structured-file-store:json-with-file-io \(json\.loads with Path\.read_text@\d+\) at music_app\/services\/seeded_cover_search_cache\.py:\d+ from py:music_app\/services\/seeded_cover_search_cache\.py#CoverSearchCache\._read$/,
  },
  {
    // ...and rewrote the whole file through a temporary file on each save.
    id: 'BI-16 cover search cache rewrites its whole JSON file on save',
    language: 'py',
    file: 'music_app/services/seeded_cover_search_cache.py',
    source: SEEDED_COVER_SEARCH_CACHE,
    expected: /^rejected BI-16 structured-file-store:json-temp-file-replace \(json\.dumps with tempfile\.NamedTemporaryFile@\d+\) at music_app\/services\/seeded_cover_search_cache\.py:\d+ from py:music_app\/services\/seeded_cover_search_cache\.py#CoverSearchCache\.save$/,
  },
  {
    // `json_files.save_json_file`, deleted in #155.
    id: 'BI-16 a JSON file saved whole through a temporary file',
    language: 'py',
    file: 'music_app/services/seeded_json_files.py',
    source: SEEDED_JSON_FILES,
    expected: /^rejected BI-16 structured-file-store:json-temp-file-replace \(json\.dumps with Path\.write_text@\d+\) at music_app\/services\/seeded_json_files\.py:\d+ from py:music_app\/services\/seeded_json_files\.py#save_json_file$/,
  },
  {
    // Before #152: Android artifact access parsed the attestation status list file on every request.
    id: 'BI-16 attestation revocations parsed from a JSON file per request',
    language: 'py',
    file: 'music_app/services/seeded_revoked_serials.py',
    source: SEEDED_REVOKED_SERIALS,
    expected: /^rejected BI-16 structured-file-store:json-file-object \(json\.load\) at music_app\/services\/seeded_revoked_serials\.py:\d+ from py:music_app\/services\/seeded_revoked_serials\.py#revoked_serials$/,
  },
  {
    // foobar2000's own databases may be opened by the two foobar2000 modules only: elsewhere SQLite is a file store.
    id: 'BI-16 a SQLite file opened outside the foobar2000 modules',
    language: 'py',
    file: 'music_app/services/seeded_sqlite_store.py',
    source: SEEDED_SQLITE_STORE,
    expected: /^rejected BI-16 structured-file-store:sqlite3 \(sqlite3\.connect\) at music_app\/services\/seeded_sqlite_store\.py:\d+ from py:music_app\/services\/seeded_sqlite_store\.py#open_store$/,
  },
  {
    // The build manifest may be parsed only by `read_build_manifest`: a second reader is a file store.
    id: 'BI-16 the sandbox build index parsed outside its one reader',
    language: 'py',
    file: 'music_app/services/seeded_sandbox_index_reader.py',
    source: [
      'from __future__ import annotations',
      'import json',
      'import os',
      'from pathlib import Path',
      '',
      'def sandbox_index() -> object:',
      '    return json.loads(Path(os.environ["ALBUM_HAVEN_ANDROID_SANDBOX_INDEX"]).read_bytes())',
      '',
    ].join('\n'),
    expected: /^rejected BI-16 structured-file-store:json-with-file-io \(json\.loads with Path\.read_bytes@\d+\) at music_app\/services\/seeded_sandbox_index_reader\.py:\d+ from py:music_app\/services\/seeded_sandbox_index_reader\.py#sandbox_index$/,
  },
  {
    // The deployment synchronizer writes the manifest; the app never does, even as plain bytes.
    id: 'BI-16 an app function that writes the sandbox build index',
    language: 'py',
    file: 'music_app/services/seeded_sandbox_index_writer.py',
    source: [
      'from __future__ import annotations',
      'from music_app.services.android_sandbox_builds import index_path',
      '',
      'def publish_index(body: bytes) -> None:',
      '    path = index_path()',
      '    if path is not None:',
      '        path.write_bytes(body)',
      '',
    ].join('\n'),
    expected: /^rejected BI-16 structured-file-store:build-manifest-write \(Path\.write_bytes\) at music_app\/services\/seeded_sandbox_index_writer\.py:\d+ from py:music_app\/services\/seeded_sandbox_index_writer\.py#publish_index$/,
  },
  {
    id: 'BI-16 the manifest module writing a file',
    language: 'py',
    file: 'music_app/services/android_sandbox_builds.py',
    anchor: 'def index_entry(path: Path, sandbox: int) -> dict | None:\n',
    replacement: 'def _seeded_refresh_index(path: Path, body: bytes) -> None:\n    path.write_bytes(body)\n\n\n'
      + 'def index_entry(path: Path, sandbox: int) -> dict | None:\n',
    expected: /^rejected BI-16 structured-file-store:build-manifest-write \(Path\.write_bytes\) at music_app\/services\/android_sandbox_builds\.py:\d+ from py:music_app\/services\/android_sandbox_builds\.py#_seeded_refresh_index$/,
  },
  {
    // U6.3a (owner, 12-04): a scan that skips the walk (fresh cache) rebuilt every relation inline when the
    // projection was stale; it now hands them to their owner.
    id: 'BI-04 a skipped scan rebuilding every relation inline',
    language: 'py',
    file: 'music_app/services/scan_state.py',
    anchor: '        if should_refresh_relations:\n            try:\n',
    replacement: '        if should_refresh_relations:\n            _seeded_full_relation_build([])\n            try:\n',
    prelude: 'from music_app.services.relation_projection_builder import build_postgres_relation_views as _seeded_full_relation_build\n',
    expected: /^rejected BI-04 forbidden-work:py:music_app\/services\/relation_projection_builder\.py#build_postgres_relation_views at .* from py:music_app\/services\/scan_state\.py#refresh_library_state:refresh:name/,
  },
  {
    // U6.3a: a quick scan with stale relations fell back to the scan's full publication.
    id: 'BI-04 a quick scan with stale relations republishing every relation and gallery scope',
    language: 'py',
    file: 'music_app/services/scan_state.py',
    anchor: '                request_relation_catch_up()\n',
    replacement: '                _seeded_full_publication(None, cfg, {})\n',
    prelude: 'from music_app.services.gallery_projection_postgres import finish_full_relation_publication as _seeded_full_publication\n',
    expected: /^rejected BI-04 forbidden-work:py:music_app\/services\/gallery_projection_postgres\.py#finish_full_relation_publication at .* from py:music_app\/services\/scan_state\.py#refresh_library_state:refresh:name/,
  },
  {
    // U6.3a: the reconciliation's keyed replay replacing the whole relation projection.
    id: 'BI-04 the keyed relation replay replacing the whole projection',
    language: 'py',
    file: 'music_app/services/scoped_relation_projection.py',
    anchor: "            if not pending:\n                return {'initialized': True, 'updated': False}\n",
    replacement: "            if not pending:\n                replace_scoped_relation_projection(connection, [], {}, metadata={})\n"
      + "                return {'initialized': True, 'updated': False}\n",
    expected: /^rejected BI-04 forbidden-work:py:music_app\/services\/scoped_relation_projection\.py#replace_scoped_relation_projection at .* from py:music_app\/services\/(relation_reconciliation\.py#RelationReconciliationOwner\._run:background:thread|state\.py#_run_scheduled_relation_projection_rebuild)/,
  },
  // Browser storage (U6.6): every name stored under on the device is declared once in
  // BROWSER_STORAGE_REGISTRY, and no library API response is stored on the device.
  {
    id: `${STORAGE_RULE} a localStorage key the registry does not declare`,
    language: 'js',
    file: 'music_app/static/js/runtime/client-preferences-helpers.js',
    anchor: 'function persistAlbumOpenMode() {\n',
    replacement: "function persistAlbumOpenMode() {\n  setLocalStorageItem('albumhaven.seededUndeclared.v1', '1');\n",
    expected: storageRejection('undeclared-storage-name:localStorage:albumhaven\\.seededUndeclared\\.v1', 'runtime/client-preferences-helpers.js',
      'runtime/browser-storage-helpers.js#setLocalStorageItem:storage:setItem'),
  },
  {
    id: `${STORAGE_RULE} a Cache API cache the registry does not declare`,
    language: 'js',
    file: 'music_app/static/js/runtime/player-track-cache.js',
    anchor: '    const cache = await caches.open(TRACK_CACHE_NAME);\n    await cache.put(',
    replacement: "    const cache = await caches.open('album-haven-seeded-tracks');\n    await cache.put(",
    expected: storageRejection('undeclared-storage-name:caches:album-haven-seeded-tracks', 'runtime/player-track-cache.js',
      'runtime/player-track-cache.js#keepStreamingCachedTrack:storage:open'),
  },
  {
    id: `${STORAGE_RULE} an /api/albums response put into the Cache API`,
    language: 'js',
    file: 'music_app/static/js/runtime/player-track-cache.js',
    anchor: '    void cache.put(url, new Response(buffer)).catch(() => {});\n',
    replacement: "    void cache.put(url, new Response(buffer)).catch(() => {});\n    const albums = await fetch('/api/albums?page=1');\n    await cache.put('/offline/albums', albums.clone());\n",
    expected: storageRejection('library-response-stored:/api/albums\\?page=1', 'runtime/player-track-cache.js',
      'runtime/player-track-cache.js#loadStreamingCachedTrack:storage:put'),
  },
  {
    id: `${STORAGE_RULE} an /api/search JSON answer kept with setItem`,
    language: 'js',
    file: 'music_app/static/js/runtime/bootstrap-gallery-event-handlers.js',
    anchor: '  setSessionStorageItem(RECENT_SEARCH_STORAGE_KEY, JSON.stringify(ui.recentSearchQueries));\n',
    replacement: '  setSessionStorageItem(RECENT_SEARCH_STORAGE_KEY, JSON.stringify(ui.recentSearchQueries));\n'
      + '  fetch(`/api/search?q=${encodeURIComponent(value)}`).then(response => response.json())\n'
      + '    .then(found => setSessionStorageItem(RECENT_SEARCH_STORAGE_KEY, JSON.stringify(found)));\n',
    expected: storageRejection('library-response-stored:/api/search\\?q=', 'runtime/bootstrap-gallery-event-handlers.js',
      'runtime/browser-storage-helpers.js#setSessionStorageItem:storage:setItem'),
  },
];

// Allowed by construction: each must validate without a structured-file-store report.
const ALLOWED_STRUCTURED_IO = {
  'music_app/services/seeded_http_json_body.py': [
    'from __future__ import annotations',
    'import json',
    'import urllib.request',
    '',
    'def post_json(url: str, payload: dict) -> int:',
    '    body = json.dumps(payload).encode("utf-8")',
    '    request = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json"})',
    '    with urllib.request.urlopen(request, timeout=5) as response:',
    '        return response.status',
    '',
  ].join('\n'),
  'music_app/services/seeded_http_json_response.py': [
    'from __future__ import annotations',
    'import json',
    'from urllib.request import Request, urlopen',
    '',
    'def fetch_json(url: str) -> object:',
    '    with urlopen(Request(url, headers={"Accept": "application/json"}), timeout=5) as response:',
    '        return json.load(response)',
    '',
    'def fetch_json_inline(url: str) -> object:',
    '    return json.load(urlopen(url, timeout=5))',
    '',
  ].join('\n'),
  'music_app/services/seeded_package_asset.py': [
    'from __future__ import annotations',
    'import json',
    'from pathlib import Path',
    '',
    '_ASSETS = Path(__file__).resolve().parent / "assets"',
    '',
    'def provider_names() -> dict:',
    '    return json.loads((_ASSETS / "providers.json").read_text(encoding="utf-8"))',
    '',
    'def template_fields() -> dict:',
    '    with open(Path(__file__).with_name("fields.json"), encoding="utf-8") as handle:',
    '        return json.load(handle)',
    '',
  ].join('\n'),
  'music_app/services/seeded_image_bytes.py': [
    'from __future__ import annotations',
    'from pathlib import Path',
    '',
    'def save_cover(path: Path, image: bytes) -> None:',
    '    temporary = path.with_name(f".{path.name}.tmp")',
    '    temporary.write_bytes(image)',
    '    temporary.replace(path)',
    '',
    'def read_cover(path: Path) -> bytes:',
    '    with open(path, "rb") as handle:',
    '        return handle.read()',
    '',
  ].join('\n'),
};

// A storage rejection reported at the name or library request in [at], from the write in [from].
function storageRejection(operation, at, from) {
  const js = file => `music_app\\/static\\/js\\/${file.replaceAll('/', '\\/').replaceAll('.', '\\.')}`;
  return new RegExp(`^rejected ${STORAGE_RULE} ${operation} at ${js(at)}:\\d+ from js:${js(from)}$`);
}

function seededOverrides() {
  const js = {};
  const py = { ...ALLOWED_STRUCTURED_IO };
  for (const defect of DEFECTS) {
    const overrides = defect.language === 'js' ? js : py;
    if (defect.source) {
      overrides[defect.file] = defect.source;
      continue;
    }
    inject(overrides, defect.file, defect.anchor, defect.replacement);
    for (const [anchor, replacement] of defect.also || []) inject(overrides, defect.file, anchor, replacement);
    if (defect.prelude) inject(overrides, defect.file, 'from __future__ import annotations\n', `from __future__ import annotations\n${defect.prelude}`);
  }
  return { jsOverrides: js, pyOverrides: py };
}

test('the storage rule accepts declared names: a preference key and the offline copy and audio cache of today', () => {
  const read = file => fs.readFileSync(path.join(ROOT, 'music_app/static/js', file), 'utf8').replaceAll('\r\n', '\n');
  const sources = Object.fromEntries([
    'runtime/browser-storage-helpers.js', 'runtime/client-preferences-helpers.js', 'runtime/player-track-cache.js',
    'runtime/gallery-cover-preview-cache.js', 'app-copy-worker.js',
  ].map(file => [`music_app/static/js/${file}`, read(file)]));
  const preferences = 'music_app/static/js/runtime/client-preferences-helpers.js';
  sources[preferences] = sources[preferences].replace('function persistAlbumOpenMode() {\n',
    "function persistAlbumOpenMode() {\n  setLocalStorageItem('albumhaven.playerAppearance.v1', '{}');\n");
  const { hazards, storageWrites } = analyzeJavaScriptSources(sources);
  assert.deepEqual(hazards.filter(hazard => hazard.rule === STORAGE_RULE), []);
  const written = new Set(storageWrites.map(write => `${write.declaration.class} ${write.area} ${write.name}${write.exact ? '' : '*'}`));
  for (const expected of [
    'preference localStorage albumhaven.playerAppearance.v1',
    'preference localStorage albumhaven.albumOpenMode.v1',
    'offline-copy caches album-haven-app-copy-v2.1:*',
    'offline-copy caches album-haven-gallery-previews-v3',
    'audio-cache caches album-haven-tracks-v1',
  ]) assert.ok(written.has(expected), `${expected} was not checked; checked: ${[...written].join(', ')}`);
});

// A real method under a class that does not own it would silently forbid nothing.
const MISQUALIFIED_WORK = 'py:music_app/services/library_browse_postgres.py#_SearchPreviewRows.queue_settings_projection_prewarm';
const MISQUALIFIED_ENTRYPOINT = 'py:music_app/routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_pasted_image_save:route:POST /utilities/cover-lookup/pasted-image-save';

function seededRegistry() {
  const registry = require('../../scripts/ci/validate-bounded-interactions.cjs').loadRegistry();
  registry.interactions.find(entry => entry.entrypoints.includes(MISQUALIFIED_ENTRYPOINT)).forbiddenWork.push(MISQUALIFIED_WORK);
  return registry;
}

// One clean and one seeded validation per test process, each started on first
// use and shared by every case that reads it; the clean case never waits for
// the seeded run.
let cleanRun = null;
let seededRun = null;
const cleanValidation = () => (cleanRun ??= validateRepository());
const seededValidation = () => (seededRun ??= validateRepository({ ...seededOverrides(), registry: seededRegistry() }));

test('the unmodified repository validates cleanly, so no seeded defect hides behind an existing error', { timeout: 300_000 }, async () => {
  const clean = await cleanValidation();
  assert.deepEqual(clean.errors, []);
});

// Registry-side bypasses: a contract that "proves" an entry with a test that
// measures something else, and a test identity that only names part of a test.
test('the guard rejects a contract proved by a helper test under an unregistered id', async () => {
  const fsPromises = require('node:fs/promises');
  const os = require('node:os');
  const { loadRegistry } = require('../../scripts/ci/validate-bounded-interactions.cjs');
  const { measureScalePair } = require('./helpers/bounded-interaction-counter');
  const { evidenceErrors } = require('../../scripts/run-bounded-interactions.cjs');
  const helperId = 'py:services/move_planner.py#build_move_availability_payload';
  const helperTest = 'test_move_availability_contract_probes_one_artist_folder_at_production_artist_count';
  // The helper's own measurement is rejected outright...
  await assert.rejects(() => measureScalePair({
    id: helperId, small: 20, large: 14_000, run: async () => ({ stat_calls: 0 }), budgets: { stat_calls: 4 },
  }), /measured id is not a registered interaction/);
  // ...and a route entry whose test measured only the helper is not proven.
  const entry = { ...loadRegistry().interactions.find(item => item.id === 'py:routes/api_read_asgi_routes.py#album_details'), testIdentity: helperTest };
  const dir = await fsPromises.mkdtemp(path.join(os.tmpdir(), 'seeded-evidence-'));
  const evidence = path.join(dir, 'evidence.jsonl');
  await fsPromises.writeFile(evidence, `${JSON.stringify({ id: helperId, test: helperTest })}\n`);
  assert.deepEqual(evidenceErrors([entry], evidence), [
    `py:routes/api_read_asgi_routes.py#album_details: its test "${helperTest}" did not measure py:routes/api_read_asgi_routes.py#album_details`,
  ]);
});

test('the guard rejects a test identity that is only a substring of the real test name', () => {
  const { loadRegistry, validateSchema } = require('../../scripts/ci/validate-bounded-interactions.cjs');
  const registry = loadRegistry();
  const entry = registry.interactions.find(item => item.id === 'js:runtime/track-modal-and-gallery.js#attachUtilityModalEvents');
  entry.testIdentity = 'BI Utility search keystroke stores the query';
  const errors = validateSchema(registry, {
    fileExists: file => fs.existsSync(path.join(ROOT, file)),
    readFile: file => fs.readFileSync(path.join(ROOT, file), 'utf8'),
  });
  assert.deepEqual(errors, [
    'js:runtime/track-modal-and-gallery.js#attachUtilityModalEvents: test identity "BI Utility search keystroke stores the query" is not defined in tests/js/runtime/utility-search-input-bounded.test.js',
  ]);
});

test('the guard rejects forbidden work naming a real method under the wrong class', { timeout: 300_000 }, async () => {
  const injected = await seededValidation();
  assert.ok(
    injected.errors.some(error => error.startsWith(`rejected BI-04 unknown-forbidden-work:${MISQUALIFIED_WORK} at `)
      && error.endsWith(` from ${MISQUALIFIED_ENTRYPOINT}`)),
    `guard accepted a misqualified forbiddenWork target; errors were:\n${injected.errors.join('\n')}`,
  );
});

// The repeated-request rule. Each case measures the registered Album Details
// request-capture contract with a seeded interaction: opening an album wires a
// click listener that GETs its details. A leaked listener (one more per open)
// makes the repeated open send the same GET twice.
const ALBUM_DETAILS_CONTRACT = 'js:runtime/track-modal-lightbox-helpers.js#fetchTrackModalAlbumDetails';

function seededAlbumOpens({ leakListener = false, extraOnRepeat = null }) {
  const { createRequestCapture, jsonResponse } = require('./helpers/request-capture');
  return {
    setup: () => ({ capture: createRequestCapture(() => jsonResponse({ ok: true })), listeners: [] }),
    async act({ capture, listeners }, pass) {
      const before = capture.requests.length;
      if (leakListener || !listeners.length) listeners.push(() => capture.fetch('/album-details?album_key=alpha'));
      await Promise.all(listeners.map(listener => listener()));
      if (pass === 2 && extraOnRepeat) await capture.fetch(extraOnRepeat);
      return { requests: capture.urls().slice(before) };
    },
  };
}

test('the repeated-request rule rejects a leaked listener that sends a duplicate GET on the repeat', async () => {
  const { measureInteractionContract } = require('./helpers/request-capture');
  await measureInteractionContract(ALBUM_DETAILS_CONTRACT, seededAlbumOpens({}));
  await assert.rejects(
    () => measureInteractionContract(ALBUM_DETAILS_CONTRACT, seededAlbumOpens({ leakListener: true })),
    (error) => {
      assert.deepEqual(error.message.split('\n'), [
        `${ALBUM_DETAILS_CONTRACT}: the repeated interaction fanned out from 1 to 2 requests`,
        `${ALBUM_DETAILS_CONTRACT}: the repeated interaction sent GET /album-details?album_key=alpha 2 times, the first pass 1`,
      ]);
      return true;
    },
  );
});

test('the repeated-request rule rejects a repeat that duplicates a GET without sending more requests', () => {
  const { repeatedRequestViolations } = require('./helpers/request-capture');
  const alpha = '/album-details?album_key=alpha';
  const beta = '/album-details?album_key=beta';
  assert.deepEqual(repeatedRequestViolations('seeded', [alpha, beta], [alpha, alpha]), [
    `seeded: the repeated interaction sent GET ${alpha} 2 times, the first pass 1`,
  ]);
  // A first pass that repeats a GET by design (a pending retry) may repeat it as often again,
  // and identical writes are not duplicate GETs.
  assert.deepEqual(repeatedRequestViolations('seeded', [alpha, alpha], [alpha, alpha]), []);
  const post = { url: '/playback/session/scrobble', method: 'POST' };
  assert.deepEqual(repeatedRequestViolations('seeded', [post, alpha], [post, post]), []);
});

test('the repeated-request rule rejects a repeat that fans out into distinct requests', async () => {
  const { measureInteractionContract } = require('./helpers/request-capture');
  await assert.rejects(
    () => measureInteractionContract(ALBUM_DETAILS_CONTRACT, seededAlbumOpens({ extraOnRepeat: '/album-details?album_key=beta' })),
    { message: `${ALBUM_DETAILS_CONTRACT}: the repeated interaction fanned out from 1 to 2 requests` },
  );
});

// The unrelated-change rule. Owner 2026-12-07 (Sandbox1): background cover lookups moved the library's inventory
// revision three times in 20 s while a Loose Tracks collection was open, and each move read every loose track of
// the library again (809 KB, 1.1-1.5 s each). The registered contract repeated its opens in one state only, so
// the guard passed. Seeded pages stand in for the real one: the defective page keys its list by the inventory
// revision, the fixed one by the Loose Tracks list's own revision.
const LOOSE_TRACKS_CONTRACT = 'js:runtime/modal-and-overlay-helpers.js#fetchNonAlbumPayload';

function seededLooseTracksPage({ followsInventoryRevision }) {
  const { createRequestCapture, jsonResponse } = require('./helpers/request-capture');
  const scope = (status) => (followsInventoryRevision
    ? `/library/loose-tracks?collection=Night&inventory_revision=${status.inventory}`
    : `/library/loose-tracks?collection=Night&loose_revision=${status.loose}`);
  const show = async (page) => {
    if (page.held === scope(page.status)) return;
    page.held = scope(page.status);
    await page.capture.fetch(page.held);
  };
  return {
    setup: () => ({ capture: createRequestCapture(() => jsonResponse({})), status: { inventory: 7, loose: '5.7' }, held: null }),
    async act(page) {
      const before = page.capture.requests.length;
      await show(page);
      return { requests: page.capture.urls().slice(before) };
    },
    async unrelatedChange(page) {
      const before = page.capture.requests.length;
      for (let move = 0; move < 100; move += 1) {
        page.status = { ...page.status, inventory: page.status.inventory + 1 };
        await show(page); // each status poll keeps the open page current
      }
      return { requests: page.capture.urls().slice(before) };
    },
  };
}

test('the unrelated-change rule rejects an open view read again for a revision it does not show (Loose Tracks, 2026-12-07)', async () => {
  const { measureInteractionContract } = require('./helpers/request-capture');
  await measureInteractionContract(LOOSE_TRACKS_CONTRACT, seededLooseTracksPage({ followsInventoryRevision: false }));
  await assert.rejects(
    () => measureInteractionContract(LOOSE_TRACKS_CONTRACT, seededLooseTracksPage({ followsInventoryRevision: true })),
    (error) => {
      assert.ok(error.message.startsWith(`${LOOSE_TRACKS_CONTRACT}: a change the view does not show sent 100 request(s): `
        + '/library/loose-tracks?collection=Night&inventory_revision=8, '), error.message);
      return true;
    },
  );
});

test('a view-holding contract cannot be proved without moving a state its view does not show', async () => {
  const { measureInteractionContract } = require('./helpers/request-capture');
  const { unrelatedChange, ...withoutChange } = seededLooseTracksPage({ followsInventoryRevision: false });
  assert.equal(typeof unrelatedChange, 'function');
  await assert.rejects(
    () => measureInteractionContract(LOOSE_TRACKS_CONTRACT, withoutChange),
    { message: `${LOOSE_TRACKS_CONTRACT}: a contract registered with unrelatedChange must move a state its view does not show (unrelatedChange)` },
  );
  await assert.rejects(
    () => measureInteractionContract(ALBUM_DETAILS_CONTRACT, { ...seededAlbumOpens({}), unrelatedChange: async () => ({ requests: [] }) }),
    { message: `${ALBUM_DETAILS_CONTRACT}: unrelatedChange is only for entries registered with unrelatedChange` },
  );
});

// The already-shown rule. The registered gallery-link contract navigates; seeded handlers stand in
// for the real one. PR #107's defect: Back to the gallery from a freshly loaded root gallery reloaded
// it, because the loaded view reports all_artists_active: false although it is the library Home.
const GALLERY_LINK_CONTRACT = 'js:runtime/bootstrap-gallery-event-handlers.js#handleGalleryBootstrapClick';

function seededGalleryLinks({ reloadsShownHome }) {
  const { createRequestCapture, jsonResponse } = require('./helpers/request-capture');
  const backToGallery = (capture, view) => {
    const alreadyAtHome = reloadsShownHome ? view.all_artists_active !== false : view.surface === 'albums';
    if (!alreadyAtHome) return capture.fetch('/view-data?surface=albums&all_artists=1');
    return null;
  };
  return {
    async alreadyShown() {
      const capture = createRequestCapture(() => jsonResponse({}));
      await backToGallery(capture, { surface: 'albums', all_artists_active: false });
      return { requests: capture.urls() };
    },
    setup: () => ({ capture: createRequestCapture(() => jsonResponse({})) }),
    async act({ capture }) {
      const before = capture.requests.length;
      await backToGallery(capture, { surface: 'home', all_artists_active: false });
      return { requests: capture.urls().slice(before) };
    },
  };
}

test('the already-shown rule rejects navigation that reloads the view on screen (PR #107 Back to gallery)', async () => {
  const { measureInteractionContract } = require('./helpers/request-capture');
  await measureInteractionContract(GALLERY_LINK_CONTRACT, seededGalleryLinks({ reloadsShownHome: false }));
  await assert.rejects(
    () => measureInteractionContract(GALLERY_LINK_CONTRACT, seededGalleryLinks({ reloadsShownHome: true })),
    { message: `${GALLERY_LINK_CONTRACT}: navigating to the view already shown sent 1 request(s): /view-data?surface=albums&all_artists=1` },
  );
});

test('a navigation contract cannot be proved without navigating to the view already shown', async () => {
  const { measureInteractionContract } = require('./helpers/request-capture');
  const { alreadyShown, ...withoutAlreadyShown } = seededGalleryLinks({ reloadsShownHome: false });
  assert.equal(typeof alreadyShown, 'function');
  await assert.rejects(
    () => measureInteractionContract(GALLERY_LINK_CONTRACT, withoutAlreadyShown),
    { message: `${GALLERY_LINK_CONTRACT}: a navigation contract must navigate from a fresh page toward the view already shown (alreadyShown)` },
  );
  await assert.rejects(
    () => measureInteractionContract(ALBUM_DETAILS_CONTRACT, { ...seededAlbumOpens({}), alreadyShown: async () => ({ requests: [] }) }),
    { message: `${ALBUM_DETAILS_CONTRACT}: alreadyShown is only for entries registered with alreadyShown` },
  );
});

test('a request-capture contract cannot be proved without repeating its interaction', async () => {
  const { measureScalePair } = require('./helpers/bounded-interaction-counter');
  const { loadRegistry } = require('../../scripts/ci/validate-bounded-interactions.cjs');
  const entry = loadRegistry().interactions.find(item => item.id === ALBUM_DETAILS_CONTRACT);
  await assert.rejects(() => measureScalePair({
    id: entry.id, small: entry.cardinalities.small, large: entry.cardinalities.production,
    run: async () => ({ requests: 1 }), budgets: entry.budgets, growth: entry.growth,
  }), /a request-capture contract is measured by measureInteractionContract, which repeats the interaction/);
  const { measureInteractionContract } = require('./helpers/request-capture');
  await assert.rejects(
    () => measureInteractionContract(ALBUM_DETAILS_CONTRACT, { setup: () => ({}), act: async () => ({ metrics: { requests: 0 } }) }),
    /pass 1 did not return the requests it sent/,
  );
  // Returning fewer requests than were counted cannot shrink the measured interaction.
  await assert.rejects(
    () => measureInteractionContract(ALBUM_DETAILS_CONTRACT, { setup: () => ({}), act: async () => ({ requests: [], metrics: { requests: 2 } }) }),
    /pass 1 counted 2 requests but returned 0/,
  );
});

test('the guard reports every seeded historical defect in real application sources', { timeout: 300_000 }, async () => {
  const [clean, injected] = await Promise.all([cleanValidation(), seededValidation()]);
  const baseline = new Set(clean.errors);
  const introduced = injected.errors.filter(error => !baseline.has(error));
  const missed = DEFECTS.filter(defect => !introduced.some(error => defect.expected.test(error)));
  assert.deepEqual(missed.map(defect => defect.id), [], `guard missed seeded defects; new errors were:\n${introduced.join('\n')}`);
});

test('the structured-file-store rule allows HTTP JSON, package assets, image bytes and the build manifest reader', { timeout: 300_000 }, async () => {
  const injected = await seededValidation();
  const allowed = [
    ...Object.keys(ALLOWED_STRUCTURED_IO),
    'android_sandbox_builds.py#read_build_manifest',
    'android_sandbox_builds.py#index_entry',
  ];
  const reported = injected.errors.filter(error => allowed.some(site => error.includes(site)));
  assert.deepEqual(reported, []);
});
