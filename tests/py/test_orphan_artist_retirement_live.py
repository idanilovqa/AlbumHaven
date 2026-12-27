"""Real-Postgres proof that the paths which take an artist's last album, track or credit retire the artist row,
unless the owner made a choice about that artist."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401
    _finish_live_reconciliation,
    watcher_repair_inventory,
)

_ARTIST_MBID = "3c1f0a52-0000-4000-8000-0000000004b1"


def _album(fixture, folder, title, artist):
    entries = []
    for number in (1, 2):
        entry = fixture.entry(f"{artist}/{folder}/0{number}.flac", album=title, artist=artist)
        entry.update(album_artist=artist, track_number=number, title=f"{title} Song {number}")
        entries.append(entry)
    return entries


def _artists(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["name"]: row["id"] for row in connection.execute("select id, name from library.local_artists")}


def _seed_two_artists(fixture):
    leaving = _album(fixture, "Signal Fires", "Signal Fires", "Glass Orchard")
    staying = _album(fixture, "Harbour Lights", "Harbour Lights", "Copper Lane")
    fixture.seed(*leaving, *staying)
    assert {"Glass Orchard", "Copper Lane"} <= set(_artists(fixture))
    return leaving, staying


def _retag_artist(fixture, entries, artist):
    fixture.adapter.persist_structural_tag_edit(
        changed_paths={entry["path"] for entry in entries},
        previous_file_entries={entry["path"]: dict(entry) for entry in entries},
        updated_file_entries={entry["path"]: {**entry, "artist": artist, "album_artist": artist} for entry in entries},
        changed_field_names={"artist", "album_artist"}, rebuild_relation_projection=True,
    )


def _remove_from_library(fixture, entries, staying):
    from music_app.services.missing_album_removal_postgres import PostgresMissingAlbumRemovalService

    shutil.rmtree(Path(entries[0]["path"]).parent)
    fixture.seed(*staying)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        (album_key,) = connection.execute(
            "select album_key from library.local_albums where title = 'Signal Fires'").fetchone().values()
    PostgresMissingAlbumRemovalService(fixture.config, root_health_check=lambda _root_id: True).confirm_removal(album_key)
    _finish_live_reconciliation(fixture.config)


def _edit_tags(fixture, leaving, _staying):
    _retag_artist(fixture, leaving, "Copper Lane")


def _rescan_retagged(fixture, leaving, staying):
    fixture.seed(*[{**entry, "artist": "Copper Lane", "album_artist": "Copper Lane"} for entry in leaving], *staying)


_PATHS = {"remove-from-library": _remove_from_library, "edit-tags": _edit_tags, "rescan": _rescan_retagged}


@pytest.mark.parametrize("path", sorted(_PATHS))
def test_live_taking_an_artists_last_album_retires_the_artist(watcher_repair_inventory, path):
    fixture = watcher_repair_inventory
    leaving, staying = _seed_two_artists(fixture)

    _PATHS[path](fixture, leaving, staying)

    artists = _artists(fixture)
    assert "Glass Orchard" not in artists, "no album, track or credit is left for it"
    assert "Copper Lane" in artists


# An explicit choice the owner made about the artist keeps its row; automatic evidence does not.
_USER_CHOICES = {
    "manual_musicbrainz_match": """
        insert into library.local_artist_musicbrainz_matches
          (library_id, local_artist_id, state, decision_source, evidence_summary)
        select library_id, id, 'not_found', 'manual', 'owner chose it'
        from library.local_artists where id = %(artist_id)s""",
    "manual_contribution_flag": """
        insert into library.musicbrainz_contribution_flags (library_id, target_kind, local_artist_id, source, reason)
        select library_id, 'artist', id, 'manual', 'owner_marked' from library.local_artists where id = %(artist_id)s""",
    "manual_mbid_assertion": """
        insert into library.local_artist_mbid_assertions
          (artist_id, evidence_source, mbid, mbid_assertion_state, confidence, explanation, source_payload)
        values (%(artist_id)s, 'manual_musicbrainz_review', %(mbid)s::uuid, 'confirmed', 1, 'owner chose it',
                '{}'::jsonb)""",
    "family_link_made_by_hand": """
        insert into library.local_artist_family_links (library_id, artist_id, related_artist_id, source_family)
        select artists.library_id, artists.id, other.id, 'manual'
        from library.local_artists artists
        join library.local_artists other on other.library_id = artists.library_id and other.name = 'Copper Lane'
        where artists.id = %(artist_id)s""",
}


@pytest.mark.parametrize("choice", sorted(_USER_CHOICES))
def test_live_an_artist_with_an_owner_choice_is_kept(watcher_repair_inventory, choice):
    fixture = watcher_repair_inventory
    leaving, _staying = _seed_two_artists(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_USER_CHOICES[choice],
                           {"artist_id": _artists(fixture)["Glass Orchard"], "mbid": _ARTIST_MBID})

    _retag_artist(fixture, leaving, "Copper Lane")

    assert "Glass Orchard" in _artists(fixture)


def test_live_automatic_artist_evidence_does_not_keep_the_artist(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    leaving, _staying = _seed_two_artists(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into library.local_artist_musicbrainz_matches
              (library_id, local_artist_id, state, decision_source, evidence_summary)
            select library_id, id, 'not_found', 'automatic', 'matcher'
            from library.local_artists where id = %(artist_id)s""",
            {"artist_id": _artists(fixture)["Glass Orchard"]})

    _retag_artist(fixture, leaving, "Copper Lane")

    assert "Glass Orchard" not in _artists(fixture)


