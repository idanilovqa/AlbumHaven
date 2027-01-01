from __future__ import annotations

from music_app.services import library_browse_postgres as browse

NEAL = "c0926f5d-098c-4f29-a463-5489b43a273a"
RESONANCE = "e4525c90-2536-46ef-9ae3-01105208bc55"


def _row(artist_name: str, mbid: str | None, canonical: str | None = None) -> dict[str, object]:
    return {
        "artist_name": artist_name, "artist_mbid": mbid, "artist_canonical_name": canonical or artist_name,
        "artist_native_name": None, "artist_country": "US", "artist_genres": ["progressive rock"],
        "artist_discogs_artist_id": None,
    }


def test_alias_combined_group_takes_the_projection_named_like_the_group():
    rows = [_row("Neal Morse", NEAL), _row("Neal Morse", NEAL), _row("Neal Morse & The Resonance", RESONANCE)]

    assert browse._artist_musicbrainz_projection_from_rows(rows) is None, "without the group artist a conflict stays unresolved"
    assert browse._artist_musicbrainz_projection_from_rows(rows, artist="Neal Morse")["artist_mbid"] == NEAL


def test_alias_combined_group_prefers_its_own_local_artist_over_a_differently_named_projection():
    """Rhapsody's albums match Rhapsody of Fire; the alias-combined group also holds
    Luca Turilli's Rhapsody albums, and neither MusicBrainz name is "Rhapsody"."""
    fire, turilli = "4e0dffde-ad2d-45b7-9c75-d57ce55de061", "87f8cdb8-bea9-4460-978f-f76e0f1b9a5b"
    rows = [*[_row("Rhapsody", fire, "Rhapsody of Fire")] * 11,
            *[_row("Luca Turilli's Rhapsody", turilli, "Luca Turilli's Rhapsody")] * 2]

    assert browse._artist_musicbrainz_projection_from_rows(rows, artist="Rhapsody")["artist_mbid"] == fire


def test_group_projection_stays_empty_when_no_candidate_is_named_like_the_group():
    rows = [_row("Anderson Bruford Wakeman Howe", "11111111-1111-1111-1111-111111111111", "Yes"),
            _row("Anderson Bruford Wakeman Howe", "22222222-2222-2222-2222-222222222222", "ABWH")]

    assert browse._artist_musicbrainz_projection_from_rows(rows, artist="Anderson Bruford Wakeman Howe") is None


