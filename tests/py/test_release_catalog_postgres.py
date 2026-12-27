"""The release catalogue on real Postgres (migration 0760): one row per album, date-bounded reads, Add to Library.

Each test owns its rows through a unique artist name, so tests never see each other's data.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest

from music_app.services.release_catalog import PostgresReleaseCatalog
from music_app.services.release_identity import release_identity_key
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

TODAY = date(2026, 12, 26)


@pytest.fixture
def runtime_url(monkeypatch) -> str:
    _setup_url, url = _dedicated_database_urls_or_skip(monkeypatch)
    with isolatedPostgres._connect(url) as connection:
        present = connection.execute("select to_regclass('integration.release_catalog') is not null as ok").fetchone()["ok"]
    if not present:
        pytest.fail("Migration 0760 is not applied to the isolated database.", pytrace=False)
    return url


@pytest.fixture
def catalog(runtime_url):
    import psycopg
    from psycopg.rows import dict_row

    return PostgresReleaseCatalog(
        {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url},
        connect=lambda url: psycopg.connect(url, row_factory=dict_row),
    )


@pytest.fixture
def owned(runtime_url, monkeypatch):
    """A unique artist, a library and two accounts; everything is removed afterwards."""
    artist = f"Artist {uuid.uuid4().hex[:10]}"
    handle = "releases-" + artist[-10:]
    # The app's own role may not create libraries, so the setup role owns this fixture's rows.
    setup_url, _runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        accounts = [
            connection.execute(
                "insert into app.accounts (display_name, account_kind, username_display, username_normalized,"
                " contact_email, contact_email_normalized) values (%s, 'managed_user', %s, %s, %s, %s) returning id",
                (f"{artist} {n}", *(f"{name}-{n}" for name in (handle, handle)), *(f"{handle}-{n}@example.test",) * 2),
            ).fetchone()["id"]
            for n in (1, 2)
        ]
        library = connection.execute(
            "insert into library.libraries (owner_account_id, name) values (%s, %s) returning id", (accounts[0], artist)
        ).fetchone()["id"]
    yield {"artist": artist, "library": library, "adder": accounts[0], "other": accounts[1]}
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from integration.release_catalog where artist = %s", (artist,))
        connection.execute("delete from integration.release_shop_links where artist = %s", (artist,))
        connection.execute("delete from library.libraries where id = %s", (library,))
        connection.execute("delete from app.accounts where id = any(%s)", (accounts,))


def _release(artist: str, title: str, day: date, **changes) -> dict:
    return {
        "identity_key": release_identity_key(artist, title), "release_group_mbid": str(uuid.uuid4()),
        "release_mbid": str(uuid.uuid4()), "artist": artist, "title": title, "release_date": day,
        "date_precision": "day", "release_type": "Album", "genre": "Prog",
        "cover_url": "https://covers.example/a.jpg", "cover_thumbnail_url": "", **changes,
    }


def _mine(rows, artist):
    return [row for row in rows if row["artist"] == artist]


def test_new_and_upcoming_split_at_today_and_an_album_from_two_feeds_is_stored_once(catalog, owned):
    artist = owned["artist"]
    assert catalog.upsert_releases([
        _release(artist, "Out Yesterday", TODAY - timedelta(days=1)),
        _release(artist, "Out Today", TODAY),
        _release(artist, "Out Later", TODAY + timedelta(days=40), genre="World"),
        _release(artist, "Too Old", TODAY - timedelta(days=400)),
    ]) == 4
    # The same album again, named with edition wording and a moved date: no second row, the date follows.
    again = _release(artist, "Out Later (Deluxe Edition)", TODAY + timedelta(days=47), genre="World")
    assert catalog.upsert_releases([again]) == 1
    assert catalog.upsert_releases([again]) == 0  # nothing changed: nothing written

    scope = {"library_id": owned["library"], "account_id": owned["adder"], "may_remove": False, "today": TODAY}
    upcoming = _mine(catalog.list_releases(tab="upcoming", genres=[], **scope), artist)
    assert [(row["title"], row["date"]) for row in upcoming] == [
        ("Out Today", TODAY.isoformat()), ("Out Later", (TODAY + timedelta(days=47)).isoformat())]
    new = _mine(catalog.list_releases(tab="new", genres=[], **scope), artist)
    assert [row["title"] for row in new] == ["Out Yesterday"]
    world = _mine(catalog.list_releases(tab="upcoming", genres=["World", "Nonsense"], **scope), artist)
    assert [row["title"] for row in world] == ["Out Later"]
    assert upcoming[0]["cover_url"] == f"/home/releases/{upcoming[0]['id']}/cover"
    assert upcoming[0]["cover_thumbnail_url"].endswith("/cover?size=thumb")
    with pytest.raises(ValueError):
        catalog.list_releases(tab="everything", genres=[], **scope)


def test_added_album_is_seen_by_the_library_and_removed_only_by_its_adder_or_with_the_removal_action(catalog, owned):
    artist = owned["artist"]
    catalog.upsert_releases([_release(artist, "Wanted", TODAY + timedelta(days=10))])
    scope = {"library_id": owned["library"], "today": TODAY}
    release_id = _mine(catalog.list_releases(tab="upcoming", genres=[], account_id=owned["adder"], may_remove=False, **scope), artist)[0]["id"]

    assert catalog.add_to_library(release_id, library_id=owned["library"], account_id=owned["adder"]) is True
    assert catalog.add_to_library(release_id, library_id=owned["library"], account_id=owned["other"]) is True  # stays the adder's
    assert catalog.add_to_library(-1, library_id=owned["library"], account_id=owned["adder"]) is False

    as_adder = catalog.release(release_id, library_id=owned["library"], account_id=owned["adder"], may_remove=False)
    as_other = catalog.release(release_id, library_id=owned["library"], account_id=owned["other"], may_remove=False)
    as_manager = catalog.release(release_id, library_id=owned["library"], account_id=owned["other"], may_remove=True)
    assert (as_adder["added"], as_adder["can_remove"]) == (True, True)
    assert (as_other["added"], as_other["can_remove"]) == (True, False)
    assert as_manager["can_remove"] is True

    remove = lambda account, may: catalog.remove_from_library(  # noqa: E731
        release_id, library_id=owned["library"], account_id=account, may_remove=may)
    assert remove(owned["other"], False) == "forbidden"
    assert remove(owned["other"], True) == "removed"
    assert remove(owned["adder"], False) == "absent"
    assert catalog.release(release_id, library_id=owned["library"], account_id=owned["adder"], may_remove=False)["added"] is False


def test_details_fill_tracks_and_a_live_track_list_hides_the_album(catalog, owned):
    artist = owned["artist"]
    catalog.upsert_releases([_release(artist, "Studio", TODAY + timedelta(days=5)), _release(artist, "Concert", TODAY + timedelta(days=6))])
    scope = {"library_id": owned["library"], "account_id": owned["adder"], "may_remove": False, "today": TODAY}
    ids = {row["title"]: row["id"] for row in _mine(catalog.list_releases(tab="upcoming", genres=[], **scope), artist)}
    pending = {row["id"] for row in catalog.releases_needing_details(10_000)}
    assert set(ids.values()) <= pending

    tracks = [{"disc": 1, "position": 1, "title": "One", "length_seconds": 200}, {"disc": 1, "position": 2, "title": "Two", "length_seconds": 100}]
    catalog.save_details(ids["Studio"], tracks=tracks, label="Label")
    catalog.save_details(ids["Concert"], tracks=tracks, label="", hidden_reason="live")

    shown = _mine(catalog.list_releases(tab="upcoming", genres=[], **scope), artist)
    assert [(row["title"], row["track_count"], row["length_seconds"], row["label"]) for row in shown] == [("Studio", 2, 300, "Label")]
    assert catalog.release(ids["Studio"], **{k: v for k, v in scope.items() if k != "today"})["tracks"] == tracks
    assert not set(ids.values()) & {row["id"] for row in catalog.releases_needing_details(10_000)}


def test_the_same_edition_at_two_shops_is_one_line_with_two_links(catalog, owned):
    artist = owned["artist"]
    identity = release_identity_key(artist, "Shop Album")
    link = lambda shop, edition, **more: {  # noqa: E731
        "edition_key": f"{identity}|{edition}", "shop": shop, "url": f"https://{shop}.example/{edition}", "identity_key": identity,
        "artist": artist, "title": "Shop Album", "format": "LP", "edition_name": edition, "release_date": TODAY + timedelta(days=3),
        "listed_date": TODAY, "image_url": "https://cdn.example/a.jpg", "preorder": True, **more,
    }
    catalog.upsert_shop_links([link("one", "black"), link("two", "black"), link("one", "gold")])
    catalog.upsert_shop_links([link("one", "black")])  # seen again: still one row
    albums = [album for album in catalog.shop_editions() if album["artist"] == artist]
    assert len(albums) == 1
    album = albums[0]
    assert (album["date"], album["listed_date"], album["preorder"]) == ((TODAY + timedelta(days=3)).isoformat(), TODAY.isoformat(), True)
    assert album["image_url"].startswith("/home/shop-editions/") and album["image_url"].endswith("/image")
    assert sorted((edition["name"], sorted(shop["shop"] for shop in edition["shops"])) for edition in album["editions"]) == [
        ("black", ["one", "two"]), ("gold", ["one"])]
