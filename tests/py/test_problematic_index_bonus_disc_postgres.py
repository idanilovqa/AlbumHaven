"""A local album that is the bonus disc of another local album's edition is listed in the persisted Problematic
Files index as "MBID: Bonus disc of another album", naming that album and the disc (real Postgres).

The matcher decides it on the edition with the disc's position and the diagnostic bonus_disc_of_local_album
(0439). The label goes when the decision changes; the edition's first disc, which the main album holds under its
own release, is never a missing CD of the bonus album, and the main album gets no label. Dismissing the Edits
Queue item stores a 'bonus_disc' exception on the bonus album, which ends the label; other exceptions say nothing.
"""
from __future__ import annotations

from pathlib import Path

from psycopg.types.json import Jsonb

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

BONUS_DISC = "MBID: Bonus disc of another album"
MISSING_CD = "MBID: Missing CD"
GROUP = "00000000-0000-4000-8000-000000000451"
SINGLE = "00000000-0000-4000-8000-000000000452"
DELUXE = "00000000-0000-4000-8000-000000000453"


def _medium(position, titles, title=None):
    return {"position": position, "title": title, "format": "CD", "track_count": len(titles),
            "tracks": [{"position": index, "title": name, "length": 200000} for index, name in enumerate(titles, 1)]}


def _releases(fixture):
    _sql(fixture, "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                  " values (%(group)s, 'Plain Album', now())", {"group": GROUP})
    for release, media in ((SINGLE, [_medium(1, ["Plain Album"])]),
                           (DELUXE, [_medium(1, ["Plain Album"]), _medium(2, ["Quiet Album"], title="Quiet Nights")])):
        _sql(fixture, "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media, refreshed_at)"
                      " values (%(release)s, %(group)s, 'Plain Album', %(media)s, now())",
             {"release": release, "group": GROUP, "media": Jsonb(media)})


def _decide(fixture, album, *, release, disc_position=None, diagnostic=None):
    _sql(fixture, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                  " release_group_mbid, release_mbid, disc_position, diagnostic, track_pairing,"
                  " unpaired_release_positions, decision_source, matcher_version, observed_at)"
                  " values (%(library_id)s, %(album_key)s, 'release', %(group)s, %(release)s, %(disc)s, %(diagnostic)s,"
                  " %(pairing)s, '[]'::jsonb, 'automatic', 1, now())",
         {**album, "group": GROUP, "release": release, "disc": disc_position, "diagnostic": diagnostic,
          "pairing": Jsonb([{"disc_number": 1, "track_number": 1, "release_disc": disc_position or 1,
                             "release_position": 1, "length_delta_s": 0, "joined": None}])})


def _allow_bonus_disc_exceptions(fixture):
    """The Edits Queue's 0440 adds the 'bonus_disc' exception field; until it is in this tree, its check stands in."""
    if any((Path(__file__).resolve().parents[2] / "migrations" / "postgres").glob("0440_*.sql")):
        return
    _sql(fixture, "alter table library.local_album_tag_exceptions"
                  " drop constraint local_album_tag_exceptions_field_check,"
                  " add constraint local_album_tag_exceptions_field_check check (field in ('album', 'album_artist',"
                  " 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'file', 'bonus_disc'))")


def _except(fixture, album, *, field, user_value, musicbrainz_value, origin):
    _sql(fixture, "insert into library.local_album_tag_exceptions (library_id, album_key, field, user_value,"
                  " musicbrainz_value, release_mbid, origin, created_at)"
                  " values (%(library_id)s, %(album_key)s, %(field)s, %(user_value)s, %(musicbrainz_value)s,"
                  " %(release)s, %(origin)s, now())",
         {**album, "field": field, "user_value": user_value, "musicbrainz_value": musicbrainz_value,
          "release": DELUXE, "origin": origin})


def _bonus_pair(fixture):
    plain, quiet = _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")
    _releases(fixture)
    _decide(fixture, plain, release=SINGLE)
    _decide(fixture, quiet, release=DELUXE, disc_position=2, diagnostic="bonus_disc_of_local_album")
    return plain, quiet


def _reasons(fixture, title):
    return (_by_name(_page(fixture)).get(title) or {}).get("problem_reasons", [])


def test_live_a_bonus_disc_of_another_album_is_listed_naming_it_and_goes_when_its_decision_changes(labelled_library):
    fixture = labelled_library
    plain, quiet = _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")
    _releases(fixture)
    _decide(fixture, plain, release=SINGLE)
    _clear_marks(fixture)
    _decide(fixture, quiet, release=DELUXE, disc_position=2, diagnostic="bonus_disc_of_local_album")
    assert _marked(fixture, quiet), "the decision marks the album in the writer's own transaction"

    page = _by_name(_page(fixture))
    bonus = page["Quiet Album"]
    assert BONUS_DISC in bonus["problem_reasons"]
    assert MISSING_CD not in bonus["problem_reasons"], "the main album holds the edition's first disc"
    assert bonus["musicbrainz_bonus_disc_of"] == {
        "album_key": plain["album_key"], "title": "Plain Album", "disc_position": 2, "disc_title": "Quiet Nights"}
    assert BONUS_DISC not in (page.get("Plain Album") or {}).get("problem_reasons", []), "the main album has no label"
    from music_app.services.musicbrainz_problem_labels import LABELS
    assert BONUS_DISC in LABELS, "the label is one the filter offers"

    # Another reading of the album (the matcher decided it otherwise): the label goes.
    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_musicbrainz_releases set diagnostic = null"
                  " where album_key = %(album_key)s", dict(quiet))
    assert _marked(fixture, quiet), "a changed diagnostic marks the album"
    assert BONUS_DISC not in (_by_name(_page(fixture)).get("Quiet Album") or {}).get("problem_reasons", [])


