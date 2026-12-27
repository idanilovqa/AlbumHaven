from __future__ import annotations

import re

import pytest


ARTIST_MBID = "00000000-0000-4000-8000-000000000041"
SAFE_ARTIST_MUSICBRAINZ = {
    "artist_mbid": ARTIST_MBID,
    "musicbrainz_url": f"https://musicbrainz.org/artist/{ARTIST_MBID}",
    "canonical_name": "Kipelov",
    "native_name": "Кипелов",
    "country": "Russia",
    "genres": ["Heavy Metal", "Power Metal", "Hard Rock"],
}


def _stored_artist_row(*, root_id: int = 1, genres=None):
    return {
        "artist_id": 41,
        "artist_name": "Кипелов",
        "artist_sort_name": "Kipelov",
        "album_id": 101,
        "album_key": "kipelov-reki-vremen",
        "album_title": "Реки времён",
        "album_release_year": 2005,
        "album_cover_path": None,
        "album_metadata": {
            "album_artist": "Кипелов",
            "artists": ["Кипелов"],
        },
        "track_count": 10,
        "total_duration_seconds": 2940,
        "file_library_root_id": root_id,
        "artist_mbid": ARTIST_MBID,
        "artist_canonical_name": "Kipelov",
        "artist_native_name": "Кипелов",
        "artist_country": "Russia",
        "artist_genres": list(
            genres
            if genres is not None
            else ["Heavy Metal", "Power Metal", "Hard Rock", "Fourth Genre"]
        ),
        # Stored accepted display facts survive a provider retry/outage. These
        # operational fields must neither suppress nor leak into browse payloads.
        "musicbrainz_job_state": "retry_wait",
        "musicbrainz_last_error": "provider token=secret at C:\\private\\mirror",
        "provider_payload": {"token": "secret"},
        "raw_tags": [{"name": "epic", "vote_count": 0}],
        "candidate_score": 0.99,
        "evidence_summary": "private matching evidence",
        "library_id": 7,
    }


# The first name of the view musicbrainz_artist_display_genres, read for one artist.
_ARTISTS_FIRST_GENRE = (
    "select tags.tag_name from integration.musicbrainz_artist_tags tags"
    " where tags.artist_mbid = genre_match.artist_mbid and tags.is_genre and tags.vote_count >= 0"
    " order by tags.vote_count desc, tags.tag_normalized limit 1")


def _normalized(sql: str) -> str:
    return " ".join(sql.lower().split())


@pytest.mark.parametrize(
    "query_factory",
    [
        pytest.param("_root_gallery_page_rows_sql", id="gallery"),
        pytest.param("_selected_artist_sql", id="selected-artist"),
        pytest.param("_album_detail_sql", id="album-detail"),
    ],
)
def test_browse_queries_project_only_current_library_accepted_stored_artist_enrichment(
    query_factory,
):
    from music_app.services import library_browse_postgres as browse

    sql = _normalized(getattr(browse, query_factory)())

    assert "bootstrap_context" in sql
    assert "library.local_artist_musicbrainz_matches" in sql
    assert "integration.musicbrainz_artists" in sql
    assert "integration.musicbrainz_artist_countries" in sql
    assert "integration.musicbrainz_artist_display_genres" in sql
    assert "state = 'matched'" in sql
    assert "artist_mbid is not null" in sql
    assert "display_rank" in sql
    match_join = re.search(
        r"join library\.local_artist_musicbrainz_matches (?P<alias>[a-z_]+)",
        sql,
    )
    assert match_join is not None
    match_alias = match_join.group("alias")
    assert f"{match_alias}.library_id =" in sql
    assert f"{match_alias}.local_artist_id =" in sql
    assert "library.local_artist_musicbrainz_candidates" not in sql
    # Raw artist tags never show: the one read of them is a card's own artist by key, its genres nobody voted down.
    assert sql.count("integration.musicbrainz_artist_tags") == sql.count(_ARTISTS_FIRST_GENRE) == 1
    assert "library.metadata_enrichment_problems" not in sql
    assert "ops.metadata_enrichment_jobs" not in sql
    assert "provider_payload" not in sql
    assert "raw_payload" not in sql


