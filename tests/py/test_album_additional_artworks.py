"""Second artbox (slot 1) persistence and route boundary."""

import os
from uuid import uuid4

import pytest

from music_app.services.album_additional_artworks_postgres import (
    AlbumAdditionalArtworkRepository,
    artwork_payload,
)
from music_app.services.private_route_boundary import _PRIVATE_ROUTE_ACTIONS


def test_artwork_payload_matches_the_album_cover_source_contract():
    assert artwork_payload({"slot": 1, "position": 1, "source_kind": "local", "cover_path": "D:/A/back.jpg"}) == {
        "slot": 1, "position": 1, "source_kind": "local", "cover_path": "D:/A/back.jpg",
    }
    assert artwork_payload({
        "slot": 1, "position": 2, "source_kind": "remote", "remote_url": "https://img.example/b.jpg",
    }) == {"slot": 1, "position": 2, "source_kind": "remote", "remote_cover_url": "https://img.example/b.jpg"}


def _local(path):
    return {"source_kind": "local", "cover_path": path, "remote_url": None}


@pytest.mark.parametrize(("slot", "covers"), [
    (0, [_local("x")]),
    (2, [_local("x")]),
    (1, [{"source_kind": "pasted", "cover_path": "x", "remote_url": None}]),
    # Owner 2026-12-11: the second artbox holds up to three ordered covers, like the album cover.
    (1, [_local("a"), _local("b"), _local("c"), _local("d")]),
    (1, [_local("a"), _local("a")]),
])
def test_repository_rejects_extra_slots_unknown_sources_and_more_than_three_covers_before_any_write(slot, covers):
    repository = AlbumAdditionalArtworkRepository({}, connect=lambda _url: pytest.fail("must not connect"))
    with pytest.raises(ValueError):
        repository.save(album_id=1, slot=slot, covers=covers, account_id=None)


def test_artbox_routes_require_cover_write_permission():
    for path in ("/utilities/cover-lookup/additional-artwork", "/utilities/cover-lookup/additional-artwork/remove"):
        assert _PRIVATE_ROUTE_ACTIONS[("POST", path)] == "library.covers.write"


@pytest.fixture
def isolated_album_id():
    psycopg = pytest.importorskip("psycopg")
    if not os.environ.get("ALBUM_HAVEN_SCAN_PERFORMANCE_DATABASE_URL"):
        pytest.skip("A pre-provisioned isolated Postgres database is required.")
    from tests.e2e.support import isolatedPostgres

    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = uuid4().hex
    with psycopg.connect(runtime_url, row_factory=psycopg.rows.dict_row) as connection:
        library_id = connection.execute("""
            select l.id from library.libraries l
            join app.bootstrap_owners b on b.account_id = l.owner_account_id
            where b.owner_key = 'local-bootstrap-owner' and l.library_kind = 'local'
            order by l.id limit 1
        """).fetchone()["id"]
        album_id = connection.execute(
            "insert into library.local_albums (library_id, album_key, title) values (%s, %s, %s) returning id",
            (library_id, f"artbox-{token}", f"Artbox {token}"),
        ).fetchone()["id"]
        connection.commit()
    yield runtime_url, album_id
    with psycopg.connect(runtime_url) as connection:
        connection.execute("delete from library.local_albums where id = %s", (album_id,))
        connection.commit()


def test_second_artbox_saves_replaces_and_removes_in_postgres(isolated_album_id):
    runtime_url, album_id = isolated_album_id
    repository = AlbumAdditionalArtworkRepository({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url})
    assert repository.list_for_album(album_id=album_id) == []
    saved = repository.save(album_id=album_id, slot=1, covers=[_local("D:/A/back.jpg")], account_id=None)
    assert saved == [{"slot": 1, "position": 1, "source_kind": "local", "cover_path": "D:/A/back.jpg"}]
    replaced = repository.save(
        album_id=album_id, slot=1,
        covers=[{"source_kind": "remote", "cover_path": None, "remote_url": "https://img.example/b.jpg"}],
        account_id=None,
    )
    assert replaced == [
        {"slot": 1, "position": 1, "source_kind": "remote", "remote_cover_url": "https://img.example/b.jpg"},
    ]
    assert repository.remove(album_id=album_id, slot=1) == []


def test_second_artbox_saves_up_to_three_ordered_covers_in_postgres(isolated_album_id):
    """Owner 2026-12-11: "Yes, up to 3 covers". A save replaces the artbox's whole ordered stack."""
    runtime_url, album_id = isolated_album_id
    repository = AlbumAdditionalArtworkRepository({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url})
    remote = {"source_kind": "remote", "cover_path": None, "remote_url": "https://img.example/b.jpg"}
    saved = repository.save(
        album_id=album_id, slot=1, covers=[_local("D:/A/c.jpg"), remote, _local("D:/A/a.jpg")], account_id=None,
    )
    assert saved == [
        {"slot": 1, "position": 1, "source_kind": "local", "cover_path": "D:/A/c.jpg"},
        {"slot": 1, "position": 2, "source_kind": "remote", "remote_cover_url": "https://img.example/b.jpg"},
        {"slot": 1, "position": 3, "source_kind": "local", "cover_path": "D:/A/a.jpg"},
    ]
    assert repository.list_for_album(album_id=album_id) == saved
    reordered = repository.save(album_id=album_id, slot=1, covers=[_local("D:/A/a.jpg"), remote], account_id=None)
    assert [item.get("cover_path") or item.get("remote_cover_url") for item in reordered] == [
        "D:/A/a.jpg", "https://img.example/b.jpg",
    ]
    assert repository.remove(album_id=album_id, slot=1) == []


def test_second_artbox_saved_with_no_cover_is_emptied_in_postgres(isolated_album_id):
    """Owner 2026-12-11: "no covers selected should be an option". No cover deletes the artbox's ordered rows."""
    runtime_url, album_id = isolated_album_id
    repository = AlbumAdditionalArtworkRepository({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url})
    repository.save(album_id=album_id, slot=1, covers=[_local("D:/A/a.jpg"), _local("D:/A/b.jpg")], account_id=None)
    assert repository.save(album_id=album_id, slot=1, covers=[], account_id=None) == []
    assert repository.list_for_album(album_id=album_id) == []


def test_postgres_keeps_at_most_three_covers_in_the_second_artbox(isolated_album_id):
    psycopg = pytest.importorskip("psycopg")
    runtime_url, album_id = isolated_album_id
    with psycopg.connect(runtime_url) as connection:
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "insert into library.local_album_additional_artworks (album_id, slot, position, source_kind, cover_path)"
                " values (%s, 1, 4, 'local', 'x')",
                (album_id,),
            )


def test_postgres_rejects_a_second_extra_artbox_slot(isolated_album_id):
    psycopg = pytest.importorskip("psycopg")
    runtime_url, album_id = isolated_album_id
    with psycopg.connect(runtime_url) as connection:
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                "insert into library.local_album_additional_artworks (album_id, slot, source_kind, cover_path) values (%s, 2, 'local', 'x')",
                (album_id,),
            )