def test_family_groups_receive_their_member_projection():
    groups = [{"artist": "The Neal Morse Band", "albums": []}, {"artist": "Cosmic Cathedral", "albums": []},
              {"artist": "Unmatched Friends", "albums": []}]
    rows = [_row("The Neal Morse Band", "38c69101-243a-474b-851a-b82e0a35b173"),
            _row("Cosmic Cathedral", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
            _row("Unmatched Friends", None)]

    browse._attach_family_group_musicbrainz_projections(groups, rows, {})

    assert groups[0]["artist_musicbrainz"]["artist_mbid"] == "38c69101-243a-474b-851a-b82e0a35b173"
    assert groups[1]["artist_musicbrainz"]["canonical_name"] == "Cosmic Cathedral"
    assert "artist_musicbrainz" not in groups[2]


def test_family_group_projection_follows_the_alias_map():
    groups = [{"artist": "Кипелов", "albums": []}]
    rows = [_row("Kipelov", "33333333-3333-3333-3333-333333333333", "Кипелов")]

    browse._attach_family_group_musicbrainz_projections(groups, rows, {"Kipelov": "Кипелов"})

    assert groups[0]["artist_musicbrainz"]["artist_mbid"] == "33333333-3333-3333-3333-333333333333"


def test_family_preview_rows_select_the_shared_projection_columns():
    sql = browse._artist_preview_rows_sql(family_only=True)

    assert browse._artist_musicbrainz_projection_columns_sql() in sql
    assert "left join library.local_artist_musicbrainz_matches artist_match" in sql
    assert "artist_match.local_artist_id = matched_album_rows.artist_id" in sql


def test_the_artist_statements_read_the_split_groups_of_their_own_artists_only():
    """Each read every split artist's albums of the library on every request, whoever was asked for."""
    statements = (browse._selected_artist_sql(), browse._selected_artist_preview_sql(),
                  browse._artist_preview_rows_sql(), browse._artist_preview_rows_sql(family_only=True))
    for sql in statements:
        block, after = sql.split("split_album_groups as materialized", 1)[1].split("qualified as", 1)
        assert "split_match.local_artist_id in (select target_artists.id from target_artists)" in block
        # The filter loses nothing: the statement joins the groups once, on an artist of its own.
        joins = [" ".join(after[at:at + 400].split()) for at in range(len(after)) if after.startswith("left join split_album_groups", at)]
        assert len(joins) == 1 and "artist_group.artist_id = " in joins[0]
        row_artist = joins[0].split("artist_group.artist_id = ")[1].split()[0]
        source = row_artist.split(".")[0]
        assert f"target_artists.id as artist_id" in sql and source in ("matched_album_rows", "selected_artist_albums")
    # The gallery page keeps its own narrowing, by the page's albums.
    assert "keyed.id = any(%(gallery_album_ids)s::bigint[])" in browse._root_gallery_page_rows_sql()


def test_a_release_credit_match_carries_the_credited_name():
    row = {**_row("3 Crows", "3ef2dc4b-b3a9-4453-85db-3054d3ec0e5d", "Chris Buck"), "artist_credit_name": "3 Crows"}

    projection = browse._artist_musicbrainz_projection(row)

    assert projection["canonical_name"] == "Chris Buck"
    assert projection["credited_as"] == "3 Crows"
    assert "credited_as" not in browse._artist_musicbrainz_projection(_row("Angra", "5a5a5a5a-5a5a-4a5a-8a5a-5a5a5a5a5a5a"))


def test_a_collaboration_projects_each_credited_member_with_its_own_musicbrainz_link():
    """A settled collaboration has no single MBID; each member links on its own,
    in credit order with the join phrases."""
    ada, ben = "00000000-0000-4000-8000-0000000000b1", "00000000-0000-4000-8000-0000000000b2"
    row = {**_row("Ada North & Ben South", None), "artist_collaboration": [
        {"artist_mbid": ada, "name": "Ada North", "artist_name": "Ada North", "join_phrase": " & "},
        {"artist_mbid": ben, "name": "Ben South", "artist_name": "Ben South", "join_phrase": ""}]}

    assert browse._artist_musicbrainz_projection(row) == {"collaboration": [
        {"name": "Ada North", "join_phrase": " & ", "musicbrainz_url": f"https://musicbrainz.org/artist/{ada}"},
        {"name": "Ben South", "join_phrase": "", "musicbrainz_url": f"https://musicbrainz.org/artist/{ben}"}]}
    assert browse._artist_musicbrainz_projection(_row("Ada North & Ben South", None)) is None


def test_an_artist_musicbrainz_lacks_projects_its_certain_discogs_artist():
    """Discogs stands in for MusicBrainz in the Gallery header: its country and top genres, and its
    Discogs link as the label. A MusicBrainz match wins, and a cautious Discogs identity shows nothing."""
    discogs = {"artist_discogs_identity_id": 42, "artist_discogs_country": "SE",
               "artist_discogs_genres": ["Folk Rock", "Rock", "Pop", "Jazz"]}
    row = {**_row("Fixture Vela", None), "artist_country": None, "artist_genres": [], **discogs}

    assert browse._artist_musicbrainz_projection(row) == {
        "source": "discogs", "discogs_url": "https://www.discogs.com/artist/42", "country": "SE",
        "genres": ["Folk Rock", "Rock", "Pop"]}
    assert browse._artist_musicbrainz_projection({**row, "artist_discogs_country": None,
                                                  "artist_discogs_genres": []}) == {
        "source": "discogs", "discogs_url": "https://www.discogs.com/artist/42", "country": None, "genres": []}
    assert browse._artist_musicbrainz_projection({**_row("Fixture Vela", NEAL), **discogs})["artist_mbid"] == NEAL
    assert browse._artist_musicbrainz_projection(_row("Fixture Vela", None)) is None


def test_the_artist_statements_read_the_artist_facts_once_per_artist_of_the_request():
    """The Discogs identity and the collaboration credit hang on the artist alone; each album row read them again."""
    per_row = ("library.local_artist_discogs_identities", "integration.discogs_artists",
               "library.local_artist_musicbrainz_collaborations")
    for sql in (browse._selected_artist_sql(), browse._selected_artist_preview_sql(),
                browse._artist_preview_rows_sql(), browse._artist_preview_rows_sql(family_only=True)):
        facts, rest = sql.split("target_artist_facts as materialized (", 1)[1].split("\n        )", 1)
        # Read in the list of the request's artists, keyed by each of them, and nowhere else in the statement.
        assert "from target_artists" in facts
        assert "discogs_identity.local_artist_id = target_artists.id" in facts
        assert "collaboration_match.local_artist_id = target_artists.id" in facts
        assert all(table in facts and table not in rest for table in per_row)
        joins = [" ".join(rest[at:at + 200].split()) for at in range(len(rest))
                 if rest.startswith("left join target_artist_facts", at)]
        assert len(joins) == 1
        row_artist = joins[0].split("discogs_identity.local_artist_id = ")[1].split()[0]
        # The row's artist is one of the request's artists, so the join loses nothing.
        assert row_artist in ("matched_album_rows.artist_id", "selected_artist_albums.artist_id")
        assert "target_artists.id as artist_id" in sql
    # Statements without a list of artists keep the keyed reads per row.
    for sql in (browse._root_gallery_page_rows_sql(), browse._album_detail_sql()):
        assert "target_artist_facts" not in sql and all(table in sql for table in per_row)
