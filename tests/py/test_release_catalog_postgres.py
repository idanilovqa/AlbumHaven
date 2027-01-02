"""The release catalogue on real Postgres (migrations 0910 and 0911): one row per album, date-bounded reads, Add to Library.

Each test owns its rows through a unique artist name, so tests never see each other's data.
"""
from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from music_app.services.release_catalog import PostgresReleaseCatalog
from music_app.services.release_identity import release_identity_key
from music_app.services.release_met_albums import Lookup
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

TODAY = date(2026, 12, 26)


@pytest.fixture
def runtime_url(monkeypatch) -> str:
    _setup_url, url = _dedicated_database_urls_or_skip(monkeypatch)
    with isolatedPostgres._connect(url) as connection:
        present = connection.execute("select to_regclass('integration.release_catalog') is not null as ok").fetchone()["ok"]
    if not present:
        pytest.fail("Migration 0910 is not applied to the isolated database.", pytrace=False)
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
        connection.execute("delete from integration.release_catalog where lower(artist) = lower(%s)", (artist,))
        connection.execute("delete from integration.release_shop_links where artist = %s", (artist,))
        connection.execute("delete from integration.release_reviews where lower(artist) = lower(%s)", (artist,))
        connection.execute("delete from integration.release_member_sites where address like %s", (f"%{handle}%",))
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


def test_each_member_has_their_own_want_and_only_the_removal_action_takes_out_what_others_want(catalog, owned):
    artist = owned["artist"]
    catalog.upsert_releases([_release(artist, "Wanted", TODAY + timedelta(days=10))])
    scope = {"library_id": owned["library"], "today": TODAY}
    release_id = _mine(catalog.list_releases(tab="upcoming", genres=[], account_id=owned["adder"], may_remove=False, **scope), artist)[0]["id"]

    assert catalog.add_to_library(release_id, library_id=owned["library"], account_id=owned["adder"]) is True
    assert catalog.add_to_library(-1, library_id=owned["library"], account_id=owned["adder"]) is False

    as_adder = catalog.release(release_id, library_id=owned["library"], account_id=owned["adder"], may_remove=False)
    as_other = catalog.release(release_id, library_id=owned["library"], account_id=owned["other"], may_remove=False)
    as_manager = catalog.release(release_id, library_id=owned["library"], account_id=owned["other"], may_remove=True)
    assert (as_adder["added"], as_adder["can_remove"]) == (True, True)
    assert (as_other["added"], as_other["can_remove"]) == (False, False)
    assert (as_manager["added"], as_manager["can_remove"]) == (False, True)

    remove = lambda account, may: catalog.remove_from_library(  # noqa: E731
        release_id, library_id=owned["library"], account_id=account, may_remove=may)
    added = lambda account: catalog.release(  # noqa: E731
        release_id, library_id=owned["library"], account_id=account, may_remove=False)["added"]
    assert remove(owned["other"], False) == "forbidden"
    # Taking an album off your own list, also with the removal action, leaves it on everyone else's.
    assert catalog.add_to_library(release_id, library_id=owned["library"], account_id=owned["other"]) is True
    assert (added(owned["adder"]), added(owned["other"])) == (True, True)
    assert remove(owned["other"], True) == "removed"
    assert (added(owned["adder"]), added(owned["other"])) == (True, False)
    assert remove(owned["other"], True) == "removed"
    assert remove(owned["adder"], False) == "absent"
    assert catalog.release(release_id, library_id=owned["library"], account_id=owned["adder"], may_remove=False)["added"] is False


def test_details_fill_tracks_and_a_live_track_list_hides_the_album(catalog, owned):
    artist = owned["artist"]
    catalog.upsert_releases([_release(artist, "Studio", TODAY + timedelta(days=5)), _release(artist, "Concert", TODAY + timedelta(days=6))])
    scope = {"library_id": owned["library"], "account_id": owned["adder"], "may_remove": False, "today": TODAY}
    ids = {row["title"]: row["id"] for row in _mine(catalog.list_releases(tab="upcoming", genres=[], **scope), artist)}
    met = catalog.met_albums()
    pending = {row["id"] for row in met.due(10_000)}
    assert set(ids.values()) <= pending

    tracks = [{"disc": 1, "position": 1, "title": "One", "length_seconds": 200}, {"disc": 1, "position": 2, "title": "Two", "length_seconds": 100}]
    cover = ({"url": "https://covers.example/a.jpg", "thumbnail_url": "", "source": "site"},)
    concert = [{**track, "title": f"{track['title']} (live)"} for track in tracks]
    met.remember_lookup(ids["Studio"], Lookup({"tracks": tracks, "label": "Label"}, cover, True, True))
    met.remember_lookup(ids["Concert"], Lookup({"tracks": concert}, cover, True, True))

    shown = _mine(catalog.list_releases(tab="upcoming", genres=[], **scope), artist)
    assert [(row["title"], row["track_count"], row["length_seconds"], row["label"]) for row in shown] == [("Studio", 2, 300, "Label")]
    assert catalog.release(ids["Studio"], **{k: v for k, v in scope.items() if k != "today"})["tracks"] == tracks
    assert not set(ids.values()) & {row["id"] for row in met.due(10_000)}


