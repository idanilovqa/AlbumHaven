from __future__ import annotations

import builtins
from copy import deepcopy
import importlib
import os
from pathlib import Path

import pytest

from music_app.services.cache import deserialize_relation_views, serialize_relation_views
from music_app.services import relation_projection_postgres as projection
from music_app.services.relation_projection_postgres import (
    build_relation_views_from_postgres_rows,
)


def test_repeated_artist_alias_merge_preserves_canonical_bucket():
    from music_app.services.relation_projection_builder import _merge_artist_alias

    canonical = "Composer"
    alternate = "Composer & Collaborator"
    aliases = {canonical: canonical, alternate: alternate}
    buckets = {canonical: {canonical}, alternate: {alternate}}
    _merge_artist_alias(canonical, alternate, aliases, buckets)
    expected_aliases, expected_buckets = deepcopy(aliases), deepcopy(buckets)

    _merge_artist_alias(canonical, alternate, aliases, buckets)

    assert aliases == expected_aliases
    assert buckets == expected_buckets == {canonical: {canonical, alternate}}


@pytest.mark.parametrize("owner,guest", [
    ("Synthetic Scale Artist 0647", "Synthetic Scale Artist 0594"),
    ("Chamber Ensemble 1001", "Chamber Ensemble 1002"),
])
def test_shared_album_does_not_merge_artists_with_different_numeric_identities(owner, guest):
    rows = [_row(
        album_id=1, artist=owner, member=guest,
        relative_path=r"Shared\Release\01.flac",
        private_path=r"C:\Music\Shared\Release\01.flac",
    )]
    result = _build(rows)
    assert result["alias_to_canonical"][owner] == owner
    assert result["alias_to_canonical"][guest] == guest


def test_shared_album_still_reconciles_spelling_variant_with_the_same_number():
    owner, guest = "Chamber Ensemble 1001", "Chamber Ensembel 1001"
    result = _build([_row(
        album_id=1, artist=owner, member=guest,
        relative_path=r"Shared\Release\01.flac",
        private_path=r"C:\Music\Shared\Release\01.flac",
    )])
    assert result["alias_to_canonical"][owner] == result["alias_to_canonical"][guest]


@pytest.mark.parametrize("owner", [None, "Odric Vale"])
def test_shared_album_display_credit_is_never_an_artist(owner):
    # ID-009 (owner, 2026-11-29): an "A / B" credit for an album of A and B is never a third artist,
    # whether the album has no owner (equal shares) or belongs to A with B as a guest.
    credit = "Odric Vale / Senna Hollis"
    rows = [
        {**_row(album_id=1, artist=owner or "", member=member, compilation=owner is None,
                featured_kind="owner" if owner is None else None,
                relative_path=rf"Cases\Shared\Joint\0{index}.flac",
                private_path=rf"C:\Music\Cases\Shared\Joint\0{index}.flac"),
         "album_artist": credit, **({} if owner else {"owner_artist_id": None, "owner_artist_name": None})}
        for index, member in enumerate(("Odric Vale", "Senna Hollis"), start=1)
    ]
    result = _build(rows)
    names = {entry["artist"] for entry in result["artists_sidebar"]}
    assert names == {"Odric Vale", "Senna Hollis"}
    assert credit not in result["alias_to_canonical"]
    assert all(credit not in members for members in result["family_to_artists"].values())


def _row(
    *,
    album_id: int,
    artist: str,
    member: str | None = None,
    root_id: int = 11,
    root_path: str = r"C:\Music",
    relative_path: str | None = None,
    private_path: str | None = None,
    compilation: object = False,
    featured_kind: str | None = None,
    relation_evidence_kind: str | None = None,
    member_artist_is_album_wide_track_artist: bool = False,
) -> dict[str, object]:
    row = {
        "album_id": album_id,
        "owner_artist_id": album_id * 10,
        "owner_artist_name": artist,
        "album_artist": artist,
        "album_is_compilation": compilation,
        "member_artist_id": album_id * 10 + 1,
        "member_artist_name": member or artist,
        "featured_kind": featured_kind or (
            "owner" if member in {None, artist} else "featured_track_artist"
        ),
        "member_artist_is_album_wide_track_artist": (
            member_artist_is_album_wide_track_artist
        ),
        "track_file_id": album_id * 100,
        "library_root_id": root_id,
        "root_kind": "main_library",
        "root_path": root_path,
        "relative_path": relative_path,
        "private_path": private_path,
    }
    if relation_evidence_kind is not None:
        row["relation_evidence_kind"] = relation_evidence_kind
    return row


def _family_rows(
    *,
    root_id: int = 11,
    root_path: str = r"C:\Music",
    prefix: str = r"Collective\Shared Era",
) -> list[dict[str, object]]:
    separator = "/" if root_path.startswith("/") else "\\"
    first_relative = separator.join([prefix, "Artist One", "Album One", "01.flac"])
    second_relative = separator.join([prefix, "Artist Two", "Album Two", "02.flac"])
    root = root_path.rstrip("/\\")
    return [
        _row(
            album_id=1,
            artist="Artist One",
            root_id=root_id,
            root_path=root_path,
            relative_path=first_relative,
            private_path=f"{root}{separator}{first_relative}",
        ),
        _row(
            album_id=2,
            artist="Artist Two",
            root_id=root_id,
            root_path=root_path,
            relative_path=second_relative,
            private_path=f"{root}{separator}{second_relative}",
        ),
    ]


def _build(rows: list[dict[str, object]]) -> dict[str, object]:
    return projection.build_relation_views_from_postgres_rows(
        {"MUSIC_DIR": Path(r"C:\compatibility-only")},
        rows,
    )