def test_live_an_artist_still_credited_on_a_track_is_kept(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    leaving, staying = _seed_two_artists(fixture)
    guest = {**staying[0], "artist": "Glass Orchard"}  # a track of Copper Lane's album, sung by Glass Orchard

    fixture.seed(*[{**entry, "artist": "Copper Lane", "album_artist": "Copper Lane"} for entry in leaving],
                 guest, staying[1])

    assert "Glass Orchard" in _artists(fixture)


# Undoing each choice, as its own path does: the row goes, or stops being a manual one.
_UNDO_CHOICE = {
    "manual_musicbrainz_match": "delete from library.local_artist_musicbrainz_matches where local_artist_id = %(artist_id)s",
    "manual_contribution_flag": "delete from library.musicbrainz_contribution_flags where local_artist_id = %(artist_id)s",
    "manual_mbid_assertion": "delete from library.local_artist_mbid_assertions where artist_id = %(artist_id)s",
    "family_link_made_by_hand": "delete from library.local_artist_family_links where artist_id = %(artist_id)s",
    "manual_match_turned_automatic": """
        update library.local_artist_musicbrainz_matches set decision_source = 'automatic'
        where local_artist_id = %(artist_id)s""",
}


@pytest.mark.parametrize("undo", sorted(_UNDO_CHOICE))
def test_live_an_artist_left_with_nothing_goes_once_its_last_choice_does(watcher_repair_inventory, undo):
    fixture = watcher_repair_inventory
    leaving, _staying = _seed_two_artists(fixture)
    glass = _artists(fixture)["Glass Orchard"]
    choice = "manual_musicbrainz_match" if undo == "manual_match_turned_automatic" else undo
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_USER_CHOICES[choice], {"artist_id": glass, "mbid": _ARTIST_MBID})
    _retag_artist(fixture, leaving, "Copper Lane")
    assert "Glass Orchard" in _artists(fixture), "kept while the choice stands"

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_UNDO_CHOICE[undo], {"artist_id": glass})

    artists = _artists(fixture)
    assert "Glass Orchard" not in artists, "nothing manual keeps it any more"
    assert "Copper Lane" in artists, "the other artist still has its albums"


def test_live_undoing_one_of_two_choices_or_a_choice_of_an_artist_with_albums_keeps_the_artist(
        watcher_repair_inventory):
    fixture = watcher_repair_inventory
    leaving, _staying = _seed_two_artists(fixture)
    keys = {"artist_id": _artists(fixture)["Glass Orchard"], "mbid": _ARTIST_MBID}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_USER_CHOICES["manual_musicbrainz_match"], keys)
        connection.execute(_USER_CHOICES["manual_contribution_flag"], keys)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_UNDO_CHOICE["manual_musicbrainz_match"], keys)
    assert "Glass Orchard" in _artists(fixture), "it still has its album"

    _retag_artist(fixture, leaving, "Copper Lane")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_USER_CHOICES["manual_musicbrainz_match"], keys)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_UNDO_CHOICE["manual_musicbrainz_match"], keys)
    assert "Glass Orchard" in _artists(fixture), "its other choice still keeps it"


def test_live_a_choice_replaced_in_one_save_keeps_the_artist(watcher_repair_inventory):
    """A new manual match first removes the old row: the artist is looked at when the save commits, not between."""
    fixture = watcher_repair_inventory
    leaving, _staying = _seed_two_artists(fixture)
    keys = {"artist_id": _artists(fixture)["Glass Orchard"], "mbid": _ARTIST_MBID}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_USER_CHOICES["manual_musicbrainz_match"], keys)
    _retag_artist(fixture, leaving, "Copper Lane")

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_UNDO_CHOICE["manual_musicbrainz_match"], keys)
        connection.execute(_USER_CHOICES["manual_musicbrainz_match"], keys)

    assert "Glass Orchard" in _artists(fixture)
