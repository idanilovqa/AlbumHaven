from music_app.services import library_browse_postgres as browse
import pytest


def _root_gallery_page_selection(rows, missing_albums, aliases, view_state, params):
    """A page of the prepared membership, as the gallery's owners prepare and page it: the size is validated before
    the membership is read. (The request-time wrapper of these steps is deleted, audit 2026-12-09 S9.)"""
    browse._root_gallery_page_size(params)
    return browse._select_root_gallery_snapshot_page(
        browse._prepare_root_gallery_snapshot(rows, missing_albums, aliases, view_state), params)


def row(artist, key, *, artist_id=1, year=2000):
    return dict(artist_name=artist, artist_id=artist_id, album_id=key, album_key=key,
                album_title=key, album_release_year=year)


def test_root_pages_bound_large_artist_and_preserve_full_metadata():
    rows = [row('Artist', str(i), year=1900+i) for i in range(103)]
    page, sidebar, total, metadata = _root_gallery_page_selection(rows, [], {}, {}, {'gallery_page_size': '50'})
    assert len(page) == 50
    assert sidebar == [{'artist': 'Artist', 'artist_display': 'Artist', 'count': 103}]
    assert total == 103
    seen = [item['album_key'] for item in page]
    while metadata['has_more']:
        page, _, count, metadata = _root_gallery_page_selection(rows, [], {}, {}, {
            'gallery_page_size': '50', 'gallery_cursor': metadata['next_cursor']})
        assert count == 103
        seen.extend(item['album_key'] for item in page)
    assert seen == [str(i) for i in range(103)]


def test_root_page_membership_deduplicates_alias_rows_but_preserves_featured_occurrences():
    rows = [row('Alias', 'a'), row('Canonical', 'a', artist_id=2), row('Featured', 'a', artist_id=3)]
    page, sidebar, total, _ = _root_gallery_page_selection(rows, [], {'Alias': 'Canonical'}, {}, {})
    assert [item['artist'] for item in sidebar] == ['Canonical', 'Featured']
    assert len(page) == 2
    assert total == 1


def test_root_page_missing_album_is_in_sidebar_and_same_order():
    missing = [{'key': 'missing', 'album_artist': 'Before', 'name': 'Lost', 'year': 1990}]
    page, sidebar, total, _ = _root_gallery_page_selection([row('Later', 'live')], missing, {}, {}, {})
    assert [item['artist'] for item in sidebar] == ['Before', 'Later']
    assert [item['artist_name'] for item in page] == ['Before', 'Later']
    assert total == 2


@pytest.mark.parametrize('change', ['rows', 'filters'])
def test_root_page_rejects_stale_cursor(change):
    rows = [row('Artist', str(i)) for i in range(3)]
    _, _, _, meta = _root_gallery_page_selection(rows, [], {}, {}, {'gallery_page_size': '1'})
    with pytest.raises(ValueError, match='restart'):
        _root_gallery_page_selection(rows + ([row('Artist', 'new')] if change == 'rows' else []), [], {},
                                     {'gallery_scope': 'changed'} if change == 'filters' else {},
                                     {'gallery_cursor': meta['next_cursor']})


@pytest.mark.parametrize('size', ['0', '101', '-1', 'x', '1.5'])
def test_root_page_rejects_invalid_size(size):
    with pytest.raises(ValueError):
        _root_gallery_page_selection([], [], {}, {}, {'gallery_page_size': size})