def test_pure_builder_module_owns_the_planned_fact_and_function_interfaces():
    builder = importlib.import_module(
        "music_app.services.relation_projection_builder"
    )
    PostgresTrackLocationFact = builder.PostgresTrackLocationFact
    PostgresRelationAlbumFact = builder.PostgresRelationAlbumFact
    location = PostgresTrackLocationFact(
        library_root_id="11",
        root_path=r"C:\Music",
        relative_parts=("Collective", "Shared Era", "Artist", "Album", "01.flac"),
    )
    album = PostgresRelationAlbumFact(
        album_id=1,
        album_artist="Artist",
        is_compilation=False,
        artists=("Artist",),
        locations=(location,),
    )

    assert builder.PostgresTrackLocationFact is PostgresTrackLocationFact
    assert builder.PostgresRelationAlbumFact is PostgresRelationAlbumFact
    assert callable(builder.root_relative_parts)
    assert callable(builder.serialized_family_key)
    assert callable(builder.build_postgres_relation_views)
    assert album.locations == (location,)
    assert builder.serialized_family_key("11", ("Collective", "Shared Era")) == (
        '["11","collective","shared era"]'
    )


def test_public_postgres_wrapper_delegates_to_the_pure_owner(monkeypatch):
    expected = {"artists": ["Pure Owner"]}
    monkeypatch.setattr(
        projection,
        "build_postgres_relation_views",
        lambda rows: expected if rows else {},
    )

    assert projection.build_relation_views_from_postgres_rows(
        {"MUSIC_DIR": Path(r"C:\compatibility-only")},
        [_row(album_id=1, artist="Pure Owner")],
    ) == expected


def test_relation_builder_cooperates_during_large_source_normalization():
    cooperative_yields = []
    rows = [
        _row(
            album_id=index + 1,
            artist=f"Artist {index:04d}",
            relative_path=fr"Artist {index:04d}\Album\01.flac",
        )
        for index in range(513)
    ]

    result = projection.build_relation_views_from_postgres_rows(
        {"MUSIC_DIR": Path(r"C:\compatibility-only")},
        rows,
        cooperate=lambda: cooperative_yields.append(None),
    )

    assert result["artists"]
    assert len(cooperative_yields) >= 2