def test_the_same_edition_at_two_shops_is_one_line_with_two_links(catalog, owned):
    artist = owned["artist"]
    identity = release_identity_key(artist, "Shop Album")
    link = lambda shop, edition, **more: {  # noqa: E731
        "edition_key": f"{identity}|{edition}", "shop": shop, "url": f"https://{shop}.example/{edition}", "identity_key": identity,
        "artist": artist, "title": "Shop Album", "format": "LP", "edition_name": edition, "release_date": TODAY + timedelta(days=3),
        "listed_date": TODAY, "image_url": "https://cdn.example/a.jpg", "preorder": True, **more,
    }
    catalog.upsert_shop_links([link("one", "black"), link("two", "black", price="24.90", currency="USD"), link("one", "gold"),
                               link("three", "blue", price="20.00", currency="EUR")])
    catalog.upsert_shop_links([link("one", "black")])  # seen again: still one row
    albums = [album for album in catalog.shop_editions(account_id=owned["adder"]) if album["artist"] == artist]
    assert len(albums) == 1
    album = albums[0]
    assert (album["date"], album["listed_date"], album["preorder"]) == ((TODAY + timedelta(days=3)).isoformat(), TODAY.isoformat(), True)
    assert album["image_url"].startswith("/home/shop-editions/") and album["image_url"].endswith("/image")
    assert sorted((edition["name"], sorted(shop["shop"] for shop in edition["shops"])) for edition in album["editions"]) == [
        ("black", ["one", "two"]), ("blue", ["three"]), ("gold", ["one"])]
    catalog.keep_exchange_rates("2026-12-30", {"EUR": "1", "USD": "1.10"})
    [album] = [listed for listed in catalog.shop_editions(account_id=owned["adder"]) if listed["artist"] == artist]
    dollars = {shop["shop"]: shop["price_usd"] for edition in album["editions"] for shop in edition["shops"] if shop["price"]}
    assert dollars == {"two": "24.90", "three": "22.00"}
    prices = {shop["shop"]: (shop["price"], shop["currency"]) for edition in album["editions"] if edition["name"] == "black" for shop in edition["shops"]}
    assert float(prices["two"][0]) == 24.9 and prices["two"][1] == "USD" and not prices["one"][0]


def test_a_newsletter_is_read_again_only_when_due_and_never_more_than_three_times(catalog, runtime_url):
    message = f"<{uuid.uuid4().hex}@example.test>"
    try:
        assert catalog.newsletters_to_read([message]) == {message}
        catalog.record_newsletter(message, sender="Shop", received_at=None, found=2)
        assert catalog.newsletters_to_read([message]) == set()
        for expected in ({message}, {message}, set()):
            with isolatedPostgres._connect(runtime_url) as connection:
                connection.execute("update integration.release_newsletter_mail set read_at = now() - interval '11 days' where message_id = %s", (message,))
            assert catalog.newsletters_to_read([message]) == expected
            catalog.record_newsletter(message, sender="Shop", received_at=None, found=0)
    finally:
        with isolatedPostgres._connect(runtime_url) as connection:
            connection.execute("delete from integration.release_newsletter_mail where message_id = %s", (message,))