def test_gallery_and_selected_artist_projection_is_safe_bounded_and_not_duplicated_by_roots():
    from music_app.services import library_browse_postgres as browse

    rows = [_stored_artist_row(root_id=1), _stored_artist_row(root_id=2)]

    gallery_groups = browse._root_album_browse_artist_groups(rows)
    albums = browse._selected_artist_album_payloads(rows, "Кипелов")
    selected_groups = browse._selected_artist_primary_groups(
        "Кипелов",
        albums,
        use_preview_albums=False,
        alias_to_canonical={},
        canonical_to_aliases={},
    )

    assert len(gallery_groups) == 1
    assert len(gallery_groups[0]["albums"]) == 1
    assert gallery_groups[0]["artist_musicbrainz"] == SAFE_ARTIST_MUSICBRAINZ
    assert selected_groups[0]["artist_musicbrainz"] == SAFE_ARTIST_MUSICBRAINZ
    assert albums[0]["artist_musicbrainz"] == SAFE_ARTIST_MUSICBRAINZ
    assert set(gallery_groups[0]["artist_musicbrainz"]) == set(SAFE_ARTIST_MUSICBRAINZ)
    assert "secret" not in repr(gallery_groups[0]["artist_musicbrainz"])
    assert "private" not in repr(gallery_groups[0]["artist_musicbrainz"])


def test_the_first_selected_artist_payload_carries_the_header_projection():
    """The page's first payload uses the gallery_summary tier, whose album payloads
    carry no per-album projection; the header pills arrived 2 s later with the next
    payload. The primary group now takes the artist's projection from its rows."""
    import inspect

    from music_app.services import library_browse_postgres as browse

    rows = [_stored_artist_row()]
    summary_albums = browse._root_album_browse_album_payloads(
        rows, "Кипелов", include_total_duration_seconds=True, include_artist_members=True,
    )
    assert all("artist_musicbrainz" not in album for album in summary_albums)
    groups = browse._selected_artist_primary_groups(
        "Кипелов", summary_albums, use_preview_albums=False,
        artist_musicbrainz=browse._artist_musicbrainz_projection_from_rows(rows, artist="Кипелов"),
        alias_to_canonical={}, canonical_to_aliases={},
    )
    assert groups[0]["artist_musicbrainz"] == SAFE_ARTIST_MUSICBRAINZ
    source = inspect.getsource(browse.PostgresLibraryBrowseRepository.build_selected_artist_payload)
    assert "preview_artist_musicbrainz = _artist_musicbrainz_projection_from_rows(rows, artist=artist_display)" in source


def test_matched_artist_without_an_eligible_stored_genre_keeps_identity_and_explicit_fallback():
    from music_app.services import library_browse_postgres as browse

    groups = browse._root_album_browse_artist_groups(
        [_stored_artist_row(genres=[])]
    )

    assert groups[0]["artist_musicbrainz"] == {
        **SAFE_ARTIST_MUSICBRAINZ,
        "genres": ["Genre unavailable"],
    }


@pytest.mark.parametrize("role", ["viewer", "listener", "musician", "owner", "admin"])
def test_every_connected_role_keeps_ordinary_gallery_and_album_visibility(role):
    from music_app.services.capabilities import (
        capability_keys_for_roles,
        grant_keys_for_action,
    )
    from music_app.services.private_route_boundary import _PRIVATE_ROUTE_ACTIONS

    grants = set(capability_keys_for_roles([role]))
    accepted_grants = grant_keys_for_action("library.browse.read")

    assert grants & accepted_grants
    assert _PRIVATE_ROUTE_ACTIONS[("GET", "/view-data")] == "library.browse.read"
    assert _PRIVATE_ROUTE_ACTIONS[("GET", "/album-details")] == "library.browse.read"


def test_artist_projection_links_discogs_only_when_musicbrainz_lists_it():
    from music_app.services import library_browse_postgres as browse

    linked = browse._root_album_browse_artist_groups(
        [{**_stored_artist_row(), "artist_discogs_artist_id": 218108}]
    )[0]["artist_musicbrainz"]
    unlinked = browse._root_album_browse_artist_groups(
        [{**_stored_artist_row(), "artist_discogs_artist_id": None}]
    )[0]["artist_musicbrainz"]

    assert linked == {**SAFE_ARTIST_MUSICBRAINZ, "discogs_url": "https://www.discogs.com/artist/218108"}
    assert unlinked == SAFE_ARTIST_MUSICBRAINZ, "no Discogs field at all without a link"