def test_live_no_bonus_disc_label_without_a_main_album_of_the_same_group(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _releases(fixture)
    _decide(fixture, quiet, release=DELUXE, disc_position=2, diagnostic="bonus_disc_of_local_album")
    assert BONUS_DISC not in (_by_name(_page(fixture)).get("Quiet Album") or {}).get("problem_reasons", [])


def test_live_dismissing_the_bonus_disc_item_ends_the_label_and_removing_the_dismissal_restores_it(labelled_library):
    fixture = labelled_library
    _allow_bonus_disc_exceptions(fixture)
    plain, quiet = _bonus_pair(fixture)
    assert BONUS_DISC in _reasons(fixture, "Quiet Album")

    _clear_marks(fixture)
    _except(fixture, quiet, field="bonus_disc", user_value=plain["album_key"], musicbrainz_value=f"{DELUXE}:2",
            origin="removed_correction")
    assert _marked(fixture, quiet), "the dismissal marks the bonus album in the writer's own transaction"
    assert not _marked(fixture, plain), "the main album's labels do not read the dismissal"
    reasons = _reasons(fixture, "Quiet Album")
    assert BONUS_DISC not in reasons, "a dismissed bonus disc is not listed"
    assert MISSING_CD not in reasons, "nor does it become a missing CD of the main album's edition"

    _clear_marks(fixture)
    _sql(fixture, "delete from library.local_album_tag_exceptions where album_key = %(album_key)s", dict(quiet))
    assert _marked(fixture, quiet), "removing the dismissal marks the album"
    assert BONUS_DISC in _reasons(fixture, "Quiet Album")


def test_live_an_exception_on_another_field_marks_nothing_and_keeps_the_label(labelled_library):
    fixture = labelled_library
    _plain, quiet = _bonus_pair(fixture)
    assert BONUS_DISC in _reasons(fixture, "Quiet Album")

    _clear_marks(fixture)
    _except(fixture, quiet, field="album", user_value="Quiet Album", musicbrainz_value="Plain Album",
            origin="confirmed_edit")
    assert not _marked(fixture, quiet), "only a 'bonus_disc' exception is a label input"
    _sql(fixture, "update library.local_album_tag_exceptions set user_value = 'Quieter Album'"
                  " where album_key = %(album_key)s", dict(quiet))
    assert not _marked(fixture, quiet), "nor does changing one"
    assert BONUS_DISC in _reasons(fixture, "Quiet Album")


MIGRATION_0463 = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                  / "0463_restore_musicbrainz_label_inputs.sql")


def test_live_0463_marks_once_an_album_whose_stored_item_kept_the_label_after_its_diagnostic_went(labelled_library):
    """Since 0450 a diagnostic that went away marked nothing, so the album's stored item kept the label. 0463's
    one-time pass marks it by key (its stored item still lists the label); the next index read drops the label.
    An album whose item lists no such label is not marked."""
    fixture = labelled_library
    plain, quiet = _bonus_pair(fixture)
    assert BONUS_DISC in _reasons(fixture, "Quiet Album")
    # The state 0450 left: the diagnostic went, and nothing marked the album (no read drained a mark since).
    _sql(fixture, "update library.local_album_musicbrainz_releases set diagnostic = null"
                  " where album_key = %(album_key)s", dict(quiet))
    _clear_marks(fixture)
    assert _sql(fixture, "select 1 from library.problematic_index_items where album_id = %(id)s"
                         " and item -> 'problem_reasons' ? 'MBID: Bonus disc of another album'", dict(quiet)), (
        "the stored item no longer holds the stale label")

    from tests.e2e.support import isolatedPostgres

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(MIGRATION_0463.read_text(encoding="utf-8"))  # several statements: no parameters

    assert _marked(fixture, quiet), "the album whose stored item kept the label is marked"
    assert not _marked(fixture, plain), "an album with no such item, decision diagnostic or exception is not"
    assert BONUS_DISC not in _reasons(fixture, "Quiet Album")
