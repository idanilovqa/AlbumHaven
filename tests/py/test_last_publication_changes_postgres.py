"""Trial only, never merged: what the whole publication at the end of a first scan still changes after the scan's batches,
on a made-up library of awkward albums. It prints each difference in the stored rows, the published gallery and the
relations; an ordinary album must show none. Once with every folder in a batch of its own, once with all in one batch."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory,
)

PLAIN = "Plain album"
NOT_COMPARED = ["id", "library_id", "artist_id", "album_id", "track_id", "library_root_id", "created_at", "updated_at",
                "last_seen_at", "first_seen_at"]
QUERIES = {
    "album": """select albums.album_key as name, to_jsonb(albums) - %(drop)s::text[]
                  || jsonb_build_object('artist', artists.name) as row
                from library.local_albums albums left join library.local_artists artists on artists.id = albums.artist_id""",
    "song": """select files.private_path as name, to_jsonb(tracks) - %(drop)s::text[] || jsonb_build_object(
                 'album', albums.album_key, 'artist', artists.name, 'missing', files.scan_cache_stale) as row
               from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id
               left join library.local_albums albums on albums.id = tracks.album_id
               left join library.local_artists artists on artists.id = tracks.artist_id""",
    "credit": """select albums.album_key || ' | ' || artists.name || ' | ' || credits.featured_kind as name,
                   to_jsonb(credits) - %(drop)s::text[] as row
                 from library.local_album_featured_artists credits join library.local_albums albums on albums.id = credits.album_id
                 join library.local_artists artists on artists.id = credits.artist_id""",
    "gallery": """select left(entries.scope_key, 8) || ' | ' || entries.artist_id || ' | ' || entries.album_key as name,
                    to_jsonb(entries) - %(drop)s::text[] as row from library.gallery_membership_entries entries""",
    "relations": """select section.key as name, jsonb_build_object('value', section.value) as row
                    from library.libraries libraries, jsonb_each(library.local_relation_views(libraries.id)) section
                    where libraries.name = 'Local Library'""",
}


def _library(fixture):
    """Folder by folder, as a scan meets them: (what it is for, root, folder, songs)."""
    def songs(count, **tags):
        return [{"track_number": number, "title": f"Song {number}", **tags} for number in range(1, count + 1)]

    def by(artist, album, **tags):
        return {"album_artist": artist, "artist": artist, "album": album, **tags}

    folders = [
        ("plain", 0, "Artist A/Plain", songs(3, **by("Artist A", PLAIN))),
        ("one song of another year", 0, "Artist B/Years",
         [{**song, "year": 1999 if song["track_number"] == 2 else 2026} for song in songs(3, **by("Artist B", "Years"))]),
        ("discs in folders", 0, "Artist C/Discs/CD1", songs(3, **by("Artist C", "Discs"), disc_number=1)),
        ("discs in folders", 0, "Artist C/Discs/CD2", songs(3, **by("Artist C", "Discs"), disc_number=2)),
        ("discs of two years", 0, "Artist D/Two Years/CD1", songs(3, **by("Artist D", "Two Years"), disc_number=1, year=2001)),
        ("discs of two years", 0, "Artist D/Two Years/CD2", songs(3, **by("Artist D", "Two Years"), disc_number=2, year=2002)),
        ("released twice", 0, "Artist E/Twice 1990", songs(3, **by("Artist E", "Twice"), year=1990)),
        ("released twice", 0, "Artist E/Twice 2010", songs(3, **by("Artist E", "Twice"), year=2010)),
        ("in both roots", 0, "Artist F/Copy", songs(3, **by("Artist F", "Copy"))),
        ("in both roots", 1, "Artist F/Copy", songs(3, **by("Artist F", "Copy"))),
        ("in two folders", 0, "Artist G/Halves one", songs(2, **by("Artist G", "Halves"))),
        ("in two folders", 0, "Artist G/Halves two", [
            {**song, "track_number": song["track_number"] + 2} for song in songs(2, **by("Artist G", "Halves"))]),
        ("no album name on one song", 0, "Artist H/Blank",
         [{**song, "album": "" if song["track_number"] == 3 else "Blank"} for song in songs(3, **by("Artist H", "Blank"))]),
        ("many artists", 0, "Various/Sampler",
         [{**song, "artist": f"Guest {song['track_number']}"} for song in songs(4, **by("Various Artists", "Sampler"))]),
        ("a guest on one song", 0, "Artist I/Guests",
         [{**song, "artist": "Artist I feat. Guest 1" if song["track_number"] == 2 else "Artist I"}
          for song in songs(3, **by("Artist I", "Guests"))]),
        ("artist written in two ways", 0, "Élan/First", songs(3, **by("Élan", "First"))),
        ("artist written in two ways", 0, "ELAN/Second", songs(3, **by("ELAN", "Second"))),
        ("two editions", 0, "Artist J/Edition", songs(3, **by("Artist J", "Edition"))),
        ("two editions", 0, "Artist J/Edition (Deluxe)", songs(4, **by("Artist J", "Edition"), edition="Deluxe")),
        ("loose songs", 0, "Artist K", songs(2, **by("Artist K", ""))),
    ]
    result = []
    for case, root, folder, entries in folders:
        made = {}
        for number, tags in enumerate(entries, 1):
            entry = {**fixture.entry(f"{folder}/{number:02d}.flac", root=root), **tags}
            made[entry["path"]] = entry
        result.append((case, fixture.roots[root]["id"], folder, made))
    return result


def _stored(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {(kind, str(row["name"])): row["row"] for kind, query in QUERIES.items()
                for row in connection.execute(query, {"drop": NOT_COMPARED}).fetchall()}


def _differences(before, after):
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        if old is None or new is None:
            yield key, "gone" if new is None else "new", {}
            continue
        flat = [{**row, **{f"metadata.{name}": value for name, value in (row.get("metadata") or {}).items()}}
                for row in (old, new)]
        yield key, "changed", {name: (flat[0].get(name), flat[1].get(name)) for name in sorted(flat[0].keys() | flat[1].keys())
                               if name != "metadata" and flat[0].get(name) != flat[1].get(name)}


@pytest.mark.parametrize("batches", ["a batch for each folder", "one batch"])
def test_what_the_last_publication_still_changes(watcher_repair_inventory, capsys, batches):  # noqa: F811
    from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

    fixture = watcher_repair_inventory
    hide = {str(Path(root["path"])): f"<root {number}>" for number, root in enumerate(fixture.roots, 1)}

    def say(text):
        for path, name in hide.items():
            text = text.replace(path, name).replace(path.replace("\\", "\\\\"), name)
        with capsys.disabled():
            print(f"[last-changes] {batches}: {text[:700]}", flush=True)

    folders = _library(fixture)
    assert ensure_relation_projection_ready(fixture.config)["ready"]  # as a new library's first start leaves it
    grouped = {}
    for number, (_case, root, _folder, entries) in enumerate(folders):
        grouped.setdefault((root, number if batches != "one batch" else 0), {}).update(entries)
    for (root, _number), entries in grouped.items():
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id=root, active_file_entries=entries, rebase_under_lock=lambda _latest, brought=entries: brought,
            caller="scan_batch")
        _finish_live_reconciliation(fixture.config)
    before = _stored(fixture)
    whole = {path: entry for _case, _root, _folder, entries in folders for path, entry in entries.items()}
    publish = {"observed_library_root_ids": {root["id"] for root in fixture.roots}, "rebuild_relation_projection": True}
    fixture.adapter.save_snapshot(whole, "watcher-repair", 2.0, **publish)
    _finish_live_reconciliation(fixture.config)
    after = _stored(fixture)
    found = list(_differences(before, after))
    for (kind, name), what, fields in found:
        say(f"{kind} {name}: {what} {json.dumps(fields, default=str, ensure_ascii=True)}")
    say(f"{len(before)} rows after the batches, {len(after)} after the whole publication, {len(found)} differ")
    fixture.adapter.save_snapshot(whole, "watcher-repair", 3.0, **publish)
    _finish_live_reconciliation(fixture.config)
    say(f"a second whole publication changes {len(list(_differences(after, _stored(fixture))))} rows")
    assert len([1 for kind, _name in before if kind == "song"]) == len(whole)
    assert [name for (kind, name), _what, _fields in found
            if kind in ("album", "song", "credit") and ("plain album" in name or "Artist A" in name)] == []