@pytest.mark.parametrize(
    "query_factory", ["_root_gallery_page_rows_sql", "_selected_artist_sql"],
)
def test_browse_queries_carry_only_the_stored_discogs_artist_id(query_factory):
    from music_app.services import library_browse_postgres as browse

    sql = _normalized(getattr(browse, query_factory)())
    assert "musicbrainz_artist.discogs_artist_id as artist_discogs_artist_id" in sql


def test_a_split_artist_projects_the_musicbrainz_artists_its_albums_belong_to():
    """Owner decision 2026-11-08: Amarok's albums belong to two MusicBrainz artists."""
    from music_app.services import library_browse_postgres as browse

    polish, spanish = "75d43a2e-ba60-427c-b2c7-bb666053d2f1", "b42d111d-5932-4c00-8562-8bbf7203f850"
    row = {**_stored_artist_row(), "artist_name": "Amarok", "artist_mbid": None, "artist_canonical_name": None,
           "artist_identities": [
               {"artist_mbid": polish, "canonical_name": "Amarok", "disambiguation": "Polish progressive rock band",
                "album_count": 4},
               {"artist_mbid": spanish, "canonical_name": "Amarok", "disambiguation": None, "album_count": 3}]}

    group = browse._root_album_browse_artist_groups([row])[0]

    assert group["artist_musicbrainz"] == {"identities": [
        {"artist_mbid": polish, "musicbrainz_url": f"https://musicbrainz.org/artist/{polish}", "canonical_name": "Amarok",
         "disambiguation": "Polish progressive rock band", "album_count": 4},
        {"artist_mbid": spanish, "musicbrainz_url": f"https://musicbrainz.org/artist/{spanish}", "canonical_name": "Amarok",
         "disambiguation": None, "album_count": 3}]}
    # An artist with neither a match nor identities projects nothing.
    assert "artist_musicbrainz" not in browse._root_album_browse_artist_groups(
        [{**row, "artist_identities": None}])[0]


def test_a_matched_artist_projects_no_other_musicbrainz_artist():
    """Owner 2026-11-14: a person and their same-named band are separate artists; a matched
    artist's projection names only its own MBID."""
    from music_app.services import library_browse_postgres as browse

    band = "4d7928cd-7ed2-4282-8c29-c0c9f966f1bd"
    row = {**_stored_artist_row(), "artist_name": "Alice Cooper", "artist_identities": [
        {"artist_mbid": band, "canonical_name": "Alice Cooper", "disambiguation": "the band", "album_count": 7}]}

    projection = browse._root_album_browse_artist_groups([row])[0]["artist_musicbrainz"]

    assert projection["artist_mbid"] == _stored_artist_row()["artist_mbid"]
    assert "associated" not in projection and "identities" not in projection


