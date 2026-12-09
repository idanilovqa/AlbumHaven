"""Audit 2026-12-09 H14/H15 (BI-20): the MusicBrainz artist review list, the Gallery's artist status and
the Problematic Files Artist rows read one keyset page of the per-artist attention rows (migration 0369),
and an unchanged status poll is a bodiless 304 after keyed reads. Measured on real Postgres: the table
rows Postgres reads (scanned_rows) stay within an absolute budget that a whole-library read cannot meet,
and every page is the whole list's next slice, in the order the whole-list reads gave."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.asgi_testing import decode_json, run_asgi_request
from tests.py.bounded_interactions import CountingConnection, OperationCounts, measure_scale_pair
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

SMALL, PRODUCTION = 20, 14000
PAGED = 600  # the page-by-page content checks walk every page of a library this size
REVIEW_ID = "py:routes/musicbrainz_enrichment_asgi.py#list_artist_review"
STATUS_ID = "py:routes/musicbrainz_enrichment_asgi.py#list_artist_status"
DETAIL_ID = "py:routes/musicbrainz_enrichment_asgi.py#get_artist_problem"
PROBLEMATIC_ID = "py:routes/musicbrainz_enrichment_asgi.py#load_problematic_artist_items"

# The whole lists as the reads before migration 0369 gave them: present artists (an album with a
# track) in lower(name), id order; attention adds the latest active problem, else a pending job.
_WHOLE_ATTENTION_SQL = """
    with present as (
      select artists.id, artists.name,
        (select count(*) from library.local_albums albums where albums.artist_id = artists.id)::integer
          as local_album_count,
        (select problems.id from library.metadata_enrichment_problems problems
         where problems.local_artist_id = artists.id and problems.lifecycle_state = 'active'
         order by problems.last_observed_at desc, problems.id desc limit 1) as problem_occurrence_id,
        exists (select 1 from ops.metadata_enrichment_jobs jobs
                where jobs.local_artist_id = artists.id and jobs.state in ('queued', 'leased', 'retry_wait')) as job
      from library.local_artists artists
      where exists (select 1 from library.local_albums albums
                    join library.local_tracks tracks on tracks.album_id = albums.id
                    where albums.artist_id = artists.id)
    )
    select id as local_artist_id, name as local_artist_name, local_album_count, problem_occurrence_id, job
    from present
    order by lower(name), id
