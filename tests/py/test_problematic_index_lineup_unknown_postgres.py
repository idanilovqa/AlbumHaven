"""An album is labelled "MBID: Lineup unknown" in the persisted Problematic Files index only once MusicBrainz, Discogs
and the web were each asked and none names a performer on it (real Postgres). A source not asked yet says nothing, a
lineup from any of them takes the label away, and only an album that gains or loses it is marked (0626)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from music_app.services import musicbrainz_problem_labels as labels
from music_app.services.album_lineup_postgres import AlbumMemberPresence, store_release_performers
from tests.e2e.support import isolatedPostgres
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

GROUP, RELEASE, PLAYER = (f"00000000-0000-4000-8000-0000000626{number:02d}" for number in range(1, 4))
ROW = " where library_id = %(library_id)s and album_key = %(album_key)s"


class Asked:
    """One album, what its sources answer, and what the lineup worker then keeps."""

    def __init__(self, fixture):
        self.fixture, self.album = fixture, dict(_album(fixture, "Plain Album"))
        self.keep()
        _clear_marks(fixture)

    def sql(self, statement, **params):
        return _sql(self.fixture, statement, {**self.album, **params})

    def keep(self):
        step = AlbumMemberPresence(self.fixture.config, connect=isolatedPostgres._connect)
        for _step in range(20):
            if not step.process_next(worker_id="lane")["processed"]:
                break
        assert _sql(self.fixture, "select 1 from library.album_member_presence_queue") == []

    def says(self):
        self.keep()
        [row] = self.sql("select musicbrainz, discogs, web from library.album_lineup_sources" + ROW)
        return row["musicbrainz"], row["discogs"], row["web"]

    def labelled(self, **page):
        self.keep()
        return labels.LINEUP_UNKNOWN_LABEL in _by_name(_page(self.fixture, **page)).get(
            "Plain Album", {}).get("problem_reasons", [])

    def marked(self):
        self.keep()
        return _marked(self.fixture, self.album)

    def match(self):
        self.sql("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                 " values (%(group)s, 'Plain Album', now())", group=GROUP)
        self.sql("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                 " values (%(release)s, %(group)s, 'Plain Album', now())", release=RELEASE, group=GROUP)
        self.sql("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                 " release_group_mbid, release_mbid, matcher_version, observed_at)"
                 " values (%(library_id)s, %(album_key)s, 'release', %(group)s, %(release)s, 1, now())"
                 " on conflict (library_id, album_key) do update set state = 'release', diagnostic = null,"
                 " release_group_mbid = excluded.release_group_mbid, release_mbid = excluded.release_mbid",
                 group=GROUP, release=RELEASE)

    def read_release(self, *, lineup_credits):
        with isolatedPostgres._connect(self.fixture.setup_url) as connection:
            store_release_performers(connection, release=RELEASE, taken_roles=[], lineup_credits=lineup_credits,
                                     now=datetime.now(timezone.utc), performers=[
                                         {"mbid": PLAYER, "name": "Pat Desk", "roles": ["cello"],
                                          "guest": not lineup_credits, "tracks": 1}])

    def unmatched(self, diagnostic):
        self.sql("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
                 " matcher_version, observed_at)"
                 " values (%(library_id)s, %(album_key)s, 'unresolved', %(diagnostic)s, 1, now())"
                 " on conflict (library_id, album_key) do update set state = 'unresolved', diagnostic = excluded.diagnostic,"
                 " release_group_mbid = null, release_mbid = null", diagnostic=diagnostic)

    def discogs_checked(self, lacks="edition"):
        self.sql("insert into library.local_album_discogs_editions (library_id, album_key, state, searched_signature,"
                 " scorer_version, observed_at, discogs_lacks)"
                 " values (%(library_id)s, %(album_key)s, 'not_found', 'x', 1, now(), %(lacks)s)"
                 " on conflict (library_id, album_key) do update set discogs_lacks = excluded.discogs_lacks", lacks=lacks)

    def web_answered(self):
        """As the research worker leaves it: the last answer stored, and nothing waiting."""
        self.sql("delete from library.research_queue" + ROW)
        self.sql("delete from library.research_answers" + ROW)
        self.sql("insert into library.research_answers (library_id, subject_kind, album_key, evidence_signature, verdict,"
                 " reason, provider, model, answered_at, round, later_looked_at)"
                 " values (%(library_id)s, 'album', %(album_key)s, repeat('0', 32), 'not_found', 'Nowhere.', 'claude',"
                 " 'x', now(), 2, now())")

    def web_page(self, lineup):
        self.sql("insert into library.web_release_pages (library_id, album_key, url, site, lineup, proves_album, observed_at)"
                 " values (%(library_id)s, %(album_key)s, 'https://pages.invalid/a', 'pages.invalid', %(lineup)s::jsonb,"
                 " true, now())", lineup=json.dumps(lineup))


@pytest.fixture
def asked(labelled_library):
    return Asked(labelled_library)


def test_live_an_album_is_labelled_only_once_every_source_was_asked_and_none_has_a_lineup(asked):
    assert asked.says() == ("not_asked", "not_asked", "not_asked")
    asked.discogs_checked()
    assert asked.says() == ("not_asked", "none", "not_asked") and not asked.labelled()
    asked.match()
    asked.web_answered()
    assert asked.says() == ("not_asked", "none", "none"), "its release was not read yet"
    assert not asked.labelled()
    # Only the lineup row marks from here on: a release's performers have no other label.
    _clear_marks(asked.fixture)
    asked.read_release(lineup_credits=0)
    assert asked.says() == ("none", "none", "none") and asked.marked()
    assert asked.labelled() and not asked.labelled(owner=False)

    # Asked again: the sources were read and say the same, or one of them waits.
    _clear_marks(asked.fixture)
    asked.read_release(lineup_credits=0)
    assert not asked.marked(), "still none: nothing to index"
    asked.sql("insert into library.research_queue (library_id, subject_kind, album_key)"
              " values (%(library_id)s, 'album', %(album_key)s)")
    assert asked.says()[2] == "not_asked" and asked.marked() and not asked.labelled()


def _filters(asked, **page):
    asked.keep()
    return _page(asked.fixture, **page)["problem_reason_types"]


def test_live_the_label_is_a_filter_of_the_list_while_an_album_has_it(asked):
    """The filter list names the reasons the listed albums have: the label is there with its first album, for the
    library owner alone, picks that album, and goes with its last."""
    assert labels.LINEUP_UNKNOWN_LABEL not in _filters(asked), "no album has it yet"
    asked.match()
    asked.read_release(lineup_credits=0)
    asked.discogs_checked()
    asked.web_answered()
    assert labels.LINEUP_UNKNOWN_LABEL in _filters(asked)
    assert labels.LINEUP_UNKNOWN_LABEL not in _filters(asked, owner=False)
    picked = _page(asked.fixture, query="plain", reasons=(labels.LINEUP_UNKNOWN_LABEL,))
    assert [item["name"] for item in picked["items"]] == ["Plain Album"]

    asked.read_release(lineup_credits=2)
    assert labels.LINEUP_UNKNOWN_LABEL not in _filters(asked)


def test_live_a_lineup_from_any_source_takes_the_label_away(asked):
    asked.match()
    asked.read_release(lineup_credits=0)
    asked.discogs_checked()
    asked.web_answered()
    assert asked.labelled()

    asked.read_release(lineup_credits=2)
    assert asked.marked() and not asked.labelled()
    asked.read_release(lineup_credits=0)
    assert asked.labelled()

    # The page that proves the album names its players; refused, it no longer speaks.
    asked.web_page([{"name": "Pat Desk", "role": "cello"}])
    assert asked.says()[2] == "given" and not asked.labelled()
    asked.sql("update library.web_release_pages set rejected_at = now()" + ROW)
    assert asked.labelled()

    # A credit a page writes of the album; its producer is no player.
    credit = """insert into library.web_facts (library_id, subject_kind, album_key, field, value, role, url, site, read_at,
                  confidence, provider, model) values (%(library_id)s, 'release', %(album_key)s, 'person', %(name)s,
                  %(role)s, 'https://facts.invalid/a', 'facts.invalid', now(), 'high', 'claude', 'x')"""
    asked.sql(credit, name="Ivo Lunt", role="producer")
    assert asked.labelled()
    asked.sql(credit, name="Nell Orr", role="vocals")
    assert asked.says()[2] == "given" and not asked.labelled()
    asked.sql("delete from library.web_facts" + ROW)
    assert asked.labelled()

    # Its own Discogs release, once found, answers for Discogs: first unread, then with a drummer.
    asked.sql("insert into integration.discogs_releases (id, title, refreshed_at) values (626, 'Plain Album', now())")
    asked.sql("insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
              " searched_signature, observed_at) values (%(library_id)s, %(album_key)s, 'found', 626, 'x', now())")
    assert asked.says()[1] == "not_asked" and not asked.labelled()
    asked.sql("update integration.discogs_releases set details_version = 1, extraartists = %(credits)s::jsonb where id = 626",
              credits=json.dumps([{"id": 7, "name": "Pat Desk", "role": "Drums"}]))
    assert asked.says()[1] == "given" and not asked.labelled()


def test_live_an_album_nowhere_found_is_labelled_but_never_one_whose_search_was_cut_short(asked):
    asked.discogs_checked("album")
    asked.unmatched("budget_exhausted")
    asked.web_answered()
    assert asked.says() == ("not_asked", "none", "none") and not asked.labelled()
    asked.unmatched("no_title_match")
    asked.web_answered()
    assert asked.says() == ("none", "none", "none") and asked.labelled()