@pytest.mark.parametrize("query_factory", [
    "_selected_artist_sql", "_root_gallery_page_rows_sql",
    "_artist_preview_rows_sql", "_search_preview_sql", "_selected_artist_preview_sql", "_album_detail_sql",
])
def test_gallery_queries_select_the_card_genres_once_per_album_row(query_factory):
    """A2: the release group's genres, then its tags a stored class calls a genre, else the album artist's top
    genre, by key lookups."""
    import inspect

    from music_app.services import library_browse_postgres as browse

    factory = getattr(browse, query_factory)
    required = [name for name, parameter in inspect.signature(factory).parameters.items()
                if parameter.default is inspect.Parameter.empty and parameter.kind is not parameter.VAR_KEYWORD]
    sql = _normalized(factory(*([10] * len(required))) if required else factory())

    assert sql.count("as album_genres") == (2 if query_factory == "_search_preview_sql" else 1)
    # The release group's stored genres (source 0), in their stored (most-voted first) order; a non-array is none.
    assert ("jsonb_array_elements(case when jsonb_typeof(release_group.genres) = 'array' "
            "then release_group.genres else '[]'::jsonb end) with ordinality as genre(value, position)") in sql
    assert "select btrim(genre.value ->> 'name') as name, 0 as source, 0 as votes, genre.position" in sql
    # Then (source 1) its tags whose stored class is 'genre', joined by the class's key, under the genre they name.
    assert ("jsonb_array_elements(case when jsonb_typeof(release_group.tags) = 'array' "
            "then release_group.tags else '[]'::jsonb end) with ordinality as tag(value, position)") in sql
    assert ("join integration.musicbrainz_tag_classes classes on classes.tag_normalized = "
            "lower(normalize(btrim(tag.value ->> 'name'), nfc)) where classes.tag_class = 'genre'") in sql
    assert "select coalesce(classes.genre_name, btrim(tag.value ->> 'name')), 1," in sql
    # Each name once (its first source wins), genres first, then tags by votes, at most 20.
    assert "select distinct on (lower(candidate.name)) candidate.*" in sql
    assert "order by lower(candidate.name), candidate.source, candidate.votes desc, candidate.position" in sql
    assert "order by shown.source, shown.votes desc, shown.position limit 20" in sql
    assert "genre_decision.album_key = genre_album.album_key" in sql
    # Else the album artist's top genre, by the artist's key.
    assert sql.count(_ARTISTS_FIRST_GENRE) == 1
    assert "genre_match.local_artist_id = genre_album.artist_id" in sql


def test_root_startup_preview_rows_carry_the_card_genre():
    from music_app.services import library_browse_postgres as browse

    assert _normalized(browse._selected_artist_preview_sql()).count("as album_genres") == 1


def test_an_album_of_loose_tracks_alone_shows_no_genres_in_album_details_and_has_no_card():
    from music_app.services import library_browse_postgres as browse

    def songs(*labels):
        return [{**_stored_artist_row(), "album_genres": ["heavy metal"], "track_id": number, "track_key": f"song-{number}",
                 "track_title": f"Song {number}", "track_number": number, "duration_seconds": 200,
                 "file_private_path": f"/music/song-{number}.flac",
                 "file_entry": {"title": f"Song {number}", "local_album_membership_problem": label}}
                for number, label in enumerate(labels, start=1)]

    def details(rows):
        [album] = browse._selected_artist_album_payloads(rows, "Кипелов", retain_rejected_if_empty=True)
        return len(album["tracks"]), album.get("musicbrainz_genres")

    loose = "Duplicate track outside album folder"
    assert details(songs(loose, loose)) == (2, None)
    assert browse._selected_artist_album_payloads(songs(loose, loose), "Кипелов") == []
    # One song that belongs to the album, and it is an album with its genres; the obsolete label sets nothing apart.
    assert details(songs(loose, None)) == (1, ["heavy metal"])
    assert details(songs("Mixed album metadata in one folder")) == (1, ["heavy metal"])


def test_album_payloads_carry_the_card_genres_only_when_there_are_some():
    from music_app.services import library_browse_postgres as browse

    genre_row = {**_stored_artist_row(), "album_genres": ["heavy metal", " power metal ", ""]}
    for build in (
        lambda rows: browse._root_album_browse_album_payloads(rows, "Кипелов"),
        lambda rows: browse._selected_artist_album_payloads(rows, "Кипелов"),
    ):
        assert build([genre_row])[0]["musicbrainz_genres"] == ["heavy metal", "power metal"]
        assert "musicbrainz_genres" not in build([_stored_artist_row()])[0]
        assert "musicbrainz_genres" not in build([{**genre_row, "album_genres": None}])[0]
        assert "musicbrainz_genres" not in build([{**genre_row, "album_genres": []}])[0]
        assert "musicbrainz_genre" not in build([genre_row])[0]


def test_the_startup_album_preview_keeps_the_card_genres():
    from music_app.services.startup_bootstrap import _build_initial_album_preview

    preview = _build_initial_album_preview({"key": "a", "musicbrainz_genres": ["power metal", "heavy metal"]})
    assert preview["musicbrainz_genres"] == ["power metal", "heavy metal"]
    assert "musicbrainz_genres" not in _build_initial_album_preview({"key": "a"})
