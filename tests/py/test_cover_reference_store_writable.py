from __future__ import annotations

from contextlib import contextmanager

from music_app.services.cover_references import CoverReferenceStore


def test_a_store_names_new_covers_once_its_runtime_leaves_browse_only():
    # Owner 2026-11-21 (Lisbon): a sandbox runtime starts browse-only and leaves it after startup. The store read the
    # flag once, so new local covers never got a reference: blank thumbnails whose delete did nothing.
    stored: dict[str, str] = {}
    inserts = []

    class Cursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class Connection:
        def execute(self, sql, params):
            if sql.lstrip().startswith("insert"):
                inserts.append(params)
                for path in params[1]:
                    stored.setdefault(path, f"ref{len(stored):017d}xx")
                return Cursor([])
            return Cursor([
                {"private_path": path, "reference": stored[path], "kind": "candidate"}
                for path in params[1] if path in stored
            ])

    @contextmanager
    def connect(_url, workload=None):
        yield Connection()

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused", "SHARED_LIBRARY_BROWSE_ONLY": True}
    store = CoverReferenceStore(config, connect=connect)

    assert store.references_for(1, {"/music/Lisbon/cover-existing-1.jpg": "candidate"}) == {}
    assert inserts == [], "browse-only never writes"

    config["SHARED_LIBRARY_BROWSE_ONLY"] = False
    named = store.references_for(1, {"/music/Lisbon/cover-existing-1.jpg": "candidate"})
    assert set(named) == {"/music/Lisbon/cover-existing-1.jpg"}
    assert len(inserts) == 1


def test_naming_covers_that_have_their_references_never_writes():
    # FTC-GALLERY-NAV-036 (run 50591244234): a restarted server named stored covers through `on conflict do update`,
    # which locks each row even when it changes nothing, so a gallery read waited for a commit.
    stored = {"/music/a.jpg": ("ref-a", "cover"), "/music/b.jpg": ("ref-b", "candidate")}
    inserted = []

    class Connection:
        def execute(self, sql, params):
            if sql.lstrip().startswith("insert"):
                inserted.append(list(params[1]))
                for path, kind in zip(params[1], params[2]):
                    stored[path] = (stored.get(path, (f"ref-{path}", kind))[0], kind)
                return None
            rows = [{"private_path": path, "reference": stored[path][0], "kind": stored[path][1]}
                    for path in params[1] if path in stored]
            return type("Cursor", (), {"fetchall": lambda _self: rows})()

    @contextmanager
    def connect(_url, workload=None):
        yield Connection()

    def restarted():
        return CoverReferenceStore({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, connect=connect)

    assert restarted().references_for(1, {"/music/a.jpg": "cover", "/music/b.jpg": "candidate"}) == {
        "/music/a.jpg": "ref-a", "/music/b.jpg": "ref-b"}
    # A stored cover asked for as a candidate stays a cover, without a write.
    assert restarted().references_for(1, {"/music/a.jpg": "candidate"}) == {"/music/a.jpg": "ref-a"}
    assert inserted == []

    # Only a new file and a candidate that becomes a cover are written.
    named = restarted().references_for(1, {"/music/a.jpg": "cover", "/music/b.jpg": "cover", "/music/c.jpg": "cover"})
    assert inserted == [["/music/b.jpg", "/music/c.jpg"]]
    assert named == {"/music/a.jpg": "ref-a", "/music/b.jpg": "ref-b", "/music/c.jpg": "ref-/music/c.jpg"}
    assert stored["/music/b.jpg"] == ("ref-b", "cover")
