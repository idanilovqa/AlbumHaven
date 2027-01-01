"""What Discogs lacks is labelled in the persisted Problematic Files index, "Discogs: Missing the album" or "Discogs:
Missing the edition" (0537, real Postgres): only a complete, current answer counts, a match of any kind takes the
label away, and the owner's "Not on Discogs" keeps it away. Every change marks the album in the writer's own transaction.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

from music_app.services.album_web_page import AlbumWebPageRepository
from music_app.services.discogs_edition_scoring import SCORER_VERSION
from music_app.services.discogs_lacks import keep_off_discogs
from tests.e2e.support import isolatedPostgres
from tests.py.test_discogs_information import AGREE, EDITION_REASONS, LATER, _reasons
from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    _album,
    _by_name,
    _clear_marks,
    _marked,
    _page,
    _sql,
    labelled_library,
    watcher_repair_inventory,
)

LABELS = {"album": "Discogs: Missing the album", "edition": "Discogs: Missing the edition"}
RELEASE = 4500033
ALBUM = {"asked": ["“Quiet Album” by Owner"], "compared": 0, "closest": None, "seen": [
    {"id": 700, "title": "Quiet Demos", "artist": "Owner", "year": "2004", "songs": {"agreeing": 2, "files": 2},
     "fits": ["2 of your 2 tracks", "Same artist"], "why": "Another title"},
    # Stored before its songs had to support a suggestion: never shown.
    {"id": 701, "title": "Quiet Nights", "artist": "Owner", "year": "2004", "fits": ["Same artist"], "why": "Another title"}]}
EDITION = {"asked": [], "seen": [], "compared": 14, "closest": {
    "id": RELEASE, "title": "Quiet Album", "artist": "Owner", "year": "2004",
    "songs": {"agreeing": 2, "files": 2}, "differs": ["It has 2 discs, your album 1"]}}
SEARCHED = {"album": ALBUM, "edition": EDITION}
HOLDS_MOST, HOLDS_FEW = (Jsonb(_reasons(f"{held} of your 9 tracks are on it", AGREE)) for held in (6, 2))


def _answer(fixture, album, state="not_found", **values):
    row = {**album, "state": state, "release": None, "score": None, "fit": None, "searched": None, "lacks": None,
           "outdated": False, "version": SCORER_VERSION, "reasons": Jsonb([]), **values}
    _sql(fixture, "insert into library.local_album_discogs_editions (library_id, album_key, state, discogs_release_id,"
                  " score, fit, reasons, searched, discogs_lacks, search_outdated, searched_signature, scorer_version,"
                  " observed_at) values (%(library_id)s, %(album_key)s, %(state)s, %(release)s, %(score)s, %(fit)s,"
                  " %(reasons)s, %(searched)s, %(lacks)s, %(outdated)s, 'sig', %(version)s, now())"
                  " on conflict (library_id, album_key) do update set state = excluded.state,"
                  " discogs_release_id = excluded.discogs_release_id, score = excluded.score, fit = excluded.fit,"
                  " reasons = excluded.reasons, searched = excluded.searched, discogs_lacks = excluded.discogs_lacks,"
                  " search_outdated = excluded.search_outdated, scorer_version = excluded.scorer_version,"
                  " observed_at = excluded.observed_at", row)


def _lacks(fixture, album, missing, **values):
    if missing == "edition":
        # Discogs has the album: its closest edition is stored with the answer.
        _release(fixture)
        values = {"state": "partial", "release": RELEASE, "score": 40, "fit": "partial", **values}
    _answer(fixture, album, **{"searched": Jsonb(SEARCHED[missing]), "lacks": missing, **values})


def _labels(fixture, name="Quiet Album"):
    return [reason for reason in _by_name(_page(fixture))[name]["problem_reasons"] if reason in LABELS.values()]


def _release(fixture):
    _sql(fixture, "insert into integration.discogs_releases (id, title, refreshed_at)"
                  " values (%(id)s, 'Quiet Album', now()) on conflict do nothing", {"id": RELEASE})


@pytest.mark.parametrize("missing", LABELS)
def test_live_what_discogs_lacks_is_labelled_with_its_detail_and_filtered_by_it(labelled_library, missing):
    fixture, label = labelled_library, LABELS[missing]
    quiet = _album(fixture, "Quiet Album")
    assert _labels(fixture) == [], "not asked yet"
    _clear_marks(fixture)
    _lacks(fixture, quiet, missing)
    assert _marked(fixture, quiet), "the answer marks its album in the writer's transaction"
    item = _by_name(_page(fixture))["Quiet Album"]
    assert _labels(fixture) == [label], "one of the two at most"
    detail = item["discogs_lacks"]
    assert (detail["missing"], detail["asked"], detail["compared"]) == (
        missing, SEARCHED[missing]["asked"], SEARCHED[missing]["compared"])
    if missing == "album":
        assert [seen["id"] for seen in detail["seen"]] == [700]
    shown = detail["closest"] if missing == "edition" else detail["seen"][0]
    assert shown["discogs_url"] == f"https://www.discogs.com/release/{shown['id']}"
    assert detail["proposed"] is (missing == "edition"), "a partly matching edition is proposed"
    # Research's flags about Discogs' information add no second Discogs label.
    for reason in ("missing_from_discogs", "discogs_lacks_web_facts"):
        _sql(fixture, "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source,"
                      " provider, reason) values (%(library_id)s, 'album', %(album_key)s, 'automatic', 'discogs', %(reason)s)",
             {**quiet, "reason": reason})
        assert [found for found in _by_name(_page(fixture))["Quiet Album"]["problem_reasons"]
                if found.startswith("Discogs:")] == [label]
    assert label in _page(fixture)["problem_reason_types"]
    assert [row["name"] for row in _page(fixture, reasons=(label,), query="quiet")["items"]] == ["Quiet Album"]
    assert "discogs_lacks" not in _by_name(_page(fixture, owner=False))["Quiet Album"]
    _clear_marks(fixture)
    _lacks(fixture, quiet, missing)
    assert not _marked(fixture, quiet), "the same answer again marks nothing"


def test_live_a_closest_edition_stored_without_its_counts_is_shown_as_far_as_its_reasons_support_it(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    old = {**EDITION, "closest": {key: value for key, value in EDITION["closest"].items() if key != "songs"}}
    for held, shown in ((6, RELEASE), (2, None)):
        _lacks(fixture, quiet, "edition", searched=Jsonb({**old, "compared": held}), reasons=Jsonb([
            {"key": "tracks", "agrees": False, "text": f"{held} of your 9 tracks are on it"},
            {"key": "lengths", "agrees": True, "text": "Track lengths agree"}]))
        detail = _by_name(_page(fixture))["Quiet Album"]["discogs_lacks"]
        assert ((detail["closest"] or {}).get("id"), detail["proposed"]) == (shown, shown is not None)
        assert _labels(fixture) == [LABELS["edition"]], "the label stays"


def test_live_the_rule_of_0549_says_of_every_edition_what_python_says(labelled_library):
    for reasons, shown in EDITION_REASONS:
        [row] = _sql(labelled_library, "select library.discogs_edition_songs_support(%(reasons)s) as shown",
                     {"reasons": Jsonb([*reasons, LATER])})
        assert row["shown"] is shown, reasons


def _run_0549(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(Path("migrations/postgres/0549_show_a_closest_discogs_edition_only_by_its_songs.sql").read_text(
            encoding="utf-8"))


def test_live_0549_marks_only_the_albums_whose_stored_item_lacks_the_counts_of_an_edition_that_may_be_shown(
        labelled_library):
    fixture = labelled_library
    quiet, plain = _album(fixture, "Quiet Album"), _album(fixture, "Plain Album")
    old = {**EDITION, "closest": {key: value for key, value in EDITION["closest"].items() if key != "songs"}}
    for album in (quiet, plain):
        _lacks(fixture, album, "edition", searched=Jsonb(old), reasons=HOLDS_MOST)

    def closest(name="Quiet Album"):
        return _by_name(_page(fixture))[name]["discogs_lacks"]["closest"]

    assert closest() and closest("Plain Album")
    _clear_marks(fixture)
    _run_0549(fixture)
    assert not _marked(fixture, quiet) and not _marked(fixture, plain), "their items have the counts"
    # As an item was stored before the counts were.
    _sql(fixture, "update library.problematic_index_items set item = item #- '{discogs_lacks,closest,songs}'"
                  " where library_id = %(library_id)s and album_id = %(id)s", dict(quiet))
    assert closest() is None, "nothing says that its songs support it"
    _run_0549(fixture)
    assert _marked(fixture, quiet) and not _marked(fixture, plain)
    assert closest()["id"] == RELEASE, "the normal refresh shows it again"
    # One whose songs do not support it stays as it is.
    _lacks(fixture, quiet, "edition", searched=Jsonb({**old, "compared": 15}), reasons=HOLDS_FEW)
    assert closest() is None
    _sql(fixture, "update library.problematic_index_items set item = jsonb_set(item, '{discogs_lacks,closest}', %(closest)s)"
                  " where library_id = %(library_id)s and album_id = %(id)s", {**quiet, "closest": Jsonb({"id": RELEASE})})
    _clear_marks(fixture)
    _run_0549(fixture)
    assert not _marked(fixture, quiet)


@pytest.mark.parametrize("values", [{"lacks": None}, {"outdated": True}],
                         ids=["not every release compared", "edited since"])
@pytest.mark.parametrize("missing", LABELS)
def test_live_an_answer_that_is_not_complete_and_current_gives_no_label(labelled_library, missing, values):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _lacks(fixture, quiet, missing)
    assert _labels(fixture) == [LABELS[missing]]
    _clear_marks(fixture)
    _lacks(fixture, quiet, missing, **values)
    assert _marked(fixture, quiet) and _labels(fixture) == []


def _shown(fixture):
    item = _by_name(_page(fixture))["Quiet Album"]
    labels = [reason for reason in item["problem_reasons"] if reason in LABELS.values()]
    assert bool(labels) == ("discogs_lacks" in item), "never a label without its detail, nor a detail without its label"
    return labels, item.get("discogs_lacks")


@pytest.mark.parametrize("missing", LABELS)
def test_live_a_newer_scorer_keeps_the_label_and_its_detail_until_the_album_is_compared_again(labelled_library, missing):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    assert _shown(fixture) == ([], None)
    # An older scorer's answer, as stored before the scorer changed.
    _lacks(fixture, quiet, missing, version=SCORER_VERSION - 1)
    labels, detail = _shown(fixture)
    assert labels == [LABELS[missing]] and detail["missing"] == missing
    assert (detail["closest"] or detail["seen"][0])["id"] in (RELEASE, 700)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": fixture.database_url}
    assert [row["name"] for row in _page(fixture, reasons=(LABELS[missing],), query="quiet")["items"]] == ["Quiet Album"]
    # Each state the album's own recompare can store replaces both together.
    _lacks(fixture, quiet, missing, outdated=True)
    assert _shown(fixture) == ([], None), "an edit takes both back"
    _lacks(fixture, quiet, missing)
    assert _shown(fixture)[0] == [LABELS[missing]]
    _lacks(fixture, quiet, missing, version=SCORER_VERSION - 1)
    assert keep_off_discogs(config, quiet["album_key"], missing=missing, actor_account_id=None) is True, \
        "the label shown can be answered, whichever scorer stored it"
    assert _shown(fixture) == ([], None)
    _release(fixture)
    _answer(fixture, quiet, "matched", release=RELEASE, score=50, fit="exact")
    assert _shown(fixture) == ([], None), "the recompare found an edition"


@pytest.mark.parametrize("match", ["edition", "lookup", "fallback"])
@pytest.mark.parametrize("missing", LABELS)
def test_live_a_discogs_release_takes_the_label_away_in_the_same_transaction(labelled_library, missing, match):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _lacks(fixture, quiet, missing)
    assert _labels(fixture) == [LABELS[missing]]
    _release(fixture)
    _clear_marks(fixture)
    if match == "edition":
        _answer(fixture, quiet, "matched", release=RELEASE, score=50, fit="exact")
    elif match == "lookup":
        _sql(fixture, "insert into library.local_album_discogs_lookups (library_id, album_key, state,"
                      " discogs_release_id, searched_signature, observed_at) values (%(library_id)s, %(album_key)s,"
                      " 'found', %(release)s, 'sig', now())", {**quiet, "release": RELEASE})
    else:
        _sql(fixture, "insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id,"
                      " observed_at) values (%(library_id)s, %(album_key)s, %(release)s, now())",
             {**quiet, "release": RELEASE})
    assert _marked(fixture, quiet) and _labels(fixture) == []


@pytest.mark.parametrize("missing", LABELS)
def test_live_a_connected_discogs_page_ends_the_label_and_a_refused_or_unproven_one_does_not(labelled_library, missing):
    fixture, label = labelled_library, LABELS[missing]
    quiet = _album(fixture, "Quiet Album")
    _lacks(fixture, quiet, missing)
    [account] = _sql(fixture, """insert into app.accounts (display_name, account_kind, username_display,
        username_normalized, contact_email, contact_email_normalized) values ('Pages Test', 'member', 'pages-test',
        'pages-test', 'pages-test@example.test', 'pages-test@example.test') returning id""")
    pages = AlbumWebPageRepository({"ALBUM_HAVEN_APP_DATABASE_URL": fixture.database_url})

    def connect(url, site, **values):
        # A page that fits only in part, connected all the same: it has no kind of match.
        page = {"url": url, "site": site, "title": None, "artist": None, "tracks": [], "proves_album": False,
                "names_tracks": False, "match_kind": None, "difference": 0, "match_note": None, "cuts": [], "file_count": 1}
        pages.choose(library_id=quiet["library_id"], album_key=quiet["album_key"], page=page, account_id=account["id"],
                     now=datetime.now(timezone.utc), request_ref="r", **values)

    _sql(fixture, "insert into library.web_release_pages (library_id, album_key, url, site, observed_at)"
                  " values (%(library_id)s, %(album_key)s, 'https://www.discogs.com/release/77', 'discogs.com', now())", quiet)
    connect("https://shop.example/quiet-album", "shop.example")
    assert _labels(fixture) == [label], "a page only seen, and one of another site, say nothing of Discogs"
    _clear_marks(fixture)
    connect("https://www.discogs.com/release/78", "discogs.com")
    assert _sql(fixture, "select url from library.web_release_pages where library_id = %(library_id)s"
                         " and album_key = %(album_key)s and chosen_at is not null", quiet) == [
        {"url": "https://shop.example/quiet-album"}], "the page connected first still speaks first"
    assert _marked(fixture, quiet) and _labels(fixture) == []
    _clear_marks(fixture)
    connect("https://www.discogs.com/release/78", "discogs.com", refused=True)
    assert _marked(fixture, quiet) and _labels(fixture) == [label]


def test_live_what_the_owner_says_is_not_on_discogs_stays_unlabelled(labelled_library):
    fixture = labelled_library
    quiet, plain = _album(fixture, "Quiet Album"), _album(fixture, "Plain Album")
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": fixture.database_url}
    account = _sql(fixture, "select id from app.accounts order by id limit 1")

    def keep_off(missing):
        return keep_off_discogs(config, quiet["album_key"], missing=missing,
                                actor_account_id=account[0]["id"] if account else None)

    assert keep_off("album") is False, "nothing to dismiss yet"
    _lacks(fixture, quiet, "album")
    _lacks(fixture, plain, "album")
    assert _labels(fixture) == _labels(fixture, "Plain Album") == [LABELS["album"]]
    _clear_marks(fixture)
    assert keep_off("edition") is False, "another label than the one shown"
    _sql(fixture, "update library.local_album_discogs_editions set search_outdated = true where album_key = %s",
         (quiet["album_key"],))
    assert keep_off("album") is False, "a label an edit took back"
    _sql(fixture, "update library.local_album_discogs_editions set search_outdated = false where album_key = %s",
         (quiet["album_key"],))
    assert keep_off("album") is True
    assert _marked(fixture, quiet) and not _marked(fixture, plain)
    assert _labels(fixture) == [] and _labels(fixture, "Plain Album") == [LABELS["album"]]
    _lacks(fixture, quiet, "album", searched=Jsonb({**ALBUM, "seen": []}))
    assert _labels(fixture) == [], "a later search that finds nothing again keeps the owner's answer"
    _lacks(fixture, quiet, "edition")
    assert _labels(fixture) == [LABELS["edition"]], "Discogs has the album now: another question"
    assert keep_off("edition") is True and _labels(fixture) == []
    _lacks(fixture, quiet, "album", state="not_found", release=None, score=None, fit=None)
    assert _labels(fixture) == [], "without the album there is no edition either"


def _genres(fixture, album):
    return [(row["discogs_release_id"], row["genres"], row["styles"], row["certain"]) for row in _sql(
        fixture, "select discogs_release_id, genres, styles, certain, read_at"
                 " from library.local_album_discogs_genres where library_id = %(library_id)s and album_id = %(id)s",
        dict(album))]


def test_live_an_albums_discogs_genres_are_one_row_of_its_shown_release_and_say_when_it_is_only_the_closest(
        labelled_library):
    """0545, 0549: the view other features read; the certain release first, a closest edition marked as not certain, and
    only one that is shown."""
    fixture = labelled_library
    quiet, plain = _album(fixture, "Quiet Album"), _album(fixture, "Plain Album")
    for release, genres, styles in ((RELEASE, ["Rock"], ["Shoegaze", "Dream Pop"]), (RELEASE + 1, ["Electronic"], [])):
        _sql(fixture, "insert into integration.discogs_releases (id, title, refreshed_at, genres, styles)"
                      " values (%(id)s, 'Quiet Album', now(), %(genres)s, %(styles)s)"
                      " on conflict (id) do update set genres = excluded.genres, styles = excluded.styles",
             {"id": release, "genres": genres, "styles": styles})
    assert _genres(fixture, quiet) == [], "never compared: no row"
    _answer(fixture, quiet, searched=Jsonb(ALBUM), lacks="album")
    assert _genres(fixture, quiet) == [], "not on Discogs: no row"
    _answer(fixture, quiet, "partial", release=RELEASE, score=40, fit="partial", reasons=HOLDS_FEW)
    assert _genres(fixture, quiet) == [], "a closest edition nobody may see: no row"
    _answer(fixture, quiet, "partial", release=RELEASE, score=80, fit="strong")
    assert [row[-1] for row in _genres(fixture, quiet)] == [False], "it holds every file; others are still compared"
    _answer(fixture, quiet, "partial", release=RELEASE, score=40, fit="partial", reasons=HOLDS_MOST)
    assert _genres(fixture, quiet) == [(RELEASE, ["Rock"], ["Shoegaze", "Dream Pop"], False)], "the closest edition"
    _answer(fixture, quiet, "matched", release=RELEASE, score=90, fit="exact")
    assert _genres(fixture, quiet) == [(RELEASE, ["Rock"], ["Shoegaze", "Dream Pop"], True)]
    # The release the Edits Queue compares comes before the edition, as in Album Details.
    _sql(fixture, "insert into library.local_album_discogs_lookups (library_id, album_key, state,"
                  " discogs_release_id, searched_signature, observed_at) values (%(library_id)s, %(album_key)s,"
                  " 'found', %(release)s, 'sig', now())", {**quiet, "release": RELEASE + 1})
    assert _genres(fixture, quiet) == [(RELEASE + 1, ["Electronic"], [], True)]
    assert _genres(fixture, plain) == []
    # A page of albums reads it in one statement, a row for each album that has a release.
    page = _sql(fixture, "select albums.id, genres.genres from library.local_albums albums"
                         " left join library.local_album_discogs_genres genres"
                         "   on genres.library_id = albums.library_id and genres.album_id = albums.id"
                         " where albums.id = any(%(ids)s::bigint[]) order by albums.id",
                {"ids": [quiet["id"], plain["id"]]})
    assert {row["id"]: row["genres"] for row in page} == {quiet["id"]: ["Electronic"], plain["id"]: None}