def test_root_page_hydrates_only_selected_album_ids_in_one_snapshot(monkeypatch):
    from music_app.services import library_browse_postgres as browse
    from tests.py.test_library_browse_postgres import _browse_album_row, _EmptyAlbumRatingsService
    rows = [_browse_album_row(artist="Artist", album_id=i, album_key=f"album-{i}", title=f"Album {i}") for i in range(1, 8)]
    calls = []
    class Connection:
        def execute(self, sql, params=None):
            calls.append((sql, params))
            result = [row for row in rows if row["album_id"] in params["gallery_album_ids"]] if params and "gallery_album_ids" in params else rows
            if "incremental_membership" in str(sql):
                result = []  # no gallery projection state: the page is built from the rows, which is under test
            if sql == browse._PAGE_ARTIST_FACTS_SQL:
                assert len(params["facts_album_ids"]) == 2, "only the page's own albums are asked for"
                result = []
            return type("Cursor", (), {"fetchall": lambda self: result})()
        def rollback(self): calls.append(("rollback", None))
        def close(self): calls.append(("close", None))
    connection = Connection()
    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _url: connection, album_ratings_service=_EmptyAlbumRatingsService())
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **kwargs: {"alias_to_canonical": {}, "canonical_to_aliases": {}})
    monkeypatch.setattr(repository._inventory_repository, "load_support_state", lambda **kwargs: {"ignored_version_keys": [], "manual_version_links": {}})
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **kwargs: [])
    monkeypatch.setattr(browse, "_queue_display_cover_variants_for_groups", lambda *args: None)
    loose_track = {"path": "isolated/Loose Artist/track.mp3", "artist": "Loose Artist", "title": "Loose track"}
    non_album_calls = []
    def load_non_album(**options):
        non_album_calls.append(options)
        return [loose_track]
    monkeypatch.setattr(repository, "_load_non_album_entries", load_non_album)
    monkeypatch.setattr(browse, "build_non_album_track_list", lambda entries, **_options: list(entries))
    monkeypatch.setattr(browse, "configured_library_root_paths_snapshot", lambda _config, **_options: ())
    # The scope's published membership pages the gallery; a request never computes it (audit 2026-12-09 H5).
    from music_app.services import gallery_projection_postgres as gallery

    published = browse._prepare_root_gallery_snapshot(rows, [], {}, {})

    def load_published_page(_connection, _view_state, params, *, include_sidebar=True, **_options):
        page, sidebar, count, metadata = browse._select_root_gallery_snapshot_page(published, params)
        return page, sidebar if include_sidebar else None, count, metadata

    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _connection: {"library_id": 1, "generation": 1})
    monkeypatch.setattr(gallery, "load_gallery_projection_page", load_published_page)
    payload = repository.build_root_startup_preview_payload(query_params={"gallery_page_size": "2"})
    assert "non_album_tracks" not in payload
    assert payload["non_album_tracks_deferred"] is True
    assert non_album_calls == []
    assert payload["album_count"] == 7
    assert payload["artists_sidebar"][0]["count"] == 7
    assert len(payload["artist_groups"][0]["albums"]) == 2

    assert payload["gallery_page"]["has_more"] is True
    assert payload["initial_view_partial"] is False
    bounded = [params["gallery_album_ids"] for _, params in calls if params and "gallery_album_ids" in params]
    assert len(bounded) == 1 and len(bounded[0]) == 2
    assert calls[0][0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    assert calls[-2:] == [("rollback", None), ("close", None)]

    hydrated = repository.build_root_startup_preview_payload(query_params={
        "gallery_page_size": "2",
        "include_non_album": "1",
        "include_library_wide_non_album": "1",
    })
    assert hydrated["non_album_tracks"] == [loose_track]
    assert hydrated["library_non_album_tracks"] == [loose_track]
    assert hydrated["non_album_tracks_deferred"] is False
    assert len(non_album_calls) == 1
    assert non_album_calls[0]["connection"] is connection

    non_album_calls.clear()
    first_page_without_sidebar = repository.build_root_startup_preview_payload(
        query_params={
            "gallery_page_size": "2",
            "omit_sidebar": "1",
        }
    )
    assert "artists_sidebar" not in first_page_without_sidebar
    assert "non_album_tracks" not in first_page_without_sidebar
    assert first_page_without_sidebar["non_album_tracks_deferred"] is True
    assert non_album_calls == []
    next_page = repository.build_root_startup_preview_payload(query_params={
        "gallery_page_size": "2", "omit_sidebar": "1", "gallery_cursor": payload["gallery_page"]["next_cursor"]})
    assert "artists_sidebar" not in next_page
    assert "non_album_tracks" not in next_page
    assert next_page["non_album_tracks_deferred"] is True
    assert non_album_calls == []
    assert next_page["album_count"] == 7



@pytest.mark.parametrize('cursor', ['!', 'W10', 'e30', 'x' * 257])
def test_root_page_rejects_malformed_cursor(cursor):
    with pytest.raises(ValueError, match='cursor'):
        _root_gallery_page_selection([], [], {}, {}, {'gallery_cursor': cursor})


def test_root_page_rejects_unknown_page_direction():
    with pytest.raises(ValueError, match='page direction'):
        _root_gallery_page_selection([], [], {}, {}, {'gallery_page_direction': 'sideways'})


def test_root_page_alias_order_and_revision_do_not_depend_on_database_row_order():
    aliases = {"Alias": "Canonical"}
    rows = [dict(row("Alias", "a"), artist_sort_name="Zebra"),
            dict(row("Canonical", "a", artist_id=2), artist_sort_name="Alpha"), row("Between", "b")]
    forward = _root_gallery_page_selection(rows, [], aliases, {}, {"gallery_page_size": "1"})
    backward = _root_gallery_page_selection(list(reversed(rows)), [], aliases, {}, {"gallery_page_size": "1"})
    assert forward[1:] == backward[1:]
    assert [item["artist"] for item in forward[1]] == ["Between", "Canonical"]


def test_root_page_revision_ignores_presentation_changes():
    rows = [row("Artist", "album")]
    first = _root_gallery_page_selection(rows, [], {}, {"gallery_display_mode": "cards", "gallery_scale_percent": 100}, {})
    changed = _root_gallery_page_selection(rows, [], {}, {"gallery_display_mode": "rows", "gallery_scale_percent": 75}, {})
    assert first[3]["revision"] == changed[3]["revision"]


def test_root_page_revision_changes_when_artist_relationship_changes():
    owned = [dict(row("Artist", "album"), featured_kind="owner")]
    featured = [dict(row("Artist", "album"), featured_kind="featured_track_artist")]

    owned_page = _root_gallery_page_selection(owned, [], {}, {}, {})
    featured_page = _root_gallery_page_selection(featured, [], {}, {}, {})

    assert owned_page[3]["revision"] != featured_page[3]["revision"]


def test_root_gallery_sorts_by_artist_name_without_leading_punctuation():
    rows = [
        row("IZZ", "izz", artist_id=1),
        row("'Til Tuesday", "til", artist_id=2),
        row("I'm with Her", "im-with-her", artist_id=3),
        row("!Air", "air", artist_id=4),
    ]

    page, sidebar, _, _ = _root_gallery_page_selection(rows, [], {}, {}, {})

    expected = ["!Air", "I'm with Her", "IZZ", "'Til Tuesday"]
    assert [item["artist"] for item in sidebar] == expected
    assert [item["artist_name"] for item in page] == expected


def test_anchored_root_page_keeps_leading_and_target_artist_discographies_complete():
    rows = [
        *[row("Above", f"above-{index}", artist_id=1) for index in range(18)],
        *[row("Avantasia", f"avantasia-{index}", artist_id=2) for index in range(7)],
        *[row("Avenged Sevenfold", f"avenged-{index}", artist_id=3) for index in range(8)],
        *[row("Beyond", f"beyond-{index}", artist_id=4) for index in range(18)],
    ]

    selected, _, _, page = _root_gallery_page_selection(
        rows,
        [],
        {},
        {},
        {"gallery_page_size": "12", "gallery_anchor_artist": "Avenged Sevenfold"},
    )

    assert [item["album_key"] for item in selected if item["artist_name"] == "Avantasia"] == [
        f"avantasia-{index}" for index in range(7)
    ]
    assert [item["album_key"] for item in selected if item["artist_name"] == "Avenged Sevenfold"] == [
        f"avenged-{index}" for index in range(8)
    ]
    assert page["has_previous"] is True
    assert page["previous_cursor"]


def test_anchored_root_page_previous_cursor_reaches_complete_earlier_artists():
    rows = [
        *[row("Aardvark", f"aardvark-{index}", artist_id=1) for index in range(5)],
        *[row("Albatross", f"albatross-{index}", artist_id=2) for index in range(13)],
        *[row("Avantasia", f"avantasia-{index}", artist_id=3) for index in range(7)],
        *[row("Avenged Sevenfold", f"avenged-{index}", artist_id=4) for index in range(8)],
    ]
    anchored = _root_gallery_page_selection(
        rows,
        [],
        {},
        {},
        {"gallery_page_size": "12", "gallery_anchor_artist": "Avenged Sevenfold"},
    )

    previous = _root_gallery_page_selection(
        rows,
        [],
        {},
        {},
        {
            "gallery_page_size": "12",
            "gallery_cursor": anchored[3]["previous_cursor"],
            "gallery_page_direction": "previous",
        },
    )

    assert previous[0][0]["artist_name"] == "Albatross"
    assert {item["album_key"] for item in previous[0] if item["artist_name"] == "Albatross"} == {
        f"albatross-{index}" for index in range(13)
    }
    assert previous[3]["has_previous"] is True

    first = _root_gallery_page_selection(
        rows,
        [],
        {},
        {},
        {
            "gallery_page_size": "12",
            "gallery_cursor": previous[3]["previous_cursor"],
            "gallery_page_direction": "previous",
        },
    )
    assert [item["album_key"] for item in first[0] if item["artist_name"] == "Aardvark"] == [
        f"aardvark-{index}" for index in range(5)
    ]
    assert first[3]["has_previous"] is False
    assert first[3]["previous_cursor"] is None


# A long artist holds the entry one page above an anchored page, and short artists follow it: after an
# anchored reload, the page before ended inside them and left the rest in no page (P9-CI-033, COVERS-007).
LONG_ARTIST_THEN_SHORT_ONES = [
    ("A Long", 10), ("B Short", 3), ("C Short", 2), ("D Short", 2), ("E Short", 2), ("F Target", 8), ("G After", 5),
]


def long_artist_then_short_rows():
    return [row(artist, f"{artist}-{index}", artist_id=artist_id)
            for artist_id, (artist, count) in enumerate(LONG_ARTIST_THEN_SHORT_ONES, 1) for index in range(count)]


def walk_from_anchor(select, size, anchor):
    """Every entry the gallery shows from an anchored reload: its previous pages to the top, then its next pages."""
    params = {"gallery_page_size": str(size)}
    anchored = select({**params, "gallery_anchor_artist": anchor})
    before, metadata = [], anchored[3]
    while metadata["previous_cursor"]:
        page, _, _, metadata = select(
            {**params, "gallery_cursor": metadata["previous_cursor"], "gallery_page_direction": "previous"})
        before[:0] = page
    after, metadata = [], anchored[3]
    while metadata["has_more"]:
        page, _, _, metadata = select({**params, "gallery_cursor": metadata["next_cursor"]})
        after.extend(page)
    return [item["album_key"] for item in [*before, *anchored[0], *after]]


@pytest.mark.parametrize("size", range(2, 13))
@pytest.mark.parametrize("anchor", [artist for artist, _ in LONG_ARTIST_THEN_SHORT_ONES])
def test_previous_pages_from_an_anchored_page_meet_it_without_a_gap(anchor, size):
    rows = long_artist_then_short_rows()
    shown = walk_from_anchor(lambda params: _root_gallery_page_selection(rows, [], {}, {}, params), size, anchor)
    assert shown == [item["album_key"] for item in rows]


def test_a_previous_cursor_whose_end_is_not_its_page_boundary_is_refused():
    from music_app.services import library_browse_postgres as browse
    rows = long_artist_then_short_rows()
    anchored = _root_gallery_page_selection(rows, [], {}, {}, {"gallery_page_size": "5", "gallery_anchor_artist": "F Target"})
    revision, offset, _, end = browse._root_gallery_cursor_token(anchored[3]["previous_cursor"])[1:]
    for forged in (end + 1, len(rows), end - 1):
        with pytest.raises(ValueError, match="Invalid gallery cursor"):
            _root_gallery_page_selection(rows, [], {}, {}, {
                "gallery_page_size": "5", "gallery_page_direction": "previous",
                "gallery_cursor": browse._root_gallery_cursor(revision, offset, end=forged)})


def test_root_membership_rolls_each_albums_eligible_tracks_up_once():
    """root-gallery-v7: membership carries each album's eligible track count and duration, one row per track
    (its longest file), so page cards and previews read no track or file."""
    from music_app.services.library_browse_postgres import _root_gallery_membership_sql

    sql = " ".join(_root_gallery_membership_sql().split()).lower()
    assert "max(library.local_tracks.duration_seconds) as duration_seconds" in sql
    assert "group by library.local_tracks.library_id, library.local_tracks.album_id, library.local_tracks.id" in sql
    assert ("select library_id, album_id, count(*)::integer as track_count, "
            "coalesce(sum(duration_seconds), 0)::integer as total_duration_seconds "
            "from eligible_album_tracks group by library_id, album_id") in sql
    assert "library.local_track_files.scan_cache_stale is false" in sql
    assert "path_override.track_key = library.local_track_files.private_path" in sql
    assert "track_override.track_id = library.local_tracks.id" in sql
    assert "and path_override.id is null" in sql
    assert sql.index("when path_override.override_payload ? 'exception_type'") < sql.index("when track_override.override_payload ? 'exception_type'")
    assert "rollup.library_id = album.library_id and rollup.album_id = album.id" in sql