def test_postgres_relation_builder_never_calls_filesystem_methods(monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("Postgres relation projection touched the filesystem")

    rows = (
        _family_rows()
        + [
            _row(
                album_id=3,
                artist="Morse Portnoy George",
                relative_path=r"Shared\MPG A\song.flac",
                private_path=r"C:\Music\Shared\MPG A\song.flac",
            ),
            _row(
                album_id=4,
                artist="Morse, Portnoy & George",
                relative_path=r"Shared\MPG B\song.flac",
                private_path=r"C:\Music\Shared\MPG B\song.flac",
            ),
        ]
    )
    for row in rows:
        row["track_path"] = row["private_path"]

    with monkeypatch.context() as filesystem_guard:
        for method in (
            "resolve",
            "exists",
            "is_file",
            "is_dir",
            "stat",
            "open",
            "iterdir",
            "glob",
            "rglob",
        ):
            filesystem_guard.setattr(Path, method, fail)
        filesystem_guard.setattr(builtins, "open", fail)
        for method in ("stat", "scandir", "listdir", "walk"):
            filesystem_guard.setattr(os, method, fail)
        relation_views = _build(rows)

    assert relation_views["folder_related"]["Artist One"] == {"Artist Two"}
    assert relation_views["alias_to_canonical"]["Morse, Portnoy & George"] == "Morse Portnoy George"


def test_postgres_relation_builder_keeps_only_ordinary_shared_release_evidence():
    ordinary_rows = _family_rows(prefix=r"Projects\Ordinary Shared Release")
    compilation_rows = [
        _row(
            album_id=10,
            artist="Various Artists",
            member=member,
            compilation=True,
            relative_path=rf"Compilations\VA Signal\{index:02d}.flac",
            private_path=rf"C:\Music\Compilations\VA Signal\{index:02d}.flac",
        )
        for index, member in enumerate(("Sia", "VA Guest"), start=1)
    ]
    soundtrack_rows = [
        _row(
            album_id=20 + index,
            artist=artist,
            featured_kind="owner",
            relation_evidence_kind="soundtrack_root",
            relative_path=rf"Soundtracks\Shared Film\{artist}\Album\01.flac",
            private_path=rf"C:\Music\Soundtracks\Shared Film\{artist}\Album\01.flac",
        )
        for index, artist in enumerate(("Sia", "Soundtrack Guest"), start=1)
    ]
    guest_only_rows = [
        _row(
            album_id=30,
            artist="Sia",
            member="Featured Guest",
            featured_kind="featured_track_artist",
            relative_path=r"Projects\Guest Credit\Sia\Album\01.flac",
            private_path=r"C:\Music\Projects\Guest Credit\Sia\Album\01.flac",
        )
    ]

    relation_views = _build(
        ordinary_rows + compilation_rows + soundtrack_rows + guest_only_rows
    )

    assert relation_views["folder_related"]["Artist One"] == {"Artist Two"}
    assert relation_views["folder_related"]["Artist Two"] == {"Artist One"}
    for excluded_artist in ("Sia", "VA Guest", "Soundtrack Guest", "Featured Guest"):
        assert excluded_artist not in relation_views["folder_related"]
        assert all(
            excluded_artist not in members
            for members in relation_views["family_to_artists"].values()
        )


def test_postgres_relation_builder_keeps_legitimate_collaboration_named_children_discoverable():
    rows = [
        _row(
            album_id=41,
            artist="Artist A & Artist B",
            featured_kind="owner",
            relative_path=(
                r"Projects\Legitimate Collaborations\Artist A & Artist B"
                r"\Shared Album One\01.flac"
            ),
            private_path=(
                r"C:\Music\Projects\Legitimate Collaborations\Artist A & Artist B"
                r"\Shared Album One\01.flac"
            ),
        ),
        _row(
            album_id=42,
            artist="Artist C feat. Artist D",
            featured_kind="owner",
            relative_path=(
                r"Projects\Legitimate Collaborations\Artist C feat. Artist D"
                r"\Shared Album Two\01.flac"
            ),
            private_path=(
                r"C:\Music\Projects\Legitimate Collaborations\Artist C feat. Artist D"
                r"\Shared Album Two\01.flac"
            ),
        ),
    ]

    relation_views = _build(rows)

    expected_members = {"Artist A & Artist B", "Artist C feat. Artist D"}
    assert relation_views["folder_related"]["Artist A & Artist B"] == {
        "Artist C feat. Artist D"
    }
    assert relation_views["folder_related"]["Artist C feat. Artist D"] == {
        "Artist A & Artist B"
    }
    assert expected_members in [
        set(members) for members in relation_views["family_to_artists"].values()
    ]
    assert expected_members <= set(relation_views["artists"])


def test_postgres_relation_builder_keeps_album_wide_track_identity_in_family_without_promoting_guests():
    rows = [
        _row(
            album_id=51,
            artist="Ария",
            member="U.D.O.",
            featured_kind="featured_track_artist",
            relative_path=r"Heavy\Ария\Ария\Штиль\01.flac",
            private_path=r"C:\Music\Heavy\Ария\Ария\Штиль\01.flac",
        ),
        _row(
            album_id=52,
            artist="Виталий Дубинин feat Владимир Холстинин",
            member="Дубинин & Холстинин",
            featured_kind="featured_track_artist",
            member_artist_is_album_wide_track_artist=True,
            relative_path=(
                r"Heavy\Ария\Дубинин & Холстинин\Авария\01.flac"
            ),
            private_path=(
                r"C:\Music\Heavy\Ария\Дубинин & Холстинин\Авария\01.flac"
            ),
        ),
        _row(
            album_id=53,
            artist="Виталий Дубинин",
            relative_path=(
                r"Heavy\Ария\Виталий Дубинин\Бал-маскарад\01.flac"
            ),
            private_path=(
                r"C:\Music\Heavy\Ария\Виталий Дубинин\Бал-маскарад\01.flac"
            ),
        ),
    ]

    relation_views = _build(rows)

    assert relation_views["folder_related"]["Ария"] == {
        "Виталий Дубинин",
        "Дубинин & Холстинин",
    }
    assert "U.D.O." not in relation_views["folder_related"]["Ария"]


def test_soundtrack_album_owner_and_track_members_do_not_join_sia_family():
    ordinary_rows = [
        _row(
            album_id=40 + index,
            artist=artist,
            relative_path=rf"Projects\Ordinary Sia Family\{artist}\Album\01.flac",
            private_path=rf"C:\Music\Projects\Ordinary Sia Family\{artist}\Album\01.flac",
        )
        for index, artist in enumerate(("Sia", "Ordinary Shared Artist"), start=1)
    ]
    soundtrack_owner = "Sia / Soundtrack Signal Guest"
    soundtrack_rows = [
        _row(
            album_id=50,
            artist=soundtrack_owner,
            member=member,
            featured_kind="featured_track_artist",
            relation_evidence_kind="soundtrack_root",
            relative_path=rf"Soundtracks\Shared Film\{soundtrack_owner}\Album\{index:02d}.flac",
            private_path=rf"C:\Music\Soundtracks\Shared Film\{soundtrack_owner}\Album\{index:02d}.flac",
        )
        for index, member in enumerate(("Sia", "Soundtrack Signal Guest"), start=1)
    ]

    relation_views = _build(ordinary_rows + soundtrack_rows)

    assert relation_views["folder_related"]["Sia"] == {"Ordinary Shared Artist"}
    assert soundtrack_owner not in relation_views["folder_related"]["Sia"]
    assert "Soundtrack Signal Guest" not in relation_views["folder_related"]["Sia"]
    assert all(
        soundtrack_owner not in members and "Soundtrack Signal Guest" not in members
        for members in relation_views["family_to_artists"].values()
        if "Sia" in members
    )


def test_connector_only_non_latin_signatures_do_not_bridge_distinct_artist_aliases():
    rows = _family_rows()
    rows[0].update(
        owner_artist_name="Ария",
        album_artist="Ария",
        member_artist_name="Ария feat Симфонический оркестр",
    )
    rows[1].update(
        owner_artist_name="Виталий Дубинин",
        album_artist="Виталий Дубинин",
        member_artist_name="Виталий Дубинин feat Владимир Холстинин",
    )

    relation_views = _build(rows)

    assert relation_views["alias_to_canonical"]["Ария"] == "Ария"
    assert relation_views["alias_to_canonical"]["Ария feat Симфонический оркестр"] == "Ария"
    assert relation_views["alias_to_canonical"]["Виталий Дубинин"] == "Виталий Дубинин"
    assert (
        relation_views["alias_to_canonical"]["Виталий Дубинин feat Владимир Холстинин"]
        == "Виталий Дубинин"
    )


def test_shared_collaboration_alias_does_not_merge_two_solo_artist_identities():
    collaboration = "Ария feat U.D.O."
    rows = [
        _row(
            album_id=1,
            artist="U.D.O.",
            member=collaboration,
            relative_path=r"Heavy\U.D.O.\Album\01.flac",
            private_path=r"C:\Music\Heavy\U.D.O.\Album\01.flac",
        ),
        _row(
            album_id=2,
            artist="Ария",
            member=collaboration,
            relative_path=r"Heavy\Ария\Album\01.flac",
            private_path=r"C:\Music\Heavy\Ария\Album\01.flac",
        ),
    ]

    relation_views = _build(rows)

    assert relation_views["alias_to_canonical"]["U.D.O."] == "U.D.O."
    assert relation_views["alias_to_canonical"]["Ария"] == "Ария"
    assert relation_views["alias_to_canonical"][collaboration] == "Ария"


def test_connector_words_in_ascii_artist_names_do_not_merge_distinct_identities():
    rows = [
        _row(
            album_id=1,
            artist="X Ambassadors",
            relative_path=r"Alternative\X Ambassadors\Album\01.flac",
            private_path=r"C:\Music\Alternative\X Ambassadors\Album\01.flac",
        ),
        _row(
            album_id=2,
            artist="Ambassadors",
            relative_path=r"Alternative\Ambassadors\Album\01.flac",
            private_path=r"C:\Music\Alternative\Ambassadors\Album\01.flac",
        ),
        _row(
            album_id=3,
            artist="With Confidence",
            relative_path=r"Alternative\With Confidence\Album\01.flac",
            private_path=r"C:\Music\Alternative\With Confidence\Album\01.flac",
        ),
        _row(
            album_id=4,
            artist="Confidence",
            relative_path=r"Alternative\Confidence\Album\01.flac",
            private_path=r"C:\Music\Alternative\Confidence\Album\01.flac",
        ),
    ]

    relation_views = _build(rows)

    for artist in ("X Ambassadors", "Ambassadors", "With Confidence", "Confidence"):
        assert relation_views["alias_to_canonical"][artist] == artist


@pytest.mark.parametrize(
    ("short_name", "punctuation_name"),
    [
        ("Fire", "Fire & Ash"),
        ("To", "To/Die/For"),
        ("Чиж", "Чиж & Co"),
    ],
)
def test_punctuation_only_band_names_do_not_alias_to_prefix_artist(
    short_name,
    punctuation_name,
):
    rows = [
        _row(
            album_id=1,
            artist=short_name,
            member=punctuation_name,
            featured_kind="featured_track_artist",
            relative_path=rf"Artists\{short_name}\Band Album\01.flac",
            private_path=rf"C:\Music\Artists\{short_name}\Band Album\01.flac",
        ),
    ]

    relation_views = _build(rows)

    assert relation_views["alias_to_canonical"][short_name] == short_name
    assert relation_views["alias_to_canonical"][punctuation_name] == punctuation_name


def test_possessive_project_name_does_not_alias_to_base_artist_without_identity_evidence():
    rows = [
        _row(
            album_id=1,
            artist="Luca Turilli's Rhapsody",
            member=guest,
            relative_path=rf"Shared\Rhapsody\{index:02d}.flac",
            private_path=rf"C:\Music\Shared\Rhapsody\{index:02d}.flac",
        )
        for index, guest in enumerate(("Guest One", "Guest Two"), start=1)
    ]
    rows.append(
        _row(
            album_id=2,
            artist="Rhapsody",
            relative_path=r"Shared\Rhapsody\03.flac",
            private_path=r"C:\Music\Shared\Rhapsody\03.flac",
        )
    )

    relation_views = _build(rows)

    assert relation_views["alias_to_canonical"]["Rhapsody"] == "Rhapsody"
    assert (
        relation_views["alias_to_canonical"]["Luca Turilli's Rhapsody"]
        == "Luca Turilli's Rhapsody"
    )


def test_root_relative_parts_prefers_valid_stored_relative_path():
    builder = importlib.import_module(
        "music_app.services.relation_projection_builder"
    )
    row = _row(
        album_id=1,
        artist="Artist",
        relative_path=r"Collective\Shared Era\Artist\Album\01.flac",
        private_path=r"Z:\currently-unmounted\wrong.flac",
    )

    assert builder.root_relative_parts(row) == (
        "11",
        ("Collective", "Shared Era", "Artist", "Album", "01.flac"),
    )


@pytest.mark.parametrize(
    ("root_id", "root_path", "prefix", "expected_label"),
    [
        (11, r"C:\Music", r"Collective\Shared Era", "Collective/Shared Era"),
        (12, r"\\server\music", r"Collective\Shared Era", "Collective/Shared Era"),
        (13, "/srv/music", "Collective/Shared Era", "Collective/Shared Era"),
    ],
    ids=["windows-drive", "windows-unc", "posix"],
)
def test_postgres_relation_builder_uses_stored_path_flavor_lexically(
    root_id,
    root_path,
    prefix,
    expected_label,
):
    relation_views = _build(
        _family_rows(root_id=root_id, root_path=root_path, prefix=prefix)
    )

    assert relation_views["folder_related"]["Artist One"] == {"Artist Two"}
    assert [family["label"] for family in relation_views["sidebar_families"]] == [
        expected_label
    ]


def test_valid_relative_path_wins_over_nonexistent_private_path():
    rows = _family_rows()
    rows[0]["private_path"] = r"Z:\unmounted\wrong\01.flac"
    rows[1]["private_path"] = r"Z:\unmounted\wrong\02.flac"

    relation_views = _build(rows)

    assert relation_views["folder_related"]["Artist One"] == {"Artist Two"}


def test_missing_relative_path_falls_back_to_lexical_root_containment():
    rows = _family_rows()
    for row in rows:
        row["relative_path"] = None

    relation_views = _build(rows)

    assert relation_views["folder_related"]["Artist One"] == {"Artist Two"}


def test_windows_fallback_containment_is_case_insensitive():
    rows = _family_rows(root_path=r"c:\MUSIC")
    for row in rows:
        row["relative_path"] = None
        row["private_path"] = str(row["private_path"]).replace(r"c:\MUSIC", r"C:\music")

    assert _build(rows)["folder_related"]["Artist One"] == {"Artist Two"}


def test_posix_fallback_containment_is_case_sensitive():
    rows = _family_rows(root_path="/srv/Music", prefix="Collective/Shared Era")
    for row in rows:
        row["relative_path"] = None
        row["private_path"] = str(row["private_path"]).replace("/srv/Music", "/srv/music")

    relation_views = _build(rows)

    assert relation_views["family_to_artists"] == {}
    assert relation_views["folder_related"] == {}


@pytest.mark.parametrize(
    ("root_id", "root_path"),
    [(None, r"C:\Music"), (11, None), ("", r"C:\Music"), (11, "")],
)
def test_missing_root_facts_keep_artists_but_never_create_families(root_id, root_path):
    rows = _family_rows()
    for row in rows:
        row["library_root_id"] = root_id
        row["root_path"] = root_path

    relation_views = _build(rows)

    assert set(relation_views["artists"]) == {"Artist One", "Artist Two"}
    assert relation_views["family_to_artists"] == {}
    assert relation_views["folder_related"] == {}


@pytest.mark.parametrize("root_kind", ["hoarding_library", "new_arrivals", "", None])
def test_only_main_library_locations_contribute_folder_families(root_kind):
    rows = _family_rows()
    for row in rows:
        row["root_kind"] = root_kind

    relation_views = _build(rows)

    assert set(relation_views["artists"]) == {"Artist One", "Artist Two"}
    assert relation_views["family_to_artists"] == {}
    assert relation_views["folder_related"] == {}
    assert relation_views["sidebar_families"] == []


@pytest.mark.parametrize("root_kind", ["hoarding_library", "new_arrivals"])
def test_intake_siblings_do_not_merge_artist_aliases(root_kind):
    rows = _family_rows()
    for row, artist in zip(rows, ["Neal Morse", "Neal Morse Band"]):
        row.update(
            owner_artist_name=artist,
            album_artist=artist,
            member_artist_name=artist,
            root_kind=root_kind,
        )
    relation_views = _build(rows)
    assert relation_views["alias_to_canonical"]["Neal Morse"] == "Neal Morse"
    assert relation_views["alias_to_canonical"]["Neal Morse Band"] == "Neal Morse Band"


@pytest.mark.parametrize("root_kind", ["hoarding_library", "new_arrivals"])
def test_intake_soundtrack_location_does_not_exclude_main_family(root_kind):
    main_rows = _family_rows()
    intake_copy = {
        **main_rows[0],
        "root_kind": root_kind,
        "library_root_id": 22,
        "root_path": r"D:\Intake",
        "relative_path": r"OST\Artist One\Album One\01.flac",
        "relation_evidence_kind": "soundtrack_root",
    }

    relation_views = _build(main_rows + [intake_copy])

    assert relation_views["folder_related"] == {
        "Artist One": {"Artist Two"},
        "Artist Two": {"Artist One"},
    }


def test_main_family_survives_with_unrelated_artists_in_intake_locations():
    rows = _family_rows()
    intake_rows = _family_rows(root_id=22, root_path=r"D:\Intake")
    intake_rows[1].update(
        album_id=3,
        owner_artist_name="Unrelated Artist",
        album_artist="Unrelated Artist",
        member_artist_name="Unrelated Artist",
    )
    for row in intake_rows:
        row["root_kind"] = "hoarding_library"

    relation_views = _build(rows + intake_rows)

    assert relation_views["folder_related"] == {
        "Artist One": {"Artist Two"},
        "Artist Two": {"Artist One"},
    }
    assert set(relation_views["artists"]) == {
        "Artist One", "Artist Two", "Unrelated Artist",
    }


@pytest.mark.parametrize(
    ("relative_path", "private_path"),
    [
        (r"..\Outside\Artist\Album\song.flac", r"C:\Outside\Artist\Album\song.flac"),
        (None, r"D:\Other\Artist\Album\song.flac"),
        (None, "/srv/music/Artist/Album/song.flac"),
        (None, None),
    ],
    ids=["traversal", "outside-root", "mismatched-flavor", "missing-location"],
)
def test_invalid_location_never_creates_a_folder_family(relative_path, private_path):
    rows = _family_rows()
    for row in rows:
        row["relative_path"] = relative_path
        row["private_path"] = private_path

    relation_views = _build(rows)

    assert relation_views["family_to_artists"] == {}
    assert relation_views["folder_related"] == {}
    assert set(relation_views["artists"]) == {"Artist One", "Artist Two"}


def test_invalid_absolute_relative_path_falls_back_to_contained_private_path():
    rows = _family_rows()
    for row in rows:
        row["relative_path"] = r"C:\invalid\absolute.flac"

    relation_views = _build(rows)

    assert relation_views["folder_related"]["Artist One"] == {"Artist Two"}


def test_matching_family_labels_in_two_roots_keep_distinct_opaque_keys():
    relation_views = _build(
        _family_rows(root_id=11, root_path=r"C:\Music")
        + [
            {
                **row,
                "album_id": int(row["album_id"]) + 10,
                "owner_artist_id": int(row["owner_artist_id"]) + 100,
                "owner_artist_name": str(row["owner_artist_name"]).replace("One", "Three").replace("Two", "Four"),
                "album_artist": str(row["album_artist"]).replace("One", "Three").replace("Two", "Four"),
                "member_artist_name": str(row["member_artist_name"]).replace("One", "Three").replace("Two", "Four"),
                "library_root_id": 22,
                "root_path": r"D:\Archive",
                "private_path": str(row["private_path"]).replace(r"C:\Music", r"D:\Archive"),
            }
            for row in _family_rows(root_id=11, root_path=r"C:\Music")
        ]
    )

    families = relation_views["sidebar_families"]
    assert [family["label"] for family in families] == [
        "Collective/Shared Era",
        "Collective/Shared Era",
    ]
    assert len({family["family"] for family in families}) == 2
    assert all(family["family"] != family["label"] for family in families)
    assert relation_views["folder_related"]["Artist One"] == {"Artist Two"}
    assert relation_views["folder_related"]["Artist Three"] == {"Artist Four"}


def test_join_expanded_rows_do_not_multiply_sidebar_counts_or_family_members():
    rows = _family_rows()
    expanded = [deepcopy(row) for row in rows for _ in range(250)]

    relation_views = _build(expanded)

    assert relation_views["artists_sidebar"] == [
        {"artist": "Artist One", "count": 1},
        {"artist": "Artist Two", "count": 1},
    ]
    assert relation_views["folder_related"]["Artist One"] == {"Artist Two"}


def test_compilation_members_never_form_a_family():
    rows = _family_rows()
    for row in rows:
        row["album_id"] = 99
        row["album_artist"] = "Various Artists"
        row["owner_artist_name"] = "Various Artists"
        row["album_is_compilation"] = True

    relation_views = _build(rows)

    assert relation_views["family_to_artists"] == {}
    assert relation_views["folder_related"] == {}


def test_compilation_flag_does_not_discard_non_various_album_owner_from_folder_family():
    rows = [
        _row(
            album_id=1,
            artist="Devin Townsend",
            relative_path=(
                r"Progressive\Devin Townsend\Devin Townsend\Solo Album\01.flac"
            ),
            private_path=(
                r"C:\Music\Progressive\Devin Townsend\Devin Townsend\Solo Album\01.flac"
            ),
        ),
        _row(
            album_id=2,
            artist="IR8 / Sexoturica",
            member="IR8",
            compilation=True,
            featured_kind="featured_member",
            relative_path=(
                r"Progressive\Devin Townsend\IR8 vs Sexoturica\Split Release\01.flac"
            ),
            private_path=(
                r"C:\Music\Progressive\Devin Townsend\IR8 vs Sexoturica\Split Release\01.flac"
            ),
        ),
        _row(
            album_id=2,
            artist="IR8 / Sexoturica",
            member="Sexoturica",
            compilation=True,
            featured_kind="featured_member",
            relative_path=(
                r"Progressive\Devin Townsend\IR8 vs Sexoturica\Split Release\02.flac"
            ),
            private_path=(
                r"C:\Music\Progressive\Devin Townsend\IR8 vs Sexoturica\Split Release\02.flac"
            ),
        ),
    ]

    relation_views = _build(rows)

    assert relation_views["folder_related"]["Devin Townsend"] == {"IR8"}
    assert "Sexoturica" not in relation_views["folder_related"]["Devin Townsend"]


def test_whitespace_aliases_collapse_while_empty_signatures_stay_isolated():
    rows = [
        _row(
            album_id=index,
            artist=artist,
            relative_path=rf"Shared\Artist {index}\song.flac",
            private_path=rf"C:\Music\Shared\Artist {index}\song.flac",
        )
        for index, artist in enumerate(
            ["Signal  Family", "Signal Family", "東京事変", "Борис", "!!!", "***"],
            start=1,
        )
    ]

    relation_views = _build(rows)

    assert relation_views["alias_to_canonical"]["Signal  Family"] == "Signal Family"
    for artist in ["東京事変", "Борис", "!!!", "***"]:
        assert relation_views["alias_to_canonical"][artist] == artist


def test_relation_view_serialization_breaks_casefold_ties_without_merging_aliases():
    expected = ['10CC', '10cc', 'ANGE', 'Ange']
    for aliases in (expected, list(reversed(expected))):
        views = {
            'artists': aliases,
            'canonical_to_aliases': {'Ange': aliases},
            'family_to_artists': {'family': aliases},
            'folder_related': {'Ange': aliases},
            'sidebar_families': [{'family': 'family', 'artists': aliases}],
            'artists_sidebar': [{'artist': 'Ange', 'count': 1}, {'artist': '10cc', 'count': 2}],
        }
        serialized = serialize_relation_views(views)
        assert serialized['artists'] == expected
        assert serialized['canonical_to_aliases']['Ange'] == expected
        assert serialized['family_to_artists']['family'] == expected
        assert serialized['folder_related']['Ange'] == expected
        assert serialized['sidebar_families'][0]['artists'] == expected
        assert serialized['artists_sidebar'] == views['artists_sidebar']
        assert deserialize_relation_views(views)['canonical_to_aliases']['Ange'] == expected


def test_sidebar_family_label_survives_relation_view_serialization_roundtrip():
    relation_views = _build(_family_rows())

    roundtrip = deserialize_relation_views(serialize_relation_views(relation_views))

    assert roundtrip["sidebar_families"] == relation_views["sidebar_families"]


def test_relation_builder_bounds_path_parsing_by_distinct_locations(monkeypatch, request):
    from music_app.services import relation_projection_builder as builder

    request.addfinalizer(builder._path_flavor.cache_clear)
    original_path = builder.PureWindowsPath
    parsed = []

    class CountingWindowsPath(original_path):
        def __new__(cls, *args):
            parsed.append(args)
            return super().__new__(cls, *args)

    monkeypatch.setattr(builder, 'PureWindowsPath', CountingWindowsPath)
    rows = [
        _row(album_id=1, artist='Primary', member=f'Guest {index}',
             root_path=r'C:\FixturePerfRoot',
             relative_path=r'Primary\Album\01.flac')
        for index in range(100)
    ]
    rows.append(_row(album_id=2, artist='Other', root_path=r'C:\FixturePerfRoot',
                     relative_path=r'Other\Album\02.flac'))
    result = _build(rows)
    assert 'Primary' in result['artists']
    assert 'Other' in result['artists']
    assert len(parsed) <= 3, 'joined artist rows must not repeatedly parse identical root/file paths'


def test_relation_builder_path_reuse_keeps_fallback_validation_inputs_distinct():
    from music_app.services import relation_projection_builder as builder

    rows = [
        _row(album_id=1, artist='Artist', relative_path='../invalid.flac',
             private_path=r'C:\Music\Artist\Album\01.flac'),
        _row(album_id=1, artist='Artist', relative_path='../invalid.flac',
             private_path=r'C:\Elsewhere\Artist\Album\02.flac'),
        _row(album_id=1, artist='Artist', relative_path='../invalid.flac',
             private_path=r'C:\Music\Artist\Album\03.flac'),
    ]
    facts = builder._album_facts(rows)
    assert [location.relative_parts for location in facts[0].locations] == [
        ('Artist', 'Album', '01.flac'), ('Artist', 'Album', '03.flac'),
    ]


@pytest.mark.parametrize('root_path,prefix', [
    (r'C:\Music', r'Collective\Shared Era'),
    (r'\\server\music', r'Collective\Shared Era'),
    ('/srv/music', 'Collective/Shared Era'),
])
def test_alias_only_builder_matches_full_projection_without_family_work(monkeypatch, root_path, prefix):
    from music_app.services import relation_projection_builder as builder

    rows = _family_rows(root_path=root_path, prefix=prefix)
    rows += [
        _row(album_id=3, artist='Artist One', member='Artist One feat. Guest',
             root_path=root_path, relative_path='Other/Album/01.flac'),
        _row(album_id=4, artist='ARTIST ONE', root_path=root_path,
             relative_path='../outside.flac', private_path='/outside/invalid.flac'),
    ]
    expected = _build(rows)
    def reject_family_work(*args, **kwargs):
        pytest.fail('alias-only search must not rebuild artist-family projections')
    monkeypatch.setattr(builder, '_build_family_views', reject_family_work)
    actual = builder.build_postgres_relation_alias_views(rows)
    assert actual['alias_to_canonical'] == expected['alias_to_canonical']
    assert actual['canonical_to_aliases'] == expected['canonical_to_aliases']
    assert actual['artists_sidebar'] == expected['artists_sidebar']


@pytest.fixture
def isolated_artist_string_caches():
    from music_app.services import relation_projection_builder as builder

    names = (
        '_normalize_key', '_looks_like_collaboration',
        '_low_value_artist_key', '_are_probable_artist_typos',
    )
    for name in names:
        clear = getattr(getattr(builder, name), 'cache_clear', None)
        if clear:
            clear()
    yield builder, names
    for name in names:
        clear = getattr(getattr(builder, name), 'cache_clear', None)
        if clear:
            clear()


def test_artist_key_normalization_reuses_identical_strings(monkeypatch, isolated_artist_string_caches):
    builder, _ = isolated_artist_string_caches
    calls = []
    original = builder._normalize_spaces

    def counted(text):
        calls.append(text)
        return original(text)

    monkeypatch.setattr(builder, '_normalize_spaces', counted)
    for _ in range(25):
        assert builder._normalize_key('  Solar   Artist  ') == 'solar artist'
        assert builder._normalize_key('SOLAR ARTIST') == 'solar artist'
    assert calls == ['  Solar   Artist  ', 'SOLAR ARTIST']


@pytest.mark.parametrize('helper,regex_method,value,expected', [
    ('_looks_like_collaboration', 'search', 'Solar Artist feat. Guest', True),
    ('_low_value_artist_key', 'sub', 'Solar & Artist', 'solar artist'),
])
def test_artist_alias_classifiers_reuse_regex_work(
    monkeypatch, isolated_artist_string_caches, helper, regex_method, value, expected,
):
    builder, _ = isolated_artist_string_caches
    calls = []
    original = getattr(builder.re, regex_method)

    def counted(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(builder.re, regex_method, counted)
    assert getattr(builder, helper)(value) == expected
    first_call_work = len(calls)
    assert first_call_work > 0
    for _ in range(25):
        assert getattr(builder, helper)(value) == expected
    assert len(calls) == first_call_work


def test_artist_typo_comparison_reuses_ordered_pairs(monkeypatch, isolated_artist_string_caches):
    builder, _ = isolated_artist_string_caches
    calls = []
    original = builder.SequenceMatcher

    def counted(*args, **kwargs):
        calls.append(args[1:3])
        return original(*args, **kwargs)

    monkeypatch.setattr(builder, 'SequenceMatcher', counted)
    for _ in range(25):
        assert builder._are_probable_artist_typos('Solar Artist', 'Solar Artis')
        assert builder._are_probable_artist_typos('Solar Artis', 'Solar Artist')
    assert calls == [('solarartist', 'solarartis'), ('solarartis', 'solarartist')]


def test_artist_string_reuse_preserves_alias_maps_and_live_counts(
    monkeypatch, isolated_artist_string_caches,
):
    builder, names = isolated_artist_string_caches
    # The second build reverses display-name popularity without clearing caches.
    for upper_count, lower_count in [(1, 1), (4, 1), (1, 4)]:
        artists = (
            ['SOLAR ARTIST'] * upper_count + ['Solar Artist'] * lower_count
            + ['Solar Artist feat. Guest', 'Solar Artis', 'Solar Artiss'] * 4
            + ['Other & Collective', 'Other and Collective'] * 3
        )
        rows = [
            _row(album_id=index, artist=artist,
                 relative_path=f'Collective/Shared Era/{index}/01.flac')
            for index, artist in enumerate(artists, 1)
        ]
        with monkeypatch.context() as uncached:
            for name in names:
                function = getattr(builder, name)
                uncached.setattr(builder, name, getattr(function, '__wrapped__', function))
            expected = builder.build_postgres_relation_alias_views(rows)
        actual = builder.build_postgres_relation_alias_views(rows)
        assert actual == expected
        assert sum(row['count'] for row in actual['artists_sidebar']) == len(artists)

@pytest.mark.parametrize('root_path', [r'C:\Music', r'\\server\music', '/srv/music'])
def test_alias_facts_do_not_read_family_only_source_fields(root_path):
    from music_app.services import relation_projection_builder as builder

    class AliasSource(dict):
        def get(self, key, default=None):
            assert key not in {
                'album_is_compilation', 'featured_kind',
                'member_artist_is_album_wide_track_artist', 'relation_evidence_kind',
            }, f'Alias construction accessed family-only field: {key}'
            return super().get(key, default)

    rows = _family_rows(root_path=root_path, prefix='Collective/Shared Era')
    expected = builder.build_postgres_relation_alias_views(rows)
    assert builder.build_postgres_relation_alias_views([AliasSource(row) for row in rows]) == expected


@pytest.mark.parametrize('root_path', [r'C:\Music', r'\\server\music', '/srv/music'])
def test_alias_facts_compact_validated_containers_without_losing_fallback(monkeypatch, root_path):
    from music_app.services import relation_projection_builder as builder

    private = root_path.rstrip('/\\') + '/Fallback/Shared Era/03.flac'
    rows = [
        _row(album_id=1, artist='Artist One', root_path=root_path,
             relative_path='Collective/Shared Era/01.flac'),
        _row(album_id=1, artist='Artist One', member='Guest', root_path=root_path,
             relative_path='Collective/Shared Era/02.flac'),
        _row(album_id=1, artist='Artist One', root_path=root_path,
             relative_path='Collective/Shared Era/../../../../outside.flac', private_path=private),
        _row(album_id=1, artist='Artist One', root_path=root_path,
             relative_path='../outside.flac', private_path=root_path + '-outside/Bad/01.flac'),
        _row(album_id=2, artist='Artist One feat. Guest', root_path=root_path,
             relative_path='Fallback/Shared Era/04.flac'),
    ]
    intake = _row(album_id=3, artist='Intake Artist', root_path=root_path,
                  relative_path='Collective/Shared Era/05.flac')
    intake['root_kind'] = 'intake'
    rows.append(intake)
    expected = _build(rows)
    original = builder._build_alias_views
    captured = []

    def capture(albums, **kwargs):
        captured.extend(albums)
        return original(albums, **kwargs)

    monkeypatch.setattr(builder, '_build_alias_views', capture)
    actual = builder.build_postgres_relation_alias_views(rows)
    assert actual == {key: expected[key] for key in actual}
    assert [(location.library_root_id, location.relative_parts)
            for location in captured[0].locations] == [
                ('11', ('Collective', 'Shared Era')),
                ('11', ('Fallback', 'Shared Era')),
            ]
    assert captured[2].locations == ()
    assert captured[0].artists == ('Artist One', 'Guest')


def test_full_album_facts_preserve_family_evidence_and_track_locations():
    from music_app.services import relation_projection_builder as builder

    row = _row(album_id=1, artist='Owner', member='Collaborator',
               relative_path='Owner/Album/01.flac', compilation=True,
               featured_kind='featured_track_artist',
               member_artist_is_album_wide_track_artist=True,
               relation_evidence_kind='soundtrack_root')
    fact, = builder._album_facts([row])
    assert fact.is_compilation is True
    assert fact.family_excluded is True
    assert fact.family_artists == ('Collaborator', 'Owner')
    assert fact.locations[0].relative_parts == ('Owner', 'Album', '01.flac')
    assert fact.locations[0].root_path == r'C:\Music'


def test_artist_typo_rejects_impossible_match_without_full_ratio(
    monkeypatch, isolated_artist_string_caches,
):
    builder, _ = isolated_artist_string_caches
    original = builder.SequenceMatcher

    class GuardedMatcher(original):
        def ratio(self):
            pytest.fail("An upper bound below 0.9 must skip full matching")

    monkeypatch.setattr(builder, "SequenceMatcher", GuardedMatcher)
    assert not builder._are_probable_artist_typos("Solar Abcdef", "Solar Uvwxyz")


def test_artist_typo_upper_bound_preserves_original_decisions(isolated_artist_string_caches):
    from difflib import SequenceMatcher
    from itertools import product

    builder, _ = isolated_artist_string_caches
    names = [
        "Solar Artist", "Solar Artis", "Solar Artists", "Solar Artixt",
        "Solar Abcdef", "Solar Uvwxyz", "Solar Artist feat Guest",
        "Solar Artist & Guest", "Aarni", "Aarn", "Annot Rhul", "Annöt Rhul",
        "Ария", "Арда", "", "A", "A B", "A-B", "B A",
    ]
    for left, right in product(names, repeat=2):
        a, b = builder._compact_key(left), builder._compact_key(right)
        expected = bool(
            left and right and left != right and a and b
            and a[0] == b[0] and abs(len(a) - len(b)) <= 2
            and SequenceMatcher(None, a, b).ratio() >= 0.9
        )
        assert builder._are_probable_artist_typos(left, right) == expected, (left, right)


@pytest.mark.parametrize(('joint', 'solo'), [
    ('Lisa Gerrard & Klaus Badelt', 'Lisa Gerrard'),
    ("Luca Turilli's Rhapsody", 'Rhapsody'),
    ("Rikard Sjöblom's Gungfly", 'Gungfly'),
])
@pytest.mark.parametrize('builder_name', ['build_postgres_relation_views', 'build_postgres_relation_alias_views'])
def test_explicit_alias_policy_preserves_both_v11_contracts(joint, solo, builder_name):
    from music_app.services import relation_projection_builder
    build_views = getattr(relation_projection_builder, builder_name)

    rows = [
        _row(album_id=1, artist=joint, relative_path='Shared/Era/Joint/01.flac'),
        _row(album_id=2, artist=solo, relative_path='Shared/Era/Solo/01.flac'),
    ]
    current = build_views(rows)
    explicit_current = build_views(rows, alias_policy='current-v11-explicit-collaboration')
    legacy = build_views(rows, alias_policy='legacy-v11-broad-aliases')
    assert current == explicit_current
    assert current['alias_to_canonical'][joint] == joint
    assert legacy['alias_to_canonical'][joint] == solo
    assert legacy['alias_to_canonical'][solo] == solo
    assert set(current) == set(legacy)
    import json
    golden = json.loads((Path(__file__).parents[1] / 'fixtures' / 'relation_legacy_v11_contracts.json').read_text(encoding='utf-8'))[joint]
    serialized = serialize_relation_views(legacy)
    assert {section: serialized[section] for section in legacy} == {section: golden[section] for section in legacy}


@pytest.mark.parametrize('builder_name', ['build_postgres_relation_views', 'build_postgres_relation_alias_views'])
def test_relation_alias_policy_rejects_unknown_semantics(builder_name):
    from music_app.services import relation_projection_builder
    build_views = getattr(relation_projection_builder, builder_name)

    with pytest.raises(ValueError, match='Unknown relation alias policy'):
        build_views([], alias_policy='unrecognized')


def test_the_alias_policy_names_live_in_one_constant():
    """PR #159 review L7: the compatibility SQL reads the alias policies from the builder's constants."""
    from pathlib import Path

    import music_app

    root = Path(music_app.__file__).parent
    literal_users = sorted(
        str(path.relative_to(root)) for path in root.rglob("*.py")
        if path.name != "relation_projection_builder.py"
        and ("current-v11-explicit-collaboration" in (text := path.read_text(encoding="utf-8"))
             or "legacy-v11-broad-aliases" in text)
    )
    assert literal_users == []


def test_real_split_release_owner_credit_stays_a_family_artist():
    # FTC-ARTIST-FAMILY-004 (Aug 12): a split release stored with its "A / B" credit as the album's own
    # non-Various owner artist keeps that owner as an artist and folder-family member; ID-009 only drops a
    # display credit that no artist row owns.
    credit = "IR8 / Sexoturica"
    path = r"Progressive\Devin Townsend\IR8 vs Sexoturica\Split Release\01.flac"
    rows = [
        _row(album_id=1, artist="Devin Townsend",
             relative_path=r"Progressive\Devin Townsend\Devin Townsend\Solo\01.flac",
             private_path=r"C:\Music\Progressive\Devin Townsend\Devin Townsend\Solo\01.flac"),
        _row(album_id=2, artist=credit, compilation=True, relative_path=path, private_path=r"C:\Music" + "\\" + path),
        _row(album_id=2, artist=credit, member="IR8", compilation=True, featured_kind="featured_member",
             relative_path=path, private_path=r"C:\Music" + "\\" + path),
    ]

    result = _build(rows)

    assert credit in {entry["artist"] for entry in result["artists_sidebar"]}
    assert result["alias_to_canonical"][credit] == credit
    assert any({credit, "Devin Townsend"} <= members for members in result["family_to_artists"].values())