"""


_SEEDED_TABLES = (
    "library.local_artists", "library.local_albums", "library.local_tracks", "ops.metadata_enrichment_jobs",
    "library.metadata_enrichment_problems", "library.musicbrainz_artist_attention",
)


class _Resolver:
    def __init__(self, actor):
        self.actor = actor

    def resolve(self, _session_token):
        return self.actor


def _owner():
    from music_app.services.current_actor import ActorState, CapabilityGrant, CurrentActor, LibraryRelationship

    return CurrentActor(
        state=ActorState.ACTIVE, account_id=7, session_id=11, current_library_id=23,
        library_relationships=(LibraryRelationship(23, "owner", True),),
        capability_grants=(CapabilityGrant("library.problems.read", "library", 23),),
    )


@pytest.fixture
def library(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

    def seed(size):
        """``size`` present artists, one album and track each, plus one artist whose album has no track.
        Every fourth artist has an active problem; every other one a queued first lookup."""
        isolatedPostgres.reset_application_tables(setup_url)
        isolatedPostgres.seed_bootstrap_owner_and_library(setup_url)
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = connection.execute(
                """select libraries.id from app.bootstrap_owners
                   join library.libraries on libraries.owner_account_id = bootstrap_owners.account_id
                   where bootstrap_owners.owner_key = 'local-bootstrap-owner'"""
            ).fetchone()["id"]
            # Names interleave case so lower(name) order differs from id order.
            connection.execute(
                """insert into library.local_artists (library_id, artist_key, name)
                   select %(library)s, 'artist-' || n,
                          case when n %% 2 = 0 then 'Band ' else 'band ' end || lpad(((n * 7919) %% %(size)s)::text, 5, '0')
                   from generate_series(1, %(size)s + 1) n""",
                {"library": library_id, "size": size},
            )
            connection.execute(
                """insert into library.local_albums (library_id, artist_id, album_key, title)
                   select library_id, id, 'album-' || artist_key, 'Album ' || artist_key
                   from library.local_artists where library_id = %(library)s""",
                {"library": library_id},
            )
            connection.execute(
                """insert into library.local_tracks (library_id, album_id, artist_id, track_key, title)
                   select albums.library_id, albums.id, albums.artist_id, 'track-' || albums.album_key, 'Track'
                   from library.local_albums albums
                   where albums.library_id = %(library)s and albums.album_key <> 'album-artist-' || (%(size)s + 1)""",
                {"library": library_id, "size": size},
            )
            connection.execute(
                """insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, job_kind, reason, state)
                   select library_id, id, 'musicbrainz_artist_enrichment', 'startup_backfill', 'queued'
                   from library.local_artists where library_id = %(library)s and id %% 2 = 1""",
                {"library": library_id},
            )
            connection.execute(
                """insert into library.metadata_enrichment_problems (library_id, local_artist_id, reason_code,
                     lifecycle_state, safe_display_context, observed_at, first_observed_at, last_observed_at)
                   select library_id, id, 'musicbrainz_artist_not_found', 'active', 'Not found.', now(), now(), now()
                   from library.local_artists where library_id = %(library)s and id %% 4 = 0""",
                {"library": library_id},
            )
            whole = [dict(row) for row in connection.execute(_WHOLE_ATTENTION_SQL).fetchall()]
        with isolatedPostgres._connect(setup_url) as connection:
            # Fresh planner statistics, as a running library has: a fixture's empty-table stats seq-scan.
            connection.autocommit = True
            for table in _SEEDED_TABLES:
                if connection.execute("select to_regclass(%s) is not null as present", (table,)).fetchone()["present"]:
                    connection.execute(f"analyze {table}")
        return library_id, whole

    yield SimpleNamespace(setup_url=setup_url, runtime_url=runtime_url, seed=seed)
    isolatedPostgres.reset_application_tables(setup_url)


def _counted_app(runtime_url, counts):
    from music_app import create_asgi_app
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.musicbrainz_enrichment_api import MusicBrainzEnrichmentApiService
    from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}

    def connect(_url=None, **_options):
        return CountingConnection(isolatedPostgres._connect(runtime_url), counts, scan_rows=True)

    repository = MusicBrainzEnrichmentPostgresRepository(config, connect=connect)
    app = create_asgi_app()
    app.state.current_actor_resolver = _Resolver(_owner())
    app.state.musicbrainz_enrichment_api_service = MusicBrainzEnrichmentApiService(
        repository, None,
        gallery_artist_names=PostgresLibraryBrowseRepository(config, connect=connect).canonical_gallery_artist_names,
    )
    return app, repository


def _get(app, path, *, query=None, headers=None):
    status, response_headers, body = run_asgi_request(app, "GET", path, query=query, headers=headers)
    return status, response_headers, (decode_json(body) if body else None)


def _review_pages(app, limit):
    artists, cursor = [], ""
    while True:
        status, _headers, payload = _get(app, "/api/musicbrainz/artists/review",
                                         query={"limit": limit, **({"cursor": cursor} if cursor else {})})
        assert status == 200, payload
        assert len(payload["artists"]) <= limit
        artists += payload["artists"]
        cursor = payload.get("next_cursor", "")
        if not cursor:
            return artists


def _status_pages(app, *, headers=None):
    artists, cursor, first = [], "", None
    while True:
        status, response_headers, payload = _get(app, "/api/musicbrainz/artists/status",
                                                 query={"cursor": cursor} if cursor else None, headers=headers)
        first = first or (status, response_headers)
        if status == 304:
            return status, response_headers, []
        assert status in {200, 226}, payload
        artists += payload["artists"]
        cursor = payload.get("next_cursor", "")
        if not cursor:
            return first[0], first[1], artists


def test_live_review_and_status_pages_are_the_whole_lists_in_order(library):
    library_id, whole = library.seed(PAGED)
    counts = OperationCounts()
    app, _repository = _counted_app(library.runtime_url, counts)

    review = _review_pages(app, 70)
    assert [(row["local_artist_id"], row["local_artist_name"], row["local_album_count"]) for row in review] == [
        (row["local_artist_id"], row["local_artist_name"], row["local_album_count"]) for row in whole
    ]
    assert [row["problem_occurrence_id"] for row in review] == [row["problem_occurrence_id"] for row in whole]

    attention = [row for row in whole if row["problem_occurrence_id"] is not None or row["job"]]
    status, headers, rows = _status_pages(app)
    assert status == 200
    assert [(row["local_artist_id"], row["match_state"], row["problem_occurrence_id"]) for row in rows] == [
        (row["local_artist_id"], None if row["problem_occurrence_id"] is not None else "pending",
         row["problem_occurrence_id"]) for row in attention
    ]
    assert all(row["gallery_artist"] == row["local_artist_name"] for row in rows)
    revision = headers["etag"]

    # Unchanged: a bodiless 304, with or without the delta instance manipulation.
    for extra in ({}, {"A-IM": "artist-status-delta"}):
        assert _get(app, "/api/musicbrainz/artists/status", headers={"If-None-Match": revision, **extra})[0] == 304

    # One artist resolved, one renamed: the delta names exactly those two.
    resolved = next(row for row in attention if row["problem_occurrence_id"] is not None)
    renamed = next(row for row in attention if row["problem_occurrence_id"] is None)
    with isolatedPostgres._connect(library.setup_url) as connection:
        connection.execute(
            """update library.metadata_enrichment_problems set lifecycle_state = 'resolved', resolved_at = now(),
                 resolution_source = 'test' where id = %s""", (resolved["problem_occurrence_id"],))
        connection.execute("update library.local_artists set name = 'aaa first' where id = %s",
                           (renamed["local_artist_id"],))
    status, headers, payload = _get(app, "/api/musicbrainz/artists/status",
                                    headers={"If-None-Match": revision, "A-IM": "artist-status-delta"})
    assert (status, headers.get("im")) == (226, "artist-status-delta")
    assert sorted((row["local_artist_id"], row["local_artist_name"], row["match_state"], row["problem_occurrence_id"])
                  for row in payload["artists"]) == sorted([
        (resolved["local_artist_id"], resolved["local_artist_name"], None, None),
        (renamed["local_artist_id"], "aaa first", "pending", None),
    ])
    assert _get(app, "/api/musicbrainz/artists/status", headers={"If-None-Match": headers["etag"]})[0] == 304
    # A poller that cannot apply changes gets the whole list again, renamed artist first.
    status, _headers, rows = _status_pages(app, headers={"If-None-Match": revision})
    assert status == 200 and rows[0]["local_artist_id"] == renamed["local_artist_id"]
    assert resolved["local_artist_id"] not in {row["local_artist_id"] for row in rows}
    assert library_id


def test_live_problematic_artist_pages_are_the_whole_problem_list_in_order(library):
    from music_app.routes.api_read_asgi_routes import _problematic_artist_page

    _library_id, whole = library.seed(PAGED)
    counts = OperationCounts()
    app, _repository = _counted_app(library.runtime_url, counts)
    request = SimpleNamespace(state=SimpleNamespace(current_actor=_owner()), app=app)
    keys, cursor = [], ""
    while True:
        page = _problematic_artist_page(request, limit=50, cursor=cursor)
        keys += [item["key"] for item in page["items"]]
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break
    assert keys == [f"musicbrainz-artist:{row['local_artist_id']}" for row in whole
                    if row["problem_occurrence_id"] is not None]
    restarted = _problematic_artist_page(request, limit=50, cursor=json.dumps({"fingerprint": "old", "after": []}))
    assert restarted["cursor_restarted"] and restarted["items"][0]["key"] == keys[0]


def _measured(library, size, interaction):
    _library_id, whole = library.seed(size)
    counts = OperationCounts()
    app, repository = _counted_app(library.runtime_url, counts)
    interaction(app, repository, whole)
    measured = OperationCounts()
    app, repository = _counted_app(library.runtime_url, measured)
    interaction(app, repository, whole)
    return measured


def _review_first_page(app, _repository, _whole):
    status, _headers, payload = _get(app, "/api/musicbrainz/artists/review", query={"limit": 50})
    assert status == 200 and payload["artists"]


def _status_first_page_and_unchanged_poll(app, _repository, _whole):
    status, headers, payload = _get(app, "/api/musicbrainz/artists/status")
    assert status == 200 and payload["artists"]
    status, _headers, _payload = _get(app, "/api/musicbrainz/artists/status",
                                      headers={"If-None-Match": headers["etag"], "A-IM": "artist-status-delta"})
    assert status == 304


def _problem_detail(app, _repository, whole):
    artist = next(row for row in whole if row["problem_occurrence_id"] is not None)
    status, _headers, payload = _get(app, f"/api/musicbrainz/artists/{artist['local_artist_id']}")
    assert status == 200 and payload["artist"]["problem_occurrence_id"] == artist["problem_occurrence_id"]


def _problematic_first_page(app, _repository, _whole):
    from music_app.routes.musicbrainz_enrichment_asgi import load_problematic_artist_items

    request = SimpleNamespace(state=SimpleNamespace(current_actor=_owner()), app=app)
    assert load_problematic_artist_items(request, limit=51, after_id=0)


def _budgets(interaction_id):
    from tests.py.bounded_interactions import _checked_in_entries

    entry = _checked_in_entries()[interaction_id]
    growth = entry["growth"]
    return entry["budgets"], (growth["metric"], growth["largeMinusSmallMax"])


@pytest.mark.parametrize("interaction_id, interaction", [
    (REVIEW_ID, _review_first_page),
    (STATUS_ID, _status_first_page_and_unchanged_poll),
    (DETAIL_ID, _problem_detail),
    (PROBLEMATIC_ID, _problematic_first_page),
])
def test_live_musicbrainz_artist_lists_read_one_page_of_rows(library, interaction_id, interaction):
    budgets, growth = _budgets(interaction_id)
    small, large = measure_scale_pair(
        interaction_id=interaction_id, small=SMALL, large=PRODUCTION,
        run=lambda size: _measured(library, size, interaction),
        budgets=budgets, growth=growth,
    )
    print(interaction_id, "small", small.sql_statements, small.scanned_rows, "large", large.sql_statements,
          large.scanned_rows)