def test_recent_counts_a_listen_known_here_and_at_lastfm_once(owned, monkeypatch):
    """The Last.fm history table belongs to its own feature, so this test makes it inside a transaction it rolls back."""
    from contextlib import nullcontext

    import psycopg
    from psycopg.rows import dict_row

    from music_app.services.recent_albums import PostgresRecentAlbums

    setup_url, _runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    connection = psycopg.connect(setup_url, row_factory=dict_row)
    try:
        library, account = owned["library"], owned["adder"]
        album = connection.execute(
            "insert into library.local_albums (library_id, album_key, title) values (%s, %s, 'Album') returning id",
            (library, f"album-{owned['artist']}"),
        ).fetchone()["id"]
        track = connection.execute(
            "insert into library.local_tracks (library_id, album_id, track_key, title, duration_seconds)"
            " values (%s, %s, %s, 'Song', 200) returning id", (library, album, f"track-{owned['artist']}"),
        ).fetchone()["id"]
        connection.execute(
            "insert into integration.listen_history (library_id, account_id, track_id, played_at)"
            " values (%s, %s, %s, now() - interval '1 day')", (library, account, track),
        )
        recent = PostgresRecentAlbums({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: nullcontext(connection))
        load = lambda period: [row["play_count"] for row in recent.load(account_id=account, library_id=library, period=period)["albums"]]  # noqa: E731
        if connection.execute("select to_regclass('integration.lastfm_plays') is null as absent").fetchone()["absent"]:
            assert load("week") == [1]
            connection.execute("create table integration.lastfm_plays (account_id bigint, played_at bigint, name_id bigint, track_id bigint)")
        else:
            connection.execute("alter table integration.lastfm_plays drop constraint if exists lastfm_plays_name_id_fkey")
        # The same listen stamped at its start, one from another player, and one outside the week.
        for index, ago in enumerate(("1 day 190 seconds", "2 days", "20 days")):
            connection.execute(
                "insert into integration.lastfm_plays (account_id, played_at, name_id, track_id)"
                " values (%s, extract(epoch from now() - %s::interval)::bigint, %s, %s)", (account, ago, index + 1, track),
            )
        assert load("week") == [2]
        assert load("month") == [3]
        # A second album, played once but for long and last of all: each order puts the one it names first.
        other = connection.execute(
            "insert into library.local_albums (library_id, album_key, title, release_year, metadata)"
            " values (%s, %s, 'Zwölf', 1999, '{\"album_artist\": \"Älva\"}') returning id",
            (library, f"other-{owned['artist']}")).fetchone()["id"]
        long_track = connection.execute(
            "insert into library.local_tracks (library_id, album_id, track_key, title, duration_seconds)"
            " values (%s, %s, %s, 'Suite', 2000) returning id", (library, other, f"other-{owned['artist']}")).fetchone()["id"]
        connection.execute(
            "insert into integration.listen_history (library_id, account_id, track_id, played_at)"
            " values (%s, %s, %s, now() - interval '1 hour')", (library, account, long_track))
        listed = lambda **choice: [row["name"] for row in recent.load(account_id=account, library_id=library, **choice)["albums"]]  # noqa: E731
        assert listed() == ["Album", "Zwölf"]
        assert listed(order="last") == listed(order="time") == listed(order="year") == ["Zwölf", "Album"]
        found = recent.load(account_id=account, library_id=library, query="alva zwolf", order="artist")
        assert [row["name"] for row in found["albums"]] == ["Zwölf"] and found["album_count"] == 1
        assert recent.load(account_id=account, library_id=library, limit=1)["album_count"] == 2
    finally:
        connection.rollback()
        connection.close()


def test_an_album_names_its_exact_genres_and_a_later_read_never_empties_them(catalog, owned):
    """Owner (2027-01-01): "Metal" on every card; MusicBrainz and Discogs know more than that."""
    artist, day = owned["artist"], TODAY + timedelta(days=40)
    scope = {"library_id": owned["library"], "account_id": owned["adder"], "may_remove": False, "today": TODAY}
    genres = lambda: _mine(catalog.list_releases(tab="upcoming", genres=[], **scope), artist)[0]["genres"]  # noqa: E731
    release = _release(artist, "Exact", day, genre="Metal")
    catalog.upsert_releases([release])
    assert genres() == ["metal"]
    under = lambda name: bool(_mine(catalog.list_releases(tab="upcoming", genres=[name], **scope), artist))  # noqa: E731
    assert under("Metal") and not under("Prog")
    known = {**release, "genre_names": ["progressive metal", "ambient"], "filter_genres": ["Metal", "Prog", "Electronic"]}
    assert catalog.upsert_releases([known]) == 1
    assert catalog.upsert_releases([{**release, "genre_names": None}]) == 0
    assert genres() == ["progressive metal", "ambient"]
    # It is found under every filter its genres belong to (owner, 2027-01-01).
    assert under("Metal") and under("Prog") and under("Electronic") and not under("Folk")


def test_an_album_from_the_news_takes_musicbrainz_facts_later_and_never_replaces_them(catalog, owned):
    artist, day = owned["artist"], TODAY + timedelta(days=60)
    news = _release(artist, "First In The News", day, release_group_mbid=None, release_mbid=None, cover_url="")
    assert catalog.upsert_releases([news]) == 1
    assert catalog.listed_by_musicbrainz([news["identity_key"]]) == set()
    assert catalog.upsert_releases([{**news, "release_date": day + timedelta(days=7)}]) == 1  # the news moved the date
    listed = _release(artist, "First In The News", day + timedelta(days=14))
    assert catalog.upsert_releases([listed]) == 1
    assert catalog.listed_by_musicbrainz([news["identity_key"], "nobody|nothing"]) == {news["identity_key"]}
    assert catalog.upsert_releases([news]) == 0
    scope = {"library_id": owned["library"], "account_id": owned["adder"], "may_remove": False, "today": TODAY}
    rows = _mine(catalog.list_releases(tab="upcoming", genres=[], **scope), artist)
    assert [(row["title"], row["date"]) for row in rows] == [("First In The News", (day + timedelta(days=14)).isoformat())]


def test_what_each_site_answered_last_is_read_back(catalog):
    source = f"feed:Test {uuid.uuid4().hex}"
    catalog.record_refresh(source, status="refused", error_class="SourceRefused")
    state = catalog.source_states()[source]
    assert state["last_status"] == "refused" and state["last_finished_at"] is not None
    with catalog._connection() as connection:
        connection.execute("delete from integration.release_refresh_state where source = %s", (source,))


def test_reviews_sites_and_switches_are_each_members_own(catalog, owned):
    from music_app.services.release_reviews import Review

    artist, adder, other = owned["artist"], owned["adder"], owned["other"]
    host = f"releases-{artist[-10:]}.example"
    louder = Review("feed:Louder", "Louder", f"https://louder.example/{host}", artist, "Reviewed", "8 / 10", "https://cdn.example/r.jpg", TODAY)
    assert catalog.upsert_reviews([louder]) == 1
    assert catalog.upsert_reviews([louder]) == 0  # read again, unchanged: nothing is written

    site = catalog.add_member_site(adder, f"https://{host}/", host)
    assert catalog.add_member_site(adder, f"https://{host}/", host)["id"] == site["id"]  # added twice: one site
    assert (site["status"], site["reader"]) == ("waiting", "")
    catalog.save_member_site_read(site["id"], {
        "name": "A Blog", "kind": "news", "reader": "feed", "read_url": f"https://{host}/feed", "status": "ok", "reason": ""})
    assert [(row["name"], row["status"]) for row in catalog.member_sites(adder)] == [("A Blog", "ok")]
    assert catalog.member_sites(other) == []
    assert site["id"] in {row["id"] for row in catalog.member_sites_to_read()}

    key = f"site:{site['id']}"
    catalog.upsert_reviews([Review(key, "A Blog", f"https://{host}/post", artist, "Own Pick", "", "", TODAY)], site_id=site["id"])
    identity = release_identity_key(artist, "Own Shop Album")
    catalog.upsert_shop_links([{
        "edition_key": f"{identity}|cd", "shop": "A Blog", "url": f"https://{host}/cd", "identity_key": identity, "artist": artist,
        "title": "Own Shop Album", "format": "CD", "edition_name": "cd", "release_date": TODAY, "listed_date": TODAY,
        "image_url": "", "preorder": False, "site_id": site["id"],
    }])

    def seen(account):
        return [(review["title"], review["verdict"], review["site"]) for review in catalog.list_reviews(account_id=account, query=artist)["reviews"]
                if review["artist"] == artist]

    def shop_titles(account):
        return [album["title"] for album in catalog.shop_editions(account_id=account) if album["artist"] == artist]

    assert seen(adder) == [("Own Pick", "", "A Blog"), ("Reviewed", "8 / 10", "Louder")]
    assert seen(other) == [("Reviewed", "8 / 10", "Louder")]  # another member's site is not theirs
    assert shop_titles(adder) == ["Own Shop Album"] and shop_titles(other) == []
    [reviewed] = catalog.list_reviews(account_id=other, query=artist)["reviews"]
    assert (reviewed["score"], reviewed["score_by"], reviewed["image_url"]) == (80, "site", "")

    # A switch is the member's own: off for one, still on for the other.
    catalog.set_site_switch(adder, "feed:Louder", enabled=False)
    catalog.set_site_switch(adder, "feed:Louder", enabled=False)
    assert catalog.site_switches(adder) == {"feed:Louder"} and catalog.site_switches(other) == set()
    assert seen(adder) == [("Own Pick", "", "A Blog")] and seen(other) == [("Reviewed", "8 / 10", "Louder")]
    catalog.set_site_switch(adder, key, enabled=False)
    assert seen(adder) == [] and shop_titles(adder) == []
    catalog.set_site_switch(adder, key, enabled=True)
    catalog.set_site_switch(adder, "feed:Louder", enabled=True)
    assert len(seen(adder)) == 2 and catalog.site_switches(adder) == set()

    # So are the genres New and Upcoming open with; they are listed in the order of the filter.
    for genre in ("Jazz", "Prog", "Prog"):
        catalog.set_member_genre(adder, genre, chosen=True)
    assert catalog.member_genres(adder) == ["Prog", "Jazz"] and catalog.member_genres(other) == []
    catalog.set_member_genre(adder, "Prog", chosen=False)
    assert catalog.member_genres(adder) == ["Jazz"]

    # Removing a site is for the member who has it; with its last member go its reviews and editions.
    assert catalog.remove_member_site(other, site["id"]) is False
    assert catalog.remove_member_site(adder, site["id"]) is True
    assert seen(adder) == [("Reviewed", "8 / 10", "Louder")] and shop_titles(adder) == []
    assert site["id"] not in {row["id"] for row in catalog.member_sites_to_read()}


def _review(artist, title, verdict, posted, site="Louder"):
    from music_app.services.release_reviews import Review

    return Review(f"feed:{site}", site, f"https://{site.lower()}.example/{artist[-10:]}/{title}", artist, title, verdict, "", posted)


def test_reviews_are_found_by_name_site_and_year_and_sorted_on_one_scale(catalog, owned):
    artist, account = owned["artist"], owned["adder"]
    catalog.upsert_reviews([
        _review(artist, "Middling", "3 / 5", date(2026, 12, 20)), _review(artist, "Superb", "9.5 / 10", date(2025, 3, 1), "NME"),
        _review(artist, "Unrated Étude", "", date(2026, 12, 24))])
    titles = lambda **filters: [review["title"] for review in catalog.list_reviews(  # noqa: E731
        account_id=account, **{"query": artist, **filters})["reviews"]]
    assert titles() == ["Unrated Étude", "Middling", "Superb"]
    assert titles(sort="rating") == ["Superb", "Middling", "Unrated Étude"]
    assert titles(site="feed:NME") == titles(year=2025) == ["Superb"]
    assert titles(query=f"{artist} etude") == ["Unrated Étude"]
    assert titles(query=f"{artist} 100%") == []
    facets = catalog.review_facets(account_id=account)
    assert {"key": "feed:NME", "name": "NME"} in facets["sites"] and {2025, 2026} <= set(facets["years"])


def test_an_album_several_sites_review_is_one_card_placed_by_their_average(catalog, owned):
    """Owner (2027-01-01): Steven Wilson's "Requiem for a Village" stood on the page twice."""
    artist, account = owned["artist"], owned["adder"]
    catalog.upsert_reviews([
        _review(artist, "REQUIEM", "9 / 10", date(2026, 11, 2)), _review(artist, "Requiem", "6 / 10", date(2026, 11, 20), "NME"),
        _review(artist, "Steady", "8 / 10", date(2026, 11, 10))])
    shown = lambda **filters: [(review["title"], review["verdict"], review["more_sites"]) for review in catalog.list_reviews(  # noqa: E731
        account_id=account, query=artist, **filters)["reviews"]]
    assert shown() == [("Requiem", "6 / 10", 1), ("Steady", "8 / 10", 0)]
    assert shown(sort="rating") == [("Steady", "8 / 10", 0), ("Requiem", "6 / 10", 1)]  # 75 on average
    assert shown(site="feed:Louder", sort="rating") == [("REQUIEM", "9 / 10", 1), ("Steady", "8 / 10", 0)]
    # A site the member switched off neither hides the album nor counts.
    catalog.set_site_switch(account, "feed:NME", enabled=False)
    assert shown() == [("Steady", "8 / 10", 0), ("REQUIEM", "9 / 10", 0)]
    catalog.set_site_switch(account, "feed:NME", enabled=True)
    # A rating that comes in later moves the album.
    catalog.upsert_reviews([_review(artist, "Requiem", "10 / 10", date(2026, 11, 20), "NME")])
    assert [title for title, *_ in shown(sort="rating")] == ["Requiem", "Steady"]


def test_an_album_takes_its_own_spelling_and_names_its_pages_at_the_databases(catalog, owned):
    """Owner (2027-01-01): a site's capitals are not how the band writes itself."""
    artist, scope = owned["artist"], {"account_id": owned["adder"], "library_id": owned["library"]}
    catalog.upsert_reviews([_review(artist.upper(), "A SATANIC SLAUGHTER BEGINNING", "1 / 5", TODAY)])
    catalog.add_page_rows()
    [review] = catalog.list_reviews(query=artist, **scope)["reviews"]
    group = str(uuid.uuid4())
    catalog.met_albums().remember_lookup(review["release_id"], Lookup(
        {"release_group_mbid": group, "discogs_release_id": 77, "artist_name": artist, "credited": artist,
         "title": "A Satanic Slaughter Beginning"}, (), True, False))
    [review] = catalog.list_reviews(query=artist, **scope)["reviews"]
    assert (review["artist"], review["title"]) == (artist, "A Satanic Slaughter Beginning")
    release = catalog.release(review["release_id"], may_remove=False, **scope)
    assert [(link["provider"], link["url"]) for link in release["external_links"]] == [
        ("musicbrainz", f"https://musicbrainz.org/release-group/{group}"), ("discogs", "https://www.discogs.com/release/77")]


def test_a_shop_shows_its_edition_while_the_albums_page_shows_the_albums_cover(catalog, owned):
    """Owner (2027-01-01): the box set's picture stood as the album's cover."""
    artist, scope = owned["artist"], {"account_id": owned["adder"], "library_id": owned["library"]}
    identity = release_identity_key(artist, "Boxed")
    catalog.upsert_shop_links([{
        "edition_key": f"{identity}|box", "shop": "GEP", "url": f"https://shop.example/{artist}", "identity_key": identity,
        "artist": artist, "title": "Boxed", "format": "Box set", "edition_name": "box", "release_date": TODAY,
        "listed_date": TODAY, "image_url": "https://cdn.example/box.jpg", "preorder": False}])
    catalog.add_page_rows()
    row = lambda: next(album for album in catalog.shop_editions(**scope) if album["artist"] == artist)  # noqa: E731
    page = lambda: catalog.release(row()["release_id"], may_remove=False, **scope)  # noqa: E731
    assert row()["image_url"].startswith("/home/shop-editions/")
    assert page()["cover_url"] == row()["image_url"], "better than nothing until the cover is found"
    due = next(album for album in catalog.met_albums().due(10_000) if album["id"] == row()["release_id"])
    assert due["pictures"] == [] and due["needs_cover"]
    cover = {"url": "https://covers.example/real.jpg", "thumbnail_url": "", "source": "archive"}
    catalog.met_albums().remember_lookup(row()["release_id"], Lookup(None, (cover,), False, True))
    assert row()["image_url"].startswith("/home/shop-editions/")
    assert page()["cover_url"] == f"/home/releases/{row()['release_id']}/cover"


def test_a_reviews_picture_stands_in_until_the_albums_cover_is_found(catalog, owned):
    artist, scope = owned["artist"], {"account_id": owned["adder"], "library_id": owned["library"]}
    identity = release_identity_key(artist, "Triple")
    catalog.upsert_reviews([SimpleNamespace(
        source="feed:The Prog Mind", site_name="The Prog Mind", url=f"https://mind.example/{artist}", identity_key=identity,
        artist=artist, title="Triple", verdict="", score=None, image_url="https://mind.example/1.jpg", posted=TODAY)])
    catalog.add_page_rows()
    waiting = lambda: next((row for row in catalog.source_pictures_to_try(10_000) if row["pictures"] == ["https://mind.example/1.jpg"]), None)  # noqa: E731
    release_id = waiting()["id"]
    catalog.save_source_picture(release_id, "https://mind.example/1.jpg")
    assert waiting() is None, "tried once"
    assert catalog.cover_source(release_id, thumbnail=True) == "https://mind.example/1.jpg"
    assert release_id not in {row["id"] for row in catalog.pictures_to_store(10_000)}, "its picture is stored already"
    due = lambda: next((row for row in catalog.met_albums().due(10_000) if row["id"] == release_id), None)  # noqa: E731
    assert due()["needs_cover"], "the album's own cover is still searched for"
    cover = {"url": "https://covers.example/real.jpg", "thumbnail_url": "", "source": "archive"}
    catalog.met_albums().remember_lookup(release_id, Lookup(None, (cover,), False, True))
    assert catalog.cover_source(release_id, thumbnail=True) == "https://covers.example/real.jpg"
    assert release_id in {row["id"] for row in catalog.pictures_to_store(10_000)}
    assert catalog.release(release_id, may_remove=False, **scope)["title"] == "Triple"


def test_an_artist_of_the_library_or_close_to_one_it_plays_is_near(catalog, owned, monkeypatch):
    artist = owned["artist"]
    near = catalog.near_artists
    assert near.near([artist, f"{artist} Nobody"]) == set()
    with catalog._connection() as connection:
        connection.execute(
            """insert into integration.similar_artists (seed_key, artist_key, name, match)
               values (%s, library.release_artist_key(%s), %s, 0.9)""", (f"seed {artist}", artist, artist))
    try:
        assert near.near([artist.upper(), f"{artist} Nobody"]) == {artist.upper()}
        day, scope = TODAY + timedelta(days=12), {"library_id": owned["library"], "account_id": owned["adder"], "may_remove": False}
        catalog.upsert_releases([_release(f"0 {artist}", "Stranger", day), _release(artist, "Close", day)])
        near.mark_listed()
        listed = [row["title"] for row in catalog.list_releases(tab="upcoming", genres=[], today=TODAY, **scope) if artist in row["artist"]]
        assert listed == ["Close", "Stranger"]
    finally:
        with catalog._connection() as connection:
            connection.execute("delete from integration.similar_artists where seed_key = %s", (f"seed {artist}",))
            connection.execute("delete from integration.release_catalog where artist = %s", (f"0 {artist}",))


def test_a_review_without_a_rating_is_asked_about_once_and_the_sites_own_rating_wins(catalog, owned):
    artist, account = owned["artist"], owned["adder"]
    source = _review(artist, "Unrated", "", TODAY).source
    catalog.upsert_reviews([_review(artist, "Unrated", "", TODAY), _review(artist, "Rated", "8 / 10", TODAY)])
    waiting = lambda *on_page: [row for row in catalog.reviews_to_estimate(on_page, 1000) if row["artist"] == artist]  # noqa: E731
    assert waiting(source) == [], "its own page may still print a rating"
    [row] = waiting()
    assert row["title"] == "Unrated"
    # A source whose words never go to Claude is not asked about, and the albums it reviewed are known by id.
    assert [r for r in catalog.reviews_to_estimate((), 1000, never=[source]) if r["artist"] == artist] == []
    assert catalog.albums_reviewed_by([source], []) == set()

    catalog.save_estimate(row["id"], ("Truly majestic", 92))
    assert waiting() == []
    shown = lambda: next(review for review in catalog.list_reviews(account_id=account, query=artist)["reviews"]  # noqa: E731
                         if review["title"] == "Unrated")
    assert (shown()["verdict"], shown()["score"], shown()["score_by"]) == ("Truly majestic", 92, "claude")
    catalog.upsert_reviews([_review(artist, "Unrated", "", TODAY)])
    assert shown()["score_by"] == "claude", "reading the feed again keeps the estimate"
    catalog.upsert_reviews([_review(artist, "Unrated", "7 / 10", TODAY)])
    assert (shown()["verdict"], shown()["score"], shown()["score_by"]) == ("7 / 10", 70, "site")


def test_a_reviewed_album_gets_a_page_of_its_own_which_no_release_list_shows(catalog, owned):
    artist, account, library = owned["artist"], owned["adder"], owned["library"]
    catalog.upsert_reviews([_review(artist, "Only Reviewed", "8 / 10", TODAY)])
    catalog.add_page_rows()
    scope = {"account_id": account, "library_id": library, "may_remove": False}
    [review] = catalog.list_reviews(query=artist, **scope)["reviews"]
    release = catalog.release(review["release_id"], **scope)
    assert (release["title"], release["facts_known"]) == ("Only Reviewed", False)
    for tab in ("new", "upcoming"):
        assert _mine(catalog.list_releases(tab=tab, genres=[], today=TODAY, **scope), artist) == []
    catalog.met_albums().remember_lookup(review["release_id"], Lookup(asked_facts=True))
    assert catalog.release(review["release_id"], **scope)["facts_known"] is True
    assert catalog.add_to_library(review["release_id"], library_id=library, account_id=account)
    [review] = catalog.list_reviews(query=artist, **scope)["reviews"]
    assert review["added"] is True and review["can_remove"] is True
    # Announced later, it is an ordinary release.
    catalog.upsert_releases([_release(artist, "Only Reviewed", TODAY + timedelta(days=20))])
    assert [row["title"] for row in _mine(catalog.list_releases(tab="upcoming", genres=[], today=TODAY, **scope), artist)] == ["Only Reviewed"]


def test_an_article_about_several_albums_gives_way_to_one_review_for_each(catalog, owned):
    artist, account = owned["artist"], owned["adder"]
    article = replace(_review(artist, f"{artist}, Someone Else", "", TODAY), artist="Several albums")
    catalog.upsert_reviews([article])
    [row] = [row for row in catalog.reviews_to_check([], 1000) if row["url"] == article.url]
    parts = [{"artist": artist, "title": title, "verdict": verdict, "score": score, "image_url": "",
              "url": f"{article.url}#{title.lower()}", "identity_key": release_identity_key(artist, title)}
             for title, verdict, score in (("One", "9 / 10", 90), ("Two", "", None))]
    catalog.split_review(row["id"], parts)
    catalog.upsert_reviews([article])  # the feed still lists the article
    shown = catalog.list_reviews(account_id=account, query=artist)["reviews"]
    assert sorted((review["artist"], review["title"], review["verdict"]) for review in shown) == [
        (artist, "One", "9 / 10"), (artist, "Two", "")]
    assert not [row for row in catalog.reviews_to_check([], 1000) if row["url"] == article.url]


def test_an_album_two_sources_name_differently_is_shown_once_with_its_source(catalog, owned):
    artist, today = owned["artist"], date.today()
    day = today + timedelta(days=9)
    scope = {"account_id": owned["adder"], "library_id": owned["library"], "may_remove": False}
    catalog.upsert_releases([_release(artist, "1126", day, source="MusicBrainz"), _release(artist, f"{artist} 1126", day),
                             _release(artist, "1127", day)])
    catalog.hide_doubles()
    shown = _mine(catalog.list_releases(tab="upcoming", genres=[], today=today, **scope), artist)
    assert sorted(row["title"] for row in shown) == ["1126", "1127"]
    assert next(row for row in shown if row["title"] == "1126")["source"] == "MusicBrainz"


def _row(url, release_id):
    with isolatedPostgres._connect(url) as connection:
        return connection.execute(
            """select c.*, a.identity as artist_identity, floor(extract(epoch from c.lookup_due_at - now() + interval '1 hour') / 86400)::int as days
               from integration.release_catalog c left join integration.release_artists a on a.id = c.artist_id
               where c.id = %s""", (release_id,)).fetchone()


def test_an_album_nobody_knows_is_asked_about_less_and_less_and_a_busy_database_costs_it_nothing(catalog, owned, runtime_url):
    artist = owned["artist"]
    catalog.upsert_reviews([_review(artist, "Obscure", "8 / 10", TODAY)])
    catalog.add_page_rows()
    [review] = catalog.list_reviews(query=artist, account_id=owned["adder"])["reviews"]
    met, album = catalog.met_albums(), review["release_id"]
    waits = []
    for _again in range(6):
        met.remember_lookup(album, Lookup(asked_facts=True, asked_cover=True))
        waits.append(_row(runtime_url, album)["days"])
    assert waits == [1, 3, 7, 30, 90, 90]
    met.remember_lookup(album, Lookup(asked_facts=True, busy=True))
    row = _row(runtime_url, album)
    assert (row["lookup_misses"], row["days"]) == (5, 0)
    assert row["artist_identity"].startswith("name:")
    assert album not in {due["id"] for due in met.due(10_000)}


def test_a_reviewed_album_that_is_an_announced_one_under_another_name_becomes_one_with_it(catalog, owned, runtime_url):
    artist, group, person = owned["artist"], str(uuid.uuid4()), str(uuid.uuid4())
    day, scope = date.today() + timedelta(days=9), {"account_id": owned["adder"], "library_id": owned["library"]}
    catalog.upsert_releases([_release(artist, "Etudes", day, release_group_mbid=group)])
    catalog.upsert_reviews([_review(artist, "The Studies", "8 / 10", TODAY)])
    catalog.add_page_rows()
    [review] = catalog.list_reviews(query=artist, **scope)["reviews"]
    met = catalog.met_albums()
    tracks = [{"disc": 1, "position": 1, "title": "One", "length_seconds": 200}]
    cover = {"url": "https://covers.example/a.jpg", "thumbnail_url": "", "source": "archive"}
    kept = met.remember_lookup(review["release_id"], Lookup(
        {"release_group_mbid": group, "artist_mbid": person, "artist_name": artist, "tracks": tracks}, (cover,), True, True))
    assert kept != review["release_id"] and _row(runtime_url, review["release_id"]) is None
    row = _row(runtime_url, kept)
    assert (row["title"], row["release_date"], row["track_count"], row["lookup_due_at"]) == ("Etudes", day, 1, None)
    assert row["artist_identity"] == f"mbid:{person}"
    # The other name leads to it from now on, and brings no new row.
    catalog.upsert_reviews([replace(_review(artist, "The Studies", "9 / 10", TODAY), url=f"https://other.example/{artist}")])
    catalog.add_page_rows()
    assert {found["release_id"] for found in catalog.list_reviews(query=artist, **scope)["reviews"]} == {kept}


def test_a_wanted_album_that_comes_out_is_announced_until_dismissed(catalog, owned, monkeypatch):
    artist, account, library = owned["artist"], owned["adder"], owned["library"]
    soon = date.today() + timedelta(days=5)
    catalog.upsert_releases([_release(artist, "Soon", soon), _release(artist, "Out Already", date.today() - timedelta(days=5))])
    setup_url, _runtime = _dedicated_database_urls_or_skip(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        ids = {row["title"]: row["id"] for row in connection.execute(
            "select id, title from integration.release_catalog where artist = %s", (artist,)).fetchall()}
    for release_id in ids.values():
        assert catalog.add_to_library(release_id, library_id=library, account_id=account)
    assert catalog.released_albums(library, account, date.today()) == []
    # An album that was out when it was added is no news.
    assert [album["title"] for album in catalog.released_albums(library, account, soon)] == ["Soon"]
    assert catalog.released_albums(library, owned["other"], soon) == [], "the notice is for whoever wants it"
    catalog.dismiss_released_album(ids["Soon"], library, account)
    assert catalog.released_albums(library, account, soon) == []


def test_a_year_of_reviews_is_asked_for_by_a_member_and_a_failing_site_is_counted(catalog, owned):
    """0928: each member's own years; a site's failed reads in a row end with its next answer."""
    account, other = owned["adder"], owned["other"]
    source = f"Archive {owned['artist']}"
    catalog.ask_review_year(2020, account)
    catalog.ask_review_year(2020, account)
    catalog.ask_review_year(2018, other)
    assert catalog.review_years_asked(account) == [2020]
    assert {2018, 2020} <= set(catalog.review_years_asked())
    catalog.forget_review_year(2020, account)
    assert catalog.review_years_asked(account) == [] and catalog.review_years_asked(other) == [2018]
    catalog.forget_review_year(2018, other)

    catalog.note_archive_failure(source)
    catalog.note_archive_failure(source)
    assert catalog.archive_states()[source]["failed_reads"] == 2
    catalog.save_archive_page(source, page=3, found=0, oldest=date(2021, 5, 1), finished=False)
    state = catalog.archive_states()[source]
    assert (state["failed_reads"], state["next_page"], state["last_page_reached"]) == (0, 4, False)
    catalog.save_archive_page(source, page=4, found=0, oldest=None, finished=True, last_page=True)
    state = catalog.archive_states()[source]
    assert (state["oldest"], state["last_page_reached"]) == (date(2021, 5, 1), True)


def test_where_an_album_can_be_listened_to_is_kept_per_album_and_asked_again_only_while_nothing_is_found(catalog, owned, runtime_url):
    artist = owned["artist"]
    catalog.upsert_releases([_release(artist, "Heard", TODAY), _release(artist, "Unheard", TODAY)])
    with isolatedPostgres._connect(runtime_url) as connection:
        ids = {row["title"]: row["id"] for row in connection.execute(
            "select id, title from integration.release_catalog where artist = %s", (artist,)).fetchall()}
    due = lambda: {row["id"] for row in catalog.listen_links_due(100000)} & set(ids.values())  # noqa: E731
    assert due() == set(ids.values()), "never asked about"

    catalog.save_listen_links(ids["Unheard"], {}, {"First": {"deezer": "https://www.deezer.com/track/5"}}, ask_again=True)
    catalog.save_listen_links(
        ids["Heard"], {"deezer": "https://www.deezer.com/album/3", "spotify": "https://open.spotify.com/album/1"},
        {"First": {"apple": "https://music.apple.com/us/album/a/8?i=9"}}, ask_again=True)
    assert due() == set(), "one has its album, the other is asked about again in a week"
    # Its songs are kept only while no service has the album itself; Spotify is named first.
    assert catalog.listen_links(ids["Heard"]) == {"album": [
        {"service": "spotify", "url": "https://open.spotify.com/album/1"},
        {"service": "deezer", "url": "https://www.deezer.com/album/3"}], "songs": {}}
    assert catalog.listen_links(ids["Unheard"]) == {
        "album": [], "songs": {"First": [{"service": "deezer", "url": "https://www.deezer.com/track/5"}]}}

    with isolatedPostgres._connect(runtime_url) as connection:
        connection.execute(
            "update integration.release_catalog set listen_again_at = now() - interval '1 minute'"
            " where id = any(%s) and listen_again_at is not null",
            (list(ids.values()),))
    assert due() == {ids["Unheard"]}, "a week on: only the album no service had"
    # The album came out at a service: its songs' links give way to it, and it is not asked about again.
    catalog.save_listen_links(ids["Unheard"], {"apple": "https://music.apple.com/us/album/unheard/2"}, {}, ask_again=True)
    assert catalog.listen_links(ids["Unheard"]) == {
        "album": [{"service": "apple", "url": "https://music.apple.com/us/album/unheard/2"}], "songs": {}}
    assert due() == set()
