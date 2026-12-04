// One device's storage as the listen outbox (runtime/player-listen-outbox.js) uses it: its local
// storage and, unless it has none, an IndexedDB answered asynchronously.

const clone = (value) => (value === undefined ? undefined : JSON.parse(JSON.stringify(value)));

/**
 * The IndexedDB of one device, as far as the outbox uses it: an object store keyed by `key` and a
 * cursor over the `startedAtUnix` index, answered asynchronously. [counter] counts cursor steps.
 */
function fakeIndexedDb() {
  const stores = new Map();
  const state = { counter: null };
  const later = (run) => setImmediate(run);
  const request = (run) => {
    const pending = {};
    later(() => {
      try {
        pending.result = run();
        pending.onsuccess?.();
      } catch (error) {
        pending.error = error;
        pending.onerror?.();
      }
    });
    return pending;
  };
  const objectStore = (name) => {
    const records = stores.get(name);
    return {
      get: (key) => request(() => clone(records.get(key))),
      put: (value) => request(() => { records.set(value.key, clone(value)); return value.key; }),
      delete: (key) => request(() => { records.delete(key); }),
      createIndex() {},
      index: (field) => ({
        openCursor() {
          const cursorRequest = {};
          const ordered = [...records.values()].sort((left, right) => left[field] - right[field]
            || (left.key < right.key ? -1 : 1));
          let position = 0;
          const step = () => later(() => {
            if (position >= ordered.length) {
              cursorRequest.result = null;
            } else {
              state.counter?.count('itemsVisited');
              cursorRequest.result = { value: clone(ordered[position++]), continue: step };
            }
            cursorRequest.onsuccess?.();
          });
          step();
          return cursorRequest;
        },
      }),
    };
  };
  const database = {
    transaction: (name) => ({ objectStore: () => objectStore(name) }),
    createObjectStore: (name) => { stores.set(name, new Map()); return objectStore(name); },
  };
  return {
    state,
    records: () => [...(stores.get('records') || new Map()).values()],
    open() {
      const opening = {};
      later(() => {
        opening.result = database;
        if (!stores.has('records')) opening.onupgradeneeded?.();
        opening.onsuccess?.();
      });
      return opening;
    },
  };
}

/** One device: its local storage and, unless it has none, its IndexedDB, shared by every page on it. */
function device({ indexedDb = true } = {}) {
  const values = new Map();
  return {
    indexedDB: indexedDb ? fakeIndexedDb() : undefined,
    localStorage: {
      getItem: (key) => (values.has(key) ? values.get(key) : null),
      setItem: (key, value) => values.set(key, String(value)),
      removeItem: (key) => values.delete(key),
    },
  };
}

module.exports = { device };
